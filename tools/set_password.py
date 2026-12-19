"""Change a user's password, or add a user: for recovery on the laptop. Normally the admin console does this.
The admin from credentials.json gets that file's password again at every server start, so change it there.

    python3 tools/set_password.py              asks for the username, the role (new users) and a new password
"""
import getpass
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import accounts  # noqa: E402
import storage  # noqa: E402


def main():
    storage.init_db()
    username = input("Username [admin]: ").strip() or "admin"
    user = accounts.get_user(username)
    role = user["role"] if user else input("New user. Role, doctor or admin [doctor]: ").strip() or "doctor"
    if role not in ("doctor", "admin"):
        sys.exit("The role is doctor or admin.")
    if not user and role == "doctor" and not storage.USERNAME.fullmatch(username):
        sys.exit("A doctor's username: 3 to 30 small letters, digits, _ or -.")
    password = getpass.getpass("New password: ")
    problem = accounts.password_problem(password)
    if problem:
        sys.exit(f"{problem}.")
    if password != getpass.getpass("Again: "):
        sys.exit("The two passwords differ.")
    if user:
        accounts.set_password(username, password)
        accounts.end_signin(username)
    else:
        accounts.create_user(username, password, role=role, by="set_password.py")
    accounts.note("Account", f"{'Set a new password for' if user else 'Created the account'} {username} with tools/set_password.py",
                  target=username)
    print(f"Password {'changed' if user else 'set (new user)'} for {username}.")


if __name__ == "__main__":
    main()
