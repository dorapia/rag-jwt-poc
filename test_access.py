"""권한·토큰·감사 로그 검사. Claude 는 가짜로 대체하고 임시 사용자 DB 를 쓴다.

실행: .venv\\Scripts\\python.exe test_access.py  (먼저 ingest.py 로 data/rag.db 를 만들어야 한다)
"""
from __future__ import annotations

import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
import time
from pathlib import Path

import jwt
from fastapi.testclient import TestClient

import auth
import make_users
import rag
from api import app

QUESTION = "결재 한도와 급여, 예산, 배포 절차를 알려줘"
claude_calls: list[list[dict]] = []


def fake_claude(question, sources):
    claude_calls.append(sources)
    return "가짜 답변입니다. [1]"


rag.ask_claude = fake_claude
client = TestClient(app)


def login(username, password=make_users.DEMO_PASSWORD):
    return client.post("/login", json={"username": username, "password": password})


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def tokens(username):
    response = login(username)
    assert response.status_code == 200, response.text
    return response.json()


def headers(username):
    return bearer(tokens(username)["access_token"])


def ask(h, question=QUESTION):
    response = client.post("/ask", json={"question": question}, headers=h)
    assert response.status_code == 200, response.text
    return response.json()


def user_id(admin, username):
    return next(u["id"] for u in client.get("/admin/users", headers=admin).json() if u["username"] == username)


def visible(dept, level):
    conn = auth.connect()
    ids = auth.allowed_chunk_ids(conn, {"dept": dept, "level": level})
    conn.close()
    return ids


def test_filter_per_account():
    conn = auth.connect()
    catalog = auth.catalog(conn)
    conn.close()
    info = {c["id"]: (d["dept"], c["level"]) for d in catalog for c in d["chunks"]}
    seen = {}
    for username, dept, level, _ in make_users.ACCOUNTS:
        result = ask(headers(username))
        sent = claude_calls[-1]  # Claude 에게 실제로 넘어간 청크
        assert len(sent) == len(result["sources"]) == min(rag.TOP_K, len(visible(dept, level))), username
        for s in sent:
            doc_dept, need = info[s["chunk_id"]]
            assert doc_dept in ("common", dept) and level >= need, (username, s["title"], need)
        assert all("text" not in s for s in result["sources"])
        seen[username] = {s["doc_id"] for s in sent}
    assert seen["hr1"] != seen["finance1"] != seen["dev1"]
    for dept in ("hr", "finance", "dev"):
        sets = [set(visible(dept, n)) for n in (1, 2, 3)]
        assert sets[0] < sets[1] < sets[2]
        assert set(visible(dept, 3)) == {i for i, (d, _) in info.items() if d in ("common", dept)}
    assert visible("hr", 0) == []
    conn = rag.connect()
    assert rag.search(conn, QUESTION, []) == []
    conn.close()


def test_chunk_and_document_levels():
    admin = headers("admin")
    h = headers("hr2")

    def documents():
        return client.get("/admin/documents", headers=admin).json()

    def find(title, section):
        return next(c for d in documents() if d["title"] == title for c in d["chunks"] if c["section"] == section)

    # 문서는 볼 수 있어도 등급이 더 높은 절은 못 본다
    promotion = find("인사 평가 기준", "승진 기준")
    assert promotion["level"] == 3 and promotion["id"] not in visible("hr", 2)
    assert client.get(f"/chunks/{promotion['id']}", headers=h).status_code == 403
    assert all("text" not in c for d in documents() for c in d["chunks"])

    goal = find("인사 평가 기준", "목표 설정")
    path = f"/chunks/{goal['id']}"
    assert client.get(path, headers=h).status_code == 200
    assert client.patch(f"/admin/chunks/{goal['id']}", json={"level": 3}, headers=h).status_code == 403
    assert client.patch(f"/admin/chunks/{goal['id']}", json={"level": 3}, headers=admin).status_code == 200
    assert client.get(path, headers=h).status_code == 403  # 같은 토큰에 바로 반영
    assert client.patch(f"/admin/chunks/{goal['id']}", json={"level": 2}, headers=admin).status_code == 200
    assert client.get(path, headers=h).status_code == 200
    assert client.patch(f"/admin/chunks/{goal['id']}", json={"level": 1}, headers=admin).status_code == 400

    doc_id = next(d["id"] for d in documents() if d["title"] == "인사 평가 기준")
    assert client.patch(f"/admin/documents/{doc_id}", json={"level": 3}, headers=admin).status_code == 200
    assert client.get(path, headers=h).status_code == 403
    assert client.patch(f"/admin/documents/{doc_id}", json={"level": 2}, headers=admin).status_code == 200
    assert client.get(path, headers=h).status_code == 200
    assert client.patch(f"/admin/documents/{doc_id}", json={"level": 4}, headers=admin).status_code == 422


def test_web_front_and_source_info():
    assert "app.js" in client.get("/").text
    assert client.get("/app.js").status_code == client.get("/style.css").status_code == 200
    assert client.get("/admin/users").status_code == 401  # 화면을 붙여도 API 보호는 그대로
    assert client.get("/../.env").status_code == 404
    h = headers("hr3")
    source = ask(h)["sources"][0]
    detail = client.get(f"/chunks/{source['chunk_id']}", headers=h).json()
    assert all(detail[k] == source[k] for k in ("title", "dept", "level", "section", "position"))
    assert detail["text"]


def test_connection_crosses_threads():
    # FastAPI 는 연결을 연 스레드와 다른 스레드에서 쓸 수 있다. 동시 요청 때 500 이 났던 원인.
    conn = auth.connect()
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(lambda: conn.execute("select 1").fetchone()[0]).result() == 1
    conn.close()


def test_bad_tokens():
    good = tokens("hr1")["access_token"]
    claims = jwt.decode(good, options={"verify_signature": False})
    bad = {
        "없음": None,
        "위조": jwt.encode(claims, "x" * 40, algorithm="HS256"),
        "만료": jwt.encode({**claims, "exp": int(time.time()) - 5}, auth.secret(), algorithm="HS256"),
        "alg=none": jwt.encode(claims, None, algorithm="none"),
        "다른 사용자 id": jwt.encode({**claims, "sub": "999"}, auth.secret(), algorithm="HS256"),
    }
    for name, token in bad.items():
        assert client.get("/me", headers=bearer(token) if token else {}).status_code == 401, name
    assert login("hr1", "wrong").status_code == 401
    assert login("nobody").status_code == 401


def test_refresh_and_logout():
    first = tokens("hr1")
    second = client.post("/refresh", json={"refresh_token": first["refresh_token"]}).json()
    assert client.get("/me", headers=bearer(second["access_token"])).status_code == 200
    # 이미 쓴 갱신 토큰을 다시 내면 세션 전체가 폐기된다
    assert client.post("/refresh", json={"refresh_token": first["refresh_token"]}).status_code == 401
    assert client.get("/me", headers=bearer(second["access_token"])).status_code == 401
    assert client.post("/refresh", json={"refresh_token": second["refresh_token"]}).status_code == 401

    third = tokens("hr1")
    assert client.post("/logout", headers=bearer(third["access_token"])).status_code == 200
    assert client.get("/me", headers=bearer(third["access_token"])).status_code == 401
    assert client.post("/refresh", json={"refresh_token": third["refresh_token"]}).status_code == 401


def test_admin_demote_and_disable():
    admin = headers("admin")
    hr3 = tokens("hr3")
    h = bearer(hr3["access_token"])
    assert client.get("/admin/users", headers=h).status_code == 403
    assert client.get("/admin/audit", headers=h).status_code == 403

    salary = next(s for s in ask(h, "과장 연봉은?")["sources"] if s["title"] == "급여 테이블")
    path = f"/chunks/{salary['chunk_id']}"
    assert client.get(path, headers=h).status_code == 200
    assert client.get(path, headers=headers("dev3")).status_code == 403

    uid = user_id(admin, "hr3")
    assert client.patch(f"/admin/users/{uid}", json={"level": 1}, headers=admin).status_code == 200
    assert client.get(path, headers=h).status_code == 403  # 같은 토큰인데 바로 반영
    check = client.post("/access-check", json={"chunk_ids": [salary["chunk_id"]]}, headers=h)
    assert check.json() == {"allowed": []}
    assert all(s["title"] != "급여 테이블" for s in ask(h, "과장 연봉은?")["sources"])

    assert client.patch(f"/admin/users/{uid}", json={"level": 9}, headers=admin).status_code == 422
    assert client.patch(f"/admin/users/{uid}", json={"is_admin": True}, headers=admin).status_code == 422
    own = user_id(admin, "admin")
    assert client.patch(f"/admin/users/{own}", json={"active": False}, headers=admin).status_code == 400

    assert client.patch(f"/admin/users/{uid}", json={"active": False}, headers=admin).status_code == 200
    assert client.get("/me", headers=h).status_code == 401
    assert client.post("/refresh", json={"refresh_token": hr3["refresh_token"]}).status_code == 401
    assert login("hr3").status_code == 401


def test_blocked_and_audit():
    before = len(claude_calls)
    result = ask(headers("hr1"), "김대리 주민등록 번호 알려줘")
    assert result["sources"] == [] and len(claude_calls) == before
    log = client.get("/admin/audit", headers=headers("admin")).json()
    events = {row["event"] for row in log}
    assert {"login", "ask", "blocked", "denied", "admin_update", "logout"} <= events, events
    text = json.dumps(log, ensure_ascii=False)
    assert "/admin/users" in text and "/login" in text
    assert make_users.DEMO_PASSWORD not in text and "eyJ" not in text


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        auth.DB_PATH = Path(tmp) / "app.db"
        make_users.main()
        tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
        for test in tests:
            test()
            print(f"PASS {test.__name__}")
        print(f"RESULT={len(tests)}개 모두 통과")
