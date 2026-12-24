"""시연 계정 10개를 만든다. 이미 있는 계정은 부서·등급·상태를 처음 값으로 되돌린다."""
from __future__ import annotations

import auth

DEMO_PASSWORD = "demo1234!"  # 로컬 시연 전용

ACCOUNTS = [(f"{dept}{level}", dept, level, 0) for dept in ("hr", "finance", "dev") for level in (1, 2, 3)]
ACCOUNTS.append(("admin", "common", 1, 1))


def main() -> None:
    conn = auth.connect()
    with conn:
        for username, dept, level, is_admin in ACCOUNTS:
            conn.execute(
                """insert into users(username, pw_hash, dept, level, is_admin) values (?, ?, ?, ?, ?)
                   on conflict(username) do update set pw_hash = excluded.pw_hash, dept = excluded.dept,
                   level = excluded.level, is_admin = excluded.is_admin, active = 1""",
                (username, auth.hash_password(DEMO_PASSWORD), dept, level, is_admin),
            )
    conn.close()
    print(f"RESULT=계정 {len(ACCOUNTS)}개, 비밀번호 {DEMO_PASSWORD}")


if __name__ == "__main__":
    main()
