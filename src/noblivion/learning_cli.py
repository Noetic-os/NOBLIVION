# SPDX-License-Identifier: AGPL-3.0-or-later
"""Inspect and control the background learner through its transactional service."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from noblivion import config, db
from noblivion.cli_args import join_root
from noblivion.learning import LearningError, LearningLedger


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="noblivion learning")
    parser.add_argument(
        "--database", type=Path, help="existing database (default: installed store)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in (
        "status",
        "list",
        "summary",
        "context",
        "claim",
        "drafts",
        "consolidate",
        "controls",
        "capture-json",
        "inspect",
        "edit",
        "exclude",
        "exclude-injected",
        "forget",
        "exclude-source",
        "retry",
        "prune",
        "batch-report",
        "noise-scan",
        "exclude-noise-facts",
    ):
        if name == "exclude-injected":
            command = commands.add_parser(
                name,
                help="find notes learned from injected Claude Code records",
                description="Preview active notes whose cited user sources came from injected "
                "Claude Code records. Back up the database before applying. Restore the backup "
                "to undo the exclusions.",
            )
            command.add_argument(
                "--claude-projects-dir",
                type=Path,
                default=Path("~/.claude/projects"),
                help="Claude Code transcript directory (default: %(default)s)",
            )
            command.add_argument(
                "--apply", action="store_true", help="apply the proposed exclusions"
            )
            continue
        command = commands.add_parser(name)
        command.add_argument(
            "--project",
            default=None
            if name in {"inspect", "batch-report", "noise-scan", "exclude-noise-facts"}
            else config.DEFAULT_NAMESPACE,
        )
        command.add_argument("--root", default="", help="explicit project root")
        command.add_argument("--session", default="")
        if name == "context":
            command.add_argument("--query", default="")
            command.add_argument("--limit-chars", type=int, default=6000)
            command.add_argument(
                "--include-conflicts",
                action="store_true",
                help="also show open conflicts (proposals that were not admitted)",
            )
        if name == "claim":
            command.add_argument("claim_id")
        if name in {"inspect", "edit", "exclude", "forget"}:
            command.add_argument("note_id")
        if name == "edit":
            command.add_argument("--expected-revision", type=int, required=True)
            command.add_argument("--title")
            command.add_argument("--statement")
            command.add_argument(
                "--evidence-json",
                type=Path,
                help="exact source evidence array for a changed statement",
            )
        if name == "controls":
            for flag in ("use", "contribute", "paused"):
                command.add_argument("--" + flag, choices=("on", "off"))
        if name == "exclude-source":
            command.add_argument("source_id")
        if name == "retry":
            command.add_argument("job_id", nargs="?")
            command.add_argument(
                "--error",
                help="retry every exhausted job of the scope with this exact last error",
            )
            command.add_argument(
                "--omit-withheld",
                action="store_true",
                help="run without existing notes withheld for a secret; "
                "duplicate notes are not merged yet",
            )
        if name == "prune":
            command.add_argument("--pending-days", type=float, default=14.0)
            command.add_argument("--retention-days", type=float, default=14.0)
            command.add_argument(
                "--apply", action="store_true", help="delete; without it only count"
            )
        if name == "exclude-noise-facts":
            command.add_argument(
                "--apply",
                action="store_true",
                help="exclude matching facts and protect active notes with shared sources "
                "(default: preview)",
            )
    undo = commands.add_parser(
        "undo-night",
        help="undo the note changes that the new miner made in one night",
        description="Preview or undo the note changes of the new miner in one night. An added "
        "note is withdrawn; a changed note gets its earlier revision back. A note that changed "
        "later is listed and stays as it is.",
    )
    undo.add_argument(
        "--date",
        type=date.fromisoformat,
        required=True,
        help="the morning on which the night ended (YYYY-MM-DD)",
    )
    undo.add_argument("--apply", action="store_true", help="undo; without it only count")
    for name, description in (
        ("exclude-notes", "Exclude the listed active note revisions and record each reason."),
        (
            "undo-exclude-notes",
            "Restore notes with the same exclusion file. Claims stay withdrawn. "
            "The next merge derives them again.",
        ),
    ):
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument(
            "--file", type=Path, required=True, help="JSON list with note_id, revision and reason"
        )
        command.add_argument("--apply", action="store_true", help="without it, only count")
    night = commands.add_parser("night-report")
    night.add_argument("--date", type=date.fromisoformat)
    night.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(join_root(sys.argv[1:] if argv is None else argv))
    if (
        args.command in {"list", "summary", "context", "drafts", "consolidate", "controls"}
        and not args.root
    ):
        parser.error("--root is required for scoped operations")
    path = args.database or config.data_dir() / config.DB_FILE
    if args.command == "night-report":
        return _night_report(path, args)
    if args.command == "batch-report":
        return _batch_report(path, args)
    if args.command == "noise-scan":
        return _noise_scan(path, args)
    try:
        if (
            args.command
            in {
                "exclude-injected",
                "exclude-noise-facts",
                "exclude-notes",
                "undo-exclude-notes",
                "undo-night",
            }
            and not args.apply
        ):
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
        else:
            conn = db.open_db(path, allow_migrate=False)
        try:
            ledger = LearningLedger(conn)
            if args.command == "undo-night":
                result = _undo_night(ledger, path.parent, args)
            else:
                result = _run(ledger, args)
            if args.command == "status":
                from noblivion.learning_runtime import settings_report

                # learning.json sits beside the database (NOBLIVION-266).
                result["settings"] = settings_report(path.parent)
        finally:
            conn.close()
    except (LearningError, db.SchemaError, sqlite3.Error, OSError, ValueError) as exc:
        # Provider/source text is never echoed from a parser failure.
        diagnostic = (
            str(exc) if isinstance(exc, (LearningError, db.SchemaError)) else type(exc).__name__
        )
        print("noblivion learning: " + diagnostic, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _night_report(path: Path, args: argparse.Namespace) -> int:
    """Print the saved report or build a closed window read-only (NOBLIVION-294)."""
    from noblivion.learning_night import latest_report_path, markdown, night_report, report_path
    from noblivion.learning_runtime import load_settings
    from noblivion.learning_schedule import (
        closed_window,
        local_now,
        morning_window,
        schedule_options,
    )

    try:
        now = local_now()
        morning = args.date
        stored = (
            report_path(path.parent, morning.isoformat())
            if morning
            else latest_report_path(path.parent)
        )
        if stored is not None and stored.is_file():
            result = json.loads(stored.read_text(encoding="utf-8"))
        else:
            settings = load_settings(path.parent)
            options = schedule_options(settings)
            if options is None or not settings["enabled"]:
                raise LearningError("no enabled learning window")
            start, end = (
                morning_window(options, morning) if morning else closed_window(options, now)
            )
            if end > now.timestamp():
                raise LearningError("learning window is not closed")
            scopes = {(s["project"], s["root"]) for s in settings["scopes"]}
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                with db.read_tx(conn):
                    result = night_report(conn, start, end, scopes, settings.get("miner", "new"))
            finally:
                conn.close()
    except (LearningError, sqlite3.Error, OSError, ValueError) as exc:
        print(
            "noblivion learning: "
            + (str(exc) if isinstance(exc, LearningError) else type(exc).__name__),
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(result, ensure_ascii=False, indent=2) if args.json else markdown(result),
        end="\n" if args.json else "",
    )
    return 0


def _undo_night(ledger: LearningLedger, data_dir: Path, args: argparse.Namespace) -> dict:
    """The night runs from its window start to the next one: a job whose last call runs
    at the window end saves its lessons a little later (NOBLIVION-296)."""
    from noblivion.learning_runtime import load_settings
    from noblivion.learning_schedule import local_now, morning_window, schedule_options
    from noblivion.learning_undo import undo_night

    options = schedule_options(load_settings(data_dir))
    if options is None:
        raise LearningError("no learning window")
    start, end = morning_window(options, args.date)
    if end > local_now().timestamp():
        raise LearningError("learning window is not closed")
    until, _ = morning_window(options, args.date + timedelta(days=1))
    return {
        "dry_run": not args.apply,
        "from": datetime.fromtimestamp(start).isoformat(),
        "until": datetime.fromtimestamp(until).isoformat(),
        **undo_night(ledger, start, until, apply=args.apply),
        "message": "The new miner does not read the text of this night again.",
    }


def _batch_report(path: Path, args: argparse.Namespace) -> int:
    """Open the store read-only (no migration, no write) and print the batch report."""
    from noblivion.learning_batch_report import batch_report

    try:
        if not Path(path).is_file():
            raise OSError("database missing")
        conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            result = batch_report(conn, args.project, args.root or None)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        print("noblivion learning: " + type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _noise_scan(path: Path, args: argparse.Namespace) -> int:
    """Count the active notes the admission check would refuse. Read-only, no migration.

    It covers every active note in the store unless --project or --root narrows it.
    It prints note ids and counts, never a statement.
    """
    from noblivion.learning_extract import is_noise_note

    try:
        if not Path(path).is_file():
            raise OSError("database missing")
        conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            query = "SELECT note_id,category,statement FROM learning_notes WHERE status='active'"
            params: list[str] = []
            if args.project is not None:
                query += " AND project=?"
                params.append(args.project)
            if args.root:
                query += " AND root=?"
                params.append(args.root)
            rows = conn.execute(query + " ORDER BY note_id", params).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        print("noblivion learning: " + type(exc).__name__, file=sys.stderr)
        return 1
    noise = [row["note_id"] for row in rows if is_noise_note(dict(row))]
    print(
        json.dumps(
            {"active_notes": len(rows), "noise_notes": len(noise), "note_ids": noise},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _claude_user_text(record: object) -> str:
    if not isinstance(record, dict) or record.get("type") != "user":
        return ""
    message = record.get("message", record)
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
    return ""


def _transcript_matches(
    projects: Path, prefixes: dict[str, set[str]]
) -> dict[str, tuple[set[str], set[str]]]:
    """Return injected and real user matches for each fully readable session."""
    if not prefixes or not projects.exists():
        return {}

    def walk_error(exc: OSError) -> None:
        raise exc

    paths: dict[str, list[Path]] = defaultdict(list)
    for folder, _, names in os.walk(projects, onerror=walk_error):
        for name in names:
            if name.endswith(".jsonl") and name[:-6] in prefixes:
                paths[name[:-6]].append(Path(folder) / name)

    matches = {}
    for session, copies in paths.items():
        injected: set[str] = set()
        real: set[str] = set()
        try:
            for path in copies:
                with path.open(encoding="utf-8") as transcript:
                    for line in transcript:
                        if not line.strip():
                            continue
                        record = json.loads(line)
                        text = _claude_user_text(record)
                        if text:
                            found = injected if record.get("isMeta") is True else real
                            found.update(
                                prefix for prefix in prefixes[session] - found if prefix in text
                            )
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        matches[session] = injected, real
    return matches


def _exclude_injected(ledger: LearningLedger, projects: Path, apply: bool) -> dict:
    notes = {}
    citations: dict[str, set[tuple[str, str, str, str]]] = defaultdict(set)
    for row in ledger.conn.execute(
        "SELECT n.note_id,n.title,n.revision,s.source_client,s.role,s.session_id,s.content "
        "FROM learning_notes n LEFT JOIN learning_evidence e USING(note_id) "
        "LEFT JOIN learning_sources s ON s.id=e.source_id "
        "WHERE n.status='active' ORDER BY n.note_id"
    ):
        note_id = row["note_id"]
        notes[note_id] = (row["title"], row["revision"])
        if row["role"] is not None:
            citations[note_id].add(
                (row["source_client"], row["role"], row["session_id"], row["content"][:300])
            )

    candidates = {
        note_id: sources
        for note_id, sources in citations.items()
        if any(client == "claude" and role == "user" for client, role, _, _ in sources)
    }
    prefixes: dict[str, set[str]] = defaultdict(set)
    for sources in candidates.values():
        for client, _, session, prefix in sources:
            if client == "claude" and session:
                session_prefixes = prefixes[session]
                if prefix:
                    session_prefixes.add(prefix)
    matches = _transcript_matches(projects.expanduser(), prefixes)

    proposed = {}
    unverifiable = []
    for note_id, sources in candidates.items():
        note = {"note_id": note_id, "title": notes[note_id][0]}
        claude_sources = [
            (role, session, prefix)
            for client, role, session, prefix in sources
            if client == "claude"
        ]
        other_user = any(client != "claude" and role == "user" for client, role, _, _ in sources)
        if any(session not in matches for _, session, _ in claude_sources):
            unverifiable.append(note)
        elif not other_user and all(
            prefix not in matches[session][1] and (role != "user" or prefix in matches[session][0])
            for role, session, prefix in claude_sources
        ):
            proposed[note_id] = note

    result = {
        "dry_run": not apply,
        "active_notes": len(notes),
        "proposed_count": len(proposed),
        "unverifiable_count": len(unverifiable),
        "proposed": list(proposed.values()),
        "unverifiable": unverifiable,
    }
    if apply:
        before, after, _ = ledger.exclude_active_notes(
            {note_id: notes[note_id][1] for note_id in proposed}
        )
        result.update(active_before=before, active_after=after)
    return result


def _run(ledger: LearningLedger, args: argparse.Namespace):
    if args.command in {"exclude-notes", "undo-exclude-notes"}:
        from noblivion.learning_undo import exclude_notes

        return exclude_notes(
            ledger,
            json.loads(args.file.read_text(encoding="utf-8")),
            undo=args.command == "undo-exclude-notes",
            apply=args.apply,
        )
    if args.command == "exclude-noise-facts":
        return _exclude_noise_facts(ledger, args)
    if args.command == "status":
        return ledger.status(args.project, args.root or None)
    if args.command == "list":
        return ledger.current_notes(args.project, args.root)
    if args.command in {"context", "claim", "drafts", "consolidate"}:
        from noblivion.learning_consolidation import ConsolidationLedger

        consolidation = ConsolidationLedger(ledger)
        if args.command == "context":
            return consolidation.context(
                args.project,
                args.root,
                args.query,
                session_id=args.session,
                limit_chars=args.limit_chars,
                include_conflicts=args.include_conflicts,
            )
        if args.command == "claim":
            return consolidation.inspect(args.claim_id)
        if args.command == "drafts":
            return consolidation.drafts(args.project, args.root)
        return {"job_id": ledger.enqueue_derivation(args.project, args.root, args.session)}
    if args.command == "summary":
        return {"summary": ledger.summary(args.project, args.root, session_id=args.session)}
    if args.command == "controls":
        switches = {
            name: None if getattr(args, name) is None else getattr(args, name) == "on"
            for name in ("use", "contribute", "paused")
        }
        if all(value is None for value in switches.values()):
            return ledger.effective_controls(args.project, args.root, args.session)
        return ledger.set_controls(args.project, args.root, args.session, **switches)
    if args.command == "capture-json":
        content = sys.stdin.read(4 * 1024 * 1024 + 1)
        if len(content) > 4 * 1024 * 1024:
            raise LearningError("capture input too large")
        return ledger.capture_batch(json.loads(content))
    if args.command == "inspect":
        return ledger.inspect(args.note_id, project=args.project, root=args.root or None)
    if args.command == "edit":
        evidence = None
        if args.evidence_json:
            evidence = json.loads(args.evidence_json.read_text(encoding="utf-8"))
        return ledger.edit(
            args.note_id,
            args.expected_revision,
            title=args.title,
            statement=args.statement,
            evidence=evidence,
        )
    if args.command == "exclude":
        return ledger.exclude(args.note_id)
    if args.command == "exclude-injected":
        return _exclude_injected(ledger, args.claude_projects_dir, args.apply)
    if args.command == "forget":
        return ledger.forget(args.note_id)
    if args.command == "exclude-source":
        return ledger.exclude_source(args.source_id)
    if args.command == "retry":
        if (args.job_id is None) == (args.error is None):
            raise LearningError("retry needs a job id or --error, not both")
        if args.job_id is not None:
            ledger.retry(args.job_id, omit_withheld=args.omit_withheld)
            return {"job_id": args.job_id, "status": "pending"}
        ids = ledger.retry_by_error(
            args.project, args.root, args.error, omit_withheld=args.omit_withheld
        )
        return {"error": args.error, "retried": len(ids), "job_ids": ids}
    if args.command == "prune":
        return ledger.prune(
            pending_days=args.pending_days,
            retention_days=args.retention_days,
            dry_run=not args.apply,
        )
    raise LearningError("unknown operation")


def _exclude_noise_facts(ledger: LearningLedger, args: argparse.Namespace) -> dict:
    from noblivion.learning_extract import is_noise_fact
    from noblivion.redaction import FIELD_TOKEN, contains_secret, redact_at_rest

    def sample_statement(row: sqlite3.Row) -> str:
        statement = redact_at_rest(row["statement"])
        # A legacy note can hold a bare token without its field name.
        if contains_secret(statement) or re.fullmatch(r"[\da-fA-F]{64,}", statement.strip()):
            return FIELD_TOKEN
        return statement[:200]

    query = (
        "SELECT note_id, revision, statement FROM learning_notes "
        "WHERE status='active' AND category='fact'"
    )
    params: list[str] = []
    if args.project is not None:
        query += " AND project=?"
        params.append(args.project)
    if args.root:
        query += " AND root=?"
        params.append(args.root)
    with db.read_tx(ledger.conn):
        matches = [
            row
            for row in ledger.conn.execute(query + " ORDER BY note_id", params)
            if is_noise_fact(row["statement"])
        ]
        revisions = {row["note_id"]: row["revision"] for row in matches}
        if not args.apply:
            collateral = ledger.preview_active_note_exclusion(set(revisions))

    report = {}
    if args.apply:
        before, after, collateral = ledger.exclude_active_notes(revisions)
        report.update(
            excluded=before - after,
            active_before=before,
            active_after=after,
            protected_count=len(collateral),
        )
    return {
        "count": len(matches),
        "samples": [
            {"note_id": row["note_id"], "statement": sample_statement(row)} for row in matches[:20]
        ],
        "collateral_count": len(collateral),
        "collateral_samples": [
            {
                "note_id": row["note_id"],
                "category": row["category"],
                "statement": sample_statement(row),
            }
            for row in collateral
        ],
        **report,
    }


if __name__ == "__main__":
    raise SystemExit(main())
