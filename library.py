"""Content-addressed image files and a small local, identity-free catalogue."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_IMAGE_NAME = re.compile(r"([0-9a-f]{64})\.(png|jpg|gif|webp)\Z")


def image_extension(data: bytes) -> str | None:
    """Recognise supported image signatures without rewriting animated files."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


@dataclass(frozen=True)
class SaveResult:
    status: str
    digest: str = ""
    path: Path | None = None


class MemeLibrary:
    def __init__(
        self,
        root: Path,
        max_bytes: int = 5_000_000_000,
        max_file_bytes: int = 20 * 1024 * 1024,
    ) -> None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        if type(max_file_bytes) is not int or max_file_bytes <= 0:
            raise ValueError("max_file_bytes must be a positive integer")
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.images = self.root / "images"
        self.images.mkdir(exist_ok=True)
        self.database = self.root / "catalog.sqlite3"
        self.max_bytes = max_bytes
        self.max_file_bytes = max_file_bytes
        self._lock = threading.RLock()
        self._check_paths()
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS images ("
                "digest TEXT PRIMARY KEY, extension TEXT NOT NULL, "
                "size INTEGER NOT NULL, created REAL NOT NULL, "
                "favorite INTEGER NOT NULL DEFAULT 0, "
                "tags TEXT NOT NULL DEFAULT '[]', last_used REAL NOT NULL DEFAULT 0)"
            )
        self._recover()

    def _check_paths(self) -> None:
        if self.images.is_symlink() or self.images.resolve() != self.images:
            raise ValueError("image directory must not be a link")
        if self.database.is_symlink():
            raise ValueError("catalogue must not be a link")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._check_paths()
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _regular_file(self, path: Path) -> bool:
        return (
            path.parent == self.images
            and not path.is_symlink()
            and path.is_file()
        )

    def _disk_bytes(self) -> int:
        # Count unindexed or damaged files too; they still occupy this library.
        total = 0
        for path in self.images.iterdir():
            if self._regular_file(path):
                try:
                    total += path.stat().st_size
                except FileNotFoundError:
                    pass
        return total

    def _inspect(self, path: Path) -> tuple[str, str, int] | None:
        match = _IMAGE_NAME.fullmatch(path.name)
        if not match or not self._regular_file(path):
            return None
        try:
            size = path.stat().st_size
            if size > self.max_file_bytes:
                return None
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        digest, extension = match.groups()
        if image_extension(data) != extension:
            return None
        if hashlib.sha256(data).hexdigest() != digest:
            return None
        return digest, extension, size

    def _recover(self) -> None:
        """Recover a file committed before a crash without deleting any image."""
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            valid = {}
            for path in self.images.iterdir():
                info = self._inspect(path)
                if info:
                    valid[info[0]] = info
            for row in db.execute("SELECT digest FROM images").fetchall():
                if row["digest"] not in valid:
                    db.execute("DELETE FROM images WHERE digest = ?", (row["digest"],))
            for digest, extension, size in valid.values():
                db.execute(
                    "INSERT INTO images (digest, extension, size, created) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(digest) DO UPDATE SET extension=excluded.extension, size=excluded.size",
                    (digest, extension, size, time.time()),
                )

    def save(self, data: bytes) -> SaveResult:
        if not isinstance(data, bytes):
            return SaveResult("invalid")
        if len(data) > self.max_file_bytes:
            return SaveResult("oversized")
        extension = image_extension(data)
        if extension is None:
            return SaveResult("invalid")
        digest = hashlib.sha256(data).hexdigest()
        path = self.images / f"{digest}.{extension}"
        temporary: Path | None = None
        with self._lock, self._connect() as db:
            # The DB reservation also serialises separately constructed library objects.
            db.execute("BEGIN IMMEDIATE")
            if path.is_symlink():
                return SaveResult("invalid")
            existing = self._inspect(path)
            if existing:
                self._insert(db, digest, extension, len(data))
                return SaveResult("duplicate", digest, path)
            replaced_bytes = path.stat().st_size if self._regular_file(path) else 0
            if self._disk_bytes() - replaced_bytes + len(data) > self.max_bytes:
                return SaveResult("full", digest)
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", prefix=".part-", dir=self.images, delete=False
                ) as stream:
                    temporary = Path(stream.name)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
                temporary = None
                self._insert(db, digest, extension, len(data))
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        return SaveResult("saved", digest, path)

    @staticmethod
    def _insert(db: sqlite3.Connection, digest: str, extension: str, size: int) -> None:
        db.execute(
            "INSERT INTO images (digest, extension, size, created) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(digest) DO UPDATE SET extension=excluded.extension, size=excluded.size",
            (digest, extension, size, time.time()),
        )

    @staticmethod
    def _validate_digest(digest: str) -> None:
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("invalid image digest")

    def set_favorite(
        self, digest: str, tags: list[str], favorite: bool = True
    ) -> None:
        self._validate_digest(digest)
        if (
            not isinstance(tags, list)
            or len(tags) > 12
            or any(not isinstance(tag, str) or not tag or len(tag) > 40 for tag in tags)
        ):
            raise ValueError("invalid tags")
        tags = list(dict.fromkeys(tags))
        with self._lock, self._connect() as db:
            row = db.execute("SELECT extension FROM images WHERE digest = ?", (digest,)).fetchone()
            if row is None or not self._regular_file(self.images / f"{digest}.{row['extension']}"):
                raise KeyError(digest)
            db.execute(
                "UPDATE images SET favorite = ?, tags = ? WHERE digest = ?",
                (int(bool(favorite)), json.dumps(tags, ensure_ascii=False), digest),
            )

    def favorites(self) -> list[dict]:
        with self._lock, self._connect() as db:
            result = []
            for row in db.execute("SELECT * FROM images WHERE favorite = 1 ORDER BY digest"):
                path = self.images / f"{row['digest']}.{row['extension']}"
                if self._regular_file(path):
                    result.append(
                        {
                            "digest": row["digest"],
                            "path": path,
                            "tags": json.loads(row["tags"]),
                            "last_used": row["last_used"],
                            "favorite": True,
                        }
                    )
            return result

    def pending(self, limit: int = 5, offset: int = 0) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        if type(offset) is not int or offset < 0:
            raise ValueError("offset must be a nonnegative integer")
        with self._lock, self._connect() as db:
            result = []
            existing_count = 0
            for row in db.execute(
                "SELECT digest, extension FROM images WHERE favorite = 0 ORDER BY digest"
            ):
                path = self.images / f"{row['digest']}.{row['extension']}"
                if not self._regular_file(path):
                    continue
                if existing_count >= offset:
                    result.append({"digest": row["digest"], "path": path})
                    if len(result) == limit:
                        break
                existing_count += 1
            return result

    def mark_used(self, digest: str, now: float) -> None:
        self._validate_digest(digest)
        if not isinstance(now, (int, float)) or not math.isfinite(now) or now < 0:
            raise ValueError("invalid usage time")
        with self._lock, self._connect() as db:
            db.execute("UPDATE images SET last_used = ? WHERE digest = ?", (now, digest))

    def stats(self) -> dict:
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT digest, extension, favorite FROM images").fetchall()
            existing = [
                row
                for row in rows
                if self._regular_file(self.images / f"{row['digest']}.{row['extension']}")
            ]
            return {
                "count": len(existing),
                "bytes": self._disk_bytes(),
                "max_bytes": self.max_bytes,
                "favorites": sum(bool(row["favorite"]) for row in existing),
            }
