# SPDX-License-Identifier: AGPL-3.0-or-later
"""A locked database costs no job attempt (NOBLIVION-296).

A second connection holds the write lock. The busy timeout of the worker is short here.
"""

import sqlite3
import time

import pytest

from noblivion import db, learning_worker
from noblivion.learning import LearningLedger
from noblivion.learning_worker import WorkerSettings
from test_learning_miner import RULE
from test_learning_new_miner_worker import Model, notes, run
from test_learning_parallel import FakeStore, capture, rows

EXTRACT = "SELECT * FROM learning_jobs WHERE kind='extract'"
MERGE = "SELECT * FROM learning_jobs WHERE kind='consolidate'"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(learning_worker, "LOCKED_RETURN_PAUSE", 0.01, raising=False)
    return FakeStore(tmp_path)


@pytest.fixture
def lock(store):
    """The write lock of another connection: ``take``, ``free``, ``held``."""

    class Lock:
        def __init__(self):
            self.conn = db.connect(store.db_path)
            self.refused = 0  # writes of the worker that must still fail while it returns the job

        @property
        def held(self):
            return self.conn.in_transaction

        def take(self):
            if not self.held:
                self.conn.execute("BEGIN IMMEDIATE")

        def free(self):
            if self.held:
                self.conn.execute("ROLLBACK")

        def wrap(self, ledger):
            """A short busy timeout; the lock ends after ``refused`` failed returns."""
            ledger.conn.execute("PRAGMA busy_timeout = 20")
            defer = ledger.defer

            def counted(*args, **kwargs):
                if self.refused <= 0:
                    self.free()
                self.refused -= 1
                return defer(*args, **kwargs)

            ledger.defer = counted

    lock = Lock()
    yield lock
    lock.free()
    lock.conn.close()


def only(store, sql):
    [row] = rows(store, sql)
    return row


def add_merge(store):
    with store.connection() as conn:
        conn.execute("INSERT INTO learning_batches VALUES ('m','m','demo','example','s',0,0)")
        conn.execute(
            "INSERT INTO learning_jobs(id,batch_id,kind,project,root,session_id,status,progress,"
            "created_at,updated_at) "
            "VALUES ('m','m','consolidate','demo','example','s','pending','{}',0,0)"
        )


def locking_model(lock, miner):
    model = Model(lambda number, kind: lock.take() if miner == "new" and number == 1 else None)
    model.before_old = lock.take
    return model


@pytest.mark.parametrize("refused", [0, 2])
@pytest.mark.parametrize("kind,miner", [("extract", "new"), ("extract", "old"), ("merge", "new")])
def test_a_locked_database_gives_the_job_back_with_its_attempt(store, lock, kind, miner, refused):
    capture(store, 1, RULE)
    if kind == "merge":
        assert run(store, Model())["status"] == "done"
        add_merge(store)
    sql = MERGE if kind == "merge" else EXTRACT
    lock.refused = refused
    model = locking_model(lock, "old" if kind == "merge" else miner)
    before = time.time()
    result = run(store, model, miner=miner, wrap=lock.wrap)
    job = only(store, sql)
    assert result == {"status": "deferred", "job_id": job["id"], "error": "DatabaseLocked"}
    assert (job["status"], job["attempts"]) == ("pending", 0)
    assert job["last_error"] == "DatabaseLocked" and job["lease_token"] is None
    assert job["next_attempt"] >= before + WorkerSettings().retry_delay
    # The next run ends the job, and each lesson is saved once.
    assert run(store, Model(), miner=miner)["status"] == "done"
    assert only(store, sql)["status"] == "done"
    assert notes(store) == ([] if miner == "old" else [RULE])


@pytest.mark.parametrize("step", ["save_lessons", "fail", "checkpoint"])
def test_each_write_of_a_job_can_meet_the_lock(store, lock, step):
    """Also ``fail``: the write that records another fault can itself be refused."""
    capture(store, 1, RULE)

    def wrap(ledger):
        lock.wrap(ledger)
        real = getattr(ledger, step)

        def locked(*args, **kwargs):
            lock.take()
            return real(*args, **kwargs)

        setattr(ledger, step, locked)

    model = Model()
    if step == "fail":
        model = Model(lambda number, kind: learning_worker.ProviderError("transport"))
    assert run(store, model, wrap=wrap)["error"] == "DatabaseLocked"
    job = only(store, EXTRACT)
    assert (job["status"], job["attempts"]) == ("pending", 0)
    assert notes(store) == []
    assert run(store, Model())["status"] == "done"
    assert notes(store) == [RULE]


def test_a_saved_job_does_not_run_again(store, lock):
    """A lock error after the commit cannot return the job: its lease is gone."""
    capture(store, 1, RULE)

    def wrap(ledger):
        lock.wrap(ledger)
        real = ledger.save_lessons

        def saved(*args, **kwargs):
            real(*args, **kwargs)
            raise sqlite3.OperationalError("database is locked")

        ledger.save_lessons = saved

    assert run(store, Model(), wrap=wrap)["status"] == "lease_lost"
    assert only(store, EXTRACT)["status"] == "done" and notes(store) == [RULE]
    assert run(store, Model())["status"] == "idle"


def test_a_lock_that_does_not_end_leaves_the_job_to_its_lease(store, lock):
    capture(store, 1, RULE)
    lock.refused = 1000
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        run(store, locking_model(lock, "new"), wrap=lock.wrap)
    assert 1000 - lock.refused == learning_worker.LOCKED_RETURN_TRIES
    lock.free()
    assert only(store, EXTRACT)["status"] == "leased"
    with store.connection() as conn:
        conn.execute("UPDATE learning_jobs SET lease_until=0")
        job = LearningLedger(conn).claim("worker")
    assert job["attempts"] == 2  # an expired lease keeps its charge


def test_a_locked_claim_charges_nothing(store, lock):
    capture(store, 1, RULE)

    def wrap(ledger):
        lock.wrap(ledger)
        lock.take()

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        run(store, Model(), wrap=wrap)
    lock.free()
    job = only(store, EXTRACT)
    assert (job["status"], job["attempts"]) == ("pending", 0)


@pytest.mark.parametrize(
    "message,code,locked",
    [
        ("database is locked", None, True),  # Python 3.10 gives no code
        ("database table is locked", None, True),
        ("database schema is locked: main", None, True),
        ("any text", 5, True),
        ("any text", 6, True),
        ("any text", 5 | 2 << 8, True),  # SQLITE_BUSY_SNAPSHOT
        ("database or disk is full", None, False),
        ("database is locked", 13, False),  # the code decides, not the text
        ("disk I/O error", 10, False),
        ("no such table: x", None, False),
    ],
)
def test_only_a_lock_or_busy_error_counts_as_locked(message, code, locked):
    exc = sqlite3.OperationalError(message)
    if code is not None:
        exc.sqlite_errorcode = code
    assert db.is_locked(exc) is locked


def test_other_errors_are_not_locked():
    assert not db.is_locked(sqlite3.DatabaseError("database disk image is malformed"))
    assert not db.is_locked(RuntimeError("database is locked"))


@pytest.mark.parametrize(
    "fault",
    [
        sqlite3.OperationalError("database or disk is full"),
        sqlite3.DatabaseError("database disk image is malformed"),
        sqlite3.OperationalError("no such column: x"),
    ],
)
def test_another_database_error_still_costs_an_attempt(store, fault):
    capture(store, 1, RULE)

    def wrap(ledger):
        def broken(*args, **kwargs):
            raise fault

        ledger.save_lessons = broken

    result = run(store, Model(), wrap=wrap)
    assert (result["status"], result["error"]) == ("failed", type(fault).__name__)
    job = only(store, EXTRACT)
    assert (job["status"], job["attempts"]) == ("pending", 1)


def test_the_status_names_the_lock(store):
    capture(store, 1, RULE)
    with store.connection() as conn:
        conn.execute("UPDATE learning_jobs SET last_error='DatabaseLocked'")
        [job] = LearningLedger(conn).status()["pending"]["jobs"]
    assert job["reason"] == "the database was locked"
