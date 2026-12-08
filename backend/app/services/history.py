"""Investigation history, kept in a SQLite file on the backend's machine.

Every query is scoped to a user id, so one user can never read or rate
another's investigations. The file uses SQLite's default journal, not WAL, so
a backup is a copy of that one file while no investigation is being saved.
"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from loguru import logger

from app.core.auth import AuthUser
from app.core.config import settings

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "history.db"
BUSY_TIMEOUT_SECONDS = 10
LIST_LIMIT = 10
MAX_NOTE_LENGTH = 2000

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS investigations (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  cluster_context TEXT,
  status TEXT NOT NULL,
  root_cause TEXT,
  confidence REAL,
  diagnosis TEXT NOT NULL,
  feedback TEXT CHECK (feedback IN ('helpful', 'not_helpful')),
  feedback_note TEXT CHECK (length(feedback_note) <= {MAX_NOTE_LENGTH}),
  feedback_at TEXT
);
CREATE INDEX IF NOT EXISTS investigations_user_created_idx
  ON investigations (user_id, created_at DESC);
"""


def database_path() -> Path:
    return Path(settings.HISTORY_DB_PATH).expanduser() if settings.HISTORY_DB_PATH else DEFAULT_PATH


def save_investigation(
    investigation_id: str,
    user: AuthUser,
    context: Optional[str],
    status: str,
    diagnosis: dict,
) -> bool:
    """Insert one history row. Returns True when it was saved.

    Best-effort: a failure is logged but never fails the investigation.
    """
    try:
        with closing(_connect()) as db, db:
            db.execute(
                "INSERT INTO investigations"
                " (id, user_id, created_at, cluster_context, status, root_cause, confidence, diagnosis)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    investigation_id,
                    user.id,
                    _now(),
                    context,
                    status,
                    diagnosis.get("root_cause"),
                    diagnosis.get("confidence"),
                    json.dumps(diagnosis),
                ),
            )
    except sqlite3.Error as exc:
        logger.warning("Could not save investigation {} to history: {}", investigation_id, exc)
        return False
    return True


def list_investigations(user: AuthUser) -> "list[dict]":
    """The user's most recent investigations, newest first, without their diagnoses."""
    with closing(_connect()) as db:
        rows = db.execute(
            "SELECT id, created_at, cluster_context, status, root_cause, confidence FROM investigations"
            " WHERE user_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (user.id, LIST_LIMIT),
        ).fetchall()
    return [dict(row) for row in rows]


def get_investigation(investigation_id: str, user: AuthUser) -> Optional[dict]:
    """One of the user's saved investigations with its diagnosis, or None."""
    with closing(_connect()) as db:
        row = db.execute(
            "SELECT id, created_at, cluster_context, status, root_cause, confidence, diagnosis, feedback, feedback_note"
            " FROM investigations WHERE id = ? AND user_id = ?",
            (investigation_id, user.id),
        ).fetchone()
    return {**dict(row), "diagnosis": json.loads(row["diagnosis"])} if row else None


def save_feedback(investigation_id: str, user: AuthUser, rating: str, note: Optional[str]) -> bool:
    """Save a rating and note on one of the user's investigations. False when they have no such investigation."""
    with closing(_connect()) as db, db:
        updated = db.execute(
            "UPDATE investigations SET feedback = ?, feedback_note = ?, feedback_at = ? WHERE id = ? AND user_id = ?",
            (rating, note, _now(), investigation_id, user.id),
        )
    return updated.rowcount == 1


def save_rating(investigation_id: str, user: AuthUser, rating: str) -> bool:
    """Like save_feedback, but keeps the note that is already there."""
    with closing(_connect()) as db, db:
        updated = db.execute(
            "UPDATE investigations SET feedback = ?, feedback_at = ? WHERE id = ? AND user_id = ?",
            (rating, _now(), investigation_id, user.id),
        )
    return updated.rowcount == 1


def _connect() -> sqlite3.Connection:
    """Open the database, creating it on first use. Raises sqlite3.Error when it can't."""
    path = database_path()
    try:
        # Diagnoses quote logs and events: keep them private to this account.
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            path.touch(mode=0o600)
    except OSError as exc:
        raise sqlite3.OperationalError(f"cannot create {path}: {exc}") from exc
    db = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)
    try:
        db.row_factory = sqlite3.Row
        db.executescript(_SCHEMA)
    except sqlite3.Error:
        db.close()
        raise
    return db


def _now() -> str:
    # Fixed width, so that sorting the text sorts by time.
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
