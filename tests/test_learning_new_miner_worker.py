# SPDX-License-Identifier: AGPL-3.0-or-later
"""The nightly worker with the new miner: temporary stores and a fake model (NOBLIVION-296)."""

import json
import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from noblivion import embedding, learning_miner_worker, learning_runtime
from noblivion.learning import (
    BudgetExceeded,
    BudgetLimits,
    ConcurrencyExceeded,
    LearningLedger,
    LeaseLost,
    StepAside,
    text_hash,
)
from noblivion.learning_miner import (
    CHECK_SCHEMA,
    COMPARE_SCHEMA,
    JUDGE_SCHEMA,
    MAX_OUTPUT_TOKENS,
    QUESTIONS_SCHEMA,
    READ_SCHEMA,
    Miner,
    ebnf,
)
from noblivion.learning_miner_worker import CHECK_ANSWER, CHECK_GRAMMAR, MinerMemory
from noblivion.learning_night import markdown, night_report
from noblivion.learning_worker import (
    LearningWorker,
    LetterResponse,
    ProviderError,
    ProviderResponse,
    WorkerSettings,
)
from test_learning_miner import (
    EXTRA,
    LONG_RULE,
    RULE,
    add,
    compare_answer,
    judge,
    proposal,
    questions,
    read,
    unsupported,
    unsure,
    yes,
)
from test_learning_nearest import Service
from test_learning_night_window import INSIDE, at, manual_pool
from test_learning_parallel import FakeStore, capture, rows, wait_for, write_settings

ANSWERS = {
    ebnf(READ_SCHEMA): lambda payload, schema: read(proposal()),
    ebnf(CHECK_SCHEMA): yes,
    ebnf(JUDGE_SCHEMA): judge,
    ebnf(QUESTIONS_SCHEMA): questions,
    ebnf(COMPARE_SCHEMA): add,
}
SCHEMAS = {
    ebnf(schema): schema
    for schema in (READ_SCHEMA, CHECK_SCHEMA, JUDGE_SCHEMA, QUESTIONS_SCHEMA, COMPARE_SCHEMA)
}
LIMITS = BudgetLimits(max_calls=1000, max_seconds=10**7, max_tokens=10**9)
SUPPORT_YES = '{"supported": true, "sure": 95, "kind": "none"}'
SUPPORT_NO = '{"supported": false, "sure": 100, "kind": "changed condition"}'
CHECK_REPLY = json.dumps(CHECK_ANSWER)


class Model:
    """A server with both features. ``before`` can replace or break the nth real call."""

    endpoint, model = "http://127.0.0.1:9/v1", "fixture-model"

    def __init__(
        self, before=lambda number, kind: None, check=CHECK_REPLY, letters=None, schema_check=None
    ):
        self.before, self.check, self.check_letters = before, check, letters or {"A": 1.0}
        self.schema_check = schema_check
        self.served_model = None
        self.checks, self.sent, self.old = [], [], 0
        self.forms = []
        self.before_old = lambda: None

    def estimate_cost(self, tokens):
        return 0.0

    def answer(self, kind, request, default):
        self.sent.append((kind, json.dumps(request)))
        answer = self.before(len(self.sent), kind)
        answer = default() if answer is None else answer
        if isinstance(answer, Exception):
            raise answer
        return self.served(answer)

    def served(self, reply):
        return SimpleNamespace(**{**vars(reply), "model": self.served_model})

    def letters(self, messages, letters, *, timeout, reasoning_effort):
        assert timeout == 300 and reasoning_effort == "none"
        if len(messages) == 1:
            self.checks.append("logprobs")
            if isinstance(self.check_letters, Exception):
                raise self.check_letters
            return self.served(LetterResponse(self.check_letters, 9))
        return self.answer("letters", messages, lambda: LetterResponse(unsure(messages), 9, None))

    def complete(
        self,
        messages,
        *,
        max_tokens,
        timeout,
        grammar=None,
        response_schema=None,
        reasoning_effort=None,
        thinking=False,
        temperature=0,
        seed=None,
    ):
        if thinking:
            assert timeout == 300 and max_tokens == 6000
            assert grammar is response_schema is reasoning_effort is None
            request = {"messages": messages, "temperature": temperature, "seed": seed}
            return self.answer("support", request, lambda: ProviderResponse(SUPPORT_YES, 700))
        if grammar is None and (response_schema is None or reasoning_effort != "none"):
            self.old += 1
            self.before_old()
            return ProviderResponse('{"version":1,"candidates":[]}', 50)
        assert timeout == 300 and reasoning_effort == "none"
        form = "grammar" if grammar is not None else "json_schema"
        if max_tokens == 32:
            assert grammar == CHECK_GRAMMAR or response_schema == {
                "type": "object",
                "properties": {"answer": {"type": "string", "enum": ["blue"]}},
                "required": ["answer"],
                "additionalProperties": False,
            }
            self.checks.append(form)
            check = (
                self.schema_check
                if form == "json_schema" and self.schema_check is not None
                else self.check
            )
            if isinstance(check, Exception):
                raise check
            return self.served(ProviderResponse(check, 9))
        assert max_tokens == MAX_OUTPUT_TOKENS
        self.forms.append(form)
        if grammar is None:
            grammar = ebnf(response_schema)
        elif response_schema is not None:
            assert SCHEMAS[grammar] == response_schema
        payload = messages[1]["content"]
        if SCHEMAS[grammar] is not READ_SCHEMA:
            payload = json.loads(payload)

        def default():
            return ProviderResponse(json.dumps(ANSWERS[grammar](payload, SCHEMAS[grammar])), 99)

        return self.answer("complete", messages, default)


@pytest.fixture
def store(tmp_path):
    return FakeStore(tmp_path)


def run(store, model, *, memory=None, miner="new", pool=None, wrap=None, **options):
    with store.connection() as conn:
        conn.execute("UPDATE learning_jobs SET next_attempt=0 WHERE status='pending'")
        ledger = learning_runtime.PooledLedger(conn, pool or manual_pool(store))
        if wrap:
            wrap(ledger)
        worker = LearningWorker(
            ledger,
            model,
            WorkerSettings(window_chars=4096),
            LIMITS,
            miner=miner,
            memory=memory,
            **options,
        )
        return worker.run_once()


def job(store):
    [row] = rows(store, "SELECT * FROM learning_jobs WHERE kind='extract'")
    return {**row, "progress": json.loads(row["progress"])}


def notes(store):
    return [row["statement"] for row in rows(store, "SELECT statement FROM learning_notes")]


def support_requests(model):
    return [json.loads(request) for kind, request in model.sent if kind == "support"]


@pytest.mark.parametrize(
    "look,answer",
    [
        (1, SUPPORT_NO),
        (2, SUPPORT_NO),
        (3, SUPPORT_NO),
        (1, '{"supported": true, "sure": 94, "kind": "none"}'),
        (1, '{ "supported": false }'),
        (1, '{"kind": {}, "sure": "unknown", "supported": false}'),
        (1, SUPPORT_YES + '\n{ "kind": [], "supported": false }'),
    ],
)
def test_support_looks_stop_on_the_first_rejection(store, look, answer):
    capture(store, 1, RULE)

    def before(number, kind):
        if kind == "support" and len(support_requests(model)) == look:
            return ProviderResponse(answer, 700)

    model = Model(before)
    assert run(store, model)["status"] == "done"
    assert notes(store) == []
    assert len(support_requests(model)) == look
    assert job(store)["progress"]["miner"]["rejected"]["support_looks"] == 1


@pytest.mark.parametrize(
    "answer",
    [
        ProviderError("length", tokens=6000),
        ProviderError("incomplete", tokens=700),
        ProviderError("empty", tokens=700),
        "No JSON in this answer.",
        '{"sure": 95, "kind": "none"}',
        '{"supported": true, "sure":',
        '{"supported": 1, "sure": 95, "kind": "none"}',
        '{"supported": true, "kind": "none"}',
        '{"supported": true, "sure": "95", "kind": "none"}',
        '{"supported": true, "sure": -1, "kind": "none"}',
        '{"supported": true, "sure": 101, "kind": "none"}',
        '{"supported": true, "sure": 95}',
        '{"supported": true, "sure": 95, "kind": " "}',
        '{"supported": true, "sure": 95, "kind": []}',
    ],
)
def test_an_unusable_support_answer_recovers_on_the_second_try(store, answer):
    capture(store, 1, RULE)
    if isinstance(answer, str):
        answer = ProviderResponse(answer, 700)

    def before(number, kind):
        if kind == "support" and len(support_requests(model)) == 2:
            return answer

    model = Model(before)
    assert run(store, model)["status"] == "done"
    assert notes(store) == [RULE]
    first, broken, retry, third = support_requests(model)
    assert retry["messages"] == broken["messages"]
    assert retry["temperature"] == 0.7
    assert retry["seed"] not in {first["seed"], broken["seed"], third["seed"]}
    assert len(rows(store, "SELECT 1 FROM learning_budget")) == 2 + len(model.sent) == 14
    assert "rejected" not in job(store)["progress"]["miner"]


@pytest.mark.parametrize(
    "answer",
    [
        '{ "supported": true, "sure": 95, "kind": "none" }',
        SUPPORT_NO + '\n{\n "sure": 95, "kind": "none", "supported": true\n}\n{"extra": 1}',
    ],
)
def test_support_uses_the_last_json_object_with_supported(store, answer):
    capture(store, 1, RULE)
    model = Model(lambda number, kind: ProviderResponse(answer, 700) if kind == "support" else None)
    assert run(store, model)["status"] == "done"
    assert notes(store) == [RULE]
    assert len(support_requests(model)) == 3


def test_three_unusable_support_answers_leave_the_batch_and_its_text_for_retry(store, monkeypatch):
    other = "Keep the notebook on the top shelf."
    text = f"{RULE}\n{other}"
    capture(store, 1, text)
    monkeypatch.setitem(
        ANSWERS,
        ebnf(READ_SCHEMA),
        lambda payload, schema: read(proposal(), proposal(2, title="Notebook shelf", lesson=other)),
    )
    faults = iter(
        [
            ProviderError("empty", tokens=700),
            ProviderResponse("No JSON", 700),
            ProviderResponse('{"supported": true, "sure": 95}', 700),
        ]
    )

    def before(number, kind):
        if kind == "support" and len(support_requests(model)) > 3:
            return next(faults)

    model, memory = Model(before), MinerMemory()
    result = run(store, model, memory=memory, batch=True)
    assert result["status"] in {"deferred", "failed"}
    ident = result["job_id"]
    assert rows(store, "SELECT status FROM learning_jobs WHERE id=?", (ident,)) == [
        {"status": "pending"}
    ]
    assert notes(store) == []
    assert rows(store, "SELECT last_seq FROM learning_session_watermarks") == []
    with store.connection() as conn:
        [source] = LearningLedger(conn)._job_sources(ident)
        assert source["content"] == text
    looks = support_requests(model)
    assert len(looks) == 6
    for look in looks[:3]:
        assert json.loads(look["messages"][1]["content"])["lesson"] == RULE
    for look in looks[3:]:
        assert json.loads(look["messages"][1]["content"])["lesson"] == other
    assert len({look["seed"] for look in looks[3:]}) == 3
    assert [look["temperature"] for look in looks[3:]] == [0, 0.7, 0.7]

    faults = iter([ProviderResponse("Still no JSON", 700), ProviderError("incomplete", tokens=700)])
    model.before = lambda number, kind: next(faults, None) if kind == "support" else None
    result = run(store, model, memory=memory, batch=True)
    assert result["status"] == "done" and result["job_id"] == ident
    assert sorted(notes(store)) == sorted([RULE, other])
    assert len(rows(store, "SELECT 1 FROM learning_revisions")) == 2
    assert rows(store, "SELECT last_seq FROM learning_session_watermarks") == [{"last_seq": 1}]
    assert support_requests(model)[6:9] == looks[3:]
    assert [look["seed"] for look in support_requests(model)[9:]] == [2, 3]


def test_three_support_looks_save_the_lowest_certainty_and_charge_the_budget(store):
    capture(store, 1, RULE)
    answers = iter([SUPPORT_YES.replace("95", "100"), SUPPORT_YES, SUPPORT_YES.replace("95", "97")])
    model = Model(
        lambda number, kind: (
            ProviderResponse("Checked.\n" + next(answers), 700) if kind == "support" else None
        )
    )
    assert run(store, model)["status"] == "done"
    assert notes(store) == [RULE]
    looks = support_requests(model)
    assert [(look["temperature"], look["seed"]) for look in looks] == [
        (0, None),
        (0.7, 2),
        (0.7, 3),
    ]
    for look in looks:
        assert json.loads(look["messages"][1]["content"]) == {
            "title": "Setup notebook",
            "when": "During setup",
            "lesson": RULE,
            "quotes": [{"role": "human user", "quote": RULE}],
        }
    [revision] = rows(store, "SELECT snapshot FROM learning_revisions")
    assert json.loads(revision["snapshot"])["details"]["support_sure"] == 95
    budget = rows(store, "SELECT status,seconds FROM learning_budget ORDER BY created_at")
    assert len(budget) == 2 + len(model.sent) == 13
    assert budget[-3:] == [{"status": "settled", "seconds": 300}] * 3


@pytest.mark.parametrize("reason", ["transport", "timeout", "unavailable"])
def test_support_provider_error_leaves_the_job_and_its_source_for_retry(store, reason):
    capture(store, 1, RULE)
    memory = MinerMemory()
    model = Model(
        lambda number, kind: (
            ProviderError(reason, tokens=700)
            if kind == "support" and len(support_requests(model)) == 2
            else None
        )
    )
    assert run(store, model, memory=memory)["error"] == "Provider:" + reason
    assert job(store)["status"] == "pending" and notes(store) == []
    assert "rejected" not in job(store)["progress"]["miner"]
    with store.connection() as conn:
        [source] = LearningLedger(conn)._job_sources(job(store)["id"])
        assert source["content"] == RULE
    model.before = lambda number, kind: None
    assert run(store, model, memory=memory)["status"] == "done"
    assert notes(store) == [RULE]
    assert [look["seed"] for look in support_requests(model)] == [None, 2, 2, 3]


@pytest.mark.parametrize("limit", [{"max_calls": 11}, {"max_seconds": 3300}, {}])
def test_support_looks_respect_the_budget_and_night_window(store, limit):
    capture(store, 1, RULE)
    pool, memory = manual_pool(store), MinerMemory()
    pool.budget = replace(LIMITS, **limit)

    def before(number, kind):
        if not limit and kind == "support":
            pool.clock = lambda: at(6, 0)

    model = Model(before)
    result = run(store, model, memory=memory, pool=pool)
    assert result["error"] == ("BudgetExceeded" if limit else "StepAside")
    assert len(support_requests(model)) == 1 and notes(store) == []
    assert job(store)["status"] == "pending"
    pool.clock = lambda: INSIDE
    pool.budget = LIMITS
    model.before = lambda number, kind: None
    assert run(store, model, memory=memory, pool=pool)["status"] == "done"
    assert notes(store) == [RULE]
    assert [look["seed"] for look in support_requests(model)] == [None, 2, 3]


# --- a whole job -----------------------------------------------------------


def test_a_job_ends_with_a_saved_lesson_and_every_call_is_in_the_budget(store):
    capture(store, 2, RULE + " {index}")
    model, memory = Model(), MinerMemory()
    result = run(store, model, memory=memory)
    assert result["status"] == "done" and result["results"][0]["action"] == "add"
    assert notes(store) == [RULE]
    assert model.checks == ["logprobs", "grammar"] and model.old == 0
    assert model.forms and set(model.forms) == {"grammar"}
    budget = rows(store, "SELECT * FROM learning_budget ORDER BY created_at")
    assert len(budget) == 2 + len(model.sent)
    assert {row["status"] for row in budget} == {"settled"}
    # Each call reserves the 300 s and the output limit that the miner passes.
    assert {row["seconds"] for row in budget} == {300}
    limits = {"letters": 1, "complete": MAX_OUTPUT_TOKENS, "support": 6000}
    kinds = [1, 32] + [limits[kind] for kind, _ in model.sent]
    assert len(budget) == len(kinds)
    assert all(row["tokens"] > kinds[i] for i, row in enumerate(budget))
    [done] = rows(store, "SELECT progress FROM learning_jobs WHERE status='done'")
    progress = json.loads(done["progress"])
    assert "execution_fingerprint" not in progress and "existing_notes" not in progress
    assert progress["miner"] == {"name": "new", "dropped": 0}
    assert progress["provider_metrics"]["calls"] == len(budget)
    # The server is asked for its features once per start.
    assert run(store, model, memory=memory)["status"] == "done"
    assert model.checks == ["logprobs", "grammar"]


def test_the_lease_covers_one_call_of_the_miner(store):
    capture(store, 1, RULE)
    left = []

    def look(number, kind):
        [row] = rows(store, "SELECT lease_until-strftime('%s','now') AS left FROM learning_jobs")
        left.append(row["left"])

    assert run(store, Model(look))["status"] == "done"
    assert min(left) > 300


# --- the feature check -----------------------------------------------------


@pytest.mark.parametrize("check", ['{"answer":"red"}', ProviderError("transport")])
def test_json_schema_saves_lessons_when_grammar_fails(store, check):
    capture(store, 1, RULE)
    model = Model(check=check, schema_check='\n{ "answer" : "blue" }\n')
    assert run(store, model)["status"] == "done"
    assert notes(store) == [RULE]
    assert model.checks == ["logprobs", "grammar", "json_schema"]
    assert model.forms and set(model.forms) == {"json_schema"} and model.old == 0


def test_grammar_accepts_different_space_and_needs_no_served_model(store):
    capture(store, 1, RULE)
    model = Model(check='\n{ "answer" : "blue" }\n')
    model.served = lambda reply: reply
    assert run(store, model)["status"] == "done"
    assert notes(store) == [RULE]
    assert model.checks == ["logprobs", "grammar"]
    assert model.forms and set(model.forms) == {"grammar"}


@pytest.mark.parametrize(
    "kind,content",
    [
        ("letters", None),
        ("support", None),
        ("complete", "{}"),
        ("complete", '{"checks":[0]}'),
        ("complete", '{"checks":[{"id":"private answer"}]}'),
        (
            "complete",
            '{"checks":[{"id":"private answer","proof":"","extra":"","supported":"maybe",'
            '"need":"","clear":"yes","lasting":"yes","useful":"yes"}]}',
        ),
    ],
)
def test_a_changed_model_server_retries_from_the_first_request(store, caplog, kind, content):
    capture(store, 1, RULE)
    memory = MinerMemory()
    model = Model(schema_check=CHECK_REPLY)
    model.served_model = "first-model"

    def change(number, call_kind):
        if number > 1 and call_kind == kind:
            model.check = '{"answer":"red"}'
            if content is not None:
                return ProviderResponse(content, 9)
            model.served_model = "second-model"

    model.before = change
    with caplog.at_level(logging.WARNING, logger="noblivion.learning"):
        result = run(store, model, memory=memory)
    assert result["error"] == "Provider:invalid"
    assert (job(store)["status"], job(store)["attempts"]) == ("pending", 1)
    assert notes(store) == []
    assert not memory._jobs
    [warning] = caplog.records
    assert "private answer" not in warning.getMessage()
    assert RULE not in warning.getMessage()

    old_calls, old_forms = len(model.sent), len(model.forms)
    model.before = lambda *_: None
    retry = run(store, model, memory=memory)
    assert retry["status"] == "done" and retry["job_id"] == result["job_id"]
    assert notes(store) == [RULE]
    assert model.checks == ["logprobs", "grammar", "logprobs", "grammar", "json_schema"]
    assert model.sent[old_calls] == model.sent[0]
    assert set(model.forms[old_forms:]) == {"json_schema"} and model.old == 0


@pytest.mark.parametrize("reason", ["length", "empty", "incomplete", "invalid"])
@pytest.mark.parametrize("kind", ["complete", "support"])
def test_an_unusable_reply_of_another_model_is_not_an_answer(store, kind, reason):
    """The other server obeys only the grammar; the remembered form gives no answer."""
    capture(store, 1, RULE)
    memory = MinerMemory()
    model = Model(check='{"answer":"red"}', schema_check=CHECK_REPLY)
    model.served_model = "first-model"

    def change(number, call_kind):
        if number > 1 and call_kind == kind:
            model.check, model.served_model = CHECK_REPLY, "second-model"
            return ProviderError(reason, tokens=9, model="second-model")

    model.before = change
    result = run(store, model, memory=memory)
    assert result["error"] == "Provider:invalid"
    assert (job(store)["status"], job(store)["attempts"]) == ("pending", 1)
    assert not memory._servers and not memory._jobs

    old_forms = len(model.forms)
    model.before = lambda *_: None
    assert run(store, model, memory=memory)["status"] == "done"
    assert notes(store) == [RULE]
    assert set(model.forms[old_forms:]) == {"grammar"} and model.old == 0


def test_a_late_reply_does_not_forget_a_newer_feature_check(caplog):
    entered, release = threading.Event(), threading.Event()

    def wait_on_old_request(number, kind):
        if number == 1:
            entered.set()
            assert release.wait(5)
            return ProviderResponse("{}", 9)

    model = Model(wait_on_old_request, schema_check=CHECK_REPLY)
    model.served_model = "first-model"
    memory = MinerMemory()
    worker = SimpleNamespace(
        provider=model,
        memory=memory,
        _reserved_call=lambda job, messages, state, send, **options: send(),
    )

    def adapter(job_id):
        return learning_miner_worker._Provider(worker, {"id": job_id}, {})

    def read_reply(provider):
        return provider.complete(
            [{"role": "system", "content": "Read the source."}, {"role": "user", "content": RULE}],
            max_tokens=MAX_OUTPUT_TOKENS,
            timeout=300,
            grammar=ebnf(READ_SCHEMA),
            response_schema=READ_SCHEMA,
            reasoning_effort="none",
        )

    first, second = adapter("first"), adapter("second")
    with ThreadPoolExecutor(max_workers=1) as threads:
        late = threads.submit(read_reply, first)
        try:
            assert entered.wait(5)
            model.served_model = "second-model"
            model.check = '{"answer":"red"}'
            with pytest.raises(learning_miner_worker._StopJob):
                read_reply(second)
            reply = read_reply(adapter("retry"))
        finally:
            release.set()
        with pytest.raises(learning_miner_worker._StopJob):
            late.result(timeout=5)

    assert read_reply(adapter("retry")) is reply
    assert model.checks == ["logprobs", "grammar", "logprobs", "grammar", "json_schema"]
    assert model.forms == ["grammar", "grammar", "json_schema"]
    assert len(caplog.records) == 1


@pytest.mark.parametrize(
    "features,missing",
    [
        ({"letters": ProviderError("invalid")}, "logprobs"),
        ({"letters": ProviderError("transport")}, "logprobs"),
        ({"check": "The red door is open."}, "grammar"),
        ({"check": '{"answer":"red"}'}, "grammar"),
        ({"check": ProviderError("length")}, "grammar"),
        ({"check": ProviderError("transport")}, "grammar"),
    ],
)
def test_a_server_without_a_feature_runs_the_old_miner(store, caplog, features, missing):
    capture(store, 2, RULE + " {index}")
    model, memory = Model(**features), MinerMemory()
    with caplog.at_level(logging.WARNING, logger="noblivion.learning"):
        assert run(store, model, memory=memory)["status"] == "done"
        assert run(store, model, memory=memory)["status"] == "done"
    checks = ["logprobs"] if missing == "logprobs" else ["logprobs", "grammar", "json_schema"]
    assert model.checks == checks and model.sent == [] and model.old == 2
    assert [record.getMessage() for record in caplog.records] == [
        f"the model server has no {missing}; the old miner runs until the next start"
    ]
    for row in rows(store, "SELECT progress FROM learning_jobs"):
        assert json.loads(row["progress"])["miner"] == {"name": "old", "missing": missing}
    # A new start asks again.
    assert MinerMemory()._servers == {}


@pytest.mark.parametrize("feature", ["letters", "check", "schema_check"])
def test_an_unreachable_server_is_not_a_missing_feature(store, feature):
    capture(store, 1, RULE)
    memory = MinerMemory()
    options = {"check": "{}"} if feature == "schema_check" else {}
    options[feature] = ProviderError("unavailable")
    model = Model(**options)
    assert run(store, model, memory=memory)["error"] == "Provider:unavailable"
    assert (job(store)["status"], job(store)["attempts"]) == ("pending", 0)
    assert memory._servers == {} and model.old == 0
    assert run(store, Model(), memory=memory)["status"] == "done"
    assert notes(store) == [RULE]


# --- stop and replay -------------------------------------------------------


@pytest.mark.parametrize("last", [1, 3, 6])
def test_a_stopped_job_keeps_its_attempt_and_asks_nothing_twice(store, last):
    capture(store, 1, RULE)
    pool, memory = manual_pool(store), MinerMemory()

    def close(number, kind):
        if number == last:
            pool.clock = lambda: at(6, 0)  # the window closes during this call

    model = Model(close)
    result = run(store, model, memory=memory, pool=pool)
    assert result["error"] == "StepAside" and len(model.sent) == last
    assert (job(store)["status"], job(store)["attempts"]) == ("pending", 0)
    assert notes(store) == [] and pool.slots.used == 0
    pool.clock = lambda: INSIDE
    assert run(store, model, memory=memory, pool=pool)["status"] == "done"
    assert notes(store) == [RULE]
    assert len(set(model.sent)) == len(model.sent)
    [count] = rows(store, "SELECT count(*) AS n FROM learning_budget")
    assert count["n"] == 2 + len(model.sent)  # a replay reserves nothing
    assert not memory._jobs


@pytest.mark.parametrize("last", [8, 9])
def test_the_same_question_is_reserved_and_replayed(store, monkeypatch, last):
    """The job stops just before or just after the last call, the same question."""
    _, memory = with_note(store)
    monkeypatch.setitem(ANSWERS, ebnf(COMPARE_SCHEMA), same)
    real = LearningLedger.save_lessons
    [before] = rows(store, "SELECT count(*) AS n FROM learning_budget")
    pool = manual_pool(store)

    def close(number, kind):
        if number == last == 8:
            pool.clock = lambda: at(6, 0)

    def stop(self, *args, **kwargs):
        raise StepAside("queue", 5)

    model = Model(close)
    if last == 9:
        monkeypatch.setattr(LearningLedger, "save_lessons", stop)
    assert run(store, model, memory=memory, pool=pool)["error"] == "StepAside"
    assert len(model.sent) == last
    pool.clock = lambda: INSIDE
    monkeypatch.setattr(LearningLedger, "save_lessons", real)
    result = run(store, model, memory=memory, pool=pool)
    assert [item["action"] for item in result["results"]] == ["strengthen"]
    assert len(set(model.sent)) == len(model.sent) == 9 and model.sent[-1][0] == "letters"
    [after] = rows(store, "SELECT count(*) AS n FROM learning_budget")
    assert after["n"] - before["n"] == 9  # a replay reserves nothing


def test_after_a_restart_the_job_starts_from_its_first_line(store):
    capture(store, 1, RULE)
    pool = manual_pool(store)

    def close(number, kind):
        pool.clock = lambda: at(6, 0)

    first, second = Model(close), Model()
    assert run(store, first, memory=MinerMemory(), pool=pool)["error"] == "StepAside"
    pool.clock = lambda: INSIDE
    assert run(store, second, memory=MinerMemory(), pool=pool)["status"] == "done"
    assert second.sent[0] == first.sent[0]


def test_a_request_that_the_miner_repeats_replays_its_second_answer(store):
    capture(store, 1, RULE)
    pool, memory = manual_pool(store), MinerMemory()

    def before(number, kind):
        if number == 1:
            return ProviderResponse("not JSON", 9)
        if number == 3:
            pool.clock = lambda: at(6, 0)

    model = Model(before)
    assert run(store, model, memory=memory, pool=pool)["error"] == "StepAside"
    assert model.sent[0] == model.sent[1]
    pool.clock = lambda: INSIDE
    assert run(store, model, memory=memory, pool=pool)["status"] == "done"
    assert notes(store) == [RULE] and model.sent.count(model.sent[0]) == 2


def test_the_memory_is_bounded_and_forgets_a_job_that_is_over(store):
    capture(store, 1, RULE)
    memory = MinerMemory()
    for number in range(learning_miner_worker.MEMORY_JOBS + 5):
        memory._replies(f"other-{number}")
    assert len(memory._jobs) == learning_miner_worker.MEMORY_JOBS
    seen = []

    def fail(number, kind):
        seen.append(len(memory._jobs))
        return ProviderError("transport") if number == 2 else None

    model = Model(fail)
    assert run(store, model, memory=memory)["error"] == "Provider:transport"
    assert list(memory._jobs) == [job(store)["id"]]  # it can run again
    with store.connection() as conn:
        conn.execute("UPDATE learning_jobs SET status='exhausted'")
        memory.prune(conn)
    assert not memory._jobs


# --- faults ----------------------------------------------------------------


@pytest.mark.parametrize(
    "fault,status,error,attempts",
    [
        (StepAside("queue", 5), "deferred", "StepAside", 0),
        (ConcurrencyExceeded("busy"), "deferred", "ConcurrencyExceeded", 0),
        (BudgetExceeded("spent"), "deferred", "BudgetExceeded", 0),
        (LeaseLost("gone"), "lease_lost", None, 1),
        (sqlite3.OperationalError("disk I/O error"), "failed", "OperationalError", 1),
        (ProviderError("transport"), "failed", "Provider:transport", 1),
        (ProviderError("invalid"), "failed", "Provider:invalid", 1),
        (ProviderError("incomplete"), "failed", "Provider:incomplete", 1),
        (ProviderError("empty"), "failed", "Provider:empty", 1),
        (ProviderError("unavailable"), "deferred", "Provider:unavailable", 0),
    ],
)
@pytest.mark.parametrize("last", [1, 2])
def test_a_fault_stops_the_job_and_todays_rule_applies(store, fault, status, error, attempts, last):
    """The first call is a read, the second a gate question: both must stop the job."""
    capture(store, 1, RULE)
    model = Model(
        lambda number, kind: fault if number == last and isinstance(fault, ProviderError) else None
    )

    def wrap(ledger):
        if not isinstance(fault, ProviderError):
            real = ledger.reserve

            def reserve(*args, **kwargs):
                if len(model.checks) == 2 and len(model.sent) == last - 1:
                    if isinstance(fault, LeaseLost):
                        ledger.conn.execute("UPDATE learning_jobs SET lease_until=0")
                    raise fault
                return real(*args, **kwargs)

            ledger.reserve = reserve

    result = run(store, model, wrap=wrap)
    assert (result["status"], result.get("error")) == (status, error)
    assert job(store)["attempts"] == attempts
    assert notes(store) == [] and result.get("permanent") in (None, False)


@pytest.mark.parametrize("reason", ["length", "timeout"])
def test_the_miner_itself_handles_a_long_or_slow_answer(store, reason):
    """The read has one row, so the miner cannot split it: the job ends with no lesson."""
    capture(store, 1, RULE)
    model = Model(lambda number, kind: ProviderError(reason) if number == 1 else None)
    assert run(store, model)["status"] == "done"
    assert notes(store) == [] and len(model.sent) == 1


def same(payload, schema):
    return {"decisions": [compare_answer(both_true="yes")]}


@pytest.mark.parametrize("last", range(2, 10))
def test_one_timeout_on_a_live_server_is_asked_again(store, monkeypatch, last):
    """Calls 2 to 9: gate questions, checks, questions, comparison and the same question."""
    with_note(store)
    monkeypatch.setitem(ANSWERS, ebnf(COMPARE_SCHEMA), same)
    model = Model(lambda number, kind: ProviderError("timeout") if number == last else None)
    result = run(store, model)
    assert result["status"] == "done", result
    assert model.sent[last - 1] in model.sent[last:]
    assert [item["action"] for item in result["results"]] == ["strengthen"]


def test_a_server_that_hangs_in_a_job_is_an_outage_at_the_second_timeout(store):
    capture(store, 1, RULE)
    memory = MinerMemory()
    model = Model(lambda number, kind: ProviderError("timeout") if number >= 2 else None)
    model.probe = lambda *, timeout: False
    seen = []

    def wrap(ledger):
        # The read settled just before the first timeout, but not before the second.
        ledger.provider_answered_since = lambda since: seen.append(since) or len(seen) == 1

    result = run(store, model, memory=memory, wrap=wrap)
    assert (result["status"], result["error"]) == ("deferred", "Provider:unavailable")
    assert job(store)["attempts"] == 0 and len(model.sent) == 3
    assert run(store, Model(), memory=memory)["status"] == "done"
    assert notes(store) == [RULE]


@pytest.mark.parametrize("answers,status", [(True, "done"), (False, "deferred")])
def test_a_timeout_of_a_server_that_is_down_is_an_outage(store, answers, status):
    capture(store, 1, RULE)
    model = Model(lambda number, kind: ProviderError("timeout") if number == 1 else None)
    model.probe = lambda *, timeout: answers

    def wrap(ledger):
        ledger.provider_answered_since = lambda since: False

    result = run(store, model, wrap=wrap)
    assert result["status"] == status
    if not answers:
        assert result["error"] == "Provider:unavailable" and job(store)["attempts"] == 0


def test_an_unsafe_result_fails_the_job_for_good_with_a_fixed_text(store, monkeypatch):
    capture(store, 1, RULE)

    def unsafe(self, *args):
        raise ValueError("unsafe miner result")

    monkeypatch.setattr(Miner, "run", unsafe)
    memory = MinerMemory()
    result = run(store, Model(), memory=memory)
    assert result["permanent"] is True and not memory._jobs
    assert job(store)["last_error"] == "ValidationError: unsafe miner result"


# --- a switch between the miners -------------------------------------------


def old_progress(store):
    """A job of two windows that the old miner stopped after the first one."""
    texts = [RULE, *(f"Routine context {n}. " * 90 for n in range(9))]
    with store.connection() as conn:
        LearningLedger(conn).capture_batch(
            {
                "batch_id": "long",
                "namespace": "demo",
                "root": "example",
                "session_id": "long",
                "source_client": "codex",
                "records": [
                    {
                        "source_id": f"source-{n}",
                        "source_hash": text_hash(text),
                        "role": "user",
                        "content": text,
                        "observed_at": "2026-01-02T12:00:00Z",
                    }
                    for n, text in enumerate(texts)
                ],
            }
        )
    pool, model = manual_pool(store), Model()
    model.before_old = lambda: setattr(pool, "clock", lambda: at(6, 0))
    assert run(store, model, miner="old", pool=pool)["error"] == "StepAside"
    progress = job(store)["progress"]
    assert progress["next_window"] == 1
    return progress


def test_the_new_miner_ignores_the_progress_of_the_old_one(store):
    before = old_progress(store)
    model = Model()
    assert run(store, model)["status"] == "done"
    assert notes(store) == [RULE] and RULE in model.sent[0][1]
    after = job(store)["progress"]
    assert set(after.pop("miner")) == {"name", "dropped"}
    assert after.pop("provider_metrics")["calls"] == 1 + 2 + len(model.sent)
    before.pop("provider_metrics")
    assert after == before


def test_the_old_miner_goes_on_after_the_new_one(store):
    before = old_progress(store)
    fault = Model(lambda number, kind: ProviderError("transport"))
    assert run(store, fault)["error"] == "Provider:transport"
    model = Model()
    assert run(store, model, miner="old")["status"] == "done"
    assert model.old >= 1 and model.sent == [] == model.checks
    after = job(store)["progress"]
    assert after["execution_fingerprint"] == before["execution_fingerprint"]
    assert "miner" not in after


def test_the_fallback_goes_on_with_a_started_job(store):
    before = old_progress(store)
    model = Model(letters=ProviderError("invalid"))
    assert run(store, model)["status"] == "done"
    after = job(store)["progress"]
    assert after["execution_fingerprint"] == before["execution_fingerprint"]
    assert after["miner"] == {"name": "old", "missing": "logprobs"}


def test_a_merge_job_has_the_same_configuration_with_both_miners(store, monkeypatch):
    from noblivion import learning_synthesis

    with store.connection() as conn:
        conn.execute("INSERT INTO learning_batches VALUES ('m','m','demo','example','s',0,0)")
        conn.execute(
            "INSERT INTO learning_jobs(id,batch_id,kind,project,root,session_id,status,progress,"
            "created_at,updated_at) "
            "VALUES ('m','m','consolidate','demo','example','s','pending','{}',0,0)"
        )
    seen = []

    def stop(ledger, merge, call):
        seen.append(merge["progress"])
        raise StepAside("queue", 0)

    monkeypatch.setattr(learning_synthesis, "run_derivation", stop)
    model = Model()
    for miner in ("old", "new", "old"):
        assert run(store, model, miner=miner)["error"] == "StepAside"
    assert seen[0] == seen[1] == seen[2] and seen[0]["worker_fingerprint"]
    assert "miner" not in seen[0] and model.checks == []


# --- notes and vectors -----------------------------------------------------


def with_note(store, model=None):
    capture(store, 2, RULE + " {index}")
    model, memory = model or Model(), MinerMemory()
    assert run(store, model, memory=memory)["status"] == "done"
    model.sent.clear()
    return model, memory


@pytest.mark.parametrize(
    "answer,expected", [(SUPPORT_NO, RULE), (SUPPORT_YES, "Use the red notebook for setup.")]
)
def test_support_looks_check_an_update_before_replacing_the_note(
    store, monkeypatch, answer, expected
):
    red = "Use the red notebook for setup."
    capture(store, 2, RULE + "\n" + red + " {index}")
    model, memory = Model(), MinerMemory()
    assert run(store, model, memory=memory)["status"] == "done"
    assert notes(store) == [RULE]
    model.sent.clear()
    monkeypatch.setitem(
        ANSWERS, ebnf(READ_SCHEMA), lambda payload, schema: read(proposal(2, lesson=red))
    )
    monkeypatch.setitem(
        ANSWERS,
        ebnf(COMPARE_SCHEMA),
        lambda payload, schema: {"decisions": [compare_answer(newer="yes")]},
    )
    model.before = lambda number, kind: ProviderResponse(answer, 700) if kind == "support" else None
    result = run(store, model, memory=memory)
    assert result["status"] == "done"
    assert notes(store) == [expected]
    looks = support_requests(model)
    assert len(looks) == (3 if answer == SUPPORT_YES else 1)
    assert all(json.loads(look["messages"][1]["content"])["lesson"] == red for look in looks)


def test_support_looks_receive_the_text_after_a_rewrite(store, monkeypatch):
    capture(store, 1, LONG_RULE)
    monkeypatch.setitem(
        ANSWERS,
        ebnf(READ_SCHEMA),
        lambda payload, schema: read(proposal(lesson=f"{LONG_RULE} {EXTRA}")),
    )
    initial = ANSWERS[ebnf(CHECK_SCHEMA)]

    def check(payload, schema):
        return (unsupported(EXTRA) if EXTRA in payload[0]["lesson"] else initial)(payload, schema)

    monkeypatch.setitem(ANSWERS, ebnf(CHECK_SCHEMA), check)
    model = Model()
    assert run(store, model)["status"] == "done"
    assert notes(store) == [LONG_RULE]
    looks = support_requests(model)
    assert len(looks) == 3
    assert all(json.loads(look["messages"][1]["content"])["lesson"] == LONG_RULE for look in looks)


def test_the_lessons_are_compared_by_the_vectors_of_the_store(store, monkeypatch):
    model, memory = with_note(store)
    seen = []
    compare = Miner.compare

    def spy(self, lessons, notes, prior=(), vectors=None):
        seen.append(vectors)
        return compare(self, lessons, notes, prior, vectors)

    monkeypatch.setattr(Miner, "compare", spy)
    assert run(store, model, memory=memory, embedding=Service())["status"] == "done"
    [note] = rows(store, "SELECT note_id FROM learning_notes LIMIT 1")
    assert {note["note_id"], "candidate:0"} <= set(seen[0])


def test_an_embedder_that_is_not_ready_defers_the_job_as_the_old_miner_does(store):
    model, memory = with_note(store)
    service = Service(embedding.STATE_LOADING)
    result = run(store, model, memory=memory, embedding=service)
    assert result["error"] == "SemanticEmbeddingUnavailable"
    asked = list(model.sent)
    result = run(store, model, memory=memory, embedding=Service())
    assert result["status"] == "done"
    assert model.sent[: len(asked)] == asked and len(set(model.sent)) == len(model.sent)


def test_an_unsafe_note_does_not_spoil_the_comparison(store):
    model, memory = with_note(store)
    with store.connection() as conn:
        conn.execute(
            "INSERT INTO learning_notes SELECT 'unsafe',project,root,'k2','p2',revision,status,"
            "scope,category,title,?,observed_at,effective_at,file_hash,created_at,updated_at "
            "FROM learning_notes",
            ("Use the notebook token ghp_" + "a1B2" * 9,),
        )
    result = run(store, model, memory=memory)
    assert [item["action"] for item in result["results"]] != ["reject"]
    assert "ghp_" not in json.dumps(model.sent)


# --- the setting -----------------------------------------------------------


def set_miner(tmp_path, miner, **budget):
    write_settings(tmp_path, 1, **budget)
    path = tmp_path / "learning.json"
    value = json.loads(path.read_text())
    value.pop("miner")
    if miner is not None:
        value["miner"] = miner
    path.write_text(json.dumps(value))
    return learning_runtime.load_settings(tmp_path)


def test_the_setting_is_new_by_default_and_an_unknown_value_turns_learning_off(tmp_path):
    assert learning_runtime.miner_option(set_miner(tmp_path, None)) == "new"
    assert learning_runtime.miner_option(set_miner(tmp_path, "old")) == "old"
    for wrong in ("newer", "", None, 1, ["new"]):
        value = set_miner(tmp_path, "old")
        with pytest.raises(ValueError):
            learning_runtime.miner_option({**value, "miner": wrong})
    assert set_miner(tmp_path, "both")["enabled"] is False


def test_the_share_limit_must_allow_one_call_of_the_selected_miner(tmp_path):
    # 0.05 x 3600 = 180 s: enough for a 60 s call, not for a 300 s call.
    assert set_miner(tmp_path, "old", max_busy_share=0.05)["enabled"] is True
    assert set_miner(tmp_path, "new", max_busy_share=0.05)["enabled"] is False
    assert set_miner(tmp_path, "new", max_busy_share=0.1)["enabled"] is True


class Server(BaseHTTPRequestHandler):
    """The HTTP form of ``Model``."""

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        choice = {"finish_reason": "stop", "message": {"content": "A"}}
        try:
            if body.get("logprobs"):
                reply = self.server.fake.letters(
                    body["messages"], (), timeout=300, reasoning_effort=body["reasoning_effort"]
                )
                top = [{"token": "A", "logprob": 0.0}, {"token": "B", "logprob": -3.0}]
                choice["logprobs"] = {"content": [{"top_logprobs": top}]}
            elif body.get("chat_template_kwargs"):
                self.server.looks.append(body)
                reply = self.server.fake.complete(
                    body["messages"],
                    max_tokens=body["max_tokens"],
                    timeout=300,
                    thinking=body["chat_template_kwargs"]["enable_thinking"],
                    temperature=body["temperature"],
                    seed=body.get("seed"),
                )
                choice["message"]["content"] = reply.content
            else:
                reply = self.server.fake.complete(
                    body["messages"],
                    max_tokens=body["max_tokens"],
                    timeout=300,
                    grammar=body.get("structured_outputs", {}).get("grammar"),
                    response_schema=body.get("response_format", {})
                    .get("json_schema", {})
                    .get("schema"),
                    reasoning_effort=body["reasoning_effort"],
                )
                choice["message"]["content"] = reply.content
            data = {"choices": [choice], "usage": {"total_tokens": reply.tokens}}
            if reply.model is not None:
                data["model"] = reply.model
            status = 200
        except Exception as exc:  # noqa: BLE001 - the test sees the status
            data, status = {"error": repr(exc)}, 400
        data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.mark.parametrize("form", ["grammar", "json_schema"])
def test_the_worker_loops_run_the_new_miner_over_http(tmp_path, form):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    server.fake = Model()
    if form == "json_schema":
        server.fake.check = '{"answer":"red"}'
        server.fake.schema_check = CHECK_REPLY
        server.fake.served_model = "served-fixture"
    server.looks = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    store = FakeStore(tmp_path)
    capture(store, 2, RULE + " {index}")
    settings = set_miner(tmp_path, None)
    settings["provider"]["endpoint"] = f"http://127.0.0.1:{server.server_port}/v1"
    pool = learning_runtime.LearningPool(store)
    try:
        pool.update(settings)
        assert pool.call_seconds == 300
        done = "SELECT 1 FROM learning_jobs WHERE kind='extract' AND status='done'"
        wait_for(lambda: len(rows(store, done)) == 2)
    finally:
        store._jobs_stop.set()
        pool.shutdown(timeout=10)
        server.shutdown()
        server.server_close()
    assert RULE in notes(store)
    checks = ["logprobs", "grammar"]
    if form == "json_schema":
        checks.append("json_schema")
    assert server.fake.checks == checks and set(server.fake.forms) == {form}
    assert len(server.looks) >= 3
    first, second, third = server.looks[:3]
    assert first == {
        "model": settings["provider"]["model"],
        "messages": first["messages"],
        "max_tokens": 6000,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": True},
    }
    assert second == {**first, "temperature": 0.7, "seed": 2}
    assert third == {**first, "temperature": 0.7, "seed": 3}


# --- the night report ------------------------------------------------------


def report(store, **options):
    with store.connection() as conn:
        return night_report(conn, 0, 10**11, {("demo", "example")}, **options)


def test_the_report_names_the_miner_and_counts_its_results(store):
    capture(store, 2, RULE + " {index}")
    model, memory = Model(), MinerMemory()
    assert report(store)["miner"] == "new"
    assert report(store, miner="old")["miner"] == "old"
    run(store, model, memory=memory)
    first = report(store, miner="old")
    assert (first["miner"], first["miner_fallback"]) == ("new", "")
    assert first["lessons_saved"] == 1 and first["lessons_strengthened"] == 0
    run(store, model, memory=memory)
    with store.connection() as conn:
        conn.execute("UPDATE learning_decisions SET action='strengthen'")
        conn.execute(
            "UPDATE learning_jobs SET progress=json_set(progress,'$.miner.dropped',3) "
            "WHERE kind='extract'"
        )
    second = report(store)
    # A night that only strengthened notes is a good night.
    assert second["lessons_strengthened"] >= 1 and second["lessons_saved"] == 0
    assert second["lessons_dropped"] == 6 and not second["alert"]
    text = markdown(second)
    assert "Miner: new\n" in text and "dropped by the checks: 6" in text
    assert f"strengthened: {second['lessons_strengthened']}, updated: 0" in text


def test_the_report_has_one_line_for_the_fallback(store):
    capture(store, 2, RULE + " {index}")
    model, memory = Model(check="The door is red."), MinerMemory()
    run(store, model, memory=memory)
    run(store, model, memory=memory)
    result = report(store)
    line = "The model server has no grammar, so the old miner ran."
    assert (result["miner"], result["miner_fallback"]) == ("old", line)
    assert markdown(result).count(line) == 1


def test_a_saved_report_of_an_older_version_can_be_shown(store):
    old = report(store)
    for key in ("miner", "miner_fallback", "lessons_strengthened", "lessons_dropped"):
        del old[key]
    assert "Miner: old\n" in markdown(old)
