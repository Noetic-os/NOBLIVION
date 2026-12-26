<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# Diagnose memory and explain recall

Activate the installed store virtual environment from the same plugin revision
as the hooks, then run:

```sh
python -m noblivion doctor --json --root YOUR_ROOT
python -m noblivion explain 'your prompt' --json --root YOUR_ROOT
```

Set `NOBLIVION_DATA_DIR` or pass `--data-dir` for a non-default store. `--root`
selects the memory root, not an arbitrary filesystem search. A Claude Code root is a
folder slug and starts with a dash (`--root -home-alice`); `doctor`, `explain` and
`learning` accept it with or without the equals sign. In Codex, the
current workspace mapping in `CODEX_HOME/noblivion/config.json` can supply the
root and memory folder. The diagnostic does not guess another project's root.
The namespace follows the configured store or `--namespace`.

## Doctor

`doctor` checks runtime files, private file modes, the installed environment,
model cache presence, authenticated health, schema objects, foreign keys,
filesystem risks, configuration keys and values, environment precedence,
embedding URL, selected memory folders, and Codex hook and MCP entries. A model
cache check verifies presence, not model quality or successful inference.

Each check reports `pass`, `warn`, `fail`, `unavailable`, or `not_configured`.
An unavailable check is not a successful check. Exit status is 0 when there
are no findings, 1 for warnings or failures, and 2 when a required inspection
is unavailable. An unset optional integration is `not_configured`.

Doctor reads bounded files and probes only the configured store at literal
`127.0.0.1`, with a nonce proof of store identity. It does not start, restart,
repair, migrate, download models, or call an embedding provider. It reports
fixed messages instead of settings values, tokens, note contents or private
paths. On an unknown filesystem it reports the check as unavailable rather
than claiming that SQLite WAL is safe on a network mount.

Doctor can check the database while the store runs. It then reads the live
write-ahead log (WAL) and changes no file size. The checks are unavailable when
a WAL has data but its `-shm` file is missing, and when a rollback journal has
data, because a read could then change files or report stale data. Doctor does
not force a checkpoint or stop the store. In these cases, run it again against
a safely obtained checkpointed copy.

### Duplicate notes

`doctor --duplicates` adds a list of note pairs whose stored vectors have a cosine of
0.92 or more, nearest first (at most 256 pairs), and a count. It reads the vectors in the
database on this host. It sends no text, calls no judge and spends nothing, whatever
`dedup.judge` is set to, and it changes no file. The pair names are note file names, so
the list is off unless you ask for it. It does not change the exit status. With `--json`
the list is `duplicates` in the report. If a pair is a real copy, `noblivion dedup pairs
--min-cosine 0.92` shows the same pairs, and `noblivion dedup plan` starts the merge with
the usual consent. Run it once a week and note the count to see the trend.

## Explain

By default, `explain` ranks the selected root's indexed notes with keyword
scoring and passes the candidates through the actual recall hook filters.
It reports candidate IDs, scores, initial and final ranks, and removal reasons
such as hygiene, relevance floor, missing rule, top-k or character cap. Note
text, paths, titles and the supplied prompt are omitted from the output.
The explanation does not update recall caches, shown sets, logs, feedback or
SQLite. Memory-use controls apply, including conservative handling when the
current session identity is unknown.

This is a bounded keyword explanation, not a prediction of hybrid semantic
ranking. Cosine scores are unavailable in the default mode; the hook correctly
skips a cosine floor for keyword candidates. At most 200 retrieved candidates
are considered, and the hook's configured retrieval depth can narrow that
list. Unindexed notes and another session's shown state are not inspected.
The result includes explicit coverage and scoring limitations. It fails with
exit status 2 when the root, database, schema, installed hook, or time budget
cannot be inspected. Memory use disabled for the scope returns status 1.

### Hub notes

A note that the prompt hook shows in more than half of the sessions of the last days costs its
characters on every prompt. In `MEMORY.md` it costs them once per session. List these notes:

```sh
python -m noblivion explain --hubs [--json]
```

The command reads the hub counts of the hook (`hub-stats.json`) and nothing else. It needs no
prompt, writes nothing and never edits `MEMORY.md` or another index: moving a note there is your
choice. Unlike a recall explanation, its output names the notes. With fewer than 10 sessions in
the window, or with `recall.hub_days` set to 0, it lists none and says why.

For scores from an **already running** store, opt in explicitly:

```sh
python -m noblivion explain 'your prompt' --root YOUR_ROOT --live --json
```

`--live` authenticates that store before sending the prompt and may call its
configured embedding provider under the existing consent policy. It never
starts a store or changes consent. An empty store answer can mean no matches
or a store privacy refusal; it does not prove that no matching notes exist.
No session identity is invented to bypass a privacy control. The default
mode makes no provider calls. Both modes use a 3 second deadline by default;
`--timeout` accepts 0.1 through 10 seconds. Large or changing offline databases
are reported as unavailable instead of producing incomplete health claims.
