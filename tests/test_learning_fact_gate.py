# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check fact admission and bulk exclusion with fictional transcript text."""

import json
import sqlite3
from contextlib import closing

import pytest

from noblivion import db, learning_cli
from noblivion.learning import LearningLedger
from noblivion.learning_extract import FACT_GATE_CONTRACT, is_noise_fact, validate_extraction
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
    "`settings.toml`",
    "/opt/sample/current/reader",
    "`assets/colors.json`\n`assets/icons`",
    "parser.cfg:18:4: error: invalid entry",
    "reader: cannot read 'missing.ini': [Errno 2] No such file or directory",
    "FAILED tests/test_reader.py::test_empty_input - missing fixture",
    "20 passed, 1 subtest failed in 0.30s",
    "12 passed; zero failures, errors or skips.",
    '```\nrows = load_rows("entries.csv")\n```',
    "with open_input() as stream:\n    return read_rows(stream)",
    "for item in a b c; do",
    "ALTER TABLE readings\n    ADD COLUMN recorded_at TEXT;",
    "## feature/index...upstream/main [behind 4]",
    "CLOSED 42ac7f91",
    "LIVE: reader=12ac7f91 writer=12ac7f91",
    "BLOCKING  type check — IN_PROGRESS\nOPTIONAL  import check — QUEUED",
    '"compact": false',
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
    "The daemon reads `settings.toml` on startup.",
    "PORT = 8443",
    "Host primary\nHost backup",
    "Primary\nx86_64",
    "8 failed in 2s\nCheck the fixture path when the suite runs outside the project root.",
    "62:  The config still reads the old key, so a migration must retain it.",
    "# Keep one pool per worker because a fork cannot share an open connection.\npool = connect()",
    "If the change is merged, a scheduled job rebuilds the index.",
]


@pytest.mark.parametrize("statement", NOISE)
def test_fact_gate_rejects_transcript_fragments(statement):
    assert is_noise_fact(statement)


@pytest.mark.parametrize("statement", USEFUL)
def test_fact_gate_keeps_useful_statements(statement):
    assert not is_noise_fact(statement)


@pytest.mark.parametrize("statement, legacy_accepts", [(NOISE[0], False), ("settings.toml", True)])
def test_extraction_drops_only_the_noise_fact(statement, legacy_accepts):
    noisy = source(statement)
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
    legacy = validate_extraction(response(candidates), [noisy, useful], extended_fact_gate=False)
    assert any(item["logical_key"] == "noisy-fact" for item in legacy["accepted"]) is legacy_accepts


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


@pytest.mark.parametrize("contract, action", [(4, "add"), (FACT_GATE_CONTRACT, "reject")])
def test_ledger_uses_frozen_fact_gate_for_saved_work(tmp_path, contract, action):
    with closing(db.open_db(tmp_path / "test.db", create=True)) as conn:
        ledger = LearningLedger(conn)
        payload = batch(text="`settings.toml`")
        ledger.capture_batch(payload)
        job = ledger.claim("worker")
        ledger.checkpoint(
            job["id"],
            job["lease_token"],
            {"execution_fingerprint": "f" * 64, "execution_configuration": {"contract": contract}},
        )
        saved = decision(payload) | {"category": "fact", "scope": "project"}
        result = ledger.finish(job["id"], job["lease_token"], [saved])
        assert result[0]["action"] == action


@pytest.mark.parametrize("secret", ["password: fake-example-secret", "0123456789abcdef" * 4])
def test_exclude_noise_facts_previews_and_uses_ledger(tmp_path, capsys, monkeypatch, secret):
    path = tmp_path / "test.db"
    args = ["--database", str(path), "exclude-noise-facts"]
    long_statement = USEFUL[1] + " Details apply to each release." * 8
    with closing(db.open_db(path, create=True)) as conn:
        ledger = LearningLedger(conn)
        payload = batch(text=USEFUL[0])
        ledger.capture_batch(payload)
        job = ledger.claim("worker")
        seed = decision(payload) | {"category": "fact", "scope": "project"}
        note_id = ledger.finish(job["id"], job["lease_token"], [seed])[0]["note_id"]
        ledger.capture_batch(batch(2, USEFUL[1]))
        ledger.capture_batch(batch(3, USEFUL[0], session="another-session"))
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
                        ("useful", "active", "fact", long_statement),
                        ("workflow", "active", "workflow", secret),
                        ("excluded", "excluded", "fact", NOISE[0]),
                    )
                ],
            )
            conn.executemany(
                "INSERT INTO learning_evidence SELECT ?,revision,?,source_hash,start,end,quote "
                "FROM learning_evidence WHERE note_id=?",
                [
                    ("useful", "source-3", note_id),
                    ("workflow", "source-1", note_id),
                    ("noise-0", "source-1", note_id),
                    ("excluded", "source-3", note_id),
                ],
            )
            conn.execute(
                "INSERT INTO learning_evidence SELECT 'noise-0',1,id,sha256,0,length(content),"
                "content FROM learning_sources WHERE id='source-2'"
            )

        connect = sqlite3.connect

        def connect_read_only(database, *, uri):
            assert uri and database == path.as_uri() + "?mode=ro"
            return connect(database, uri=uri)

        with monkeypatch.context() as patch:
            patch.setattr(db, "open_db", lambda *a, **k: pytest.fail("dry run must open read-only"))
            patch.setattr(sqlite3, "connect", connect_read_only)
            assert learning_cli.main(args) == 0
        preview = json.loads(capsys.readouterr().out)
        assert preview["count"] == 22
        assert len(preview["samples"]) == 20
        assert all(sample["statement"] in NOISE for sample in preview["samples"])
        assert preview["collateral_count"] == 2
        assert preview["collateral_samples"] == [
            {"note_id": "useful", "category": "fact", "statement": long_statement[:200]},
            {"note_id": "workflow", "category": "workflow", "statement": "[REDACTED]"},
        ]
        assert ledger.inspect(note_id)["status"] == "active"

        conn.execute(
            "CREATE TRIGGER lose_collateral AFTER UPDATE OF status ON learning_notes "
            "WHEN NEW.note_id='noise-0' BEGIN "
            "UPDATE learning_notes SET status='excluded' WHERE note_id='useful'; END"
        )
        assert learning_cli.main([*args, "--apply"]) == 1
        assert "could not protect active notes: useful" in capsys.readouterr().err
        assert ledger.inspect("noise-0")["status"] == ledger.inspect("useful")["status"] == "active"
        conn.execute("DROP TRIGGER lose_collateral")

        assert learning_cli.main([*args, "--apply"]) == 0
        applied = json.loads(capsys.readouterr().out)
        assert (applied["active_before"], applied["active_after"], applied["excluded"]) == (
            24,
            2,
            22,
        )
        assert applied["protected_count"] == applied["collateral_count"] == 2
        assert applied["collateral_samples"] == preview["collateral_samples"]
        assert ledger.inspect(note_id)["status"] == "excluded"
        assert dict(conn.execute("SELECT id,status FROM learning_sources")) == {
            "source-1": "eligible",
            "source-2": "excluded",
            "source-3": "eligible",
        }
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


def test_fact_gate_parses_code_without_warnings():
    import warnings

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        is_noise_fact("x = 1if True else 2")
        is_noise_fact('pattern = "\\d+"')
    assert caught == []
