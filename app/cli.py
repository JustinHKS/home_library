"""Admin commands. Users made here are admins; everyone else joins through an invite link.

python -m app.cli create-user alice
python -m app.cli set-password alice
python -m app.cli list-users
python -m app.cli delete-user alice
python -m app.cli seed-genres
python -m app.cli fetch-covers   # retry covers that failed to download
python -m app.cli backup [--keep N] [--pre-update]
python -m app.cli refresh-recommendations [--no-descriptions]
"""

import argparse
import asyncio
import getpass
import sys
from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.errors import UserError
from app.models import Book, User
from app.services.backup import PRE_UPDATE_KEEP, create_backup
from app.services.covers import cache_cover
from app.services.genres import seed_default_genres
from app.services.lookup import make_client
from app.services.recs.pool import RefreshStats
from app.services.users import create_user, get_user, set_password


def prompt_new_password() -> str:
    password = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != password:
        raise UserError("Passwords don't match.")
    return password


def delete_user(db: Session, username: str) -> None:
    user = get_user(db, username)
    if user is None:
        raise UserError(f"No user named '{username.strip().lower()}'.")
    db.delete(user)
    db.commit()


def list_users(db: Session) -> list[str]:
    users = db.scalars(select(User).order_by(User.username))
    return [f"{u.username}{' (admin)' if u.is_admin else ''}" for u in users]


async def fetch_missing_covers(
    session_factory: Callable[[], Session], settings: Settings
) -> tuple[int, int]:
    """Download covers for books that have a cover URL but no stored image. (ok, failed)"""
    with session_factory() as db:
        pending = list(
            db.execute(
                select(Book.id, Book.cover_url_source).where(
                    Book.cover_url_source.is_not(None), Book.cover_path.is_(None)
                )
            )
        )
    ok = 0
    async with make_client() as client:
        for book_id, url in pending:
            if await cache_cover(session_factory, client, settings.data_dir, book_id, url):  # type: ignore[arg-type]
                ok += 1
    return ok, len(pending) - ok


async def _refresh_recommendations(
    session_factory: Callable[[], Session], settings: Settings, descriptions: bool
) -> "RefreshStats":
    from app.services.recs.embed import load_embedder
    from app.services.recs.pool import refresh_pool

    embedder = (
        load_embedder(settings.embedding_model, settings.embedding_model_dir)
        if settings.semantic_search
        else None
    )
    async with make_client() as client:
        with session_factory() as db:
            return await refresh_pool(
                db,
                client,
                embedder,
                descriptions=descriptions,
                progress=lambda m: print("  " + m, flush=True),
            )


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(
    argv: Sequence[str] | None = None,
    session_factory: Callable[[], Session] | None = None,
    password_prompt: Callable[[], str] = prompt_new_password,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create-user", "set-password", "delete-user"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list-users")
    sub.add_parser("seed-genres")
    sub.add_parser("fetch-covers")
    rec = sub.add_parser("refresh-recommendations", help="rebuild the discovery pool")
    rec.add_argument("--no-descriptions", action="store_true", help="skip fetching descriptions")
    backup = sub.add_parser("backup")
    backup.add_argument(
        "--keep", type=_positive_int, help="how many to keep (default 14, or 3 with --pre-update)"
    )
    backup.add_argument(
        "--pre-update",
        action="store_true",
        help="database-only snapshot before a deploy, rotated separately from nightly backups",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    if session_factory is None:
        session_factory = make_sessionmaker(make_engine(settings))
    if args.command == "refresh-recommendations":
        stats = asyncio.run(
            _refresh_recommendations(session_factory, settings, not args.no_descriptions)
        )
        print(
            f"Pool refreshed: {stats.seen} books seen "
            f"({stats.added} new, {stats.updated} updated), "
            f"{stats.described} descriptions, {stats.embedded} embedded, {stats.removed} removed."
        )
        return 0
    if args.command == "backup":
        try:
            keep = args.keep or (PRE_UPDATE_KEEP if args.pre_update else 14)
            result = create_backup(settings.data_dir, keep=keep, pre_update=args.pre_update)
        except (FileNotFoundError, RuntimeError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(
            f"Backed up to {result.database}" + (f" and {result.covers}" if result.covers else "")
        )
        if result.ebooks_added:
            print(f"Added {result.ebooks_added} new ebook files to backups/ebooks/.")
        if result.removed:
            print(f"Removed {len(result.removed)} old backup files.")
        return 0
    if args.command == "fetch-covers":
        ok, failed = asyncio.run(fetch_missing_covers(session_factory, settings))
        print(f"Downloaded {ok} covers; {failed} failed.")
        return 0

    try:
        with session_factory() as db:
            if args.command == "create-user":
                user = create_user(db, args.username, password_prompt(), is_admin=True)
                print(f"Created admin user '{user.username}'.")
            elif args.command == "set-password":
                set_password(db, args.username, password_prompt())
                print(f"Password updated for '{args.username.strip().lower()}'.")
            elif args.command == "delete-user":
                delete_user(db, args.username)
                print(f"Deleted user '{args.username.strip().lower()}'.")
            elif args.command == "list-users":
                print("\n".join(list_users(db)) or "(no users)")
            elif args.command == "seed-genres":
                print(f"Added {seed_default_genres(db)} starter genres.")
    except UserError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
