"""Change a user's password (or add the user). The server starts with admin / admin, and once it listens on
Wi-Fi (serve.py) anyone on that network could sign in with it.

    python3 tools/set_password.py              asks for the username (default admin) and a new password
"""
import getpass
import sys
from pathlib import Path

import bcrypt

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import storage  # noqa: E402


def main():
    storage.init_db()
    username = input("Username [admin]: ").strip() or "admin"
    password = getpass.getpass("New password: ")
    if len(password) < 8:
        sys.exit("Use at least 8 characters.")
    if password != getpass.getpass("Again: "):
        sys.exit("The two passwords differ.")
    hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    with storage.get_connection() as conn:
        changed = conn.execute("UPDATE users SET password_hash = ? WHERE username = ?", (hashed, username)).rowcount
        if not changed:
            conn.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", (username, hashed))
        conn.commit()
    print(f"Password {'changed' if changed else 'set (new user)'} for {username}.")


if __name__ == "__main__":
    main()
