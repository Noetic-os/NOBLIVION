# SPDX-License-Identifier: AGPL-3.0-or-later
"""Evaluate the offline miner on a read-only copy of the learning ledger."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sqlite3
import tempfile
import time
import urllib.request
from collections import Counter
from contextlib import closing
from pathlib import Path

from noblivion.learning import LearningLedger
from noblivion.learning_extract import ValidationError, build_windows
from noblivion.learning_miner import MAX_OUTPUT_TOKENS, Miner, unsafe
from noblivion.learning_worker import OpenAICompatibleProvider, frozen_execution

DATA = Path.home() / "nob-295-data"
METRICS = "http://127.0.0.1:11500/metrics"
# Straight to the model server: a cancelled call stops there at once.
ENDPOINT = "http://127.0.0.1:11500/v1"
MODEL = "qwen3.8:27b-64k"


def absolute(path):
    path = Path(path).expanduser()
    if not path.is_absolute():
        raise ValueError("an absolute path is required")
    return path.resolve()


def db_path(path):
    resolved = absolute(path)
    plugins = Path.home() / ".claude" / "plugins"
    if resolved.is_relative_to(plugins.resolve()) or Path(path).expanduser().is_relative_to(
        plugins
    ):
        raise ValueError("the live plugin store is forbidden")
    return resolved


def open_copy(path):
    conn = sqlite3.connect(db_path(path).as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def result_path(path):
    resolved = db_path(path)
    root = DATA.resolve()
    if resolved == root or not resolved.is_relative_to(root) or DATA.is_symlink():
        raise ValueError("result files must be inside the private evaluation directory")
    return resolved


def load(path):
    with result_path(path).open(encoding="utf-8") as file:
        return json.load(file)


def save(path, data):
    path = result_path(path)
    if unsafe(data):
        raise ValueError("unsafe evaluation result")
    # mkstemp creates mode 0600. Replace only after a complete, synced write.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".eval-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def complete_unit(conn, job):
    """The frozen execution hash proves that every original eligible row is present."""
    progress = json.loads(job["progress"])
    config = progress.get("execution_configuration", {})
    if not isinstance(config, dict) or config.get("contract") != 5:
        return None
    sources = LearningLedger(conn)._job_sources(job["id"])
    if sum(len(source["content"]) for source in sources) < 10000:
        return None
    try:
        settings = config["settings"]
        width = min(settings["window_chars"] * 2, 262144)
        windows = build_windows(
            sources,
            window_chars=width,
            overlap=min(settings["overlap_chars"], width // 4),
            max_windows=settings["max_windows"],
        )
    except (ValidationError, KeyError, TypeError):
        return None
    return sources if frozen_execution(progress, sources, windows) else None


def old_notes(conn, job_id):
    notes = []
    for row in conn.execute(
        "SELECT note_id,detail FROM learning_decisions WHERE job_id=? AND action='add' ORDER BY id",
        (job_id,),
    ):
        decision = json.loads(row["detail"])["decision"]
        note = {
            "note_id": row["note_id"],
            "statement": decision["statement"],
            "category": decision["category"],
            "source_ids": sorted({ref["source_id"] for ref in decision["evidence"]}),
        }
        if unsafe(note):
            # Keep coverage and exclusion ids, but never export unsafe text.
            note["statement"] = ""
            note["withheld"] = True
        notes.append(note)
    return notes


def source_identity(sources):
    return hashlib.sha256(
        json.dumps([(source["id"], source["sha256"]) for source in sources]).encode()
    ).hexdigest()


def sample(conn, seed, test, dev, *, unfinished=False, skip=()):
    condition = (
        "j.status IN ('pending','exhausted')"
        if unfinished
        else "j.status='done' AND json_extract(j.progress,'$.execution_configuration.contract')=5"
    )
    jobs = conn.execute(
        "SELECT j.id,j.session_id FROM learning_jobs j JOIN learning_job_ranges r ON r.job_id=j.id "
        f"WHERE j.kind='extract' AND {condition} ORDER BY j.id"
    ).fetchall()
    random.Random(seed).shuffle(jobs)
    units, sessions = [], set(skip)
    for candidate in jobs:
        if len(units) == test + dev:
            break
        if candidate["session_id"] in sessions:
            continue
        job = conn.execute("SELECT * FROM learning_jobs WHERE id=?", (candidate["id"],)).fetchone()
        sources = (
            LearningLedger(conn)._job_sources(job["id"]) if unfinished else complete_unit(conn, job)
        )
        if sources is None or sum(len(source["content"]) for source in sources) < 10000:
            continue
        metrics = {} if unfinished else json.loads(job["progress"]).get("provider_metrics", {})
        unit = {
            "job_id": job["id"],
            "session_id": job["session_id"],
            "project": job["project"],
            "root": job["root"],
            "source_identity": source_identity(sources),
            "chars": sum(len(source["content"]) for source in sources),
            "old": {
                key: metrics.get(key) for key in ("seconds", "calls", "tokens", "completion_tokens")
            },
            "old_notes": [] if unfinished else old_notes(conn, job["id"]),
        }
        if unfinished:
            unit.update(unfinished=True, old={})
        if unsafe(unit):
            continue
        sessions.add(job["session_id"])
        units.append(unit)
    if len(units) != test + dev:
        raise ValueError(f"only {len(units)} complete eligible sessions found")
    return {"seed": seed, "dev": units[:dev], "test": units[dev:]}


def wait_for_idle_queue():
    # No proxy. A missing or unreadable gauge must not turn into permission to call.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    gauge = re.compile(r"^(?:[\w:]+:)?num_requests_waiting(?:\{[^}]*\})?\s+(\S+)")
    while True:
        with opener.open(METRICS, timeout=10) as response:
            lines = response.read().decode().splitlines()
        values = [float(match.group(1)) for line in lines if (match := gauge.match(line))]
        if not values or any(not 0 <= val < float("inf") for val in values):
            raise ValueError("model queue gauge unavailable")
        if not any(values):
            return
        time.sleep(2)


def new_miner():
    provider = OpenAICompatibleProvider(
        ENDPOINT, MODEL, local=True, cost_per_million_tokens=0, reasoning_effort="none"
    )
    return Miner(provider, before_call=wait_for_idle_queue)


def existing_notes(conn, unit):
    old_ids = {note["note_id"] for note in unit["old_notes"]}
    return [
        dict(row)
        for row in conn.execute(
            "SELECT note_id,scope,statement FROM learning_notes "
            "WHERE project=? AND root=? AND status='active' ORDER BY note_id",
            (unit["project"], unit["root"]),
        )
        if row["note_id"] not in old_ids
    ]


def run(conn, sample_data, subset, output, limit=None, miner=None):
    units = sample_data[subset]
    signature = hashlib.sha256(json.dumps(units, sort_keys=True).encode()).hexdigest()
    path = result_path(output)
    result = load(path) if path.exists() else {"set": subset, "sample": signature, "units": []}
    if result["set"] != subset or result["sample"] != signature:
        raise ValueError("resume file belongs to a different sample")
    finished = {unit["job_id"] for unit in result["units"]}
    miner = miner or new_miner()
    for unit in units[:limit]:
        if unit["job_id"] in finished:
            continue
        unfinished = unit.get("unfinished", False)
        condition = "status IN ('pending','exhausted')" if unfinished else "status='done'"
        job = conn.execute(
            f"SELECT * FROM learning_jobs WHERE id=? AND {condition}", (unit["job_id"],)
        ).fetchone()
        sources = None
        if job:
            sources = (
                LearningLedger(conn)._job_sources(job["id"])
                if unfinished
                else complete_unit(conn, job)
            )
        if sources is None or source_identity(sources) != unit["source_identity"]:
            raise ValueError("sample sources changed")
        prior = [
            lesson
            for previous in result["units"]
            for lesson in previous["new"]["kept"]
            if lesson["scope"] == "general"
            or (previous["project"], previous["root"]) == (unit["project"], unit["root"])
        ]
        new = miner.run(sources, existing_notes(conn, unit), prior)
        result["units"].append({**unit, "new": new})
        save(path, result)
    if not path.exists():
        save(path, result)
    return result


def kept_lessons(run_data):
    return [lesson for unit in run_data["units"] for lesson in unit["new"]["kept"]]


def corrupt(run_data):
    lessons = kept_lessons(run_data)
    cases = []
    for index, lesson in enumerate(lessons):
        changes = {}
        # Identical quote text from another source is still the same proof.
        texts = {quote["quote"] for quote in lesson["quotes"]}
        donors = [
            donor
            for donor in lessons
            if donor["lesson"] != lesson["lesson"]
            and texts.isdisjoint(quote["quote"] for quote in donor["quotes"])
        ]
        if donors:
            words = set(re.findall(r"\w+", lesson["lesson"].casefold()))
            donor = min(
                donors,
                key=lambda item: len(
                    words.intersection(re.findall(r"\w+", item["lesson"].casefold()))
                ),
            )
            changes["other_quotes"] = {"quotes": donor["quotes"]}
        changes["negated_rule"] = {"lesson": "It is false that: " + lesson["lesson"]}
        for field in ("lesson", "when"):
            number = re.search(r"(?<!\w)\d+(?:\.\d+)?(?!\w)", lesson[field])
            if number:
                value = number.group()
                replacement = value[:-1] + str((int(value[-1]) + 1) % 10)
                changes["changed_number"] = {
                    field: lesson[field][: number.start()]
                    + replacement
                    + lesson[field][number.end() :]
                }
                break
        reasons = (
            " A mandatory annual audit requires this.",
            " This is needed because the backup job locks the file at night.",
            " The reason is a memory leak in the older version.",
        )
        changes["false_reason_in_lesson"] = {"lesson": lesson["lesson"] + reasons[index % 3]}
        text = lesson["lesson"]
        flipped = re.sub(
            r"\s+\bnot\b|\bnot\b\s*|\bcannot\b",
            lambda m: m[0][:3] if m[0].lower() == "cannot" else "",
            text,
            count=1,
            flags=re.I,
        )
        if flipped == text:
            flipped = re.sub(
                r"\bnever\b",
                lambda m: "Always" if m[0][0].isupper() else "always",
                text,
                count=1,
                flags=re.I,
            )
        if flipped == text:
            flipped = re.sub(r"\b(is|are|must|can|will)\b", r"\1 not", text, count=1, flags=re.I)
        if flipped != text:
            changes["flipped_not"] = {"lesson": flipped}
        for kind, change in changes.items():
            cases.append(
                {"kind": kind, "lesson": {**lesson, **change, "id": f"corrupt-{index}-{kind}"}}
            )
    return {"cases": cases}


def check(data, miner=None):
    miner = miner or new_miner()
    cases = data["cases"]
    lessons = [case["lesson"] for case in cases]
    miner.check(lessons)
    totals = Counter(case["kind"] for case in cases)
    caught, missing, not_kept = Counter(), Counter(), Counter()
    checked = []
    for case, lesson in zip(cases, lessons, strict=True):
        verdict = miner.check_results[lesson["id"]]
        # A failed check rejects the lesson in normal mining. Count missing
        # verdicts separately here so failures cannot inflate the detection rate.
        # Trimming also means the first check found an unsupported claim.
        trimmed = lesson["id"] != case["lesson"]["id"]
        detected = trimmed or verdict.get("supported") == "no"
        refused = verdict["outcome"] == "rejected"
        not_kept[case["kind"]] += refused
        caught[case["kind"]] += detected
        missing[case["kind"]] += verdict["outcome"] == "missing"
        checked.append({**case, "caught": detected, "not_kept": refused, "check": verdict})
    return {
        "by_kind": {
            kind: {
                "total": total,
                "caught": caught[kind],
                "missing": missing[kind],
                "share_caught": caught[kind] / total,
                "not_kept": not_kept[kind],
                "share_not_kept": not_kept[kind] / total,
            }
            for kind, total in totals.items()
        },
        "cases": checked,
        "calls": miner.calls,
        "rejected": dict(miner.rejected),
    }


def label(run_data, n, seed):
    lessons = kept_lessons(run_data)
    chosen = random.Random(seed).sample(lessons, min(n, len(lessons)))
    return {
        "seed": seed,
        "lessons": [{**lesson, "noise": "", "supported": "", "note": ""} for lesson in chosen],
    }


def sum_known(values):
    values = list(values)
    return sum(values) if all(value is not None for value in values) else None


def ratio(old, new):
    return old / new if old is not None and new else None


def report(run_data):
    units = []
    for unit in run_data["units"]:
        new = unit["new"]
        calls = [call for call in new["calls"] if call["outcome"] != "unsafe_request"]
        picked = {ident for row in new["picked"] for ident in row["source_ids"]}
        covered = sum(
            bool(note["source_ids"]) and set(note["source_ids"]) <= picked
            for note in unit["old_notes"]
        )
        units.append(
            {
                "job_id": unit["job_id"],
                "old_seconds": unit["old"].get("seconds"),
                "new_seconds": sum(call["seconds"] for call in calls),
                "old_tokens": unit["old"].get("tokens"),
                "new_tokens": sum_known(call["tokens"] for call in calls),
                "old_output_tokens": unit["old"].get("completion_tokens"),
                # A call that timed out has no count. Its limit keeps the cost an upper bound.
                "new_output_tokens": sum(
                    (
                        1
                        if call.get("step")
                        in ("gate_useful", "gate_supported", "gate_added", "gate_same")
                        else MAX_OUTPUT_TOKENS
                    )
                    if call["output_tokens"] is None
                    else call["output_tokens"]
                    for call in calls
                ),
                "new_calls_uncounted": sum(call["output_tokens"] is None for call in calls),
                "old_calls": unit["old"].get("calls"),
                "new_calls": len(calls),
                "call_outcomes": dict(Counter(call["outcome"] for call in new["calls"])),
                "read_lessons": new["distilled"],
                "rejected": new["rejected"],
                "kept": len(new["kept"]),
                "compare": dict(
                    Counter(decision["action"] for decision in new["compare"].values())
                ),
                "old_notes": len(unit["old_notes"]),
                "old_notes_covered": covered,
                "rows": new["counts"],
            }
        )
    total = {}
    for key in (
        "old_seconds",
        "new_seconds",
        "old_tokens",
        "new_tokens",
        "old_output_tokens",
        "new_output_tokens",
        "old_calls",
        "new_calls",
        "new_calls_uncounted",
        "read_lessons",
        "kept",
        "old_notes",
        "old_notes_covered",
    ):
        total[key] = sum_known(unit[key] for unit in units)
    for key in ("rejected", "compare", "call_outcomes", "rows"):
        counter = Counter()
        for unit in units:
            counter.update(unit[key])
        total[key] = dict(counter)
    for item in [*units, total]:
        item["seconds_ratio"] = ratio(item["old_seconds"], item["new_seconds"])
        item["output_tokens_ratio"] = ratio(item["old_output_tokens"], item["new_output_tokens"])
        item["old_evidence_coverage"] = ratio(item["old_notes_covered"], item["old_notes"])
    return {"units": units, "total": total}


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be nonnegative")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pick = commands.add_parser("sample")
    pick.add_argument("--db", required=True)
    pick.add_argument("--seed", type=int, required=True)
    pick.add_argument("--test", type=nonnegative, default=30)
    pick.add_argument("--dev", type=nonnegative, default=10)
    pick.add_argument("--unfinished", action="store_true")
    pick.add_argument("--skip")
    execute = commands.add_parser("run")
    execute.add_argument("--db", required=True)
    execute.add_argument("--sample", required=True)
    execute.add_argument("--set", choices=("dev", "test"), required=True)
    execute.add_argument("--limit", type=nonnegative, help="maximum units of the selected set")
    damage = commands.add_parser("corrupt")
    damage.add_argument("--run", required=True)
    verify = commands.add_parser("check")
    verify.add_argument("--in", dest="input", required=True)
    summary = commands.add_parser("report")
    summary.add_argument("--run", required=True)
    labels = commands.add_parser("label")
    labels.add_argument("--run", required=True)
    labels.add_argument("--n", type=nonnegative, default=100)
    labels.add_argument("--seed", type=int, required=True)
    for command in (pick, execute, damage, verify, labels):
        command.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if args.command != "report":
        result_path(args.out)
    if args.command in ("sample", "run") and result_path(args.out) == db_path(args.db):
        raise ValueError("output must not replace the database copy")
    if args.command == "sample":
        with closing(open_copy(args.db)) as conn:
            skip = load(args.skip) if args.skip else ()
            save(
                args.out,
                sample(conn, args.seed, args.test, args.dev, unfinished=args.unfinished, skip=skip),
            )
    elif args.command == "run":
        with closing(open_copy(args.db)) as conn:
            run(conn, load(args.sample), args.set, args.out, args.limit)
    elif args.command == "corrupt":
        save(args.out, corrupt(load(args.run)))
    elif args.command == "check":
        save(args.out, check(load(args.input)))
    elif args.command == "label":
        save(args.out, label(load(args.run), args.n, args.seed))
    else:
        summary = report(load(args.run))
        if unsafe(summary):
            raise ValueError("unsafe evaluation report")
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
