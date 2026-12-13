# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise the cleanup command with a real ledger and small transcripts."""

import json

import pytest

from noblivion import db
from noblivion.__main__ import main
from noblivion.learning import LearningLedger
from test_learning import batch, learn


@pytest.fixture
def store(tmp_path):
    database = tmp_path / "test.db"
    conn = db.open_db(database, create=True)
    try:
        yield database, LearningLedger(conn)
    finally:
        conn.close()


def learn_claude(ledger, number, text, session, **extra):
    payload = batch(number, text, session=session)
    payload["source_client"] = "claude"
    return learn(ledger, payload, logical_key=f"note-{number}", title=f"Note {number}", **extra)[
        "note_id"
    ]


def transcript(folder, session, content, *, injected):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{session}.jsonl").open("a", encoding="utf-8") as file:
        record = {"type": "user", "message": {"role": "user", "content": content}}
        if injected:
            record["isMeta"] = True
        file.write(json.dumps(record) + "\n")


def run(database, projects, capsys, *options):
    assert (
        main(
            [
                "learning",
                "--database",
                str(database),
                "exclude-injected",
                "--claude-projects-dir",
                str(projects),
                *options,
            ]
        )
        == 0
    )
    return json.loads(capsys.readouterr().out)


def cite(ledger, target, donor):
    ledger.conn.execute(
        "INSERT INTO learning_evidence "
        "SELECT ?,revision,source_id,source_hash,start,end,quote "
        "FROM learning_evidence WHERE note_id=?",
        (target, donor),
    )


def test_exclude_injected_proposes_meta_only_note_in_dry_run(store, tmp_path, capsys):
    database, ledger = store
    first = "Use the setup guide."
    second = "Follow each listed step. " * 15
    source = f"{first}\n{second.rstrip()}"
    note_id = learn_claude(ledger, 1, source, "one", statement=first)
    projects = tmp_path / "projects"
    transcript(
        projects,
        "one",
        [
            {"type": "text", "text": "Guide:\n" + first},
            {"type": "image", "text": "Skip this block"},
            {"type": "text", "text": second[: 299 - len(first)] + "Different ending."},
        ],
        injected=True,
    )
    before = list(ledger.conn.iterdump())
    report = run(database, projects, capsys)
    assert report["dry_run"] is True
    assert report["proposed_count"] == 1
    assert report["proposed"] == [{"note_id": note_id, "title": "Note 1"}]
    assert list(ledger.conn.iterdump()) == before


def test_exclude_injected_keeps_note_with_real_user_source(store, tmp_path, capsys):
    database, ledger = store
    injected = "Use a numbered list for steps."
    real = "Show the result before the details."
    proposed = learn_claude(ledger, 1, injected, "one")
    kept = learn_claude(ledger, 2, real, "one")
    cite(ledger, kept, proposed)
    projects = tmp_path / "projects"
    transcript(projects, "one", injected, injected=True)
    transcript(projects, "one", real, injected=False)

    report = run(database, projects, capsys, "--apply")
    assert report["proposed"] == [{"note_id": proposed, "title": "Note 1"}]
    assert (report["active_before"], report["active_after"]) == (2, 1)
    assert ledger.inspect(proposed)["status"] == "excluded"
    assert ledger.inspect(kept)["status"] == "active"
    outbox = ledger.conn.execute(
        "SELECT operation FROM learning_outbox WHERE note_id=?", (proposed,)
    ).fetchone()
    assert outbox[0] == "remove"


def test_exclude_injected_reports_missing_transcript_as_unverifiable(store, tmp_path, capsys):
    database, ledger = store
    injected = "Show the setup steps in order."
    verified = learn_claude(ledger, 1, injected, "one")
    missing = learn_claude(ledger, 2, "Use short progress updates.", "missing")
    cite(ledger, missing, verified)
    projects = tmp_path / "projects"
    transcript(projects, "one", injected, injected=True)

    report = run(database, projects, capsys, "--apply")
    assert report["unverifiable_count"] == 1
    assert report["unverifiable"] == [{"note_id": missing, "title": "Note 2"}]
    assert ledger.inspect(missing)["status"] == "active"


def test_exclude_injected_finds_transcript_in_hidden_directory(store, tmp_path, capsys):
    database, ledger = store
    text = "Use short progress updates."
    note_id = learn_claude(ledger, 1, text, "one")
    projects = tmp_path / "projects"
    transcript(projects / ".archive" / "sample", "one", text, injected=True)

    report = run(database, projects, capsys, "--apply")
    assert report["proposed"] == [{"note_id": note_id, "title": "Note 1"}]
    assert (report["active_before"], report["active_after"]) == (1, 0)
    status = ledger.conn.execute("SELECT status FROM learning_sources").fetchone()[0]
    assert status == "excluded"


def test_exclude_injected_checks_all_transcript_copies(store, tmp_path, capsys):
    database, ledger = store
    text = "Use short progress updates."
    learn_claude(ledger, 1, text, "one")
    projects = tmp_path / "projects"
    transcript(projects / ".archive", "one", text, injected=True)
    transcript(projects / "sample", "one", text, injected=False)

    report = run(database, projects, capsys)
    assert report["active_notes"] == 1
    assert report["proposed_count"] == report["unverifiable_count"] == 0
