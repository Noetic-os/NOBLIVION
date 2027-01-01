# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the new miner on one leased job of the nightly queue (NOBLIVION-296).

``Miner`` catches every ``Exception`` of its provider. Each call therefore goes
through ``_Provider``, which makes the reserved call of the worker and raises
``_StopJob`` for each fault that must end the job instead of one step.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter, OrderedDict
from threading import Lock

from .learning_extract import ValidationError, _schema_object
from .learning_miner import Miner, ebnf, support_verdict, unsafe
from .learning_miner_gate import SUPPORT_REPLY_FAULTS
from .learning_worker import ProviderError

LOG = logging.getLogger("noblivion.learning")

# The jobs that the workers can hold (MAX_WORKERS), and a few that wait.
MEMORY_JOBS = 20
CALL_SECONDS = 300  # the timeout of each call of ``Miner``
# (feature, provider method, request, output limit, options), in check order.
CHECK_ANSWER = {"answer": "blue"}
CHECK_SCHEMA = _schema_object({"answer": {"type": "string", "enum": ["blue"]}})
CHECK_GRAMMAR = ebnf(CHECK_SCHEMA)
CHECK_PROMPT = "Write one short sentence about a red door."
FEATURE_CHECK = (
    ("logprobs", "letters", "Reply with the letter A only.", 1, {"letters": ("A", "B", "C")}),
    ("grammar", "complete", CHECK_PROMPT, 32, {"grammar": CHECK_GRAMMAR, "max_tokens": 32}),
    (
        "json_schema",
        "complete",
        CHECK_PROMPT,
        32,
        {"response_schema": CHECK_SCHEMA, "max_tokens": 32},
    ),
)
# The only faults that ``Miner`` may handle itself, by a split or a skipped step.
MINER_FAULTS = ("length", "timeout")


def server(provider) -> tuple[str, str]:
    return str(getattr(provider, "endpoint", "")), str(getattr(provider, "model", ""))


def _matches_schema(value, schema) -> bool:
    kind = schema["type"]
    if kind == "object":
        return (
            isinstance(value, dict)
            and all(key in value for key in schema["required"])
            and all(
                _matches_schema(value[key], part)
                for key, part in schema["properties"].items()
                if key in value
            )
        )
    if kind == "array":
        return isinstance(value, list) and all(
            _matches_schema(item, schema["items"]) for item in value
        )
    expected = {"string": str, "integer": int, "boolean": bool}[kind]
    return type(value) is expected and ("enum" not in schema or value in schema["enum"])


def _wrong_shape(content, schema) -> bool:
    try:
        value = json.loads(content)
    except (ValueError, TypeError, RecursionError):
        return False
    return not _matches_schema(value, schema)


class _StopJob(BaseException):
    """Carries a fault through ``Miner``; ``run_miner`` always unwraps it."""

    def __init__(self, cause: Exception):
        super().__init__()
        self.cause = cause


class MinerMemory:
    """What the new miner keeps between two claims of a job: in this process only."""

    def __init__(self):
        # (endpoint, alias) -> (missing feature, chosen form, served model).
        self._servers: dict[tuple[str, str], tuple[str, str, str | None]] = {}
        self._jobs: OrderedDict[str, dict[str, list]] = OrderedDict()
        self._lock = Lock()
        self._check_lock = Lock()

    def start(self, provider):
        """Get the feature check and replies from the same check."""
        with self._check_lock:
            with self._lock:
                checked = self._servers.get(provider.name)
                if checked is not None:
                    return checked, self._replies(provider.job["id"])
            checked = provider.check_features()
            if checked[0]:
                LOG.warning(
                    "the model server has no %s; the old miner runs until the next start",
                    checked[0],
                )
            with self._lock:
                self._servers[provider.name] = checked
                return checked, self._replies(provider.job["id"])

    def accepts(self, name, checked, *, invalid=False) -> bool:
        """Forget a failed check once, even if several jobs used it."""
        with self._lock:
            if self._servers.get(name) is not checked:
                return False
            if not invalid:
                return True
            del self._servers[name]
            self._jobs.clear()
        LOG.warning("the model server changed its model or answer form; the miner will check again")
        return False

    def _replies(self, job_id: str) -> dict[str, list]:
        """Get the job's replies while holding the lock."""
        replies = self._jobs.setdefault(job_id, {})
        self._jobs.move_to_end(job_id)
        while len(self._jobs) > MEMORY_JOBS:
            self._jobs.popitem(last=False)
        return replies

    def prune(self, conn) -> None:
        """Forget each job that is done, failed for good, cancelled or gone."""
        with self._lock:
            for job_id in list(self._jobs):
                if not conn.execute(
                    "SELECT 1 FROM learning_jobs WHERE id=? AND status IN ('pending','leased')",
                    (job_id,),
                ).fetchone():
                    del self._jobs[job_id]


class _Provider:
    """The provider that ``Miner`` sees: replay an answer, or make one reserved call."""

    def __init__(self, worker, job: dict, state: dict):
        self.worker, self.job, self.state = worker, job, state
        self.name = server(worker.provider)
        self.checked, self.replies = worker.memory.start(self)
        # The miner repeats a request on purpose, so the nth one gets the nth reply.
        self.used = Counter()

    def complete(self, messages, *, max_tokens, timeout, **options):
        if self.checked[1] == "json_schema":
            options.pop("grammar", None)
        options["max_tokens"] = max_tokens
        return self._guarded("complete", messages, max_tokens, timeout, options)

    def letters(self, messages, letters, *, timeout, **options):
        options["letters"] = letters
        return self._guarded("letters", messages, 1, timeout, options)

    def _guarded(self, kind, messages, max_tokens, timeout, options):
        try:
            return self._replayed(kind, messages, max_tokens, timeout, options)
        except Exception as exc:
            if options.get("thinking") or (
                isinstance(exc, ProviderError) and exc.reason in MINER_FAULTS
            ):
                raise
            raise _StopJob(exc) from exc

    def _replayed(self, kind, messages, max_tokens, timeout, options):
        if not self.worker.memory.accepts(self.name, self.checked):
            raise _StopJob(ProviderError("invalid"))
        request = [kind, messages, options, *self.name]
        key = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        replies, index = self.replies.setdefault(key, []), self.used[key]
        if index == len(replies):
            replies.append(None)
        reply = replies[index]
        if reply is None:
            thinking = options.get("thinking")
            try:
                reply = self.call(kind, messages, max_tokens, timeout, options)
            except ProviderError as exc:
                if exc.model is not None:  # the server answered
                    self._check_server(exc.model)
                if thinking and exc.reason in SUPPORT_REPLY_FAULTS:
                    self.used[key] += 1
                    raise
                if exc.reason != "length":
                    raise  # a timeout is not an answer: the next request asks again
                # A new object: the caught one holds the frames with the request text.
                reply = ProviderError("length", tokens=exc.tokens, output=exc.output)
            else:
                self._check_reply(reply, options)
            # Leave a gap for an unusable verdict so the next run asks for it again.
            if not thinking or support_verdict(reply.content) is not None:
                replies[index] = reply
        self.used[key] += 1
        if isinstance(reply, ProviderError):
            raise ProviderError(reply.reason, tokens=reply.tokens, output=reply.output)
        return reply

    def _check_reply(self, reply, options):
        schema = options.get("response_schema")
        self._check_server(
            reply.model,
            invalid=schema is not None
            and not options.get("thinking")
            and _wrong_shape(reply.content, schema),
        )

    def _check_server(self, model, *, invalid=False):
        """Stop the job when a reply, usable or not, shows another model or answer form."""
        served = self.checked[2]
        invalid = invalid or (served is not None and model is not None and model != served)
        if not self.worker.memory.accepts(self.name, self.checked, invalid=invalid):
            raise _StopJob(ProviderError("invalid"))

    def call(self, kind, messages, max_tokens, timeout, options):
        return self.worker._reserved_call(
            self.job,
            messages,
            self.state,
            lambda: getattr(self.worker.provider, kind)(messages, timeout=timeout, **options),
            tokens=len(json.dumps(messages, ensure_ascii=False).encode()) + max_tokens,
            timeout=timeout,
        )

    def check_features(self) -> tuple[str, str, str | None]:
        """Check token probabilities and the answer form. An unreachable server raises."""
        served = None
        for feature, kind, text, max_tokens, options in FEATURE_CHECK:
            messages = [{"role": "user", "content": text}]
            options = {**options, "reasoning_effort": "none"}
            try:
                reply = self.call(kind, messages, max_tokens, CALL_SECONDS, options)
            except ProviderError as exc:
                if exc.reason in ("unavailable", "timeout"):
                    raise
                if kind == "letters":
                    return feature, "", None
                continue
            served = reply.model or served
            if kind == "letters":
                continue
            # A server can answer 200 and ignore the requested form.
            try:
                answer = json.loads(reply.content)
            except (ValueError, TypeError, RecursionError):
                continue
            if answer == CHECK_ANSWER:
                return "", feature, served
        return "grammar", "", served


class _StoreMiner(Miner):
    """``Miner`` with the store's vectors: only ``compare`` knows the final lessons."""

    def __init__(self, provider, vectors):
        super().__init__(provider)
        self.vectors = vectors

    def compare(self, lessons, notes, prior=(), vectors=None):
        if lessons and notes:
            adds = [{"action": "add", "statement": lesson["lesson"]} for lesson in lessons]
            vectors, _mode = self.vectors(adds, notes)
        return super().compare(lessons, notes, prior, vectors)


def run_miner(worker, job: dict, state: dict) -> dict | None:
    """Mine and save one leased job from its first line.

    None when the server lacks a feature: the old miner then runs the same job.
    Old progress is ignored and stays as it is; the only new key is ``miner``.
    """
    if worker.memory is None:
        worker.memory = MinerMemory()
    provider = _Provider(worker, job, state)
    missing, _, _ = provider.checked
    if missing:
        state["miner"] = {"name": "old", "missing": missing}
        job["progress"] = dict(state)
        return None
    ident, lease, ledger = job["id"], job["lease_token"], worker.ledger
    state["miner"] = {"name": "new"}
    # An unsafe note would make each request that holds it unusable.
    notes = ledger.semantic_notes(
        job["project"],
        job["root"],
        session_id=job.get("session_id", ""),
        statement_filter=lambda statement: not unsafe(statement),
    )
    miner = _StoreMiner(provider, lambda adds, seen: worker._semantic_vectors(job, adds, seen))
    kept = []
    rejected = 0
    try:
        output = miner.run(job["sources"], notes)
        for lesson in output["kept"]:
            # A strengthen adds evidence to the existing text. Add and update write
            # the final text returned by the miner, including any earlier trim.
            if output["compare"][lesson["id"]]["action"] in ("add", "update"):
                sure = miner.support_sure(lesson)
                if sure is None:
                    rejected += 1
                    continue
                lesson = {**lesson, "support_sure": sure}
            kept.append(lesson)
    except _StopJob as stop:
        raise stop.cause from None
    except ValueError as exc:
        if str(exc) != "unsafe miner result":
            raise
        raise ValidationError("unsafe miner result") from None
    if rejected:
        state["miner"]["rejected"] = {"support_looks": rejected}
    state["miner"]["dropped"] = len(output["dropped"]) + rejected
    ledger.checkpoint(ident, lease, state)
    results = ledger.save_lessons(
        ident,
        lease,
        kept,
        output["compare"],
        notes,
        enqueue_consolidation=worker.settings.enable_consolidation,
    )
    return {"status": "done", "job_id": ident, "results": results}
