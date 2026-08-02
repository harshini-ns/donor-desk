"""
Create or update an administrator account.

Run this yourself, interactively, so the password is typed directly into your
own terminal and never appears in any chat log or shell history:

    python scripts/create_admin.py

Non-interactive flags exist for scripting/CI (e.g. `--password`), but note the
password would then be visible in shell history — prefer the interactive
prompt for a real account.
"""
import argparse
import getpass
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from werkzeug.security import generate_password_hash

from app.db import init_db, get_session, AdminUser


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--username")
    parser.add_argument("--password", help="Insecure (visible in shell history) — omit to be prompted instead.")
    parser.add_argument("--display-name")
    args = parser.parse_args()

    init_db()
    session = get_session()

    username = args.username or input("Admin username: ").strip()
    if not username:
        print("Username cannot be empty.")
        sys.exit(1)

    if args.password:
        password = args.password
    else:
        password = getpass.getpass("Admin password: ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            print("Passwords don't match.")
            sys.exit(1)

    if len(password) < 8:
        print("Password must be at least 8 characters.")
        sys.exit(1)

    display_name = args.display_name or username

    existing = session.query(AdminUser).filter_by(username=username).first()
    if existing:
        existing.password_hash = generate_password_hash(password)
        print(f"Updated password for existing admin '{username}'.")
    else:
        session.add(AdminUser(
            username=username,
            password_hash=generate_password_hash(password),
            display_name=display_name,
        ))
        print(f"Created admin '{username}'.")

    session.commit()
    session.close()


if __name__ == "__main__":
    main()
