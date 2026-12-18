"""Short-lived SQLite transactions; the media and model work never holds a DB lock."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import get_args

from .domain import Brief, Episode, GustatorError, Kind, Preview, Segment, Source
from .settings import Settings

STATUSES = ("Unreviewed", "Saved for later", "In progress", "Finished", "Dismissed")
KINDS = get_args(Kind)
ACTIVE = ("Queued", "Capturing", "Transcribing", "Analyzing")
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS library (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, url TEXT, kind TEXT NOT NULL,
    status TEXT NOT NULL, source TEXT, brief TEXT, model TEXT, fingerprint TEXT,
    state TEXT NOT NULL, reason TEXT, episodes TEXT, cost REAL NOT NULL DEFAULT 0,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, elapsed REAL
);
CREATE INDEX IF NOT EXISTS by_url ON library(url);
CREATE INDEX IF NOT EXISTS by_content ON library(fingerprint);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(title, author, content);
CREATE TABLE IF NOT EXISTS speech (
    hash TEXT PRIMARY KEY, segments TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS speech_usage (
    hash TEXT REFERENCES speech(hash), entry INTEGER REFERENCES library(id) ON DELETE CASCADE,
    PRIMARY KEY (hash, entry)
);
CREATE TABLE IF NOT EXISTS length (
    id INTEGER PRIMARY KEY CHECK(id=1), target INTEGER NOT NULL, maximum INTEGER NOT NULL
);
"""


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "library.sqlite3"
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.execute(
                "UPDATE library SET state='Interrupted', reason=? WHERE state IN (?,?,?,?)",
                ("Processing stopped. Check OpenRouter usage before resubmitting.", *ACTIVE),
            )

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def settings(self, base: Settings) -> Settings:
        with self.connect() as db:
            row = db.execute("SELECT target, maximum FROM length").fetchone()
        return base.with_length(*row) if row else base

    def set_length(self, cfg: Settings):
        with self.connect() as db:
            db.execute("REPLACE INTO length VALUES(1,?,?)", (cfg.target_words, cfg.max_words))

    def list(self, query: str | None, kind: str | None, status: str | None) -> list[dict]:
        tokens = re.findall(r"\w+", query) if query else []
        sql = """SELECT id, title, kind, url, status, state, reason, created, brief, model,
                        json_extract(source,'$.author') AS author,
                        json_extract(source,'$.duration') AS duration,
                        json_extract(source,'$.coverage') AS coverage
                 FROM library WHERE 1=1"""
        args = []
        if tokens:
            sql += " AND id IN (SELECT rowid FROM search WHERE search MATCH ?)"
            args.append(" AND ".join(f'"{word}"*' for word in tokens))
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if status:
            sql += " AND status=?"
            args.append(status)
        with self.connect() as db:
            rows = db.execute(sql + " ORDER BY id DESC", args)
            return [
                dict(row) | {"brief": json.loads(row["brief"]) if row["brief"] else None}
                for row in rows
            ]

    def preview_for(self, url: str) -> int | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT id FROM library WHERE url=? AND json_extract(source,'$.coverage')='preview'",
                (url,),
            ).fetchone()
        return row[0] if row else None

    def _decode(self, row: sqlite3.Row) -> dict:
        item = dict(row)
        item["episodes"] = (
            [Episode(**e) for e in json.loads(row["episodes"])] if row["episodes"] else []
        )
        if row["brief"]:
            item["source"] = source = Source.model_validate_json(row["source"])
            schema = Preview if source.coverage == "preview" else Brief
            item["brief"] = schema.model_validate_json(row["brief"])
        return item

    def get(self, key: int) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM library WHERE id=?", (key,)).fetchone()
            return self._decode(row) if row else None

    def reserve(self, title: str, url: str | None, existing: int | None) -> int:
        with self.connect() as db:
            if existing is None:
                row = db.execute(
                    "INSERT INTO library(title,url,kind,status,state) VALUES(?,?,?,?,?)",
                    (title, url, "Text", STATUSES[0], ACTIVE[0]),
                )
                return row.lastrowid
            result = db.execute(
                """UPDATE library SET state=?,reason=NULL,episodes=NULL,cost=0,elapsed=NULL
                   WHERE id=? AND url IS ? AND state NOT IN (?,?,?,?)""",
                (ACTIVE[0], existing, url, *ACTIVE),
            )
            if not result.rowcount:
                raise GustatorError("Entry unavailable or already processing. Check the library.")
            return existing

    def progress(self, key: int, state: str):
        with self.connect() as db:
            db.execute("UPDATE library SET state=? WHERE id=?", (state, key))

    def cost(self, key: int, amount: float):
        with self.connect() as db:
            db.execute("UPDATE library SET cost=? WHERE id=?", (amount, key))

    def fail(self, key: int, reason: str, choices: list[Episode]):
        state = "Choose episode" if choices else "Needs input"
        with self.connect() as db:
            db.execute(
                "UPDATE library SET state=?,reason=?,episodes=? WHERE id=?",
                (state, reason, json.dumps([e.model_dump() for e in choices]), key),
            )

    def status(self, key: int, status: str):
        if status not in STATUSES:
            raise ValueError("Unknown status")
        with self.connect() as db:
            db.execute("UPDATE library SET status=? WHERE id=?", (status, key))

    def delete(self, key: int):
        with self.connect() as db:
            db.execute("DELETE FROM library WHERE id=?", (key,))
            db.execute("DELETE FROM search WHERE rowid=?", (key,))
            db.execute("DELETE FROM speech WHERE hash NOT IN (SELECT hash FROM speech_usage)")

    def remove_examples(self, model: str):
        with self.connect() as db:
            db.execute(
                "DELETE FROM search WHERE rowid IN (SELECT id FROM library WHERE model=?)", (model,)
            )
            db.execute("DELETE FROM library WHERE model=?", (model,))

    def cached(self, fingerprint: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM library WHERE fingerprint=? AND brief IS NOT NULL LIMIT 1",
                (fingerprint,),
            ).fetchone()
            return self._decode(row) if row else None

    def complete(
        self,
        key: int,
        source: Source,
        brief: Brief | Preview,
        fingerprint: str,
        model: str,
        elapsed: float,
    ):
        with self.connect() as db:
            db.execute(
                """UPDATE library SET state='Ready', title=?, kind=?, source=?, brief=?,
                   fingerprint=?, model=?, elapsed=?, reason=NULL, episodes=NULL WHERE id=?""",
                (
                    source.title,
                    source.kind,
                    source.model_dump_json(),
                    brief.model_dump_json(),
                    fingerprint,
                    model,
                    elapsed,
                    key,
                ),
            )
            db.execute("DELETE FROM search WHERE rowid=?", (key,))
            db.execute(
                "INSERT INTO search(rowid,title,author,content) VALUES(?,?,?,?)",
                (key, source.title, source.author, brief.text),
            )

    def speech(self, key: int, digest: str) -> list[Segment] | None:
        with self.connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO speech_usage SELECT hash, ? FROM speech WHERE hash=?",
                (key, digest),
            )
            row = db.execute("SELECT segments FROM speech WHERE hash=?", (digest,)).fetchone()
        return [Segment(**part) for part in json.loads(row[0])] if row else None

    def save_speech(self, key: int, digest: str, parts: list[Segment]):
        with self.connect() as db:
            db.execute(
                "INSERT INTO speech VALUES(?,?)",
                (digest, json.dumps([s.model_dump() for s in parts])),
            )
            db.execute("INSERT INTO speech_usage VALUES(?,?)", (digest, key))
