"""Operator CLI: create the first fleet manager, and every user after them.

There is no unauthenticated admin route by design, so the first account is made here.
`python -m backend.app.cli create-user --email … --name … --role fleet_manager` reads the
same DATABASE_URL as the API and refuses an address that already exists.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import select

from .config import Settings
from .db import create_schema, make_engine, make_session_factory
from .models import User
from .security import ROLES, create_user, normalise_email


def create_user_command(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    engine = make_engine(settings.database_url)
    create_schema(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        try:
            email = normalise_email(args.email)
        except ValueError as error:
            print(f"refused: {error}", file=sys.stderr)
            return 2
        existing = session.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if existing is not None:
            print(f"refused: {email} already exists (id={existing.id})", file=sys.stderr)
            return 1
        password = args.password or getpass.getpass("password: ")
        try:
            user = create_user(
                session,
                email=email,
                password=password,
                name=args.name,
                role=args.role,
                phone=args.phone,
                sms_alerts=args.sms_alerts,
            )
        except ValueError as error:
            print(f"refused: {error}", file=sys.stderr)
            return 2
    print(f"created {user.email} as {user.role} (id={user.id})")
    return 0


def list_users_command(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    engine = make_engine(settings.database_url)
    create_schema(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        rows = session.execute(select(User).order_by(User.id)).scalars().all()
    for row in rows:
        print(f"{row.id}\t{row.email}\t{row.role}\t{'active' if row.active else 'inactive'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-user", help="add a driver, dispatcher or fleet manager")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--role", required=True, choices=list(ROLES))
    create.add_argument("--password", help="omit to be prompted; a password on the command line")
    create.add_argument("--phone", default=None)
    create.add_argument("--sms-alerts", action="store_true")
    create.set_defaults(handler=create_user_command)
    listing = commands.add_parser("list-users", help="print every account and its role")
    listing.set_defaults(handler=list_users_command)

    args = parser.parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":  # pragma: no cover - the console entry point
    raise SystemExit(main())
