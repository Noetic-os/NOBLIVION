# SPDX-License-Identifier: AGPL-3.0-or-later
"""The new miner reads the newest session text first (NOBLIVION-296)."""

import time

import pytest

from noblivion import learning_ranges, learning_runtime
from noblivion.learning import BudgetLimits
from noblivion.learning_worker import LearningWorker, WorkerSettings
from test_learning_batch import ledger, payload
from test_learning_night_report import job
from test_learning_night_window import manual_pool
from test_learning_parallel import FakeStore, GatedProvider

__all__ = ["ledger"]


def add(ledger, session, number, observed, *, created=None, text=None):
    """Capture one source and return the job that reads it."""
    record = payload(number, session, text)
    record["records"][0]["observed_at"] = observed
    ident = ledger.capture_batch(record)["job_id"]
    if created is not None:
        ledger.conn.execute("UPDATE learning_jobs SET created_at=? WHERE id=?", (created, ident))
    return ident


def split(ledger):
    """The next source of each session starts a new job, as after a started job."""
    ledger.conn.execute("UPDATE learning_jobs SET attempts=1 WHERE status='pending'")


def claims(ledger, **options):
    options = {"newest_first": True, **options}
    found = []
    while (claimed := ledger.claim("w", **options)) is not None:
        found.append(claimed)
    return found


def ids(ledger, **options):
    return [claimed["id"] for claimed in claims(ledger, **options)]


def test_the_date_of_the_text_decides_and_not_the_capture_time(ledger):
    middle = add(ledger, "s1", 1, "2026-10-02T09:00:00Z", created=10)
    newest = add(ledger, "s2", 1, "2026-10-03T09:00:00Z", created=20)
    oldest = add(ledger, "s3", 1, "2026-10-01T09:00:00Z", created=30)
    assert ids(ledger) == [newest, middle, oldest]


def test_the_old_miner_keeps_the_order_of_the_capture(ledger):
    first = add(ledger, "s1", 1, "2026-10-02T09:00:00Z", created=10)
    second = add(ledger, "s2", 1, "2026-10-03T09:00:00Z", created=20)
    assert ids(ledger, newest_first=False) == [first, second]


def test_the_time_zone_of_a_date_counts_and_a_bad_date_goes_last(ledger):
    early = add(ledger, "s1", 1, "2026-10-02T10:00:00+09:00")
    late = add(ledger, "s2", 1, "2026-10-02T09:00:00Z")
    bad = add(ledger, "s3", 1, "yesterday", created=1)
    assert ids(ledger) == [late, early, bad]


def test_only_the_eligible_text_of_the_job_counts(ledger):
    first = add(ledger, "s1", 1, "2026-10-01T09:00:00Z")
    assert add(ledger, "s1", 2, "2026-10-09T09:00:00Z") == first
    other = add(ledger, "s2", 1, "2026-10-05T09:00:00Z")
    ledger.conn.execute(
        "UPDATE learning_sources SET status='excluded' WHERE id='source-s1-codex-2'"
    )
    assert ids(ledger) == [other, first]


@pytest.mark.parametrize("ages", [(10, 20), (20, 10)])
def test_a_session_is_read_in_the_order_of_its_text(ledger, ages):
    old = add(ledger, "s1", 1, "2026-10-01T09:00:00Z", created=ages[0])
    split(ledger)
    new = add(ledger, "s1", 2, "2026-10-09T09:00:00Z", created=ages[1])
    other = add(ledger, "s2", 1, "2026-10-05T09:00:00Z")
    # The second job also reads the first text as context, so both ranges start there.
    assert old != new
    # The newest text of the session gives it the first place, for both of its jobs.
    assert ids(ledger) == [old, new, other]


def test_the_items_of_a_long_session_stay_in_order(ledger, monkeypatch):
    monkeypatch.setattr(learning_ranges, "JOB_CHARS", 40)
    for number in range(1, 4):
        add(
            ledger, "s1", number, f"2026-10-0{number}T09:00:00Z", text=f"Rule {number}: " + "a" * 30
        )
    add(ledger, "s2", 1, "2026-10-08T09:00:00Z")
    order = []
    while (claimed := ledger.claim("w", batch=True, newest_first=True)) is not None:
        order.append(claimed["sources"][0]["id"])
        ledger.finish(claimed["id"], claimed["lease_token"], [])
    assert order == ["source-s2-codex-1"] + [f"source-s1-codex-{n}" for n in (1, 2, 3)]


def test_a_job_of_an_older_schema_has_a_date_too(ledger):
    old = add(ledger, "s1", 1, "2026-10-09T09:00:00Z")
    new = add(ledger, "s2", 1, "2026-10-05T09:00:00Z", created=1)
    ledger.conn.execute("DELETE FROM learning_job_ranges WHERE job_id=?", (old,))
    ledger.conn.execute("UPDATE learning_sources SET seq=0 WHERE session_id='s1'")
    ledger.conn.execute("INSERT INTO learning_job_sources VALUES (?,'source-s1-codex-1',0)", (old,))
    assert ids(ledger) == [old, new]


@pytest.mark.parametrize("kind", ["consolidate", "draft"])
@pytest.mark.parametrize("created,place", [(20, 0), (40, 2)])
def test_a_younger_read_job_does_not_overtake_another_kind(ledger, kind, created, place):
    # Else a steady stream of new sessions would hold back a merge without end.
    old = add(ledger, "s1", 1, "2026-10-01T09:00:00Z", created=10)
    new = add(ledger, "s2", 1, "2026-10-02T09:00:00Z", created=30)
    job(ledger.conn, "other", kind, created=created)
    expected = [new, old]
    expected.insert(place, "other")
    assert ids(ledger) == expected


@pytest.mark.parametrize("share,place", [(0.15, 0), (0.0001, 2)])
def test_the_reserved_share_of_the_merges_stays(tmp_path, share, place):
    store = FakeStore(tmp_path)
    schedule = {"window": "22:00-06:00", "merge_share": share}
    pool = manual_pool(store, schedule=schedule)
    now = time.time()
    with store.connection() as conn:
        ledger = learning_runtime.PooledLedger(conn, pool)
        old = add(ledger, "s1", 1, "2026-10-01T09:00:00Z", created=now - 90)
        new = add(ledger, "s2", 1, "2026-10-02T09:00:00Z", created=now - 10)
        job(conn, "merge", "consolidate", created=now - 50)
        job(conn, "done", "consolidate", "other", status="done")
        conn.execute(
            "INSERT INTO learning_budget VALUES ('b','done','l',1,60,0,'settled',?,?)",
            (now - 60, now),
        )
        expected = [new, old]
        expected.insert(place, "merge")
        assert ids(ledger) == expected


def test_the_worker_asks_for_the_newest_text_only_with_the_new_miner():
    calls = []

    class Ledger:
        def claim(self, *args, **kwargs):
            calls.append((kwargs.get("batch", False), kwargs.get("newest_first", False)))

    for miner in ("old", "new"):
        for batch in (False, True):
            LearningWorker(
                Ledger(),
                GatedProvider(),
                WorkerSettings(),
                BudgetLimits(),
                miner=miner,
                batch=batch,
            ).run_once()
    assert calls == [(False, False), (True, False), (False, True), (True, True)]


def test_the_date_of_a_job_is_one_index_search(ledger):
    add(ledger, "s1", 1, "2026-10-01T09:00:00Z")
    plan = " | ".join(
        row[3]
        for row in ledger.conn.execute("EXPLAIN QUERY PLAN " + learning_ranges.NEWEST_TEXT, ("x",))
    )
    assert "learning_sources_seq" in plan and "SCAN" not in plan and "TEMP B-TREE" not in plan
