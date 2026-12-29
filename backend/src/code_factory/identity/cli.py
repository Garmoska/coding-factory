"""Operator CLI for local Code Factory user accounts.

Usage:
    python -m code_factory.identity.cli create-user alice [--display-name Alice]
    python -m code_factory.identity.cli disable-user alice
    python -m code_factory.identity.cli enable-user alice
    python -m code_factory.identity.cli list-users

Passwords are read interactively (hidden) or, when piped, from stdin; they are
never echoed, logged, or accepted as command-line arguments.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from ..core.config import load_settings
from ..storage.filesystem import JsonFileStorage
from ..storage.migrations import run_migrations
from .users import InvalidUserInput, UserAlreadyExists, UserError, UserStore


def _read_password() -> str:
    if sys.stdin.isatty():
        first = getpass.getpass("Password: ")
        second = getpass.getpass("Repeat password: ")
        if first != second:
            raise InvalidUserInput("Passwords did not match.")
        return first
    return sys.stdin.readline().rstrip("\r\n")


def _store(args: argparse.Namespace) -> UserStore:
    if args.storage_root:
        storage = JsonFileStorage(args.storage_root)
    else:
        settings = load_settings()
        storage = JsonFileStorage(settings.storage_root)
    run_migrations(storage)
    return UserStore(storage)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage Code Factory local accounts.")
    parser.add_argument("--storage-root", default=None, help="Override storage root.")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-user", help="Create a password-backed local account.")
    create.add_argument("username")
    create.add_argument("--display-name", default=None)

    for name in ("disable-user", "enable-user"):
        command = sub.add_parser(name)
        command.add_argument("username")

    sub.add_parser("list-users")

    args = parser.parse_args(argv)
    try:
        store = _store(args)
        if args.command == "create-user":
            password = _read_password()
            user = store.create_local_user(args.username, password, display_name=args.display_name)
            print(f"Created active local user {user.user_id}.")
            return 0
        if args.command in {"disable-user", "enable-user"}:
            target = store.get_by_identity(f"local:{args.username.strip().lower()}")
            if target is None:
                print("User not found.", file=sys.stderr)
                return 1
            status = "disabled" if args.command == "disable-user" else "active"
            store.set_status(target.user_id, status)
            print(f"User {target.user_id} is now {status}.")
            return 0
        if args.command == "list-users":
            for user in store.list_users():
                print(f"{user.user_id}\t{user.status}\t{user.provider}")
            return 0
    except (UserAlreadyExists, InvalidUserInput, UserError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
