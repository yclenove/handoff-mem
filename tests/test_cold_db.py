"""Tests for zero-daemon SQLite WAL + FTS5 state-machine cold vault."""

from __future__ import annotations

from pathlib import Path

import pytest

from handoff_mem.cold_db import ColdDB


def test_scenario_6_superseded_decision_never_resurrects(tmp_path: Path) -> None:
    """Scenario 6: Superseded verbose ui.style decision must never appear in default search."""
    db_path = tmp_path / "cold.sqlite3"
    with ColdDB(db_path) as db:
        old = db.record(
            kind="decision",
            scope="studio-ui",
            topic_key="ui.style",
            title="界面布局与信息密度规范 UI 风格设计",
            body="使用高密度信息布局，最大化信息密度，界面布局紧凑，UI 风格偏仪表盘高密度。",
            importance=5,
            now=1_700_000_000,
        )
        new = db.supersede(
            old.id,
            title="UI 风格与界面布局",
            body="保持留白，减少信息密度",
            importance=3,
            now=1_700_010_000,
        )
        assert new.supersedes_id == old.id
        assert db.get_item(old.id).status == "superseded"  # type: ignore[union-attr]
        assert db.get_item(new.id).status == "active"  # type: ignore[union-attr]

        # Default search MUST return ONLY active record despite old having higher keyword density
        hits = db.search("界面布局、信息密度、UI 风格", scope="studio-ui", now=1_700_020_000)
        assert len(hits) == 1
        assert hits[0].id == new.id
        assert hits[0].status == "active"
        assert "留白" in hits[0].body

        # Explicit history trace returns both
        hist = db.search(
            "界面布局、信息密度、UI 风格",
            scope="studio-ui",
            include_history=True,
            now=1_700_020_000,
        )
        assert {h.id for h in hist} == {old.id, new.id}

        # Lineage chain walks oldest -> newest
        lineage = db.get_lineage(new.id)
        assert [x.id for x in lineage] == [old.id, new.id]

        report = db.verify_integrity()
        assert report.ok is True
        assert report.stats["active_items"] == 1
        assert report.stats["superseded_items"] == 1


def test_cjk_short_words_dead_end_expiry_and_fts_special_chars(tmp_path: Path) -> None:
    """Scenario 8 (ColdDB): CJK short-word recall, [DEAD_END / 禁区] tag, TTL expiry, special chars."""
    db_path = tmp_path / "cold2.sqlite3"
    base_ts = 1_700_100_000

    with ColdDB(db_path) as db:
        d1 = db.record(
            kind="dead_end",
            scope="backend",
            topic_key="cache.strategy",
            title="全量回滚后同步清 Redis 缓存",
            body="重启前执行 FLUSHALL 会导致冷启动雪崩，严禁采用此方案。",
            importance=5,
            receipt_refs=["@receipt:antigravity:abcd1234:L42"],
            now=base_ts,
        )
        assert d1.display_title.startswith("[DEAD_END / 禁区] ")
        assert d1.to_index_dict()["title"].startswith("[DEAD_END / 禁区] ")

        d2 = db.record(
            kind="preference",
            scope="editorial",
            topic_key="copy.lock",
            title="锁稿与留白节奏",
            body="首句直接切入，结尾留白，不解释过头。",
            importance=4,
            now=base_ts,
        )
        # Short 2-char Chinese queries must recall reliably
        hits_rollback = db.search("回滚", scope="backend", now=base_ts + 10)
        assert [h.id for h in hits_rollback] == [d1.id]

        hits_lock = db.search("锁稿", scope="editorial", now=base_ts + 10)
        assert [h.id for h in hits_lock] == [d2.id]

        # Special FTS5 characters must never crash
        for tricky in ['C++', '"unclosed', 'a:b-c*', 'foo/bar (test)', '100% _under_']:
            assert isinstance(db.search(tricky, now=base_ts + 10), list)

        # Ops 60s TTL expiry hard-filtered by default
        ephemeral = db.record(
            kind="fact",
            scope="ops",
            title="API gateway latency",
            body="P99 latency is 42ms on v2.1",
            ttl_sec=60,
            now=base_ts,
        )
        assert len(db.search("latency", scope="ops", now=base_ts + 30)) == 1
        assert len(db.search("latency", scope="ops", now=base_ts + 61)) == 0
        assert db.expire_stale(now=base_ts + 61) == 1
        assert db.get_item(ephemeral.id).status == "expired"  # type: ignore[union-attr]

        # Secret hygiene blocks obvious keys (split literal to avoid push-protection triggers)
        fake_aws = "AKIA" + "1234567890ABCDEF"
        with pytest.raises(ValueError, match="secret"):
            db.record(
                kind="fact",
                title="leaked key",
                body=f"AWS key {fake_aws} should not be saved",
                now=base_ts,
            )

        # Maintenance merge and integrity check
        db.maintenance_merge_fts(64)
        rep = db.verify_integrity()
        assert rep.ok is True
        assert rep.errors == []


def test_time_decay_ranks_fresher_entry_higher(tmp_path: Path) -> None:
    """Newer equivalent items outrank older items due to exponential half-life decay."""
    db_path = tmp_path / "decay.sqlite3"
    now = 1_700_500_000
    with ColdDB(db_path) as db:
        older = db.record(
            kind="fact",
            scope="proj",
            title="Deployment checklist",
            body="Verify migrations before rolling traffic.",
            importance=3,
            half_life_days=30.0,
            now=now - 120 * 86400,
        )
        newer = db.record(
            kind="fact",
            scope="proj",
            title="Deployment checklist",
            body="Verify migrations before rolling traffic.",
            importance=3,
            half_life_days=30.0,
            now=now - 1 * 86400,
        )
        hits = db.search("Deployment checklist", scope="proj", now=now)
        assert [h.id for h in hits] == [newer.id, older.id]
        assert hits[0].score > hits[1].score


def test_record_handoff_tx_validates_extra_records_and_next_revision(tmp_path: Path) -> None:
    """record_handoff_tx enforces secret/kind/supersedes_id checks atomically and computes next_handoff_revision."""
    db_path = tmp_path / "tx_guard.sqlite3"
    with ColdDB(db_path) as db:
        assert db.next_handoff_revision("eng", "t-1") == 1
        base = db.record(kind="decision", scope="eng", title="v1", body="use WAL")
        sup = db.supersede(base.id, title="v2", body="use WAL + FTS5")
        assert sup.supersedes_id == base.id

        # 1. Secret in extra_records rolls back entire handoff transaction
        fake_tok = "ghp_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"
        with pytest.raises(ValueError, match="secret"):
            db.record_handoff_tx(
                handoff_id="ho-sec-1",
                scope="eng",
                task_id="t-1",
                role="coding",
                revision=1,
                source_session="s1",
                snapshot_path="/tmp/h1.md",
                snapshot_sha256="a" * 64,
                line_count=20,
                byte_count=500,
                summary_title="Handoff 1",
                summary_body="clean summary",
                extra_records=[{"kind": "decision", "title": "bad", "body": f"token {fake_tok}"}],
            )
        assert db.next_handoff_revision("eng", "t-1") == 1

        # 2. Invalid kind in extra_records blocked
        with pytest.raises(ValueError, match="Invalid kind"):
            db.record_handoff_tx(
                handoff_id="ho-kind-1",
                scope="eng",
                task_id="t-1",
                role="coding",
                revision=1,
                source_session="s1",
                snapshot_path="/tmp/h1.md",
                snapshot_sha256="a" * 64,
                line_count=20,
                byte_count=500,
                summary_title="Handoff 1",
                summary_body="clean summary",
                extra_records=[{"kind": "bogus_kind", "title": "x", "body": "y"}],
            )

        # 3. Nonexistent or already-superseded supersedes_id blocked & rolled back
        with pytest.raises(ValueError, match="status='superseded'"):
            db.record_handoff_tx(
                handoff_id="ho-sup-1",
                scope="eng",
                task_id="t-1",
                role="coding",
                revision=1,
                source_session="s1",
                snapshot_path="/tmp/h1.md",
                snapshot_sha256="a" * 64,
                line_count=20,
                byte_count=500,
                summary_title="Handoff 1",
                summary_body="clean summary",
                extra_records=[{"kind": "decision", "title": "v3", "body": "clash", "supersedes_id": base.id}],
            )
        with pytest.raises(ValueError, match="non-existent"):
            db.record_handoff_tx(
                handoff_id="ho-sup-2",
                scope="eng",
                task_id="t-1",
                role="coding",
                revision=1,
                source_session="s1",
                snapshot_path="/tmp/h1.md",
                snapshot_sha256="a" * 64,
                line_count=20,
                byte_count=500,
                summary_title="Handoff 1",
                summary_body="clean summary",
                extra_records=[{"kind": "decision", "title": "v3", "body": "missing", "supersedes_id": 99999}],
            )
        assert db.next_handoff_revision("eng", "t-1") == 1

        # 4. Valid transaction advances next_handoff_revision to 2
        db.record_handoff_tx(
            handoff_id="ho-ok-1",
            scope="eng",
            task_id="t-1",
            role="coding",
            revision=1,
            source_session="s1",
            snapshot_path="/tmp/h1.md",
            snapshot_sha256="b" * 64,
            line_count=25,
            byte_count=600,
            summary_title="Handoff 1",
            summary_body="clean summary",
            extra_records=[{"kind": "decision", "title": "v3", "body": "supersedes v2", "supersedes_id": sup.id}],
        )
        assert db.next_handoff_revision("eng", "t-1") == 2
        assert db.verify_integrity().ok is True


def test_single_successor_unique_constraint_cas_and_handoff_heads(tmp_path: Path) -> None:
    """S0-11/S0-12/S1-7 regression: ux_ledger_one_successor blocks forks, CAS guards retract/heads, FTS5 rank=1 passes."""
    import sqlite3

    db_path = tmp_path / "cas.sqlite3"
    with ColdDB(db_path) as db:
        v1 = db.record(kind="decision", scope="s", title="Initial", body="v1 body")
        v2 = db.supersede(v1.id, title="Second", body="v2 body")
        assert v2.supersedes_id == v1.id

        # 1. Attempting to fork a second successor via API fails CAS
        with pytest.raises(ValueError, match="must be 'active'"):
            db.record(kind="decision", scope="s", title="Fork", body="fork", supersedes_id=v1.id)

        # 2. Even direct SQL insert attempting a forked successor is blocked by ux_ledger_one_successor!
        with pytest.raises(sqlite3.IntegrityError):
            db._conn.execute(
                """
                INSERT INTO ledger_items (
                    kind, status, supersedes_id, scope, topic_key, title, body,
                    importance, half_life_days, created_at, updated_at
                ) VALUES ('decision', 'active', ?, 's', '', 'Raw Fork', 'bad', 3, 30.0, 1, 1)
                """,
                (v1.id,),
            )

        # 3. Retracting already-retracted or superseded item fails CAS
        db.retract(v2.id, reason="obsolete")
        with pytest.raises(ValueError, match="must be 'active'"):
            db.retract(v2.id, reason="again")

        # 4. handoff_heads monotonic revision CAS rejects non-increasing revision
        db.record_handoff_tx(
            handoff_id="ho-head-1",
            scope="s",
            task_id="taskA",
            role="coding",
            revision=1,
            source_session="s1",
            snapshot_path="/tmp/1.md",
            snapshot_sha256="c" * 64,
            line_count=20,
            byte_count=400,
            summary_title="h1",
            summary_body="b1",
        )
        head = db.get_handoff_head("s", "taskA")
        assert head is not None and head["revision"] == 1
        with pytest.raises(ValueError, match="revision conflict"):
            db.record_handoff_tx(
                handoff_id="ho-head-dup",
                scope="s",
                task_id="taskA",
                role="coding",
                revision=1,
                source_session="s1",
                snapshot_path="/tmp/1b.md",
                snapshot_sha256="d" * 64,
                line_count=20,
                byte_count=400,
                summary_title="h1b",
                summary_body="b1b",
            )

        rep = db.verify_integrity()
        assert rep.ok is True
        assert rep.checks["fts5_integrity"] is True
        assert rep.checks["handoff_heads_consistent"] is True
        assert rep.stats["handoff_heads"] == 1

