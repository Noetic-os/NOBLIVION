# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transactional source ledger, reconciliation and recoverable file projections.

The caller owns its connection (one per thread). Provider calls never run in a
transaction. Leases fence late workers; budget reservations survive process loss.
Every content mutation invalidates the old recall row before committing.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import tempfile
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from noblivion import db, learning_batch, learning_ranges

from .learning_extract import (
    FACT_GATE_CONTRACT,
    is_noise_fact,
    is_noise_note,
    is_quoted_or_injected,
)
from .learning_values import (
    GUIDANCE_CATEGORIES,
    canonical_json,
    text_hash,
    validate_safe_text,
    validate_text,
)
from .learning_values import LearningError as LearningError
from .learning_values import SemanticSnapshotChanged as SemanticSnapshotChanged

CATEGORIES = frozenset({"preference", "workflow", "fact", "fix", "decision", "proven_fix"})
# Summary order by category: what the user asked for comes before what a tool showed.
_SUMMARY_RANK = {
    "preference": 0,
    "workflow": 1,
    "decision": 2,
    "proven_fix": 3,
    "fix": 4,
    "fact": 5,
}
MAX_RECORDS = 256
# The worker error of a job whose sources are gone or changed (NOBLIVION-240).
SOURCES_CHANGED = "job sources missing or changed"
# NOBLIVION-269: one consolidate job per folder. A queued copy that has not
# started is cancelled with this error when another job on the folder is leased.
# The leased job reads the current notes, so it does the copy's work. To undo:
# UPDATE learning_jobs SET status='pending',last_error='' WHERE last_error=<this>.
FOLD_REASON = "folded into the leased consolidate job (NOBLIVION-269)"
# A consolidate job that has done no work (NOBLIVION-294): no derivation,
# completed slice cursor, call or attempt.
_UNSTARTED = (
    "attempts=0 AND json_extract(progress,'$.derivation') IS NULL "
    "AND json_extract(progress,'$.slice_after') IS NULL "
    "AND coalesce(json_extract(progress,'$.provider_metrics.calls'),0)=0"
)
# Output token counts per job in provider_metrics (NOBLIVION-261). output_calls
# and reasoning_calls count the calls that reported each count.
OUTPUT_METRICS = (
    "output_calls",
    "completion_tokens",
    "reasoning_calls",
    "reasoning_tokens",
    "reasoning_estimated",
)
MAX_CONTENT = 65536
MAX_STATEMENT = 12000
# NOBLIVION-296: the parts of a lesson that a note of the new miner has and an older note
# does not.
LESSON_PARTS = ("when", "why", "questions")
# The default ConsolidationSettings.max_supports. The merge and the context leave out a
# note with more quotes, so a strengthened note stops here.
MAX_NOTE_QUOTES = 32


def snapshot_digest(snapshot):
    """NOBLIVION-293: accept the list snapshot of an older job as well as a digest."""
    return text_hash(canonical_json(snapshot)) if isinstance(snapshot, list) else snapshot


def semantic_snapshot(notes) -> str:
    """NOBLIVION-293: digest every managed note ID and revision, in sorted order."""
    return snapshot_digest(sorted([[n["note_id"], n["revision"]] for n in notes]))


class LeaseLost(LearningError):
    """The worker no longer owns a live lease."""


class BudgetExceeded(LearningError):
    """No call may start under the configured persistent limits."""


class ConcurrencyExceeded(BudgetExceeded):
    """Only ``max_concurrency`` refuses: other reserved calls hold every slot.

    The refusal is short-lived (a held call settles, or its lease expires), so
    a worker retries after its poll interval, not after the budget window.
    """


class StepAside(BudgetExceeded):
    """Learning waits for others (NOBLIVION-260): not a spent budget, not a failure.

    ``reason`` is "queue" (another client waits or runs at the shared model
    server), "share" (the rolling-hour GPU-share cap) or "window" (outside the
    night window, NOBLIVION-266), or "merge quota" (NOBLIVION-294). The job goes
    back to pending with its attempt returned and retries after ``retry_after`` seconds.
    """

    def __init__(self, reason: str, retry_after: float):
        super().__init__(f"learning steps aside: {reason}")
        self.reason = reason
        self.retry_after = retry_after


class RevisionConflict(LearningError):
    """The note changed since the caller read it."""


@dataclass(frozen=True)
class BudgetLimits:
    window_seconds: float = 86400.0
    max_calls: int = 20
    max_tokens: int = 100000
    max_seconds: float = 300.0
    max_cost: float = 0.0
    max_concurrency: int = 1
    # NOBLIVION-260: the largest share of the call slots that learning may keep busy
    # over a rolling hour, 0..1. 1 means no cap and skips the check.
    max_busy_share: float = 1.0


# The rolling hour of the share cap, and the longest wait before a retry.
SHARE_WINDOW = 3600.0
SHARE_RETRY_MAX = 300.0
# A finished call that began before the window can still reach into it.
SHARE_LOOKBACK = 900.0


def _id() -> str:
    return str(uuid.uuid4())


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BudgetExceeded(f"missing or invalid {name} accounting")
    if not math.isfinite(value) or value < 0:
        raise BudgetExceeded(f"invalid {name} accounting")
    return float(value)


RULE_MAX_CHARS = 160
DESCRIPTION_MAX_CHARS = 200


def _first_sentence(text: str) -> str:
    flat = " ".join(str(text).split())
    match = re.search(r"[.!?](?=\s|$)", flat)
    return flat[: match.end()] if match else flat


def _plain_line(text: str, limit: int = DESCRIPTION_MAX_CHARS) -> str:
    """One plain front matter line: no newline, no ': ' or ' #', no leading YAML mark."""
    flat = "".join(ch for ch in " ".join(str(text).split()) if ch.isprintable())
    flat = flat.replace(": ", " - ").replace(" #", " ").strip()
    flat = flat.lstrip("\"'[]{}&*!|>%@`?-, ").rstrip(":")
    if len(flat) > limit:
        cut = flat[:limit]
        flat = (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(" ,;:-")
    return flat or "learned note"


class LearningLedger:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def effective_controls(self, project: str, root: str, session_id: str = "") -> dict[str, bool]:
        """Session controls can restrict, but cannot override a root opt-out."""
        rows = self.conn.execute(
            "SELECT use_memory,contribute,paused FROM learning_controls "
            "WHERE project=? AND root=? AND session_id IN ('',?)",
            (project, root, session_id),
        ).fetchall()
        return {
            "use": all(row["use_memory"] != 0 for row in rows),
            "contribute": all(row["contribute"] != 0 for row in rows),
            "paused": any(row["paused"] == 1 for row in rows),
        }

    def job_controls(self, row) -> dict[str, bool]:
        """The controls a job runs under. A consolidate job reads all notes of its
        folder, so it follows the folder controls, not one session's (NOBLIVION-269)."""
        session = "" if row["kind"] == "consolidate" else row["session_id"]
        return self.effective_controls(row["project"], row["root"], session)

    def read_allowed(self, project: str, root: str, session_id: str = "") -> bool:
        """Unknown clients cannot bypass any session's explicit memory-use opt-out.

        Session IDs are client-supplied routing metadata, not authenticated identity.
        Contribution and worker reconciliation continue using effective_controls.
        """
        if isinstance(session_id, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", session_id):
            return self.effective_controls(project, root, session_id)["use"]
        return (
            self.conn.execute(
                "SELECT 1 FROM learning_controls WHERE project=? AND root=? "
                "AND use_memory=0 LIMIT 1",
                (project, root),
            ).fetchone()
            is None
        )

    def set_controls(
        self,
        project: str,
        root: str,
        session_id: str = "",
        *,
        use: bool | None = None,
        contribute: bool | None = None,
        paused: bool | None = None,
    ) -> dict[str, bool]:
        validate_text(project, "project")
        validate_text(root, "root")
        validate_text(session_id, "session_id", empty=True)
        for value in (use, contribute, paused):
            if value is not None and type(value) is not bool:
                raise LearningError("controls must be booleans")
        with db.write_tx(self.conn):
            self.conn.execute(
                "INSERT INTO learning_controls "
                "(project,root,session_id,use_memory,contribute,paused,updated_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(project,root,session_id) DO UPDATE SET "
                "use_memory=coalesce(excluded.use_memory,use_memory),"
                "contribute=coalesce(excluded.contribute,contribute),"
                "paused=coalesce(excluded.paused,paused),updated_at=excluded.updated_at",
                (project, root, session_id, use, contribute, paused, time.time()),
            )
            # Fence a request already running when the operator pauses contribution.
            if contribute is False or paused is True:
                params: list[Any] = [time.time(), project, root]
                session_clause = ""
                if session_id:
                    session_clause = " AND session_id=?"
                    params.append(session_id)
                self.conn.execute(
                    "UPDATE learning_jobs SET status='pending',lease_token=NULL,lease_until=NULL,"
                    "lease_owner=NULL,updated_at=? WHERE project=? AND root=? "
                    "AND status='leased'" + session_clause,
                    params,
                )
                self._expire_reservations()
            from .learning_consolidation import withdraw

            if use is False:
                if session_id:
                    self.conn.execute(
                        "DELETE FROM learning_context_cache WHERE project=? AND session_id=?",
                        (project, session_id),
                    )
                else:
                    owned_notes = [
                        row[0]
                        for row in self.conn.execute(
                            "SELECT note_id FROM learning_notes WHERE project=? AND root=?",
                            (project, root),
                        )
                    ]
                    withdraw(self, project=project, root=root, note_ids=owned_notes)
            db.bump_rev(self.conn)
        return self.effective_controls(project, root, session_id)

    def capture_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Commit immutable sources, one extraction job and its cursor together.

        A repeated receipt is safe after an acknowledgement is lost. Reusing an ID
        with different bytes is an error. Disabled sessions receive a receipt but
        their source text is never retained.
        """
        if not isinstance(payload, dict):
            raise LearningError("capture must be an object")
        batch_id = validate_text(payload.get("batch_id"), "batch_id")
        project = validate_text(payload.get("namespace", payload.get("project")), "project")
        root = validate_text(payload.get("root"), "root")
        session = validate_text(payload.get("session_id"), "session_id")
        client = validate_text(payload.get("source_client"), "source_client", 64)
        records = payload.get("records")
        if not isinstance(records, list) or not records or len(records) > MAX_RECORDS:
            raise LearningError("invalid capture records")
        cursor = payload.get("cursor", {})
        if not isinstance(cursor, dict):
            raise LearningError("invalid cursor")
        path_id = validate_text(cursor.get("path_id", batch_id), "cursor path_id")
        offset = cursor.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise LearningError("invalid cursor offset")
        serialized = canonical_json(payload)
        if len(serialized) > 4 * 1024 * 1024:
            raise LearningError("capture batch too large")
        digest = text_hash(serialized)
        now = time.time()
        with db.write_tx(self.conn):
            receipt = self.conn.execute(
                "SELECT * FROM learning_batches WHERE batch_id=?", (batch_id,)
            ).fetchone()
            if receipt:
                if receipt["payload_hash"] != digest:
                    raise LearningError("batch identity collision")
                job = self.conn.execute(
                    "SELECT id FROM learning_jobs WHERE batch_id=?", (batch_id,)
                ).fetchone()
                return {
                    "batch_id": batch_id,
                    "accepted": True,
                    "duplicate": True,
                    "skipped": bool(receipt["skipped"]),
                    "job_id": job[0] if job else None,
                }
            controls = self.effective_controls(project, root, session)
            skipped = not controls["contribute"] or controls["paused"]
            self.conn.execute(
                "INSERT INTO learning_batches VALUES (?,?,?,?,?,?,?)",
                (batch_id, digest, project, root, session, int(skipped), now),
            )
            source_ids = []
            new_sources = 0
            content_chars = 0
            refused = 0
            seq = None
            if not skipped:
                validate_safe_text(
                    canonical_json({k: v for k, v in payload.items() if k != "records"})
                )
                for record in records:
                    if not isinstance(record, dict):
                        raise LearningError("source must be an object")
                    source_id = validate_text(record.get("source_id"), "source_id")
                    content = record.get("content")
                    if not isinstance(content, str):
                        raise LearningError("invalid source content")
                    sha256 = text_hash(content)
                    if record.get("source_hash") != sha256:
                        raise LearningError("source hash mismatch")
                    role = record.get("role")
                    if role not in {"user", "assistant", "tool", "system"}:
                        raise LearningError("invalid source role")
                    observed_at = validate_text(record.get("observed_at"), "observed_at", 64)
                    metadata = record.get("metadata", {})
                    if not isinstance(metadata, dict):
                        raise LearningError("invalid source metadata")
                    try:
                        validate_text(content, "source content", MAX_CONTENT)
                        validate_safe_text(canonical_json(record))
                    except LearningError:
                        record_refused = True
                        refused += 1
                    else:
                        record_refused = False
                        content_chars += len(content)
                    metadata = {
                        **metadata,
                        **{
                            key: value
                            for key, value in record.items()
                            if key
                            not in {
                                "source_id",
                                "content",
                                "source_hash",
                                "role",
                                "observed_at",
                                "metadata",
                            }
                        },
                    }
                    metadata_json = canonical_json(metadata)
                    revoked = self.conn.execute(
                        "SELECT 1 FROM learning_sources WHERE project=? AND root=? AND sha256=? "
                        "AND status IN ('excluded','forgotten') LIMIT 1",
                        (project, root, sha256),
                    ).fetchone()
                    if revoked:
                        continue
                    previous = self.conn.execute(
                        "SELECT * FROM learning_sources WHERE id=?", (source_id,)
                    ).fetchone()
                    if previous:
                        if (
                            previous["project"],
                            previous["root"],
                            previous["session_id"],
                            previous["source_client"],
                            previous["sha256"],
                        ) != (project, root, session, client, sha256):
                            raise LearningError("source identity collision")
                        if previous["status"] != "eligible":
                            continue
                        if (previous["content"], previous["role"], previous["metadata"]) != (
                            content,
                            role,
                            metadata_json,
                        ):
                            raise LearningError("source identity collision")
                    if record_refused:
                        continue
                    if previous is None:
                        new_sources += 1
                        if seq is None:
                            seq = learning_ranges.next_seq(
                                self.conn, project, root, session, client
                            )
                        seq += 1
                        self.conn.execute(
                            "INSERT INTO learning_sources "
                            "(id,project,root,session_id,source_client,role,content,sha256,"
                            "observed_at,metadata,created_at,seq) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                source_id,
                                project,
                                root,
                                session,
                                client,
                                role,
                                content,
                                sha256,
                                observed_at,
                                metadata_json,
                                now,
                                seq,
                            ),
                        )
                    source_ids.append(source_id)
            job_id = None
            if source_ids and new_sources:
                job_id = _id()
                seqs = learning_ranges.source_seqs(self.conn, source_ids)
                if min(seqs) > 0:
                    # One pending job per session reads a range of its sources.
                    job_id = learning_ranges.attach_job(
                        self.conn,
                        (project, root, session, client, batch_id),
                        min(seqs),
                        max(seqs),
                        now,
                        job_id,
                        content_chars,
                    )
                else:
                    self._explicit_job(
                        job_id,
                        batch_id,
                        (project, root, session, client),
                        now,
                        content_chars,
                        source_ids,
                    )
            self.conn.execute(
                "INSERT INTO learning_cursors VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(project,root,client,session_id,path_id) DO UPDATE SET "
                "offset=max(offset,excluded.offset),updated_at=excluded.updated_at",
                (project, root, client, session, path_id, offset, now),
            )
            return {
                "batch_id": batch_id,
                "accepted": True,
                "duplicate": False,
                "skipped": skipped,
                "refused": refused,
                "job_id": job_id,
            }

    def _explicit_job(self, job_id, batch_id, scope, now, total, source_ids) -> None:
        """A source stored before schema 7 has no sequence number: link each one by a row."""
        project, root, session, client = scope
        # Conversation evidence often crosses hook batches. Attach earlier
        # sources to the same immutable job, without dropping any new record.
        prior = self.conn.execute(
            "SELECT id,length(content) size FROM learning_sources WHERE project=? "
            "AND root=? "
            "AND session_id=? AND source_client=? AND status='eligible' "
            "ORDER BY created_at DESC,rowid DESC LIMIT 64",
            (project, root, session, client),
        ).fetchall()
        context = []
        for previous in prior:
            if previous["id"] not in source_ids and total + previous["size"] <= 120 * 1024:
                context.append(previous["id"])
                total += previous["size"]
        source_ids = list(reversed(context)) + source_ids
        self.conn.execute(
            "INSERT INTO learning_jobs "
            "(id,batch_id,project,root,session_id,created_at,updated_at) VALUES "
            "(?,?,?,?,?,?,?)",
            (job_id, batch_id, project, root, session, now, now),
        )
        for ordinal, source_id in enumerate(dict.fromkeys(source_ids)):
            self.conn.execute(
                "INSERT INTO learning_job_sources VALUES (?,?,?)", (job_id, source_id, ordinal)
            )

    def enqueue_derivation(
        self, project: str, root: str, session_id: str = "", *, kind: str = "consolidate"
    ) -> str | None:
        """An internal immutable receipt reuses jobs/leases/budgets; no new provider path."""
        validate_text(project, "project")
        validate_text(root, "root")
        validate_text(session_id, "session_id", empty=True)
        if kind not in {"consolidate", "draft"}:
            raise LearningError("invalid derivation kind")
        with db.write_tx(self.conn):
            return self._enqueue_derivation(project, root, session_id, kind=kind)

    def _enqueue_derivation(self, project, root, session_id, *, kind="consolidate"):
        """Internal form runs inside an existing capture/admission transaction."""
        from .learning_consolidation import ConsolidationSettings

        controls = self.effective_controls(project, root, session_id)
        if not controls["contribute"] or controls["paused"]:
            return None
        notes = self.current_notes(project, root)
        if not notes:
            return None
        snapshot = sorted([[n["note_id"], n["revision"]] for n in notes])
        controls_snapshot = [
            tuple(row)
            for row in self.conn.execute(
                "SELECT session_id,use_memory,contribute,paused,updated_at "
                "FROM learning_controls "
                "WHERE project=? AND root=? AND session_id IN ('',?) ORDER BY session_id",
                (project, root, session_id),
            )
        ]
        digest = text_hash(
            canonical_json(
                [
                    project,
                    root,
                    session_id,
                    kind,
                    snapshot,
                    controls_snapshot,
                    ConsolidationSettings().fingerprint,
                ]
            )
        )
        receipt = "derive:" + digest
        existing = self.conn.execute(
            "SELECT id FROM learning_jobs WHERE batch_id=?", (receipt,)
        ).fetchone()
        if existing:
            return existing[0]
        if kind == "consolidate":
            # NOBLIVION-269: a pending job that has not started freezes the notes
            # at its first lease, so it takes this change too. No second row.
            pending = self.conn.execute(
                "SELECT id FROM learning_jobs WHERE kind='consolidate' AND project=? "
                "AND root=? AND status='pending' AND " + _UNSTARTED + " "
                "ORDER BY created_at,id LIMIT 1",
                (project, root),
            ).fetchone()
            if pending:
                return pending[0]
        ident, now = _id(), time.time()
        self.conn.execute(
            "INSERT INTO learning_batches VALUES (?,?,?,?,?,0,?)",
            (receipt, digest, project, root, session_id, now),
        )
        self.conn.execute(
            "INSERT INTO learning_jobs "
            "(id,batch_id,project,root,session_id,kind,progress,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?, ?,?)",
            (ident, receipt, project, root, session_id, kind, "{}", now, now),
        )
        # Explicit source ancestry is used for erasing durable provider checkpoints.
        # It never substitutes for the exact per-claim support edges.
        sources = sorted(
            {
                r[0]
                for r in self.conn.execute(
                    "SELECT e.source_id FROM learning_evidence e JOIN learning_notes n "
                    "ON n.note_id=e.note_id "
                    "AND n.revision=e.revision WHERE n.project=? AND n.root=? AND "
                    "n.status='active'",
                    (project, root),
                )
            }
        )
        if kind == "draft":
            sources = sorted(
                set(sources)
                | {
                    r[0]
                    for r in self.conn.execute(
                        "SELECT id FROM learning_sources WHERE project=? AND root=? "
                        "AND role='assistant' AND status='eligible'",
                        (project, root),
                    )
                }
            )
        for ordinal, source in enumerate(sources):
            self.conn.execute(
                "INSERT INTO learning_job_sources VALUES (?,?,?)", (ident, source, ordinal)
            )
        return ident

    def _expire_reservations(self) -> None:
        self.conn.execute(
            "UPDATE learning_budget SET status='uncertain',updated_at=? WHERE status='reserved' "
            "AND NOT EXISTS (SELECT 1 FROM learning_jobs j WHERE j.id=learning_budget.job_id "
            "AND j.lease_token=learning_budget.lease_token AND j.status='leased' "
            "AND j.lease_until>?)",
            (time.time(), time.time()),
        )

    def claim(
        self,
        worker_id: str,
        lease_seconds: float = 120,
        max_attempts: int = 4,
        *,
        batch: bool = False,
        window_start: float | None = None,
        merge_quota: float = 0,
        scopes=None,
        newest_first: bool = False,
    ) -> dict[str, Any] | None:
        """Lease the oldest due job. ``batch`` (NOBLIVION-267) first plans one batch
        item per session with unstarted work and skips the per-capture jobs that
        wait for it; without it the claim is the same as before.

        NOBLIVION-269: a consolidate job waits while another one on its folder is
        leased, and, with ``window_start``, while one on its folder finished at or
        after that time. Leasing one cancels the copies that have not started.
        NOBLIVION-294: reserve part of the window for merges, rotating folders.
        NOBLIVION-296: ``newest_first`` changes the order of the read jobs only."""
        validate_text(worker_id, "worker_id")
        if lease_seconds <= 0 or max_attempts < 1:
            raise LearningError("invalid lease limits")
        now = time.time()
        with db.write_tx(self.conn):
            self.conn.execute(
                "UPDATE learning_jobs SET status=CASE WHEN attempts>=? THEN 'exhausted' "
                "ELSE 'pending' END,lease_token=NULL,lease_owner=NULL,lease_until=NULL,"
                "last_error='lease expired',updated_at=? WHERE status='leased' AND lease_until<=?",
                (max_attempts, now, now),
            )
            self._expire_reservations()
            self.conn.execute(
                "UPDATE learning_jobs SET status='exhausted',updated_at=? "
                "WHERE status='pending' AND attempts>=?",
                (now, max_attempts),
            )
            waiting: set[str] = set()
            if batch:
                learning_batch.drop_read_items(self.conn, now)
                learning_batch.plan(self.conn, now)
                waiting = learning_batch.superseded_ids(self.conn)
            order, merge_first = "created_at,id", None
            if window_start is not None and merge_quota > 0:
                merge_first = self.merge_time(window_start, now) < merge_quota and not (
                    self.conn.execute(
                        "SELECT 1 FROM learning_jobs WHERE kind='consolidate' AND status='leased'"
                    ).fetchone()
                )
                order = (
                    ("kind!='consolidate'" if merge_first else "kind='consolidate'")
                    + ",CASE WHEN kind='consolidate' THEN updated_at ELSE created_at END"
                    ",created_at,id"
                )
            rows = self.conn.execute(
                "SELECT * FROM learning_jobs WHERE status='pending' AND next_attempt<=? "
                "AND attempts<? ORDER BY " + order,
                (now, max_attempts),
            ).fetchall()
            if newest_first:
                due = [row for row in rows if row["id"] not in waiting]
                rows = self._newest_first(due, merge_first)
            for row in rows:
                if row["id"] in waiting:
                    continue
                if scopes is not None and (row["project"], row["root"]) not in scopes:
                    continue
                controls = self.job_controls(row)
                if not controls["contribute"] or controls["paused"]:
                    continue
                if row["kind"] == "consolidate" and self._folder_busy(row, window_start):
                    continue
                sources = self._job_sources(row["id"])
                if not sources and row["kind"] == "extract":
                    # NOBLIVION-240: say why, so a job that lost its sources is not silent.
                    self.conn.execute(
                        "UPDATE learning_jobs SET status='cancelled',last_error=?,updated_at=? "
                        "WHERE id=?",
                        ("job sources missing (0 present)", now, row["id"]),
                    )
                    continue
                token = _id()
                self.conn.execute(
                    "UPDATE learning_jobs SET status='leased',attempts=attempts+1,lease_token=?,"
                    "lease_owner=?,lease_until=?,updated_at=? WHERE id=?",
                    (token, worker_id, now + lease_seconds, now, row["id"]),
                )
                progress = json.loads(row["progress"])
                if (
                    row["kind"] == "consolidate"
                    and not row["attempts"]
                    and "derivation" not in progress
                    and "slice_after" not in progress
                    and not progress.get("provider_metrics", {}).get("calls")
                ):
                    self.conn.execute(
                        "UPDATE learning_jobs SET status='cancelled',last_error=?,updated_at=? "
                        "WHERE kind='consolidate' AND project=? AND root=? AND id<>? "
                        "AND status='pending' AND " + _UNSTARTED,
                        (FOLD_REASON, now, row["project"], row["root"], row["id"]),
                    )
                result = dict(row)
                result["progress"] = progress
                result.update(
                    lease_token=token,
                    lease_owner=worker_id,
                    lease_until=now + lease_seconds,
                    attempts=row["attempts"] + 1,
                    status="leased",
                    sources=sources,
                )
                return result
        return None

    def _newest_first(self, rows: list[sqlite3.Row], merge_first: bool | None) -> list[sqlite3.Row]:
        """Put the read jobs with the newest text first (NOBLIVION-296).

        Jobs of one session stay in the order of their text, at the place of its newest
        job. Another job still runs before each read job that is younger than itself. With
        a reserved share, ``merge_first`` puts all merges first or last, as before.
        """
        reads, newest = [], {}
        for row in rows:
            if row["kind"] == "extract":
                session = (row["project"], row["root"], row["session_id"])
                date, seq = learning_ranges.newest_text(self.conn, row["id"])
                newest[session] = max(date, newest.get(session, 0.0))
                reads.append((session, seq, row))
        reads.sort(key=lambda read: (-newest[read[0]], *read[:2]))
        others = deque(row for row in rows if row["kind"] != "extract")

        def goes_first(other, read) -> bool:
            if merge_first is not None and other["kind"] == "consolidate":
                return merge_first
            return other["created_at"] < read["created_at"]

        ordered = []
        for *_, read in reads:
            while others and goes_first(others[0], read):
                ordered.append(others.popleft())
            ordered.append(read)
        return [*ordered, *others]

    def merge_time(self, window_start: float, now: float) -> float:
        """Model seconds used by merges since the window opened (NOBLIVION-294)."""
        return self.conn.execute(
            "SELECT coalesce(sum(max(0,min(b.seconds,CASE WHEN b.status='reserved' "
            "THEN ? ELSE b.updated_at END-b.created_at))),0) FROM learning_budget b "
            "JOIN learning_jobs j ON j.id=b.job_id WHERE j.kind='consolidate' "
            "AND b.created_at>=?",
            (now, window_start),
        ).fetchone()[0]

    def merge_should_yield(
        self, job_id, lease_token, window_start, quota, max_attempts, batch, scopes
    ):
        """Check at the next reservation boundary (NOBLIVION-294)."""
        now = time.time()
        row = self.validate_lease(job_id, lease_token)
        if row["kind"] != "consolidate" or self.merge_time(window_start, now) < quota:
            return False
        held = set()
        if batch:
            with db.write_tx(self.conn):
                learning_batch.drop_read_items(self.conn, now)
                learning_batch.plan(self.conn, now)
                held = learning_batch.superseded_ids(self.conn)
        for other in self.conn.execute(
            "SELECT id,project,root,session_id,kind FROM learning_jobs "
            "WHERE kind!='consolidate' AND attempts<? "
            "AND ((status='pending' AND next_attempt<=?) OR (status='leased' AND lease_until<=?))",
            (max_attempts, now, now),
        ):
            if other["id"] in held or (
                scopes is not None and (other["project"], other["root"]) not in scopes
            ):
                continue
            controls = self.job_controls(other)
            if (
                controls["contribute"]
                and not controls["paused"]
                and (other["kind"] != "extract" or self._job_sources(other["id"]))
            ):
                return True
        return False

    def _folder_busy(self, row, window_start: float | None) -> bool:
        """True while another consolidate job on the folder is leased, or waits for
        its retry and is older, or finished at or after ``window_start`` (NOBLIVION-269)."""
        return (
            self.conn.execute(
                "SELECT 1 FROM learning_jobs WHERE kind='consolidate' AND project=? AND root=? "
                "AND id<>? AND (status='leased' OR (status='pending' AND NOT ("
                + _UNSTARTED
                + ") AND (created_at<? OR (created_at=? AND id<?))) OR (? IS NOT NULL "
                "AND status IN ('done','exhausted') AND updated_at>=?))",
                (
                    row["project"],
                    row["root"],
                    row["id"],
                    row["created_at"],
                    row["created_at"],
                    row["id"],
                    window_start,
                    window_start,
                ),
            ).fetchone()
            is not None
        )

    def _job_sources(self, job_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT s.* FROM learning_sources s JOIN learning_job_sources j ON j.source_id=s.id "
            "WHERE j.job_id=? AND s.status='eligible' ORDER BY j.ordinal",
            (job_id,),
        ).fetchall() + learning_ranges.ranged_sources(self.conn, job_id)
        result = []
        for row in rows:
            source = dict(row)
            source["metadata"] = json.loads(source["metadata"])
            source["tool_name"] = source["metadata"].get("tool_name", "")
            source["scope"] = {"project": source["project"], "root": source["root"]}
            result.append(source)
        return result

    def validate_lease(self, job_id: str, lease_token: str) -> sqlite3.Row:
        """Read the current lease and controls without owning a transaction.

        A mutating caller must validate inside its existing write transaction.
        """
        row = self.conn.execute("SELECT * FROM learning_jobs WHERE id=?", (job_id,)).fetchone()
        if (
            not row
            or row["status"] != "leased"
            or row["lease_token"] != lease_token
            or row["lease_until"] <= time.time()
        ):
            raise LeaseLost("learning lease is no longer current")
        controls = self.job_controls(row)
        if not controls["contribute"] or controls["paused"]:
            raise LeaseLost("learning contribution is paused or disabled")
        return row

    def reserve(
        self,
        job_id: str,
        lease_token: str,
        *,
        limits: BudgetLimits,
        estimated_tokens: int,
        estimated_seconds: float,
        estimated_cost: float,
    ) -> dict[str, Any]:
        tokens = _number(estimated_tokens, "token")
        seconds = _number(estimated_seconds, "time")
        cost = _number(estimated_cost, "cost")
        if tokens != int(tokens):
            raise BudgetExceeded("token accounting must be integral")
        for name in (
            "window_seconds",
            "max_calls",
            "max_tokens",
            "max_seconds",
            "max_cost",
            "max_concurrency",
            "max_busy_share",
        ):
            _number(getattr(limits, name), name)
        if limits.window_seconds <= 0:
            raise BudgetExceeded("invalid budget window")
        if limits.max_busy_share > 1:
            raise BudgetExceeded("invalid busy share")
        now = time.time()
        with db.write_tx(self.conn):
            self.validate_lease(job_id, lease_token)
            self._expire_reservations()
            used = self.conn.execute(
                "SELECT count(*) calls,coalesce(sum(tokens),0) tokens,"
                "coalesce(sum(seconds),0) seconds,coalesce(sum(cost),0) cost "
                "FROM learning_budget WHERE created_at>=?",
                (now - limits.window_seconds,),
            ).fetchone()
            active = self.conn.execute(
                "SELECT count(*) FROM learning_budget WHERE status='reserved'"
            ).fetchone()[0]
            if (
                used["calls"] + 1 > limits.max_calls
                or used["tokens"] + tokens > limits.max_tokens
                or used["seconds"] + seconds > limits.max_seconds
                or used["cost"] + cost > limits.max_cost
                or (active == 0 and active >= limits.max_concurrency)
            ):
                raise BudgetExceeded("persistent learning budget exhausted")
            if active >= limits.max_concurrency:
                raise ConcurrencyExceeded("every learning call slot is reserved")
            wait = self.share_wait(limits, seconds, now)
            if wait > 0:
                raise StepAside("share", wait)
            reservation = {"id": _id(), "tokens": int(tokens), "seconds": seconds, "cost": cost}
            self.conn.execute(
                "INSERT INTO learning_budget VALUES (?,?,?,?,?,?,'reserved',?,?)",
                (reservation["id"], job_id, lease_token, int(tokens), seconds, cost, now, now),
            )
            self.conn.execute(
                "UPDATE learning_jobs SET lease_until=max(lease_until,?),updated_at=? WHERE id=?",
                (now + seconds + 30, now, job_id),
            )
            return reservation

    def share_wait(self, limits: BudgetLimits, seconds: float, now: float | None = None) -> float:
        """Seconds until a call of ``seconds`` fits the busy-share cap; 0 when it fits.

        NOBLIVION-260. The busy time of the last hour is the measured span of each
        finished call (reserve to settle, so the lease and slot waits before the
        reservation do not count; never more than the reserved seconds), and the
        full reserved seconds of each open call and of the new one. Those open
        spans are an upper bound, so the hour stays at or under the cap. The
        capacity is one hour of each call slot (``max_concurrency``).
        """
        share = limits.max_busy_share
        if share >= 1:
            return 0.0
        now = time.time() if now is None else now
        capacity = SHARE_WINDOW * max(1.0, float(limits.max_concurrency))
        allowed = share * capacity
        spans = [
            (row["created_at"], row["created_at"] + row["seconds"])
            if row["status"] == "reserved"
            else (row["created_at"], min(row["updated_at"], row["created_at"] + row["seconds"]))
            for row in self.conn.execute(
                "SELECT status,seconds,created_at,updated_at FROM learning_budget "
                "WHERE created_at>=?",
                (now - SHARE_WINDOW - SHARE_LOOKBACK,),
            )
        ]

        def busy(at: float) -> float:
            low = at - SHARE_WINDOW
            return sum(max(0.0, end - max(start, low)) for start, end in spans if start <= at)

        if busy(now) + seconds <= allowed:
            return 0.0
        # The busy time only falls as the window moves on: find the first moment
        # at which the new call fits. A call longer than the allowance never fits.
        if seconds > allowed:
            return SHARE_RETRY_MAX
        low_t, high_t = 0.0, SHARE_WINDOW
        for _ in range(14):
            mid = (low_t + high_t) / 2
            if busy(now + mid) + seconds <= allowed:
                high_t = mid
            else:
                low_t = mid
        return min(SHARE_RETRY_MAX, max(1.0, high_t))

    def provider_answered_since(self, since: float) -> bool:
        """True when a model call of this store got a real answer at or after ``since``.

        settle marks a reservation "settled" only when the call returned an
        answer or a measured token count, so such a row is a real answer from
        the provider. A call that got no answer settles as "uncertain"
        (NOBLIVION-255).
        """
        return (
            self.conn.execute(
                "SELECT 1 FROM learning_budget WHERE status='settled' AND updated_at>=? LIMIT 1",
                (since,),
            ).fetchone()
            is not None
        )

    def settle(
        self,
        reservation_id: str,
        *,
        actual_tokens: int | None = None,
        actual_seconds: float | None = None,
        actual_cost: float | None = None,
        uncertain: bool = False,
    ) -> None:
        """Never refund an uncertain reservation; count overruns when measured."""
        values = [
            None if v is None else _number(v, name)
            for v, name in (
                (actual_tokens, "token"),
                (actual_seconds, "time"),
                (actual_cost, "cost"),
            )
        ]
        if values[0] is not None and int(values[0]) != values[0]:
            raise BudgetExceeded("token accounting must be integral")
        with db.write_tx(self.conn):
            row = self.conn.execute(
                "SELECT * FROM learning_budget WHERE id=?", (reservation_id,)
            ).fetchone()
            if not row:
                raise LearningError("unknown reservation")
            self.conn.execute(
                "UPDATE learning_budget SET tokens=?,seconds=?,cost=?,status=?,"
                "updated_at=? WHERE id=?",
                (
                    max(row["tokens"], int(values[0] or 0)),
                    max(row["seconds"], values[1] or 0),
                    max(row["cost"], values[2] or 0),
                    "uncertain" if uncertain else "settled",
                    time.time(),
                    reservation_id,
                ),
            )

    def fail(
        self,
        job_id: str,
        lease_token: str,
        error: str,
        *,
        retry_delay: float = 30,
        max_attempts: int = 4,
        permanent: bool = False,
    ) -> None:
        # Exceptions may contain provider response text. Persist a bounded, sanitized
        # diagnostic only; never preserve a rejected model response or source here.
        from noblivion.redaction import redact_at_rest

        diagnostic = redact_at_rest(str(error))[:500]
        try:
            validate_safe_text(diagnostic)
        except LearningError:
            diagnostic = "learning validation failed"
        with db.write_tx(self.conn):
            job = self.validate_lease(job_id, lease_token)
            exhausted = permanent or job["attempts"] >= max_attempts
            self.conn.execute(
                "UPDATE learning_jobs SET status=?,next_attempt=?,lease_token=NULL,"
                "lease_owner=NULL,lease_until=NULL,last_error=?,updated_at=? WHERE id=?",
                (
                    "exhausted" if exhausted else "pending",
                    time.time() + max(0, retry_delay),
                    diagnostic,
                    time.time(),
                    job_id,
                ),
            )
            self._expire_reservations()

    def work_open(
        self,
        owners,
        scopes,
        *,
        max_attempts: int,
        limits: BudgetLimits | None = None,
        call_seconds: float = 0.0,
        batch: bool = False,
        window_start: float | None = None,
    ) -> bool:
        """True while learning work keeps an idle store up (NOBLIVION-248).

        A live lease of one of ``owners`` counts. A pending job counts only when
        a claim would take it now (due, attempts left, scope enabled, not paused)
        and the budget window has room for one more call. A job that no worker
        can take never keeps the store up. A job that went back with StepAside
        (a queue at the model server or the busy-share cap) counts although its
        retry is not due yet (NOBLIVION-260): that wait is a bounded back-off, so a
        quiet store stays up to finish its backlog.
        With ``batch`` (NOBLIVION-267), a capture job that waits for a pending or
        leased item of its session does not count: no worker takes it.
        NOBLIVION-294: a merge blocked by its folder's finished run does not
        count in the current window. Quota changes order, not eligibility.
        """
        now = time.time()
        owners = sorted(owners)
        if owners:
            marks = ",".join("?" * len(owners))
            if self.conn.execute(
                "SELECT 1 FROM learning_jobs WHERE status='leased' AND lease_until>? "
                f"AND lease_owner IN ({marks}) LIMIT 1",
                (now, *owners),
            ).fetchone():
                return True
        if not scopes or limits is None:
            return False
        used = self.conn.execute(
            "SELECT count(*) calls,coalesce(sum(tokens),0) tokens,"
            "coalesce(sum(seconds),0) seconds,coalesce(sum(cost),0) cost "
            "FROM learning_budget WHERE created_at>=?",
            (now - limits.window_seconds,),
        ).fetchone()
        if (
            used["calls"] + 1 > limits.max_calls
            or used["tokens"] >= limits.max_tokens
            or used["seconds"] + call_seconds > limits.max_seconds
            or used["cost"] > limits.max_cost  # a local model call costs 0
        ):
            return False
        # Held capture jobs cannot run until their batch item is done.
        held = " AND id NOT IN (" + learning_batch.HELD + ")" if batch else ""
        for row in self.conn.execute(
            "SELECT id,project,root,session_id,kind,created_at FROM learning_jobs "
            "WHERE status='pending' AND (next_attempt<=? OR last_error='StepAside') AND attempts<?"
            + held
            + " "
            "ORDER BY created_at,id",
            (now, max_attempts),
        ):
            if (row["project"], row["root"]) not in scopes:
                continue
            controls = self.job_controls(row)
            if (
                controls["contribute"]
                and not controls["paused"]
                and (row["kind"] != "consolidate" or not self._folder_busy(row, window_start))
            ):
                return True
        return False

    def release_leases(self, owners, error: str = "LearningWorkerStopped") -> int:
        """Give back every job that ``owners`` lease, with no attempt charged.

        A clean store stop calls this for its own workers (NOBLIVION-248). The
        claim counted the attempt, so this takes it back, as a deferral does.
        The job keeps its durable progress. A call still in flight keeps its
        reservation, which then counts as uncertain. A lease that already
        expired is left to the claim, which counts it as "lease expired": its
        worker lost the job before the stop, so no attempt is given back.
        """
        owners = sorted(owners)
        if not owners:
            return 0
        validate_safe_text(error)
        marks = ",".join("?" * len(owners))
        now = time.time()
        with db.write_tx(self.conn):
            return self.conn.execute(
                "UPDATE learning_jobs SET status='pending',attempts=max(0,attempts-1),"
                "next_attempt=?,lease_token=NULL,lease_owner=NULL,lease_until=NULL,"
                "last_error=?,updated_at=? WHERE status='leased' AND lease_until>? "
                f"AND lease_owner IN ({marks})",
                (now, error, now, now, *owners),
            ).rowcount

    def renew_lease(self, job_id: str, lease_token: str, lease_seconds: float) -> None:
        """Keep a current lease alive while its worker waits for a call slot.

        It never shortens a lease and never revives a lost one (NOBLIVION-242).
        """
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, (int, float))
            or not math.isfinite(lease_seconds)
            or lease_seconds <= 0
        ):
            raise LearningError("invalid lease limits")
        seconds = float(lease_seconds)
        with db.write_tx(self.conn):
            self.validate_lease(job_id, lease_token)
            now = time.time()
            self.conn.execute(
                "UPDATE learning_jobs SET lease_until=max(lease_until,?),updated_at=? WHERE id=?",
                (now + seconds, now, job_id),
            )

    def checkpoint(
        self,
        job_id: str,
        lease_token: str,
        progress: dict[str, Any],
        *,
        renew_attempts: bool = False,
    ) -> None:
        """Save the progress. A finished step renews the attempts (NOBLIVION-280)."""
        if not isinstance(progress, dict):
            raise LearningError("invalid job progress")
        serialized = canonical_json(progress)
        if len(serialized) > 1024 * 1024:
            raise LearningError("job progress too large")
        validate_safe_text(serialized)
        with db.write_tx(self.conn):
            self.validate_lease(job_id, lease_token)
            self.conn.execute(
                "UPDATE learning_jobs SET progress=?,updated_at=?,"
                "attempts=CASE WHEN ? THEN 1 ELSE attempts END WHERE id=?",
                (serialized, time.time(), renew_attempts, job_id),
            )

    def defer(
        self,
        job_id: str,
        lease_token: str,
        *,
        retry_delay: float = 3600,
        error: str = "budget unavailable",
        cap: int | None = None,
        max_attempts: int = 4,
        counter: str = "returned_deferrals",
    ) -> str:
        """Budget denial did not make a provider call and must not exhaust retries.

        With ``cap``, the job counts each such deferral in its progress as
        ``returned_deferrals`` (NOBLIVION-245). Up to ``cap`` deferrals give the
        attempt back. Past ``cap``, the attempt counts, so the job ends after at
        most ``max_attempts`` more runs. Return "deferred", "pending" (the attempt
        counted) or "exhausted". ``counter`` names the progress key of the count,
        so one kind of deferral cannot spend the count of another (NOBLIVION-253).
        """
        validate_safe_text(error)
        with db.write_tx(self.conn):
            job = self.validate_lease(job_id, lease_token)
            status, attempts, outcome = "pending", max(0, job["attempts"] - 1), "deferred"
            stored = job["progress"]
            if cap is not None:
                progress = json.loads(stored)
                count = progress.get(counter, 0)
                count = (count if type(count) is int and count >= 0 else cap) + 1
                progress[counter] = count
                if counter == "unavailable_deferrals":
                    # The first deferral of an outage marks when it began for
                    # this job; later ones keep it (NOBLIVION-253).
                    progress.setdefault("unavailable_since", time.time())
                if count > cap:
                    attempts = job["attempts"]
                    status = outcome = "exhausted" if attempts >= max_attempts else "pending"
                stored = canonical_json(progress)
            self.conn.execute(
                "UPDATE learning_jobs SET status=?,attempts=?,next_attempt=?,progress=?,"
                "lease_token=NULL,lease_owner=NULL,lease_until=NULL,last_error=?,"
                "updated_at=? WHERE id=?",
                (
                    status,
                    attempts,
                    time.time() + max(0, retry_delay),
                    stored,
                    error[:500],
                    time.time(),
                    job_id,
                ),
            )
            self._expire_reservations()
        return outcome

    def retry(self, job_id: str, *, omit_withheld: bool = False) -> None:
        """Explicit operator recovery; retained budget usage still applies.

        omit_withheld marks the job to run without the notes withheld for a
        secret (NOBLIVION-263). The mark stays in the job record. Off by default.
        """
        with db.write_tx(self.conn):
            row = self.conn.execute(
                "SELECT progress,kind,last_error FROM learning_jobs "
                "WHERE id=? AND status='exhausted'",
                (job_id,),
            ).fetchone()
            if row is None:
                raise LearningError("job is not exhausted")
            present = self._missing_sources(job_id, row["kind"], row["last_error"])
            if present is not None:
                raise LearningError(f"job sources missing ({present} present); retry refused")
            progress = json.loads(row["progress"])
            # Explicit recovery renews only the bounded format retry. Validated
            # windows, semantic comparisons and durable budget charges remain.
            progress.pop("format_repair", None)
            # An explicit retry also renews the bounded free deferrals (NOBLIVION-245).
            progress.pop("returned_deferrals", None)
            progress.pop("unavailable_deferrals", None)
            progress.pop("unavailable_since", None)
            progress.pop("embedding_deferrals", None)  # NOBLIVION-243
            if omit_withheld:
                progress["withheld_omitted"] = True
            from .learning_pages import retry_rejected

            retry_rejected(self.conn, job_id)
            self.conn.execute(
                "UPDATE learning_jobs SET status='pending',attempts=0,next_attempt=0,last_error='',"
                "progress=?,updated_at=? WHERE id=? AND status='exhausted'",
                (canonical_json(progress), time.time(), job_id),
            )

    def _missing_sources(self, job_id: str, kind: str, last_error: str) -> int | None:
        """The count of present sources when a retry cannot work, else None (NOBLIVION-240).

        A job with no sources, or one that failed because its sources changed,
        would fail again after model calls.
        """
        if kind != "extract":
            return None
        present = len(self._job_sources(job_id))
        if present == 0 or SOURCES_CHANGED in (last_error or ""):
            return present
        return None

    def retry_by_error(
        self, project: str, root: str, error: str, *, omit_withheld: bool = False
    ) -> list[str]:
        """Retry every exhausted job of one scope with this exact last error.

        After an outage many jobs end with the same error (NOBLIVION-253). Each
        job goes through retry, so each keeps its own receipts and charges.
        """
        if not root:
            raise LearningError("--root is required for a retry by error")
        ids = [
            r[0]
            for r in self.conn.execute(
                "SELECT id,kind FROM learning_jobs WHERE project=? AND root=? "
                "AND status='exhausted' AND last_error=? ORDER BY updated_at",
                (project, root, error),
            )
            # A job that lost its sources stays exhausted (NOBLIVION-240).
            if self._missing_sources(r[0], r[1], error) is None
        ]
        for job_id in ids:
            self.retry(job_id, omit_withheld=omit_withheld)
        return ids

    def current_notes(
        self, project: str, root: str, *, statement_filter: Callable[[str], bool] | None = None
    ) -> list[dict[str, Any]]:
        """Active owned notes, with an optional statement filter before evidence loads."""
        rows = self.conn.execute(
            "SELECT * FROM learning_notes WHERE project=? AND root=? AND status='active' "
            "ORDER BY logical_key,note_id",
            (project, root),
        ).fetchall()
        return [
            self._note(row)
            for row in rows
            if statement_filter is None or statement_filter(row["statement"])
        ]

    def note_vectors(self, project: str, note_ids: list[str], model: str) -> dict[str, list[float]]:
        """Stored vectors of ``model`` for these semantic targets (NOBLIVION-243).

        A managed note uses the vector of its projected memory row, a legacy
        target (``legacy:<id>``) the vector of that row. A target without a
        stored vector is absent; the caller embeds its statement.
        """
        from .embedding import blob_to_vector

        wanted = {str(note_id) for note_id in note_ids}
        found: dict[str, list[float]] = {}
        for note_id, blob in self.conn.execute(
            "SELECT n.note_id, v.blob FROM learning_notes n JOIN memories m "
            "ON m.project=n.project AND m.root=n.root AND m.path=n.path "
            "JOIN vectors v ON v.memory_id=m.id AND v.model=? WHERE n.project=?",
            (model, project),
        ):
            if note_id in wanted:
                found[note_id] = blob_to_vector(blob)
        legacy = [n for n in wanted if n.startswith("legacy:") and n[7:].isdigit()]
        for note_id in legacy:
            row = self.conn.execute(
                "SELECT v.blob FROM vectors v JOIN memories m ON m.id=v.memory_id "
                "WHERE v.memory_id=? AND v.model=? AND m.project=?",
                (int(note_id[7:]), model, project),
            ).fetchone()
            if row is not None:
                found[note_id] = blob_to_vector(row[0])
        return found

    def semantic_notes(
        self,
        project: str,
        root: str,
        *,
        session_id: str = "",
        statement_filter: Callable[[str], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Owned notes plus read-only general preferences from enabled source roots.

        The optional statement filter runs before evidence loads for both kinds.
        """
        notes = self.current_notes(project, root, statement_filter=statement_filter)
        for row in self.conn.execute(
            "SELECT * FROM learning_notes WHERE project=? AND root<>? AND status='active' "
            "AND scope='general' AND category IN ('preference','workflow') ORDER BY note_id",
            (project, root),
        ):
            if statement_filter is not None and not statement_filter(row["statement"]):
                continue
            if not self.effective_controls(project, row["root"], session_id)["use"]:
                continue
            note = self._note(row)
            note.update(read_only=True, cross_root_general=True)
            notes.append(note)
        return sorted(notes, key=lambda note: note["note_id"])

    def reconciliation_context(
        self, project: str, root: str, query: str = "", limit: int = 12
    ) -> list[dict[str, Any]]:
        """Retrieve compact, scoped legacy and managed candidates before reconciliation.

        Legacy files stay read-only. Relevance is scored over the entire scoped
        corpus before the limit; an older matching note is not hidden by row order.
        """
        if not 1 <= limit <= 50:
            raise LearningError("invalid reconciliation limit")
        stop = {
            "that",
            "this",
            "with",
            "from",
            "have",
            "will",
            "should",
            "would",
            "user",
            "tool",
            "source",
            "assistant",
            "into",
            "then",
            "than",
            "were",
            "when",
        }
        terms = list(
            dict.fromkeys(
                word for word in re.findall(r"[\w-]{4,}", query.lower()) if word not in stop
            )
        )[:24]
        score = "+".join("(instr(lower(content),?)>0)" for _ in terms) or "0"
        rows = self.conn.execute(
            "SELECT m.id,m.path,m.content,m.rev,(" + score + ") relevance FROM memories m "
            "WHERE m.project=? AND m.root=? AND m.archived_at IS NULL AND m.deleted_at IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM learning_notes n WHERE n.project=m.project "
            "AND n.root=m.root AND n.path=m.path) ORDER BY relevance DESC,m.id LIMIT ?",
            [*terms, project, root, limit],
        ).fetchall()
        candidates = []
        for row in rows:
            if terms and row["relevance"] == 0:
                continue
            content = row["content"]
            start = min(
                (content.lower().find(term) for term in terms if term in content.lower()), default=0
            )
            start = max(0, start - 200)
            candidates.append(
                (
                    row["relevance"],
                    {
                        "note_id": f"legacy:{row['id']}",
                        "logical_key": f"legacy:{row['id']}",
                        "revision": row["rev"],
                        "title": row["path"],
                        "statement": content[start : start + 1200],
                        "category": "fact",
                        "scope": "project",
                        "evidence": [],
                        "read_only": True,
                    },
                )
            )
        for note in self.semantic_notes(project, root):
            relevance = sum(term in note["statement"].lower() for term in terms)
            if terms and relevance == 0:
                continue
            compact = {
                key: note[key]
                for key in (
                    "note_id",
                    "logical_key",
                    "revision",
                    "category",
                    "scope",
                    "title",
                    "statement",
                )
            }
            if note.get("cross_root_general"):
                compact.update(read_only=True, cross_root_general=True)
            compact["evidence"] = []
            for reference in note["evidence"]:
                offset = reference["quote"].find(note["statement"])
                if offset >= 0:
                    compact["evidence"].append(
                        {
                            **reference,
                            "quote": note["statement"],
                            "start": reference["start"] + offset,
                            "end": reference["start"] + offset + len(note["statement"]),
                        }
                    )
                    break
            candidates.append((relevance, compact))
        candidates.sort(key=lambda item: (-item[0], item[1]["note_id"]))
        # The worker must record every size/secret exclusion as a dependency.
        # Silently dropping candidates here could hide a correction.
        return [note for _, note in candidates[:limit]]

    def _note(self, row: sqlite3.Row) -> dict[str, Any]:
        note = dict(row)
        note["evidence"] = [
            dict(r)
            for r in self.conn.execute(
                "SELECT source_id,source_hash,start,end,quote FROM learning_evidence "
                "WHERE note_id=? AND revision=? ORDER BY source_id,start",
                (row["note_id"], row["revision"]),
            ).fetchall()
        ]
        parts = self.conn.execute(
            "SELECT applies_when,why,questions FROM learning_revisions "
            "WHERE note_id=? AND revision=? AND questions IS NOT NULL",
            (row["note_id"], row["revision"]),
        ).fetchone()
        if parts:
            note.update(zip(LESSON_PARTS, (*parts[:2], json.loads(parts[2])), strict=True))
        return note

    def _conflict_rows(
        self, project: str | None = None, root: str | None = None, *, note_id: str | None = None
    ) -> list[sqlite3.Row]:
        conditions, params = ["d.action='conflict'"], []
        if note_id is not None:
            conditions.append("d.note_id=?")
            params.append(note_id)
        # A proposal belongs to its source scope and, when known, its target owner.
        scopes = []
        for alias in ("j", "n"):
            scope = []
            for column, value in (("project", project), ("root", root)):
                if value is not None:
                    scope.append(f"{alias}.{column}=?")
                    params.append(value)
            if scope:
                scopes.append("(" + " AND ".join(scope) + ")")
        if scopes:
            conditions.append("(" + " OR ".join(scopes) + ")")
        return self.conn.execute(
            "SELECT d.*,j.project AS source_project,j.root AS source_root "
            "FROM learning_decisions d LEFT JOIN learning_jobs j ON j.id=d.job_id "
            "LEFT JOIN learning_notes n ON n.note_id=d.note_id WHERE "
            + " AND ".join(conditions)
            + " ORDER BY d.id DESC",
            params,
        ).fetchall()

    def _inspect_conflict(self, row: sqlite3.Row, *, compact: bool = False) -> dict[str, Any]:
        detail = json.loads(row["detail"])
        decision, result = detail.get("decision", {}), detail.get("result", {})
        target_id = row["note_id"] or decision.get("note_id")
        target = self.conn.execute(
            "SELECT note_id,project,root,revision,status FROM learning_notes WHERE note_id=?",
            (target_id,),
        ).fetchone()
        if target is None and isinstance(target_id, str) and target_id.startswith("legacy:"):
            target = self.conn.execute(
                "SELECT id AS note_id,project,root,rev AS revision,"
                "CASE WHEN deleted_at IS NOT NULL "
                "THEN 'forgotten' WHEN archived_at IS NOT NULL THEN 'excluded' ELSE 'active' END "
                "AS status FROM memories WHERE id=?",
                (target_id.removeprefix("legacy:"),),
            ).fetchone()
        expected_revision = decision.get("expected_revision")
        recorded_revision = expected_revision
        if target is not None and not str(target_id).startswith("legacy:"):
            recorded = self.conn.execute(
                "SELECT max(revision) FROM learning_revisions WHERE note_id=? AND created_at<=?",
                (target_id, row["created_at"]),
            ).fetchone()[0]
            if recorded is not None:
                recorded_revision = recorded
        cleared_reason = None
        if target is not None:
            if target["status"] != "active":
                cleared_reason = "target " + target["status"]
            elif (
                recorded_revision is not None
                and target["revision"] != recorded_revision
                and (
                    str(target_id).startswith("legacy:")
                    or self._text_changed(target_id, recorded_revision)
                )
            ):
                cleared_reason = "target revision changed"

        # Decisions can also record reconciliation refusals. Verify evidence at read
        # time instead of treating every stored proposal as validated memory text.
        evidence, unavailable = [], False
        references = decision.get("evidence", [])
        if not isinstance(references, list) or len(references) > 64:
            references, unavailable = [], True
        for reference in references:
            if not isinstance(reference, dict):
                unavailable = True
                continue
            source = self.conn.execute(
                "SELECT * FROM learning_sources WHERE id=?", (reference.get("source_id"),)
            ).fetchone()
            start, end, quote = (reference.get(key) for key in ("start", "end", "quote"))
            if (
                source is None
                or source["status"] == "forgotten"
                or source["project"] != row["source_project"]
                or source["root"] != row["source_root"]
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(source["content"])
                or source["content"][start:end] != quote
                or source["sha256"] != reference.get("source_hash")
            ):
                unavailable = True
                continue
            if source["status"] == "excluded":
                cleared_reason = cleared_reason or "source excluded"
            evidence.append(
                {
                    key: reference[key]
                    for key in ("source_id", "source_hash", "start", "end", "quote")
                }
            )
        reason = result.get("reason") or decision.get("reason") or "explicit resolution required"
        statement = decision.get("statement")
        try:
            validate_safe_text(
                canonical_json({"reason": reason, "statement": statement, "evidence": evidence})
            )
        except LearningError:
            reason, unavailable = "proposal content unavailable", True
        if unavailable:
            statement, evidence = None, []
        value = {
            "conflict_id": f"conflict:{row['id']}",
            "decision_id": row["id"],
            "state": "cleared" if cleared_reason else "open",
            "cleared_reason": cleared_reason,
            "reason": reason,
            "note_id": target_id,
            "target_revision": expected_revision,
            "recorded_target_revision": recorded_revision,
            "current_revision": target["revision"] if target else None,
            "current_status": target["status"] if target else None,
            "target_scope": {"project": target["project"], "root": target["root"]}
            if target
            else None,
            "source_scope": {"project": row["source_project"], "root": row["source_root"]},
            "created_at": row["created_at"],
        }
        if compact:
            value["reason"] = str(reason)[:240]
        else:
            value.update(
                job_id=row["job_id"],
                proposed_statement=statement,
                evidence=evidence,
                evidence_unavailable=unavailable,
                semantic_target_id=decision.get("semantic_review", {}).get("target_id"),
            )
        return value

    def iter_conflicts(
        self,
        project: str | None = None,
        root: str | None = None,
        *,
        note_id: str | None = None,
        compact: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Read scoped proposals with current target and evidence state.

        The caller owns any transaction needed to keep the reads in one snapshot.
        SQL rows and stored decision payloads stay private to the ledger.
        """
        for row in self._conflict_rows(project, root, note_id=note_id):
            yield self._inspect_conflict(row, compact=compact)

    def _conflict_status(self, project: str | None, root: str | None) -> dict[str, Any]:
        pending, count = [], 0
        for conflict in self.iter_conflicts(project, root, compact=True):
            if conflict["state"] == "open":
                count += 1
                if len(pending) < 20:
                    pending.append(conflict)
        return {"open_count": count, "items": pending, "limit": 20}

    def inspect(
        self, note_id: str, *, project: str | None = None, root: str | None = None
    ) -> dict[str, Any]:
        if note_id.startswith("conflict:"):
            if not project or not root:
                raise LearningError("conflict inspection requires project and root")
            # Filter before reading proposal text or evidence. A sequential decision
            # ID is an identifier, not authorization to inspect another scope.
            row = self.conn.execute(
                "SELECT d.*,j.project AS source_project,j.root AS source_root "
                "FROM learning_decisions d LEFT JOIN learning_jobs j ON j.id=d.job_id "
                "LEFT JOIN learning_notes n ON n.note_id=d.note_id "
                "LEFT JOIN memories m ON json_extract(d.detail,'$.decision.note_id')="
                "'legacy:' || m.id WHERE d.id=? AND d.action='conflict' AND "
                "((j.project=? AND j.root=?) OR (n.project=? AND n.root=?) "
                "OR (m.project=? AND m.root=?))",
                (note_id.removeprefix("conflict:"), project, root, project, root, project, root),
            ).fetchone()
            if row is None:
                raise LearningError("unknown conflict")
            return self._inspect_conflict(row)
        row = self.conn.execute(
            "SELECT * FROM learning_notes WHERE note_id=?", (note_id,)
        ).fetchone()
        if not row:
            raise LearningError("unknown note")
        note = self._note(row)
        note["history"] = [
            dict(r)
            for r in self.conn.execute(
                "SELECT revision,action,snapshot,created_at FROM learning_revisions "
                "WHERE note_id=? ORDER BY revision",
                (note_id,),
            ).fetchall()
        ]
        for revision in note["history"]:
            revision["snapshot"] = json.loads(revision["snapshot"])
        outbox = self.conn.execute(
            "SELECT * FROM learning_outbox WHERE note_id=?", (note_id,)
        ).fetchone()
        note["projection"] = dict(outbox) if outbox else None
        note["conflicts"] = list(self.iter_conflicts(note_id=note_id, compact=True))
        return note

    def validate_evidence(
        self, evidence: Any, project: str, root: str, *, job_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Resolve eligible exact evidence without owning a transaction.

        A mutating caller must validate inside its existing write transaction.
        """
        if not isinstance(evidence, list) or not evidence or len(evidence) > 64:
            raise LearningError("memory requires bounded exact source evidence")
        validated = []
        for reference in evidence:
            if not isinstance(reference, dict):
                raise LearningError("invalid evidence")
            source = self.conn.execute(
                "SELECT * FROM learning_sources WHERE id=?", (reference.get("source_id"),)
            ).fetchone()
            if (
                not source
                or source["status"] != "eligible"
                or source["project"] != project
                or source["root"] != root
            ):
                raise LearningError("evidence is unavailable or outside the source scope")
            start, end = reference.get("start"), reference.get("end")
            quote = reference.get("quote")
            if (
                type(start) is not int
                or type(end) is not int
                or start < 0
                or end <= start
                or end > len(source["content"])
                or source["content"][start:end] != quote
                or reference.get("source_hash") != source["sha256"]
            ):
                raise LearningError("evidence span or hash mismatch")
            # Existing revision references are allowed for an explicit correction;
            # new evidence must still come from this job or a stored note revision.
            if (
                job_id
                and not self.conn.execute(
                    "SELECT 1 FROM learning_job_sources WHERE job_id=? AND source_id=? "
                    "UNION SELECT 1 FROM learning_evidence WHERE source_id=? LIMIT 1",
                    (job_id, source["id"], source["id"]),
                ).fetchone()
                and not learning_ranges.in_job_range(self.conn, job_id, source["id"])
            ):
                raise LearningError("evidence is not part of this job or existing memory")
            validated.append(
                {
                    "source_id": source["id"],
                    "source_hash": source["sha256"],
                    "start": start,
                    "end": end,
                    "quote": quote,
                    "role": source["role"],
                }
            )
        return validated

    def _has_typed_statement(self, statement: str, references: list[dict]) -> bool:
        from .learning_miner import proves_typed_statement

        for ref in references:
            if ref["role"] == "user" and statement in ref["quote"]:
                source = self.conn.execute(
                    "SELECT role,content,metadata FROM learning_sources WHERE id=?",
                    (ref["source_id"],),
                ).fetchone()
                if proves_typed_statement(source, ref, statement):
                    return True
        return False

    def _validate_decision(
        self,
        decision: dict[str, Any],
        job: sqlite3.Row,
        progress: dict,
        *,
        extended_fact_gate: bool,
    ) -> dict[str, Any]:
        action = decision.get("action")
        if action not in {"add", "unchanged", "update", "supersede", "conflict", "reject"}:
            raise LearningError("invalid reconciliation action")
        if action == "add":
            snapshot = decision.get("semantic_snapshot")
            if "semantic" in progress and snapshot is None:
                raise SemanticSnapshotChanged("automatic addition lacks semantic snapshot")
            if snapshot is not None:
                current = semantic_snapshot(
                    self.semantic_notes(job["project"], job["root"], session_id=job["session_id"])
                )
                if snapshot_digest(snapshot) != current:
                    raise SemanticSnapshotChanged("managed memory snapshot changed")
                decision = {**decision, "semantic_snapshot": current}
        validate_safe_text(canonical_json(decision))
        if action in {"reject", "conflict"}:
            return dict(decision)
        target = decision.get("note_id")
        if isinstance(target, str) and target.startswith("legacy:"):
            if action != "unchanged":
                raise LearningError("legacy memory requires an explicit adoption before editing")
            try:
                legacy_id = int(target.split(":", 1)[1])
            except ValueError as exc:
                raise LearningError("invalid legacy target") from exc
            row = self.conn.execute(
                "SELECT 1 FROM memories WHERE id=? AND project=? AND root=? "
                "AND archived_at IS NULL AND deleted_at IS NULL",
                (legacy_id, job["project"], job["root"]),
            ).fetchone()
            if not row:
                raise LearningError("legacy memory is no longer current")
            return dict(decision)
        result = dict(decision)
        for field, maximum in (
            ("logical_key", 256),
            ("title", 300),
            ("statement", MAX_STATEMENT),
            ("observed_at", 64),
        ):
            validate_text(result.get(field), field, maximum)
        if result.get("category") not in CATEGORIES or result.get("scope") not in {
            "project",
            "general",
        }:
            raise LearningError("invalid memory category or scope")
        if result.get("effective_at") is not None:
            validate_text(result["effective_at"], "effective_at", 64)
        result["evidence"] = self.validate_evidence(
            result.get("evidence"), job["project"], job["root"], job_id=job["id"]
        )
        statement = result["statement"]
        category = result["category"]
        if category in GUIDANCE_CATEGORIES and action != "unchanged":
            if not self._has_typed_statement(statement, result["evidence"]):
                return {
                    "action": "reject",
                    "reason": "user guidance requires a statement the user typed",
                }
        elif not any(statement in ref["quote"] for ref in result["evidence"]):
            raise LearningError("statement must be extractive and directly evidenced")
        if (
            category in GUIDANCE_CATEGORIES
            and action == "unchanged"
            and not any(
                ref["role"] == "user" and statement in ref["quote"] for ref in result["evidence"]
            )
        ):
            raise LearningError("user memory requires direct user evidence")
        if category == "fact" and not any(
            ref["role"] in {"user", "tool"} and statement in ref["quote"]
            for ref in result["evidence"]
        ):
            raise LearningError("fact requires user or tool evidence")
        if category == "fact" and is_noise_fact(statement, extended=extended_fact_gate):
            # Saved decisions must pass the fact gate of their extraction contract.
            return {"action": "reject", "reason": "statement is operational noise"}
        if result["scope"] == "general" and category not in {"preference", "workflow"}:
            raise LearningError("only user preferences and workflows may have general scope")
        if category == "proven_fix":
            proof = result.get("proof")
            if not isinstance(proof, dict):
                raise LearningError("proven fix requires before and after evidence")
            result["proof"] = {}
            for phase in ("before", "after"):
                refs = self.validate_evidence(
                    proof.get(phase), job["project"], job["root"], job_id=job["id"]
                )
                if not any(ref["role"] == "tool" for ref in refs):
                    raise LearningError("fix proof requires observed tool results")
                result["proof"][phase] = refs
        return result

    def finish(
        self,
        job_id: str,
        lease_token: str,
        decisions: list[dict[str, Any]],
        *,
        enqueue_consolidation: bool = False,
    ) -> list[dict[str, Any]]:
        if not isinstance(decisions, list) or len(decisions) > 512:
            raise LearningError("invalid decision count")
        with db.write_tx(self.conn):
            job = self.validate_lease(job_id, lease_token)
            progress = json.loads(job["progress"])
            configuration = (
                progress.get("execution_configuration") or progress.get("call_configuration") or {}
            )
            frozen = "execution_fingerprint" in progress or "fingerprint" in progress
            extended_fact_gate = (
                not frozen or configuration.get("contract", 1) >= FACT_GATE_CONTRACT
            )
            validated = [
                self._validate_decision(item, job, progress, extended_fact_gate=extended_fact_gate)
                for item in decisions
            ]
            results = [self._reconcile(item, job) for item in validated]
            self._mark_done(job, enqueue_consolidation)
            return results

    def _mark_done(self, job: sqlite3.Row, enqueue_consolidation: bool) -> None:
        """The last step of the transaction that saves the results of a job."""
        self.conn.execute(
            "UPDATE learning_jobs SET status='done',lease_token=NULL,lease_owner=NULL,"
            "lease_until=NULL,last_error='',updated_at=? WHERE id=?",
            (time.time(), job["id"]),
        )
        # NOBLIVION-267: a batch item raises its session watermark and cancels
        # the covered per-capture jobs in this same transaction.
        learning_batch.commit(self.conn, job["id"], time.time())
        self._expire_reservations()
        if enqueue_consolidation:
            self._enqueue_derivation(job["project"], job["root"], job["session_id"])

    def save_lessons(
        self,
        job_id: str,
        lease_token: str,
        lessons: list[dict[str, Any]],
        comparisons: dict[str, dict[str, Any]],
        notes: Iterable[dict[str, Any]],
        *,
        enqueue_consolidation: bool = False,
    ) -> list[dict[str, Any]]:
        """Save the lessons of one finished job of the new miner (NOBLIVION-296).

        ``lessons`` and ``comparisons`` are ``kept`` and ``compare`` of ``Miner.run``.
        ``notes`` are the notes that the run compared with; their revisions fence each
        change. One transaction checks the lease, applies the lessons in order and marks
        the job done, or changes nothing. A lesson that fails its own validation, or whose
        target changed, is left out (action ``reject``) with a recorded reason. The result
        has one item per lesson.
        """
        if not isinstance(lessons, list) or len(lessons) > 512:
            raise LearningError("invalid lesson count")
        with db.write_tx(self.conn):
            job = self.validate_lease(job_id, lease_token)
            # A target is a compared note or an earlier lesson of this job. Each one stands
            # for a note and the revision that has the compared text.
            targets = {note["note_id"]: (note["note_id"], note["revision"]) for note in notes}
            results = []
            for lesson in lessons:
                self.conn.execute("SAVEPOINT lesson")
                try:
                    checked = self._validate_lesson(lesson, job)
                    comparison = comparisons.get(lesson["id"])
                    if not isinstance(comparison, dict):
                        raise LearningError("lesson has no comparison")
                    result = self._save_lesson(checked, comparison, targets, job)
                except LearningError:
                    # The text of the lesson can be the fault, so the record has none of it.
                    self.conn.execute("ROLLBACK TO lesson")
                    reason = "the lesson failed its validation"
                    result = {"action": "reject", "note_id": None, "reason": reason}
                    self._record_decision(job, {"action": "reject", "miner": "new"}, result)
                self.conn.execute("RELEASE lesson")
                if "revision" in result:
                    targets[lesson["id"]] = (result["note_id"], result["revision"])
                results.append({"lesson_id": lesson["id"], **result})
            self._mark_done(job, enqueue_consolidation)
            return results

    def _validate_lesson(self, lesson: Any, job: sqlite3.Row) -> dict[str, Any]:
        """Check one lesson against the stored sources and return its note fields."""
        from .learning_miner import CATEGORIES as LESSON_CATEGORIES
        from .learning_miner import human_spans, unsafe
        from .learning_miner_gate import SUPPORT_MIN_SURE

        if not isinstance(lesson, dict) or unsafe(lesson):
            raise LearningError("unsafe or invalid lesson")
        category, scope = lesson.get("category"), lesson.get("scope")
        if category not in LESSON_CATEGORIES or scope not in ("project", "general"):
            raise LearningError("invalid lesson category or scope")
        for field, maximum, empty in (
            ("id", 256, False),
            ("title", 300, False),
            ("lesson", MAX_STATEMENT, False),
            ("observed_at", 64, False),
            ("when", MAX_STATEMENT, True),
            ("why", MAX_STATEMENT, True),
        ):
            validate_text(lesson.get(field), field, maximum, empty=empty)
        questions, quotes = lesson.get("questions"), lesson.get("quotes")
        if not isinstance(questions, list) or not isinstance(quotes, list):
            raise LearningError("invalid lesson questions or quotes")
        for question in questions:
            validate_text(question, "question")
        evidence = self.validate_evidence(
            [
                {**quote, "source_hash": quote.get("sha256")} if isinstance(quote, dict) else quote
                for quote in quotes
            ],
            job["project"],
            job["root"],
            job_id=job["id"],
        )

        def typed(ref):
            if ref["role"] != "user":
                return False
            content, metadata = self.conn.execute(
                "SELECT content,metadata FROM learning_sources WHERE id=?", (ref["source_id"],)
            ).fetchone()
            return any(
                start <= ref["start"] and ref["end"] <= end
                for start, end in human_spans(content, json.loads(metadata))
            )

        if category in {"preference", "workflow", "decision"} and not any(map(typed, evidence)):
            raise LearningError("user guidance requires a quote that the user typed")
        note = {
            "category": category,
            "scope": scope if category in {"preference", "workflow"} else "project",
            "title": lesson["title"],
            "statement": lesson["lesson"],
            "when": lesson["when"],
            "why": lesson["why"],
            "questions": questions,
            "observed_at": lesson["observed_at"],
            "effective_at": None,
            "evidence": evidence,
        }
        if "support_sure" in lesson:
            sure = lesson["support_sure"]
            if type(sure) not in (int, float) or not SUPPORT_MIN_SURE <= sure <= 100:
                raise LearningError("invalid lesson support certainty")
            note["support_sure"] = sure
        return note

    def _save_lesson(
        self,
        lesson: dict[str, Any],
        comparison: dict[str, Any],
        targets: dict[str, tuple[str, int]],
        job: sqlite3.Row,
    ) -> dict[str, Any]:
        """Apply one validated lesson and record the decision."""
        action = comparison.get("action")
        if action not in {"add", "strengthen", "update", "conflict", "undecided"}:
            raise LearningError("invalid lesson action")
        note_id = revision = row = None
        if action == "add":
            # As in the older path: one active note per text.
            row = self._active_statement(job["project"], job["root"], lesson["statement"])
        else:
            note_id, revision = targets.get(comparison.get("note"), (None, None))
            row = self.conn.execute(
                "SELECT * FROM learning_notes WHERE note_id=? AND project=?",
                (note_id, job["project"]),
            ).fetchone()
        change = {"miner": "new", "job_id": job["id"]}
        scope = (job["project"], job["root"])

        def leave(result_action, reason):
            result = {"action": result_action, "note_id": note_id, "reason": reason}
            # The target of an unchanged lesson can still be the target of a later lesson.
            return {**result, "revision": revision} if result_action == "unchanged" else result

        if action == "undecided":
            result = leave("reject", "the comparison gave no usable answer")
        elif action == "add" and row is None:
            lesson["logical_key"] = "lesson:" + _id()
            result = self._write_note(lesson, *scope, None, "add", **change)
        elif row is None:
            result = leave("reject", "the target was not saved or is gone")
        elif action != "add" and (
            row["status"] != "active" or self._text_changed(note_id, revision)
        ):
            result = leave("reject", "the target changed after the comparison")
        elif action == "conflict":
            result = leave("conflict", comparison.get("reason") or "explicit resolution required")
        elif action == "update" and (row["root"], row["scope"]) != (job["root"], lesson["scope"]):
            result = leave("conflict", "the target has another folder or scope")
        elif action == "update" and row["category"] == "proven_fix":
            result = leave("conflict", "the update has no proof from before and after")
        elif (
            action == "update"
            and row["category"] in {"preference", "workflow", "decision"}
            and lesson["category"] not in {"preference", "workflow", "decision"}
        ):
            result = leave("conflict", "the target is a rule that the user typed")
        elif action == "update" and self._newest_quote(lesson["evidence"]) < self._newest_quote(
            self._note(row)["evidence"]
        ):
            # The queue reads the newest text first, so older text can come later.
            result = leave("reject", "the target has newer text")
        elif action == "update" and all(ref["role"] == "tool" for ref in lesson["evidence"]):
            result = leave("conflict", "tool output can show an old copy")
        elif action == "update":
            lesson["logical_key"] = row["logical_key"]
            result = self._write_note(lesson, *scope, row, "update", **change)
        else:
            note_id, revision = row["note_id"], row["revision"]
            previous = self._note(row)
            known = {(ref["source_id"], ref["start"], ref["end"]) for ref in previous["evidence"]}
            new = [
                ref
                for ref in lesson["evidence"]
                if (ref["source_id"], ref["start"], ref["end"]) not in known
                # The merge and the proof check refuse such a quote.
                and not self._quoted(ref)
            ][: max(0, MAX_NOTE_QUOTES - len(known))]
            if row["root"] != job["root"]:
                result = leave("unchanged", "the target belongs to another folder")
            elif not new:
                result = leave("unchanged", "no new quote that the note can take")
            else:
                stronger = {
                    **previous,
                    "evidence": [*previous["evidence"], *new],
                    "observed_at": max(previous["observed_at"], lesson["observed_at"]),
                }
                proof = self._revision_details(note_id, revision).get("proof")
                if proof:
                    stronger["proof"] = proof
                result = self._write_note(stronger, *scope, row, "strengthen", **change)
        decision = {
            **lesson,
            "action": action,
            "note_id": note_id,
            "expected_revision": revision,
            "reason": comparison.get("reason", ""),
            "miner": "new",
        }
        validate_safe_text(canonical_json(decision))
        self._record_decision(job, decision, result)
        return result

    def _newest_quote(self, evidence: list[dict[str, Any]]) -> float:
        """The time of the newest source that these quotes come from."""
        return max(
            self.conn.execute(
                "SELECT coalesce(julianday(observed_at),0) FROM learning_sources WHERE id=?",
                (ref["source_id"],),
            ).fetchone()[0]
            for ref in evidence
        )

    def _quoted(self, ref: dict[str, Any]) -> bool:
        """Whether the quote stands in quoted text, in code or in an injected source."""
        [content] = self.conn.execute(
            "SELECT content FROM learning_sources WHERE id=?", (ref["source_id"],)
        ).fetchone()
        return is_quoted_or_injected(content, ref["start"], ref["end"])

    def _text_changed(self, note_id: str, revision: int) -> bool:
        """Whether a later revision did more than add quotes to the note."""
        return (
            self.conn.execute(
                "SELECT 1 FROM learning_revisions WHERE note_id=? AND revision>? "
                "AND action<>'strengthen' LIMIT 1",
                (note_id, revision),
            ).fetchone()
            is not None
        )

    def _revision_details(self, note_id: str, revision: int) -> dict[str, Any]:
        snapshot = self.conn.execute(
            "SELECT snapshot FROM learning_revisions WHERE note_id=? AND revision=?",
            (note_id, revision),
        ).fetchone()
        return json.loads(snapshot[0]).get("details", {}) if snapshot else {}

    def _active_statement(self, project: str, root: str, statement: str) -> sqlite3.Row | None:
        """The active note of this folder with the same text."""
        normalized = " ".join(statement.casefold().split())
        for candidate in self.conn.execute(
            "SELECT * FROM learning_notes WHERE project=? AND root=? AND status='active'",
            (project, root),
        ):
            if " ".join(candidate["statement"].casefold().split()) == normalized:
                return candidate
        return None

    def _reconcile(self, decision: dict[str, Any], job: sqlite3.Row) -> dict[str, Any]:
        action = decision["action"]
        note_id = decision.get("note_id")
        result: dict[str, Any] = {"action": action, "note_id": note_id}
        if isinstance(note_id, str) and note_id.startswith("legacy:") and action == "unchanged":
            # The validated legacy target stays untouched, including its provenance.
            self.conn.execute(
                "INSERT INTO learning_decisions(job_id,action,detail,created_at) VALUES (?,?,?,?)",
                (
                    job["id"],
                    action,
                    canonical_json({"decision": decision, "result": result}),
                    time.time(),
                ),
            )
            return result
        if action not in {"reject", "conflict"}:
            row = None
            if note_id:
                row = self.conn.execute(
                    "SELECT * FROM learning_notes WHERE note_id=? AND project=? AND root=?",
                    (note_id, job["project"], job["root"]),
                ).fetchone()
                if row is None:
                    result.update(action="conflict", reason="target note is unavailable")
            else:
                row = self.conn.execute(
                    "SELECT * FROM learning_notes WHERE project=? AND root=? AND logical_key=? "
                    "AND status='active'",
                    (job["project"], job["root"], decision["logical_key"]),
                ).fetchone()
            if row is None and not note_id and action == "add":
                row = self._active_statement(job["project"], job["root"], decision["statement"])
            if result["action"] != "conflict":
                if (
                    row
                    and row["status"] == "active"
                    and " ".join(row["statement"].casefold().split())
                    == " ".join(decision["statement"].casefold().split())
                ):
                    result.update(
                        action="unchanged", note_id=row["note_id"], revision=row["revision"]
                    )
                elif action == "add" and row is None:
                    result = self._write_note(decision, job["project"], job["root"], None, "add")
                elif action in {"update", "supersede"} and row is not None:
                    if (
                        not note_id
                        or row["status"] != "active"
                        or decision.get("expected_revision") != row["revision"]
                        or decision["logical_key"] != row["logical_key"]
                    ):
                        result.update(action="conflict", reason="expected revision does not match")
                    elif action == "update":
                        result = self._write_note(
                            decision, job["project"], job["root"], row, "update"
                        )
                    else:
                        self._set_status(row, "superseded")
                        result = self._write_note(
                            decision, job["project"], job["root"], None, "supersede"
                        )
                        result["superseded_note_id"] = row["note_id"]
                else:
                    result.update(action="conflict", reason="explicit current target required")
        self._record_decision(job, decision, result)
        return result

    def _record_decision(
        self, job: sqlite3.Row, decision: dict[str, Any], result: dict[str, Any]
    ) -> None:
        self.conn.execute(
            "INSERT INTO learning_decisions(job_id,note_id,action,detail,created_at) "
            "VALUES (?,?,?,?,?)",
            (
                job["id"],
                result.get("note_id") if self._known_note(result.get("note_id")) else None,
                result["action"],
                canonical_json({"decision": decision, "result": result}),
                time.time(),
            ),
        )

    def _known_note(self, note_id: str | None) -> bool:
        return bool(
            note_id
            and self.conn.execute(
                "SELECT 1 FROM learning_notes WHERE note_id=?", (note_id,)
            ).fetchone()
        )

    def _write_note(
        self,
        decision: dict[str, Any],
        project: str,
        root: str,
        old: sqlite3.Row | None,
        action: str,
        *,
        miner: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        note = {
            key: decision.get(key)
            for key in (
                "logical_key",
                "scope",
                "category",
                "title",
                "statement",
                "observed_at",
                "effective_at",
            )
        }
        note.update(
            note_id=old["note_id"] if old else _id(),
            project=project,
            root=root,
            revision=old["revision"] + 1 if old else 1,
            status="active",
            created_at=old["created_at"] if old else now,
            updated_at=now,
        )
        note["path"] = f"learned-{note['note_id']}.md"
        note["evidence"] = decision["evidence"]
        note["file_hash"] = text_hash(self.render_note(note))
        fields = (
            "note_id",
            "project",
            "root",
            "logical_key",
            "path",
            "revision",
            "status",
            "scope",
            "category",
            "title",
            "statement",
            "observed_at",
            "effective_at",
            "file_hash",
            "created_at",
            "updated_at",
        )
        self.conn.execute(
            "INSERT INTO learning_notes("
            + ",".join(fields)
            + ") VALUES ("
            + ",".join("?" for _ in fields)
            + ") ON CONFLICT(note_id) DO UPDATE SET "
            + ",".join(f"{field}=excluded.{field}" for field in fields if field != "note_id"),
            [note[field] for field in fields],
        )
        evidence = list(decision["evidence"])
        for refs in decision.get("proof", {}).values():
            evidence.extend(refs)
        correction = decision.get("correction", {})
        if isinstance(correction, dict):
            for key in ("previous_evidence", "current_evidence"):
                if key in correction:
                    evidence.extend(self.validate_evidence(correction[key], project, root))
        for ref in evidence:
            self.conn.execute(
                "INSERT OR IGNORE INTO learning_evidence VALUES (?,?,?,?,?,?,?)",
                (
                    note["note_id"],
                    note["revision"],
                    ref["source_id"],
                    ref["source_hash"],
                    ref["start"],
                    ref["end"],
                    ref["quote"],
                ),
            )
        # Render from the complete persisted evidence, including proof/correction.
        note = self._note(
            self.conn.execute(
                "SELECT * FROM learning_notes WHERE note_id=?", (note["note_id"],)
            ).fetchone()
        )
        note.update({key: decision[key] for key in LESSON_PARTS if key in decision})
        note["file_hash"] = text_hash(self.render_note(note))
        self.conn.execute(
            "UPDATE learning_notes SET file_hash=? WHERE note_id=?",
            (note["file_hash"], note["note_id"]),
        )
        snapshot = dict(note)
        snapshot["details"] = {
            key: decision[key]
            for key in ("correction", "proof", "restored", "support_sure")
            if key in decision
        }
        self.conn.execute(
            "INSERT INTO learning_revisions(note_id,revision,action,snapshot,created_at,"
            "applies_when,why,questions,miner,job_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                note["note_id"],
                note["revision"],
                action,
                canonical_json(snapshot),
                now,
                note.get("when"),
                note.get("why"),
                canonical_json(note["questions"]) if "questions" in note else None,
                miner,
                job_id,
            ),
        )
        self._queue(note["note_id"], note["revision"], "write")
        self._invalidate(note)
        return {
            "action": action,
            "note_id": note["note_id"],
            "revision": note["revision"],
            "stored": True,
            "indexed": False,
        }

    def _queue(self, note_id: str, revision: int, operation: str) -> None:
        self.conn.execute(
            "INSERT INTO learning_outbox(note_id,revision,operation,updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(note_id) DO UPDATE SET revision=excluded.revision,"
            "operation=excluded.operation,status='pending',attempts=0,last_error='',"
            "updated_at=excluded.updated_at",
            (note_id, revision, operation, time.time()),
        )

    def _invalidate(self, note: dict[str, Any] | sqlite3.Row) -> None:
        from .learning_consolidation import withdraw

        withdraw(self, note_ids=[note["note_id"]], project=note["project"])
        rev = db.bump_rev(self.conn)
        self.conn.execute(
            "UPDATE memories SET archived_at=?,rev=?,updated_at=? WHERE project=? AND "
            "root=? AND path=?",
            (db.utc_now(), rev, db.utc_now(), note["project"], note["root"], note["path"]),
        )

    def _set_status(
        self, row: sqlite3.Row, status: str, *, undo: bool = False, reason: str | None = None
    ) -> None:
        """``undo`` marks the undo of an added note: it restores revision 0, no note."""
        snapshot = {"status": status, **({"details": {"restored": 0}} if undo else {})}
        if reason is not None:
            snapshot.setdefault("details", {})["reason"] = reason
        revision = row["revision"] + 1
        self.conn.execute(
            "UPDATE learning_notes SET status=?,revision=?,updated_at=? WHERE note_id=?",
            (status, revision, time.time(), row["note_id"]),
        )
        self.conn.execute(
            "INSERT INTO learning_revisions(note_id,revision,action,snapshot,created_at) "
            "VALUES (?,?,?,?,?)",
            (
                row["note_id"],
                revision,
                "undo" if undo else status,
                canonical_json(snapshot),
                time.time(),
            ),
        )
        self._queue(row["note_id"], revision, "remove")
        self._invalidate(row)

    def edit(
        self,
        note_id: str,
        expected_revision: int,
        *,
        title: str | None = None,
        statement: str | None = None,
        evidence: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Validate explicit edits with the automatic evidence/authority contract."""
        from .learning_extract import (
            ValidationError,
            contains_authority,
            source_date,
            validate_stored_candidate,
        )

        error_prefix = "edited memory failed shared validation: "
        with db.write_tx(self.conn):
            row = self.conn.execute(
                "SELECT * FROM learning_notes WHERE note_id=?", (note_id,)
            ).fetchone()
            if (
                type(expected_revision) is not int
                or not row
                or row["status"] != "active"
                or row["revision"] != expected_revision
            ):
                raise RevisionConflict("expected active note revision does not match")
            previous = self._note(row)
            current_statement = (
                previous["statement"]
                if statement is None
                else validate_text(statement, "statement", MAX_STATEMENT)
            )
            current_title = previous["title"] if title is None else title
            guidance = row["category"] in GUIDANCE_CATEGORIES
            same_statement = current_statement == row["statement"]
            references = evidence
            if references is None:
                references = [
                    ref
                    for ref in previous["evidence"]
                    if (guidance and same_statement) or current_statement in ref["quote"]
                ]
            references = self.validate_evidence(references, row["project"], row["root"])
            if guidance:
                if same_statement and {
                    (ref["source_id"], ref["start"], ref["end"]) for ref in references
                } == {(ref["source_id"], ref["start"], ref["end"]) for ref in previous["evidence"]}:
                    validate_safe_text(validate_text(current_title, "title", 160))
                    if contains_authority(current_title):
                        raise LearningError(error_prefix + "memory cannot grant authority")
                    return self._write_note(
                        {**previous, "title": current_title},
                        row["project"],
                        row["root"],
                        row,
                        "edit",
                    )
                if not self._has_typed_statement(current_statement, references):
                    raise LearningError(
                        error_prefix + "user guidance requires a statement the user typed"
                    )
            # Load the actual immutable sources, including tool metadata needed
            # to establish a proven fix. Existing text is not human authority.
            all_refs = list(references) + previous["evidence"]
            proof = self._revision_details(note_id, row["revision"]).get("proof")
            if proof:
                all_refs.extend(ref for refs in proof.values() for ref in refs)
            sources = []
            for source_id in dict.fromkeys(ref["source_id"] for ref in all_refs):
                source_row = self.conn.execute(
                    "SELECT * FROM learning_sources WHERE id=? AND status='eligible'",
                    (source_id,),
                ).fetchone()
                if source_row is None:
                    raise LearningError("edited memory source is unavailable")
                source = dict(source_row)
                source["metadata"] = json.loads(source["metadata"])
                source["tool_name"] = source["metadata"].get("tool_name", "")
                source["scope"] = {"project": source["project"], "root": source["root"]}
                sources.append(source)
            source_map = {source["id"]: source for source in sources}
            candidate = {
                key: previous[key] for key in ("logical_key", "category", "scope", "effective_at")
            }
            candidate.update(
                action="update",
                note_id=note_id,
                expected_revision=expected_revision,
                title=current_title,
                statement=current_statement,
                evidence=references,
                observed_at=max(source_date(source_map[ref["source_id"]]) for ref in references),
                correction={
                    "previous_statement": previous["statement"],
                    "current_statement": current_statement,
                    "previous_evidence": previous["evidence"],
                    "current_evidence": references,
                },
            )
            if proof is not None:
                candidate["proof"] = proof
            try:
                validated = validate_stored_candidate(candidate, sources, [previous])
            except ValidationError as exc:
                raise LearningError(error_prefix + str(exc)) from exc
            validated.update({key: previous[key] for key in LESSON_PARTS if key in previous})
            return self._write_note(validated, row["project"], row["root"], row, "edit")

    def exclude(self, note_id: str, *, expected_revision: int | None = None) -> dict[str, Any]:
        with db.write_tx(self.conn):
            row = self.conn.execute(
                "SELECT * FROM learning_notes WHERE note_id=?", (note_id,)
            ).fetchone()
            if expected_revision is not None and (
                not row or row["status"] != "active" or row["revision"] != expected_revision
            ):
                raise RevisionConflict("expected active note revision does not match")
            if not row:
                raise LearningError("unknown note")
            self._exclude_notes([row])
        return {
            "note_id": note_id,
            "status": "excluded" if row["status"] == "active" else row["status"],
        }

    def exclude_active_notes(self, revisions: dict[str, int]) -> tuple[int, int, list[sqlite3.Row]]:
        """Apply a reviewed set in one transaction and keep other active notes."""
        with db.write_tx(self.conn):
            count = "SELECT count(*) FROM learning_notes WHERE status='active'"
            before = self.conn.execute(count).fetchone()[0]
            rows = []
            for note_id, revision in revisions.items():
                row = self.conn.execute(
                    "SELECT * FROM learning_notes "
                    "WHERE note_id=? AND revision=? AND status='active'",
                    (note_id, revision),
                ).fetchone()
                if row is None:
                    raise RevisionConflict("an active note changed during the scan; run it again")
                rows.append(row)
            collateral = self._exclude_notes(rows, restrict_to_notes=set(revisions)) if rows else []
            unprotected = [
                row["note_id"]
                for row in collateral
                if not self.conn.execute(
                    "SELECT 1 FROM learning_notes WHERE note_id=? AND status='active'",
                    (row["note_id"],),
                ).fetchone()
            ]
            if unprotected:
                raise LearningError("could not protect active notes: " + ", ".join(unprotected))
            return before, self.conn.execute(count).fetchone()[0], collateral

    def preview_active_note_exclusion(self, note_ids: set[str]) -> list[sqlite3.Row]:
        """List the other active notes that share the sources of this set."""
        _, collateral = self._source_revocation_plan(self._note_source_ids(note_ids), note_ids)
        return collateral

    def _note_source_ids(self, note_ids: Iterable[str]) -> set[str]:
        return {
            reference[0]
            for note_id in note_ids
            for reference in self.conn.execute(
                "SELECT DISTINCT source_id FROM learning_evidence WHERE note_id=?", (note_id,)
            )
        }

    def _exclude_notes(
        self, rows: list[sqlite3.Row], *, restrict_to_notes: set[str] | None = None
    ) -> list[sqlite3.Row]:
        sources = self._note_source_ids(row["note_id"] for row in rows)
        affected, collateral = self._revoke_sources(
            sources, forget=False, restrict_to_notes=restrict_to_notes
        )
        affected = set(affected)
        for row in rows:
            if row["status"] == "active" and row["note_id"] not in affected:
                self._set_status(row, "excluded")
        return collateral

    def _source_revocation_plan(
        self, source_ids: Iterable[str], restrict_to_notes: set[str] | None
    ) -> tuple[list[str], list[sqlite3.Row]]:
        # Identical source text can be delivered under different transcript IDs.
        # Revoke all copies in the same scope before any queued worker can reuse it.
        expanded = set()
        collateral = {}
        for source_id in source_ids:
            if source_id in expanded:
                continue
            copies = {
                row[0]
                for row in self.conn.execute(
                    "SELECT copy.id FROM learning_sources original JOIN learning_sources copy "
                    "ON copy.project=original.project AND copy.root=original.root "
                    "AND copy.sha256=original.sha256 WHERE original.id=?",
                    (source_id,),
                )
            }
            copies.add(source_id)
            if restrict_to_notes is not None:
                shared = {
                    row["note_id"]: row
                    for copy in copies
                    for row in self.conn.execute(
                        "SELECT DISTINCT n.note_id,n.category,n.statement FROM learning_evidence e "
                        "JOIN learning_notes n USING(note_id) "
                        "WHERE e.source_id=? AND n.status='active'",
                        (copy,),
                    )
                    if row["note_id"] not in restrict_to_notes
                }
                if shared:
                    collateral.update(shared)
                    continue
            expanded.update(copies)
        return sorted(expanded), [collateral[note_id] for note_id in sorted(collateral)]

    def _revoke_sources(
        self, source_ids: Iterable[str], *, forget: bool, restrict_to_notes: set[str] | None = None
    ) -> tuple[list[str], list[sqlite3.Row]]:
        source_ids, collateral = self._source_revocation_plan(source_ids, restrict_to_notes)
        from .learning_consolidation import withdraw

        withdraw(self, source_ids=source_ids, forget=forget)
        affected: set[str] = set()
        jobs: set[str] = set()
        for source_id in source_ids:
            self.conn.execute(
                "UPDATE learning_sources SET status=? WHERE id=?",
                ("forgotten" if forget else "excluded", source_id),
            )
            if forget:
                self.conn.execute(
                    "UPDATE learning_sources SET content='',metadata='{}' WHERE id=?", (source_id,)
                )
            affected.update(
                row[0]
                for row in self.conn.execute(
                    "SELECT DISTINCT note_id FROM learning_evidence WHERE source_id=?", (source_id,)
                )
            )
            jobs.update(
                row[0]
                for row in self.conn.execute(
                    "SELECT job_id FROM learning_job_sources WHERE source_id=?", (source_id,)
                )
            )
            jobs.update(learning_ranges.jobs_with_source(self.conn, source_id))
        from .learning_pages import erase_jobs

        if forget:
            erase_jobs(self.conn, sorted(jobs))
        for job_id in jobs:
            self.conn.execute(
                "UPDATE learning_jobs SET status='cancelled',lease_token=NULL,lease_owner=NULL,"
                "lease_until=NULL,last_error='',progress='{}',updated_at=? WHERE id=?",
                (time.time(), job_id),
            )
            if forget:
                self.conn.execute("DELETE FROM learning_decisions WHERE job_id=?", (job_id,))
        for note_id in affected:
            row = self.conn.execute(
                "SELECT * FROM learning_notes WHERE note_id=?", (note_id,)
            ).fetchone()
            if row["status"] != "forgotten":
                self._set_status(row, "forgotten" if forget else "excluded")
            if forget:
                self._erase_note(note_id)
        self._expire_reservations()
        return sorted(affected), collateral

    def exclude_source(self, source_id: str) -> dict[str, Any]:
        with db.write_tx(self.conn):
            if not self.conn.execute(
                "SELECT 1 FROM learning_sources WHERE id=?", (source_id,)
            ).fetchone():
                raise LearningError("unknown source")
            affected, _ = self._revoke_sources([source_id], forget=False)
        return {"source_id": source_id, "excluded_notes": affected}

    def _erase_note(self, note_id: str) -> None:
        from .learning_consolidation import withdraw

        withdraw(self, note_ids=[note_id], forget=True)
        self.conn.execute("DELETE FROM learning_evidence WHERE note_id=?", (note_id,))
        self.conn.execute("DELETE FROM learning_revisions WHERE note_id=?", (note_id,))
        self.conn.execute("DELETE FROM learning_decisions WHERE note_id=?", (note_id,))
        self.conn.execute(
            "UPDATE learning_notes SET title='',statement='',logical_key=?,file_hash='' "
            "WHERE note_id=?",
            ("forgotten:" + note_id, note_id),
        )
        # Erase the existing search row, vectors and feedback via the FK cascade.
        self.conn.execute(
            "DELETE FROM memories WHERE (project,root,path) IN "
            "(SELECT project,root,path FROM learning_notes WHERE note_id=?)",
            (note_id,),
        )

    def forget(self, note_id: str) -> dict[str, Any]:
        """Erase note text, history and source-derived notes; retain eligibility tombstones.

        This removes logical records, not bytes from historical database backups.
        The caller projects the removal before reporting filesystem completion.
        """
        with db.write_tx(self.conn):
            row = self.conn.execute(
                "SELECT * FROM learning_notes WHERE note_id=?", (note_id,)
            ).fetchone()
            if not row:
                raise LearningError("unknown note")
            sources = [
                r[0]
                for r in self.conn.execute(
                    "SELECT DISTINCT source_id FROM learning_evidence WHERE note_id=?", (note_id,)
                )
            ]
            affected, _ = self._revoke_sources(sources, forget=True)
            if note_id not in affected:
                if row["status"] != "forgotten":
                    self._set_status(row, "forgotten")
                self._erase_note(note_id)
                affected.append(note_id)
        return {"note_id": note_id, "forgotten_notes": sorted(affected), "projection_pending": True}

    @staticmethod
    def render_note(note: dict[str, Any]) -> str:
        category = {
            "preference": "user",
            "workflow": "feedback",
            "decision": "project",
            "fact": "project",
            "fix": "reference",
            "proven_fix": "reference",
        }[note["category"]]
        lines = [
            "---",
            "name: " + canonical_json(note["title"]),
            "description: "
            + _plain_line(
                "Learned " + note["category"].replace("_", " ") + " - " + note["statement"]
            ),
            "type: " + category,
            "noblivion_id: " + note["note_id"],
            "revision: " + str(note["revision"]),
            "status: " + note["status"],
            "scope: " + note["scope"],
            "rule: " + _plain_line(_first_sentence(note["statement"]), RULE_MAX_CHARS),
            "---",
            "",
            note["statement"],
            "",
        ]
        parts = [
            label + ": " + " ".join(note[key].split())
            for label, key in (("When", "when"), ("Why", "why"))
            if note.get(key)
        ]
        if parts:
            lines += [*parts, ""]
        lines.append("Observed: " + note["observed_at"])
        if note.get("effective_at"):
            lines.append("Effective: " + note["effective_at"])
        lines += ["", "Evidence:"]
        for ref in sorted(note["evidence"], key=lambda r: (r["source_id"], r["start"], r["end"])):
            lines.append(
                f"- source {ref['source_id']} sha256:{ref['source_hash']} "
                f"characters {ref['start']}:{ref['end']}"
            )
        return "\n".join(lines) + "\n"

    def _refresh_format(self, project: str, root: str) -> None:
        """Queue a rewrite of an active note whose file text changed with the format.

        The database row is the authority and the file is a projection, so the
        stored hash follows the current rendering. Revision and evidence stay.
        """
        stale = []
        for row in self.conn.execute(
            "SELECT * FROM learning_notes WHERE project=? AND root=? AND status='active'",
            (project, root),
        ).fetchall():
            digest = text_hash(self.render_note(self._note(row)))
            if digest != row["file_hash"]:
                stale.append((row["note_id"], digest))
        if not stale:
            return
        with db.write_tx(self.conn):
            for note_id, digest in stale:
                row = self.conn.execute(
                    "SELECT revision,status FROM learning_notes WHERE note_id=?", (note_id,)
                ).fetchone()
                if row is None or row["status"] != "active":
                    continue
                self.conn.execute(
                    "UPDATE learning_notes SET file_hash=? WHERE note_id=?", (digest, note_id)
                )
                self._queue(note_id, row["revision"], "write")

    def project_pending(self, project: str, root: str, notes_dir: Path | str) -> dict[str, int]:
        """Project only managed UUID paths; each file and outbox acknowledgement is retryable."""
        folder = Path(notes_dir)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if folder.is_symlink():
            raise LearningError("projection folder must not be a symlink")
        self._refresh_format(project, root)
        counts = {"written": 0, "removed": 0, "failed": 0, "pending": 0}
        ids = [
            row[0]
            for row in self.conn.execute(
                "SELECT o.note_id FROM learning_outbox o JOIN learning_notes n USING(note_id) "
                "WHERE n.project=? AND n.root=? AND o.status='pending' ORDER BY o.updated_at",
                (project, root),
            )
        ]
        for note_id in ids:
            try:
                # The lock prevents correction/exclusion racing a stale file write.
                with db.write_tx(self.conn):
                    row = self.conn.execute(
                        "SELECT n.*,o.operation,o.status outbox_status FROM learning_notes n "
                        "JOIN learning_outbox o USING(note_id) WHERE n.note_id=?",
                        (note_id,),
                    ).fetchone()
                    if not row or row["outbox_status"] != "pending":
                        continue
                    path = folder / row["path"]
                    if path.name != "learned-" + str(uuid.UUID(note_id)) + ".md":
                        raise LearningError("invalid managed note path")
                    if row["operation"] == "remove":
                        path.unlink(missing_ok=True)
                        counts["removed"] += 1
                    else:
                        content = self.render_note(self._note(row))
                        if text_hash(content) != row["file_hash"] or row["status"] != "active":
                            raise LearningError("projection revision mismatch")
                        fd, temporary = tempfile.mkstemp(prefix=".learning-", dir=folder)
                        try:
                            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                                stream.write(content)
                                stream.flush()
                                os.fsync(stream.fileno())
                            os.replace(temporary, path)
                        finally:
                            Path(temporary).unlink(missing_ok=True)
                        counts["written"] += 1
                    directory_fd = os.open(folder, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                    self.conn.execute(
                        "UPDATE learning_outbox SET status='written',attempts=attempts+1,"
                        "last_error='',updated_at=? WHERE note_id=?",
                        (time.time(), note_id),
                    )
            except (OSError, LearningError):
                counts["failed"] += 1
                with db.write_tx(self.conn):
                    self.conn.execute(
                        "UPDATE learning_outbox SET attempts=attempts+1,"
                        "last_error='projection failed',"
                        "updated_at=? WHERE note_id=?",
                        (time.time(), note_id),
                    )
        counts["pending"] = self.conn.execute(
            "SELECT count(*) FROM learning_outbox o JOIN learning_notes n USING(note_id) "
            "WHERE n.project=? AND n.root=? AND o.status!='indexed'",
            (project, root),
        ).fetchone()[0]
        return counts

    def acknowledge_index(self, project: str, root: str) -> int:
        """A saved file is not recall-ready until the matching live index row exists."""
        with db.write_tx(self.conn):
            return self.conn.execute(
                "UPDATE learning_outbox SET status='indexed',updated_at=? WHERE status='written' "
                "AND note_id IN (SELECT n.note_id FROM learning_notes n WHERE n.project=? "
                "AND n.root=? "
                "AND ((n.status='active' AND EXISTS (SELECT 1 FROM memories m WHERE "
                "m.project=n.project "
                "AND m.root=n.root AND m.path=n.path AND m.hash=n.file_hash AND "
                "m.archived_at IS NULL "
                "AND m.deleted_at IS NULL)) OR (n.status!='active' AND NOT EXISTS "
                "(SELECT 1 FROM memories m WHERE m.project=n.project AND m.root=n.root "
                "AND m.path=n.path "
                "AND m.archived_at IS NULL AND m.deleted_at IS NULL))))",
                (time.time(), project, root),
            ).rowcount

    def summary(
        self, project: str, root: str, *, session_id: str = "", limit_chars: int = 6000
    ) -> str:
        if not self.read_allowed(project, root, session_id):
            return ""
        if not 0 <= limit_chars <= 64000:
            raise LearningError("invalid summary size")
        lines: list[str] = []
        # NOBLIVION-272: rank before the cut, so a low note id does not win a place.
        # A stored status line or raw output is skipped; the row stays in the store.
        notes = [
            note
            for note in self.semantic_notes(project, root, session_id=session_id)
            if not is_noise_note(note)
        ]
        notes.sort(
            key=lambda note: (
                _SUMMARY_RANK.get(note["category"], len(_SUMMARY_RANK)),
                -float(note.get("updated_at") or 0),
                note["note_id"],
            )
        )
        for note in notes:
            if not self.read_allowed(project, note["root"], session_id):
                continue
            line = f"- {note['statement']} [memory:{note['note_id']} revision:{note['revision']}]"
            if len("\n".join([*lines, line])) <= limit_chars:
                lines.append(line)
        return "\n".join(lines)

    def context_items(self, project: str, root: str, session_id: str = "") -> int:
        """Count the accepted notes and active claims that a prompt context can draw on."""
        if not self.read_allowed(project, root, session_id):
            return 0
        notes = sum(
            1
            for note in self.semantic_notes(project, root, session_id=session_id)
            if self.read_allowed(project, note["root"], session_id) and not is_noise_note(note)
        )
        claims = self.conn.execute(
            "SELECT count(*) FROM learning_claims WHERE project=? AND status='active' "
            "AND (root=? OR scope='general')",
            (project, root),
        ).fetchone()[0]
        return notes + claims

    def _hold_reason(self, row: sqlite3.Row, now: float) -> tuple[str, float, bool]:
        """Say why a pending job waits, and since when. Text here is never provider output."""
        held = self.conn.execute(
            "SELECT session_id,use_memory,contribute,paused,updated_at FROM learning_controls "
            "WHERE project=? AND root=? AND session_id IN ('',?) "
            "AND (paused=1 OR contribute=0) ORDER BY updated_at DESC",
            (row["project"], row["root"], row["session_id"]),
        ).fetchone()
        if held is not None:
            level = "session" if held["session_id"] else "scope"
            what = "paused" if held["paused"] == 1 else "contribution off"
            return level + " " + what, max(held["updated_at"], row["created_at"]), True
        error = str(row["last_error"] or "")
        if error in {"budget unavailable", "BudgetExceeded"}:
            return "budget", row["updated_at"], False
        if error == "ConcurrencyExceeded":
            return "waiting for a call slot", row["updated_at"], False
        if error == "StepAside":
            return "stepping aside for other model clients", row["updated_at"], False
        if error == "DatabaseLocked":
            return "the database was locked", row["updated_at"], False
        if error == "ScopeNotEnabled":
            return "scope not enabled", row["updated_at"], False
        if error.startswith("Context"):
            return "context dependency", row["updated_at"], False
        if error == "Provider:length":
            return "provider output limit; identical call held", row["updated_at"], False
        if error:
            return "provider error: " + error[:120], row["updated_at"], False
        if row["next_attempt"] > now:
            return "waiting for retry time", row["updated_at"], False
        return "waiting for a worker", row["created_at"], False

    def prune(
        self,
        *,
        pending_days: float = learning_ranges.DEFAULT_PENDING_DAYS,
        retention_days: float = learning_ranges.DEFAULT_RETENTION_DAYS,
        dry_run: bool = False,
    ) -> dict[str, int]:
        """Cancel stale pending jobs and drop dead links and unused old sources."""
        for value in (pending_days, retention_days):
            if type(value) not in (int, float) or not 0 < value <= 3650:
                raise LearningError("invalid retention days")
        with db.write_tx(self.conn):
            self.conn.execute("SAVEPOINT prune")
            counts = learning_ranges.prune(
                self.conn, pending_days=pending_days, retention_days=retention_days
            )
            if dry_run:
                # The counts are read; undo the changes.
                self.conn.execute("ROLLBACK TO prune")
            self.conn.execute("RELEASE prune")
        return counts

    def pending_jobs(
        self,
        project: str | None = None,
        root: str | None = None,
        *,
        stale_days: float = 7,
        limit: int = 100,
    ) -> dict[str, Any]:
        """List jobs that wait, with the reason and the age. Nothing is changed or dropped."""
        where, params = "WHERE status='pending'", []
        if project is not None:
            where += " AND project=?"
            params.append(project)
        if root is not None:
            where += " AND root=?"
            params.append(root)
        now = time.time()
        rows = self.conn.execute(
            "SELECT * FROM learning_jobs " + where + " ORDER BY created_at,id", params
        ).fetchall()
        jobs, stale = [], 0
        for row in rows:
            reason, since, held = self._hold_reason(row, now)
            is_stale = held and (now - since) > stale_days * 86400
            stale += is_stale
            jobs.append(
                {
                    "job_id": row["id"],
                    "kind": row["kind"],
                    "project": row["project"],
                    "root": row["root"],
                    "session_id": row["session_id"],
                    "reason": reason,
                    "age_days": round((now - row["created_at"]) / 86400, 2),
                    "held_days": round((now - since) / 86400, 2),
                    "attempts": row["attempts"],
                    "stale": is_stale,
                }
            )
        return {"total": len(jobs), "stale": stale, "jobs": jobs[:limit]}

    def diagnostics(self, project=None, root=None):
        """Safe failure counts and measured usage, separate from reserved budgets."""
        where, params = [], []
        for name, value in (("project", project), ("root", root)):
            if value is not None:
                where.append(name + "=?")
                params.append(value)
        clause = " WHERE " + " AND ".join(where) if where else ""
        reasons, context = {}, {}
        # Text-free classes of dropped and rejected candidates (NOBLIVION-237).
        mismatches = {"dropped": {}, "rejected": {}}
        actual = {
            "calls": 0,
            "seconds": 0.0,
            "tokens": 0,
            **dict.fromkeys(OUTPUT_METRICS, 0),
            "reasons": {},
        }
        outcomes = {"committed": 0, "deferred": 0, "failed": 0}
        # Windows whose whole model reply was rejected; the job went on (NOBLIVION-244).
        rejected_windows = 0
        # Windows that stopped on a continuation with every candidate dropped;
        # the job went on (NOBLIVION-247).
        exhausted_windows = 0
        # Done jobs whose every model call proposed nothing, per contract and
        # model (NOBLIVION-271).
        zero_proposal_jobs: dict[str, int] = {}
        # Candidates not stored because a check could not validate them, and the
        # semantic re-asks spent (NOBLIVION-240). Counts and classes only.
        rejected_candidates: dict[str, int] = {}
        semantic_reasks = 0
        # Semantic stages that met a changed note set, and the comparisons they
        # kept instead of asking again (NOBLIVION-250).
        semantic_restarts = 0
        semantic_reused = 0
        for row in self.conn.execute(
            "SELECT id,status,last_error,progress FROM learning_jobs" + clause, params
        ):
            error = str(row["last_error"] or "")
            if error:
                code = error.split(": ", 1)[0]
                if code.startswith("ValidationError"):
                    code = "Validation:schema"
                reasons[code] = reasons.get(code, 0) + 1
            if row["status"] == "exhausted":
                outcomes["failed"] += 1
            elif row["status"] == "pending" and error:
                outcomes["deferred"] += 1
            progress = json.loads(row["progress"])
            rejected_windows += len(progress.get("rejected_windows", []))
            exhausted_windows += len(progress.get("exhausted_windows", []))
            flag = progress.get("zero_proposals")
            if row["status"] == "done" and isinstance(flag, dict):
                label = f"contract {flag.get('contract')} / {flag.get('model') or 'unknown'}"
                zero_proposal_jobs[label] = zero_proposal_jobs.get(label, 0) + 1
            semantic_restarts += progress.get("semantic_restarts", 0)
            semantic_reused += progress.get("semantic_reused", 0)
            semantic = progress.get("semantic") or {}
            for label, count in (
                ("semantic comparison not validated", len(semantic.get("rejected", []))),
                ("inconsistent window decisions", progress.get("inconsistent_decisions", 0)),
            ):
                if count:
                    rejected_candidates[label] = rejected_candidates.get(label, 0) + count
            # Contract 1 counts per task, contract 2 per batch (NOBLIVION-241).
            for key in ("reasks", "batch_reasks"):
                semantic_reasks += sum(
                    item.get("failures", 0) for item in (semantic.get(key) or {}).values()
                )
            metrics = progress.get("provider_metrics", {})
            for key in ("calls", "seconds", "tokens", *OUTPUT_METRICS):
                actual[key] += metrics.get(key, 0)
            for reason, count in metrics.get("reasons", {}).items():
                actual["reasons"][reason] = actual["reasons"].get(reason, 0) + count
            for item in progress.get("context_exclusions", []) + progress.get(
                "semantic_exclusions", []
            ):
                reason = item["reason"]
                context[reason] = context.get(reason, 0) + 1
            for record in progress.get("candidate_mismatches", []):
                counts = mismatches.setdefault(str(record.get("outcome")), {})
                classes = record.get("classes") or []
                for item in classes:
                    label = item["class"] + (f" ({item['detail']})" if item.get("detail") else "")
                    counts[label] = counts.get(label, 0) + item.get("count", 1)
                if not classes and record.get("error"):
                    counts[record["error"]] = counts.get(record["error"], 0) + 1
        outcomes["committed"] = self.conn.execute(
            "SELECT count(*) FROM learning_decisions WHERE action IN ('add','update','supersede') "
            "AND job_id IN (SELECT id FROM learning_jobs" + clause + ")",
            params,
        ).fetchone()[0]
        outcomes["deferred_claims"] = self.conn.execute(
            "SELECT count(*) FROM learning_decisions WHERE action='conflict' "
            "AND json_extract(detail,'$.decision.reason')='ContextEvidenceDeferred' "
            "AND job_id IN (SELECT id FROM learning_jobs" + clause + ")",
            params,
        ).fetchone()[0]
        # NOBLIVION-261: means over the calls that reported the count.
        for key, calls in (
            ("completion_tokens", "output_calls"),
            ("reasoning_tokens", "reasoning_calls"),
        ):
            actual[key + "_per_call"] = (
                round(actual[key] / actual[calls], 1) if actual[calls] else None
            )
        return {
            "failure_reasons": reasons,
            "context_rejections": context,
            "candidate_mismatches": mismatches,
            "rejected_windows": rejected_windows,
            "exhausted_windows": exhausted_windows,
            "zero_proposal_jobs": zero_proposal_jobs,
            "rejected_candidates": rejected_candidates,
            "semantic_reasks": semantic_reasks,
            "semantic_restarts": semantic_restarts,
            "semantic_reused": semantic_reused,
            "provider_actual": actual,
            "outcomes": outcomes,
        }

    def _provider_status(self) -> dict[str, Any]:
        """Jobs that wait because the provider was down (NOBLIVION-253).

        A job keeps Provider:unavailable as its last error until a later run
        ends it another way, so these jobs show an outage that is not over.
        The provider is one endpoint for the whole store, so this block counts
        the jobs of every scope and ignores the scope filter of status().
        ``since`` is the earliest time an outage began for a waiting job
        (progress.unavailable_since), not the time of its last update.
        """
        row = self.conn.execute(
            "SELECT count(*) n,"
            "min(coalesce(json_extract(progress,'$.unavailable_since'),updated_at)) first,"
            "max(updated_at) last FROM learning_jobs "
            "WHERE status IN ('pending','leased') AND last_error='Provider:unavailable'"
        ).fetchone()
        if not row["n"]:
            return {"state": "ok"}

        def iso(value: float) -> str:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))

        return {
            "state": "unreachable",
            "waiting_jobs": row["n"],
            "since": iso(row["first"]),
            "last_failure": iso(row["last"]),
        }

    def status(self, project: str | None = None, root: str | None = None) -> dict[str, Any]:
        where, params = "", []
        if project is not None:
            where, params = " WHERE project=?", [project]
        if root is not None:
            where += " AND root=?" if where else " WHERE root=?"
            params.append(root)
        from .learning_consolidation import derivative_status
        from .learning_pages import coverage

        return {
            **self.diagnostics(project, root),
            "provider": self._provider_status(),
            "consolidation": derivative_status(self, project, root),
            "coverage": coverage(self.conn),
            "conflicts": self._conflict_status(project, root),
            "jobs": {
                r[0]: r[1]
                for r in self.conn.execute(
                    "SELECT status,count(*) FROM learning_jobs" + where + " GROUP BY status", params
                )
            },
            "pending": self.pending_jobs(project, root),
            "notes": {
                r[0]: r[1]
                for r in self.conn.execute(
                    "SELECT status,count(*) FROM learning_notes" + where + " GROUP BY status",
                    params,
                )
            },
            "outbox": {
                r[0]: r[1]
                for r in self.conn.execute(
                    "SELECT status,count(*) FROM learning_outbox WHERE note_id IN "
                    "(SELECT note_id FROM learning_notes" + where + ") GROUP BY status",
                    params,
                )
            },
            "revisions": self.conn.execute(
                "SELECT count(*) FROM learning_revisions WHERE note_id IN "
                "(SELECT note_id FROM learning_notes" + where + ")",
                params,
            ).fetchone()[0],
            "budget": dict(
                self.conn.execute(
                    "SELECT count(*) calls,coalesce(sum(tokens),0) tokens,"
                    "coalesce(sum(seconds),0) seconds,coalesce(sum(cost),0) cost FROM "
                    "learning_budget "
                    "WHERE created_at>=?",
                    (time.time() - 86400,),
                ).fetchone()
            ),
            "exhausted": [
                dict(r)
                for r in self.conn.execute(
                    "SELECT id,attempts,last_error FROM learning_jobs"
                    + where
                    + (" AND" if where else " WHERE")
                    + " status='exhausted' ORDER BY updated_at",
                    params,
                )
            ],
        }
