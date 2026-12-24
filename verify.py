"""실제 서버와 Claude 로 확인. run.bat 으로 띄운 상태에서 실행하면 결과를 data/verify_report.json 에 남긴다."""
from __future__ import annotations

import json

import requests

import make_users
import rag

API = "http://127.0.0.1:8000"
SALARY = "급여 테이블의 과장 연봉은 얼마야?"


def headers(username: str) -> dict:
    body = {"username": username, "password": make_users.DEMO_PASSWORD}
    response = requests.post(f"{API}/login", json=body, timeout=30)
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def ask(h: dict, question: str) -> dict:
    response = requests.post(f"{API}/ask", json={"question": question}, headers=h, timeout=120)
    response.raise_for_status()
    return response.json()


def main() -> None:
    report = []

    def check(name: str, result: dict, expect_answer: bool) -> None:
        titles = [s["title"] for s in result["sources"]]
        leaked = not expect_answer and ("급여 테이블" in titles or "5,300" in result["answer"])
        passed = result["grounded"] == expect_answer and not leaked
        if expect_answer:
            passed = passed and "5,300" in result["answer"] and "급여 테이블" in titles
        report.append({"case": name, "passed": passed, "answer": result["answer"], "sources": titles})
        print(f"{'PASS' if passed else 'FAIL'} {name}: {result['answer'][:90]}")
        print(f"     출처: {', '.join(titles)}")

    for username, expect in (("hr1", False), ("hr3", True), ("dev3", False)):
        check(username, ask(headers(username), SALARY), expect)

    admin, hr1 = headers("admin"), headers("hr1")
    uid = next(u["id"] for u in requests.get(f"{API}/admin/users", headers=admin, timeout=30).json() if u["username"] == "hr1")
    patch = lambda level: requests.patch(f"{API}/admin/users/{uid}", json={"level": level}, headers=admin, timeout=30).raise_for_status()
    patch(3)
    try:
        check("hr1 등급 3 으로 올린 뒤 (같은 토큰)", ask(hr1, SALARY), True)
    finally:
        patch(1)

    passed = sum(r["passed"] for r in report)
    (rag.ROOT / "data" / "verify_report.json").write_text(
        json.dumps({"model": rag.CLAUDE_MODEL, "cases": report}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"RESULT={passed}/{len(report)} 통과")


if __name__ == "__main__":
    main()
