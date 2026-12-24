"""FastAPI: 인증, 권한 필터 검색, Claude 답변, 관리자 기능, 감사 로그. 127.0.0.1 에서만 띄운다."""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Literal

import anthropic
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import auth
import rag


@asynccontextmanager
async def lifespan(_app: FastAPI):
    auth.secret()  # 서명 키가 없으면 시작하지 않는다
    rag.get_model()
    yield


app = FastAPI(title="RAG 권한 PoC", lifespan=lifespan)
bearer = HTTPBearer(auto_error=False)


def db():
    conn = auth.connect()
    try:
        yield conn
    finally:
        conn.close()


@app.exception_handler(HTTPException)
async def log_denied(request: Request, exc: HTTPException):
    """401, 403 으로 거부한 요청은 모두 감사 로그에 남긴다."""
    if exc.status_code in (401, 403):
        conn = auth.connect()
        try:
            auth.audit(
                conn, "denied", getattr(request.state, "username", None),
                status=exc.status_code, path=request.url.path, reason=exc.detail,
            )
        finally:
            conn.close()
    return await http_exception_handler(request, exc)


def current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    conn=Depends(db),
):
    user = auth.user_from_access_token(conn, credentials.credentials) if credentials else None
    if not user:
        raise HTTPException(401, "로그인이 필요합니다.")
    request.state.username = user["username"]
    return user


def admin_user(user=Depends(current_user)):
    if not user["is_admin"]:
        raise HTTPException(403, "관리자만 사용할 수 있습니다.")
    return user


class Credentials(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)


class RefreshBody(BaseModel):
    refresh_token: str = Field(max_length=128)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class ChunkIds(BaseModel):
    chunk_ids: list[int] = Field(max_length=100)


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dept: Literal["common", "hr", "finance", "dev"] | None = None
    level: int | None = Field(None, ge=1, le=3)
    active: bool | None = None


@app.post("/login")
def login(body: Credentials, request: Request, conn=Depends(db)):
    tokens = auth.login(conn, body.username, body.password)
    if not tokens:
        request.state.username = body.username
        raise HTTPException(401, "아이디 또는 비밀번호가 올바르지 않거나 정지된 계정입니다.")
    auth.audit(conn, "login", body.username)
    return tokens


@app.post("/refresh")
def refresh(body: RefreshBody, conn=Depends(db)):
    tokens = auth.refresh(conn, body.refresh_token)
    if not tokens:
        raise HTTPException(401, "다시 로그인해 주세요.")
    return tokens


@app.post("/logout")
def logout(user=Depends(current_user), conn=Depends(db)):
    auth.revoke_session(conn, user["session_id"])
    auth.audit(conn, "logout", user["username"])
    return {"ok": True}


@app.get("/me")
def me(user=Depends(current_user), conn=Depends(db)):
    return {
        "username": user["username"],
        "dept": user["dept"],
        "level": user["level"],
        "is_admin": bool(user["is_admin"]),
        "documents": [d["title"] for d in auth.allowed_docs(conn, user)],
    }


def blocked_type(question: str) -> str | None:
    # shortcut: 단순 키워드 규칙이라 돌려 말하면 통과한다. 문서 보호는 권한 필터가 맡는다.
    rules = json.loads((rag.ROOT / "data" / "blocked.json").read_text(encoding="utf-8"))
    squeezed = "".join(question.split())
    return next((kind for kind, words in rules.items() if any("".join(w.split()) in squeezed for w in words)), None)


def chunk_info(conn) -> dict[int, dict]:
    """청크 id 별 문서 제목, 부서, 현재 등급, 절, 문서 안 순서. 권한 확인을 통과한 청크에만 쓴다."""
    return {
        c["id"]: {"title": d["title"], "dept": d["dept"], "level": c["level"], "section": c["section"], "position": n}
        for d in auth.catalog(conn)
        for n, c in enumerate(d["chunks"], 1)
    }


@app.post("/ask")
def ask(body: Question, user=Depends(current_user), conn=Depends(db)):
    who = {"dept": user["dept"], "level": user["level"], "question": body.question}
    kind = blocked_type(body.question)
    if kind:
        auth.audit(conn, "blocked", user["username"], kind=kind, **who)
        answer = f"'{kind}' 유형의 질문에는 답하지 않습니다."
        return {"answer": answer, "grounded": False, "sources": []}
    rag_conn = rag.connect()
    try:
        result = rag.answer_question(rag_conn, body.question, auth.allowed_chunk_ids(conn, user))
    except anthropic.AnthropicError as exc:
        logging.exception("Claude API 오류")
        auth.audit(conn, "error", user["username"], error=type(exc).__name__, **who)
        raise HTTPException(502, "답변 생성에 실패했습니다. API 서버 창의 로그를 확인하세요.") from exc
    finally:
        rag_conn.close()
    auth.audit(
        conn, "ask", user["username"], **who,
        chunk_ids=[s["chunk_id"] for s in result["sources"]],
        doc_ids=sorted({s["doc_id"] for s in result["sources"]}),
        grounded=result["grounded"], failed=result["failed"],
    )
    # 원문은 여기서 보내지 않는다. 화면이 열 때마다 /chunks/{id} 로 권한을 다시 확인해 받는다.
    info = chunk_info(conn)
    sources = [
        {**info[s["chunk_id"]], "chunk_id": s["chunk_id"], "distance": s["distance"], "cited": i in result["cited"]}
        for i, s in enumerate(result["sources"], 1)
    ]
    return {"answer": result["answer"], "grounded": result["grounded"], "sources": sources}


def readable_chunks(conn, user, chunk_ids: list[int]) -> dict[int, str]:
    """요청한 청크 중 지금 권한으로 볼 수 있는 것만 {id: 원문} 으로 돌려준다."""
    ids = sorted(set(chunk_ids) & set(auth.allowed_chunk_ids(conn, user)))
    if not ids:
        return {}
    rag_conn = rag.connect()
    try:
        rows = rag_conn.execute(f"select id, text from chunks where id in ({','.join('?' * len(ids))})", ids).fetchall()
    finally:
        rag_conn.close()
    return {r["id"]: r["text"] for r in rows}


@app.get("/chunks/{chunk_id}")
def chunk(chunk_id: int, user=Depends(current_user), conn=Depends(db)):
    found = readable_chunks(conn, user, [chunk_id])
    if chunk_id not in found:
        raise HTTPException(403, "이 청크를 볼 권한이 없습니다.")  # 없는 청크도 같은 응답
    return {**chunk_info(conn)[chunk_id], "text": found[chunk_id]}


@app.post("/access-check")
def access_check(body: ChunkIds, user=Depends(current_user), conn=Depends(db)):
    return {"allowed": sorted(readable_chunks(conn, user, body.chunk_ids))}


@app.get("/admin/users")
def users(_admin=Depends(admin_user), conn=Depends(db)):
    rows = conn.execute("select id, username, dept, level, is_admin, active from users order by id")
    return [dict(r) for r in rows]


@app.patch("/admin/users/{user_id}")
def patch_user(user_id: int, body: UserPatch, admin=Depends(admin_user), conn=Depends(db)):
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(400, "바꿀 값이 없습니다.")
    if user_id == admin["id"] and changes.get("active") is False:
        raise HTTPException(400, "자기 계정은 정지할 수 없습니다.")
    target = conn.execute("select username from users where id = ?", (user_id,)).fetchone()
    if not target:
        raise HTTPException(404, "없는 사용자입니다.")
    with conn:
        # 열 이름은 UserPatch 에 정의된 것만 들어온다
        conn.execute(
            f"update users set {', '.join(f'{k} = ?' for k in changes)} where id = ?", (*changes.values(), user_id)
        )
    if changes.get("active") is False:
        auth.revoke_user(conn, user_id)
    auth.audit(conn, "admin_update", admin["username"], target=target["username"], changes=changes)
    return {"ok": True}


class LevelPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: int = Field(ge=1, le=3)


@app.get("/admin/documents")
def documents(_admin=Depends(admin_user), conn=Depends(db)):
    """등급 지정용 목록. 본문은 보내지 않는다. 관리자 권한은 문서 열람 권한이 아니다."""
    return [
        {
            "id": d["id"], "title": d["title"], "dept": d["dept"], "level": d["level"],
            "chunks": [{"id": c["id"], "section": c["section"], "level": c["level"]} for c in d["chunks"]],
        }
        for d in auth.catalog(conn)
    ]


@app.patch("/admin/documents/{doc_id}")
def patch_document(doc_id: int, body: LevelPatch, admin=Depends(admin_user), conn=Depends(db)):
    doc = next((d for d in auth.catalog(conn) if d["id"] == doc_id), None)
    if not doc:
        raise HTTPException(404, "없는 문서입니다.")
    auth.set_level(conn, f"doc:{doc_id}", body.level)
    auth.audit(conn, "doc_level", admin["username"], target=doc["title"], before=doc["level"], level=body.level)
    return {"ok": True}


@app.patch("/admin/chunks/{chunk_id}")
def patch_chunk(chunk_id: int, body: LevelPatch, admin=Depends(admin_user), conn=Depends(db)):
    found = next(((d, c) for d in auth.catalog(conn) for c in d["chunks"] if c["id"] == chunk_id), None)
    if not found:
        raise HTTPException(404, "없는 청크입니다.")
    doc, target = found
    if body.level < doc["level"]:
        raise HTTPException(400, "청크 등급은 문서 등급보다 낮출 수 없습니다.")
    auth.set_level(conn, target["key"], body.level)
    auth.audit(
        conn, "chunk_level", admin["username"], target=f"{doc['title']} / {target['section']}",
        before=target["level"], level=body.level,
    )
    return {"ok": True}


@app.get("/admin/audit")
def audit_log(_admin=Depends(admin_user), conn=Depends(db)):
    rows = conn.execute("select ts, username, event, detail from audit order by id desc limit 200")
    return [dict(r) for r in rows]


# 웹 화면. 위의 API 경로가 먼저 잡히도록 맨 끝에 둔다.
app.mount("/", StaticFiles(directory=rag.ROOT / "web", html=True), name="web")
