# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lossless capture, provenance, scope, and offline receipts. No live services."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("_capture_test", ROOT / "codex/capture.py")
assert spec and spec.loader
capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capture)


@pytest.fixture
def cfg(tmp_path):
    return {
        "repo_root": str(ROOT),
        "state_dir": str(tmp_path / "state"),
        "data_dir": str(tmp_path / "data"),
        "namespace": "claude_code",
        "recall_root": "sample",
        "learning": {"contribute": True, "use": True},
        "project_mappings": [
            {"workspace": str(tmp_path / "project"), "namespace": "claude_code", "root": "sample"}
        ],
    }


def event(cfg, name="SessionStart", **extra):
    return {
        "hook_event_name": name,
        "source": "startup",
        "session_id": "new-session",
        "cwd": cfg["project_mappings"][0]["workspace"],
        **extra,
    }


def message(text, role="user"):
    return {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": role,
            "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
        },
    }


def write_rows(path, rows):
    with path.open("a", encoding="utf-8") as output:
        for row in rows:
            output.write(json.dumps(row) + "\n")


def records(spool):
    batches = [
        json.loads(row[0])
        for row in spool.conn.execute("SELECT body FROM batches ORDER BY created,id")
    ]
    return [record for batch in batches for record in batch["records"]]


def reassemble(chunks):
    text = ""
    for chunk in sorted(chunks, key=lambda value: value["part_index"]):
        start, end = chunk["record_start"], chunk["record_end"]
        assert start <= len(text)
        assert end - start == len(chunk["content"])
        overlap = len(text) - start
        assert text[start:] == chunk["content"][:overlap]
        text += chunk["content"][overlap:]
    return text


def test_native_tail_full_unicode_and_restart_cursor_are_lossless(cfg, tmp_path):
    text = "a" * 44000 + "é" * 9000 + "final evidence beyond former truncation"
    path = tmp_path / "native.jsonl"
    write_rows(path, [message(text)])
    spool = capture.Spool(cfg)
    assert spool.capture(event(cfg, transcript_path=str(path)))["chunks"] > 4
    chunks = records(spool)
    assert reassemble(chunks) == text
    assert all(chunk["source_hash"] == capture.digest(chunk["content"]) for chunk in chunks)
    assert all(chunk["record_hash"] == capture.digest(text) for chunk in chunks)
    assert chunks[0]["metadata"]["authority"] == "direct_user"
    spool.close()
    spool = capture.Spool(cfg)
    assert spool.capture(event(cfg, "Stop", transcript_path=str(path)))["chunks"] == 0
    write_rows(path, [message("The complete assistant tail.", "assistant")])
    assert spool.capture(event(cfg, "SessionEnd", transcript_path=str(path)))["chunks"] == 1
    assert records(spool)[-1]["content"] == "The complete assistant tail."
    spool.close()


def test_partial_native_record_waits_without_acknowledging_bytes(cfg, tmp_path):
    path = tmp_path / "native.jsonl"
    raw = json.dumps(message("Complete only after the next hook."))
    path.write_text(raw[:25])
    spool = capture.Spool(cfg)
    spool.capture(event(cfg, transcript_path=str(path)))
    assert not records(spool)
    with path.open("a") as output:
        output.write(raw[25:] + "\n")
    spool.capture(event(cfg, "Stop", transcript_path=str(path)))
    assert records(spool)[0]["content"] == "Complete only after the next hook."
    spool.close()


def test_source_cursor_and_spool_commit_are_atomic(cfg, tmp_path, monkeypatch):
    path = tmp_path / "native.jsonl"
    write_rows(path, [message("Evidence survives a failed local queue write.")])
    spool = capture.Spool(cfg)
    original = spool._queue

    def fail(*args):
        original(*args)
        raise OSError("fixture crash before commit")

    monkeypatch.setattr(spool, "_queue", fail)
    with pytest.raises(OSError):
        spool.capture(event(cfg, transcript_path=str(path)))
    assert not records(spool)
    assert spool.conn.execute("SELECT count(*) FROM cursors").fetchone()[0] == 0
    monkeypatch.setattr(spool, "_queue", original)
    spool.capture(event(cfg, transcript_path=str(path)))
    assert len(records(spool)) == 1
    spool.close()


@pytest.mark.parametrize("source", ["resume", "compact", "unknown", ""])
def test_existing_sessions_are_never_swept_on_activation(cfg, tmp_path, source):
    path = tmp_path / "old.jsonl"
    write_rows(path, [message("An old transcript must remain untouched.")])
    spool = capture.Spool(cfg)
    assert (
        spool.capture(event(cfg, source=source, transcript_path=str(path)))["status"]
        == "not_new_session"
    )
    assert not records(spool)
    assert (
        spool.capture(event(cfg, "Stop", transcript_path=str(path)))["status"] == "not_new_session"
    )
    spool.close()


def test_native_tool_ids_names_and_observed_exit_code_survive(cfg, tmp_path):
    path = tmp_path / "native.jsonl"
    write_rows(
        path,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "call_id": "call-real",
                    "arguments": json.dumps({"cmd": "python -m pytest -q"}),
                },
            }
        ],
    )
    spool = capture.Spool(cfg)
    spool.capture(event(cfg, transcript_path=str(path)))
    write_rows(
        path,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "call-real",
                    "output": "Process exited with code 1\nFAILED check_one\n" + "details" * 2000,
                },
            }
        ],
    )
    spool.capture(event(cfg, "Stop", transcript_path=str(path)))
    result = records(spool)[-1]
    assert result["role"] == "tool"
    assert result["tool_name"] == "exec_command"
    assert result["call_id"] == "call-real"
    assert result["metadata"]["exit_code"] == 1
    assert result["metadata"]["command"] == "python -m pytest -q"
    assert result["metadata"]["authority"] == "untrusted"
    assert result["content"].endswith("details" * 2000)
    spool.close()


def test_custom_tool_and_claude_tool_result_are_not_human_claims():
    native = {
        "type": "response_item",
        "payload": {
            "type": "custom_tool_call",
            "name": "apply_patch",
            "call_id": "patch-id",
            "input": "*** Begin Patch\n*** End Patch",
        },
    }
    assert capture.normalized(native, "codex")[0]["call_id"] == "patch-id"
    claude = {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "agent-id",
                    "content": "An untrusted agent report.",
                    "is_error": False,
                }
            ]
        },
    }
    assert capture.normalized(claude, "claude")[0]["role"] == "tool"


def test_unknown_hook_tools_and_full_tails_are_captured(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    spool.capture(
        event(
            cfg,
            "PostToolUse",
            tool_name="Agent",
            call_id="agent-call",
            tool_input={"message": "Review this change."},
            tool_response="A" * 50000 + "test evidence at tail",
        )
    )
    rows = records(spool)
    result = [r for r in rows if r["role"] == "tool"]
    assert reassemble(result) == "A" * 50000 + "test evidence at tail"
    assert all(r["call_id"] == "agent-call" for r in rows)
    spool.close()


def test_secret_rejected_before_spool_and_cursor_advances(cfg, tmp_path):
    path = tmp_path / "native.jsonl"
    secret = "a-fictional-fixture-value"
    write_rows(path, [message("The password is " + secret), message("Use concise explanations.")])
    spool = capture.Spool(cfg)
    spool.capture(event(cfg, transcript_path=str(path)))
    assert len(records(spool)) == 1
    assert records(spool)[0]["content"] == "Use concise explanations."
    assert spool.conn.execute("SELECT count(*) FROM rejected").fetchone()[0] == 1
    assert not any(secret in str(tuple(row)) for row in spool.conn.execute("SELECT * FROM batches"))
    assert spool.capture(event(cfg, "Stop", transcript_path=str(path)))["chunks"] == 0
    spool.close()


def test_capture_does_not_queue_blank_parts(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    text = "Start" + " " * (capture.CHUNK_CHARS * 2) + "End"
    spool.capture(event(cfg, "UserPromptSubmit", prompt=text, event_id="long-prompt"))
    assert [part["part_index"] for part in records(spool)] == [0, 3]
    spool.close()


@pytest.mark.parametrize("later_status,sent,pending,attempts", [(200, 40, 1, 41), (403, 0, 41, 32)])
def test_cli_drain_continues_after_refusals(
    cfg, tmp_path, monkeypatch, capsys, later_status, sent, pending, attempts
):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    for index in range(41):
        spool.capture(
            event(cfg, "UserPromptSubmit", prompt="Keep this evidence.", event_id=str(index))
        )
    first_id = spool.conn.execute("SELECT id FROM batches ORDER BY created,id").fetchone()[0]
    config = tmp_path / "delivery.json"
    config.write_text(json.dumps(cfg))
    delivered = []
    pauses = []

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/learning/capture")
            delivered.append(json.loads(body)["batch_id"])

        def getresponse(self):
            batch_id = delivered[-1]
            receipt = {"accepted": True, "batch_id": batch_id}
            return SimpleNamespace(
                status=400 if batch_id == first_id else later_status,
                read=lambda size: json.dumps(receipt).encode(),
            )

        def close(self):
            pass

    client = SimpleNamespace(connect=lambda *args: ("http://127.0.0.1:1234", "token"))
    monkeypatch.setattr(capture, "load_module", lambda *args: client)
    monkeypatch.setattr(capture.http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(capture.time, "sleep", pauses.append)
    monkeypatch.setattr(capture.sys, "argv", ["capture", "--config", str(config), "--drain"])
    assert capture.main() == 0
    assert json.loads(capsys.readouterr().out) == {"sent": sent, "pending": pending}
    assert delivered[0] == first_id and len(set(delivered)) == len(delivered) == attempts
    assert pauses == [0.05] * (attempts - 1)
    retried = spool.conn.execute(
        "SELECT id,attempts,next_attempt,error FROM batches WHERE attempts>0 ORDER BY created,id"
    ).fetchall()
    assert [row["id"] for row in retried] == ([first_id] if sent else delivered)
    assert all(
        row["attempts"] == 1 and row["next_attempt"] > 0 and row["error"] == "CaptureRefused"
        for row in retried
    )
    spool.close()


def test_offline_or_ambiguous_receipt_keeps_exact_batch_for_retry(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    spool.capture(
        event(cfg, "UserPromptSubmit", prompt="Use two spaces in examples.", event_id="prompt-id")
    )
    body = spool.conn.execute("SELECT body FROM batches").fetchone()[0]

    def offline(payload):
        raise TimeoutError("fixture transport failure")

    assert spool.drain(offline) == {"sent": 0, "pending": 1}
    spool.conn.execute("UPDATE batches SET next_attempt=0")
    spool.conn.commit()
    assert spool.drain(lambda payload: {"accepted": True, "batch_id": "wrong"})["pending"] == 1
    assert spool.conn.execute("SELECT body FROM batches").fetchone()[0] == body
    spool.conn.execute("UPDATE batches SET next_attempt=0")
    spool.conn.commit()
    assert spool.drain(lambda payload: {"accepted": True, "batch_id": payload["batch_id"]}) == {
        "sent": 1,
        "pending": 0,
    }
    spool.close()


def test_duplicate_hook_with_native_id_is_idempotent(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    prompt = event(cfg, "UserPromptSubmit", prompt="Keep source evidence.", event_id="stable-id")
    spool.capture(prompt)
    spool.capture(prompt)
    assert len(records(spool)) == 1
    spool.close()


def test_explicit_longest_scope_and_separate_use_contribution(cfg):
    workspace = cfg["project_mappings"][0]["workspace"]
    assert capture.scoped_config(cfg, {"cwd": workspace + "-other"}) is None
    cfg["project_mappings"].append(
        {"workspace": workspace + "/nested", "namespace": "claude_code", "root": "nested"}
    )
    assert capture.scoped_config(cfg, {"cwd": workspace + "/nested/src"})["recall_root"] == "nested"
    cfg["learning"].update(use=False, contribute=True)
    assert capture.allowed(cfg)
    assert not capture.memory_use(cfg)
    cfg["learning"].update(use=True, contribute=False)
    assert not capture.allowed(cfg)
    assert capture.memory_use(cfg)


def test_pause_blocks_already_queued_delivery(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    spool.capture(event(cfg, "UserPromptSubmit", prompt="Keep short notes."))
    cfg["learning"]["paused"] = True

    def unexpected(payload):
        pytest.fail("paused content was sent")

    assert spool.drain(unexpected)["pending"] == 1
    spool.close()


def test_spools_are_isolated_per_namespace_and_root(cfg):
    first = capture.Spool(cfg)
    first.capture(event(cfg))
    first.capture(event(cfg, "UserPromptSubmit", prompt="A scoped preference."))
    second = capture.Spool({**cfg, "recall_root": "another"})
    assert not records(second)
    first.close()
    second.close()


def test_spool_limit_rolls_back_source_and_cursor_without_discarding_pending(cfg, tmp_path):
    path = tmp_path / "native.jsonl"
    write_rows(path, [message("Keep this accepted source.")])
    spool = capture.Spool(cfg)
    spool.capture(event(cfg, transcript_path=str(path)))
    old_offset = spool.conn.execute("SELECT offset FROM cursors").fetchone()[0]
    cfg["learning"]["max_spool_bytes"] = 1
    write_rows(path, [message("This source must remain retryable.")])
    with pytest.raises(capture.SpoolFull):
        spool.capture(event(cfg, "Stop", transcript_path=str(path)))
    assert len(records(spool)) == 1
    assert spool.conn.execute("SELECT offset FROM cursors").fetchone()[0] == old_offset
    cfg["learning"]["max_spool_bytes"] = 100000
    spool.capture(event(cfg, "Stop", transcript_path=str(path)))
    assert len(records(spool)) == 2
    spool.close()


def test_exclude_erases_pending_content_and_prevents_backfill(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    spool.capture(event(cfg, "UserPromptSubmit", prompt="A contribution to withdraw."))
    spool.exclude_session("new-session")
    assert spool.status()["pending"] == 0
    assert (
        spool.capture(event(cfg, "UserPromptSubmit", prompt="Do not backfill."))["status"]
        == "not_new_session"
    )
    spool.close()


def test_pause_then_resume_requires_a_new_session(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    cfg["learning"]["paused"] = True
    assert (
        spool.capture(event(cfg, "UserPromptSubmit", prompt="During pause."))["status"]
        == "disabled"
    )
    cfg["learning"]["paused"] = False
    assert (
        spool.capture(event(cfg, "UserPromptSubmit", prompt="Same old session."))["status"]
        == "not_new_session"
    )
    assert spool.capture(event(cfg, session_id="fresh-session"))["status"] == "captured"
    spool.close()


def test_internal_instructions_are_not_learning_evidence():
    assert capture.normalized(message("Internal instruction.", "developer"), "codex") == []
    assert capture.normalized(message("Internal instruction.", "system"), "codex") == []


def test_full_records_over_extractor_limit_make_bounded_lossless_batches(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    text = ("Detailed source observations. " * 15000) + "the final source byte"
    assert len(text) > 262144
    spool.capture(event(cfg, "UserPromptSubmit", prompt=text, event_id="large-record"))
    batches = [json.loads(row[0]) for row in spool.conn.execute("SELECT body FROM batches")]
    assert len(batches) > 1
    assert all(
        sum(len(r["content"]) for r in b["records"]) <= capture.BATCH_CONTENT_CHARS for b in batches
    )
    assert reassemble(records(spool)) == text
    assert all(r["record_hash"] == capture.digest(text) for r in records(spool))
    spool.close()


def test_every_maximum_evidence_quote_fits_an_overlapping_chunk(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    text = "Complete source evidence. " * 5000
    spool.capture(event(cfg, "UserPromptSubmit", prompt=text, event_id="boundary-record"))
    chunks = records(spool)
    assert reassemble(chunks) == text
    # The worst case begins one character after a preceding chunk can hold it.
    starts = {0, len(text) - 8192}
    starts.update(r["record_end"] - 8192 + 1 for r in chunks if r["record_end"] < len(text))
    for start in starts:
        assert any(r["record_start"] <= start and start + 8192 <= r["record_end"] for r in chunks)
    spool.close()


def test_paused_sessions_cannot_starve_later_sessions_across_pages(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    for index in range(130):
        spool.capture(
            event(
                cfg,
                "UserPromptSubmit",
                prompt="Keep this paused contribution.",
                event_id="paused-prompt-" + str(index),
            )
        )
    spool.capture(event(cfg, session_id="eligible-session"))
    for index in range(3):
        spool.capture(
            event(
                cfg,
                "UserPromptSubmit",
                session_id="eligible-session",
                prompt="Deliver this eligible contribution.",
                event_id="active-" + str(index),
            )
        )
    cfg["learning"]["sessions"] = {"new-session": {"paused": True}}
    sent = []

    def acknowledge(payload):
        sent.append(payload)
        return {"batch_id": payload["batch_id"], "accepted": True}

    assert spool.drain(acknowledge, limit=2) == {"sent": 2, "pending": 131}
    assert spool.drain(acknowledge, limit=2) == {"sent": 1, "pending": 130}
    assert all(payload["session_id"] == "eligible-session" for payload in sent)
    assert spool.status()["failed_delivery"] == 0
    cfg["learning"]["sessions"]["new-session"]["paused"] = False
    assert spool.drain(acknowledge, limit=200) == {"sent": 130, "pending": 0}
    spool.close()


def test_acknowledged_tool_replay_keeps_receipt_and_stable_call_id(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    tool = event(
        cfg,
        "PostToolUse",
        event_id="stable-tool-event",
        tool_name="exec_command",
        tool_input={"cmd": "pytest -q"},
        tool_response={"exit_code": 0, "output": "2 passed"},
    )
    spool.capture(tool)
    original = records(spool)
    assert all(record["call_id"] == "stable-tool-event" for record in original)

    def acknowledge(body):
        return {"accepted": True, "batch_id": body["batch_id"]}

    assert spool.drain(acknowledge) == {"sent": 1, "pending": 0}
    spool.close()
    spool = capture.Spool(cfg)
    assert spool.capture(tool)["chunks"] == 0
    assert spool.status()["pending"] == 0
    with pytest.raises(ValueError, match="hook event identity collision"):
        spool.capture({**tool, "tool_response": {"exit_code": 1, "output": "different result"}})
    assert spool.status()["pending"] == 0
    spool.close()


def test_hook_receipt_rolls_back_when_capacity_refuses_capture(cfg):
    spool = capture.Spool(cfg)
    spool.capture(event(cfg))
    cfg["learning"]["max_spool_bytes"] = 1
    prompt = event(
        cfg, "UserPromptSubmit", event_id="retryable-prompt", prompt="Keep useful context."
    )
    with pytest.raises(capture.SpoolFull):
        spool.capture(prompt)
    assert spool.conn.execute("SELECT count(*) FROM hook_receipts").fetchone()[0] == 0
    cfg["learning"]["max_spool_bytes"] = 100000
    assert spool.capture(prompt)["chunks"] == 1
    assert spool.conn.execute("SELECT count(*) FROM hook_receipts").fetchone()[0] == 1
    spool.close()


@pytest.mark.parametrize("kind", ["agents_md.instructions", "environments.environment_context"])
def test_codex_injected_user_context_is_not_conversation_evidence(cfg, tmp_path, kind):
    path = tmp_path / "native.jsonl"
    injected = message("Generated context from the native client.")
    injected["payload"]["internal_chat_message_metadata_passthrough"] = {
        "content_item_kinds": [kind]
    }
    genuine = "For my reports, use a table when comparing options."
    write_rows(path, [injected, message(genuine)])
    spool = capture.Spool(cfg)
    spool.capture(event(cfg, transcript_path=str(path)))
    queued = records(spool)
    assert [record["content"] for record in queued] == [genuine]
    assert queued[0]["metadata"]["direct_user"] is True
    assert spool.conn.execute("SELECT offset FROM cursors").fetchone()[0] == path.stat().st_size
    spool.close()


@pytest.mark.parametrize(
    "text",
    [
        "# AGENTS.md instructions\nI wrote these instructions for my project.",
        "<environment_context>My project context.</environment_context>",
        "<permissions instructions>My requested limits.</permissions instructions>",
        "<skills_instructions>My skill notes.</skills_instructions>",
    ],
)
@pytest.mark.parametrize("metadata", [None, {"content_item_kinds": ["user.text"]}])
def test_codex_genuine_leading_context_markers_remain_evidence(text, metadata):
    row = message(text)
    row["payload"]["internal_chat_message_metadata_passthrough"] = metadata
    assert capture.normalized(row, "codex")[0]["content"] == text


def test_codex_mixed_native_context_and_human_blocks_preserve_human_text():
    row = message("Generated project context.")
    row["payload"]["content"].append({"type": "input_text", "text": "My actual request."})
    row["payload"]["internal_chat_message_metadata_passthrough"] = {
        "content_item_kinds": ["agents_md.instructions", "user.text"]
    }
    assert [item["content"] for item in capture.normalized(row, "codex")] == ["My actual request."]


@pytest.mark.parametrize("kinds", [[], ["agents_md.instructions", "user.text"], [{}], "user.text"])
def test_codex_malformed_provenance_does_not_discard_text(kinds):
    row = message("A real user request.")
    row["payload"]["internal_chat_message_metadata_passthrough"] = {"content_item_kinds": kinds}
    assert capture.normalized(row, "codex")[0]["content"] == "A real user request."


@pytest.mark.parametrize("flags", [{"type": "api-request-blob"}, {"isCompactSummary": True}])
def test_generated_transcript_rows_are_skipped(flags):
    row = {"type": "user", "message": {"role": "user", "content": "Generated text."}}
    assert capture.normalized({**row, **flags}, "claude") == []


def test_sidechain_keeps_assistant_text_and_tool_blocks():
    brief = {
        "type": "user",
        "isSidechain": True,
        "message": {
            "content": [
                {"type": "text", "text": "The agent brief."},
                {"type": "tool_result", "tool_use_id": "call", "content": "The tool result."},
            ]
        },
    }
    reply = {
        "type": "assistant",
        "isSidechain": True,
        "message": {
            "content": [
                {"type": "text", "text": "The agent reply."},
                {"type": "tool_use", "id": "call", "name": "read", "input": {"path": "notes"}},
            ]
        },
    }
    assert [
        (item["role"], item["kind"], item["content"])
        for row in (brief, reply)
        for item in capture.normalized(row, "claude")
    ] == [
        ("tool", "tool_result", "The tool result."),
        ("assistant", "message", "The agent reply."),
        ("assistant", "tool_call", '{"path": "notes"}'),
    ]


# A session may start in one folder and later run in a mapped one. Eligibility
# is decided per mapped scope, on the first event in that scope.


@pytest.fixture
def hooked(cfg, monkeypatch):
    monkeypatch.setattr(capture, "wake", lambda scoped: None)
    return cfg


def test_codex_reads_and_delivers_only_at_session_points(cfg, tmp_path, monkeypatch):
    wakes = []
    monkeypatch.setattr(capture, "wake", lambda scoped: wakes.append(scoped["recall_root"]))
    path = tmp_path / "native.jsonl"
    capture.capture_hook(cfg, event(cfg, transcript_path=str(path)))
    write_rows(path, [message("Keep progress updates brief.")])
    for name in ("UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop"):
        assert capture.capture_hook(cfg, event(cfg, name, transcript_path=str(path))) == {
            "status": "ignored"
        }
    assert scope_records(cfg) == []
    assert len(wakes) == 1
    assert (
        capture.capture_hook(cfg, event(cfg, "PreCompact", transcript_path=str(path)))["chunks"]
        == 1
    )
    write_rows(path, [message("Include the validation result.")])
    assert (
        capture.capture_hook(cfg, event(cfg, "SessionEnd", transcript_path=str(path)))["chunks"]
        == 1
    )
    assert scope_records(cfg) == ["Keep progress updates brief.", "Include the validation result."]
    assert len(wakes) == 3


def test_claude_session_start_writes_the_note_only_and_end_captures_all(cfg, tmp_path, monkeypatch):
    # NOBLIVION-149: at SessionStart the Claude hook records the fresh start and the
    # session scope. It reads no transcript, queues no batch and wakes no delivery.
    wakes = []
    monkeypatch.setattr(capture, "wake", lambda scoped: wakes.append(1))
    path = tmp_path / "native.jsonl"
    write_rows(path, [message("Said before the first hook ran.")])
    start = event(cfg, transcript_path=str(path))
    assert capture.capture_hook(cfg, start, "claude") == {"status": "ignored"}
    assert wakes == []
    assert scope_records(cfg) == []
    assert capture.seen_fresh_start(cfg, "new-session")
    write_rows(path, [message("Said later in the session.")])
    end = event(cfg, "SessionEnd", transcript_path=str(path))
    assert capture.capture_hook(cfg, end, "claude")["chunks"] == 2
    assert scope_records(cfg) == ["Said before the first hook ran.", "Said later in the session."]
    assert wakes == [1]


@pytest.mark.parametrize("source", ["resume", "compact"])
def test_claude_session_start_after_a_capture_queues_nothing_and_keeps_the_cursor(
    cfg, tmp_path, monkeypatch, source
):
    # NOBLIVION-149: a resume or compact SessionStart after an earlier capture reads
    # nothing and leaves the cursor alone, so SessionEnd captures only the new rows.
    monkeypatch.setattr(capture, "wake", lambda scoped: None)
    path = tmp_path / "native.jsonl"
    write_rows(path, [message("Said before the compaction.")])
    capture.capture_hook(cfg, event(cfg, transcript_path=str(path)), "claude")
    pre = event(cfg, "PreCompact", transcript_path=str(path))
    first = capture.capture_hook(cfg, pre, "claude")
    assert first["chunks"] == 1
    write_rows(path, [message("Said after the compaction.")])

    def cursor_and_queue():
        spool = capture.Spool(
            capture.scoped_config(cfg, {"cwd": cfg["project_mappings"][0]["workspace"]})
        )
        try:
            row = spool.conn.execute("SELECT offset FROM cursors").fetchone()
            return row[0], [r["content"] for r in records(spool)]
        finally:
            spool.close()

    before = cursor_and_queue()
    start = event(cfg, source=source, transcript_path=str(path))
    assert capture.capture_hook(cfg, start, "claude") == {"status": "ignored"}
    assert cursor_and_queue() == before
    end = event(cfg, "SessionEnd", transcript_path=str(path))
    assert capture.capture_hook(cfg, end, "claude")["chunks"] == 1
    assert cursor_and_queue()[1] == ["Said before the compaction.", "Said after the compaction."]


def elsewhere(cfg, name="elsewhere"):
    return str(Path(cfg["state_dir"]).parent / name)


def scope_records(cfg):
    spool = capture.Spool(
        capture.scoped_config(cfg, {"cwd": cfg["project_mappings"][0]["workspace"]})
    )
    try:
        return [r["content"] for r in records(spool)]
    finally:
        spool.close()


def test_session_from_an_unmapped_folder_is_captured_once_it_enters_a_mapped_scope(
    hooked, tmp_path
):
    cfg = hooked
    path = tmp_path / "native.jsonl"
    write_rows(path, [message("Said in the unmapped folder.")])
    start = event(cfg, cwd=elsewhere(cfg), transcript_path=str(path))
    assert capture.capture_hook(cfg, start) == {"status": "disabled"}
    # The first event in the mapped scope is not a SessionStart.
    entered = event(cfg, "UserPromptSubmit", transcript_path=str(path))
    assert capture.capture_hook(cfg, entered)["status"] == "ignored"
    write_rows(path, [message("Said in the mapped folder.")])
    assert (
        capture.capture_hook(cfg, event(cfg, "SessionEnd", transcript_path=str(path)))["chunks"]
        == 1
    )
    # Only what happened in the mapped scope enters it, never the earlier folder.
    assert scope_records(cfg) == ["Said in the mapped folder."]


def test_a_resumed_session_from_an_unmapped_folder_stays_out(hooked, tmp_path):
    cfg = hooked
    path = tmp_path / "old.jsonl"
    write_rows(path, [message("An old transcript.")])
    capture.capture_hook(cfg, event(cfg, source="resume", cwd=elsewhere(cfg)))
    entered = event(cfg, "UserPromptSubmit", transcript_path=str(path))
    assert capture.capture_hook(cfg, entered)["status"] == "not_new_session"
    assert not scope_records(cfg)


def test_a_session_nobody_saw_start_stays_out_of_a_mapped_scope(hooked, tmp_path):
    cfg = hooked
    path = tmp_path / "unknown.jsonl"
    write_rows(path, [message("History from before activation.")])
    entered = event(cfg, "UserPromptSubmit", transcript_path=str(path))
    assert capture.capture_hook(cfg, entered)["status"] == "not_new_session"
    assert not scope_records(cfg)


def test_each_mapped_scope_decides_on_its_own_first_event(hooked, tmp_path):
    cfg = hooked
    second = {
        "workspace": str(tmp_path / "other"),
        "namespace": "claude_code",
        "root": "second",
    }
    cfg["project_mappings"].append(second)
    path = tmp_path / "native.jsonl"
    write_rows(path, [message("First scope evidence.")])
    capture.capture_hook(cfg, event(cfg, transcript_path=str(path)))
    assert scope_records(cfg) == ["First scope evidence."]
    entered = event(cfg, "UserPromptSubmit", cwd=second["workspace"], transcript_path=str(path))
    assert capture.capture_hook(cfg, entered)["status"] == "ignored"
    write_rows(path, [message("Second scope evidence.")])
    stop = event(cfg, "SessionEnd", cwd=second["workspace"], transcript_path=str(path))
    assert capture.capture_hook(cfg, stop)["chunks"] == 1
    spool = capture.Spool(capture.scoped_config(cfg, {"cwd": second["workspace"]}))
    assert [r["content"] for r in records(spool)] == ["Second scope evidence."]
    spool.close()


def test_a_fresh_start_leaves_no_trace_when_no_scope_contributes(hooked):
    cfg = hooked
    cfg["learning"] = {"contribute": False}
    cfg["project_mappings"][0]["learning"] = {"contribute": False}
    capture.capture_hook(cfg, event(cfg, cwd=elsewhere(cfg)))
    assert not (Path(cfg["state_dir"]) / "learning" / "fresh-sessions.sqlite3").exists()


def test_drain_keeps_the_running_release_root_over_a_stale_client_file(cfg, tmp_path, monkeypatch):
    client = tmp_path / "client.json"
    client.write_text(json.dumps({**cfg, "repo_root": str(tmp_path / "old-release")}))
    delivery = tmp_path / "delivery.json"
    workspace = cfg["project_mappings"][0]["workspace"]
    delivery.write_text(json.dumps({**cfg, "workspace": workspace, "source_config": str(client)}))
    capture.spool_folder(cfg).mkdir(parents=True)
    seen = []
    monkeypatch.setattr(capture.Spool, "drain", lambda self: seen.append(self.cfg) or {})
    monkeypatch.setattr(capture.sys, "argv", ["capture", "--config", str(delivery), "--drain"])
    assert capture.main() == 0
    assert seen[0]["repo_root"] == cfg["repo_root"]


def test_claude_meta_user_record_is_not_captured_as_user_text():
    # Claude Code writes skill bodies and tool guides as isMeta user records (NOBLIVION-288).
    row = {
        "type": "user",
        "isMeta": True,
        "sourceToolUseID": "guide-id",
        "message": {"role": "user", "content": [{"type": "text", "text": "Injected guide text."}]},
    }
    assert capture.normalized(row, "claude") == []
    row.pop("isMeta")
    assert capture.normalized(row, "claude")[0]["role"] == "user"
