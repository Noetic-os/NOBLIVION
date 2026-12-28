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
# (feature, provider method, request, output limit, options), asked once per start.
CHECK_ANSWER = json.dumps({"answer": "blue"})
CHECK_GRAMMAR = ebnf(_schema_object({"answer": {"type": "string", "enum": ["blue"]}}))
FEATURE_CHECK = (
    ("logprobs", "letters", "Reply with the letter A only.", 1, {"letters": ("A", "B", "C")}),
    (
        "grammar",
        "complete",
        "Write one short sentence about a red door.",
        32,
        {"grammar": CHECK_GRAMMAR, "max_tokens": 32},
    ),
)
# The only faults that ``Miner`` may handle itself, by a split or a skipped step.
MINER_FAULTS = ("length", "timeout")


def server(provider) -> tuple[str, str]:
    return str(getattr(provider, "endpoint", "")), str(getattr(provider, "model", ""))


class _StopJob(BaseException):
    """Carries a fault through ``Miner``; ``run_miner`` always unwraps it."""

    def __init__(self, cause: Exception):
        super().__init__()
        self.cause = cause


class MinerMemory:
    """What the new miner keeps between two claims of a job: in this process only."""

    def __init__(self):
        # (endpoint, model) -> the feature that the server lacks, or "".
        self.missing: dict[tuple[str, str], str] = {}
        self._jobs: OrderedDict[str, dict[str, list]] = OrderedDict()
        self._lock = Lock()

    def replies(self, job_id: str) -> dict[str, list]:
        """The answers of this job so far: request hash -> replies in their order."""
        with self._lock:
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
        self.replies = worker.memory.replies(job["id"])
        # The miner repeats a request on purpose, so the nth one gets the nth reply.
        self.used = Counter()

    def complete(self, messages, *, max_tokens, timeout, **options):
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
        request = [kind, messages, options, *server(self.worker.provider)]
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
                if thinking and exc.reason in SUPPORT_REPLY_FAULTS:
                    self.used[key] += 1
                    raise
                if exc.reason != "length":
                    raise  # a timeout is not an answer: the next request asks again
                # A new object: the caught one holds the frames with the request text.
                reply = ProviderError("length", tokens=exc.tokens, output=exc.output)
            # Leave a gap for an unusable verdict so the next run asks for it again.
            if not thinking or support_verdict(reply.content) is not None:
                replies[index] = reply
        self.used[key] += 1
        if isinstance(reply, ProviderError):
            raise ProviderError(reply.reason, tokens=reply.tokens, output=reply.output)
        return reply

    def call(self, kind, messages, max_tokens, timeout, options):
        return self.worker._reserved_call(
            self.job,
            messages,
            self.state,
            lambda: getattr(self.worker.provider, kind)(messages, timeout=timeout, **options),
            tokens=len(json.dumps(messages, ensure_ascii=False).encode()) + max_tokens,
            timeout=timeout,
        )

    def missing_feature(self) -> str:
        """The feature that the server lacks, or "". An unreachable server raises."""
        for feature, kind, text, max_tokens, options in FEATURE_CHECK:
            messages = [{"role": "user", "content": text}]
            options = {**options, "reasoning_effort": "none"}
            try:
                reply = self.call(kind, messages, max_tokens, CALL_SECONDS, options)
            except ProviderError as exc:
                if exc.reason in ("unavailable", "timeout"):
                    raise
                return feature
            # A server can answer 200 and ignore the grammar.
            if kind == "complete" and reply.content != CHECK_ANSWER:
                return feature
        return ""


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
    provider, missing = _Provider(worker, job, state), worker.memory.missing
    name = server(worker.provider)
    if name not in missing:
        missing[name] = provider.missing_feature()
        if missing[name]:
            LOG.warning(
                "the model server has no %s; the old miner runs until the next start",
                missing[name],
            )
    if missing[name]:
        state["miner"] = {"name": "old", "missing": missing[name]}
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
    try:
        output = miner.run(job["sources"], notes)
    except _StopJob as stop:
        raise stop.cause from None
    except ValueError as exc:
        if str(exc) != "unsafe miner result":
            raise
        raise ValidationError("unsafe miner result") from None
    kept = []
    rejected = 0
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
