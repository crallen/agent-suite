"""Links and their visit counts, stored in SQLite."""

import secrets
import sqlite3
import string
from dataclasses import dataclass

SLUG_ALPHABET = string.ascii_lowercase + string.digits
SLUG_LENGTH = 6


@dataclass(frozen=True)
class Link:
    slug: str
    target: str
    owner_id: int
    visits: int


class LinkStore:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS links ("
            " slug TEXT PRIMARY KEY, target TEXT NOT NULL,"
            " owner_id INTEGER NOT NULL, visits INTEGER NOT NULL DEFAULT 0)"
        )

    @classmethod
    def from_url(cls, database_url: str) -> "LinkStore":
        path = database_url.removeprefix("sqlite:///")
        return cls(sqlite3.connect(path, check_same_thread=False))

    def create(self, target: str, owner_id: int) -> Link:
        slug = "".join(secrets.choice(SLUG_ALPHABET) for _ in range(SLUG_LENGTH))
        with self._conn:
            self._conn.execute(
                "INSERT INTO links (slug, target, owner_id) VALUES (?, ?, ?)",
                (slug, target, owner_id),
            )
        return Link(slug, target, owner_id, 0)

    def follow(self, slug: str) -> str | None:
        """Count a visit and return the target, or None for an unknown slug."""
        with self._conn:
            row = self._conn.execute(
                "UPDATE links SET visits = visits + 1 WHERE slug = ? RETURNING target",
                (slug,),
            ).fetchone()
        return row[0] if row else None

    def delete(self, slug: str, owner_id: int) -> bool:
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM links WHERE slug = ? AND owner_id = ?", (slug, owner_id)
            )
        return cursor.rowcount == 1
