# SPDX-License-Identifier: AGPL-3.0-or-later
"""NOBLIVION-142, NOBLIVION-61. The code default of each shipped recall setting equals
``config/config.default.json``, so a hook that runs with no such key in
``config.json`` behaves like a new install."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "hooks"
SHIPPED = json.loads((ROOT / "config" / "config.default.json").read_text())["recall"]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"t142_{name}", HOOKS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _empty_env(tmp_path: Path) -> dict:
    """An env with no recall variable and a config file that holds nothing."""
    (tmp_path / "config.json").write_text("{}")
    return {"NOBLIVION_CONFIG": str(tmp_path / "config.json")}


def test_recall_hook_defaults_equal_the_shipped_config(tmp_path):
    env = _empty_env(tmp_path)
    recall = _load("recall_hook")
    assert recall.rules_only(env) is bool(SHIPPED["rules_only"])
    assert recall.prompt_rows(env) == SHIPPED["prompt_rows"]


def test_label_rows_default_equals_the_shipped_config(tmp_path):
    assert _load("label_rows").rules_only(_empty_env(tmp_path)) is bool(SHIPPED["rules_only"])


def test_hub_window_default_equals_the_shipped_config(tmp_path):
    assert _load("hub_stats").window_days(_empty_env(tmp_path)) == SHIPPED["hub_days"]


def test_a_set_value_still_wins_over_the_default(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"recall": {"rules_only": 0, "prompt_rows": 0, "hub_days": 0}}))
    env = {"NOBLIVION_CONFIG": str(cfg)}
    recall = _load("recall_hook")
    assert recall.rules_only(env) is False
    assert recall.prompt_rows(env) == 0
    assert _load("hub_stats").window_days(env) == 0
    env2 = {**env, "NOBLIVION_RECALL_PROMPT_ROWS": "8", "NOBLIVION_RECALL_RULES_ONLY": "1"}
    assert recall.prompt_rows(env2) == 8
    assert recall.rules_only(env2) is True


READERS = {
    "NOBLIVION_RECALL_INDEX": "index_mode",
    "NOBLIVION_RECALL_INDEX_APPLY": "index_apply",
    "NOBLIVION_RECALL_INDEX_DROP_NO_RULE": "index_drop_no_rule",
    "NOBLIVION_RECALL_INDEX_HYGIENE": "index_hygiene",
    "NOBLIVION_RECALL_INDEX_MAX_CHARS": "index_cap",
    "NOBLIVION_RECALL_INDEX_QUERY_CHARS": "index_query_chars",
    "NOBLIVION_RECALL_INDEX_RERANK": "index_rerank",
    "NOBLIVION_RECALL_INDEX_ROW_DEDUPE": "index_row_dedupe",
    "NOBLIVION_RECALL_INDEX_RULE_ROWS": "index_rule_rows",
    "NOBLIVION_RECALL_LABELS": "prompt_enabled",
    "NOBLIVION_RECALL_SHOWN_SET": "shown_set_on",
}
SWITCHES = sorted(n for n, v in SHIPPED["env"].items() if v == "1")


def _read(recall, labels, env):
    """The value of each ``recall.env`` name as the hook reads it."""
    env = recall.session_env(env, {})
    return {
        name: getattr(labels if name == "NOBLIVION_RECALL_LABELS" else recall, reader)(env)
        for name, reader in READERS.items()
    }


@pytest.fixture
def read(tmp_path):
    recall, labels = _load("recall_hook"), _load("label_rows")
    cfg = tmp_path / "config.json"

    def fn(text, **env):
        if text is not None:
            cfg.write_text(text)
        return _read(recall, labels, {"NOBLIVION_CONFIG": str(cfg), "HOME": str(tmp_path), **env})

    return fn


@pytest.mark.parametrize("text", [None, "{}", "not json", '{"recall": {"env": {}}}'])
def test_recall_env_defaults_equal_the_shipped_config(read, text):
    assert set(READERS) == set(SHIPPED["env"])
    got = read(text)
    assert got == read(json.dumps({"recall": SHIPPED}))
    assert got == {n: n in SWITCHES or int(v) for n, v in SHIPPED["env"].items()}
    assert _load("recall_hook").index_k({}) == SHIPPED["index_k"]


@pytest.mark.parametrize("name", SWITCHES)
@pytest.mark.parametrize("off", ["0", 0, False, "off", ""])
def test_a_switch_that_the_config_turns_off_stays_off(read, name, off):
    got = read(json.dumps({"recall": {"env": {name: off}}}))
    assert [n for n in SWITCHES if not got[n]] == [name]


@pytest.mark.parametrize("name", SWITCHES)
@pytest.mark.parametrize("text", [None, json.dumps({"recall": SHIPPED})])
def test_a_switch_that_the_environment_turns_off_stays_off(read, name, text):
    got = read(text, **{name: "0"})
    assert [n for n in SWITCHES if not got[n]] == [name]
