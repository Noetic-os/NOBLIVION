# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only nightly learning counts and morning reports (NOBLIVION-294)."""

from __future__ import annotations

import json
import logging
import re
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from noblivion import db
from noblivion.learning import LearningLedger
from noblivion.learning_consolidation import ConsolidationSettings
from noblivion.learning_schedule import closed_window, schedule_options

log = logging.getLogger("noblivion.learning")

_REPORT = re.compile(r"night-[0-9]{4}-[0-9]{2}-[0-9]{2}\.(json|md)\Z")


def night_report(conn, start: float, end: float, scopes: set[tuple], miner: str = "new") -> dict:
    """Count retained ledger records for [start, end), without reading note/source text.

    ``miner`` is the configured miner. It names a night in which no session was read.
    """
    ledger = LearningLedger(conn)
    decisions = dict(
        conn.execute(
            "SELECT action,count(*) FROM learning_decisions WHERE created_at>=? "
            "AND created_at<? GROUP BY action",
            (start, end),
        )
    )
    model = {kind: {"calls": 0, "seconds": 0.0} for kind in ("reading", "merging")}
    sessions, merge_ran = set(), False
    for row in conn.execute(
        "SELECT j.kind,j.project,j.root,j.session_id,b.seconds,b.status,b.created_at,"
        "b.updated_at FROM learning_budget b JOIN learning_jobs j ON j.id=b.job_id "
        "WHERE b.created_at>=? AND b.created_at<?",
        (start, end),
    ):
        kind = "merging" if row["kind"] == "consolidate" else "reading"
        stopped = end if row["status"] == "reserved" else min(end, row["updated_at"])
        model[kind]["calls"] += 1
        # Only a settled call has an answer; an outage leaves uncertain calls.
        merge_ran |= kind == "merging" and row["status"] == "settled"
        model[kind]["seconds"] += max(0, min(row["seconds"], stopped - row["created_at"]))
        if row["kind"] == "extract":
            sessions.add((row["project"], row["root"], row["session_id"]))
    for counts in model.values():
        counts["seconds"] = round(counts["seconds"], 3)
    # NOBLIVION-296: each job that the new miner touched names the miner it ran with.
    marks = [
        json.loads(row[0] or "{}")
        for row in conn.execute(
            "SELECT json_extract(progress,'$.miner') FROM learning_jobs WHERE kind='extract' "
            "AND id IN (SELECT job_id FROM learning_budget WHERE created_at>=? AND created_at<?)",
            (start, end),
        )
    ]
    miners = {mark.get("name", "old") for mark in marks} or {miner}
    missing = {mark["missing"] for mark in marks if "missing" in mark}
    dropped = conn.execute(
        "SELECT coalesce(sum(json_extract(progress,'$.miner.dropped')),0) FROM learning_jobs "
        "WHERE kind='extract' AND status='done' AND updated_at>=? AND updated_at<?",
        (start, end),
    ).fetchone()[0]
    finished, failed, waiting, had_work = Counter(), Counter(), Counter(), 0
    merges, waiting_reasons = {}, Counter()
    reading_work = merge_work = merge_failed = False
    for row in conn.execute(
        "SELECT id,project,root,session_id,kind,status,last_error,updated_at,"
        "json_extract(progress,'$.slices_done') slices_done FROM learning_jobs "
        "WHERE created_at<? AND (status IN ('pending','leased') OR updated_at>=?)",
        (end, start),
    ):
        status, kind = row["status"], row["kind"]
        in_scope = (row["project"], row["root"]) in scopes
        controls = ledger.job_controls(row)
        enabled = in_scope and controls["contribute"] and not controls["paused"]
        if enabled:
            had_work += 1
            if kind == "consolidate":
                merge_work |= status != "cancelled"
                merge_failed |= status == "exhausted" and row["updated_at"] < end
            else:
                reading_work |= status != "cancelled"
            if status in {"pending", "leased"}:
                waiting[kind] += 1
        if start <= row["updated_at"] < end:
            if status == "done":
                finished[kind] += 1
                if kind == "extract":
                    sessions.add((row["project"], row["root"], row["session_id"]))
            elif status == "exhausted":
                failed[row["last_error"] or "Unknown failure"] += 1
            elif enabled and status in {"pending", "leased"} and row["last_error"]:
                waiting_reasons[row["last_error"]] += 1
        if kind == "consolidate" and status != "cancelled":
            folder = merges.setdefault(
                (row["project"], row["root"]),
                {"folder": row["root"], "slices_done": 0, "finished": False},
            )
            folder["slices_done"] += row["slices_done"] or 0
            folder["finished"] |= status == "done" and row["updated_at"] < end

    saved = decisions.get("add", 0)
    updated = decisions.get("update", 0) + decisions.get("supersede", 0)
    strengthened = decisions.get("strengthen", 0)
    # A merge saves no lesson. A night with only merges fails when a merge
    # failed or when no merge got an answer.
    merge_ran = merge_ran or bool(finished["consolidate"])
    alert = not (saved or updated or strengthened) and (
        reading_work or (merge_work and (merge_failed or not merge_ran))
    )
    reason = ""
    if alert:
        if failed and not (finished and reading_work):
            reason = "Jobs failed. Top reasons: " + ", ".join(
                f"{error} ({count})" for error, count in failed.most_common(3)
            )
        elif not any(counts["calls"] for counts in model.values()):
            reason = "No model calls. The machine may be busy or the model server may be down."
        elif finished:
            reason = "Jobs finished but gave no new or updated lesson."
        elif waiting_reasons:
            reason = "Work is still waiting. Top reasons: " + ", ".join(
                f"{error} ({count})" for error, count in waiting_reasons.most_common(3)
            )
        else:
            reason = "Work is still waiting. No job finished with a lesson."
    settings = ConsolidationSettings()
    # Each split tree has at most 2n-1 proposal units, each with at most
    # max_claims support and equivalence calls. One format retry per call.
    max_calls = 2 * (2 * settings.max_notes - 1) * (1 + 2 * settings.max_claims)
    return {
        "start": start,
        "end": end,
        "date": datetime.fromtimestamp(end).date().isoformat(),
        "miner": " and ".join(sorted(miners)),
        "miner_fallback": (
            f"The model server has no {' and no '.join(sorted(missing))}, so the old miner ran."
            if missing
            else ""
        ),
        "sessions_read": len(sessions),
        "lessons_saved": saved,
        "lessons_strengthened": strengthened,
        "lessons_updated": updated,
        "lessons_dropped": dropped,
        "conflicts": decisions.get("conflict", 0),
        "rejected": decisions.get("reject", 0),
        "jobs_finished": dict(finished),
        "jobs_failed": dict(failed),
        "model": model,
        "merge_progress": [merges[key] for key in sorted(merges)],
        "slice_max_model_calls": max_calls,
        "slice_change": "A changed note restarts the current slice. Completed slices are kept.",
        "work_waited": had_work,
        "work_waiting": dict(waiting),
        "waiting_reasons": dict(waiting_reasons),
        "alert": alert,
        "reason": reason,
    }


def markdown(report: dict) -> str:
    """Short text form of the same counts (NOBLIVION-294)."""
    lines = [f"# Learning night {report['date']}", ""]
    if report["alert"]:
        lines += ["**Alert:** " + report["reason"], ""]
    # A saved report of an older version has no miner fields.
    if report.get("miner_fallback"):
        lines += [report["miner_fallback"], ""]
    lines += [
        f"Miner: {report.get('miner', 'old')}",
        f"Sessions read: {report['sessions_read']}",
        f"Lessons saved: {report['lessons_saved']}, "
        f"strengthened: {report.get('lessons_strengthened', 0)}, "
        f"updated: {report['lessons_updated']}, "
        f"dropped by the checks: {report.get('lessons_dropped', 0)}",
        f"Conflicts: {report['conflicts']}, rejected: {report['rejected']}",
        f"Jobs that waited: {report['work_waited']}",
    ]
    for key in ("jobs_finished", "jobs_failed", "work_waiting", "waiting_reasons"):
        counts = ", ".join(f"{name}: {count}" for name, count in report[key].items())
        lines.append(f"{key.replace('_', ' ').capitalize()}: {counts or '0'}")
    for kind, counts in report["model"].items():
        lines.append(f"{kind.capitalize()}: {counts['calls']} calls, {counts['seconds']} seconds")
    for folder in report["merge_progress"]:
        state = "finished" if folder["finished"] else "not finished"
        lines.append(f"- {folder['folder']}: {folder['slices_done']} slices done, {state}")
    lines += [
        "",
        f"At most {report['slice_max_model_calls']} model calls per slice pass, "
        "including format retries.",
        report["slice_change"],
    ]
    return "\n".join(lines) + "\n"


def report_path(data_dir: Path, morning: str) -> Path:
    return data_dir / "reports" / f"night-{morning}.json"


def latest_report_path(data_dir: Path) -> Path | None:
    """Find the newest saved JSON report (NOBLIVION-294)."""
    return max(
        (
            p
            for p in (data_dir / "reports").glob("night-*.json")
            if _REPORT.fullmatch(p.name) and p.is_file()
        ),
        default=None,
    )


def _atomic_text(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_report(conn, data_dir: Path, settings: dict, now: datetime) -> None:
    """Write the latest closed night once, before pruning or starting workers."""
    if not settings["enabled"]:
        return
    options = schedule_options(settings)
    if options is None:
        return
    start, end = closed_window(options, now)
    path = report_path(data_dir, datetime.fromtimestamp(end).date().isoformat())
    text_path = path.with_suffix(".md")
    if path.is_file():
        if text_path.is_file():
            return
        report = json.loads(path.read_text(encoding="utf-8"))
    else:
        scopes = {(s["project"], s["root"]) for s in settings["scopes"]}
        with db.read_tx(conn):
            report = night_report(conn, start, end, scopes, settings.get("miner", "new"))
        path.parent.mkdir(mode=0o700, exist_ok=True)
        _atomic_text(path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        if report["alert"]:
            log.warning("Learning night %s: %s", report["date"], report["reason"])
    _atomic_text(text_path, markdown(report))
    files = [p for p in path.parent.iterdir() if _REPORT.fullmatch(p.name) and p.is_file()]
    keep = sorted({p.stem for p in files}, reverse=True)[:60]
    for old in files:
        if old.stem not in keep:
            old.unlink()


def recent_alert(data_dir: Path, now: float | None = None) -> str:
    """Return one short line for a recent alert, or an empty string (NOBLIVION-294)."""
    try:
        path = latest_report_path(data_dir)
        if path is not None:
            report = json.loads(path.read_text(encoding="utf-8"))
            age = (time.time() if now is None else now) - report["end"]
            if report["alert"] and 0 <= age < 86400:
                return f"Learning alert ({report['date']}): no lessons saved or updated overnight."
    except (OSError, ValueError, KeyError, TypeError):
        log.warning("Learning night report could not be read")
    return ""
