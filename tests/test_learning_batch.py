# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-session batch learning with a watermark (NOBLIVION-267). No real model is called."""

from __future__ import annotations

import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from noblivion import db, learning_batch, learning_ranges, learning_runtime
from noblivion.learning import BudgetLimits, LearningLedger, StepAside
from noblivion.learning_worker import LearningWorker, WorkerSettings
from test_learning_night_window import BEFORE, INSIDE, manual_pool
from test_learning_parallel import FakeStore, GatedProvider, reserve_one, rows, write_settings

PROJECT, ROOT = "demo", "example"
# About 5,100 characters: a capture job with earlier context needs several windows.
FILLER = " Routine context." * 300
OPEN = '{"next_window":0,"decisions":[]}'


def payload(number, session="s1", text=None, client="codex"):
    text = text or f"Use short progress updates, rule {number} of session {session}."
    return {
        "batch_id": f"batch-{session}-{client}-{number}",
        "namespace": PROJECT,
        "root": ROOT,
        "source_client": client,
        "session_id": session,
        "records": [
            {
                "source_id": f"source-{session}-{client}-{number}",
                "role": "user",
                "content": text,
                "source_hash": hashlib.sha256(text.encode()).hexdigest(),
                "observed_at": "2026-10-12T09:00:00Z",
                "metadata": {"authority": "direct_user", "direct_user": True},
            }
        ],
        "cursor": {"path_id": "transcript", "offset": number * 100},
    }


@pytest.fixture
def ledger(tmp_path):
    conn = db.open_db(tmp_path / "batch.db", create=True)
    yield LearningLedger(conn)
    conn.close()


def jobs(ledger):
    """Every extract job with its range, oldest first."""
    return [
        dict(row)
        for row in ledger.conn.execute(
            "SELECT j.id,j.status,j.last_error,j.attempts,r.session_id,r.first_seq,r.last_seq,"
            "EXISTS (SELECT 1 FROM learning_batch_items i WHERE i.job_id=j.id) item "
            "FROM learning_jobs j JOIN learning_job_ranges r ON r.job_id=j.id "
            "ORDER BY j.created_at,j.rowid"
        )
    ]


def items(ledger):
    return [job for job in jobs(ledger) if job["item"]]


def marks(ledger):
    return {
        row["session_id"]: row["last_seq"]
        for row in ledger.conn.execute("SELECT * FROM learning_session_watermarks")
    }


# --- the setting ---------------------------------------------------------------


def test_the_setting_is_off_by_default_and_strictly_validated(tmp_path):
    assert learning_batch.batch_options({}) is False
    assert learning_batch.batch_options({"batch": {}}) is False
    assert learning_batch.batch_options({"batch": {"enabled": False}}) is False
    assert learning_batch.batch_options({"batch": {"enabled": True}}) is True
    for bad in ({"enabled": "yes"}, {"enabled": 1}, {"enabled": True, "size": 3}, [], "on"):
        with pytest.raises(ValueError):
            learning_batch.batch_options({"batch": bad})
    write_settings(tmp_path, 1)
    value = json.loads((tmp_path / "learning.json").read_text())
    assert learning_runtime.load_settings(tmp_path)["enabled"] is True
    assert learning_runtime.settings_report(tmp_path)["batch"] == {"enabled": False}
    value["batch"] = {"enabled": "true"}
    (tmp_path / "learning.json").write_text(json.dumps(value))
    assert learning_runtime.load_settings(tmp_path)["enabled"] is False
    value["batch"] = {"enabled": True}
    (tmp_path / "learning.json").write_text(json.dumps(value))
    assert learning_runtime.load_settings(tmp_path)["enabled"] is True
    assert learning_runtime.settings_report(tmp_path)["batch"] == {"enabled": True}


# --- off: exactly as before ----------------------------------------------------


def test_off_the_claim_plans_nothing_and_takes_the_capture_job(ledger, monkeypatch):
    for name in ("plan", "superseded_ids", "cancel_covered", "drop_read_items"):
        monkeypatch.setattr(learning_batch, name, lambda *a, **k: pytest.fail("batch code ran"))
    for number in (1, 2, 3):
        ledger.capture_batch(payload(number))
    job = ledger.claim("w")
    assert [s["seq"] for s in job["sources"]] == [1, 2, 3]
    ledger.finish(job["id"], job["lease_token"], [])
    assert items(ledger) == [] and marks(ledger) == {}
    assert [j["status"] for j in jobs(ledger)] == ["done"]


def run_until_idle(store, settings, limit=50):
    results = []
    with store.connection() as conn:
        ledger = LearningLedger(conn)
        for _ in range(limit):
            result = learning_runtime.run_once(ledger, settings, worker_id="w")
            if result["status"] == "idle":
                return results
            results.append(result)
    raise AssertionError("the worker did not go idle")


def scripted_store(tmp_path, monkeypatch, provider, batch_block):
    """Two sessions; one job of s1 is started (checkpoint and a call) before more captures."""
    tmp_path.mkdir()
    store = FakeStore(tmp_path)
    write_settings(tmp_path, 1)
    value = json.loads((tmp_path / "learning.json").read_text())
    if batch_block is not None:
        value["batch"] = batch_block
    (tmp_path / "learning.json").write_text(json.dumps(value))

    def options(settings):
        return (
            provider,
            WorkerSettings(**settings.get("worker", {})),
            BudgetLimits(**settings.get("budget", {})),
        )

    monkeypatch.setattr(learning_runtime, "worker_options", options)
    settings = learning_runtime.load_settings(tmp_path)
    with store.connection() as conn:
        ledger = LearningLedger(conn)
        for number in (1, 2):
            for session in ("s1", "s2"):
                ledger.capture_batch(payload(number, session, long_text(number, session)))
    # One full run with batch off makes the first s1 and s2 jobs done.
    run_until_idle(store, dict(settings, batch={"enabled": False}))
    with store.connection() as conn:
        ledger = LearningLedger(conn)
        for number in (3, 4, 5):
            ledger.capture_batch(payload(number, "s1", long_text(number, "s1")))
        ledger.capture_batch(payload(3, "s2", long_text(3, "s2")))
    return store, settings, len(provider.starts)


def long_text(number, session):
    return f"Use short progress updates, rule {number} of session {session}." + FILLER


def summary(store):
    return {
        "jobs": sorted(
            (
                r["session_id"],
                r["status"],
                r["last_error"],
                r["attempts"],
                r["first_seq"],
                r["last_seq"],
            )
            for r in rows(
                store,
                "SELECT j.status,j.last_error,j.attempts,r.session_id,r.first_seq,r.last_seq "
                "FROM learning_jobs j JOIN learning_job_ranges r ON r.job_id=j.id",
            )
        ),
        "budget_rows": len(rows(store, "SELECT 1 FROM learning_budget")),
        "pages": len(rows(store, "SELECT 1 FROM learning_extraction_pages")),
        "items": rows(store, "SELECT * FROM learning_batch_items"),
        "watermarks": rows(store, "SELECT * FROM learning_session_watermarks"),
    }


def test_off_with_no_block_and_with_enabled_false_runs_the_same(tmp_path, monkeypatch):
    seen = {}
    for name, block in (("absent", None), ("false", {"enabled": False})):
        provider = GatedProvider(open_gate=True)
        store, settings, _ = scripted_store(tmp_path / name, monkeypatch, provider, block)
        run_until_idle(store, settings)
        seen[name] = (summary(store), len(provider.starts))
    assert seen["absent"] == seen["false"]
    result, _ = seen["absent"]
    assert result["items"] == [] and result["watermarks"] == []
    # Per-capture jobs only: the new jobs read their earlier context again.
    assert ("s1", "done", "", 1, 1, 5) in result["jobs"]
    assert all(status == "done" for _, status, *_ in result["jobs"])


def test_on_one_item_per_session_reads_only_new_text(tmp_path, monkeypatch):
    off = GatedProvider(open_gate=True)
    store, settings, off_before = scripted_store(tmp_path / "off", monkeypatch, off, None)
    run_until_idle(store, settings)
    on = GatedProvider(open_gate=True)
    store, settings, on_before = scripted_store(tmp_path / "on", monkeypatch, on, {"enabled": True})
    assert on_before == off_before
    run_until_idle(store, settings)
    result = summary(store)
    jobs_by_status = {(j[0], j[1], j[2], j[4], j[5]) for j in result["jobs"]}
    # Items start after the text done jobs read, with no earlier context.
    assert ("s1", "done", "", 3, 5) in jobs_by_status
    assert ("s2", "done", "", 3, 3) in jobs_by_status
    # The capture jobs that the items cover are cancelled with the reason batch.
    assert ("s1", "cancelled", "batch", 1, 5) in jobs_by_status
    assert ("s2", "cancelled", "batch", 1, 3) in jobs_by_status
    assert {(w["session_id"], w["last_seq"]) for w in result["watermarks"]} == {
        ("s1", 5),
        ("s2", 3),
    }
    assert len(result["items"]) == 2
    # The capture jobs read 5 and 3 sources again; the items read 3 and 1.
    assert len(on.starts) - on_before < len(off.starts) - off_before


# --- planning, watermark and cancel --------------------------------------------


def test_an_item_takes_the_text_after_the_watermark_and_no_context(ledger):
    for number in (1, 2, 3):
        ledger.capture_batch(payload(number))
    ledger.capture_batch(payload(1, "s2"))
    item = ledger.claim("w", batch=True)
    assert item["id"] in {i["id"] for i in items(ledger)}
    assert len(items(ledger)) == 2  # one per session
    ledger.finish(item["id"], item["lease_token"], [])
    other = ledger.claim("w", batch=True)
    ledger.finish(other["id"], other["lease_token"], [])
    assert marks(ledger) == {"s1": 3, "s2": 1}
    assert [(j["status"], j["last_error"]) for j in jobs(ledger) if not j["item"]] == [
        ("cancelled", "batch"),
        ("cancelled", "batch"),
    ]
    # A new capture makes a capture job with earlier context ...
    new = ledger.capture_batch(payload(4))["job_id"]
    assert [s["seq"] for s in ledger._job_sources(new)] == [1, 2, 3, 4]
    # ... but the batch item reads only the new text.
    item = ledger.claim("w", batch=True)
    assert [s["seq"] for s in item["sources"]] == [4]
    ledger.finish(item["id"], item["lease_token"], [])
    assert marks(ledger)["s1"] == 4
    assert ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (new,)
    ).fetchone()[:] == ("cancelled", "batch")
    assert ledger.claim("w", batch=True) is None


def test_a_capture_during_the_item_run_waits_for_the_next_item(ledger):
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    ledger.capture_batch(payload(1, "s2"))
    item = ledger.claim("w", batch=True)
    planned = {j["session_id"]: j["id"] for j in items(ledger)}
    assert len(planned) == 2 and item["id"] in planned.values()
    # The open capture jobs take the new sources; the items keep their ranges,
    # the leased one and the one no worker has claimed yet.
    ledger.capture_batch(payload(3))
    ledger.capture_batch(payload(2, "s2"))
    assert [s["seq"] for s in ledger._job_sources(planned["s1"])] == [1, 2]
    assert [s["seq"] for s in ledger._job_sources(planned["s2"])] == [1]
    ledger.finish(item["id"], item["lease_token"], [])
    capture_jobs = {j["session_id"]: j for j in jobs(ledger) if not j["item"]}
    session = "s1" if item["id"] == planned["s1"] else "s2"
    newest = {"s1": 3, "s2": 2}[session]
    assert (capture_jobs[session]["status"], capture_jobs[session]["last_seq"]) == (
        "pending",
        newest,
    )
    while (item := ledger.claim("w", batch=True)) is not None:
        ledger.finish(item["id"], item["lease_token"], [])
    assert sorted((j["session_id"], j["first_seq"], j["last_seq"]) for j in items(ledger)) == [
        ("s1", 1, 2),
        ("s1", 3, 3),
        ("s2", 1, 1),
        ("s2", 2, 2),
    ]
    assert {j["status"] for j in jobs(ledger) if not j["item"]} == {"cancelled"}


def test_a_started_job_keeps_its_work_and_no_item_reads_its_text(ledger):
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    started = ledger.claim("w")
    ledger.checkpoint(started["id"], started["lease_token"], {"next_window": 1, "decisions": []})
    ledger.defer(started["id"], started["lease_token"], retry_delay=0, error="StepAside")
    later = ledger.capture_batch(payload(3))["job_id"]
    assert [s["seq"] for s in ledger._job_sources(later)] == [1, 2, 3]
    # The started job is older, so it is claimed first; it is never superseded.
    first = ledger.claim("w", batch=True)
    assert first["id"] == started["id"] and first["progress"]["next_window"] == 1
    item = ledger.claim("w2", batch=True)
    assert [s["seq"] for s in item["sources"]] == [3]
    # The started job goes back to pending with its work before the item commits.
    ledger.defer(first["id"], first["lease_token"], retry_delay=0, error="StepAside")
    ledger.finish(item["id"], item["lease_token"], [])
    state = {j["id"]: (j["status"], j["last_error"]) for j in jobs(ledger)}
    assert state[started["id"]] == ("pending", "StepAside")
    # Seqs 1-2 of the later job are read only by the started job, which is not
    # done: the later job is not cancelled. It waits for the started job.
    assert state[later][0] == "pending"
    resumed = ledger.claim("w", batch=True)
    assert resumed["id"] == started["id"] and resumed["progress"]["next_window"] == 1
    ledger.finish(resumed["id"], resumed["lease_token"], [])
    # Now a done job read seqs 1-2 and the item read seq 3: the later job goes.
    assert ledger.claim("w", batch=True) is None
    assert ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (later,)
    ).fetchone()[:] == ("cancelled", "batch")


def test_text_an_item_skipped_is_read_when_the_started_job_exhausts(ledger):
    # Review F1, scenario B: the item skips seqs 1-2 because a started job reads
    # them. The started job then exhausts, so the later job must read them.
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    started = ledger.claim("w", max_attempts=2)
    ledger.checkpoint(started["id"], started["lease_token"], {"next_window": 1, "decisions": []})
    ledger.defer(started["id"], started["lease_token"], retry_delay=3600, error="StepAside")
    later = ledger.capture_batch(payload(3))["job_id"]
    item = ledger.claim("w", batch=True, max_attempts=2)
    assert [s["seq"] for s in item["sources"]] == [3]
    ledger.finish(item["id"], item["lease_token"], [])
    assert marks(ledger) == {"s1": 3}
    # While the started job may still read seqs 1-2, the later job waits.
    assert ledger.claim("w", batch=True, max_attempts=2) is None
    ledger.conn.execute(
        "UPDATE learning_jobs SET next_attempt=0,attempts=2 WHERE id=?", (started["id"],)
    )
    job = ledger.claim("w", batch=True, max_attempts=2)
    status = ledger.conn.execute(
        "SELECT status FROM learning_jobs WHERE id=?", (started["id"],)
    ).fetchone()[0]
    assert status == "exhausted"
    assert job["id"] == later
    assert [s["seq"] for s in job["sources"]] == [1, 2, 3]


def test_text_an_item_skipped_is_read_when_the_started_job_is_released(ledger):
    # Review F1, scenario A: a capture job is leased while the flag is off. The
    # item skips its text. The store stops before its first checkpoint, so the
    # job is unstarted again when the item commits. Its text must still be read.
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    leased = ledger.claim("w")
    later = ledger.capture_batch(payload(3))["job_id"]
    assert [s["seq"] for s in ledger._job_sources(later)] == [1, 2, 3]
    item = ledger.claim("w2", batch=True)
    assert [s["seq"] for s in item["sources"]] == [3]
    assert ledger.release_leases(["w"]) == 1
    ledger.finish(item["id"], item["lease_token"], [])
    assert marks(ledger) == {"s1": 3}
    state = {j["id"]: j["status"] for j in jobs(ledger)}
    assert state[leased["id"]] == state[later] == "pending"
    job = ledger.claim("w", batch=True)
    assert job["id"] == leased["id"]
    assert [s["seq"] for s in job["sources"]] == [1, 2]
    ledger.finish(job["id"], job["lease_token"], [])
    # Seqs 1-2 are read now, and the item read seq 3: the later job goes unread.
    assert ledger.claim("w", batch=True) is None
    assert ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (later,)
    ).fetchone()[:] == ("cancelled", "batch")


def test_an_item_stops_before_the_text_a_started_job_reads(ledger, monkeypatch):
    # Review F3: open capture ranges lie before and after the range of a started job.
    monkeypatch.setattr(learning_ranges, "JOB_CHARS", 130)
    monkeypatch.setattr(learning_ranges, "CONTEXT_SOURCES", 0)
    for number in range(1, 7):
        ledger.capture_batch(payload(number, text=chr(96 + number) * 60))
    assert [(j["first_seq"], j["last_seq"]) for j in jobs(ledger)] == [(1, 2), (3, 4), (5, 6)]
    first = ledger.claim("w")
    second = ledger.claim("w")
    assert (first["sources"][0]["seq"], second["sources"][0]["seq"]) == (1, 3)
    ledger.checkpoint(second["id"], second["lease_token"], {"next_window": 1, "decisions": []})
    ledger.defer(second["id"], second["lease_token"], retry_delay=3600, error="StepAside")
    ledger.release_leases(["w"])
    # The size limit must not end the item: only the started job may.
    monkeypatch.setattr(learning_ranges, "JOB_CHARS", 200_000)
    item = ledger.claim("w", batch=True)
    assert learning_batch.is_item(ledger.conn, item["id"])
    assert [s["seq"] for s in item["sources"]] == [1, 2]


def test_a_capture_job_is_cancelled_after_prune_drops_the_old_ranges(ledger):
    # The watermark, not a range row, proves that an item read the old text.
    ledger.capture_batch(payload(1))
    item = ledger.claim("w", batch=True)
    ledger.finish(item["id"], item["lease_token"], [])
    ledger.conn.execute(
        "DELETE FROM learning_job_ranges WHERE job_id IN "
        "(SELECT id FROM learning_jobs WHERE status IN ('done','cancelled'))"
    )
    later = ledger.capture_batch(payload(2))["job_id"]
    assert [s["seq"] for s in ledger._job_sources(later)] == [1, 2]
    item = ledger.claim("w", batch=True)
    assert [s["seq"] for s in item["sources"]] == [2]
    ledger.finish(item["id"], item["lease_token"], [])
    assert ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (later,)
    ).fetchone()[:] == ("cancelled", "batch")


def test_the_job_size_limit_splits_a_session_into_items(ledger, monkeypatch):
    monkeypatch.setattr(learning_ranges, "JOB_CHARS", 100)
    monkeypatch.setattr(learning_ranges, "CONTEXT_BYTES", 100)
    for number in (1, 2, 3):
        ledger.capture_batch(payload(number, text=chr(96 + number) * 60))
    seen = []
    while True:
        item = ledger.claim("w", batch=True)
        if item is None:
            break
        seen.append([s["seq"] for s in item["sources"]])
        ledger.finish(item["id"], item["lease_token"], [])
    assert seen == [[1], [2], [3]]
    assert marks(ledger) == {"s1": 3}
    assert {j["status"] for j in jobs(ledger) if not j["item"]} == {"cancelled"}


def test_each_client_of_a_session_has_its_own_watermark(ledger):
    ledger.capture_batch(payload(1, client="codex"))
    ledger.capture_batch(payload(1, client="claude"))
    while (item := ledger.claim("w", batch=True)) is not None:
        ledger.finish(item["id"], item["lease_token"], [])
    clients = {
        row[0]: row[1]
        for row in ledger.conn.execute(
            "SELECT source_client,last_seq FROM learning_session_watermarks"
        )
    }
    assert clients == {"codex": 1, "claude": 1}


def test_the_bulk_cancel_is_idempotent(ledger):
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    ledger.capture_batch(payload(1, "s2"))
    key = (PROJECT, ROOT, "s1", "codex")
    with db.write_tx(ledger.conn):
        # An earlier item of s1 read seqs 1-2.
        ledger.conn.execute(
            "INSERT INTO learning_session_watermarks VALUES (?,?,?,?,?,?,?)",
            (*key, 2, "earlier", time.time()),
        )
        assert learning_batch.cancel_covered(ledger.conn, key, 1, time.time()) == 0
        assert learning_batch.cancel_covered(ledger.conn, key, 2, time.time()) == 1
        assert learning_batch.cancel_covered(ledger.conn, key, 2, time.time()) == 0
    by_session = {j["session_id"]: j["status"] for j in jobs(ledger)}
    assert by_session == {"s1": "cancelled", "s2": "pending"}
    # A commit run again on a done item changes nothing more.
    item = ledger.claim("w", batch=True)
    ledger.finish(item["id"], item["lease_token"], [])
    before = marks(ledger)
    with db.write_tx(ledger.conn):
        assert learning_batch.commit(ledger.conn, item["id"], time.time()) == 0
    assert marks(ledger) == before
    # The watermark never goes down.
    ledger.conn.execute("UPDATE learning_session_watermarks SET last_seq=9")
    with db.write_tx(ledger.conn):
        learning_batch.commit(ledger.conn, item["id"], time.time())
    assert marks(ledger) == {"s1": 9, "s2": 9}


def test_the_bulk_cancel_rolls_back_with_a_failed_commit(ledger, monkeypatch):
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    item = ledger.claim("w", batch=True)
    original = learning_batch.cancel_covered

    def fail_after(*args):
        assert original(*args) == 1
        raise RuntimeError("disk full")

    monkeypatch.setattr(learning_batch, "cancel_covered", fail_after)
    with pytest.raises(RuntimeError):
        ledger.finish(item["id"], item["lease_token"], [])
    assert marks(ledger) == {}
    state = {j["item"]: j["status"] for j in jobs(ledger)}
    assert state == {1: "leased", 0: "pending"}
    monkeypatch.setattr(learning_batch, "cancel_covered", original)
    ledger.finish(item["id"], item["lease_token"], [])
    assert marks(ledger) == {"s1": 2}
    assert {j["status"] for j in jobs(ledger) if not j["item"]} == {"cancelled"}


def test_an_exhausted_item_hands_the_session_back_and_is_not_planned_again(ledger):
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    item = ledger.claim("w", batch=True, max_attempts=1)
    ledger.fail(item["id"], item["lease_token"], "Provider:invalid", max_attempts=1)
    assert (
        ledger.conn.execute(
            "SELECT status FROM learning_jobs WHERE id=?", (item["id"],)
        ).fetchone()[0]
        == "exhausted"
    )
    # The capture job runs as before; no new item repeats the failed range.
    job = ledger.claim("w", batch=True)
    assert job["id"] != item["id"] and not learning_batch.is_item(ledger.conn, job["id"])
    assert len(items(ledger)) == 1
    ledger.finish(job["id"], job["lease_token"], [])
    # Review F2: the capture job read seqs 1-2, so a retried item does not read
    # them again. It is cancelled with the reason batch and its commit raises
    # the watermark.
    ledger.retry(item["id"])
    assert ledger.claim("w", batch=True) is None
    assert ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (item["id"],)
    ).fetchone()[:] == ("cancelled", "batch")
    assert marks(ledger) == {"s1": 2}


def test_a_retried_item_runs_when_no_done_job_read_its_text(ledger):
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    item = ledger.claim("w", batch=True, max_attempts=1)
    ledger.fail(item["id"], item["lease_token"], "Provider:invalid", max_attempts=1)
    # An explicit retry before the capture job runs: the item runs again, and
    # its commit raises the watermark and cancels the capture job.
    ledger.retry(item["id"])
    again = ledger.claim("w", batch=True)
    assert again["id"] == item["id"]
    ledger.finish(again["id"], again["lease_token"], [])
    assert marks(ledger) == {"s1": 2}
    assert [(j["status"], j["last_error"]) for j in jobs(ledger) if not j["item"]] == [
        ("cancelled", "batch")
    ]


def test_a_new_source_after_prune_still_numbers_above_the_watermark(ledger):
    ledger.capture_batch(payload(1))
    item = ledger.claim("w", batch=True)
    ledger.finish(item["id"], item["lease_token"], [])
    # Prune drops the old sources and ranges; the watermark row stays.
    ledger.conn.execute("DELETE FROM learning_job_ranges")
    ledger.conn.execute("DELETE FROM learning_sources")
    ledger.capture_batch(payload(2))
    assert ledger.conn.execute("SELECT seq FROM learning_sources").fetchone()[0] == 2
    item = ledger.claim("w", batch=True)
    assert [s["seq"] for s in item["sources"]] == [2]


def test_open_jobs_with_only_handled_text_are_cancelled_without_an_item(ledger):
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    job = [j for j in jobs(ledger)][0]
    with db.write_tx(ledger.conn):
        ledger.conn.execute(
            "INSERT INTO learning_session_watermarks VALUES (?,?,?,?,?,?,?)",
            (PROJECT, ROOT, "s1", "codex", 2, "earlier", time.time()),
        )
    assert ledger.claim("w", batch=True) is None
    assert items(ledger) == []
    row = ledger.conn.execute(
        "SELECT status,last_error FROM learning_jobs WHERE id=?", (job["id"],)
    ).fetchone()
    assert tuple(row) == ("cancelled", "batch")


def test_legacy_and_derivation_jobs_are_not_touched(ledger):
    ledger.conn.execute(
        "INSERT INTO learning_sources (id,project,root,session_id,source_client,role,content,"
        "sha256,observed_at,metadata,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy", PROJECT, ROOT, "s1", "codex", "user", "Old text.", "x", "2026", "{}", 1.0),
    )
    ledger.conn.execute(
        "INSERT INTO learning_batches VALUES ('b-l','h',?,?,'s1',0,1)", (PROJECT, ROOT)
    )
    ledger.conn.execute(
        "INSERT INTO learning_jobs (id,batch_id,project,root,session_id,created_at,updated_at) "
        "VALUES ('legacy-job','b-l',?,?,'s1',1,1)",
        (PROJECT, ROOT),
    )
    ledger.conn.execute("INSERT INTO learning_job_sources VALUES ('legacy-job','legacy',0)")
    job = ledger.claim("w", batch=True)
    assert job["id"] == "legacy-job" and items(ledger) == []


# --- the night window and the strict probe -------------------------------------


def test_no_item_is_planned_or_claimed_outside_the_window(tmp_path):
    store = FakeStore(tmp_path)
    with store.connection() as conn:
        LearningLedger(conn).capture_batch(payload(1))
    pool = manual_pool(store, clock=BEFORE)
    with store.connection() as conn:
        ledger = learning_runtime.PooledLedger(conn, pool)
        assert ledger.claim("w", batch=True) is None
    assert rows(store, "SELECT * FROM learning_batch_items") == []
    pool.clock = lambda: INSIDE
    with store.connection() as conn:
        ledger = learning_runtime.PooledLedger(conn, pool)
        item = ledger.claim("w", batch=True)
    assert item is not None and len(rows(store, "SELECT * FROM learning_batch_items")) == 1


def test_an_item_steps_aside_for_the_strict_probe(tmp_path):
    store = FakeStore(tmp_path)
    with store.connection() as conn:
        LearningLedger(conn).capture_batch(payload(1))
    pool = manual_pool(store, probe=SimpleNamespace(hold=lambda own: 5.0, strict=True))
    assert pool.step_aside() == 5.0  # the worker loop claims nothing
    with store.connection() as conn:
        ledger = learning_runtime.PooledLedger(conn, pool)
        item = ledger.claim("w", batch=True)
        with pytest.raises(StepAside) as aside:
            reserve_one(ledger, item, pool.budget)
    assert aside.value.reason == "queue"
    assert rows(store, "SELECT 1 FROM learning_budget") == []


def test_the_worker_passes_the_batch_flag_only_when_on():
    calls = []

    class Ledger:
        def claim(self, *args, **kwargs):
            calls.append(kwargs)

    limits = BudgetLimits()
    LearningWorker(Ledger(), GatedProvider(), WorkerSettings(), limits).run_once()
    LearningWorker(Ledger(), GatedProvider(), WorkerSettings(), limits, batch=True).run_once()
    assert calls == [
        {"lease_seconds": 120, "max_attempts": 4},
        {"lease_seconds": 120, "max_attempts": 4, "batch": True},
    ]
    assert "batch" not in WorkerSettings.__dataclass_fields__


# --- migration and report ------------------------------------------------------


def test_the_migration_keeps_every_existing_row(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    every = db.load_migrations()
    monkeypatch.setattr(db, "load_migrations", lambda: every[:7])
    conn = db.open_db(path, create=True)
    ledger = LearningLedger.__new__(LearningLedger)
    ledger.conn = conn
    assert db.user_version(conn) == 7
    for number in (1, 2):
        conn.execute(
            "INSERT INTO learning_batches VALUES (?,?,?,?,?,0,1)",
            (f"b{number}", "h", PROJECT, ROOT, "s1"),
        )
        conn.execute(
            "INSERT INTO learning_jobs (id,batch_id,project,root,session_id,created_at,updated_at)"
            " VALUES (?,?,?,?,?,1,1)",
            (f"j{number}", f"b{number}", PROJECT, ROOT, "s1"),
        )
    conn.commit()
    before = [tuple(r) for r in conn.execute("SELECT * FROM learning_jobs ORDER BY id")]
    conn.close()
    monkeypatch.setattr(db, "load_migrations", lambda: every)
    conn = db.open_db(path)
    try:
        assert db.user_version(conn) == len(every) >= 8
        assert [tuple(r) for r in conn.execute("SELECT * FROM learning_jobs ORDER BY id")] == before
        assert conn.execute("SELECT count(*) FROM learning_session_watermarks").fetchone()[0] == 0
    finally:
        conn.close()
    assert list((tmp_path / "backups").glob("noblivion-v7-*.db"))


def test_the_batch_report_counts_items_cancels_and_model_seconds(ledger):
    from noblivion.learning_batch_report import batch_report

    for number in (1, 2):
        ledger.capture_batch(payload(number))
    item = ledger.claim("w", batch=True)
    progress = {
        "next_window": 1,
        "decisions": [],
        "provider_metrics": {"calls": 3, "seconds": 90.5},
    }
    ledger.checkpoint(item["id"], item["lease_token"], progress)
    ledger.finish(item["id"], item["lease_token"], [])
    report = batch_report(ledger.conn)["batch"]
    assert report == {
        "items": {"done": 1},
        "cancelled_jobs": 1,
        "sessions_with_watermark": 1,
        "done_items": 1,
        "model_calls": 3,
        "model_seconds": 90.5,
        "model_seconds_per_done_item": 90.5,
    }
    assert batch_report(ledger.conn, project="other")["batch"]["items"] == {}


def test_a_capture_job_that_waits_for_a_held_item_does_not_keep_the_store_up(ledger):
    limits = BudgetLimits(max_calls=1000, max_seconds=10**7, max_tokens=10**9)
    scopes = {(PROJECT, ROOT)}
    ledger.capture_batch(payload(1))

    def open_(batch):
        return ledger.work_open(set(), scopes, max_attempts=4, limits=limits, batch=batch)

    # No item yet: the next claim plans one, so the store stays up.
    assert open_(True) and open_(False)
    item = ledger.claim("w", batch=True)
    ledger.defer(item["id"], item["lease_token"], retry_delay=3600, error="BudgetExceeded")
    # The item waits an hour; its capture job cannot run before it.
    assert not open_(True)
    assert open_(False)  # off, the capture job counts as before


def test_many_held_capture_jobs_do_not_hide_a_due_item(ledger):
    """Held jobs sort before every item; the idle check must still see the items."""
    limits = BudgetLimits(max_calls=1000, max_seconds=10**7, max_tokens=10**9)
    for number in range(70):
        ledger.capture_batch(payload(1, f"s{number:02d}"))
    item = ledger.claim("w", batch=True)
    ledger.release_leases({"w"})
    assert (
        ledger.conn.execute(
            "SELECT status FROM learning_jobs WHERE id=?", (item["id"],)
        ).fetchone()[0]
        == "pending"
    )
    assert len(items(ledger)) == 70
    assert ledger.work_open(set(), {(PROJECT, ROOT)}, max_attempts=4, limits=limits, batch=True)


# --- a job that holds no saved work ---------------------------------------------


def no_work_ids(ledger):
    return {
        row[0]
        for row in ledger.conn.execute(
            "SELECT j.id FROM learning_jobs j WHERE " + learning_batch.NO_WORK
        )
    }


def failed_before_work(ledger):
    """A job of seqs 1-2 that a provider outage exhausted, then an operator retry
    reset: attempts 0, no page, but a frozen configuration, provider_metrics and
    four budget rows. This is the shape such jobs have in a real store."""
    from test_learning_context_repair import ready
    from test_learning_provider_outage import LIMITS, OutageProvider

    for number in (1, 2):
        ledger.capture_batch(payload(number))
    settings = WorkerSettings()
    run = LearningWorker(ledger, OutageProvider(ledger, "transport"), settings, LIMITS)
    for _ in range(settings.max_attempts):
        ready(ledger)
        assert run.run_once()["status"] == "failed"
    (job_id,) = [j["id"] for j in jobs(ledger)]
    ledger.retry(job_id)
    row = ledger.conn.execute(
        "SELECT status,attempts,last_error,progress FROM learning_jobs WHERE id=?", (job_id,)
    ).fetchone()
    progress = json.loads(row["progress"])
    assert (row["status"], row["attempts"], row["last_error"]) == ("pending", 0, "")
    assert progress["next_window"] == 0 and progress["decisions"] == []
    assert "execution_configuration" in progress
    assert progress["provider_metrics"]["calls"] == settings.max_attempts
    assert set(progress["provider_metrics"]["reasons"]) == {"transport"}
    assert len(rows_of(ledger, "SELECT 1 FROM learning_budget WHERE job_id=?", job_id)) == 4
    assert rows_of(ledger, "SELECT 1 FROM learning_extraction_pages WHERE job_id=?", job_id) == []
    return job_id


def rows_of(ledger, sql, *args):
    return ledger.conn.execute(sql, args).fetchall()


def test_an_item_replaces_a_job_that_failed_before_any_saved_work(ledger):
    failed = failed_before_work(ledger)
    # Capture extension still sees the job as started; batch planning does not.
    unstarted = {
        row[0]
        for row in ledger.conn.execute(
            "SELECT j.id FROM learning_jobs j WHERE " + learning_ranges.UNSTARTED
        )
    }
    assert failed not in unstarted and failed in no_work_ids(ledger)
    later = ledger.capture_batch(payload(3))["job_id"]
    assert later != failed
    assert learning_batch.superseded_ids(ledger.conn) >= {failed}
    item = ledger.claim("w", batch=True)
    assert learning_batch.is_item(ledger.conn, item["id"])
    # The item reads the text of the failed job: nothing is held back for it.
    assert [s["seq"] for s in item["sources"]] == [1, 2, 3]
    ledger.finish(item["id"], item["lease_token"], [])
    assert marks(ledger) == {"s1": 3}
    state = {j["id"]: (j["status"], j["last_error"]) for j in jobs(ledger)}
    assert state[failed] == state[later] == ("cancelled", "batch")
    assert ledger.claim("w", batch=True) is None
    # The cancel keeps the budget charges and the call record of the failed job.
    assert len(rows_of(ledger, "SELECT 1 FROM learning_budget WHERE job_id=?", failed)) == 4
    progress = json.loads(
        ledger.conn.execute("SELECT progress FROM learning_jobs WHERE id=?", (failed,)).fetchone()[
            0
        ]
    )
    assert progress["provider_metrics"]["calls"] == 4
    assert learning_batch.report(ledger.conn, "j.kind='extract'", [])["cancelled_jobs"] == 2


def test_an_item_replaces_the_only_job_of_a_session_that_failed_before_work(ledger):
    failed = failed_before_work(ledger)
    item = ledger.claim("w", batch=True)
    assert learning_batch.is_item(ledger.conn, item["id"])
    assert [s["seq"] for s in item["sources"]] == [1, 2]
    # While the item waits, the failed job neither runs nor keeps the store up.
    ledger.defer(item["id"], item["lease_token"], retry_delay=3600, error="BudgetExceeded")
    assert learning_batch.held_ids(ledger.conn) == {failed}
    limits = BudgetLimits(max_calls=1000, max_seconds=10**7, max_tokens=10**9)
    scopes = {(PROJECT, ROOT)}
    assert not ledger.work_open(set(), scopes, max_attempts=4, limits=limits, batch=True)
    assert ledger.claim("w", batch=True) is None
    ledger.conn.execute("UPDATE learning_jobs SET next_attempt=0 WHERE id=?", (item["id"],))
    item = ledger.claim("w", batch=True)
    ledger.finish(item["id"], item["lease_token"], [])
    state = {j["id"]: (j["status"], j["last_error"]) for j in jobs(ledger)}
    assert state[failed] == ("cancelled", "batch")


def test_a_job_whose_text_an_earlier_item_skipped_runs_on_its_own(ledger):
    # The state a store can hold from before this fix: an item skipped the text of
    # a job that counted as started and committed past it. The job holds no work
    # now, but no item reads text below the watermark, so the job reads it. The
    # later job holds the same text as context; it waits and is not read.
    failed = failed_before_work(ledger)
    with db.write_tx(ledger.conn):
        ledger.conn.execute(
            "INSERT INTO learning_extraction_pages VALUES (?,0,0,'f','[]','[]','no_lesson','r',?)",
            (failed, time.time()),
        )
    ledger.conn.execute(
        "UPDATE learning_jobs SET next_attempt=3600+? WHERE id=?", (time.time(), failed)
    )
    later = ledger.capture_batch(payload(3))["job_id"]
    assert [s["seq"] for s in ledger._job_sources(later)] == [1, 2, 3]
    item = ledger.claim("w", batch=True)
    assert [s["seq"] for s in item["sources"]] == [3]
    ledger.finish(item["id"], item["lease_token"], [])
    ledger.conn.execute("DELETE FROM learning_extraction_pages WHERE job_id=?", (failed,))
    ledger.conn.execute("UPDATE learning_jobs SET next_attempt=0 WHERE id=?", (failed,))
    assert failed in no_work_ids(ledger)
    assert learning_batch.superseded_ids(ledger.conn) == {later}
    job = ledger.claim("w", batch=True)
    assert job["id"] == failed and [s["seq"] for s in job["sources"]] == [1, 2]
    ledger.finish(job["id"], job["lease_token"], [])
    # The next claim cancels the later job: all its text is read.
    assert ledger.claim("w", batch=True) is None
    state = {j["id"]: (j["status"], j["last_error"]) for j in jobs(ledger)}
    assert state[failed] == ("done", "") and state[later] == ("cancelled", "batch")


def test_a_later_job_waits_for_an_older_job_that_failed_on_skipped_text(ledger):
    # Default context. F (seqs 1-2) is leased while the item plans; L (seqs 1-3)
    # comes later. The item reads seq 3 and commits. F then fails before any work.
    # F alone reads seqs 1-2; L must not read them again, nor seq 3.
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    first = ledger.claim("w")
    later = ledger.capture_batch(payload(3))["job_id"]
    item = ledger.claim("w", batch=True)
    assert [s["seq"] for s in item["sources"]] == [3]
    ledger.finish(item["id"], item["lease_token"], [])
    ledger.fail(first["id"], first["lease_token"], "transport", retry_delay=3600)
    assert {first["id"], later} <= no_work_ids(ledger)
    assert learning_batch.superseded_ids(ledger.conn) == {later}
    assert ledger.claim("w", batch=True) is None
    ledger.conn.execute("UPDATE learning_jobs SET next_attempt=0 WHERE id=?", (first["id"],))
    job = ledger.claim("w", batch=True)
    assert job["id"] == first["id"] and [s["seq"] for s in job["sources"]] == [1, 2]
    ledger.finish(job["id"], job["lease_token"], [])
    assert ledger.claim("w", batch=True) is None
    state = {j["id"]: (j["status"], j["last_error"]) for j in jobs(ledger)}
    assert state[first["id"]] == ("done", "") and state[later] == ("cancelled", "batch")


def test_of_two_jobs_made_at_the_same_time_the_lower_id_reads_skipped_text(ledger):
    # The claim order is created_at, then id; the reader of skipped text follows it.
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    first = ledger.claim("w")
    later = ledger.capture_batch(payload(3))["job_id"]
    item = ledger.claim("w", batch=True)
    ledger.finish(item["id"], item["lease_token"], [])
    ledger.fail(first["id"], first["lease_token"], "transport", retry_delay=3600)
    ledger.conn.execute(
        "UPDATE learning_jobs SET created_at=1 WHERE id IN (?,?)", (first["id"], later)
    )
    assert learning_batch.superseded_ids(ledger.conn) == {max(first["id"], later)}


def test_a_later_job_reads_skipped_text_when_the_older_job_exhausts(ledger):
    # As above, but F exhausts: no job reads seqs 1-2 any more, so L runs.
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    first = ledger.claim("w")
    later = ledger.capture_batch(payload(3))["job_id"]
    item = ledger.claim("w", batch=True)
    ledger.finish(item["id"], item["lease_token"], [])
    ledger.fail(first["id"], first["lease_token"], "transport", permanent=True)
    job = ledger.claim("w", batch=True)
    assert job["id"] == later and [s["seq"] for s in job["sources"]] == [1, 2, 3]


def test_with_batch_off_a_job_that_failed_before_work_runs_as_before(ledger):
    failed = failed_before_work(ledger)
    ledger.capture_batch(payload(3))
    job = ledger.claim("w")
    assert job["id"] == failed and items(ledger) == []


def test_a_job_with_a_page_keeps_its_text_and_runs_to_done_after_the_item(ledger, monkeypatch):
    monkeypatch.setattr(learning_ranges, "CONTEXT_SOURCES", 0)
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    started = ledger.claim("w")
    # One page receipt and nothing else: no window position, no decision.
    with db.write_tx(ledger.conn):
        ledger.conn.execute(
            "INSERT INTO learning_extraction_pages VALUES (?,0,0,'f','[]','[]','no_lesson','r',?)",
            (started["id"], time.time()),
        )
    ledger.defer(started["id"], started["lease_token"], retry_delay=3600, error="StepAside")
    row = ledger.conn.execute(
        "SELECT status,progress FROM learning_jobs WHERE id=?", (started["id"],)
    ).fetchone()
    assert row["status"] == "pending" and json.loads(row["progress"])["next_window"] == 0
    assert started["id"] not in no_work_ids(ledger)
    later = ledger.capture_batch(payload(3))["job_id"]
    item = ledger.claim("w", batch=True)
    assert learning_batch.is_item(ledger.conn, item["id"])
    # The item stops before the text of the job with the page.
    assert [s["seq"] for s in item["sources"]] == [3]
    ledger.finish(item["id"], item["lease_token"], [])
    assert marks(ledger) == {"s1": 3}
    ledger.conn.execute("UPDATE learning_jobs SET next_attempt=0 WHERE id=?", (started["id"],))
    job = ledger.claim("w", batch=True)
    assert job["id"] == started["id"]
    assert [s["seq"] for s in job["sources"]] == [1, 2]
    ledger.finish(job["id"], job["lease_token"], [])
    state = {j["id"]: (j["status"], j["last_error"]) for j in jobs(ledger)}
    assert state[started["id"]] == ("done", "")
    assert state[later] == ("cancelled", "batch")
    assert ledger.claim("w", batch=True) is None


WORK = [
    ("next_window", 1),
    ("next_continuation", 1),
    ("decisions", [{"action": "add"}]),
    ("decisions", {"action": "add"}),
    ("withheld_omitted", True),
] + [(key, {}) for key in learning_ranges.PARTIAL_WORK]


@pytest.mark.parametrize("key,value", WORK)
def test_a_progress_key_with_work_keeps_the_job_started(ledger, key, value):
    ledger.capture_batch(payload(1))
    (job_id,) = [j["id"] for j in jobs(ledger)]
    progress = {"next_window": 0, "decisions": [], "provider_metrics": {"calls": 1}}
    progress[key] = value
    ledger.conn.execute(
        "UPDATE learning_jobs SET progress=? WHERE id=?", (json.dumps(progress), job_id)
    )
    assert no_work_ids(ledger) == set()
    del progress[key]
    ledger.conn.execute(
        "UPDATE learning_jobs SET progress=? WHERE id=?", (json.dumps(progress), job_id)
    )
    assert no_work_ids(ledger) == {job_id}


def test_no_work_holds_every_unstarted_job_and_no_other_kind_or_status(ledger):
    for number in (1, 2):
        ledger.capture_batch(payload(number, f"s{number}"))
    first, second = (j["id"] for j in jobs(ledger))
    unstarted = "SELECT j.id FROM learning_jobs j WHERE " + learning_ranges.UNSTARTED
    assert {row[0] for row in ledger.conn.execute(unstarted)} == no_work_ids(ledger)
    ledger.conn.execute("UPDATE learning_jobs SET progress='{}',attempts=2 WHERE id=?", (second,))
    assert no_work_ids(ledger) == {first, second}
    ledger.conn.execute("UPDATE learning_jobs SET progress='[]' WHERE id=?", (second,))
    assert no_work_ids(ledger) == {first}
    ledger.conn.execute("UPDATE learning_jobs SET kind='consolidate' WHERE id=?", (first,))
    assert no_work_ids(ledger) == set()
    ledger.conn.execute(
        "UPDATE learning_jobs SET kind='extract',progress='{}' WHERE id IN (?,?)",
        (first, second),
    )
    leased = ledger.claim("w")
    assert no_work_ids(ledger) == {first, second} - {leased["id"]}


def test_the_partial_work_keys_are_the_worker_keys():
    from noblivion import learning_worker

    assert learning_worker.PARTIAL_WORK is learning_ranges.PARTIAL_WORK


def test_an_item_takes_the_age_of_the_oldest_job_it_reads_and_runs_in_that_order(ledger):
    # NOBLIVION-275: the claim runs the oldest job first, over all job kinds. An item
    # that took the plan time would wait behind every job that is older than that.
    ages = {"s1": 10.0, "s3": 20.0, "s2": 30.0}
    for session, age in ages.items():
        job = ledger.capture_batch(payload(1, session))["job_id"]
        ledger.conn.execute("UPDATE learning_jobs SET created_at=? WHERE id=?", (age, job))
    order = []
    for _ in ages:
        item = ledger.claim("w", batch=True)
        order.append(
            ledger.conn.execute(
                "SELECT session_id FROM learning_jobs WHERE id=?", (item["id"],)
            ).fetchone()[0]
        )
        ledger.finish(item["id"], item["lease_token"], [])
    assert order == ["s1", "s3", "s2"]
    assert {
        row[0]: row[1]
        for row in ledger.conn.execute(
            "SELECT j.session_id,j.created_at FROM learning_jobs j "
            "JOIN learning_batch_items i ON i.job_id=j.id"
        )
    } == ages


def test_an_item_is_claimed_before_a_younger_job_of_another_session(ledger):
    # A capture job younger than the session of the item, older than the plan time.
    old = ledger.capture_batch(payload(1, "s1"))["job_id"]
    young = ledger.capture_batch(payload(1, "s2"))["job_id"]
    ledger.conn.execute("UPDATE learning_jobs SET created_at=10 WHERE id=?", (old,))
    ledger.conn.execute("UPDATE learning_jobs SET created_at=20 WHERE id=?", (young,))
    first = ledger.claim("w", batch=True)
    assert ledger.conn.execute(
        "SELECT session_id,created_at FROM learning_jobs WHERE id=?", (first["id"],)
    ).fetchone()[:] == ("s1", 10.0)


def test_a_claim_finds_the_text_of_a_job_by_its_number(ledger):
    """Without ``seq>0`` SQLite reads all text of the session, and the claim holds the
    write lock for seconds on a large store (NOBLIVION-296)."""
    for number in (1, 2):
        ledger.capture_batch(payload(number))
    sent = []
    ledger.conn.set_trace_callback(sent.append)
    with db.write_tx(ledger.conn):
        learning_batch.drop_read_items(ledger.conn, time.time())
        learning_batch.plan(ledger.conn, time.time())
        learning_batch.superseded_ids(ledger.conn)
    ledger.conn.set_trace_callback(None)
    reads = [sql for sql in sent if sql.startswith("SELECT") and "learning_sources" in sql]
    assert len(reads) == 4
    for sql in reads:
        plan = [row[3] for row in ledger.conn.execute("EXPLAIN QUERY PLAN " + sql)]
        assert any("learning_sources_seq" in step for step in plan), sql
        assert not any("learning_sources_scope" in step for step in plan), sql
