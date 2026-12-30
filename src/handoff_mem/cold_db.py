"""Zero-daemon single-file SQLite WAL + FTS5 state-machine cold memory vault."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

VALID_KINDS = ("decision", "dead_end", "preference", "fact", "handoff")
VALID_STATUSES = ("active", "superseded", "retracted", "expired")

DEFAULT_HALF_LIFE_DAYS: Dict[str, float] = {
    "decision": 180.0,
    "dead_end": 365.0,
    "preference": 180.0,
    "fact": 30.0,
    "handoff": 14.0,
}

# Patterns that should never enter long-term cold memory
SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("openai_or_anthropic_key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{15,}\b")),
)


def detect_secrets(text: str) -> List[str]:
    """Return list of matched secret pattern names found in text."""
    hits: List[str] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(name)
    return hits


@dataclass
class LedgerItem:
    """A single versioned record in the state-machine cold vault."""

    id: int
    kind: str
    status: str
    supersedes_id: Optional[int]
    scope: str
    topic_key: str
    title: str
    body: str
    importance: int
    half_life_days: float
    created_at: int
    updated_at: int
    expires_at: Optional[int]
    receipt_refs: List[str] = field(default_factory=list)
    approved_by: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    score: float = 0.0
    superseded_by: Optional[int] = None

    @property
    def display_title(self) -> str:
        prefix = "[DEAD_END / 禁区] " if self.kind == "dead_end" else ""
        status_tag = "" if self.status == "active" else f" [{self.status.upper()}]"
        return f"{prefix}{self.title}{status_tag}"

    def to_index_dict(self) -> Dict[str, Any]:
        """Compact L1 progressive-disclosure representation."""
        est_detail_tokens = max(20, (len(self.title) + len(self.body)) // 3)
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "scope": self.scope,
            "topic_key": self.topic_key,
            "title": self.display_title,
            "importance": self.importance,
            "supersedes_id": self.supersedes_id,
            "receipt_refs": self.receipt_refs,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "score": round(self.score, 4),
            "est_detail_tokens": est_detail_tokens,
        }

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["display_title"] = self.display_title
        return data


@dataclass
class IntegrityReport:
    """Result of verifying ColdDB SQLite + FTS5 + state-machine consistency."""

    ok: bool
    checks: Dict[str, bool] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    stats: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS ledger_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL CHECK (kind IN ('decision', 'dead_end', 'preference', 'fact', 'handoff')),
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'retracted', 'expired')),
    supersedes_id   INTEGER REFERENCES ledger_items(id),
    scope           TEXT NOT NULL DEFAULT 'default',
    topic_key       TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL,
    body            TEXT NOT NULL,
    importance      INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    half_life_days  REAL NOT NULL DEFAULT 30.0 CHECK (half_life_days > 0),
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL,
    expires_at      INTEGER,
    receipt_refs    TEXT NOT NULL DEFAULT '[]',
    approved_by     TEXT NOT NULL DEFAULT '',
    metadata_json   TEXT NOT NULL DEFAULT '{}',
    CHECK (length(trim(scope)) > 0),
    CHECK (length(trim(title)) > 0),
    CHECK (length(trim(body)) > 0),
    CHECK (supersedes_id IS NULL OR supersedes_id <> id)
);

CREATE INDEX IF NOT EXISTS ix_ledger_active_lookup
ON ledger_items(scope, status, kind, created_at DESC);

CREATE INDEX IF NOT EXISTS ix_ledger_topic
ON ledger_items(scope, topic_key, status);

CREATE UNIQUE INDEX IF NOT EXISTS ux_ledger_one_successor
ON ledger_items(supersedes_id)
WHERE supersedes_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_ledger_expires
ON ledger_items(expires_at)
WHERE expires_at IS NOT NULL;

CREATE VIRTUAL TABLE IF NOT EXISTS ledger_fts USING fts5(
    title,
    body,
    topic_key,
    scope,
    content='ledger_items',
    content_rowid='id',
    tokenize='unicode61'
);

-- Column-restricted triggers prevent write amplification when only status/updated_at changes.
CREATE TRIGGER IF NOT EXISTS trg_ledger_fts_insert
AFTER INSERT ON ledger_items
BEGIN
    INSERT INTO ledger_fts(rowid, title, body, topic_key, scope)
    VALUES (NEW.id, NEW.title, NEW.body, NEW.topic_key, NEW.scope);
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_fts_update
AFTER UPDATE OF title, body, topic_key, scope ON ledger_items
BEGIN
    INSERT INTO ledger_fts(ledger_fts, rowid, title, body, topic_key, scope)
    VALUES ('delete', OLD.id, OLD.title, OLD.body, OLD.topic_key, OLD.scope);
    INSERT INTO ledger_fts(rowid, title, body, topic_key, scope)
    VALUES (NEW.id, NEW.title, NEW.body, NEW.topic_key, NEW.scope);
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_fts_delete
AFTER DELETE ON ledger_items
BEGIN
    INSERT INTO ledger_fts(ledger_fts, rowid, title, body, topic_key, scope)
    VALUES ('delete', OLD.id, OLD.title, OLD.body, OLD.topic_key, OLD.scope);
END;

CREATE TABLE IF NOT EXISTS handoff_records (
    handoff_id      TEXT PRIMARY KEY,
    scope           TEXT NOT NULL,
    task_id         TEXT NOT NULL,
    role            TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    source_session  TEXT NOT NULL,
    snapshot_path   TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    line_count      INTEGER NOT NULL CHECK (line_count BETWEEN 1 AND 150),
    byte_count      INTEGER NOT NULL CHECK (byte_count BETWEEN 1 AND 12288),
    ledger_item_id  INTEGER REFERENCES ledger_items(id),
    created_at      INTEGER NOT NULL,
    UNIQUE(scope, task_id, revision)
);

CREATE TABLE IF NOT EXISTS handoff_heads (
    scope               TEXT NOT NULL,
    task_id             TEXT NOT NULL,
    current_handoff_id  TEXT NOT NULL REFERENCES handoff_records(handoff_id),
    revision            INTEGER NOT NULL CHECK (revision >= 1),
    snapshot_path       TEXT NOT NULL,
    snapshot_sha256     TEXT NOT NULL,
    updated_at          INTEGER NOT NULL,
    PRIMARY KEY (scope, task_id)
);

CREATE TABLE IF NOT EXISTS handoff_sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    handoff_id      TEXT NOT NULL,
    source_session  TEXT NOT NULL DEFAULT '',
    target_session  TEXT NOT NULL,
    workspace       TEXT NOT NULL DEFAULT '',
    scope           TEXT NOT NULL DEFAULT 'default',
    role            TEXT NOT NULL DEFAULT 'unresolved',
    task_id         TEXT NOT NULL DEFAULT '',
    created_at      INTEGER NOT NULL,
    UNIQUE(target_session)
);

CREATE INDEX IF NOT EXISTS ix_handoff_sessions_target
ON handoff_sessions(target_session);

CREATE INDEX IF NOT EXISTS ix_handoff_sessions_handoff
ON handoff_sessions(handoff_id);
"""


_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_ALNUM_RE = re.compile(r"[A-Za-z0-9_.-]+")


def _extract_query_terms(query: str) -> Tuple[List[str], List[str]]:
    """Split user query into safe FTS5 terms and substring-matching terms (CJK-friendly)."""
    raw = (query or "").strip()
    if not raw:
        return [], []

    fts_terms: List[str] = []
    sub_terms: List[str] = []
    seen_fts = set()
    seen_sub = set()

    for token in _ALNUM_RE.findall(raw):
        low = token.lower()
        if low not in seen_fts:
            seen_fts.add(low)
            fts_terms.append(token)
        if len(low) >= 2 and low not in seen_sub:
            seen_sub.add(low)
            sub_terms.append(token)

    for chunk in _CJK_RE.findall(raw):
        if chunk not in seen_fts:
            seen_fts.add(chunk)
            fts_terms.append(chunk)
        if chunk not in seen_sub:
            seen_sub.add(chunk)
            sub_terms.append(chunk)
        # Add 2-char CJK bigrams so phrases like "信息密度规范" match "信息密度"
        if len(chunk) >= 3:
            for i in range(len(chunk) - 1):
                bg = chunk[i : i + 2]
                if bg not in seen_sub:
                    seen_sub.add(bg)
                    sub_terms.append(bg)

    return fts_terms, sub_terms


def _escape_fts_term(term: str) -> str:
    """Wrap any term safely in FTS5 double quotes."""
    escaped = term.replace('"', '""')
    return f'"{escaped}"'


def _escape_like(term: str) -> str:
    """Escape SQL LIKE metacharacters using backslash."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ColdDB:
    """Single-file SQLite WAL + FTS5 state-machine cold memory database."""

    def __init__(self, db_path: Union[str, Path]) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = self._open_connection()
        self.init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        if str(self.db_path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def init_schema(self) -> None:
        self._conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> "ColdDB":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _row_to_item(
        self,
        row: sqlite3.Row,
        *,
        score: float = 0.0,
        superseded_by: Optional[int] = None,
    ) -> LedgerItem:
        try:
            receipt_refs = json.loads(row["receipt_refs"] or "[]")
        except json.JSONDecodeError:
            receipt_refs = []
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        return LedgerItem(
            id=int(row["id"]),
            kind=str(row["kind"]),
            status=str(row["status"]),
            supersedes_id=int(row["supersedes_id"]) if row["supersedes_id"] is not None else None,
            scope=str(row["scope"]),
            topic_key=str(row["topic_key"]),
            title=str(row["title"]),
            body=str(row["body"]),
            importance=int(row["importance"]),
            half_life_days=float(row["half_life_days"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
            expires_at=int(row["expires_at"]) if row["expires_at"] is not None else None,
            receipt_refs=list(receipt_refs),
            approved_by=str(row["approved_by"] or ""),
            metadata=dict(metadata),
            score=float(score),
            superseded_by=superseded_by,
        )

    def record(
        self,
        *,
        kind: str,
        title: str,
        body: str,
        scope: str = "default",
        topic_key: str = "",
        importance: int = 3,
        half_life_days: Optional[float] = None,
        expires_at: Optional[int] = None,
        ttl_sec: Optional[int] = None,
        receipt_refs: Optional[Sequence[str]] = None,
        supersedes_id: Optional[int] = None,
        approved_by: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        now: Optional[int] = None,
        reject_secrets: bool = True,
    ) -> LedgerItem:
        """Insert a new active record; if supersedes_id is given, atomically supersede old item."""
        if kind not in VALID_KINDS:
            raise ValueError(f"Invalid kind {kind!r}; expected one of {VALID_KINDS}")
        if not title or not title.strip():
            raise ValueError("title must be non-empty")
        if not body or not body.strip():
            raise ValueError("body must be non-empty")
        if not scope or not scope.strip():
            raise ValueError("scope must be non-empty")
        if not (1 <= int(importance) <= 5):
            raise ValueError("importance must be between 1 and 5")

        if reject_secrets:
            found = detect_secrets(f"{title}\n{body}")
            if found:
                raise ValueError(
                    f"Refusing to persist potential plaintext secret in cold memory: {', '.join(found)}"
                )

        ts = int(now if now is not None else time.time())
        eff_half_life = float(
            half_life_days if half_life_days is not None else DEFAULT_HALF_LIFE_DAYS[kind]
        )
        eff_expires = expires_at
        if eff_expires is None and ttl_sec is not None:
            eff_expires = ts + int(ttl_sec)

        refs_json = json.dumps(list(receipt_refs or []), ensure_ascii=False)
        meta_json = json.dumps(dict(metadata or {}), ensure_ascii=False)

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            if supersedes_id is not None:
                old = self._conn.execute(
                    "SELECT id, status FROM ledger_items WHERE id = ?",
                    (int(supersedes_id),),
                ).fetchone()
                if old is None:
                    raise ValueError(f"Cannot supersede non-existent item id={supersedes_id}")
                if old["status"] != "active":
                    raise ValueError(
                        f"Item id={supersedes_id} has status={old['status']!r} (must be 'active' to supersede)."
                    )
                upd = self._conn.execute(
                    "UPDATE ledger_items SET status = 'superseded', updated_at = ? WHERE id = ? AND status = 'active'",
                    (ts, int(supersedes_id)),
                )
                if upd.rowcount != 1:
                    raise ValueError(
                        f"CAS conflict: item id={supersedes_id} is no longer active."
                    )

            cur = self._conn.execute(
                """
                INSERT INTO ledger_items (
                    kind, status, supersedes_id, scope, topic_key, title, body,
                    importance, half_life_days, created_at, updated_at, expires_at,
                    receipt_refs, approved_by, metadata_json
                )
                VALUES (?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    kind,
                    int(supersedes_id) if supersedes_id is not None else None,
                    scope.strip(),
                    topic_key.strip(),
                    title.strip(),
                    body.strip(),
                    int(importance),
                    eff_half_life,
                    ts,
                    ts,
                    eff_expires,
                    refs_json,
                    approved_by.strip(),
                    meta_json,
                ),
            )
            new_id = int(cur.lastrowid)
            row = self._conn.execute(
                "SELECT * FROM ledger_items WHERE id = ?", (new_id,)
            ).fetchone()
            self._conn.execute("COMMIT")
            return self._row_to_item(row)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def supersede(
        self,
        old_id: int,
        *,
        title: str,
        body: str,
        kind: Optional[str] = None,
        scope: Optional[str] = None,
        topic_key: Optional[str] = None,
        importance: Optional[int] = None,
        half_life_days: Optional[float] = None,
        expires_at: Optional[int] = None,
        ttl_sec: Optional[int] = None,
        receipt_refs: Optional[Sequence[str]] = None,
        approved_by: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        now: Optional[int] = None,
    ) -> LedgerItem:
        """Atomically mark old_id as superseded and insert its replacement linked via supersedes_id."""
        old = self.get_item(old_id)
        if old is None:
            raise ValueError(f"Item id={old_id} not found")
        return self.record(
            kind=kind or old.kind,
            title=title,
            body=body,
            scope=scope or old.scope,
            topic_key=old.topic_key if topic_key is None else topic_key,
            importance=old.importance if importance is None else importance,
            half_life_days=old.half_life_days if half_life_days is None else half_life_days,
            expires_at=expires_at,
            ttl_sec=ttl_sec,
            receipt_refs=receipt_refs if receipt_refs is not None else old.receipt_refs,
            supersedes_id=old.id,
            approved_by=old.approved_by if approved_by is None else approved_by,
            metadata=metadata,
            now=now,
        )

    def retract(self, item_id: int, *, reason: str = "", now: Optional[int] = None) -> LedgerItem:
        """Retract an active record so it no longer appears in default searches."""
        ts = int(now if now is not None else time.time())
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT * FROM ledger_items WHERE id = ?", (int(item_id),)
            ).fetchone()
            if row is None:
                raise ValueError(f"Item id={item_id} not found")
            if row["status"] != "active":
                raise ValueError(
                    f"Cannot retract item id={item_id} with status={row['status']!r} (must be 'active')."
                )
            meta = json.loads(row["metadata_json"] or "{}")
            if reason:
                meta["retract_reason"] = reason
            upd = self._conn.execute(
                "UPDATE ledger_items SET status = 'retracted', updated_at = ?, metadata_json = ? "
                "WHERE id = ? AND status = 'active'",
                (ts, json.dumps(meta, ensure_ascii=False), int(item_id)),
            )
            if upd.rowcount != 1:
                raise ValueError(f"CAS conflict: item id={item_id} is no longer active.")
            updated = self._conn.execute(
                "SELECT * FROM ledger_items WHERE id = ?", (int(item_id),)
            ).fetchone()
            self._conn.execute("COMMIT")
            return self._row_to_item(updated)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def expire_stale(self, *, now: Optional[int] = None) -> int:
        """Transition expired active items to status='expired'. Returns count updated."""
        ts = int(now if now is not None else time.time())
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                """
                UPDATE ledger_items
                SET status = 'expired', updated_at = ?
                WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= ?
                """,
                (ts, ts),
            )
            count = int(cur.rowcount)
            self._conn.execute("COMMIT")
            return count
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def get_item(self, item_id: int) -> Optional[LedgerItem]:
        """Retrieve a single item with its successor ID (if superseded)."""
        row = self._conn.execute(
            "SELECT * FROM ledger_items WHERE id = ?", (int(item_id),)
        ).fetchone()
        if row is None:
            return None
        succ = self._conn.execute(
            "SELECT id FROM ledger_items WHERE supersedes_id = ? LIMIT 1", (int(item_id),)
        ).fetchone()
        return self._row_to_item(
            row, superseded_by=int(succ["id"]) if succ is not None else None
        )

    def get_details(self, item_ids: Iterable[int]) -> List[LedgerItem]:
        """Batch-fetch L2 full details preserving caller order."""
        items: List[LedgerItem] = []
        for iid in item_ids:
            item = self.get_item(int(iid))
            if item is not None:
                items.append(item)
        return items

    def get_lineage(self, item_id: int) -> List[LedgerItem]:
        """Return full chronological version chain containing item_id (oldest -> newest)."""
        current = self.get_item(item_id)
        if current is None:
            return []
        visited = {current.id}
        # Walk backwards to root
        root = current
        while root.supersedes_id is not None and root.supersedes_id not in visited:
            prev = self.get_item(root.supersedes_id)
            if prev is None:
                break
            visited.add(prev.id)
            root = prev
        # Walk forward from root
        chain = [root]
        seen = {root.id}
        node = root
        while node.superseded_by is not None and node.superseded_by not in seen:
            nxt = self.get_item(node.superseded_by)
            if nxt is None:
                break
            seen.add(nxt.id)
            chain.append(nxt)
            node = nxt
        return chain

    def _compute_decay(self, created_at: int, half_life_days: float, now_ts: int) -> float:
        age_days = max(0.0, float(now_ts - created_at) / 86400.0)
        hl = max(0.5, float(half_life_days))
        return math.pow(0.5, age_days / hl)

    def search(
        self,
        query: str = "",
        *,
        scope: Optional[str] = None,
        kinds: Optional[Sequence[str]] = None,
        topic_key: Optional[str] = None,
        include_history: bool = False,
        limit: int = 10,
        now: Optional[int] = None,
    ) -> List[LedgerItem]:
        """Search cold memory with hard active/expiry/supersession filters + time decay.

        Hybrid retrieval combines FTS5 (unicode61) with safe LIKE substring fallback
        so Chinese short words and mixed CJK/English queries never suffer recall loss.
        """
        ts = int(now if now is not None else time.time())
        lim = max(1, int(limit))

        base_filters: List[str] = []
        base_params: List[Any] = []

        if not include_history:
            base_filters.append("l.status = 'active'")
            base_filters.append("(l.expires_at IS NULL OR l.expires_at > ?)")
            base_params.append(ts)
            base_filters.append(
                "NOT EXISTS (SELECT 1 FROM ledger_items newer WHERE newer.supersedes_id = l.id)"
            )

        if scope:
            base_filters.append("l.scope = ?")
            base_params.append(scope)

        if topic_key:
            base_filters.append("l.topic_key = ?")
            base_params.append(topic_key)

        if kinds:
            valid = [k for k in kinds if k in VALID_KINDS]
            if valid:
                placeholders = ",".join("?" for _ in valid)
                base_filters.append(f"l.kind IN ({placeholders})")
                base_params.extend(valid)

        where_sql = (" AND ".join(base_filters)) if base_filters else "1=1"

        # Empty query -> list latest active items ranked by importance & time decay
        if not (query or "").strip():
            rows = self._conn.execute(
                f"SELECT l.* FROM ledger_items l WHERE {where_sql} ORDER BY l.created_at DESC, l.id DESC LIMIT ?",
                (*base_params, lim * 3),
            ).fetchall()
            scored: List[LedgerItem] = []
            for row in rows:
                imp_boost = 1.0 + (int(row["importance"]) - 1) * 0.15
                decay = self._compute_decay(int(row["created_at"]), float(row["half_life_days"]), ts)
                scored.append(self._row_to_item(row, score=imp_boost * decay))
            scored.sort(key=lambda it: (it.score, it.created_at, it.id), reverse=True)
            return scored[:lim]

        fts_terms, sub_terms = _extract_query_terms(query)
        candidates: Dict[int, Tuple[sqlite3.Row, float]] = {}

        # 1. FTS5 BM25 leg (fast English & exact unicode61 token matching)
        if fts_terms:
            fts_expr = " OR ".join(_escape_fts_term(t) for t in fts_terms)
            try:
                fts_rows = self._conn.execute(
                    f"""
                    SELECT l.*, bm25(ledger_fts, 6.0, 2.0, 4.0, 1.0) AS rank_val
                    FROM ledger_fts
                    JOIN ledger_items l ON l.id = ledger_fts.rowid
                    WHERE ledger_fts MATCH ? AND {where_sql}
                    ORDER BY rank_val ASC
                    LIMIT ?
                    """,
                    (fts_expr, *base_params, lim * 5),
                ).fetchall()
                for row in fts_rows:
                    bm25_pos = max(0.25, -float(row["rank_val"]))
                    candidates[int(row["id"])] = (row, bm25_pos)
            except sqlite3.OperationalError:
                # Fallback cleanly to substring leg if FTS5 rejects any unusual syntax
                pass

        # 2. Safe LIKE substring hybrid leg (guarantees Chinese short-word & CJK recall)
        if sub_terms:
            like_clauses: List[str] = []
            like_params: List[Any] = []
            for term in sub_terms[:16]:
                pat = f"%{_escape_like(term)}%"
                like_clauses.append(
                    "(l.title LIKE ? ESCAPE '\\' OR l.body LIKE ? ESCAPE '\\' OR l.topic_key LIKE ? ESCAPE '\\')"
                )
                like_params.extend([pat, pat, pat])
            like_sql = " OR ".join(like_clauses)
            sub_rows = self._conn.execute(
                f"""
                SELECT l.* FROM ledger_items l
                WHERE ({like_sql}) AND {where_sql}
                LIMIT ?
                """,
                (*like_params, *base_params, lim * 5),
            ).fetchall()
            for row in sub_rows:
                iid = int(row["id"])
                title_l = str(row["title"]).lower()
                body_l = str(row["body"]).lower()
                topic_l = str(row["topic_key"]).lower()
                sub_score = 0.0
                for term in sub_terms[:16]:
                    tl = term.lower()
                    if tl in topic_l:
                        sub_score += 3.0
                    if tl in title_l:
                        sub_score += 2.5
                    if tl in body_l:
                        sub_score += 1.2
                prev = candidates.get(iid)
                if prev is None:
                    candidates[iid] = (row, max(0.3, sub_score))
                else:
                    candidates[iid] = (row, prev[1] + sub_score * 0.6)

        # 3. Final scoring with importance + exponential half-life time decay
        results: List[LedgerItem] = []
        for row, rel_score in candidates.values():
            imp_boost = 1.0 + (int(row["importance"]) - 1) * 0.15
            decay = self._compute_decay(int(row["created_at"]), float(row["half_life_days"]), ts)
            # Slight boost for active records over history when include_history=True
            status_mult = 1.0 if row["status"] == "active" else 0.75
            final_score = rel_score * imp_boost * decay * status_mult
            results.append(self._row_to_item(row, score=final_score))

        results.sort(key=lambda it: (it.score, it.created_at, it.id), reverse=True)
        return results[:lim]

    def get_handoff_head(self, scope: str, task_id: str) -> Optional[Dict[str, Any]]:
        """Return authoritative handoff head metadata for (scope, task_id), or None."""
        row = self._conn.execute(
            "SELECT * FROM handoff_heads WHERE scope = ? AND task_id = ?",
            (scope.strip(), task_id.strip()),
        ).fetchone()
        if row is None:
            return None
        return {
            "scope": str(row["scope"]),
            "task_id": str(row["task_id"]),
            "current_handoff_id": str(row["current_handoff_id"]),
            "revision": int(row["revision"]),
            "snapshot_path": str(row["snapshot_path"]),
            "snapshot_sha256": str(row["snapshot_sha256"]),
            "updated_at": int(row["updated_at"]),
        }

    def get_handoff_record(self, handoff_id: str) -> Optional[Dict[str, Any]]:
        """Look up a published handoff record by handoff_id."""
        hid = (handoff_id or "").strip()
        if not hid:
            return None
        row = self._conn.execute(
            "SELECT * FROM handoff_records WHERE handoff_id = ?",
            (hid,),
        ).fetchone()
        if row is None:
            return None
        return {
            "handoff_id": str(row["handoff_id"]),
            "scope": str(row["scope"]),
            "task_id": str(row["task_id"]),
            "role": str(row["role"]),
            "revision": int(row["revision"]),
            "source_session": str(row["source_session"]),
            "snapshot_path": str(row["snapshot_path"]),
            "snapshot_sha256": str(row["snapshot_sha256"]),
            "line_count": int(row["line_count"]),
            "byte_count": int(row["byte_count"]),
            "ledger_item_id": int(row["ledger_item_id"]) if row["ledger_item_id"] is not None else None,
            "created_at": int(row["created_at"]),
        }

    def bind_handoff_session(
        self,
        *,
        handoff_id: str,
        target_session: str,
        source_session: str = "",
        workspace: str = "",
        scope: str = "",
        role: str = "",
        task_id: str = "",
        now: Optional[int] = None,
        allow_self_bind: bool = False,
    ) -> Dict[str, Any]:
        """Persist target_session <-> handoff_id <-> (scope, role, task_id) binding atomically.

        When scope/role/task_id/source_session are omitted, backfills from `handoff_records` by `handoff_id`.
        Refuses self-binding (target_session == source_session) and invalid role names by default.
        """
        hid = (handoff_id or "").strip()
        tsid = (target_session or "").strip()
        if not hid:
            raise ValueError("handoff_id must be non-empty when binding a takeover session.")
        if not tsid:
            raise ValueError("target_session must be non-empty when binding a takeover session.")

        rec = self.get_handoff_record(hid)
        eff_source = (source_session or "").strip() or (rec["source_session"] if rec else "")
        eff_scope = (scope or "").strip() or (rec["scope"] if rec else "")
        eff_role = (role or "").strip().lower() or (rec["role"].lower() if rec else "")
        eff_task = (task_id or "").strip() or (rec["task_id"] if rec else "")
        eff_ws = (workspace or "").strip()

        if eff_source and tsid == eff_source and not allow_self_bind:
            raise ValueError(
                f"Refusing self-bind: target_session {tsid!r} equals source_session {eff_source!r}."
            )

        if not eff_scope:
            if rec is None:
                raise ValueError(
                    f"Handoff record {hid!r} not found in ColdDB; pass --scope and --role (or --snapshot) explicitly."
                )
            eff_scope = "default"
        if not eff_role:
            eff_role = "unresolved"
        elif eff_role != "unresolved":
            from handoff_mem.policy import resolve_role_name

            eff_role = resolve_role_name(eff_role)

        ts = int(now if now is not None else time.time())
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO handoff_sessions (
                    handoff_id, source_session, target_session, workspace,
                    scope, role, task_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_session) DO UPDATE SET
                    handoff_id = excluded.handoff_id,
                    source_session = excluded.source_session,
                    workspace = CASE WHEN excluded.workspace <> '' THEN excluded.workspace ELSE handoff_sessions.workspace END,
                    scope = excluded.scope,
                    role = excluded.role,
                    task_id = excluded.task_id,
                    created_at = excluded.created_at
                """,
                (hid, eff_source, tsid, eff_ws, eff_scope, eff_role, eff_task, ts),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

        return {
            "handoff_id": hid,
            "source_session": eff_source,
            "target_session": tsid,
            "workspace": eff_ws,
            "scope": eff_scope,
            "role": eff_role,
            "task_id": eff_task,
            "created_at": ts,
            "match_kind": "target_session",
        }

    def get_session_binding(
        self,
        session_id: str,
        *,
        include_source_fallback: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Look up session identity binding, strictly preferring `handoff_sessions.target_session`."""
        sid = (session_id or "").strip()
        if not sid:
            return None
        row = self._conn.execute(
            """
            SELECT handoff_id, source_session, target_session, workspace, scope, role, task_id, created_at
            FROM handoff_sessions
            WHERE target_session = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (sid,),
        ).fetchone()
        if row is not None:
            return {
                "handoff_id": str(row["handoff_id"]),
                "source_session": str(row["source_session"]),
                "target_session": str(row["target_session"]),
                "workspace": str(row["workspace"]),
                "scope": str(row["scope"]),
                "role": str(row["role"]),
                "task_id": str(row["task_id"]),
                "created_at": int(row["created_at"]),
                "match_kind": "target_session",
            }
        if include_source_fallback:
            srow = self._conn.execute(
                """
                SELECT handoff_id, source_session, scope, role, task_id, created_at
                FROM handoff_records
                WHERE source_session = ?
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (sid,),
            ).fetchone()
            if srow is not None:
                return {
                    "handoff_id": str(srow["handoff_id"]),
                    "source_session": str(srow["source_session"]),
                    "target_session": "",
                    "workspace": "",
                    "scope": str(srow["scope"]),
                    "role": str(srow["role"]),
                    "task_id": str(srow["task_id"]),
                    "created_at": int(srow["created_at"]),
                    "match_kind": "source_session",
                }
        return None

    def list_active_scopes(self, *, now: Optional[int] = None) -> List[str]:
        """Return all distinct scopes with active, non-expired, non-superseded items (no row limit)."""
        ts = int(now if now is not None else time.time())
        rows = self._conn.execute(
            """
            SELECT DISTINCT l.scope FROM ledger_items l
            WHERE l.status = 'active'
              AND (l.expires_at IS NULL OR l.expires_at > ?)
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_items newer WHERE newer.supersedes_id = l.id
              )
            ORDER BY l.scope ASC
            """,
            (ts,),
        ).fetchall()
        return [str(r["scope"] or "default") for r in rows]

    def list_active_constraints(
        self,
        scope: str,
        *,
        min_decision_importance: int = 4,
        limit: int = 50,
        now: Optional[int] = None,
    ) -> List[LedgerItem]:
        """Return active, non-expired dead_ends and high-importance decisions in `scope` for constraint reconciliation."""
        ts = int(now if now is not None else time.time())
        sc = (scope or "").strip()
        if not sc:
            return []
        rows = self._conn.execute(
            """
            SELECT * FROM ledger_items
            WHERE scope = ?
              AND status = 'active'
              AND (expires_at IS NULL OR expires_at > ?)
              AND (
                  kind = 'dead_end'
                  OR (kind = 'decision' AND importance >= ?)
              )
            ORDER BY CASE kind WHEN 'dead_end' THEN 0 ELSE 1 END, importance DESC, created_at DESC
            LIMIT ?
            """,
            (sc, ts, int(min_decision_importance), int(limit)),
        ).fetchall()
        return [self._row_to_item(r) for r in rows]

    def next_handoff_revision(self, scope: str, task_id: str) -> int:
        """Return MAX(revision) + 1 across handoff_heads and handoff_records for (scope, task_id)."""
        s, t = scope.strip(), task_id.strip()
        row = self._conn.execute(
            """
            SELECT MAX(rev) AS max_rev FROM (
                SELECT COALESCE(MAX(revision), 0) AS rev FROM handoff_records WHERE scope = ? AND task_id = ?
                UNION ALL
                SELECT COALESCE(MAX(revision), 0) AS rev FROM handoff_heads WHERE scope = ? AND task_id = ?
            )
            """,
            (s, t, s, t),
        ).fetchone()
        return int(row["max_rev"]) + 1 if row is not None and row["max_rev"] is not None else 1

    def record_handoff_tx(
        self,
        *,
        handoff_id: str,
        scope: str,
        task_id: str,
        role: str,
        revision: int,
        source_session: str,
        snapshot_path: str,
        snapshot_sha256: str,
        line_count: int,
        byte_count: int,
        summary_title: str,
        summary_body: str,
        receipt_refs: Optional[Sequence[str]] = None,
        extra_records: Optional[Sequence[Dict[str, Any]]] = None,
        now: Optional[int] = None,
        reject_secrets: bool = True,
    ) -> Tuple[int, List[int]]:
        """Atomically write handoff record + handoff ledger item + approved extra ledger items."""
        ts = int(now if now is not None else time.time())
        if reject_secrets:
            summary_secrets = detect_secrets(f"{summary_title}\n{summary_body}")
            if summary_secrets:
                raise ValueError(
                    f"Refusing to persist potential plaintext secret in handoff summary: {', '.join(summary_secrets)}"
                )

        # Pre-validate all extra_records with the exact same rigor as record()
        validated_extras: List[Dict[str, Any]] = []
        for rec in extra_records or []:
            rec_kind = str(rec.get("kind", "decision"))
            if rec_kind not in VALID_KINDS:
                raise ValueError(f"Invalid kind {rec_kind!r} in extra_records; expected one of {VALID_KINDS}")
            rec_title = str(rec.get("title", "")).strip()
            rec_body = str(rec.get("body", "")).strip()
            rec_scope = str(rec.get("scope", scope)).strip()
            if not rec_title or not rec_body or not rec_scope:
                raise ValueError("extra_records items require non-empty scope, title, and body")
            rec_importance = int(rec.get("importance", 4))
            if not (1 <= rec_importance <= 5):
                raise ValueError("extra_records importance must be between 1 and 5")
            if reject_secrets:
                found = detect_secrets(f"{rec_title}\n{rec_body}")
                if found:
                    raise ValueError(
                        f"Refusing to persist potential plaintext secret in cold memory: {', '.join(found)}"
                    )
            validated_extras.append(
                {
                    "kind": rec_kind,
                    "scope": rec_scope,
                    "topic_key": str(rec.get("topic_key", "")).strip(),
                    "title": rec_title,
                    "body": rec_body,
                    "importance": rec_importance,
                    "half_life_days": float(
                        rec.get("half_life_days", DEFAULT_HALF_LIFE_DAYS.get(rec_kind, 90.0))
                    ),
                    "expires_at": rec.get("expires_at"),
                    "receipt_refs": list(rec.get("receipt_refs", receipt_refs or [])),
                    "approved_by": str(rec.get("approved_by", "")).strip(),
                    "metadata": dict(rec.get("metadata", {})),
                    "supersedes_id": rec.get("supersedes_id"),
                }
            )

        extra_ids: List[int] = []
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            # 0. Pre-check authoritative handoff_heads monotonic revision BEFORE inserting rows
            head_row = self._conn.execute(
                "SELECT revision FROM handoff_heads WHERE scope = ? AND task_id = ?",
                (scope, task_id),
            ).fetchone()
            if head_row is None:
                if int(revision) < 1:
                    raise ValueError(f"Invalid handoff revision {revision}: must be >= 1")
            else:
                cur_rev = int(head_row["revision"])
                if int(revision) <= cur_rev:
                    raise ValueError(
                        f"Handoff revision conflict for ({scope}, {task_id}): "
                        f"incoming revision {revision} <= current head revision {cur_rev}"
                    )

            # 1. Insert handoff summary into ledger_items
            cur = self._conn.execute(
                """
                INSERT INTO ledger_items (
                    kind, status, supersedes_id, scope, topic_key, title, body,
                    importance, half_life_days, created_at, updated_at, expires_at,
                    receipt_refs, approved_by, metadata_json
                )
                VALUES ('handoff', 'active', NULL, ?, ?, ?, ?, 4, ?, ?, ?, NULL, ?, '', ?)
                """,
                (
                    scope,
                    f"handoff:{task_id}",
                    summary_title,
                    summary_body,
                    DEFAULT_HALF_LIFE_DAYS["handoff"],
                    ts,
                    ts,
                    json.dumps(list(receipt_refs or []), ensure_ascii=False),
                    json.dumps(
                        {
                            "handoff_id": handoff_id,
                            "task_id": task_id,
                            "revision": revision,
                            "snapshot_sha256": snapshot_sha256,
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            handoff_ledger_id = int(cur.lastrowid)

            # 2. Insert handoff_records row
            self._conn.execute(
                """
                INSERT INTO handoff_records (
                    handoff_id, scope, task_id, role, revision, source_session,
                    snapshot_path, snapshot_sha256, line_count, byte_count,
                    ledger_item_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    handoff_id,
                    scope,
                    task_id,
                    role,
                    int(revision),
                    source_session,
                    snapshot_path,
                    snapshot_sha256,
                    int(line_count),
                    int(byte_count),
                    handoff_ledger_id,
                    ts,
                ),
            )

            # 2b. Authoritative handoff_heads CAS update (strictly monotonic revision)
            if head_row is None:
                self._conn.execute(
                    """
                    INSERT INTO handoff_heads (
                        scope, task_id, current_handoff_id, revision,
                        snapshot_path, snapshot_sha256, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        scope,
                        task_id,
                        handoff_id,
                        int(revision),
                        snapshot_path,
                        snapshot_sha256,
                        ts,
                    ),
                )
            else:
                cur_rev = int(head_row["revision"])
                upd_head = self._conn.execute(
                    """
                    UPDATE handoff_heads
                    SET current_handoff_id = ?, revision = ?, snapshot_path = ?,
                        snapshot_sha256 = ?, updated_at = ?
                    WHERE scope = ? AND task_id = ? AND revision = ?
                    """,
                    (
                        handoff_id,
                        int(revision),
                        snapshot_path,
                        snapshot_sha256,
                        ts,
                        scope,
                        task_id,
                        cur_rev,
                    ),
                )
                if upd_head.rowcount != 1:
                    raise ValueError(
                        f"CAS conflict updating handoff_heads for ({scope}, {task_id})"
                    )

            # 3. Optional extra items (decisions / dead_ends / confirmed preferences)
            for rec in validated_extras:
                sup_id = rec["supersedes_id"]
                if sup_id is not None:
                    old = self._conn.execute(
                        "SELECT id, status FROM ledger_items WHERE id = ?",
                        (int(sup_id),),
                    ).fetchone()
                    if old is None:
                        raise ValueError(f"Cannot supersede non-existent item id={sup_id}")
                    if old["status"] != "active":
                        raise ValueError(
                            f"Item id={sup_id} has status={old['status']!r} (must be 'active' to supersede)."
                        )
                    upd = self._conn.execute(
                        "UPDATE ledger_items SET status = 'superseded', updated_at = ? "
                        "WHERE id = ? AND status = 'active'",
                        (ts, int(sup_id)),
                    )
                    if upd.rowcount != 1:
                        raise ValueError(
                            f"CAS conflict: item id={sup_id} is no longer active."
                        )
                c2 = self._conn.execute(
                    """
                    INSERT INTO ledger_items (
                        kind, status, supersedes_id, scope, topic_key, title, body,
                        importance, half_life_days, created_at, updated_at, expires_at,
                        receipt_refs, approved_by, metadata_json
                    )
                    VALUES (?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec["kind"],
                        int(sup_id) if sup_id is not None else None,
                        rec["scope"],
                        rec["topic_key"],
                        rec["title"],
                        rec["body"],
                        rec["importance"],
                        rec["half_life_days"],
                        ts,
                        ts,
                        rec["expires_at"],
                        json.dumps(rec["receipt_refs"], ensure_ascii=False),
                        rec["approved_by"],
                        json.dumps(rec["metadata"], ensure_ascii=False),
                    ),
                )
                extra_ids.append(int(c2.lastrowid))

            self._conn.execute("COMMIT")
            return handoff_ledger_id, extra_ids
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def maintenance_merge_fts(self, pages: int = 256) -> None:
        """Run incremental FTS5 B-tree merge to reclaim dead pages without full lock."""
        self._conn.execute(
            "INSERT INTO ledger_fts(ledger_fts, rank) VALUES('merge', ?)",
            (-abs(int(pages)),),
        )

    def verify_integrity(self) -> IntegrityReport:
        """Verify SQLite integrity, FTS5 sync, and state-machine invariants."""
        checks: Dict[str, bool] = {}
        errors: List[str] = []

        # 1. SQLite integrity_check
        ic = self._conn.execute("PRAGMA integrity_check").fetchall()
        ic_ok = len(ic) == 1 and str(ic[0][0]).lower() == "ok"
        checks["sqlite_integrity"] = ic_ok
        if not ic_ok:
            errors.append(f"SQLite integrity_check failed: {[r[0] for r in ic]}")

        # 2. Foreign key check
        fk = self._conn.execute("PRAGMA foreign_key_check").fetchall()
        fk_ok = len(fk) == 0
        checks["foreign_keys"] = fk_ok
        if not fk_ok:
            errors.append(f"Foreign key violations found: {len(fk)}")

        # 3. FTS5 full internal + external content integrity check (rank=1 checks content table parity)
        fts_ok = True
        try:
            self._conn.execute("INSERT INTO ledger_fts(ledger_fts, rank) VALUES('integrity-check', 1)")
        except sqlite3.DatabaseError as exc:
            fts_ok = False
            errors.append(f"FTS5 integrity-check failed: {exc}")
        checks["fts5_integrity"] = fts_ok

        # 4. Row count alignment between ledger_items and ledger_fts
        total_items = int(self._conn.execute("SELECT COUNT(*) FROM ledger_items").fetchone()[0])
        total_fts = int(self._conn.execute("SELECT COUNT(*) FROM ledger_fts").fetchone()[0])
        aligned = total_items == total_fts
        checks["fts5_row_alignment"] = aligned
        if not aligned:
            errors.append(f"FTS5 row count mismatch: ledger_items={total_items}, ledger_fts={total_fts}")

        # 5. Every superseded item must have a successor pointing to it
        orphan_sup = self._conn.execute(
            """
            SELECT l.id FROM ledger_items l
            WHERE l.status = 'superseded'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_items newer WHERE newer.supersedes_id = l.id
              )
            """
        ).fetchall()
        sup_ok = len(orphan_sup) == 0
        checks["superseded_has_successor"] = sup_ok
        if not sup_ok:
            ids = [int(r["id"]) for r in orphan_sup]
            errors.append(f"Superseded items missing successor: {ids}")

        # 6. No active item should have a successor already pointing to it
        zombie_active = self._conn.execute(
            """
            SELECT l.id FROM ledger_items l
            WHERE l.status = 'active'
              AND EXISTS (
                  SELECT 1 FROM ledger_items newer WHERE newer.supersedes_id = l.id
              )
            """
        ).fetchall()
        zombie_ok = len(zombie_active) == 0
        checks["no_zombie_active_predecessor"] = zombie_ok
        if not zombie_ok:
            ids = [int(r["id"]) for r in zombie_active]
            errors.append(f"Active items already superseded by a newer row: {ids}")

        # 7. handoff_heads consistency against handoff_records
        bad_heads = self._conn.execute(
            """
            SELECT h.scope, h.task_id FROM handoff_heads h
            LEFT JOIN handoff_records r ON r.handoff_id = h.current_handoff_id
            WHERE r.handoff_id IS NULL
               OR r.revision <> h.revision
               OR r.snapshot_sha256 <> h.snapshot_sha256
            """
        ).fetchall()
        heads_ok = len(bad_heads) == 0
        checks["handoff_heads_consistent"] = heads_ok
        if not heads_ok:
            errors.append(f"Inconsistent handoff_heads entries: {[tuple(r) for r in bad_heads]}")

        active_count = int(
            self._conn.execute("SELECT COUNT(*) FROM ledger_items WHERE status = 'active'").fetchone()[0]
        )
        sup_count = int(
            self._conn.execute("SELECT COUNT(*) FROM ledger_items WHERE status = 'superseded'").fetchone()[0]
        )
        handoff_count = int(
            self._conn.execute("SELECT COUNT(*) FROM handoff_records").fetchone()[0]
        )
        head_count = int(
            self._conn.execute("SELECT COUNT(*) FROM handoff_heads").fetchone()[0]
        )
        session_binding_count = int(
            self._conn.execute("SELECT COUNT(*) FROM handoff_sessions").fetchone()[0]
        )

        return IntegrityReport(
            ok=all(checks.values()),
            checks=checks,
            errors=errors,
            stats={
                "total_items": total_items,
                "active_items": active_count,
                "superseded_items": sup_count,
                "handoff_records": handoff_count,
                "handoff_heads": head_count,
                "handoff_sessions": session_binding_count,
            },
        )
