# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded, redacted diagnostics. This module never repairs or starts a store.

Exit codes: 0 means no findings, 1 means a warning/failure, and 2 means an
unavailable check (or invalid arguments). An unavailable check takes precedence.
SQLite checks read a non-empty WAL only while its shared-memory file exists.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import quote, urlsplit

from noblivion import config, db, launcher
from noblivion.cli_args import join_root

MAX_FILE_BYTES = 1024 * 1024
MAX_ITEMS = 256
STATUSES = frozenset({"pass", "warn", "fail", "unavailable", "not_configured"})
CHECK_KEYS = (
    "data_dir",
    "database_mode",
    "token_mode",
    "wal_mode",
    "shm_mode",
    "venv",
    "install_stamp",
    "model_cache",
    "health",
    "database_schema",
    "database_foreign_keys",
    "database_size",
    "learning_jobs",
    "filesystem",
    "config_syntax",
    "config_unknown_keys",
    "config_values",
    "environment_values",
    "environment_precedence",
    "embedding_url",
    "memory_folders",
    "current_root",
    "codex_hooks",
    "codex_config",
)
# Configuration is permissive at runtime. Diagnostics flag ignored values without
# printing keys supplied by a user, their values, commands, paths, or URLs.
_LIST_KEYS = frozenset(
    "memory_dirs labels.ticket_prefixes labels.service_prefixes "
    "recall.shared_roots guard.generic_args_extra guard.evidence_stop_extra "
    "continuity.decision_files continuity.open_files stop.shared_checkouts "
    "stop.worktree_prefixes stop.deploy_hosts stop.notify_phrases recall.nudge_tools "
    "recall.nudge_commands".split()
)
_TEXT_KEYS = frozenset(
    "namespace global_memory_dir store.bin embedding.model "
    "embedding.ollama_url sync.index_command stop.test_command dedup.model "
    "miner.transcript_glob".split()
)
_INT_KEYS = frozenset(
    "port idle_exit_s index.interval_s index.delete_grace_days "
    "dedup.archive_retention_days recall.index_k dedup.max_pairs "
    "recall.prompt_rows recall.hub_days recall.hub_rows".split()
)
_FLOAT_KEYS = frozenset(
    "recall.timeout_s recall.min_score trust.prior_mined dedup.min_cosine "
    "dedup.daily_cost_cap_usd dedup.timeout_s dedup.min_interval_s dedup.price_in_per_mtok "
    "dedup.price_out_per_mtok miner.max_run_s recall.score_window recall.shared_root_margin".split()
)
_SWITCH_KEYS = frozenset(
    "embedding.allow_download embedding.allow_remote "
    "embedding.remote_include_mined trust.events trust.citation_use "
    "trust.correction_contradict trust.behaviour_use recall.rules_only recall.task_file "
    "memory.similar_hint recall.own_rows recall.older_mark recall.guard_only_landing miner.enabled "
    "guard.rewrite guard.ask guard.act_shadow guard.everyday_triggers guard.quarantine "
    "recall.nudge recall.nudge_shadow".split()
)
_CHOICES = {
    "embedding.backend": ("fastembed", "ollama", "openrouter", "none"),
    "trust.ranking": config.TRUST_RANKING_MODES,
    "log_level": config.LOG_LEVELS,
    "stop.mode": ("shadow", "enforce"),
    "dedup.judge": ("off", "openrouter"),
    "guard.rewrite_decision": ("ask", "allow"),
}
KNOWN_KEYS = (
    _LIST_KEYS
    | _TEXT_KEYS
    | _INT_KEYS
    | _FLOAT_KEYS
    | _SWITCH_KEYS
    | _CHOICES.keys()
    | {
        "recall.env",
        "stop.checks",
        "stop.reminders",
    }
)
ENV_KEYS = {
    "NOBLIVION_PORT": "port",
    "NOBLIVION_IDLE_EXIT_S": "idle_exit_s",
    "NOBLIVION_INDEX_INTERVAL_S": "index.interval_s",
    "NOBLIVION_LOG_LEVEL": "log_level",
    "NOBLIVION_PROJECT": "namespace",
    "NOBLIVION_RECALL_PROJECT": "namespace",
    "NOBLIVION_EMBED_BACKEND": "embedding.backend",
    "NOBLIVION_EMBED_MODEL": "embedding.model",
    "NOBLIVION_OLLAMA_URL": "embedding.ollama_url",
    "NOBLIVION_TRUST_RANKING": "trust.ranking",
    "NOBLIVION_GLOBAL_MEMORY_DIR": "global_memory_dir",
    "NOBLIVION_BIN": "store.bin",
    "NOBLIVION_RECALL_TIMEOUT_S": "recall.timeout_s",
    "NOBLIVION_RECALL_MIN_SCORE": "recall.min_score",
    "NOBLIVION_RECALL_INDEX_K": "recall.index_k",
    "NOBLIVION_RECALL_RULES_ONLY": "recall.rules_only",
    "NOBLIVION_RECALL_SCORE_WINDOW": "recall.score_window",
    "NOBLIVION_RECALL_TASK_FILE": "recall.task_file",
    "NOBLIVION_RECALL_OWN_ROWS": "recall.own_rows",
    "NOBLIVION_MEMORY_SIMILAR_HINT": "memory.similar_hint",
    "NOBLIVION_RECALL_OLDER_MARK": "recall.older_mark",
    "NOBLIVION_RECALL_SHARED_ROOT_MARGIN": "recall.shared_root_margin",
    "NOBLIVION_RECALL_GUARD_ONLY_LANDING": "recall.guard_only_landing",
    "NOBLIVION_RECALL_PROMPT_ROWS": "recall.prompt_rows",
    "NOBLIVION_RECALL_HUB_DAYS": "recall.hub_days",
    "NOBLIVION_RECALL_HUB_ROWS": "recall.hub_rows",
    "NOBLIVION_DEDUP_JUDGE": "dedup.judge",
    "NOBLIVION_DEDUP_MODEL": "dedup.model",
    "NOBLIVION_STOP_CHECK_MODE": "stop.mode",
    "NOBLIVION_MEMORY_SYNC_CMD": "sync.index_command",
    "NOBLIVION_MINER": "miner.enabled",
    "NOBLIVION_TRUST_EVENTS": "trust.events",
    "NOBLIVION_TRUST_CITATION_USE": "trust.citation_use",
    "NOBLIVION_TRUST_CORRECTION_CONTRADICT": "trust.correction_contradict",
    "NOBLIVION_TRUST_BEHAVIOUR_USE": "trust.behaviour_use",
    "NOBLIVION_GUARD_REWRITE": "guard.rewrite",
    "NOBLIVION_GUARD_ASK": "guard.ask",
    "NOBLIVION_GUARD_ACT_SHADOW": "guard.act_shadow",
    "NOBLIVION_GUARD_EVERYDAY_TRIGGERS": "guard.everyday_triggers",
    "NOBLIVION_GUARD_QUARANTINE": "guard.quarantine",
    "NOBLIVION_GUARD_REWRITE_DECISION": "guard.rewrite_decision",
}


# Expected metadata from the packaged schema. A regression test detects drift.
_SCHEMA_MANIFEST_VERSION = 10
_REQUIRED_COLUMNS = {
    "chunk_vectors": frozenset("chunk_id model dim content_hash blob rev".split()),
    "dedup_actions": frozenset(
        (
            "id run_id root kept_id archived_id kept_path archived_path archive_to status "
            "judge_model verdict created_at undone_at"
        ).split()
    ),
    "dedup_vetoes": frozenset("root path_a path_b created_at".split()),
    "feedback": frozenset(
        (
            "memory_id trust_0 trials use_pos contradiction_count trust_score "
            "last_recalled_at last_used_at folded_event_id"
        ).split()
    ),
    "feedback_events": frozenset(
        "id session_id memory_id kind citation_capable ts received_at".split()
    ),
    "learning_batch_items": frozenset("job_id created_at mark_seq".split()),
    "learning_batches": frozenset(
        "batch_id payload_hash project root session_id skipped created_at".split()
    ),
    "learning_budget": frozenset(
        "id job_id lease_token tokens seconds cost status created_at updated_at".split()
    ),
    "learning_claim_edges": frozenset("parent_id parent_revision child_id relation".split()),
    "learning_claim_revisions": frozenset("claim_id revision action snapshot created_at".split()),
    "learning_claim_supports": frozenset(
        (
            "claim_id claim_revision support_id note_id note_revision source_id "
            "source_hash start end quote"
        ).split()
    ),
    "learning_claims": frozenset(
        (
            "claim_id project root revision statement kind category scope status "
            "observed_at effective_at job_id config_fingerprint semantic_relation "
            "created_at updated_at"
        ).split()
    ),
    "learning_context_cache": frozenset(
        "cache_id project root session_id payload updated_at".split()
    ),
    "learning_controls": frozenset(
        "project root session_id use_memory contribute paused updated_at".split()
    ),
    "learning_cursors": frozenset(
        "project root client session_id path_id offset updated_at".split()
    ),
    "learning_decisions": frozenset("id job_id note_id action detail created_at".split()),
    "learning_draft_supports": frozenset(
        "draft_id support_id note_id note_revision source_id source_hash start end quote".split()
    ),
    "learning_drafts": frozenset(
        "draft_id project root status active document qualification created_at updated_at".split()
    ),
    "learning_evidence": frozenset(
        "note_id revision source_id source_hash start end quote".split()
    ),
    "learning_extraction_pages": frozenset(
        (
            "job_id unit_index continuation fingerprint spans candidates status reason created_at"
        ).split()
    ),
    "learning_job_ranges": frozenset(
        "job_id project root session_id source_client first_seq last_seq".split()
    ),
    "learning_job_sources": frozenset("job_id source_id ordinal".split()),
    "learning_jobs": frozenset(
        (
            "id batch_id project root session_id status attempts lease_token lease_owner "
            "lease_until next_attempt last_error progress created_at updated_at kind"
        ).split()
    ),
    "learning_notes": frozenset(
        (
            "note_id project root logical_key path revision status scope category title "
            "statement observed_at effective_at file_hash created_at updated_at"
        ).split()
    ),
    "learning_outbox": frozenset(
        "note_id revision operation status attempts last_error updated_at".split()
    ),
    "learning_revisions": frozenset(
        (
            "note_id revision action snapshot created_at applies_when why questions miner job_id"
        ).split()
    ),
    "learning_sources": frozenset(
        (
            "id project root session_id source_client role content sha256 observed_at "
            "metadata status created_at seq"
        ).split()
    ),
    "learning_session_watermarks": frozenset(
        "project root session_id source_client last_seq job_id updated_at".split()
    ),
    "memories": frozenset(
        (
            "id project root path source_type category content hash weight pinned labels "
            "archived_at deleted_at rev created_at updated_at index_text"
        ).split()
    ),
    "memory_chunks": frozenset("id parent_id chunk_index heading text search_text rev".split()),
    "meta": frozenset("key value".split()),
    "miner_state": frozenset("transcript size mtime_ns offset mined_at".split()),
    "vectors": frozenset("memory_id model dim content_hash blob rev".split()),
}
_REQUIRED_INDEXES = {
    "chunk_vectors_rev": "chunk_vectors",
    "feedback_events_memory": "feedback_events",
    "feedback_events_ts": "feedback_events",
    "learning_budget_job": "learning_budget",
    "learning_budget_window": "learning_budget",
    "learning_claim_support_note": "learning_claim_supports",
    "learning_claim_support_source": "learning_claim_supports",
    "learning_claims_scope": "learning_claims",
    "learning_draft_support_note": "learning_draft_supports",
    "learning_evidence_source": "learning_evidence",
    "learning_extraction_pages_status": "learning_extraction_pages",
    "learning_job_ranges_scope": "learning_job_ranges",
    "learning_job_sources_source": "learning_job_sources",
    "learning_jobs_due": "learning_jobs",
    "learning_notes_current": "learning_notes",
    "learning_sources_revoked_hash": "learning_sources",
    "learning_sources_scope": "learning_sources",
    "learning_sources_seq": "learning_sources",
    "memories_hash": "memories",
    "memories_live": "memories",
    "memories_rev": "memories",
    "memory_chunks_rev": "memory_chunks",
    "vectors_rev": "vectors",
}


def read_bytes(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    """Do not follow links or block on a FIFO; bound even a growing file."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            value = handle.read(limit + 1)
        if len(value) > limit:
            raise ValueError("file exceeds diagnostic limit")
        return value
    finally:
        os.close(fd)


def _json_file(path: Path, limit: int = MAX_FILE_BYTES) -> dict:
    def reject_constant(value):
        raise ValueError("non-finite JSON number")

    value = json.loads(read_bytes(path, limit), parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


def _leaves(value: dict, prefix: str = "", depth: int = 0) -> dict:
    if depth > 16:
        raise ValueError("configuration nesting limit")
    found = {}
    for key, item in value.items():
        name = prefix + key
        if isinstance(item, dict) and name not in KNOWN_KEYS and item:
            found.update(_leaves(item, name + ".", depth + 1))
        else:
            found[name] = item
        if len(found) > MAX_ITEMS:
            raise ValueError("configuration item limit")
    return found


def _valid(key: str, value: object) -> bool:
    if key in _LIST_KEYS:
        return isinstance(value, list) and all(isinstance(p, str) for p in value)
    if key in _TEXT_KEYS:
        return isinstance(value, str) and bool(value.strip()) and "\0" not in value
    if key in _CHOICES:
        return isinstance(value, str) and value.strip().lower() in _CHOICES[key]
    if key in _SWITCH_KEYS:
        return isinstance(value, (bool, int, float)) or (
            isinstance(value, str) and value.strip().lower() in config.SWITCH_ON + config.SWITCH_OFF
        )
    if key in _INT_KEYS | _FLOAT_KEYS:
        if isinstance(value, bool):
            return False
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(number):
            return False
        if key in _INT_KEYS:
            try:
                int(value)
            except (TypeError, ValueError, OverflowError):
                return False
            if not number.is_integer() or number < 0:
                return False
        if key == "port":
            return number <= 65535
        if key == "recall.index_k":
            return 1 <= number <= 100
        if key in {"recall.prompt_rows", "recall.hub_rows"}:
            return number <= 100
        if key == "recall.hub_days":
            return number <= 30
        if key == "recall.min_score":
            return -1 <= number <= 1
        if key == "recall.score_window":
            return 0 <= number <= 2
        if key == "recall.shared_root_margin":
            return 0 <= number <= 1
        if key == "dedup.min_cosine":
            return 0 <= number <= 1
        if key == "dedup.timeout_s":
            return number >= 1
        if key == "miner.max_run_s":
            return number > 0
        if key == "trust.prior_mined":
            return 0 < number <= 1
        return number >= 0
    if key == "recall.env":
        return isinstance(value, dict) and all(
            k.startswith("NOBLIVION_RECALL_") and isinstance(v, (str, int, float, bool))
            for k, v in value.items()
        )
    if key in ("stop.checks", "stop.reminders"):
        return isinstance(value, str) or (
            isinstance(value, list) and all(isinstance(p, str) for p in value)
        )
    return True


def _mode(path: Path, *, directory: bool = False, optional: bool = False) -> tuple[str, str]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return (
            ("not_configured", "Absent optional file.")
            if optional
            else ("fail", "Missing required path.")
        )
    except OSError:
        return "unavailable", "Cannot inspect path."
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode):
        return "fail", "Expected path type or private ownership is invalid."
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        return "fail", "Path is not private to the current user."
    return "pass", "Private path is present."


def _presence(path: Path, *, directory: bool = False) -> tuple[str, str]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "warn", "Required installation component is absent."
    except OSError:
        return "unavailable", "Cannot inspect installation component."
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    return (
        ("pass", "Installation component is present.")
        if expected(info.st_mode)
        else ("fail", "Installation component has an unexpected type.")
    )


def _filesystem(path: Path, timeout: float) -> tuple[str, str]:
    try:
        resolved = str(path.resolve())
        if sys.platform.startswith("linux"):
            rows = read_bytes(Path("/proc/self/mounts")).decode("utf-8", "replace").splitlines()
            mounts = []
            for row in rows:
                parts = row.split()
                if len(parts) >= 3:
                    mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), parts[1])
                    if resolved == mount or resolved.startswith(mount.rstrip("/") + "/"):
                        mounts.append((len(mount), parts[2]))
            if not mounts:
                return "unavailable", "Cannot identify filesystem."
            kind = max(mounts)[1]
        elif sys.platform == "darwin":
            # Never buffer an unbounded mount listing or wait without a deadline.
            proc = subprocess.Popen(
                ["/sbin/mount"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
            chunks = []
            reader = threading.Thread(
                target=lambda: chunks.append(proc.stdout.read(MAX_FILE_BYTES + 1)), daemon=True
            )
            reader.start()
            reader.join(timeout)
            if reader.is_alive() or (chunks and len(chunks[0]) > MAX_FILE_BYTES):
                proc.kill()
                proc.wait(timeout=timeout)
                reader.join(timeout)
                proc.stdout.close()
                return "unavailable", "Filesystem inspection exceeded diagnostic limits."
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=timeout)
                return "unavailable", "Filesystem inspection exceeded diagnostic limits."
            finally:
                proc.stdout.close()
            output = chunks[0] if chunks else b""
            if proc.returncode != 0:
                return "unavailable", "Cannot identify filesystem."
            matches = []
            for row in output.decode("utf-8", "replace").splitlines():
                match = re.search(r" on (.+) \(([^, )]+)", row)
                if match and (
                    resolved == match[1] or resolved.startswith(match[1].rstrip("/") + "/")
                ):
                    matches.append((len(match[1]), match[2]))
            if not matches:
                return "unavailable", "Cannot identify filesystem."
            kind = max(matches)[1]
        else:
            return "unavailable", "Filesystem inspection is unsupported."
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "unavailable", "Cannot identify filesystem."
    if kind.lower() in {"nfs", "nfs4", "cifs", "smbfs", "smb3"}:
        return "warn", "Network filesystem may not support SQLite locking safely."
    return "pass", "No network filesystem was detected."


def _schema_present(conn: sqlite3.Connection) -> bool:
    objects = conn.execute(
        "SELECT type,name,tbl_name FROM sqlite_schema WHERE type IN (?,?) LIMIT ?",
        ("table", "index", MAX_ITEMS + 1),
    ).fetchall()
    if len(objects) > MAX_ITEMS:
        raise ValueError("schema object limit")
    tables = {name for kind, name, _ in objects if kind == "table"}
    indexes = {name: table for kind, name, table in objects if kind == "index"}
    if not _REQUIRED_COLUMNS.keys() <= tables:
        return False
    if any(indexes.get(name) != table for name, table in _REQUIRED_INDEXES.items()):
        return False
    for table, required in _REQUIRED_COLUMNS.items():
        rows = conn.execute(
            "SELECT name FROM pragma_table_info(?) LIMIT ?",
            (table, MAX_ITEMS + 1),
        ).fetchall()
        if len(rows) > MAX_ITEMS:
            raise ValueError("schema column limit")
        if not required <= {row[0] for row in rows}:
            return False
    return True


def _database_size(path: Path) -> tuple[str, str]:
    """File sizes remain observable while the store has an active WAL."""
    try:
        if path.is_symlink() or not path.is_file():
            raise OSError
        main = path.stat().st_size
        wal = path.with_name(path.name + "-wal")
        if wal.is_symlink():
            raise OSError
        wal_bytes = wal.stat().st_size if wal.exists() else 0
        return (
            "pass",
            f"Database bytes: {main}; WAL bytes: {wal_bytes}; total bytes: {main + wal_bytes}.",
        )
    except OSError:
        return "unavailable", "Database file sizes are unavailable."


def _database(
    path: Path, timeout: float, *, metrics: dict | None = None
) -> tuple[tuple[str, str], tuple[str, str]]:
    unavailable = ("unavailable", "Database inspection is unavailable.")
    if metrics is not None:
        metrics["learning_jobs"] = unavailable
    if not path.is_file() or path.is_symlink():
        return unavailable, unavailable
    try:
        wal = path.with_name(path.name + "-wal")
        shm = path.with_name(path.name + "-shm")
        active_wal = wal.exists() and wal.stat().st_size > 0
        if active_wal and (wal.is_symlink() or shm.is_symlink() or not shm.is_file()):
            return (("unavailable", "Active WAL prevents a side-effect-free database check."),) * 2
        journal = path.with_name(path.name + "-journal")
        if journal.exists() and journal.stat().st_size:
            return (
                ("unavailable", "Rollback journal prevents a side-effect-free database check."),
            ) * 2
        before = path.stat()
        uri = "file:" + quote(str(path.resolve())) + "?mode=ro"
        if not active_wal:
            # Prevent SQLite from creating WAL/SHM for a closed database.
            uri += "&immutable=1"
        deadline = time.monotonic() + timeout
        conn = sqlite3.connect(uri, uri=True, timeout=timeout)
        try:
            conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            latest = db.latest_version()
            schema = (
                ("pass", "Database schema matches this installation.")
                if version == latest == _SCHEMA_MANIFEST_VERSION and _schema_present(conn)
                else ("fail", "Database schema differs from this installation.")
            )
            jobs = unavailable
            try:
                counts = dict(
                    conn.execute("SELECT status,count(*) FROM learning_jobs GROUP BY status")
                )
                oldest = conn.execute(
                    "SELECT min(updated_at) FROM learning_jobs WHERE status='pending'"
                ).fetchone()[0]
                age = max(0.0, (time.time() - oldest) / 86400) if oldest is not None else 0.0
                jobs = (
                    "warn" if age > 14 else "pass",
                    "Learning jobs: "
                    + ", ".join(
                        f"{state}={counts.get(state, 0)}"
                        for state in ("pending", "leased", "done", "exhausted", "cancelled")
                    )
                    + f"; oldest pending inactivity days={age:.1f}.",
                )
            except sqlite3.Error:
                pass
            try:
                violation = conn.execute("PRAGMA foreign_key_check").fetchone()
                foreign = (
                    ("pass", "No foreign key violation was found.")
                    if violation is None
                    else ("fail", "Database has a foreign key violation.")
                )
            except sqlite3.Error:
                foreign = unavailable
            after = path.stat()
            if (
                (before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_ino, after.st_size, after.st_mtime_ns)
                or (not active_wal and wal.exists() and wal.stat().st_size)
                or (journal.exists() and journal.stat().st_size)
            ):
                return (("unavailable", "Database changed during read-only inspection."),) * 2
            if metrics is not None:
                metrics["learning_jobs"] = jobs
            return schema, foreign
        finally:
            conn.close()
    except (OSError, ValueError, sqlite3.Error):
        return unavailable, unavailable


def _health(folder: Path, timeout: float) -> tuple[str, str]:
    try:
        info = _json_file(folder / config.STORE_JSON_FILE, 4096)
        token = read_bytes(folder / config.TOKEN_FILE, 256).decode("ascii").strip()
        port = info.get("port")
        if not launcher.TOKEN_RE.fullmatch(token) or type(port) is not int or not 0 < port < 65536:
            return "fail", "Store discovery or token is malformed."
    except FileNotFoundError:
        return "warn", "Store discovery or token is absent; store was not started."
    except (OSError, ValueError, UnicodeError):
        return "fail", "Store discovery or token cannot be read safely."
    result = []

    def check():
        try:
            result.append(launcher.probe(port, token, timeout=timeout))
        except Exception:
            result.append(None)

    worker = threading.Thread(target=check, daemon=True)
    worker.start()
    worker.join(timeout)
    if not worker.is_alive() and result and result[0] is not None:
        return "pass", "Store proved possession of its token."
    return "warn", "Store health could not be authenticated; store was not started."


def _codex_server(text: str) -> dict | None:
    """Parse the server table, with a conservative generated-format fallback on 3.10."""
    try:
        import tomllib
    except ImportError:
        # A table-looking line inside a multiline string is not configuration.
        # This fallback only reads the shipped generated command/argument layout.
        if '"""' in text or "'''" in text:
            raise ValueError("unsupported server format") from None
        table = re.search(
            r'(?ms)^\s*\[mcp_servers\.(?:noblivion|"noblivion")\]\s*\n(.*?)(?=^\s*\[|\Z)', text
        )
        if not table:
            return None
        if re.search(r"(?m)^\s*enabled\s*=\s*false\s*(?:#.*)?$", table[1]):
            return {"enabled": False}
        args = re.search(r"(?ms)^\s*args\s*=\s*(\[.*?\])[ \t]*(?:#.*)?$", table[1])
        command = re.search(r'(?m)^\s*command\s*=\s*("[^\n]+")\s*$', table[1])
        if not args or not command:
            raise ValueError("unsupported server format") from None
        return {
            "args": json.loads(args[1]),
            "command": json.loads(command[1]),
            # Do not infer security settings from text without a TOML parser.
            "env": {},
        }
    parsed = tomllib.loads(text)
    return parsed.get("mcp_servers", {}).get("noblivion")


def _codex_remote(script: Path, args: list[str], routes: set) -> tuple[str, str]:
    if not script.is_file():
        return "warn", "Configured remote bridge script is missing."
    tail = args[1:]
    if tail == ["mcp"]:
        client = script.with_name("remote-client.json")
    elif len(tail) == 3 and tail[0] == "--config" and tail[-1] == "mcp":
        client = Path(tail[1]).expanduser()
    else:
        return "warn", "Remote MCP arguments do not match the shipped bridge."
    if not client.is_absolute() or routes != {(script.resolve(), client.resolve())}:
        return "warn", "Remote hook and MCP paths or client configurations differ."
    cfg = _json_file(client)
    source = Path(cfg.get("repo_root", "")).expanduser()
    if not source.is_absolute() or source.resolve() != script.resolve().parents[1]:
        return "warn", "Remote bridge path differs from its configured source checkout."
    version = _json_file(source / ".claude-plugin/plugin.json").get("version")
    if (
        not isinstance(version, str)
        or len(version) > 64
        or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", version)
    ):
        return "warn", "Remote bridge source version is unavailable."
    mappings = cfg.get("project_mappings", [])
    if not isinstance(mappings, list) or len(mappings) > MAX_ITEMS:
        raise ValueError("invalid project mappings")
    cwd = os.path.normpath(str(Path.cwd()))
    mapped = any(
        isinstance(m, dict)
        and isinstance(m.get("workspace"), str)
        and os.path.isabs(m["workspace"])
        and m.get("root")
        and m.get("namespace")
        and (
            cwd == os.path.normpath(m["workspace"])
            or cwd.startswith(os.path.normpath(m["workspace"]).rstrip(os.sep) + os.sep)
        )
        for m in mappings
    )
    scope = "mapped" if mapped else "unmapped"
    return "warn", (
        f"Remote bridge source version {version}; current workspace {scope}. "
        "Paths agree; gateway/store versions and native hook trust need explicit health "
        "and reload checks."
    )


def _codex(env: Mapping[str, str]) -> tuple[tuple[str, str], tuple[str, str]]:
    import shlex

    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    routes = set()
    try:
        doc = _json_file(home / "hooks.json")
        hooks = doc.get("hooks")
        if not isinstance(hooks, dict):
            raise ValueError("invalid hooks")
        events = (
            "SessionStart",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "PreCompact",
            "SubagentStart",
            "Stop",
            "SessionEnd",
        )
        present = set()
        for event, groups in hooks.items():
            if not isinstance(groups, list):
                raise ValueError("invalid groups")
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                    raise ValueError("invalid group")
                for hook in group["hooks"]:
                    if not isinstance(hook, dict):
                        raise ValueError("invalid hook")
                    command = hook.get("command", "")
                    if not isinstance(command, str) or hook.get("type", "command") != "command":
                        continue
                    # Static validation supports one literal Python invocation.
                    # Shell wrappers, expansion and command composition are unverified.
                    if re.search(r"[$`|&;<>()*?\[\]\n\r]", command):
                        continue
                    words = shlex.split(command)
                    if (
                        len(words) < 2
                        or not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", Path(words[0]).name)
                        or not words[1].endswith(("/codex/adapter.py", "/codex/remote_bridge.py"))
                    ):
                        continue
                    script = Path(words[1]).expanduser()
                    if not script.is_absolute():
                        continue
                    tail = words[2:]
                    if script.name == "remote_bridge.py":
                        if tail == ["hook"]:
                            client = script.with_name("remote-client.json")
                        elif len(tail) == 3 and tail[0] == "--config" and tail[-1] == "hook":
                            client = Path(tail[1]).expanduser()
                        else:
                            continue
                        if not client.is_absolute():
                            continue
                        routes.add((script.resolve(), client.resolve()))
                    elif (
                        len(tail) != 2
                        or tail[0] != "--config"
                        or not Path(tail[1]).expanduser().is_absolute()
                    ):
                        continue
                    matcher = group.get("matcher")
                    if (
                        event == "PreToolUse"
                        and matcher not in (None, "", "*", ".*")
                        and (
                            not isinstance(matcher, str)
                            or "mcp__noblivion__noblivion_recall" not in matcher.split("|")
                        )
                    ):
                        continue
                    present.add(event)
        hook_result = (
            ("pass", "Required Codex memory hook entries are present.")
            if all(e in present for e in events)
            else ("warn", "Required Codex memory hook entries are incomplete.")
        )
    except FileNotFoundError:
        hook_result = "not_configured", "Codex hook file is absent."
    except (OSError, ValueError):
        hook_result = "fail", "Codex hook file cannot be read safely or has invalid structure."
    try:
        text = read_bytes(home / "config.toml").decode("utf-8")
        server = _codex_server(text)
        if server is None:
            cfg_result = "not_configured", "Codex configuration does not name the memory server."
        elif isinstance(server, dict) and server.get("enabled") is False:
            cfg_result = "warn", "Codex memory server is disabled in its configuration."
        elif (
            not isinstance(server, dict)
            or not isinstance(server.get("args"), list)
            or not server["args"]
        ):
            cfg_result = "warn", "Codex memory server command or arguments are incomplete."
        else:
            args = server["args"]
            if not all(isinstance(arg, str) for arg in args) or not isinstance(
                server.get("command"), str
            ):
                raise ValueError("invalid server arguments")
            script = Path(args[0]).expanduser()
            if not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", Path(server["command"]).name):
                cfg_result = "warn", "Codex memory server launcher cannot be verified statically."
            elif script.name == "remote_bridge.py" and script.is_absolute():
                cfg_result = _codex_remote(script, args, routes)
            elif (
                script.name == "recall_mcp.py"
                and script.is_absolute()
                and server.get("env", {}).get("NOBLIVION_MCP_REQUIRE_CAPABILITY") == "1"
            ):
                cfg_result = "pass", "Codex memory server uses required-capability mode."
            else:
                cfg_result = (
                    "warn",
                    "Codex memory server routing or required-capability mode is unverified.",
                )
    except FileNotFoundError:
        cfg_result = "not_configured", "Codex configuration file is absent."
    except (OSError, ValueError, TypeError, AttributeError):
        cfg_result = "fail", "Codex configuration cannot be read safely."
    return hook_result, cfg_result


def _codex_scope(env: Mapping[str, str]) -> tuple[str | None, Path | None, str]:
    """Match the adapter's longest explicit workspace prefix, without executing it."""
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    try:
        cfg = _json_file(home / "noblivion" / "config.json")
        mappings = cfg.get("project_mappings", [])
        if not isinstance(mappings, list) or len(mappings) > MAX_ITEMS:
            raise ValueError("mapping limit or shape")
        cwd = os.path.normpath(str(Path.cwd()))
        selected = None
        longest = -1
        for mapping in mappings:
            if not isinstance(mapping, dict):
                continue
            workspace = mapping.get("workspace")
            root = mapping.get("root")
            namespace = mapping.get("namespace")
            folder = mapping.get("memory_dir")
            if not all(
                isinstance(v, str) and v and "\0" not in v
                for v in (workspace, root, namespace, folder)
            ):
                continue
            workspace = os.path.normpath(workspace)
            if not os.path.isabs(workspace) or not os.path.isabs(folder):
                continue
            if (cwd == workspace or cwd.startswith(workspace.rstrip(os.sep) + os.sep)) and len(
                workspace
            ) > longest:
                selected = (root, Path(folder), "pass")
                longest = len(workspace)
        return selected or (None, None, "not_configured")
    except FileNotFoundError:
        return None, None, "not_configured"
    except (OSError, ValueError, RecursionError):
        return None, None, "fail"


def diagnose(
    *,
    data_dir: Path | None = None,
    root: str | None = None,
    timeout: float = 1.0,
    env: Mapping[str, str] | None = None,
) -> dict:
    if not math.isfinite(timeout) or not 0.05 <= timeout <= 2:
        raise ValueError("timeout outside diagnostic bounds")
    env = dict(os.environ if env is None else env)
    folder = Path(data_dir).expanduser() if data_dir is not None else config.data_dir(env)
    checks = {}

    def put(key: str, result: tuple[str, str]):
        checks[key] = {"status": result[0], "message": result[1]}

    put("data_dir", _mode(folder, directory=True))
    for key, filename, optional in (
        ("database_mode", config.DB_FILE, False),
        ("token_mode", config.TOKEN_FILE, False),
        ("wal_mode", config.DB_FILE + "-wal", True),
        ("shm_mode", config.DB_FILE + "-shm", True),
    ):
        put(key, _mode(folder / filename, optional=optional))
    put("venv", _presence(folder / "venv", directory=True))
    put("install_stamp", _presence(config.install_stamp(folder)))
    put("filesystem", _filesystem(folder, timeout))
    cfg_path = (
        Path(env["NOBLIVION_CONFIG"]).expanduser()
        if env.get("NOBLIVION_CONFIG", "").strip()
        else folder / "config.json"
    )
    cfg = {}
    try:
        cfg = _json_file(cfg_path)
        leaves = _leaves(cfg)
        put(
            "config_syntax",
            ("pass", "Configuration is a valid JSON object within diagnostic limits."),
        )
    except FileNotFoundError:
        leaves = {}
        put("config_syntax", ("not_configured", "Configuration file is absent; defaults apply."))
    except (OSError, ValueError, RecursionError):
        leaves = {}
        cfg = {}
        put("config_syntax", ("fail", "Configuration cannot be read safely or is invalid."))
    unknown = bool(leaves.keys() - KNOWN_KEYS)
    put(
        "config_unknown_keys",
        ("warn", "Configuration contains ignored unknown keys.")
        if unknown
        else ("pass", "No unknown configuration keys were found."),
    )
    invalid = any(not _valid(k, v) for k, v in leaves.items() if k in KNOWN_KEYS)
    put(
        "config_values",
        ("fail", "Configuration contains invalid values that may fall back to defaults.")
        if invalid
        else ("pass", "Checked configuration values are valid."),
    )
    invalid_env = any(not _valid(k, env[e]) for e, k in ENV_KEYS.items() if env.get(e, "").strip())
    put(
        "environment_values",
        ("fail", "Environment contains invalid setting values.")
        if invalid_env
        else ("pass", "Checked environment setting values are valid."),
    )
    overrides = any(
        e in env and k in leaves and (bool(env[e].strip()) or k in _SWITCH_KEYS)
        for e, k in ENV_KEYS.items()
    )
    put(
        "environment_precedence",
        ("pass", "Environment settings override configuration values.")
        if overrides
        else ("pass", "No environment override of a configuration value was found."),
    )
    backend = config._choice(
        config._env_or_cfg(env, cfg, "NOBLIVION_EMBED_BACKEND", "embedding.backend"),
        _CHOICES["embedding.backend"],
        "fastembed",
    )
    put(
        "model_cache",
        _presence(folder / "models", directory=True)
        if backend == "fastembed"
        else ("not_configured", "Selected embedding backend does not use the local model cache."),
    )
    url = (
        config._env_or_cfg(env, cfg, "NOBLIVION_OLLAMA_URL", "embedding.ollama_url")
        or "http://127.0.0.1:11434"
    )
    url_result = "pass", "Embedding endpoint is a literal loopback HTTP endpoint."
    try:
        parsed = urlsplit(url) if isinstance(url, str) else None
        if (
            parsed is None
            or parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("unsafe endpoint")
        _ = parsed.port
        if parsed.hostname.lower() == "localhost":
            url_result = (
                "warn",
                "Localhost may select an unsupported listener; use a literal loopback address.",
            )
        elif not ipaddress.ip_address(parsed.hostname).is_loopback:
            url_result = (
                "warn",
                "Embedding endpoint is remote; check remote permission and consent before use.",
            )
    except (ValueError, TypeError):
        url_result = "fail", "Embedding endpoint is unsafe or is not a literal IP address."
    put(
        "embedding_url",
        url_result
        if backend == "ollama"
        else ("not_configured", "Ollama embedding endpoint is not selected."),
    )
    raw_dirs = env.get("NOBLIVION_MEMORY_DIRS", "").strip()
    raw_cfg_dirs = config.lookup(cfg, "memory_dirs")
    dirs = (
        raw_dirs.split(":", MAX_ITEMS)
        if raw_dirs
        else raw_cfg_dirs[: MAX_ITEMS + 1]
        if isinstance(raw_cfg_dirs, list)
        else ()
    )
    paths = [Path(p).expanduser() for p in dirs if isinstance(p, str) and p.strip()]
    for key in ("NOBLIVION_MEMORY_DIR", "NOBLIVION_RECALL_MEMORY_DIR"):
        if env.get(key, "").strip():
            paths.append(Path(env[key]).expanduser())
    extra = config.global_memory_dir(env, cfg)
    if extra is not None:
        paths.append(extra)
    current = root or env.get("NOBLIVION_RECALL_ROOT")
    scoped = env.get("NOBLIVION_RECALL_MEMORY_DIR") or env.get("NOBLIVION_MEMORY_DIR")
    if not current and scoped:
        current = Path(scoped).expanduser().parent.name
    mapping_status = "not_configured"
    if not current:
        current, mapped_folder, mapping_status = _codex_scope(env)
        if mapped_folder is not None:
            paths.append(mapped_folder)
    missing = len(paths) > MAX_ITEMS or any(not p.is_dir() for p in paths)
    put(
        "memory_folders",
        ("warn", "Configured memory folders are missing or exceed diagnostic limits.")
        if missing
        else (
            ("pass", "Configured memory folders exist.")
            if paths
            else (
                "not_configured",
                "No explicit memory folders are configured; automatic discovery is not scanned.",
            )
        ),
    )
    matched = any(p.parent.name == current and p.is_dir() for p in paths) if current else False
    root_result = (
        ("pass", "Current root has a configured memory folder.")
        if matched
        else (
            ("warn", "Current root has no existing configured memory folder.")
            if current
            else ("not_configured", "Current root cannot be derived from explicit settings.")
        )
    )
    if not current and mapping_status == "fail":
        root_result = (
            "fail",
            "Codex project mappings cannot be read safely or exceed diagnostic limits.",
        )
    put("current_root", root_result)
    put("health", _health(folder, timeout))
    metrics = {}
    schema, foreign = _database(folder / config.DB_FILE, timeout, metrics=metrics)
    put("database_schema", schema)
    put("database_foreign_keys", foreign)
    put("database_size", _database_size(folder / config.DB_FILE))
    put("learning_jobs", metrics["learning_jobs"])
    hooks, codex_cfg = _codex(env)
    put("codex_hooks", hooks)
    put("codex_config", codex_cfg)
    checks = {k: checks[k] for k in CHECK_KEYS}
    statuses = {c["status"] for c in checks.values()}
    code = 2 if "unavailable" in statuses else 1 if statuses & {"warn", "fail"} else 0
    return {
        "schema_version": 1,
        "status": "unavailable" if code == 2 else "findings" if code else "healthy",
        "exit_code": code,
        "checks": checks,
    }


def duplicate_pairs(
    *,
    data_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    min_cosine: float | None = None,
) -> dict:
    """Pairs of notes that say nearly the same, from the vectors in the store (NOBLIVION-156).

    A local read of the database: no judge, no network call and no paid call, whatever
    ``dedup.judge`` says. The pair names are note file names, so this part of the report
    is opt-in (``--duplicates``). Returns ``{"status", "min_cosine", "count", "pairs"}``;
    ``status`` is ``unavailable`` when the database, the vectors or numpy cannot be read."""
    from noblivion import dedup, embedding

    env = dict(os.environ if env is None else env)
    cosine = dedup.DUPLICATE_COSINE if min_cosine is None else min_cosine
    out: dict = {"status": "unavailable", "min_cosine": cosine, "count": 0, "pairs": []}
    folder = Path(data_dir).expanduser() if data_dir is not None else config.data_dir(env)
    path = folder / config.DB_FILE
    if not path.is_file() or path.is_symlink():
        return out
    try:
        settings = config.load_settings(env)
        conn = db.open_db(path, allow_migrate=False)
        try:
            found = dedup.duplicate_pairs(
                conn, settings.namespace, embedding.load_embedding_settings(env).model_id,
                min_cosine=cosine,
            )  # fmt: skip
        finally:
            conn.close()
    except (OSError, ValueError, RuntimeError, ImportError, sqlite3.Error, db.SchemaError):
        return out
    out.update(
        status="warn" if found else "pass",
        count=len(found),
        pairs=[
            {"root": c.root, "a": c.path_a, "b": c.path_b, "cosine": round(c.cosine, 4)}
            for c in found[:MAX_ITEMS]
        ],
    )
    return out


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "doctor: invalid arguments; use --help.\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Parser(prog="noblivion doctor", description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--root")
    parser.add_argument(
        "--duplicates",
        action="store_true",
        help="also list pairs of notes at cosine 0.92 or more (local; no paid call)",
    )
    parser.add_argument(
        "--timeout", type=float, default=1.0, help="Per-check limit in seconds (0.05 to 2)."
    )
    args = parser.parse_args(join_root(sys.argv[1:] if argv is None else argv))
    if not math.isfinite(args.timeout) or not 0.05 <= args.timeout <= 2:
        parser.error("timeout outside range")
    try:
        report = diagnose(data_dir=args.data_dir, root=args.root, timeout=args.timeout)
    except (OSError, ValueError, RuntimeError):
        report = {
            "schema_version": 1,
            "status": "unavailable",
            "exit_code": 2,
            "checks": {
                k: {"status": "unavailable", "message": "Diagnostic check is unavailable."}
                for k in CHECK_KEYS
            },
        }
    if args.duplicates:
        report["duplicates"] = duplicate_pairs(data_dir=args.data_dir)
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        for key, item in report["checks"].items():
            print(f"{key}: {item['status']}: {item['message']}")
        if args.duplicates:
            dup = report["duplicates"]
            if dup["status"] == "unavailable":
                print("duplicate_pairs: unavailable: The vectors could not be read.")
            else:
                print(
                    f"duplicate_pairs: {dup['status']}: {dup['count']} pairs at cosine "
                    f"{dup['min_cosine']:.2f} or more."
                )
                for pair in dup["pairs"]:
                    print(f"  {pair['cosine']:.3f} {pair['root']}: {pair['a']} <> {pair['b']}")
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
