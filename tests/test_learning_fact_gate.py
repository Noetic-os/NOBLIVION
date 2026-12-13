# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check fact admission and bulk exclusion with fictional transcript text."""

import json
from contextlib import closing

import pytest

from noblivion import db, learning_cli
from noblivion.learning import LearningLedger
from noblivion.learning_extract import is_noise_fact, validate_extraction
from test_learning import batch, decision
from test_learning_extract import proposal, response, source

NOISE = [
    "======== 1,803 passed, 21 skipped, 3 xfailed, 2 passing subtests in 9.10s ========",
    "8 failed, 1 error",
    "def sink(value):",
    "async def read_total(path: str) -> int:",
    "class SampleReader(BaseReader):",
    "read_total(path: str) -> int",
    "read_totals(path) -> dict[str, int] | None",
    "read_total(path: str)",
    '"""Return a copy of the input."""',
    "Docstring: Return the current row.",
    ":returns: A copy of the input.",
    "fix(parser): handle empty records",
    "ab12fe9 Fallback: use the default color",
    "HEAD is now at ca1234e Rebuild the index",
    "ae34b77..fa61ce9  feature -> main",
    "recorded PASS for PR #72 head da89f12c",
    "PR #72 head da89f12c: PASS",
    "PR 72 is merged (da89f12c)",
    "ValueError: invalid field count",
    "/bin/bash: line 1: sample.txt: No such file or directory",
]

USEFUL = [
    "The store listens on a loopback port read from store.json.",
    "Release builds need Python 3.10 or later.",
    "read_total(path: str) returns zero for empty files.",
    "load() -> the default config when the file is absent.",
    "The reader raises ValueError when a field is missing.",
    "A test run with 2 skipped checks fails the release gate.",
    "PR #72 is merged by a bot once both checks pass.",
    "The documentation says to use a loopback port.",
    "1000000 records fit in one segment.",
]


@pytest.mark.parametrize("statement", NOISE)
def test_fact_gate_rejects_transcript_fragments(statement):
    assert is_noise_fact(statement)


@pytest.mark.parametrize("statement", USEFUL)
def test_fact_gate_keeps_useful_statements(statement):
    assert not is_noise_fact(statement)


def test_extraction_drops_only_the_noise_fact():
    noisy = source(NOISE[0])
    useful = source(USEFUL[0], ident="s2")

    def candidate(record, category, key):
        return {**proposal(record), "category": category, "scope": "project", "logical_key": key}

    candidates = [
        candidate(noisy, "fact", "noisy-fact"),
        candidate(useful, "fact", "useful-fact"),
    ]
    for category in ("workflow", "decision", "preference"):
        candidates.append(candidate(noisy, category, category))
    result = validate_extraction(response(candidates), [noisy, useful])
    assert [item["logical_key"] for item in result["accepted"]] == [
        "useful-fact",
        "workflow",
        "decision",
        "preference",
    ]


def test_ledger_rejects_a_noise_fact_from_saved_work(tmp_path):
    with closing(db.open_db(tmp_path / "test.db", create=True)) as conn:
        ledger = LearningLedger(conn)
        payload = batch(text=NOISE[0])
        ledger.capture_batch(payload)
        job = ledger.claim("worker")
        saved = decision(payload) | {"category": "fact", "scope": "project"}
        result = ledger.finish(job["id"], job["lease_token"], [saved])
        assert result[0]["action"] == "reject"
        assert ledger.current_notes("test", "sample-project") == []


def test_exclude_noise_facts_previews_and_uses_ledger(tmp_path, capsys, monkeypatch):
    path = tmp_path / "test.db"
    args = ["--database", str(path), "exclude-noise-facts"]
    with closing(db.open_db(path, create=True)) as conn:
        ledger = LearningLedger(conn)
        payload = batch(text=USEFUL[0])
        ledger.capture_batch(payload)
        job = ledger.claim("worker")
        seed = decision(payload) | {"category": "fact", "scope": "project"}
        note_id = ledger.finish(job["id"], job["lease_token"], [seed])[0]["note_id"]
        # Simulate a fact stored before the gate, with a real source and outbox entry.
        with db.write_tx(conn):
            conn.execute(
                "UPDATE learning_notes SET statement=? WHERE note_id=?", (NOISE[0], note_id)
            )
            conn.executemany(
                "INSERT INTO learning_notes SELECT ?,project,root,?,?,revision,?,scope,?,title,"
                "?,observed_at,effective_at,file_hash,created_at,updated_at "
                "FROM learning_notes WHERE note_id=?",
                [
                    (key, key, key, status, category, statement, note_id)
                    for key, status, category, statement in (
                        *[(f"noise-{i}", "active", "fact", NOISE[1]) for i in range(21)],
                        ("useful", "active", "fact", USEFUL[1]),
                        ("workflow", "active", "workflow", NOISE[0]),
                        ("excluded", "excluded", "fact", NOISE[0]),
                    )
                ],
            )

        with monkeypatch.context() as patch:
            patch.setattr(db, "open_db", lambda *a, **k: pytest.fail("dry run must open read-only"))
            assert learning_cli.main(args) == 0
        preview = json.loads(capsys.readouterr().out)
        assert preview["count"] == 22
        assert len(preview["samples"]) == 20
        assert all(sample["statement"] in NOISE for sample in preview["samples"])
        assert ledger.inspect(note_id)["status"] == "active"
        assert conn.execute("SELECT status FROM learning_sources").fetchone()[0] == "eligible"

        assert learning_cli.main([*args, "--apply"]) == 0
        assert json.loads(capsys.readouterr().out)["excluded"] == 22
        assert ledger.inspect(note_id)["status"] == "excluded"
        assert conn.execute("SELECT status FROM learning_sources").fetchone()[0] == "excluded"
        assert (
            conn.execute(
                "SELECT operation FROM learning_outbox WHERE note_id=?", (note_id,)
            ).fetchone()[0]
            == "remove"
        )
        assert [
            row[0]
            for row in conn.execute(
                "SELECT note_id FROM learning_notes WHERE status='active' ORDER BY note_id"
            )
        ] == ["useful", "workflow"]
        assert learning_cli.main([*args, "--apply"]) == 0
        assert json.loads(capsys.readouterr().out)["excluded"] == 0
