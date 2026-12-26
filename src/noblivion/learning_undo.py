# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exclude reviewed notes and undo note changes."""

from __future__ import annotations

import json
from collections import Counter

from noblivion import db

from .learning_values import LearningError, validate_safe_text, validate_text


def exclude_notes(ledger, entries, *, undo: bool = False, apply: bool = False) -> dict:
    """Apply a reviewed list without revoking any of its sources."""
    if not isinstance(entries, list):
        raise LearningError("expected a list of note exclusions")
    notes = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != {"note_id", "revision", "reason"}:
            raise LearningError("invalid note exclusion")
        note_id = validate_text(entry["note_id"], "note id")
        revision = entry["revision"]
        if type(revision) is not int or revision < 1:
            raise LearningError("invalid note revision")
        if note_id in notes:
            raise LearningError("duplicate note id")
        reason = validate_text(entry["reason"], "exclusion reason")
        validate_safe_text(reason)
        notes[note_id] = (revision, reason)

    if apply:
        status = "excluded" if undo else "active"
        with db.write_tx(ledger.conn):
            for note_id, (revision, reason) in notes.items():
                expected_revision = revision + 1 if undo else revision
                row = ledger.conn.execute(
                    "SELECT * FROM learning_notes WHERE note_id=?", (note_id,)
                ).fetchone()
                if (
                    not row
                    or row["status"] != status
                    or row["revision"] != expected_revision
                    or (
                        undo
                        and ledger._revision_details(note_id, expected_revision).get("reason")
                        != reason
                    )
                ):
                    raise LearningError("note status or revision does not match the exclusion list")
                if undo:
                    _restore(ledger, row, revision)
                else:
                    ledger._set_status(row, "excluded", reason=reason)
    return {"count": len(notes), "dry_run": not apply}


def undo_night(ledger, start: float, until: float, *, apply: bool = False) -> dict:
    """Undo the changes made in [start, until), or only count them.

    An added note is withdrawn. A changed note gets its earlier revision back, as a new
    revision. A note with a later change by anything else is listed and stays as it is.
    """
    conn = ledger.conn
    counts, changed_later = Counter(), []
    with (db.write_tx if apply else db.read_tx)(conn):
        night: dict[str, dict[int, str]] = {}
        for note_id, revision, action in conn.execute(
            "SELECT note_id,revision,action FROM learning_revisions "
            "WHERE miner='new' AND created_at>=? AND created_at<? ORDER BY note_id,revision",
            (start, until),
        ):
            night.setdefault(note_id, {})[revision] = action
        for note_id, changes in night.items():
            row = conn.execute(
                "SELECT * FROM learning_notes WHERE note_id=?", (note_id,)
            ).fetchone()
            base, undone = _before(conn, row, changes)
            if base >= min(changes):
                changed_later.append({"note_id": note_id, "title": row["title"]})
                continue
            if not undone:
                counts["already_undone"] += 1
                continue
            counts[
                "added" if not base else "updated" if "update" in undone else "strengthened"
            ] += 1
            if apply:
                _restore(ledger, row, base)
    return {
        **{key: counts[key] for key in ("added", "updated", "strengthened", "already_undone")},
        "changed_later": changed_later,
    }


def _before(conn, row, changes: dict[int, str]) -> tuple[int, list[str]]:
    """Go back over the changes of the night. Return the revision before them (0: no
    note) and the actions passed. An undo counts as the revision that it restored."""
    revision, undone = row["revision"], []
    while revision:
        if revision in changes:
            undone.append(changes[revision])
            revision -= 1
            continue
        restored = conn.execute(
            "SELECT json_extract(snapshot,'$.details.restored') FROM learning_revisions "
            "WHERE note_id=? AND revision=?",
            (row["note_id"], revision),
        ).fetchone()[0]
        if restored is None:
            break
        revision = restored
    return revision, undone


def _restore(ledger, row, base: int) -> None:
    if not base:
        # Not ``exclude``: that also revokes the sources, which other notes can use.
        ledger._set_status(row, "excluded", undo=True)
        return
    earlier = json.loads(
        ledger.conn.execute(
            "SELECT snapshot FROM learning_revisions WHERE note_id=? AND revision=?",
            (row["note_id"], base),
        ).fetchone()[0]
    )
    earlier.update(earlier.pop("details", {}), restored=base)
    ledger._write_note(earlier, row["project"], row["root"], row, "undo")
