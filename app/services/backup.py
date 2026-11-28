"""Backups: a consistent SQLite snapshot plus a tarball of the covers, with rotation.

`sqlite3.Connection.backup()` copies a live database safely (unlike `cp`, which can catch
it mid-write). Run nightly from host cron via `python -m app.cli backup`.
"""

import filecmp
import os
import re
import shutil
import sqlite3
import tarfile
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.models import utcnow

_STAMP = re.compile(r"^library-(\d{8}-\d{6})\.db$")


@dataclass
class BackupResult:
    database: Path
    covers: Path | None
    removed: list[Path]
    ebooks_added: int = 0  # new files copied into the ebook mirror this run


def backup_dir(data_dir: Path) -> Path:
    path = data_dir / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def create_backup(data_dir: Path, keep: int = 14, now: datetime | None = None) -> BackupResult:
    """Write library-<stamp>.db and covers-<stamp>.tar.gz (keeping the newest `keep` sets),
    and add new ebook files to the ebook mirror."""
    if keep < 1:
        raise ValueError("keep must be at least 1")
    source = data_dir / "library.db"
    if not source.is_file():
        raise FileNotFoundError(f"No database at {source}")
    stamp = (now or utcnow()).strftime("%Y%m%d-%H%M%S")
    target_dir = backup_dir(data_dir)

    db_path = target_dir / f"library-{stamp}.db"
    # `with sqlite3.connect()` only commits; `closing` actually releases the file handles.
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(db_path)) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(db_path)) as check:  # fail loudly rather than keep a bad one
        ok = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    if not ok:
        db_path.unlink()
        raise RuntimeError("Backup failed its integrity check")
    # Rotate as soon as the database copy is good, so a later failure can't stop rotation.
    removed = _rotate(target_dir, keep)

    covers_path: Path | None = None
    covers = data_dir / "covers"
    if covers.is_dir():
        covers_path = target_dir / f"covers-{stamp}.tar.gz"
        _tar_covers(covers, covers_path)

    added = mirror_ebooks(data_dir, stamp)
    return BackupResult(db_path, covers_path, removed, added)


def _tar_covers(covers: Path, dest: Path) -> None:
    """Tar the covers, skipping half-written `*.tmp` files and any file that vanishes while
    the archive is written (a cover download can finish mid-backup). Written to a temporary
    name first, so a failure never leaves a truncated tarball behind."""
    partial = dest.with_name(dest.name + ".tmp")
    try:
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(covers, arcname="covers", recursive=False)
            for path in sorted(covers.rglob("*")):
                if path.suffix == ".tmp":
                    continue
                arcname = f"covers/{path.relative_to(covers).as_posix()}"
                try:
                    tar.add(path, arcname=arcname, recursive=False)
                except FileNotFoundError:
                    continue
        os.replace(partial, dest)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def mirror_ebooks(data_dir: Path, stamp: str | None = None) -> int:
    """Copy ebook files that aren't backed up yet into data/backups/ebooks/.

    Uploaded files exist nowhere else, but they never change once stored, so one mirror is
    enough: snapshotting every file into each of the 14 rotated backups would need 14x the
    space. Files are hard-linked when possible (no extra space, yet a deleted ebook is still
    recoverable), otherwise copied. Deleted ebooks stay in the mirror. Half-written uploads
    (`*.tmp`) are skipped. Copy the backups folder off the Pi to survive a dead SD card.

    Book ids can be reused (SQLite hands out max(id)+1 after the newest book is deleted), so
    a new `<id>.<ext>` may clash with a deleted ebook's mirrored copy. The old copy is then
    kept as `<name>.replaced-<stamp>` rather than overwritten.
    """
    stamp = stamp or utcnow().strftime("%Y%m%d-%H%M%S")
    source = data_dir / "ebooks"
    if not source.is_dir():
        return 0
    mirror = backup_dir(data_dir) / "ebooks"
    mirror.mkdir(exist_ok=True)
    added = 0
    for path in source.iterdir():
        if not path.is_file() or path.suffix == ".tmp":
            continue
        target = mirror / path.name
        if target.exists():
            # Same inode (hard link) or identical contents: already backed up.
            if os.path.samefile(path, target) or filecmp.cmp(path, target, shallow=True):
                continue
            target.rename(mirror / f"{path.name}.replaced-{stamp}")
        try:
            os.link(path, target)
        except OSError:  # different file system, or links unsupported
            shutil.copy2(path, target)
        added += 1
    return added


def list_backups(data_dir: Path) -> list[Path]:
    """Database backups, newest first."""
    files = [p for p in backup_dir(data_dir).iterdir() if _STAMP.match(p.name)]
    return sorted(files, key=lambda p: p.name, reverse=True)


def _rotate(target_dir: Path, keep: int) -> list[Path]:
    removed: list[Path] = []
    databases = sorted(
        (p for p in target_dir.iterdir() if _STAMP.match(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    for old in databases[keep:]:
        stamp = old.name.removeprefix("library-").removesuffix(".db")
        for path in (old, target_dir / f"covers-{stamp}.tar.gz"):
            if path.exists():
                path.unlink()
                removed.append(path)
    return removed
