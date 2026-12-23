# SPDX-License-Identifier: AGPL-3.0-or-later
"""The score thresholds belong to one embedding model (NOBLIVION-33).

Each threshold sits next to ``THRESHOLD_MODEL``, the model it was measured
for. The hooks cannot import the noblivion package, so this test compares the
strings: a change of ``embedding.DEFAULT_MODEL`` fails here until the
thresholds are measured again with ``tools/eval_thresholds.py``.

The rest checks the metric code of that script without a model.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from hookload import load_hook
from noblivion import db, dedup, embedding

TOOLS = Path(__file__).resolve().parent.parent / "tools"


@pytest.fixture(scope="module")
def ev():
    name = "noblivion_tool_eval_thresholds"
    spec = importlib.util.spec_from_file_location(name, TOOLS / "eval_thresholds.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("hook", ["recall_hook", "error_recall_hook"])
def test_hook_thresholds_name_the_shipped_model(hook):
    mod = load_hook(hook, f"hooktest_threshold_model_{hook}")
    assert mod.THRESHOLD_MODEL == embedding.DEFAULT_MODEL


def test_the_default_backend_has_the_model_name_that_the_index_floor_reads(tmp_path):
    # NOBLIVION-48. The store names the model of its embedder in the index
    # answer, and the hook applies its default floor only to THRESHOLD_MODEL.
    # A name in another form (with the backend in front, in another case)
    # would turn the default floor off on every default install.
    rh = load_hook("recall_hook", "hooktest_threshold_model_index_floor")
    conn = db.open_db(tmp_path / "data" / "noblivion.db", create=True)
    try:
        embedder = embedding.make_embedder(embedding.EmbeddingSettings(), conn, {})
    finally:
        conn.close()
    assert embedder is not None and embedder.model == rh.THRESHOLD_MODEL
    assert rh.index_min_score({}, embedder.model) == rh.DEFAULT_INDEX_MIN_SCORE
    assert rh.index_min_score({}, embedder.model_id) is None


def test_dedup_cosine_names_the_shipped_model():
    assert dedup.THRESHOLD_MODEL == embedding.DEFAULT_MODEL


def test_shipped_values_are_on_the_eval_grid(ev):
    rh = load_hook("recall_hook", "hooktest_threshold_model_grid_rh")
    erh = load_hook("error_recall_hook", "hooktest_threshold_model_grid_erh")
    srh = load_hook("subagent_rules_hook", "hooktest_threshold_model_grid_srh")
    current = ev.shipped(rh, erh, srh)
    assert current["recall"] in ev.RECALL_GRID
    assert current["index"] in ev.RECALL_GRID
    assert current["subagent"] in ev.RECALL_GRID
    assert current["error_recall"] in ev.RECALL_GRID
    assert current["error_local"] in ev.LOCAL_GRID
    assert current["dedup"] in ev.DEDUP_GRID


def test_eval_set_is_well_formed(ev):
    data = json.loads(ev.DATA.read_text(encoding="utf-8"))
    recall_ids = {m["id"] for m in data["recall"]["memories"]}
    dedup_ids = {m["id"] for m in data["dedup"]["memories"]}
    assert len(recall_ids) == len(data["recall"]["memories"])
    assert len(dedup_ids) == len(data["dedup"]["memories"])
    for key in ("queries", "error_queries"):
        items = data["recall"][key]
        assert any(i["expect"] for i in items) and any(not i["expect"] for i in items)
        for item in items:
            assert set(item["expect"]) <= recall_ids, item
    for a, b in data["dedup"]["duplicates"]:
        assert {a, b} <= dedup_ids and a != b
    for name in ("recall", "index", "subagent", "error_recall", "error_local", "dedup"):
        floor = data["gate"][name]
        assert 0 < floor["precision"] <= 1 and 0 < floor["recall"] <= 1


def test_task_texts_are_reported_and_the_prompt_queries_keep_the_gate(
    ev, monkeypatch, tmp_path, capsys
):
    # NOBLIVION-79. A subagent sends its task text, up to 2,000 characters, not a
    # short prompt. ``--check`` reports the floor on such texts. The subagent
    # gate was set on the prompt queries and is read from them only.
    data = json.loads(ev.DATA.read_text(encoding="utf-8"))
    memory_ids = {m["id"] for m in data["recall"]["memories"]}
    prompts = data["recall"]["queries"]
    tasks = json.loads(ev.SUBAGENT_TASKS.read_text(encoding="utf-8"))["queries"]
    assert any(t["expect"] for t in tasks) and any(not t["expect"] for t in tasks)
    assert all(set(t["expect"]) <= memory_ids for t in tasks)
    assert all(len(t["q"]) > 137 for t in tasks) and any(len(t["q"]) > 1500 for t in tasks)

    used = []
    hits = {"prompts": (4, 1, 1), "tasks": (15, 6, 14)}  # tasks: under both gate values

    class FakeStore:
        def __init__(self, *args):
            self.folders = {ev.RECALL_ROOT: tmp_path}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def measure_subagent(es, hook, queries, grid):
        used.append(queries)
        points = [ev.Point(t, *hits["tasks" if queries == tasks else "prompts"]) for t in grid]
        return points, points[0]

    def measurement(name):
        def measure(es, hook, queries, grid, **kwargs):
            points = [ev.Point(t, 1, 0, 0) for t in grid]
            return (points, points[0], points[0]) if name == "index" else points

        return measure

    monkeypatch.setattr(ev, "EvalStore", FakeStore)
    monkeypatch.setattr(ev, "dedup_cosines", lambda es: {})
    monkeypatch.setattr(ev, "measure_dedup", lambda cosines, dups, grid: [ev.Point(0.75, 1, 0, 0)])
    monkeypatch.setattr(ev, "measure_subagent", measure_subagent)
    for name in ("recall", "index", "error_recall", "error_local"):
        monkeypatch.setattr(ev, f"measure_{name}", measurement(name))

    report = tmp_path / "report.json"
    assert ev.main(["--check", "--json", str(report)]) == 0
    assert used == [prompts, tasks]
    assert "task texts, no gate" in capsys.readouterr().out
    curves = json.loads(report.read_text(encoding="utf-8"))["curves"]
    assert curves["subagent_tasks"][0]["tp"] == 15 and curves["subagent"][0]["tp"] == 4

    # The gate still holds for the prompt queries.
    hits["prompts"] = (4, 1, 3)
    assert ev.main(["--check"]) == 1
    assert "FAIL subagent: recall 0.571" in capsys.readouterr().out

    # Other data has other memories: the task texts have no label there.
    used.clear()
    other = tmp_path / "other.json"
    other.write_text(json.dumps(data), encoding="utf-8")
    assert ev.main(["--data", str(other)]) == 0
    assert used == [prompts]


def test_score_queries_counts_true_and_false_hits(ev):
    queries = [{"q": "a", "expect": ["x", "y"]}, {"q": "b", "expect": []}]
    got = {"a": ["x", "z"], "b": ["w"]}
    p = ev.score_queries(0.5, queries, lambda q: got[q])
    assert (p.tp, p.fp, p.fn, p.negatives_hit) == (1, 2, 1, 1)
    assert p.precision == pytest.approx(1 / 3) and p.recall == pytest.approx(0.5)


def test_score_pairs_uses_greater_or_equal(ev):
    cos = {("a", "b"): 0.8, ("a", "c"): 0.7, ("b", "c"): 0.6}
    p = ev.score_pairs(0.7, cos, {("a", "b"), ("b", "c")})
    assert (p.tp, p.fp, p.fn) == (1, 1, 1)


def test_no_hit_counts_as_full_precision(ev):
    p = ev.Point(0.9, 0, 0, 3)
    assert p.precision == 1.0 and p.recall == 0.0 and p.f1 == 0.0


def test_best_takes_the_middle_of_the_top_f1_plateau(ev):
    pts = [
        ev.Point(t, tp, fp, fn)
        for t, tp, fp, fn in [
            (0.1, 4, 4, 0),
            (0.2, 4, 0, 0),
            (0.3, 4, 0, 0),
            (0.4, 4, 0, 0),
            (0.5, 2, 0, 2),
        ]
    ]
    assert ev.best(pts).threshold == 0.3
    assert ev.best(pts[:3]).threshold == 0.2  # two middles: the lower one


def test_check_reports_a_value_under_its_floor(ev):
    results = {"recall": [ev.Point(0.5, 3, 1, 1)]}
    gate = {"recall": {"precision": 0.7, "recall": 0.8}}
    failures = ev.check(results, {"recall": 0.5}, gate)
    assert len(failures) == 1 and "recall: recall 0.750" in failures[0]
    assert ev.check(results, {"recall": 0.5}, {"recall": {"precision": 0.7, "recall": 0.7}}) == []


def test_check_shipped_config_reports_a_floor_that_does_not_reach_the_path(ev):
    curve = [ev.Point(0.5, 9, 30, 0, 4), ev.Point(0.6, 7, 2, 2, 1)]
    assert ev.check_shipped_config(curve, 0.6, ev.Point(0.6, 7, 2, 2, 1)) == []
    # The path ran with no floor: more rows than the shipped floor lets through.
    failures = ev.check_shipped_config(curve, 0.6, ev.Point(0.6, 9, 60, 0, 5))
    assert len(failures) == 1 and "(9, 60, 0, 5), not (7, 2, 2, 1)" in failures[0]
    named = ev.check_shipped_config(curve, 0.6, ev.Point(0.6, 9, 60, 0, 5), "subagent")
    assert len(named) == 1 and named[0].startswith("subagent: ")


def test_index_status_is_the_log_status_of_one_session(ev, tmp_path):
    assert ev.index_status(tmp_path, "eval-1") == ""  # no log: the call left no line
    (tmp_path / "recall.log").write_text(
        "2026-01-01T00:00:00+00:00 event=UserPromptSubmit session=eval-1 hits=2 chars=90 ms=7"
        " ok:joined36of36:floor2of36\n"
        "2026-01-01T00:00:01+00:00 event=UserPromptSubmit session=eval-2 hits=0 chars=0 ms=9"
        " fail:timeout\n",
        encoding="utf-8",
    )
    assert ev.index_status(tmp_path, "eval-1") == "ok:joined36of36:floor2of36"
    assert ev.index_status(tmp_path, "eval-2") == "fail:timeout"
    assert ev.index_status(tmp_path, "eval-3") == ""


def test_the_local_error_floor_meets_its_gate_on_the_eval_set(ev, tmp_path):
    # NOBLIVION-48. The default error recall mode is ``local``. Its floor needs
    # no model, so every test run measures it on the eval set.
    erh = load_hook("error_recall_hook", "hooktest_threshold_model_local")
    assert erh.DEFAULT_MODE == "local"
    data = json.loads(ev.DATA.read_text(encoding="utf-8"))
    ev.write_memories(tmp_path, data["recall"]["memories"])
    points = ev.measure_error_local(tmp_path, erh, data["recall"]["error_queries"])
    assert [p.threshold for p in points] == ev.LOCAL_GRID
    current = {"error_local": float(erh.LOCAL_MIN_SCORE)}
    assert ev.check({"error_local": points}, current, data["gate"]) == []
    # The decision rule of the other thresholds: the best F1, the middle of
    # the grid values that share it.
    assert ev.best(points).threshold == erh.LOCAL_MIN_SCORE
