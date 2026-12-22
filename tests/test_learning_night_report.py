# SPDX-License-Identifier: AGPL-3.0-or-later
"""Night reservation and report regression tests (NOBLIVION-294)."""

from __future__ import annotations

import json
import time

import pytest

from noblivion import learning_runtime, learning_schedule
from noblivion.learning import LearningLedger
from test_learning_night_window import manual_pool
from test_learning_parallel import FakeStore, capture


def job(conn, ident, kind, root="example", *, created=None, updated=None, status="pending"):
    created = time.time() - 10 if created is None else created
    updated = created if updated is None else updated
    conn.execute(
        "INSERT INTO learning_batches VALUES (?,?,'demo',?,'s',0,?)",
        (ident, ident, root, created),
    )
    conn.execute(
        "INSERT INTO learning_jobs (id,batch_id,project,root,session_id,kind,"
        "status,progress,created_at,updated_at) VALUES (?,?,'demo',?,'s',?,?,'{}',?,?)",
        (ident, ident, root, kind, status, created, updated),
    )


@pytest.mark.parametrize(
    "share,first", [("default", "merge"), (0.15, "merge"), (0, "read"), (None, "read")]
)
def test_merge_priority(tmp_path, share, first):
    store = FakeStore(tmp_path)
    schedule = None if share is None else {"window": "22:00-06:00", "merge_share": share}
    if share == "default":
        del schedule["merge_share"]
    pool = manual_pool(store, schedule=schedule, slots=2)
    capture(store, 1)
    with store.connection() as conn:
        read = conn.execute("SELECT id FROM learning_jobs").fetchone()[0]
        conn.execute("UPDATE learning_jobs SET created_at=updated_at-20 WHERE id=?", (read,))
        job(conn, "merge", "consolidate")
        job(conn, "merge2", "consolidate", "other")
        ledger = learning_runtime.PooledLedger(conn, pool)
        assert ledger.claim("w")["id"] == (read if first == "read" else first)
        if share:
            assert ledger.claim("w2")["id"] == read
            assert ledger.claim("w3")["id"] == "merge2"


@pytest.mark.parametrize("share", [-1, 1.1, True, "0.15", float("nan"), None])
def test_invalid_merge_share(share):
    with pytest.raises(ValueError):
        learning_schedule.schedule_options(
            {"schedule": {"window": "22:00-06:00", "merge_share": share}}
        )


def test_quota_uses_elapsed_time_and_rotates(tmp_path):
    store = FakeStore(tmp_path)
    pool = manual_pool(store, schedule={"window": "22:00-06:00", "merge_share": 0.001})
    now = time.time()
    with store.connection() as conn:
        job(conn, "read", "draft", created=now - 100)
        job(conn, "a", "consolidate", created=now - 90, updated=now - 10)
        job(conn, "b", "consolidate", "other", created=now - 80)
        conn.execute(
            "INSERT INTO learning_budget VALUES ('r','a','l',1,180,0,'settled',?,?)",
            (now - 70, now - 69),
        )
        ledger = learning_runtime.PooledLedger(conn, pool)
        claimed = ledger.claim("w")
        assert claimed["id"] == "b"
        ledger.defer("b", claimed["lease_token"], retry_delay=0)
        conn.execute("UPDATE learning_budget SET updated_at=created_at+40")
        assert ledger.claim("w")["id"] == "read"
        assert ledger.claim("w2")["id"] == "a"


def test_report_counts_and_alert(tmp_path):
    from noblivion.learning_night import night_report

    store = FakeStore(tmp_path)
    start, end = time.time() - 100, time.time() - 10
    scopes = {("demo", "example")}
    with store.connection() as conn:
        assert not night_report(conn, start, end, scopes)["alert"]
        job(conn, "read", "extract", created=start - 1, updated=start + 2, status="exhausted")
        conn.execute("UPDATE learning_jobs SET last_error='Provider:unavailable'")
        job(conn, "merge", "consolidate", created=start + 3)
        conn.execute(
            "UPDATE learning_jobs SET progress=? WHERE id='merge'",
            (json.dumps({"slices_done": 2}),),
        )
        conn.execute(
            "INSERT INTO learning_budget VALUES ('r','read','l',1,180,0,'settled',?,?)",
            (start + 1, start + 5),
        )
        report = night_report(conn, start, end, scopes)
        assert report["alert"]
        assert report["jobs_failed"] == {"Provider:unavailable": 1}
        assert report["model"]["reading"] == {"calls": 1, "seconds": 4}
        assert report["merge_progress"][0] == {
            "folder": "example",
            "slices_done": 2,
            "finished": False,
        }
        assert report["sessions_read"] == 1
        assert report["work_waiting"] == {"consolidate": 1}
        conn.execute("UPDATE learning_jobs SET status='done' WHERE id='merge'")
        conn.execute(
            "INSERT INTO learning_budget VALUES ('m','merge','l',1,180,0,'settled',?,?)",
            (start + 3, start + 8),
        )
        for action in ("update", "supersede", "conflict", "reject"):
            conn.execute(
                "INSERT INTO learning_decisions(job_id,action,detail,created_at) "
                "VALUES ('read',?,'{}',?)",
                (action, start + 5),
            )
        conn.execute(
            "INSERT INTO learning_decisions(job_id,action,detail,created_at) "
            "VALUES ('read','add','{}',?)",
            (start + 5,),
        )
        conn.execute("PRAGMA query_only=ON")
        report = night_report(conn, start, end, scopes)
        conn.execute("PRAGMA query_only=OFF")
        assert report["lessons_saved"] == 1 and not report["alert"]
        assert report["lessons_updated"] == 2
        assert report["conflicts"] == report["rejected"] == 1
        assert report["jobs_finished"] == {"consolidate": 1}
        assert report["merge_progress"][0]["finished"]
        assert report["model"]["merging"] == {"calls": 1, "seconds": 5}
        LearningLedger(conn).set_controls("demo", "example", paused=True)
        conn.execute("DELETE FROM learning_decisions")
        assert not night_report(conn, start, end, scopes)["alert"]


@pytest.mark.parametrize(
    "jobs,calls,alert",
    [
        ([("consolidate", "done")], 1, False),
        ([("consolidate", "pending")], 1, False),
        ([("consolidate", "pending")], 0, True),
        ([("consolidate", "exhausted")], 1, True),
        ([("extract", "cancelled")], 0, False),
        ([("extract", "pending"), ("consolidate", "done")], 1, True),
        ([("extract", "done")], 0, True),
    ],
)
def test_merge_only_night_alerts_only_when_merging_failed(tmp_path, jobs, calls, alert):
    """NOBLIVION-294: a merge saves no lesson, so a night of merges is not a failed night."""
    from noblivion.learning_night import night_report

    start, end = time.time() - 100, time.time() - 10
    with FakeStore(tmp_path).connection() as conn:
        for kind, status in jobs:
            job(conn, kind, kind, created=start - 1, updated=start + 2, status=status)
        if calls:
            conn.execute(
                "INSERT INTO learning_budget VALUES ('m','consolidate','l',1,180,0,'settled',?,?)",
                (start + 3, start + 8),
            )
        assert night_report(conn, start, end, {("demo", "example")})["alert"] is alert


def test_merge_only_night_alerts_when_no_call_was_answered(tmp_path):
    from noblivion.learning_night import night_report

    start, end = time.time() - 100, time.time() - 10
    with FakeStore(tmp_path).connection() as conn:
        job(conn, "m", "consolidate", created=start - 1, updated=start + 9)
        conn.execute("UPDATE learning_jobs SET last_error='Provider:unavailable'")
        conn.execute(
            "INSERT INTO learning_budget VALUES ('b','m','l',1,180,0,'uncertain',?,?)",
            (start + 3, start + 8),
        )
        report = night_report(conn, start, end, {("demo", "example")})
        assert report["alert"] and "Provider:unavailable" in report["reason"]


def test_merge_only_night_names_a_failed_merge(tmp_path):
    from noblivion.learning_night import night_report

    start, end = time.time() - 100, time.time() - 10
    scopes = {("demo", "example")}
    with FakeStore(tmp_path).connection() as conn:
        job(conn, "ok", "consolidate", created=start - 1, updated=start + 2, status="done")
        job(conn, "bad", "consolidate", created=start - 1, updated=end + 5, status="exhausted")
        conn.execute("UPDATE learning_jobs SET last_error='Merge:broken' WHERE id='bad'")
        # The merge failed after the window, so the night itself was good.
        assert not night_report(conn, start, end, scopes)["alert"]
        conn.execute("UPDATE learning_jobs SET updated_at=? WHERE id='bad'", (start + 5,))
        report = night_report(conn, start, end, scopes)
        assert report["alert"] and "Merge:broken" in report["reason"]


def test_report_written_once_after_downtime_and_alert_delivered(
    tmp_path, monkeypatch, caplog, capsys
):
    from datetime import datetime
    from types import SimpleNamespace

    from noblivion import learning_cli, learning_night
    from test_learning_parallel import write_settings
    from test_learning_ranges import load

    store = FakeStore(tmp_path)
    write_settings(tmp_path, 1)
    settings_path = tmp_path / "learning.json"
    values = json.loads(settings_path.read_text())
    values["schedule"] = {"window": "22:00-06:00"}
    settings_path.write_text(json.dumps(values))
    options = learning_schedule.schedule_options(values)
    start, end = learning_schedule.closed_window(options, datetime.now())
    with store.connection() as conn:
        job(conn, "waiting", "draft", created=start - 1)
    pool = learning_runtime.LearningPool(store)
    pool.clock = lambda: datetime.fromtimestamp(end + 7200)
    monkeypatch.setattr(pool, "update", lambda settings: None)
    calls = []
    build = learning_night.night_report

    def counted(*args):
        calls.append(1)
        return build(*args)

    monkeypatch.setattr(learning_night, "night_report", counted)
    pool.pass_once()
    path = learning_night.report_path(tmp_path, datetime.fromtimestamp(end).date().isoformat())
    assert path.is_file() and path.with_suffix(".md").is_file()
    assert path.stat().st_mode & 0o777 == path.with_suffix(".md").stat().st_mode & 0o777 == 0o600
    report = json.loads(path.read_text())
    assert report["alert"] and "No model calls" in report["reason"]
    assert report["slice_max_model_calls"] == 51150
    assert "Learning night" in caplog.text
    pool.pass_once()
    assert calls == [1]
    path.with_suffix(".md").unlink()
    pool.pass_once()
    assert calls == [1] and path.with_suffix(".md").is_file()

    # The CLI can read a saved report without building it again.
    assert learning_cli.main(["--database", str(store.db_path), "night-report", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert calls == [1]
    assert (
        learning_cli.main(
            ["--database", str(store.db_path), "night-report", "--date", report["date"]]
        )
        == 0
    )
    assert "Learning night" in capsys.readouterr().out
    assert calls == [1]
    assert learning_runtime.settings_report(tmp_path)["night_alert"]

    summary = load("hooks/learning_summary.py", "_night_summary")
    recall = SimpleNamespace(
        store_get=lambda *args, **kwargs: learning_runtime.summary(store, "demo", "example"),
        session_env=lambda env, event: dict(env),
    )
    monkeypatch.setattr(summary, "load", lambda path, name: recall)
    monkeypatch.setattr(summary, "note_context_items", lambda *args: None)
    env = {"NOBLIVION_RECALL_ROOT": "example", "NOBLIVION_RECALL_PROJECT": "demo"}
    event = {"hook_event_name": "SessionStart", "session_id": "s", "source": "startup"}
    result = summary.run(event, env, codex=True)
    assert result["hookSpecificOutput"]["additionalContext"].startswith("Learning alert")
    response = learning_runtime.summary(store, "demo", "example")
    response["summary"] = ("- lesson [memory:id revision:1]\n" * 187).strip()
    assert len(response["summary"]) > 5900
    with monkeypatch.context() as patch:
        patch.setattr(recall, "store_get", lambda *args, **kwargs: response)
        text = summary.run(event, env, codex=True)["hookSpecificOutput"]["additionalContext"]
        assert text.startswith("Learning alert") and "CURRENT LEARNED MEMORY" in text
        assert len(text) <= 6000 and text.endswith("[memory:id revision:1]")
    assert learning_night.recent_alert(tmp_path, now=end + 86400) == ""
    report["end"] = time.time() - 86400
    path.write_text(json.dumps(report))
    assert summary.run(event, env, codex=True) == {}
    report["end"] = end
    report["alert"] = False
    path.write_text(json.dumps(report))
    assert summary.run(event, env, codex=True) == {}


def test_read_only_night_report_without_saved_file(tmp_path, monkeypatch, capsys):
    from datetime import datetime

    from noblivion import learning_cli
    from test_learning_parallel import write_settings

    store = FakeStore(tmp_path)
    write_settings(tmp_path, 1)
    settings_path = tmp_path / "learning.json"
    values = json.loads(settings_path.read_text())
    values["schedule"] = {"window": "22:00-06:00"}
    settings_path.write_text(json.dumps(values))
    now = datetime(2026, 1, 15, 12)
    monkeypatch.setattr(learning_schedule, "local_now", lambda: now)
    assert learning_cli.main(["--database", str(store.db_path), "night-report", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["date"] == "2026-01-15" and not report["alert"]
    assert not (tmp_path / "reports").exists()


def test_dst_window_lengths(monkeypatch):
    import os
    from datetime import date

    if not hasattr(time, "tzset"):
        pytest.skip("local time zone changes require tzset")
    old_zone = os.environ.get("TZ")
    try:
        monkeypatch.setenv("TZ", "Europe/Copenhagen")
        time.tzset()
        options = learning_schedule.schedule_options({"schedule": {"window": "22:00-06:00"}})
        start, end = learning_schedule.morning_window(options, date(2026, 3, 29))
        assert end - start == 7 * 3600
        start, end = learning_schedule.morning_window(options, date(2026, 10, 25))
        assert end - start == 9 * 3600
    finally:
        if old_zone is None:
            monkeypatch.delenv("TZ")
        else:
            monkeypatch.setenv("TZ", old_zone)
        time.tzset()


def test_quota_counts_reserved_and_uncertain_time_with_caps(tmp_path):
    store = FakeStore(tmp_path)
    now = time.time()
    start = now - 100
    with store.connection() as conn:
        job(conn, "merge", "consolidate")
        for ident, status, created, updated, seconds in (
            ("a", "settled", now - 60, now - 58, 180),
            ("b", "uncertain", now - 50, now - 10, 10),
            ("c", "reserved", now - 30, now - 30, 20),
            ("d", "settled", start - 1, start + 5, 180),
        ):
            conn.execute(
                "INSERT INTO learning_budget VALUES (?,'merge','l',1,?,0,?,?,?)",
                (ident, seconds, status, created, updated),
            )
        assert LearningLedger(conn).merge_time(start, now) == 32


def test_work_open_obeys_the_finished_folder_fence(tmp_path):
    from noblivion.learning import BudgetLimits

    store = FakeStore(tmp_path)
    now = time.time()
    with store.connection() as conn:
        job(conn, "done", "consolidate", created=now - 20, status="done")
        job(conn, "next", "consolidate")
        ledger = LearningLedger(conn)
        options = {"max_attempts": 4, "limits": BudgetLimits()}
        assert not ledger.work_open(set(), {("demo", "example")}, window_start=now - 30, **options)
        assert ledger.work_open(set(), {("demo", "example")}, **options)
        job(conn, "other", "consolidate", "other")
        assert ledger.work_open(
            set(), {("demo", "example"), ("demo", "other")}, window_start=now - 30, **options
        )


def test_report_retention_leaves_unrelated_files(tmp_path):
    from datetime import date, datetime, timedelta

    from noblivion.learning_night import write_report

    store = FakeStore(tmp_path)
    folder = tmp_path / "reports"
    folder.mkdir()
    morning = date(2026, 1, 15)
    for days in range(1, 61):
        old = morning - timedelta(days=days)
        for extension in ("json", "md"):
            (folder / f"night-{old}.{extension}").write_text("old")
    unrelated = folder / "night-2024-01-01-extra.json"
    unrelated.write_text("keep")
    settings = {
        "enabled": True,
        "scopes": [{"project": "demo", "root": "example"}],
        "schedule": {"window": "22:00-06:00"},
    }
    with store.connection() as conn:
        write_report(conn, tmp_path, settings, datetime(2026, 1, 15, 12))
    assert len(list(folder.glob("night-????-??-??.json"))) == 60
    assert len(list(folder.glob("night-????-??-??.md"))) == 60
    assert unrelated.read_text() == "keep"


def test_report_failure_does_not_stop_supervisor(tmp_path, monkeypatch, caplog):
    from datetime import datetime

    from noblivion import learning_night
    from test_learning_parallel import write_settings

    store = FakeStore(tmp_path)
    write_settings(tmp_path, 1)
    settings_path = tmp_path / "learning.json"
    values = json.loads(settings_path.read_text())
    values["schedule"] = {"window": "22:00-06:00"}
    settings_path.write_text(json.dumps(values))
    pool = learning_runtime.LearningPool(store)
    pool.clock = lambda: datetime(2026, 1, 15, 12)
    updates = []
    monkeypatch.setattr(pool, "update", updates.append)

    def fail(*args):
        raise OSError("report write failed")

    monkeypatch.setattr(learning_night, "_atomic_text", fail)
    pool.pass_once()
    assert updates and updates[0]["enabled"]
    assert "learning night report failed: OSError" in caplog.text
