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
    conn = sqlite3.connect(DB_PATH)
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


# ── 문서 열람 규칙 ──
def allowed_docs(user) -> list[dict]:
    """(공통 문서 또는 내 부서 문서) 이면서 내 등급 이상이 아닌 것. 목록에 없는 문서는 누구도 못 본다."""
    docs = json.loads(rag.DOCS_PATH.read_text(encoding="utf-8"))
    return [d for d in docs if d["dept"] in ("common", user["dept"]) and user["level"] >= d["level"]]


def allowed_doc_ids(user) -> list[int]:
    return [d["id"] for d in allowed_docs(user)]
