"""Streamlit 화면: 로그인, 질문, 관리자. 데이터는 모두 API 를 통해서만 받는다."""
from __future__ import annotations

import os
import re

import requests
import streamlit as st

API = os.environ.get("RAG_API", "http://127.0.0.1:8000")

st.set_page_config(page_title="부서·등급별 RAG PoC", layout="centered")


def escape_markdown(text: str) -> str:
    """원문이 마크다운이나 수식으로 해석되지 않게 특수문자를 막는다."""
    text = re.sub(r"([\\`*_#$\[\]~<>|+-])", r"\\\1", text)
    return re.sub(r"^(\d+)\.", r"\1\\.", text)


def send(method: str, path: str, **kwargs) -> requests.Response:
    try:
        return requests.request(method, API + path, timeout=120, **kwargs)
    except requests.ConnectionError:
        st.error("API 서버에 연결할 수 없습니다. run.bat 으로 실행했는지 확인하세요.")
        st.stop()


def sign_out(notice: str = "") -> None:
    """토큰과 대화를 모두 지운다. 다음 사용자에게 이전 내용이 보이면 안 된다."""
    st.session_state.clear()
    st.session_state.notice = notice
    st.rerun()


def api(method: str, path: str, **kwargs) -> requests.Response:
    """토큰을 붙여 호출한다. 401 이면 한 번 갱신해 보고, 안 되면 로그아웃한다."""
    def call() -> requests.Response:
        headers = {"Authorization": f"Bearer {st.session_state.tokens['access_token']}"}
        return send(method, path, headers=headers, **kwargs)

    response = call()
    if response.status_code == 401:
        renewed = send("POST", "/refresh", json={"refresh_token": st.session_state.tokens["refresh_token"]})
        if not renewed.ok:
            sign_out("로그인이 만료됐거나 계정 상태가 바뀌었습니다. 다시 로그인해 주세요.")
        st.session_state.tokens = renewed.json()
        response = call()
    return response


def login_page() -> None:
    st.title("부서·등급별 RAG PoC")
    if st.session_state.get("notice"):
        st.warning(st.session_state.notice)
    with st.form("login"):
        username = st.text_input("아이디")
        password = st.text_input("비밀번호", type="password")
        if st.form_submit_button("로그인"):
            response = send("POST", "/login", json={"username": username, "password": password})
            if response.ok:
                st.session_state.clear()
                st.session_state.tokens = response.json()
                st.session_state.messages = []
                st.rerun()
            st.error("아이디 또는 비밀번호가 올바르지 않거나 정지된 계정입니다.")
    st.caption("시연 계정: hr1-hr3, finance1-finance3, dev1-dev3, admin")


def render_answer(index: int, message: dict) -> None:
    sources = message["sources"]
    if sources:
        ids = [s["chunk_id"] for s in sources]
        allowed = api("POST", "/access-check", json={"chunk_ids": ids}).json()["allowed"]
        if set(ids) - set(allowed):
            st.info("권한이 바뀌어 이 답변은 가렸습니다.")
            return
    st.markdown(message["content"])
    if sources:
        st.markdown("**출처**" if message["grounded"] else "**검색된 청크** (답할 근거로는 부족)")
    for n, source in enumerate(sources, 1):
        cited = " · 답변에 인용됨" if source["cited"] else ""
        label = f"[{n}] {source['title']} · 거리 {source['distance']:.3f}{cited}"
        if st.toggle(label, key=f"src-{index}-{n}"):
            response = api("GET", f"/chunks/{source['chunk_id']}")
            if response.ok:
                st.info(escape_markdown(response.json()["text"]))
            else:
                st.warning("이 청크를 볼 권한이 없습니다.")


def chat_page() -> None:
    for index, message in enumerate(st.session_state.messages):
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.markdown(escape_markdown(message["content"]))
            else:
                render_answer(index, message)

    if question := st.chat_input("사내 문서에 대해 질문해 보세요", max_chars=1000):
        with st.spinner("문서를 찾고 답변을 만드는 중..."):
            response = api("POST", "/ask", json={"question": question})
        if not response.ok:
            st.error(response.json().get("detail", "요청에 실패했습니다."))
            return
        data = response.json()
        st.session_state.messages += [
            {"role": "user", "content": question},
            {"role": "assistant", "content": data["answer"], "grounded": data["grounded"], "sources": data["sources"]},
        ]
        st.rerun()


def save_user(user_id: int, field: str, key: str) -> None:
    value = st.session_state[key]
    if value is None:  # 선택된 토글을 다시 눌러 해제한 경우는 저장하지 않는다
        return
    response = api("PATCH", f"/admin/users/{user_id}", json={field: value})
    if not response.ok:
        st.session_state.admin_error = response.json().get("detail", "저장에 실패했습니다.")


def save_level(path: str, key: str) -> None:
    value = st.session_state[key]
    if value is None:
        return
    response = api("PATCH", path, json={"level": value})
    if not response.ok:
        st.session_state.admin_error = response.json().get("detail", "저장에 실패했습니다.")


def level_toggle(column, label: str, key: str, value: int, path: str, lowest: int = 1) -> None:
    st.session_state[key] = value
    column.segmented_control(
        label, list(range(lowest, 4)), key=key, label_visibility="collapsed", on_change=save_level, args=(path, key)
    )


def document_levels() -> None:
    st.subheader("문서·청크 보안등급")
    st.caption("그 등급 이상인 계정만 볼 수 있습니다. 청크는 문서 등급보다 낮출 수 없습니다. 본문은 표시하지 않습니다.")
    response = api("GET", "/admin/documents")
    if not response.ok:
        st.error(f"문서 목록을 불러오지 못했습니다({response.status_code}). API 서버를 다시 시작했는지 확인하세요.")
        return
    for doc in response.json():
        # 제목에 등급을 넣으면 문서 등급을 바꿀 때 펼친 칸이 접힌다.
        with st.expander(f"{doc['title']} · {doc['dept']}"):
            name, level = st.columns([3, 2], vertical_alignment="center")
            name.markdown("**문서 전체**")
            key = f"doc-{doc['id']}"
            level_toggle(level, f"{doc['title']} 등급", key, doc["level"], f"/admin/documents/{doc['id']}")
            for chunk in doc["chunks"]:
                name, level = st.columns([3, 2], vertical_alignment="center")
                name.markdown(escape_markdown(chunk["section"]))
                key = f"chunk-{chunk['id']}"
                level_toggle(level, f"{chunk['section']} 등급", key, chunk["level"], f"/admin/chunks/{chunk['id']}", lowest=doc["level"])


def admin_page(my_name: str) -> None:
    st.subheader("사용자")
    st.caption("누르면 바로 저장되고, 그 사용자의 다음 요청부터 적용됩니다.")
    if error := st.session_state.pop("admin_error", None):
        st.error(error)
    depts = ["common", "hr", "finance", "dev"]
    widths = [2, 2, 3, 1]
    for column, title in zip(st.columns(widths), ["아이디", "부서", "등급", "사용"]):
        column.markdown(f"**{title}**")
    for user in api("GET", "/admin/users").json():
        name, dept, level, active = st.columns(widths, vertical_alignment="center")
        name.markdown(user["username"])
        keys = {field: f"{field}-{user['id']}" for field in ("dept", "level", "active")}
        # 화면 값은 항상 서버 값에 맞춘다
        st.session_state[keys["dept"]] = user["dept"]
        st.session_state[keys["level"]] = user["level"]
        st.session_state[keys["active"]] = bool(user["active"])
        dept.selectbox(
            f"{user['username']} 부서", depts, key=keys["dept"], label_visibility="collapsed",
            on_change=save_user, args=(user["id"], "dept", keys["dept"]),
        )
        level.segmented_control(
            f"{user['username']} 등급", [1, 2, 3], key=keys["level"], label_visibility="collapsed",
            on_change=save_user, args=(user["id"], "level", keys["level"]),
        )
        active.toggle(
            f"{user['username']} 사용", key=keys["active"], label_visibility="collapsed",
            disabled=user["username"] == my_name,  # 자기 계정은 정지할 수 없다
            on_change=save_user, args=(user["id"], "active", keys["active"]),
        )
    document_levels()
    st.subheader("감사 로그 (최근 200건)")
    st.dataframe(api("GET", "/admin/audit").json(), hide_index=True)


if "tokens" not in st.session_state:
    login_page()
    st.stop()

response = api("GET", "/me")
if not response.ok:
    sign_out("다시 로그인해 주세요.")
me = response.json()

with st.sidebar:
    st.subheader(me["username"])
    st.markdown(f"부서 `{me['dept']}` · 등급 `{me['level']}`")
    st.markdown("**볼 수 있는 문서**\n\n" + "\n".join(f"- {title}" for title in me["documents"]))
    page = st.radio("화면", ["질문", "관리자"]) if me["is_admin"] else "질문"
    if st.button("로그아웃"):
        api("POST", "/logout")
        sign_out()

st.title("부서·등급별 RAG PoC")
if page == "관리자":
    admin_page(me["username"])
else:
    chat_page()
