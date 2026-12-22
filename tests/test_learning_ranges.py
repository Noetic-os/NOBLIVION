# SPDX-License-Identifier: AGPL-3.0-or-later
"""One pending job per session, range links, pruning and the empty-context flag (NOBLIVION-143)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from noblivion import db, learning_ranges, learning_runtime
from noblivion.learning import LearningError, LearningLedger

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400
PROJECT, SCOPE = "test", "demo"


def load(relative: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def batch(number, session="s1", text=None, client="claude"):
    text = text or f"Use short progress updates {number}."
    return {
        "batch_id": f"batch-{session}-{number}",
        "namespace": PROJECT,
        "root": SCOPE,
        "source_client": client,
        "session_id": session,
        "records": [
            {
                "source_id": f"source-{session}-{number}",
                "record_id": f"record-{session}-{number}",
                "role": "user",
                "content": text,
                "source_hash": hashlib.sha256(text.encode()).hexdigest(),
                "observed_at": "2026-10-12T09:00:00Z",
                "metadata": {"authority": "direct_user", "direct_user": True},
            }
        ],
        "cursor": {"path_id": "transcript", "offset": number * 100},
    }


def count(ledger, table):
    return ledger.conn.execute("SELECT count(*) FROM " + table).fetchone()[0]


@pytest.fixture
def ledger(tmp_path):
    conn = db.open_db(tmp_path / "ranges.db", create=True)
    yield LearningLedger(conn)
    conn.close()


def test_batches_of_one_session_share_one_pending_job(ledger):
    jobs = {ledger.capture_batch(batch(n))["job_id"] for n in range(1, 6)}
    assert len(jobs) == 1
    assert count(ledger, "learning_jobs") == 1
    assert count(ledger, "learning_job_sources") == 0
    assert count(ledger, "learning_job_ranges") == 1
    sources = ledger._job_sources(jobs.pop())
    assert [s["id"] for s in sources] == [f"source-s1-{n}" for n in range(1, 6)]


def test_another_session_gets_its_own_job(ledger):
    first = ledger.capture_batch(batch(1, "s1"))["job_id"]
    second = ledger.capture_batch(batch(1, "s2"))["job_id"]
    assert first != second and count(ledger, "learning_jobs") == 2
    assert [s["id"] for s in ledger._job_sources(second)] == ["source-s2-1"]


def test_a_started_job_is_not_changed_and_the_next_job_reads_context(ledger):
    first = ledger.capture_batch(batch(1))["job_id"]
    ledger.capture_batch(batch(2))
    leased = ledger.claim("worker")
    assert leased["id"] == first and len(leased["sources"]) == 2
    second = ledger.capture_batch(batch(3))["job_id"]
    assert second != first
    ids = [s["id"] for s in ledger._job_sources(second)]
    assert ids == ["source-s1-1", "source-s1-2", "source-s1-3"]
    assert [s["id"] for s in ledger._job_sources(first)] == ["source-s1-1", "source-s1-2"]


def test_a_job_that_would_pass_the_size_limit_starts_a_new_job(ledger, monkeypatch):
    monkeypatch.setattr(learning_ranges, "JOB_CHARS", 100)
    monkeypatch.setattr(learning_ranges, "CONTEXT_BYTES", 100)
    first = ledger.capture_batch(batch(1, text="a" * 60))["job_id"]
    same = ledger.capture_batch(batch(2, text="b" * 30))["job_id"]
    other = ledger.capture_batch(batch(3, text="c" * 60))["job_id"]
    assert same == first and other != first
    assert count(ledger, "learning_job_ranges") == 2
    assigned = [ledger._job_sources(job) for job in (first, other)]
    assert {source["id"] for sources in assigned for source in sources} == {
        "source-s1-1",
        "source-s1-2",
        "source-s1-3",
    }
    assert all(sum(len(source["content"]) for source in sources) <= 100 for sources in assigned)


def test_evidence_inside_the_range_is_accepted_and_outside_is_refused(ledger):
    first = batch(1)
    ledger.capture_batch(first)
    second = batch(2)
    job = ledger.capture_batch(second)["job_id"]
    ledger.capture_batch(batch(1, "other"))
    claimed = ledger.claim("worker")
    assert claimed["id"] == job

    def cite(payload):
        record = payload["records"][0]
        return [
            {
                "source_id": record["source_id"],
                "source_hash": record["source_hash"],
                "start": 0,
                "end": len(record["content"]),
                "quote": record["content"],
            }
        ]

    assert ledger.validate_evidence(cite(second), PROJECT, SCOPE, job_id=job)
    with pytest.raises(LearningError):
        ledger.validate_evidence(cite(batch(1, "other")), PROJECT, SCOPE, job_id=job)


def test_excluding_a_source_cancels_the_ranged_job(ledger):
    job = ledger.capture_batch(batch(1))["job_id"]
    ledger.capture_batch(batch(2))
    ledger.exclude_source("source-s1-2")
    status = ledger.conn.execute("SELECT status FROM learning_jobs WHERE id=?", (job,)).fetchone()
    assert status[0] == "cancelled"


def test_a_job_whose_sources_are_gone_is_cancelled_with_a_reason(ledger):
    # NOBLIVION-240: claim cancels an extract job that has no sources, and says why.
    job = ledger.capture_batch(batch(1))["job_id"]
    ledger.conn.execute("DELETE FROM learning_job_ranges WHERE job_id=?", (job,))
    ledger.conn.execute("DELETE FROM learning_job_sources WHERE job_id=?", (job,))
    assert ledger.claim("w") is None
    assert ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (job,)
    ).fetchone()[:] == ("cancelled", "job sources missing (0 present)")


def test_a_source_stored_before_the_range_links_keeps_explicit_rows(ledger):
    ledger.capture_batch(batch(1))
    ledger.conn.execute("UPDATE learning_sources SET seq=0")
    ledger.conn.execute("DELETE FROM learning_job_ranges")
    ledger.conn.execute("DELETE FROM learning_jobs")
    job = ledger.capture_batch({**batch(2), "records": batch(1)["records"] + batch(2)["records"]})[
        "job_id"
    ]
    assert count(ledger, "learning_job_sources") == 2
    assert [s["id"] for s in ledger._job_sources(job)] == ["source-s1-1", "source-s1-2"]


def age(ledger, days):
    ledger.conn.execute(
        "UPDATE learning_jobs SET created_at=created_at-?,updated_at=updated_at-?",
        (days * DAY, days * DAY),
    )
    ledger.conn.execute("UPDATE learning_sources SET created_at=created_at-?", (days * DAY,))


def test_prune_cancels_stale_pending_jobs_and_drops_unused_sources(ledger):
    ledger.capture_batch(batch(1, "old"))
    age(ledger, 20)
    ledger.capture_batch(batch(1, "new"))
    counts = ledger.prune(pending_days=14, retention_days=14)
    assert counts["pending_cancelled"] == 1
    # The cancelled job is not yet 14 days past its cancel time: its row stays.
    assert count(ledger, "learning_job_ranges") == 2
    age(ledger, 20)
    counts = ledger.prune(pending_days=14, retention_days=14)
    assert counts["links"] >= 1 and counts["jobs"] >= 1 and counts["sources"] >= 1
    assert counts["source_bytes"] > 0
    left = ledger.conn.execute("SELECT session_id FROM learning_sources").fetchall()
    assert left == []


def test_prune_keeps_a_recent_pending_job_and_its_sources(ledger):
    job = ledger.capture_batch(batch(1))["job_id"]
    counts = ledger.prune()
    assert not any(counts.values())
    assert len(ledger._job_sources(job)) == 1


def test_late_sources_keep_an_old_pending_job_live(ledger):
    job = ledger.capture_batch(batch(1))["job_id"]
    age(ledger, 30)
    assert ledger.capture_batch(batch(2))["job_id"] == job
    counts = ledger.prune(pending_days=14, retention_days=14)
    assert counts["pending_cancelled"] == counts["sources"] == 0
    assert [s["id"] for s in ledger._job_sources(job)] == ["source-s1-1", "source-s1-2"]


def test_completed_work_releases_old_pages_links_and_unused_sources(ledger):
    job = ledger.capture_batch(batch(1))["job_id"]
    leased = ledger.claim("worker")
    ledger.finish(job, leased["lease_token"], [])
    ledger.conn.execute(
        "INSERT INTO learning_extraction_pages VALUES (?,0,0,'fingerprint','[]','[]',"
        "'no_lesson','',?)",
        (job, time.time() - 30 * DAY),
    )
    age(ledger, 30)
    counts = ledger.prune()
    assert counts["jobs"] == 1
    assert counts["links"] == counts["extraction_pages"] == 1
    assert counts["sources"] == 1
    # Keep the receipt: retransmitting an acknowledged batch must not recreate work.
    assert ledger.capture_batch(batch(1))["duplicate"] is True
    assert count(ledger, "learning_sources") == count(ledger, "learning_jobs") == 0


def test_pruned_sources_do_not_reuse_sequence_numbers_in_a_retained_job(ledger):
    job = ledger.capture_batch(batch(1))["job_id"]
    ledger.capture_batch(batch(2))
    leased = ledger.claim("worker")
    ledger.finish(job, leased["lease_token"], [])
    ledger.conn.execute("UPDATE learning_sources SET created_at=created_at-?", (30 * DAY,))
    assert ledger.prune()["sources"] == 2
    # The recent completed job still has its range, but must not acquire new evidence.
    other = ledger.capture_batch(batch(3))["job_id"]
    assert other != job
    assert [s["id"] for s in ledger._job_sources(other)] == ["source-s1-3"]
    assert ledger._job_sources(job) == []


def test_prune_preserves_conflict_evidence_after_terminal_links_are_removed(ledger):
    payload = batch(1)
    ledger.capture_batch(payload)
    ledger.capture_batch(batch(2))
    leased = ledger.claim("worker")
    record = payload["records"][0]
    ledger.finish(
        leased["id"],
        leased["lease_token"],
        [
            {
                "action": "conflict",
                "reason": "ContextEvidenceDeferred",
                "statement": record["content"],
                "evidence": [
                    {
                        "source_id": record["source_id"],
                        "source_hash": record["source_hash"],
                        "start": 0,
                        "end": len(record["content"]),
                        "quote": record["content"],
                    }
                ],
            }
        ],
    )
    conflict_id = ledger.conn.execute("SELECT id FROM learning_decisions").fetchone()[0]
    assert count(ledger, "learning_evidence") == count(ledger, "learning_claim_supports") == 0
    age(ledger, 30)
    counts = ledger.prune()
    assert counts["links"] == counts["sources"] == 1
    conflict = ledger.inspect(f"conflict:{conflict_id}", project=PROJECT, root=SCOPE)
    assert conflict["state"] == "open" and not conflict["evidence_unavailable"]
    assert conflict["proposed_statement"] == record["content"]
    assert [item["source_id"] for item in conflict["evidence"]] == [record["source_id"]]


def test_malformed_conflict_references_do_not_block_retention(ledger):
    job = ledger.capture_batch(batch(1))["job_id"]
    leased = ledger.claim("worker")
    ledger.finish(
        job,
        leased["lease_token"],
        [
            {
                "action": "conflict",
                "reason": "inspection required",
                "evidence": ["plain text", 4, None, {}, {"source_id": None}],
            }
        ],
    )
    age(ledger, 30)
    assert ledger.prune()["sources"] == 1


def test_prune_keeps_a_source_that_a_live_job_reads_and_a_source_that_backs_a_note(ledger):
    first = batch(1)
    ledger.capture_batch(first)
    ledger.capture_batch(batch(1, "other"))
    claimed = ledger.claim("worker")
    record = first["records"][0]
    ledger.finish(
        claimed["id"],
        claimed["lease_token"],
        [
            {
                "action": "add",
                "logical_key": "progress-style",
                "category": "preference",
                "title": "Progress format",
                "statement": record["content"],
                "observed_at": "2026-10-12",
                "effective_at": None,
                "scope": "general",
                "evidence": [
                    {
                        "source_id": record["source_id"],
                        "source_hash": record["source_hash"],
                        "start": 0,
                        "end": len(record["content"]),
                        "quote": record["content"],
                    }
                ],
            }
        ],
    )
    age(ledger, 40)
    ledger.conn.execute("UPDATE learning_jobs SET status='cancelled' WHERE session_id='s1'")
    ledger.prune(pending_days=1000, retention_days=14)
    kept = {r[0] for r in ledger.conn.execute("SELECT session_id FROM learning_sources")}
    assert kept == {"s1", "other"}


def note_and_consolidate_job(ledger):
    """An extract job with one learned note, then a consolidate job that links two sources."""
    first = batch(1)
    ledger.capture_batch(first)
    leased = ledger.claim("worker")
    record = first["records"][0]
    ledger.finish(
        leased["id"],
        leased["lease_token"],
        [
            {
                "action": "add",
                "logical_key": "progress-style",
                "category": "preference",
                "title": "Progress format",
                "statement": record["content"],
                "observed_at": "2026-10-12",
                "effective_at": None,
                "scope": "general",
                "evidence": [
                    {
                        "source_id": record["source_id"],
                        "source_hash": record["source_hash"],
                        "start": 0,
                        "end": len(record["content"]),
                        "quote": record["content"],
                    }
                ],
            }
        ],
    )
    ledger.capture_batch(batch(1, "unused"))
    ledger.conn.execute("DELETE FROM learning_job_ranges WHERE session_id='unused'")
    ledger.conn.execute("DELETE FROM learning_jobs WHERE session_id='unused'")
    merge = ledger.enqueue_derivation(PROJECT, SCOPE)
    ledger.conn.execute(
        "INSERT INTO learning_job_sources VALUES (?,?,1)", (merge, "source-unused-1")
    )
    ledger.conn.execute('UPDATE learning_jobs SET progress=\'{"quoted":"text"}\'')
    return leased["id"], merge


def job_row(ledger, job_id):
    return tuple(
        ledger.conn.execute(
            "SELECT status,progress,updated_at FROM learning_jobs WHERE id=?", (job_id,)
        ).fetchone()
    )


@pytest.mark.parametrize("status", ["done", "cancelled", "exhausted"])
def test_prune_releases_links_of_finished_consolidate_jobs(ledger, status):
    _, merge = note_and_consolidate_job(ledger)
    ledger.conn.execute("UPDATE learning_jobs SET status=? WHERE id=?", (status, merge))
    age(ledger, 30)
    updated = job_row(ledger, merge)[2]
    counts = ledger.prune()
    assert count(ledger, "learning_job_sources") == 0
    # The range of the extract job and the two source rows of the consolidate job.
    assert counts["links"] == 3
    # The source that backs the note stays. The source that only the job named goes.
    left = [row[0] for row in ledger.conn.execute("SELECT id FROM learning_sources")]
    assert left == ["source-s1-1"]
    assert counts["jobs"] == 0
    assert job_row(ledger, merge) == (status, "{}", updated)
    assert not any(ledger.prune().values())


def test_prune_keeps_links_and_progress_of_live_and_recent_consolidate_jobs(ledger):
    _, merge = note_and_consolidate_job(ledger)
    age(ledger, 30)
    before = job_row(ledger, merge)
    assert before[0] == "pending"
    ledger.prune()
    assert job_row(ledger, merge) == before
    assert count(ledger, "learning_job_sources") == count(ledger, "learning_sources") == 2
    ledger.conn.execute(
        "UPDATE learning_jobs SET status='exhausted',updated_at=? WHERE id=?",
        (time.time() - DAY, merge),
    )
    ledger.prune()
    assert job_row(ledger, merge)[:2] == ("exhausted", before[1])
    assert count(ledger, "learning_job_sources") == 2


def assistant_source(ledger, number):
    ledger.conn.execute(
        "INSERT INTO learning_sources (id,project,root,session_id,source_client,role,content,"
        "sha256,observed_at,metadata,created_at) SELECT ?,project,root,session_id,source_client,"
        "'assistant',content,sha256,observed_at,metadata,? "
        "FROM learning_sources WHERE id='source-s1-1'",
        (f"assistant-{number}", time.time()),
    )


@pytest.mark.parametrize("status", ["done", "cancelled"])
def test_a_draft_job_each_day_does_not_keep_old_assistant_sources(ledger, status):
    note_and_consolidate_job(ledger)
    ledger.conn.execute("DELETE FROM learning_jobs WHERE kind='consolidate'")
    left = []
    for day in range(1, 41):
        age(ledger, 1)
        assistant_source(ledger, day)
        draft = ledger.enqueue_derivation(PROJECT, SCOPE, f"day-{day}", kind="draft")
        linked = "SELECT count(*) FROM learning_job_sources WHERE job_id=?"
        assert ledger.conn.execute(linked, (draft,)).fetchone()[0] >= min(day, 14)
        ledger.conn.execute("UPDATE learning_jobs SET status=? WHERE id=?", (status, draft))
        ledger.prune(pending_days=14, retention_days=14)
        left.append(count(ledger, "learning_sources WHERE role='assistant'"))
    assert left[13:] == [14] * 27
    assert count(ledger, "learning_job_sources") == 0
    assert count(ledger, "learning_jobs WHERE kind='draft'") == 40


@pytest.mark.parametrize("status", ["pending", "leased", "exhausted"])
def test_prune_keeps_the_links_of_a_draft_job_that_can_still_run(ledger, status):
    note_and_consolidate_job(ledger)
    ledger.conn.execute("DELETE FROM learning_jobs WHERE kind='consolidate'")
    assistant_source(ledger, 1)
    draft = ledger.enqueue_derivation(PROJECT, SCOPE, kind="draft")
    ledger.conn.execute("UPDATE learning_jobs SET status=? WHERE id=?", (status, draft))
    links = count(ledger, "learning_job_sources")
    assert links == 2 and ledger.prune()["links"] == 0
    assert count(ledger, "learning_job_sources") == links


def test_enqueue_of_the_same_notes_after_prune_returns_the_kept_job(ledger):
    _, merge = note_and_consolidate_job(ledger)
    ledger.conn.execute("UPDATE learning_jobs SET status='done' WHERE id=?", (merge,))
    age(ledger, 30)
    assert ledger.prune()["progress_cleared"] == 2
    assert ledger.enqueue_derivation(PROJECT, SCOPE) == merge


def test_an_exhausted_consolidate_job_past_retention_can_be_retried_from_the_start(ledger):
    _, merge = note_and_consolidate_job(ledger)
    ledger.conn.execute("UPDATE learning_jobs SET status='exhausted' WHERE id=?", (merge,))
    age(ledger, 30)
    ledger.prune()
    ledger.retry(merge)
    leased = ledger.claim("worker")
    assert leased["id"] == merge and leased["progress"] == {}


def test_prune_clears_the_progress_of_an_extract_job_that_a_decision_names(ledger):
    extract, _ = note_and_consolidate_job(ledger)
    ledger.prune()
    assert job_row(ledger, extract)[1] != "{}"
    age(ledger, 30)
    updated = job_row(ledger, extract)[2]
    counts = ledger.prune()
    assert counts["progress_cleared"] == 1 and counts["jobs"] == 0
    assert job_row(ledger, extract) == ("done", "{}", updated)
    assert count(ledger, "learning_decisions") == 1


def test_prune_dry_run_counts_and_changes_nothing(ledger):
    ledger.capture_batch(batch(1))
    age(ledger, 30)
    before = [
        count(ledger, t) for t in ("learning_jobs", "learning_sources", "learning_job_ranges")
    ]
    counts = ledger.prune(dry_run=True)
    assert counts["pending_cancelled"] == 1
    after = [count(ledger, t) for t in ("learning_jobs", "learning_sources", "learning_job_ranges")]
    assert before == after
    assert ledger.conn.execute("SELECT status FROM learning_jobs").fetchone()[0] == "pending"


def test_prune_refuses_a_bad_retention(ledger):
    for bad in (0, -1, True, "7", 4000):
        with pytest.raises(LearningError):
            ledger.prune(retention_days=bad)


def test_prune_settings_are_opt_in_and_validated():
    assert learning_runtime.prune_options({}) is None
    assert learning_runtime.prune_options({"prune": {"enabled": False}}) is None
    assert learning_runtime.prune_options({"prune": {"enabled": True, "pending_days": 3}}) == {
        "pending_days": 3
    }
    for bad in ({"enabled": "yes"}, {"enabled": True, "other": 1}, [], 5):
        with pytest.raises(ValueError):
            learning_runtime.prune_options({"prune": bad})


def test_context_items_count_notes_and_zero_when_none(ledger, tmp_path):
    assert ledger.context_items(PROJECT, SCOPE) == 0
    assert learning_runtime.summary(
        SimpleNamespace(connection=lambda: _Conn(ledger.conn), data_dir=tmp_path), PROJECT, SCOPE
    ) == {"summary": "", "reason": None, "context_items": 0}


class _Conn:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *args):
        return False


def test_claude_capture_runs_only_at_compaction_and_end_and_the_start_writes_a_note(tmp_path):
    capture = load("codex/capture.py", "_ranges_capture")
    cfg = {
        "repo_root": str(ROOT),
        "state_dir": str(tmp_path / "state"),
        "namespace": PROJECT,
        "recall_root": SCOPE,
        "learning": {"contribute": True},
        "project_mappings": [{"workspace": str(tmp_path), "root": SCOPE, "namespace": PROJECT}],
    }
    event = {"session_id": "s1", "cwd": str(tmp_path)}
    for name in ("PostToolUse", "PostToolUseFailure", "UserPromptSubmit", "Stop", "SubagentStop"):
        result = capture.capture_hook(cfg, {**event, "hook_event_name": name}, "claude")
        assert result == {"status": "ignored"}
    assert not (tmp_path / "state").exists()
    assert capture.CLAUDE_CAPTURE_EVENTS == {"PreCompact", "SessionEnd"}
    assert capture.CLAUDE_NOTE_EVENTS == {"SessionStart"}


def test_prompt_hook_skips_its_store_call_when_the_session_started_with_no_items(
    tmp_path, monkeypatch
):
    summary = load("hooks/learning_summary.py", "_ranges_summary")
    context = load("hooks/learning_context.py", "_ranges_context")
    calls = []

    def get(build, env, timeout, *, heavy=False):
        assert heavy
        url = build("http://127.0.0.1:1")
        calls.append(url)
        if "/learning/summary" in url:
            return {"summary": "", "reason": None, "context_items": 0}
        return {"context": "- x", "reason": None}

    recall = SimpleNamespace(store_get=get, session_env=lambda env, event: dict(env))
    real_load = summary.load

    def fake_load(path, name):
        return recall if path.name == "recall_hook.py" else real_load(path, name)

    monkeypatch.setattr(summary, "load", fake_load)
    monkeypatch.setattr(context, "load", fake_load)
    env = {
        "NOBLIVION_RECALL_ROOT": SCOPE,
        "NOBLIVION_RECALL_PROJECT": PROJECT,
        "NOBLIVION_DATA_DIR": str(tmp_path / "data"),
    }
    start = {"hook_event_name": "SessionStart", "session_id": "s-empty", "source": "startup"}
    assert summary.run(start, env, codex=True) == {}
    flags = list((tmp_path / "data" / "cache" / "learning-context").iterdir())
    assert len(flags) == 1 and flags[0].read_text() == "0"
    assert oct(flags[0].stat().st_mode & 0o777) == "0o600"
    prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s-empty", "prompt": "hello"}
    assert context.run(prompt, env, codex=True) == {}
    assert len(calls) == 1  # the summary call only
    # A session with no flag still asks the store.
    other = {**prompt, "session_id": "s-unknown"}
    assert context.run(other, env, codex=True) != {}
    assert len(calls) == 2


def test_prompt_hook_asks_the_store_when_the_session_started_with_items(tmp_path, monkeypatch):
    summary = load("hooks/learning_summary.py", "_ranges_summary2")
    context = load("hooks/learning_context.py", "_ranges_context2")
    calls = []

    def get(build, env, timeout, *, heavy=False):
        assert heavy
        url = build("http://127.0.0.1:1")
        calls.append(url)
        if "/learning/summary" in url:
            return {"summary": "- a", "reason": None, "context_items": 2}
        return {"context": "- x", "reason": None}

    recall = SimpleNamespace(store_get=get, session_env=lambda env, event: dict(env))
    real_load = summary.load

    def fake_load(path, name):
        return recall if path.name == "recall_hook.py" else real_load(path, name)

    monkeypatch.setattr(summary, "load", fake_load)
    monkeypatch.setattr(context, "load", fake_load)
    env = {
        "NOBLIVION_RECALL_ROOT": SCOPE,
        "NOBLIVION_RECALL_PROJECT": PROJECT,
        "NOBLIVION_DATA_DIR": str(tmp_path / "data"),
    }
    start = {"hook_event_name": "SessionStart", "session_id": "s-full", "source": "startup"}
    assert summary.run(start, env, codex=True) != {}
    prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s-full", "prompt": "hello"}
    assert context.run(prompt, env, codex=True) != {}
    assert len(calls) == 2


def test_an_old_flag_is_ignored(tmp_path, monkeypatch):
    summary = load("hooks/learning_summary.py", "_ranges_summary3")
    context = load("hooks/learning_context.py", "_ranges_context3")
    env = {"NOBLIVION_DATA_DIR": str(tmp_path / "data")}
    summary.note_context_items(ROOT, env, "s-old", 0)
    flag = next((tmp_path / "data" / "cache" / "learning-context").iterdir())
    assert context.no_context_items(ROOT, env, "s-old") is True
    stale = time.time() - 2 * DAY
    os.utime(flag, (stale, stale))
    assert context.no_context_items(ROOT, env, "s-old") is False
    summary.note_context_items(ROOT, env, "s-bad", "x")
    assert len(list(flag.parent.iterdir())) == 1


def test_database_files_have_range_tables(ledger):
    names = {r[0] for r in ledger.conn.execute("SELECT name FROM sqlite_schema")}
    assert {"learning_job_ranges", "learning_sources_seq"} <= names
    assert json.loads(json.dumps(ledger.prune(dry_run=True)))


def use_legacy_links(ledger, job_id):
    sources = ledger._job_sources(job_id)
    ledger.conn.execute("DELETE FROM learning_job_ranges WHERE job_id=?", (job_id,))
    for ordinal, source in enumerate(sources):
        ledger.conn.execute(
            "INSERT INTO learning_job_sources VALUES (?,?,?)", (job_id, source["id"], ordinal)
        )


@pytest.mark.parametrize("legacy", [False, True], ids=["range", "legacy"])
@pytest.mark.parametrize(
    "reason",
    [
        "BudgetExceeded",
        "ContextDependencyDeferred",
        "Provider:length",
        "ScopeNotEnabled",
        "SemanticSnapshotChanged",
        "Provider:transport",
    ],
)
def test_worker_holds_do_not_extend_capture_retention(ledger, legacy, reason):
    job_id = ledger.capture_batch(batch(1))["job_id"]
    if legacy:
        use_legacy_links(ledger, job_id)
    age(ledger, 30)
    for _ in range(3):
        ledger.conn.execute("UPDATE learning_jobs SET next_attempt=0 WHERE id=?", (job_id,))
        claimed = ledger.claim("active-worker")
        assert claimed["id"] == job_id
        if reason == "Provider:transport":
            ledger.fail(job_id, claimed["lease_token"], reason)
        else:
            ledger.defer(job_id, claimed["lease_token"], error=reason)
    held = ledger.conn.execute(
        "SELECT status,updated_at FROM learning_jobs WHERE id=?", (job_id,)
    ).fetchone()
    assert held["status"] == "pending" and held["updated_at"] > time.time() - 60
    counts = ledger.prune(pending_days=7, retention_days=14)
    assert counts["pending_cancelled"] == 1
    assert ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (job_id,)
    ).fetchone()[:] == ("cancelled", "pruned")


@pytest.mark.parametrize("legacy", [False, True], ids=["range", "legacy"])
def test_new_source_capture_preserves_old_held_job(ledger, legacy):
    job_id = ledger.capture_batch(batch(1))["job_id"]
    age(ledger, 30)
    # An unstarted pending range receives a real late capture before the worker
    # acquires it. Explicit links represent the equivalent historical layout.
    assert ledger.capture_batch(batch(2))["job_id"] == job_id
    if legacy:
        use_legacy_links(ledger, job_id)
    claimed = ledger.claim("active-worker")
    ledger.defer(job_id, claimed["lease_token"], error="ContextDependencyDeferred")
    assert ledger.prune(pending_days=7, retention_days=14)["pending_cancelled"] == 0
    assert [source["id"] for source in ledger._job_sources(job_id)] == [
        "source-s1-1",
        "source-s1-2",
    ]


@pytest.mark.parametrize("legacy", [False, True], ids=["range", "legacy"])
def test_old_capture_with_current_lease_is_not_pruned(ledger, legacy):
    job_id = ledger.capture_batch(batch(1))["job_id"]
    if legacy:
        use_legacy_links(ledger, job_id)
    age(ledger, 30)
    claimed = ledger.claim("active-worker")
    assert not any(ledger.prune(pending_days=7, retention_days=14).values())
    row = ledger.conn.execute(
        "SELECT status,lease_token FROM learning_jobs WHERE id=?", (job_id,)
    ).fetchone()
    assert row["status"] == "leased" and row["lease_token"] == claimed["lease_token"]
    assert len(ledger._job_sources(job_id)) == 1


def test_recent_capture_in_another_session_does_not_refresh_old_range(ledger):
    old = ledger.capture_batch(batch(1, "old"))["job_id"]
    age(ledger, 30)
    recent = ledger.capture_batch(batch(1, "recent"))["job_id"]
    assert ledger.prune(pending_days=7, retention_days=14)["pending_cancelled"] == 1
    states = dict(ledger.conn.execute("SELECT id,status FROM learning_jobs"))
    assert states[old] == "cancelled" and states[recent] == "pending"


def test_late_capture_rolls_over_checkpointed_budget_hold_without_changing_receipts(ledger):
    from noblivion.learning import BudgetLimits
    from noblivion.learning_worker import LearningWorker, WorkerSettings

    class NoCalls:
        def estimate_cost(self, tokens):
            return 0.0

        def complete(self, *args, **kwargs):
            raise AssertionError("budget denied calls must not reach a provider")

    first = ledger.capture_batch(batch(1))["job_id"]
    worker = LearningWorker(ledger, NoCalls(), WorkerSettings(), BudgetLimits(max_calls=0))
    assert worker.run_once()["error"] == "BudgetExceeded"
    frozen = ledger.conn.execute(
        "SELECT progress FROM learning_jobs WHERE id=?", (first,)
    ).fetchone()[0]
    assert json.loads(frozen)["fingerprint"]
    second = ledger.capture_batch(batch(2))["job_id"]
    assert second != first
    assert [source["id"] for source in ledger._job_sources(first)] == ["source-s1-1"]
    assert [source["id"] for source in ledger._job_sources(second)] == [
        "source-s1-1",
        "source-s1-2",
    ]
    ledger.conn.execute("UPDATE learning_jobs SET next_attempt=0 WHERE id=?", (first,))
    result = worker.run_once()
    assert result["job_id"] == first and result["error"] == "BudgetExceeded"
    row = ledger.conn.execute(
        "SELECT status,progress FROM learning_jobs WHERE id=?", (first,)
    ).fetchone()
    assert row["status"] == "pending" and row["progress"] == frozen


@pytest.mark.parametrize("audit", ["budget", "page"])
def test_late_capture_preserves_started_job_even_when_progress_is_empty(ledger, audit):
    from noblivion.learning import BudgetLimits

    first = ledger.capture_batch(batch(1))["job_id"]
    job = ledger.claim("worker")
    if audit == "budget":
        ledger.reserve(
            first,
            job["lease_token"],
            limits=BudgetLimits(),
            estimated_tokens=1,
            estimated_seconds=1,
            estimated_cost=0,
        )
    else:
        ledger.conn.execute(
            "INSERT INTO learning_extraction_pages VALUES (?,0,0,'frozen','[]','[]',"
            "'no_lesson','',?)",
            (first, time.time()),
        )
    ledger.defer(first, job["lease_token"], error="BudgetExceeded")
    second = ledger.capture_batch(batch(2))["job_id"]
    assert second != first
    assert [source["id"] for source in ledger._job_sources(first)] == ["source-s1-1"]
    assert ledger._job_sources(second)[-1]["id"] == "source-s1-2"
