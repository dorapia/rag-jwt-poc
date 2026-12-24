"""인증·권한·감사 로그: 비밀번호 해시, JWT 접근 토큰, 교체형 갱신 토큰, 문서 열람 규칙."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time

import jwt
from dotenv import load_dotenv

import rag

load_dotenv(rag.ROOT / ".env")

DB_PATH = rag.ROOT / "data" / "app.db"
ACCESS_SECONDS = 15 * 60
SESSION_SECONDS = 7 * 24 * 3600
DEPTS = ("common", "hr", "finance", "dev")

SCHEMA = """
create table if not exists users (
    id integer primary key, username text unique not null, pw_hash text not null,
    dept text not null, level integer not null, is_admin integer not null default 0,
    active integer not null default 1
);
create table if not exists sessions (
    id text primary key, user_id integer not null, expires integer not null, revoked integer not null default 0
);
create table if not exists refresh_tokens (
    hash text primary key, session_id text not null, used integer not null default 0
);
create table if not exists levels (key text primary key, level integer not null);
create table if not exists audit (
    id integer primary key, ts text not null default (datetime('now', 'localtime')),
    username text, event text not null, detail text not null
);
"""


def secret() -> str:
    value = os.environ.get("JWT_SECRET", "")
    if len(value) < 32:
        raise RuntimeError(".env 의 JWT_SECRET 이 없거나 32자 미만입니다. setup.bat 을 실행하세요.")
    return value


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)  # 요청마다 새 연결이고, FastAPI 가 다른 스레드로 넘긴다
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def audit(conn: sqlite3.Connection, event: str, username: str | None, **detail) -> None:
    with conn:
        conn.execute(
            "insert into audit(username, event, detail) values (?, ?, ?)",
            (username, event, json.dumps(detail, ensure_ascii=False)),
        )


# ── 비밀번호 ──
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split("$")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


DUMMY_HASH = hash_password("no-such-user")  # 없는 계정도 같은 시간이 걸리게 한다


def login(conn: sqlite3.Connection, username: str, password: str) -> dict | None:
    user = conn.execute("select * from users where username = ?", (username,)).fetchone()
    ok = verify_password(password, user["pw_hash"] if user else DUMMY_HASH)
    if not (user and ok and user["active"]):
        return None
    session_id = secrets.token_urlsafe(16)
    with conn:
        conn.execute(
            "insert into sessions(id, user_id, expires) values (?, ?, ?)",
            (session_id, user["id"], int(time.time()) + SESSION_SECONDS),
        )
    return _issue(conn, user["id"], session_id)


# ── 토큰 ──
def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _issue(conn: sqlite3.Connection, user_id: int, session_id: str) -> dict:
    refresh_token = secrets.token_urlsafe(32)
    with conn:
        conn.execute("insert into refresh_tokens(hash, session_id) values (?, ?)", (_sha(refresh_token), session_id))
    access_token = jwt.encode(
        {"sub": str(user_id), "sid": session_id, "exp": int(time.time()) + ACCESS_SECONDS}, secret(), algorithm="HS256"
    )
    return {"access_token": access_token, "refresh_token": refresh_token}


def revoke_session(conn: sqlite3.Connection, session_id: str) -> None:
    with conn:
        conn.execute("update sessions set revoked = 1 where id = ?", (session_id,))


def revoke_user(conn: sqlite3.Connection, user_id: int) -> None:
    with conn:
        conn.execute("update sessions set revoked = 1 where user_id = ?", (user_id,))


def _live_user(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    """세션이 살아 있고 계정이 활성인 사용자. 부서·등급은 항상 여기서 새로 읽는다."""
    return conn.execute(
        """select u.*, s.id as session_id from sessions s join users u on u.id = s.user_id
           where s.id = ? and s.revoked = 0 and s.expires > ? and u.active = 1""",
        (session_id, int(time.time())),
    ).fetchone()


def user_from_access_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    try:
        claims = jwt.decode(token, secret(), algorithms=["HS256"], options={"require": ["sub", "sid", "exp"]})
    except jwt.InvalidTokenError:
        return None
    user = _live_user(conn, claims["sid"])
    return user if user and str(user["id"]) == claims["sub"] else None


def refresh(conn: sqlite3.Connection, refresh_token: str) -> dict | None:
    """갱신 토큰을 한 번만 쓰게 하고 새 것으로 교체한다. 이미 쓴 토큰이 다시 오면 세션을 폐기한다."""
    digest = _sha(refresh_token)
    row = conn.execute("select * from refresh_tokens where hash = ?", (digest,)).fetchone()
    if not row:
        return None
    with conn:
        claimed = conn.execute("update refresh_tokens set used = 1 where hash = ? and used = 0", (digest,)).rowcount
    if not claimed:
        revoke_session(conn, row["session_id"])
        return None
    user = _live_user(conn, row["session_id"])
    return _issue(conn, user["id"], row["session_id"]) if user else None


# ── 문서·청크 열람 규칙 ──
def chunk_key(doc_id: int, text: str) -> str:
    """청크 등급을 저장하는 열쇠. 다시 적재해 id 가 바뀌어도 본문이 같으면 유지된다."""
    return f"chunk:{doc_id}:{_sha(text)}"


def catalog(conn: sqlite3.Connection) -> list[dict]:
    """문서와 청크의 현재 보안등급. 관리자가 바꾼 값이 있으면 그 값, 청크는 문서 등급보다 낮아지지 않는다."""
    overrides = dict(conn.execute("select key, level from levels").fetchall())
    docs = json.loads(rag.DOCS_PATH.read_text(encoding="utf-8"))
    rag_conn = rag.connect()
    try:
        rows = rag_conn.execute("select id, doc_id, section, level, text from chunks order by id").fetchall()
    finally:
        rag_conn.close()
    for doc in docs:
        doc["level"] = overrides.get(f"doc:{doc['id']}", doc["level"])
        doc["chunks"] = []
        for row in rows:
            if row["doc_id"] == doc["id"]:
                key = chunk_key(doc["id"], row["text"])
                level = max(doc["level"], overrides.get(key, row["level"]))
                doc["chunks"].append({"id": row["id"], "section": row["section"], "level": level, "key": key})
    return docs


def set_level(conn: sqlite3.Connection, key: str, level: int) -> None:
    with conn:
        conn.execute("insert or replace into levels(key, level) values (?, ?)", (key, level))


def allowed_docs(conn: sqlite3.Connection, user) -> list[dict]:
    """(공통 또는 내 부서) 문서이면서 내 등급 이하인 것. 청크는 내 등급 이하만 남긴다. 목록에 없으면 누구도 못 본다."""
    result = []
    for doc in catalog(conn):
        if doc["dept"] in ("common", user["dept"]) and user["level"] >= doc["level"]:
            doc["chunks"] = [c for c in doc["chunks"] if user["level"] >= c["level"]]
            result.append(doc)
    return result


def allowed_chunk_ids(conn: sqlite3.Connection, user) -> list[int]:
    return [c["id"] for doc in allowed_docs(conn, user) for c in doc["chunks"]]
