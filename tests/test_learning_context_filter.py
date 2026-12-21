# SPDX-License-Identifier: AGPL-3.0-or-later
"""Prompt term filtering preserves context and avoids work on unrelated rows."""

from itertools import count
from unittest.mock import Mock
from uuid import UUID

import pytest

from noblivion import learning, learning_consolidation
from noblivion.learning_consolidation import ConsolidationSettings
from test_learning_consolidation import learn, ledgers, proposal, verdict  # noqa: F401


def admit(store, note, statement):
    claim = store.stage(proposal(store, [note], statement=statement), "test", "demo")
    return store.admit(claim["claim_id"], verdict(claim))


def test_unmatched_rows_skip_evidence_and_checks(ledgers, monkeypatch):  # noqa: F811
    ledger, store = ledgers
    matching = learn(ledger, 1, "Cobalt service listens on port 4317.")
    learn(ledger, 2, "Amber dashboard listens on port 5234.")
    learn(ledger, 3, "Use short messages.", category="workflow", scope="general", root="other")
    general = learn(
        ledger,
        4,
        "Use cobalt service for tests.",
        category="workflow",
        scope="general",
        root="other",
    )
    claim = admit(store, matching, "Cobalt service accepts connections.")
    admit(store, matching, "Local connections use port 4317.")
    noise = Mock(wraps=learning_consolidation.is_noise_note)
    validate = Mock(wraps=store.validate_supports)
    inspect = Mock(wraps=store.inspect)
    monkeypatch.setattr(learning_consolidation, "is_noise_note", noise)
    monkeypatch.setattr(store, "validate_supports", validate)
    monkeypatch.setattr(store, "inspect", inspect)
    statements = []
    ledger.conn.set_trace_callback(statements.append)
    try:
        result = store.context("test", "demo", "cobalt service")
    finally:
        ledger.conn.set_trace_callback(None)
    evidence = [
        s
        for s in statements
        if s.startswith("SELECT source_id,source_hash,start,end,quote FROM learning_evidence ")
    ]
    assert len(evidence) == 2
    assert all(any(note["note_id"] in s for s in evidence) for note in (matching, general))
    assert {call.args[0]["note_id"] for call in noise.call_args_list} == {
        matching["note_id"],
        general["note_id"],
    }
    assert noise.call_count == 2
    assert validate.call_count == 3
    assert {ref["note_id"] for call in validate.call_args_list for ref in call.args[0]} == {
        matching["note_id"],
        general["note_id"],
    }
    inspect.assert_called_once_with(claim["claim_id"])
    assert {item["claim_id"] for item in result["claims"]} == {
        "note:" + matching["note_id"],
        "note:" + general["note_id"],
        claim["claim_id"],
    }


@pytest.fixture
def mixed_context(ledgers, monkeypatch):  # noqa: F811
    ledger, store = ledgers
    ids = count(1)
    monkeypatch.setattr(learning, "_id", lambda: str(UUID(int=next(ids))))
    store.settings = ConsolidationSettings(max_context_claims=4)
    a = learn(ledger, 1, "Cobalt service listens on port 4317.")
    b = learn(ledger, 2, "Cobalt service binds on loopback.")
    amber = learn(ledger, 3, "Amber dashboard listens on port 5234.")
    general = learn(
        ledger,
        4,
        "Use cobalt service for tests.",
        category="workflow",
        scope="general",
        root="other",
    )
    noise = learn(ledger, 5, "Cobalt service reports health.")
    invalid = learn(ledger, 6, "Cobalt service uses a socket.")
    invalid_claim = admit(store, invalid, "Cobalt service uses local sockets.")
    first, second = sorted(
        [admit(store, note, "Cobalt service accepts connections.") for note in (a, b)],
        key=lambda c: c["claim_id"],
    )
    other = admit(store, amber, "Amber dashboard accepts connections.")
    ledger.conn.execute(
        "UPDATE learning_notes SET statement=? WHERE note_id=?",
        ('{"cobalt":"service"}', noise["note_id"]),
    )
    ledger.conn.execute(
        "UPDATE learning_sources SET status='excluded' WHERE id=?",
        (invalid["evidence"][0]["source_id"],),
    )
    assert invalid_claim["status"] == "active"

    def note_item(note, kind="observation", category="fact", scope="project", root="demo"):
        return {
            "claim_id": "note:" + note["note_id"],
            "revision": 1,
            "statement": note["statement"],
            "kind": kind,
            "category": category,
            "scope": scope,
            "root": root,
            "observed_at": "2026-10-13",
            "effective_at": None,
            "supports": store.note_supports(note),
        }

    def claim_item(claim, statement):
        return {
            "claim_id": claim["claim_id"],
            "revision": 2,
            "statement": statement,
            "kind": "inference",
            "category": "fact",
            "scope": "project",
            "root": "demo",
            "observed_at": "2026-10-13",
            "effective_at": None,
            "supports": claim["supports"],
            "support_dates": ["2026-10-13"],
        }

    cobalt = claim_item(first, "Cobalt service accepts connections.")
    cobalt["supports"] = first["supports"] + second["supports"]
    cobalt["equivalent_claims"] = [{"claim_id": second["claim_id"], "revision": 2}]
    return store, {
        "a": note_item(a),
        "b": note_item(b),
        "amber": note_item(amber),
        "general": note_item(general, "explicit_statement", "workflow", "general", "other"),
        "cobalt": cobalt,
        "other": claim_item(other, "Amber dashboard accepts connections."),
    }


@pytest.mark.parametrize(
    "query,selected,deferred",
    [
        ("cobalt service", ["a", "b", "general", "cobalt"], []),
        ("amber dashboard", ["amber", "other"], []),
        ("cobalt", ["a", "b", "general", "cobalt"], []),
        ("the status of it", [], []),
        ("", ["a", "b", "amber", "general"], ["cobalt", "other"]),
        ("  ", ["a", "b", "amber", "general"], ["cobalt", "other"]),
    ],
)
def test_context_result_matches_previous_order(mixed_context, query, selected, deferred):
    store, items = mixed_context
    # The expected lines use the fixture's generated identities and exact supports.
    a, b, amber, general, cobalt, other = (
        items[k] for k in ("a", "b", "amber", "general", "cobalt", "other")
    )
    lines = {
        "a": "- [observation fact demo 2026-10-13] Cobalt service listens on port 4317. "
        f"[claim:{a['claim_id']} revision:1 supports:{a['supports'][0]['support_id']}]",
        "b": "- [observation fact demo 2026-10-13] Cobalt service binds on loopback. "
        f"[claim:{b['claim_id']} revision:1 supports:{b['supports'][0]['support_id']}]",
        "amber": "- [observation fact demo 2026-10-13] Amber dashboard listens on port 5234. "
        f"[claim:{amber['claim_id']} revision:1 supports:{amber['supports'][0]['support_id']}]",
        "general": "- [explicit_statement workflow other 2026-10-13] Use cobalt service for tests. "
        f"[claim:{general['claim_id']} revision:1 supports:{general['supports'][0]['support_id']}]",
        "cobalt": "- [inference fact demo 2026-10-13] Cobalt service accepts connections. "
        f"[claim:{cobalt['claim_id']} revision:2 supports:{cobalt['supports'][0]['support_id']},"
        f"{cobalt['supports'][1]['support_id']} "
        f"equivalent:{cobalt['equivalent_claims'][0]['claim_id']}@2]",
        "other": "- [inference fact demo 2026-10-13] Amber dashboard accepts connections. "
        f"[claim:{other['claim_id']} revision:2 supports:{other['supports'][0]['support_id']}]",
    }
    assert store.context("test", "demo", query) == {
        "context": "\n".join(lines[k] for k in selected),
        "claims": [items[k] for k in selected],
        "conflicts": [],
        "deferred": [
            {"claim_id": claim_id, "reason": "context limit"}
            for claim_id in sorted(items[k]["claim_id"] for k in deferred)
        ],
        "reason": None,
    }
