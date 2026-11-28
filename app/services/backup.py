"""Backups: a consistent SQLite snapshot plus a tarball of the covers, with rotation.

`sqlite3.Connection.backup()` copies a live database safely (unlike `cp`, which can catch
it mid-write). Run nightly from host cron via `python -m app.cli backup`.
"""

import re
import sqlite3
import tarfile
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


def backup_dir(data_dir: Path) -> Path:
    path = data_dir / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def create_backup(data_dir: Path, keep: int = 14, now: datetime | None = None) -> BackupResult:
    """Write library-<stamp>.db and covers-<stamp>.tar.gz; keep the newest `keep` sets."""
    if keep < 1:
        raise ValueError("keep must be at least 1")
    source = data_dir / "library.db"
    if not source.is_file():
        raise FileNotFoundError(f"No database at {source}")
    stamp = (now or utcnow()).strftime("%Y%m%d-%H%M%S")
    target_dir = backup_dir(data_dir)

    db_path = target_dir / f"library-{stamp}.db"
    with sqlite3.connect(source) as src, sqlite3.connect(db_path) as dst:
        src.backup(dst)
    with sqlite3.connect(db_path) as check:  # fail loudly rather than keep a broken backup
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            db_path.unlink()
            raise RuntimeError("Backup failed its integrity check")

    covers_path: Path | None = None
    covers = data_dir / "covers"
    if covers.is_dir():
        covers_path = target_dir / f"covers-{stamp}.tar.gz"
        with tarfile.open(covers_path, "w:gz") as tar:
            tar.add(covers, arcname="covers")

    return BackupResult(db_path, covers_path, _rotate(target_dir, keep))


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
