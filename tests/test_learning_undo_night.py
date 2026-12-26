# SPDX-License-Identifier: AGPL-3.0-or-later
"""Undo what the new miner changed in one night, in a temporary store (NOBLIVION-296)."""

import json
from datetime import datetime

import pytest

from noblivion import db, learning_cli, learning_schedule
from noblivion.learning import LearningLedger, text_hash
from noblivion.learning_consolidation import ConsolidationLedger
from test_learning_consolidation import proposal, verdict
from test_learning_parallel import write_settings
from test_learning_save_lessons import dump, lesson, quote, save, start, to

FIRST, SECOND = "2026-01-15", "2026-01-16"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    write_settings(tmp_path, 1)
    path = tmp_path / "learning.json"
    settings = json.loads(path.read_text())
    settings["schedule"] = {"window": "22:00-06:00"}
    path.write_text(json.dumps(settings))
    monkeypatch.setattr(learning_schedule, "local_now", lambda: datetime(2026, 1, 20, 12))
    conn = db.open_db(tmp_path / "noblivion.db", create=True)
    yield LearningLedger(conn)
    conn.close()


@pytest.fixture
def undo(tmp_path, capsys):
    def run(morning, *options, code=0):
        path = str(tmp_path / "noblivion.db")
        assert (
            learning_cli.main(["--database", path, "undo-night", "--date", morning, *options])
            == code
        )
        output = capsys.readouterr()
        return output.err if code else json.loads(output.out)

    return run


def night(ledger, number, lessons, comparisons=None, *, at, role="user"):
    """Save the lessons of one job, with ``at`` as the time of each new revision."""
    lessons = [lesson(name, **extra) for name, extra in lessons]
    job = start(ledger, number, (role, " ".join(item["lesson"] for item in lessons)))
    for item in lessons:
        item["quotes"] = [quote(ledger, f"source-{number}-0")]
    results = save(ledger, job, lessons, comparisons)
    ledger.conn.execute(
        "UPDATE learning_revisions SET created_at=? WHERE job_id=?", (at.timestamp(), job["id"])
    )
    return [result["note_id"] for result in results]


def add_note(ledger, number=1, day=15, hour=2, name="one"):
    [note] = night(ledger, number, [(name, {})], at=datetime(2026, 1, day, hour))
    return note


def change(ledger, action, note, number=2, day=16, hour=2, name="two", role="user", **extra):
    night(
        ledger,
        number,
        [(name, extra)],
        {name: to(action, note)},
        at=datetime(2026, 1, day, hour),
        role=role,
    )


def state(ledger, note_id):
    """The note as a reader sees it, without its revision and its times."""
    row = ledger.conn.execute("SELECT * FROM learning_notes WHERE note_id=?", (note_id,)).fetchone()
    note = ledger._note(row)
    return {k: v for k, v in note.items() if k not in ("revision", "updated_at", "file_hash")}


def counts(report):
    return {key: report[key] for key in ("added", "updated", "strengthened", "already_undone")}


@pytest.fixture
def exclude_file(tmp_path, capsys):
    def run(command, entries, *options, code=0):
        manifest = tmp_path / "notes.json"
        manifest.write_text(json.dumps(entries))
        database = tmp_path / "noblivion.db"
        assert (
            learning_cli.main(
                ["--database", str(database), command, "--file", str(manifest), *options]
            )
            == code
        )
        output = capsys.readouterr()
        assert "The build needs" not in output.out + output.err
        return output.err if code else json.loads(output.out)

    return run


def test_exclude_notes_and_undo_preserve_sources_and_other_notes(ledger, exclude_file):
    first, sibling = night(ledger, 1, [("one", {}), ("two", {})], at=datetime(2026, 1, 15, 2))
    second = add_note(ledger, 2, name="three")
    notes = {note["note_id"]: note for note in ledger.current_notes("test", "sample-project")}
    assert notes[first]["evidence"] == notes[sibling]["evidence"]
    store = ConsolidationLedger(ledger)
    claims = {}
    for note in notes.values():
        claim = store.stage(
            proposal(store, [note], kind="observation", statement=note["statement"]),
            "test",
            "sample-project",
        )
        claims[note["note_id"]] = store.admit(claim["claim_id"], verdict(claim))["claim_id"]
    entries = [
        {"note_id": note, "revision": 1, "reason": "No typed proof"} for note in (first, second)
    ]
    before = dump(ledger)
    assert exclude_file("exclude-notes", entries) == {"count": 2, "dry_run": True}
    assert dump(ledger) == before
    assert exclude_file("exclude-notes", entries, "--apply") == {"count": 2, "dry_run": False}
    for note in (first, second):
        assert state(ledger, note)["status"] == "excluded"
        assert ledger._revision_details(note, 2)["reason"] == "No typed proof"
        assert store.inspect(claims[note])["status"] == "withdrawn"
    assert ledger.current_notes("test", "sample-project") == [notes[sibling]]
    assert store.inspect(claims[sibling])["status"] == "active"
    assert {row[0] for row in ledger.conn.execute("SELECT status FROM learning_sources")} == {
        "eligible"
    }

    excluded = dump(ledger)
    assert exclude_file("undo-exclude-notes", entries) == {"count": 2, "dry_run": True}
    assert dump(ledger) == excluded
    assert exclude_file("undo-exclude-notes", entries, "--apply") == {"count": 2, "dry_run": False}
    restored = {note["note_id"]: note for note in ledger.current_notes("test", "sample-project")}
    assert restored[sibling] == notes[sibling]
    for note in (first, second):
        assert restored[note]["revision"] == 3
        for field in ("statement", "evidence", "when", "why", "questions"):
            assert restored[note][field] == notes[note][field]
        assert store.inspect(claims[note])["status"] == "withdrawn"


@pytest.mark.parametrize("undo_exclusion", [False, True])
def test_a_stale_note_refuses_the_whole_exclusion_or_undo(ledger, exclude_file, undo_exclusion):
    first = add_note(ledger)
    second = add_note(ledger, 2, name="two")
    entries = [
        {"note_id": note, "revision": 1, "reason": "No typed proof"} for note in (first, second)
    ]
    if undo_exclusion:
        exclude_file("exclude-notes", entries, "--apply")
        exclude_file("undo-exclude-notes", entries[1:], "--apply")
    else:
        ledger.edit(second, 1, title="Reviewed title")
    before = dump(ledger)
    command = "undo-exclude-notes" if undo_exclusion else "exclude-notes"
    assert "revision" in exclude_file(command, entries, "--apply", code=1)
    assert dump(ledger) == before


def test_the_preview_counts_and_changes_nothing(ledger, undo):
    note = add_note(ledger)
    change(ledger, "strengthen", note)
    night(ledger, 3, [("three", {})], at=datetime(2026, 1, 15, 23))
    before = dump(ledger)
    report = undo(SECOND)
    assert report["dry_run"] is True
    assert counts(report) == {"added": 1, "updated": 0, "strengthened": 1, "already_undone": 0}
    assert (report["from"], report["until"]) == ("2026-01-15T22:00:00", "2026-01-16T22:00:00")
    assert report["changed_later"] == []
    assert "does not read" in report["message"]
    assert dump(ledger) == before


def test_an_added_note_is_withdrawn_and_its_file_goes(ledger, undo, tmp_path):
    note = add_note(ledger)
    folder = tmp_path / "notes"
    assert ledger.project_pending("test", "sample-project", folder)["written"] == 1
    report = undo(FIRST, "--apply")
    assert report["dry_run"] is False and report["added"] == 1
    assert state(ledger, note)["status"] == "excluded"
    assert ledger.project_pending("test", "sample-project", folder)["removed"] == 1
    assert list(folder.iterdir()) == []
    history = ledger.inspect(note)["history"]
    assert [item["action"] for item in history] == ["add", "undo"]
    # Only the note goes: its source stays, so that other notes can use it.
    assert ledger.conn.execute("SELECT DISTINCT status FROM learning_sources").fetchall()[0][0] == (
        "eligible"
    )


@pytest.mark.parametrize("action", ["update", "strengthen"])
def test_a_changed_note_gets_all_of_its_earlier_revision_back(ledger, undo, tmp_path, action):
    note = add_note(ledger)
    before = state(ledger, note)
    change(
        ledger,
        action,
        note,
        category="fix",
        title="New title",
        when="At another time",
        why="Another reason",
        questions=["Another question?"],
        observed_at="2026-01-09",
    )
    assert state(ledger, note) != before
    report = undo(SECOND, "--apply")
    kind = {"update": "updated", "strengthen": "strengthened"}[action]
    assert report[kind] == 1 and report["added"] == 0
    assert state(ledger, note) == before
    history = ledger.inspect(note)["history"]
    assert [item["action"] for item in history] == ["add", action, "undo"]
    folder = tmp_path / "notes"
    assert ledger.project_pending("test", "sample-project", folder) == {
        "written": 1,
        "removed": 0,
        "failed": 0,
        "pending": 1,
    }
    [file] = folder.iterdir()
    assert "(one)" in file.read_text() and "revision: 3" in file.read_text()


def test_two_changes_of_one_night_go_back_together(ledger, undo):
    note = add_note(ledger)
    before = state(ledger, note)
    change(ledger, "update", note, hour=1)
    change(ledger, "strengthen", note, number=3, hour=3, name="three")
    report = undo(SECOND, "--apply")
    assert counts(report) == {"added": 0, "updated": 1, "strengthened": 0, "already_undone": 0}
    assert state(ledger, note) == before


def test_a_refused_update_of_the_night_needs_no_undo(ledger, undo):
    note = add_note(ledger)
    before = state(ledger, note)
    change(ledger, "strengthen", note, hour=1)
    change(ledger, "update", note, number=3, hour=3, name="three", role="tool")
    assert ledger.inspect(note)["revision"] == 2
    report = undo(SECOND, "--apply")
    assert counts(report) == {"added": 0, "updated": 0, "strengthened": 1, "already_undone": 0}
    assert report["changed_later"] == []
    assert state(ledger, note) == before


def test_a_second_undo_changes_nothing(ledger, undo):
    kept = add_note(ledger)
    change(ledger, "update", kept)
    add_note(ledger, 3, day=16, name="three")
    undo(SECOND, "--apply")
    before = dump(ledger)
    report = undo(SECOND, "--apply")
    assert counts(report) == {"added": 0, "updated": 0, "strengthened": 0, "already_undone": 2}
    assert report["changed_later"] == []
    assert dump(ledger) == before


@pytest.mark.parametrize("later", ["edit", "exclude", "next night"])
def test_a_note_that_changed_later_is_listed_and_not_touched(ledger, undo, later):
    note = add_note(ledger)
    other = add_note(ledger, 3, name="three")
    if later == "edit":
        ledger.edit(note, 1, title="A better title")
    elif later == "exclude":
        ledger.exclude(note)
    else:
        change(ledger, "strengthen", note)
    before = state(ledger, note)
    report = undo(FIRST, "--apply")
    assert report["changed_later"] == [{"note_id": note, "title": before["title"]}]
    assert report["added"] == 1
    assert state(ledger, note) == before
    assert state(ledger, other)["status"] == "excluded"


def test_an_edit_between_two_changes_of_the_night_protects_the_note(ledger, undo):
    note = add_note(ledger)
    change(ledger, "strengthen", note, hour=1)
    ledger.edit(note, 2, title="A better title")
    change(ledger, "strengthen", note, number=3, hour=3, name="three")
    before = state(ledger, note)
    report = undo(SECOND, "--apply")
    assert [item["note_id"] for item in report["changed_later"]] == [note]
    assert state(ledger, note) == before


def test_two_nights_can_be_undone_one_after_the_other(ledger, undo):
    note = add_note(ledger)
    change(ledger, "strengthen", note)
    assert undo(FIRST)["changed_later"] != []
    undo(SECOND, "--apply")
    # The undone change of the second night does not protect the note any more.
    assert undo(FIRST, "--apply")["added"] == 1
    assert state(ledger, note)["status"] == "excluded"
    assert undo(SECOND, "--apply")["already_undone"] == 1


def test_an_undone_note_can_be_changed_and_undone_again(ledger, undo):
    note = add_note(ledger)
    before = state(ledger, note)
    change(ledger, "strengthen", note)
    undo(SECOND, "--apply")
    change(ledger, "update", note, number=3, day=17, name="three")
    assert undo("2026-01-17", "--apply")["updated"] == 1
    assert state(ledger, note) == before


def test_only_the_changes_of_the_new_miner_in_that_night_count(ledger, undo):
    note = add_note(ledger)
    ledger.conn.execute("UPDATE learning_revisions SET miner=NULL")
    other = add_note(ledger, 2, day=16, name="two")
    report = undo(FIRST, "--apply")
    assert counts(report) == {"added": 0, "updated": 0, "strengthened": 0, "already_undone": 0}
    assert {state(ledger, ident)["status"] for ident in (note, other)} == {"active"}


def test_a_job_that_ends_just_after_the_window_belongs_to_that_night(ledger, undo):
    # A call that runs at the window end is not stopped, so its job can save after it.
    late = night(ledger, 1, [("one", {})], at=datetime(2026, 1, 15, 6, 3))[0]
    assert undo(SECOND)["added"] == 0
    assert undo(FIRST, "--apply")["added"] == 1
    assert state(ledger, late)["status"] == "excluded"


def test_the_undo_works_after_learning_was_turned_off(ledger, undo, tmp_path):
    add_note(ledger)
    path = tmp_path / "learning.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "enabled": False}))
    assert undo(FIRST)["added"] == 1


def test_an_open_night_and_a_store_without_a_window_are_refused(ledger, undo, tmp_path):
    assert "not closed" in undo("2026-01-21", code=1)
    path = tmp_path / "learning.json"
    settings = json.loads(path.read_text())
    del settings["schedule"]
    path.write_text(json.dumps(settings))
    assert "no learning window" in undo(FIRST, code=1)


def test_an_error_in_one_note_changes_nothing(ledger, undo, monkeypatch):
    add_note(ledger)
    add_note(ledger, 2, name="two")
    before = dump(ledger)
    whole, calls = LearningLedger._set_status, []

    def fail(self, row, *args, **options):
        calls.append(row["note_id"])
        if len(calls) == 2:
            raise OSError("disk full")
        whole(self, row, *args, **options)

    monkeypatch.setattr(LearningLedger, "_set_status", fail)
    assert "OSError" in undo(FIRST, "--apply", code=1)
    assert len(calls) == 2 and dump(ledger) == before


def test_an_undone_strengthen_keeps_the_proof_of_a_proven_fix(ledger, undo):
    job = start(ledger, 1, ("tool", "check failed"), ("tool", "check passed"))
    failed, passed = (
        {
            "source_id": f"source-1-{i}",
            "source_hash": text_hash(text),
            "start": 0,
            "end": len(text),
            "quote": text,
        }
        for i, text in enumerate(("check failed", "check passed"))
    )
    proven = {
        "action": "add",
        "logical_key": "proven",
        "category": "proven_fix",
        "scope": "project",
        "title": "Check",
        "statement": "check passed",
        "observed_at": "2026-10-01",
        "effective_at": None,
        "evidence": [passed],
        "proof": {"before": [failed], "after": [passed]},
    }
    [saved] = ledger.finish(job["id"], job["lease_token"], [proven])
    note = saved["note_id"]
    before = state(ledger, note)
    change(ledger, "strengthen", note)
    assert undo(SECOND, "--apply")["strengthened"] == 1
    assert state(ledger, note) == before
    first, _, last = (item["snapshot"]["details"] for item in ledger.inspect(note)["history"])
    assert last["proof"] == first["proof"]
