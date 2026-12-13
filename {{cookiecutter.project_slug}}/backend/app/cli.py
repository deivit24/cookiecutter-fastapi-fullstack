"""Management commands.

python -m app.cli create-superuser --username admin --password secret [--email a@b.c]
python -m app.cli seed
python -m app.cli ensure-bucket
"""

import argparse
import asyncio
import sys
import time

from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import settings
from app.core.db import standalone_session
from app.core.storage import ensure_bucket
from app.wiring import create_superuser, seed_database


async def _create_superuser(username: str, email: str, password: str) -> None:
    async with standalone_session() as session:
        user, created = await create_superuser(session, username, email, password)
    verb = "Created" if created else "Updated existing user as"
    print(f"{verb} superuser '{user.username}' <{user.email}>")


async def _seed() -> None:
    async with standalone_session() as session:
        await seed_database(session)
    print("Database seeded.")


def _ensure_bucket(attempts: int = 30) -> None:
    for attempt in range(1, attempts + 1):
        try:
            ensure_bucket()
            print(f"Bucket '{settings.S3_BUCKET}' is ready.")
            return
        except (BotoCoreError, ClientError) as exc:
            if attempt == attempts:
                raise
            print(f"Waiting for object storage ({exc.__class__.__name__})...")
            time.sleep(1)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    su = sub.add_parser("create-superuser", help="Create (or promote) a superuser")
    su.add_argument("--username", required=True)
    su.add_argument("--password", required=True)
    su.add_argument("--email", default=None)

    sub.add_parser("seed", help="Insert demo data (local environment only)")
    sub.add_parser("ensure-bucket", help="Create the S3 bucket if it is missing")

    args = parser.parse_args(argv)
    if args.command == "create-superuser":
        if len(args.password) < 8:
            sys.exit("Password must be at least 8 characters.")
        email = args.email or f"{args.username}@{{ cookiecutter.domain_name }}"
        asyncio.run(_create_superuser(args.username, email, args.password))
    elif args.command == "seed":
        if settings.ENVIRONMENT != "local":
            sys.exit("Refusing to seed outside the local environment.")
        asyncio.run(_seed())
    elif args.command == "ensure-bucket":
        _ensure_bucket()


if __name__ == "__main__":
    main()
