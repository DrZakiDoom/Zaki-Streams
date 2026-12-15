"""Server management commands.

    python manage.py create-admin      create an administrator (asks for the password, never echoes it)
    python manage.py reset-password    set a new password for an existing user
    python manage.py backup            copy the database into instance/backups/
    python manage.py check             show configuration problems before going live
    python manage.py sync              run one fixture sync now (needs the API key)
"""
from __future__ import annotations

import getpass
import sys

from app.config import Config
from app.db import connect, init_db, utc_now
from app.security import hash_password, password_problem


def ask_password() -> str:
    while True:
        pw = getpass.getpass("Password (12+ characters): ")
        problem = password_problem(pw)
        if problem:
            print(problem)
            continue
        if getpass.getpass("Repeat password: ") != pw:
            print("Passwords don't match")
            continue
        return pw


def create_admin(cfg: Config) -> int:
    init_db(cfg.database_path)
    username = input("Username: ").strip()
    email = input("Email: ").strip()
    if not username or "@" not in email:
        print("A username and a valid email are required")
        return 1
    pw = ask_password()
    conn = connect(cfg.database_path)
    try:
        conn.execute("INSERT INTO users (username, email, password_hash, role) VALUES (?, ?, ?, 'admin')",
                     (username, email, hash_password(pw)))
        conn.execute("INSERT INTO admin_audit_log (action, target, ip) VALUES ('user_create_cli', ?, 'cli')",
                     (username,))
        conn.commit()
    except Exception as exc:
        print(f"Could not create the user: {exc}")
        return 1
    finally:
        conn.close()
    print(f"Administrator '{username}' created. Sign in at /admin")
    return 0


def reset_password(cfg: Config) -> int:
    username = input("Username: ").strip()
    pw = ask_password()
    conn = connect(cfg.database_path)
    try:
        cur = conn.execute("UPDATE users SET password_hash = ?, account_status = 'active', updated_at = ? "
                           "WHERE username = ? COLLATE NOCASE", (hash_password(pw), utc_now() + "#cli", username))
        conn.commit()
    finally:
        conn.close()
    print("Password updated." if cur.rowcount else "No such user.")
    return 0 if cur.rowcount else 1


def check(cfg: Config) -> int:
    problems = []
    if not cfg.api_key:
        problems.append("FOOTBALL_DATA_API_KEY is empty: no football data will load")
    if Config.from_env().secret_key != cfg.secret_key:  # a random key is generated when none is configured
        problems.append("SECRET_KEY is missing or a placeholder (needs 32+ random characters): "
                        "sign-ins and playback links reset on every restart")
    if not cfg.cookie_secure:
        problems.append("COOKIE_SECURE is off: turn it on once the site is served over HTTPS")
    if cfg.host not in ("127.0.0.1", "localhost") and not cfg.trust_proxy_hops:
        problems.append("Listening publicly without TRUST_PROXY_HOPS: put the app behind a reverse proxy")
    conn = connect(cfg.database_path)
    try:
        init_db(cfg.database_path)
        if conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND account_status = 'active'").fetchone()[0] == 0:
            problems.append("No administrator yet: run `python manage.py create-admin`")
    finally:
        conn.close()
    for p in problems:
        print(f"- {p}")
    print("No problems found." if not problems else f"{len(problems)} item(s) to look at.")
    return 0


def backup(cfg: Config) -> int:
    from app.services.site import create_backup
    print(f"Backup written: {create_backup(cfg.database_path, cfg.backup_keep or 7)}")
    return 0


def sync(cfg: Config) -> int:
    from app import create_app
    app = create_app(cfg)
    stats = app.extensions["football"]["sync"].sync_fixture_window()
    print(f"Synced: {stats}")
    return 0


COMMANDS = {"create-admin": create_admin, "reset-password": reset_password, "check": check,
            "backup": backup, "sync": sync}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(2)
    sys.exit(COMMANDS[sys.argv[1]](Config.from_env()))
