<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

Background learning uses the separate, opt-in `learning.json` store file and
explicit client project mappings. See [background learning](learning.md) for
its local provider, budget, scope and independent use/contribution controls.

# Configuration

This page lists every setting. The tables come from the code. A test,
`tests/test_docs_configuration.py`, fails when the code reads a
`NOBLIVION_*` variable that this page does not name.

## Where settings come from

NOBLIVION reads each setting from the first source that has it:

1. An environment variable `NOBLIVION_*`.
2. The config file: `NOBLIVION_CONFIG`, else `<data dir>/config.json`.
3. The built-in default.

Not every setting has both an environment variable and a config key. The
tables below show which ones exist.

The config file is JSON. You can nest keys or write them with dots. These
two files mean the same:

```json
{"index": {"interval_s": 60}}
```

```json
{"index.interval_s": 60}
```

An unknown key is not an error. A bad value falls back to the default.

To set an environment variable for the hooks, put it in the `env` object
of your Claude Code `settings.json`, or export it before you start Claude
Code. The store reads the same variables when the hooks start it.

### Switches

Every on/off switch reads its value the same way. The Default column says
"on (switch)" or "off (switch)".

- `1`, `true`, `yes` or `on` turns the switch on.
- `0`, `false`, `no`, `off` or an empty value turns the switch off.
- Case and spaces around the value do not matter.
- Any other value keeps the default. A switch that is not set keeps the
  default too.
- In the config file, JSON `true` and `false` also work.

## The data dir

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_DATA_DIR` | none | `CLAUDE_PLUGIN_DATA`, else `$XDG_DATA_HOME/noblivion`, else `~/.local/share/noblivion` | The folder for the database, the token, the config, the venv, the logs and the caches. |
| `NOBLIVION_CONFIG` | none | `<data dir>/config.json` | The path of the config file. |
| `NOBLIVION_PLUGIN_KEY` | none | `noblivion@noblivion` | The plugin key that `scripts/noblivion_mcp_launcher.py` looks up in `installed_plugins.json` to find the installed server. |

`CLAUDE_PLUGIN_DATA` is set by Claude Code for an installed plugin. When a
`noblivion` command runs from the store venv, it also finds the data dir
from the install stamp in that venv.

### The session's memory folder

Every hook uses the folder Claude Code keeps auto memory in for the session:
recall, error recall, subagent rules, continuity, the guard table and the
guard hook, the memory fields hook, the memory sync hook and the stop checks.
Each hook finds it from the session's project dir, the way Claude Code does.
The project dir is `CLAUDE_PROJECT_DIR` when it is an existing absolute
folder, else the `cwd` of the hook event. Claude Code sets
`CLAUDE_PROJECT_DIR` for every hook to the folder the session started in. It
does not change when a Bash `cd` moves the session into another repository,
and Claude Code keeps its auto memory on the start folder too. So the hooks
keep reading the folder of the project you started in, not the folder of the
repository the session is in now. In a linked worktree `CLAUDE_PROJECT_DIR` is
the worktree, and step 3 gives its main checkout. `--add-dir` does not change
it. Codex does not set it, so there the event `cwd` is used.

1. `NOBLIVION_MEMORY_DIR` (or `NOBLIVION_RECALL_MEMORY_DIR`), when set.

1. `NOBLIVION_MEMORY_DIR` (or `NOBLIVION_RECALL_MEMORY_DIR`), when set.
2. `autoMemoryDirectory` from the first Claude Code settings file that sets
   it: the managed settings, the project's `.claude/settings.local.json` and
   `.claude/settings.json` in the project dir, then the user's
   `settings.json`. The value must be
   absolute or start with `~/`.
3. `<config dir>/projects/<project>/memory`. The config dir is
   `CLAUDE_CONFIG_DIR`, else `~/.claude`. The project is the main checkout of
   the git repository that holds the project dir, so a subfolder and
   every linked worktree share one folder. Outside git it is the project
   dir. Its name has every character that is not a letter or a digit
   replaced by `-`. `CLAUDE_CODE_PROJECT_DIR_NAME` replaces the name when
   `CLAUDE_CONFIG_DIR` is set.

When that folder does not exist, the recall hook writes one line to
`<data dir>/cache/memory-dir.log` for the call (rotated at 5 MB), and recall
reads no memory files. There is no home-folder default: a session in a project uses the
folder of that project, never the folder of your home folder.

The stop checks name this folder when they ask Claude to save a lesson, so a
lesson goes where recall finds it.

### The global memory folder

You can keep rules that hold in every project in one more folder. Set
`NOBLIVION_GLOBAL_MEMORY_DIR`, or the config key `global_memory_dir`, to an
absolute path (or a path that starts with `~/`). There is no default: when it
is not set, the hooks read only the project folder.

When it is set:

- The store indexes the folder and searches it in every session. Its root is
  the name of its parent folder, and the store adds that root to
  `recall.shared_roots`: to the list you set, or to the default home root
  (see "Shared roots").
- Recall, the guard table and the stop checks read the project folder and the
  global folder.
- A file of the project folder wins over a file with the same name in the
  global folder (and in any other shared root).
- A lesson saved in the global folder satisfies the stop checks too. The stop
  checks ask for the project folder.

```json
{
  "global_memory_dir": "~/claude-rules/memory"
}
```

The guard table is rebuilt at the start of each session, after a write of
a memory file, and before a guarded call when a memory file changed in
another way. A change to the global folder reaches the guard table of
another project at that project's next Bash, Edit or Write call.

### Shared Claude Code and Codex settings

Use the same absolute `NOBLIVION_DATA_DIR` for both clients. Use the same
`NOBLIVION_PROJECT` value, or one `namespace` value in their shared
`config.json`. The default namespace is `claude_code`; Codex can use it.
Use one Markdown folder for notes both clients should find. Set
`NOBLIVION_MEMORY_DIR` for each adapter, or list the folder in
`NOBLIVION_MEMORY_DIRS` or `memory_dirs` for the shared store.

```json
{
  "namespace": "my_project",
  "memory_dirs": ["/absolute/shared/memory"]
}
```

`NOBLIVION_MEMORY_DIRS` replaces the default folder list. Include existing
Claude Code folders if you still want to index them. The two clients also
need the same recall root for project scoped searches. See
[shared-memory.md](shared-memory.md) and [codex.md](codex.md).

The MCP save tool records which client wrote a note. This is provenance,
not a database namespace. It does not separate the two clients' searches.

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_SOURCE_CLIENT` | none | `claude_code` | Client name written by `noblivion_remember` into a new note. The Codex installer sets `codex`. Allowed values are `codex` and `claude_code`. |
| `NOBLIVION_MCP_REQUIRE_CAPABILITY` | none | unset | When exactly `1`, MCP recall requires a valid one-use native hook capability before reading any memory. The Codex installer sets this value, and the remote gateway enforces it. Other MCP clients retain the conservative unknown-session guard. This setting does not disable contribution. |

## Store

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_PORT` | `port` | `0` | The TCP port on `127.0.0.1`. `0` lets the system pick a free port; the store writes the real port to `store.json`, and the hooks read it from there. A fixed port fails when another program uses it. The store never moves to another port by itself. |
| `NOBLIVION_IDLE_EXIT_S` | `idle_exit_s` | `1800` | The store stops after this many seconds with no request. `0` means never. A learning job that a worker of the store holds, or a pending job that can run now within the budget, keeps the store up. |
| `NOBLIVION_INDEX_INTERVAL_S` | `index.interval_s` | `30` | Seconds between two scans of the memory folders. `0` turns the periodic scan off. |
| none | `index.delete_grace_days` | `14` | Days a deleted note stays in the database before the store removes it. |
| `NOBLIVION_LOG_LEVEL` | `log_level` | `info` | `debug`, `info`, `warning` or `error`. Only `debug` writes query text to the log. |
| `NOBLIVION_PROJECT` | `namespace` | `claude_code` | The namespace of the notes. Lower-case letters, digits and `_`. |
| `NOBLIVION_MEMORY_DIRS` | `memory_dirs` | every `<config dir>/projects/*/memory` folder, plus the `autoMemoryDirectory` of the user and managed settings | The folders the store indexes. The env var separates folders with `:`. The config key is a JSON list. The store also indexes `NOBLIVION_MEMORY_DIR` (see Guards) and `NOBLIVION_GLOBAL_MEMORY_DIR` when they are set, so the hooks and the store always use the same folders. |
| `NOBLIVION_GLOBAL_MEMORY_DIR` | `global_memory_dir` | none | The user-wide memory folder (see "The global memory folder"). Every session reads it after its project folder. |
| `NOBLIVION_BIN` | `store.bin` | `<data dir>/venv/bin/noblivion` | The `noblivion` command the hooks run to start the store. |
| `NOBLIVION_STORE_AUTOSTART` | none | on (switch) | When off, no hook starts the store. |

## Embeddings

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_EMBED_BACKEND` | `embedding.backend` | `fastembed` | `fastembed` (local), `ollama`, `openrouter` (hosted) or `none` (keyword search only). |
| `NOBLIVION_EMBED_MODEL` | `embedding.model` | `BAAI/bge-small-en-v1.5` | The embedding model. A change re-embeds all notes. |
| `NOBLIVION_OLLAMA_URL` | `embedding.ollama_url` | `http://127.0.0.1:11434` | The Ollama server for the `ollama` backend. |
| none | `embedding.allow_download` | `false` | When `true`, the store may download the model itself. `install.sh` downloads the model, so you do not need this. |
| none | `embedding.allow_remote` | `false` | Must be `true` before the `ollama` backend may use a server that is not on this machine. |
| none | `embedding.remote_include_mined` | `false` | When `true`, a hosted backend also gets the transcript-mined notes. |

A hosted backend sends text off the machine. It needs your consent first:
run `noblivion consent embeddings`. The `openrouter` backend also needs
`OPENROUTER_API_KEY` in the environment. See
[dedup-and-privacy.md](dedup-and-privacy.md).

## Recall hook (each prompt)

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_RECALL_DISABLE` | none | off (switch) | Turns the recall hook off. It also turns off the label rows at prompt time and the subagent rules hook. |
| `NOBLIVION_RECALL_TIMEOUT_S` | `recall.timeout_s` | `2.0` | The time budget of one recall, in seconds. |
| `NOBLIVION_RECALL_FALLBACK` | none | on (switch) | When the store does not answer (down, cold, slow or stamped as hung), the prompt hook shows rows from a local text search of the note files, marked `[fallback]`, and a notice once per session. `off` keeps the hook silent when the store does not answer. |
| `NOBLIVION_RECALL_FRESH_ROWS` | none | on (switch) | The prompt hook adds a note written in the last minute that is a top match of its text search and that the store did not send, marked `[new note]`. A store makes a new note searchable some seconds after it is written. |
| `NOBLIVION_RECALL_MIN_SCORE` | `recall.min_score` | `0.68` with the embedding model `BAAI/bge-small-en-v1.5`, else no floor | The lowest score a hit needs. The store sends a cosine score with each hit. A hit with no score (keyword-only mode) always passes. The default `0.68` was measured for the embedding model `BAAI/bge-small-en-v1.5`. The store names its model in each search answer, and the hook uses the default only for that model. With another model, or with a store of an older version that names no model, the default is no floor. A value that you set applies to every model. A value that is not a number from -1 to 1 counts as unset. |
| `NOBLIVION_RECALL_PROJECT` | `namespace` | `claude_code` | The namespace to search. `NOBLIVION_PROJECT` is read when this is not set. |
| `NOBLIVION_RECALL_MEMORY_DIR` | none | the session's memory folder (see "The session's memory folder") | The memory folder of the session. It sets the root (see below) and the folder for local re-ranking and rule rows. `NOBLIVION_MEMORY_DIR` is read when this is not set. |
| `NOBLIVION_RECALL_ROOT` | none | the name of the project folder that holds the memory folder | The root. Recall searches only the notes of this root, plus the shared roots. |
| none | `recall.shared_roots` | the home root (see "Shared roots") | Roots whose notes every session can find. `[]` turns the default off. |
| `NOBLIVION_RECALL_CACHE_DIR` | none | `<data dir>/cache` | Hook state: session files, logs and the trust event spool. |
| `NOBLIVION_RECALL_SESSION_KEEP_DAYS` | none | `7` | Days a session file stays in the cache. |
| `NOBLIVION_RECALL_SESSION_KEEP_MAX` | none | `200` | The most session files the cache keeps. |
| `NOBLIVION_RECALL_CORPUS_CACHE` | none | on (switch) | Keeps the parsed memory files in `<cache folder>/corpus_cache.json`, keyed by folder, file name, modification time and size, so a prompt reads only the files that changed. Turn it off to read and tokenize every file on every prompt. |
| `NOBLIVION_RECALL_LABELS` | none | on (switch) | Adds label rows (notes that name a file, a tool, a ticket or a service in the prompt). |
| `NOBLIVION_RECALL_MD_ONLY` | none | off (switch) | Makes the MCP tool return memory files only. |

### Shared roots

`recall.shared_roots` lists roots whose notes every session can find. A
session always finds the notes of its own root, plus the notes of the shared
roots.

When the key is not set, the list holds one root: the home root. The home
root is the root of the Claude Code project folder of your home folder, for
example `-home-alice` for `/home/alice`. The store names it with the hooks'
own rule, so it is the root that a session started in your home folder
sends. General notes (rulings, conventions, tool traps) are often saved
there, because general sessions run in the home folder. With the default,
a session in any other project folder can find them too.

- A value that is not a list counts as not set.
- An explicit list is used as given. It replaces the default, so add the
  home root to the list when you want to keep it.
- `[]` turns the default off: each session finds only the notes of its own
  root (and of the global folder, when it is set).
- A session whose own root is the home root sees no change and gets no
  duplicate rows.
- The default can add notes of the home project to the prompts of other
  projects. These notes pass the same relevance floor
  (`NOBLIVION_RECALL_MIN_SCORE`, and `NOBLIVION_RECALL_INDEX_MIN_SCORE` for
  the ranked index) and the same caps on rows and characters as any other
  note. A file of the session's own root wins over a file with the same name
  in the home root.
- The default does not follow `autoMemoryDirectory` or other memory folder
  overrides. When you use one, set the list yourself.
- The local steps read the memory folder of each shared root too
  (`<config dir>/projects/<root>/memory`, when the folder exists): the rule
  text of a prompt row, the guard table (the `violates` rule and the triggers
  of the note), and the continuity print after a compaction. So a home note
  that a session finds by ranking also shows its rule and guards the
  session. With `[]` these steps read the project folder and the global
  folder only. The stop checks read memory folders, not roots, so this
  setting does not change them.

To turn the default off, put this in `config.json`:

```json
{"recall": {"shared_roots": []}}
```

### Ranked index

With `NOBLIVION_RECALL_INDEX` on, the hook shows a ranked list of note
titles instead of note text. Claude Code then opens the notes it needs
with the MCP tool. The other settings in this table work only with the
ranked index. The Default column holds for a config file that is missing or
does not name the variable (NOBLIVION-61). The floor
`NOBLIVION_RECALL_INDEX_MIN_SCORE` is on by default when the embedding
model is the default model, `BAAI/bge-small-en-v1.5`.

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_RECALL_INDEX` | none | on (switch) | Shows the ranked index. |
| `NOBLIVION_RECALL_INDEX_K` | `recall.index_k` | `30` | How many candidates the hook asks for, 1 to 100. |
| `NOBLIVION_RECALL_INDEX_MAX_CHARS` | none | `9000` | The most characters the index adds to the prompt, up to 10000. A larger value gives 10000, because Claude Code keeps at most 10,000 characters of one hook output. |
| `NOBLIVION_RECALL_INDEX_QUERY_CHARS` | none | `2000` | The most characters of the prompt sent as the query, up to 8000. |
| `NOBLIVION_RECALL_INDEX_MIN_SCORE` | none | `0.68` with the embedding model `BAAI/bge-small-en-v1.5`, else no floor | A cosine floor from -1 to 1. A row below it is not shown. `off`, `none`, `false` or `no` turns the floor off. A value that is not a number from -1 to 1 gives the default. The default `0.68` was measured for the embedding model `BAAI/bge-small-en-v1.5`. The store names its model in each index answer, and the hook uses the default only for that model. With another model, or with a store of an older version that names no model, the default is no floor. A value that you set applies to every model. Not used in keyword-only mode. |
| `NOBLIVION_RECALL_SCORE_WINDOW` | `recall.score_window` | `0` (off) | A prompt row stays only when its score is at most this far under the top score of the rows that passed the floor, 0 to 2. `0` turns the window off. Off by default: on the held-out dev set and on the delivery checks, 0.04 to 0.06 lost delivery (see `docs/how-recall-works.md`). A value that is not a number in that range gives the default. The store's rank 1 also stays when it is at most 0.02 under the floor and shares an informative word with the prompt (needs `NOBLIVION_RECALL_INDEX_RERANK`). |
| `NOBLIVION_RECALL_TASK_FILE` | `recall.task_file` | on (switch) | When the prompt is, or starts with, the path of a readable `.md` or `.txt` file under the home folder, the query is the first 2,000 characters of that file and not the path. The hook reads at most 8,000 bytes of a regular file. It keeps the prompt text as the query for a path outside the home folder (also through a link), a path that cannot be read, another extension, a file name with `credential`, `secret`, `token` or `password` in it, and a path in `.ssh`, `.gnupg`, `.aws`, `.kube` or `.docker`. The `recall.log` note `:taskfile` marks a call that used file text. |
| `NOBLIVION_RECALL_OWN_ROWS` | `recall.own_rows` | on (switch) | In a project folder, keeps the notes of that folder in the prompt rows. One of the shown rows is the best row of the project folder, when one passed the floor. One more row may be a description row: the name and description (150 characters together) of a project note with no `rule:` and `apply:` that is in the first 3 rows. A row of the home folder or of another shared root, except the store's rank 1, needs the floor plus `recall.shared_root_margin`. Off turns all three off. |
| `NOBLIVION_RECALL_OLDER_MARK` | `recall.older_mark` | on (switch) | When two shown rows are notes that share 2 or more `triggers:` items (a command or `phrase:` item that at most 3 notes hold; `glob:` and `tool:` items do not count), the newer note goes first and the older row ends with "older, a newer note exists". The newer note is the one with the later `modified:` line, else the later file time. Two notes with one time, or a note with no time, are left in the order of the store. Only the two places swap. |
| `NOBLIVION_RECALL_SHARED_ROOT_MARGIN` | `recall.shared_root_margin` | `0.02` | How much higher than the floor a row of a shared root needs its score, 0 to 1. `0` turns the margin off. A value that is not a number in that range gives the default. Works with `recall.own_rows`. |
| `NOBLIVION_RECALL_GUARD_ONLY_LANDING` | `recall.guard_only_landing` | on (switch) | A note for landing work (scope `tool`, and at least half of its command triggers are `git push`, `git worktree`, `git merge`, `gh pr`, a merge script or a full test suite run) is not a prompt row, unless the prompt names a landing action: merge, push, pull request, `PR`, worktree, rebase, release, deploy or the test suite. The guard shows the note at the command. A prompt that names the action keeps the row, because that task needs the lesson before the command. The `recall.log` note `:landing_dropN` counts the rows left out. |
| `NOBLIVION_RECALL_INDEX_HYGIENE` | none | on (switch) | Asks for more candidates. Drops index files, topic files and notes with a closed status. |
| `NOBLIVION_RECALL_INDEX_RERANK` | none | on (switch) | Re-ranks the rows: a local keyword score over the memory files, fused with the store's vector order. |
| `NOBLIVION_RECALL_INDEX_RULE_ROWS` | none | on (switch) | Shows each row as its id, the `rule:` line of the file and its name. |
| `NOBLIVION_RECALL_INDEX_APPLY` | none | on (switch) | Adds the `apply:` text under the top rule rows. Needs `NOBLIVION_RECALL_INDEX_RULE_ROWS`. |
| `NOBLIVION_RECALL_INDEX_APPLY_ROWS` | none | `0` (no cut) | Cuts the apply tiers at this rank, so only the first rows carry apply text. The subagent hook sets `1`; the prompt hook does not set it. |
| `NOBLIVION_RECALL_SHOWN_SET` | none | on (switch) | With apply lines: a note that the session already opened, or already saw with its apply text, keeps its row but loses the apply text. |
| `NOBLIVION_RECALL_INDEX_ROW_DEDUPE` | none | on (switch) | Leaves out the rows that an earlier prompt of the same session already showed. |
| `NOBLIVION_RECALL_INDEX_CHECK_LINE` | none | off (switch) | Adds one more header line to the rule rows. |
| `NOBLIVION_RECALL_INDEX_DROP_NO_RULE` | none | on (switch) | Leaves out a row with no rule and no summary. |
| `NOBLIVION_RECALL_RULES_ONLY` | `recall.rules_only` | on (switch) | Shows only rows whose file has both a `rule:` and an `apply:`. The rows carry the apply text (a short tier, so five rows stay near 1,500 characters), also without `NOBLIVION_RECALL_INDEX_APPLY`. Project and reference notes stay reachable with the `noblivion_recall` tool. The label rows follow the same rule, at the prompt and at the tool call. Needs the rule rows and a memory folder. See [how-recall-works.md](how-recall-works.md). |
| `NOBLIVION_RECALL_PROMPT_ROWS` | `recall.prompt_rows` | `5` | The most rows one prompt shows, 0 to 100. `0` means no cap. |
| `NOBLIVION_RECALL_HUB_DAYS` | `recall.hub_days` | `14` | The window, in days (up to 30), for hub rows. `0` turns it off. A note that the hook showed in more than half of the sessions of the window is a hub. A hub row goes behind the other rows. Needs at least 10 sessions in the window. The hook counts in `<cache folder>/hub-stats.json` only when this is above 0. |
| `NOBLIVION_RECALL_HUB_ROWS` | `recall.hub_rows` | `1` | The most hub rows one prompt shows, 0 to 100. Used only with `NOBLIVION_RECALL_HUB_DAYS`. |
| `NOBLIVION_RECALL_INDEX_TRUST` | none | off | Is off by default. The maintainers run `on`. Set it together with `trust.ranking` `on`. `1`, `on`, `true` or `yes` multiplies each score by the trust factor. `shadow` computes the factor and logs it, but keeps the order. See [trust.md](trust.md). |
| `NOBLIVION_RECALL_TRUST_LOG` | none | off | `1`, `on`, `true` or `yes` makes the prompt hook write `<data dir>/cache/trust-rank.jsonl` in `shadow` mode too. In mode `on` it is always written. For the time-split test. See [trust.md](trust.md). |
| `NOBLIVION_RECALL_TRUST_FILE` | none | unset | A fixed trust snapshot file to use instead of the store's trust values. For tests. |
| `NOBLIVION_RECALL_TRUST_MODE` | none | unset | `b` or `c`: other ways to compute the trust factor, for evaluation. `a` has no effect now: guard rows are never a use. Unset uses the normal factor. |
| `NOBLIVION_RECALL_TRUST_MIN_SCORE` | none | `0.58` | The score a row needs in trust mode `c`. |

### The shipped config file

`install.sh` copies `config/config.default.json` to
`<data dir>/config.json` when that file does not exist. When the file exists, `install.sh` adds
every key of the shipped file that is absent from it, prints the keys it added, and never changes
a key that is present (so a value you set stays). A `config.json` that is not valid JSON stays as
it is, and one line says so. The shipped file
sets `recall.index_k` to `30`, `recall.rules_only` to `1`, `recall.prompt_rows` to `5` and
`recall.hub_days` to `14` (NOBLIVION-121: the prompt shows at most 5 rows, each with a rule and an
apply text). The built-in default of each of the three equals the shipped value (NOBLIVION-142), so
a hook that runs with no such key in `config.json` behaves like a new install. Set a key to `0` to
turn the setting off. Under the key `recall.env` it also sets
these hook variables. The built-in defaults are the same (NOBLIVION-61), so to turn a switch off,
set it to `"0"`. A switch that you only remove from `recall.env` stays on:

| Variable | Value |
| --- | --- |
| `NOBLIVION_RECALL_INDEX` | `1` |
| `NOBLIVION_RECALL_INDEX_APPLY` | `1` |
| `NOBLIVION_RECALL_INDEX_DROP_NO_RULE` | `1` |
| `NOBLIVION_RECALL_INDEX_HYGIENE` | `1` |
| `NOBLIVION_RECALL_INDEX_MAX_CHARS` | `9000` |
| `NOBLIVION_RECALL_INDEX_QUERY_CHARS` | `2000` |
| `NOBLIVION_RECALL_INDEX_RERANK` | `1` |
| `NOBLIVION_RECALL_INDEX_ROW_DEDUPE` | `1` |
| `NOBLIVION_RECALL_INDEX_RULE_ROWS` | `1` |
| `NOBLIVION_RECALL_LABELS` | `1` |
| `NOBLIVION_RECALL_SHOWN_SET` | `1` |

The `recall.env` key accepts only `NOBLIVION_RECALL_*` names. A variable
that is set in the environment wins over `recall.env`.

The shipped file does not set `NOBLIVION_RECALL_INDEX_MIN_SCORE`. The
default floor `0.68` applies when the embedding model is
`BAAI/bge-small-en-v1.5`, also to a config file that an older release
installed. With another embedding model the index has no floor. To set a
floor, add the variable under `recall.env`.

## Recall reflex

The nudge before a ticket tool or a merge command. It is off by default. See
[recall-reflex.md](recall-reflex.md) for the moments, the two pattern lists, the log and how to
measure it.

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_RECALL_NUDGE` | `recall.nudge` | off (switch) | Before a matching call, adds one line of context: call `noblivion_recall` first. Only when the main session made no recall call and got no line in its last 10 tool calls, and at most once per session for each kind of call (ticket, merge). |
| `NOBLIVION_RECALL_NUDGE_SHADOW` | `recall.nudge_shadow` | off (switch) | Logs what the nudge would do in `nudge.log` and prints nothing. |
| none | `recall.nudge_tools` | generic ticket create and comment tool patterns | A list of regular expressions over the MCP tool name. A list that is set replaces the default. |
| none | `recall.nudge_commands` | `gh pr merge` and `glab mr merge` | A list of regular expressions over each simple command of a Bash call, at its start. A list that is set replaces the default. |
| `NOBLIVION_MCP_INSTRUCTIONS` | none | `1` (on) | The short text that the MCP server sends at start, with the moments to call `noblivion_recall`. `0`, `false`, `no` or `off` leaves it out. |

## Error recall hook

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_ERROR_RECALL_MODE` | none | `local` | `local` searches the memory files with a keyword score and needs no store. `store` asks the store. `fused` uses both. |
| `NOBLIVION_ERROR_RECALL_LOCAL_MIN_SCORE` | none | `0.39` | The lowest score of a local hit, from 0 to 1: the share of the words of the error that the note holds, where a rare word counts more. |
| `NOBLIVION_ERROR_RECALL_MIN_SCORE` | none | `0.70` with the embedding model `BAAI/bge-small-en-v1.5`, else no floor | The lowest score of a store hit: a cosine score. The default `0.70` was measured for the embedding model `BAAI/bge-small-en-v1.5`, and the hook uses it only when the store answer names that model. With another model every store hit passes this gate, and the quote check still applies. A value that you set applies to every model. A value that is not a number from -1 to 1 counts as unset. |
| `NOBLIVION_ERROR_RECALL_TIMEOUT_S` | none | `0.8` | The time budget of the store call, in seconds. |
| `NOBLIVION_ERROR_RECALL_SESSION_CHARS` | none | `6000` | The most characters the hook adds per agent in one session. A note shows once per agent of a session. |
| `NOBLIVION_ERROR_RECALL_MEMORY_DIR` | none | `NOBLIVION_RECALL_MEMORY_DIR`, else `NOBLIVION_MEMORY_DIR`, else the session's memory folder | The memory folder to search. |
| `NOBLIVION_ERROR_RECALL_LOG` | none | `<data dir>/error-recall-log.jsonl` | The log file. |
| `NOBLIVION_ERROR_RECALL_STATE_DIR` | none | `NOBLIVION_GUARD_STATE_DIR`, else `<data dir>/guard-state` | The state folder. |

## Subagent rules hook

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_SUBAGENT_RULES_OFF` | none | off (switch) | Turns the hook off. |
| `NOBLIVION_SUBAGENT_RULES_K` | none | `8` | The candidate rows the subagent index asks for, up to 30. Rows that fail the floor or have no rule or apply text give their place to the next candidate. |
| `NOBLIVION_SUBAGENT_RULES_ROWS` | none | `3` | The most rows one subagent sees, up to 30. On the 10 subagent tasks of the held-out dev split the best 3 rows hold a relevant note for 9 tasks, the same as the best 5. The prompt setting `recall.prompt_rows` does not apply to a subagent. |
| `NOBLIVION_SUBAGENT_RULES_APPLY_ROWS` | none | `1` | The most rows that carry apply text. `0` gives the apply tiers of the prompt hook. |
| `NOBLIVION_SUBAGENT_RULES_MAX_CHARS` | none | `2500` | The most characters for one subagent. |
| `NOBLIVION_SUBAGENT_RULES_QUERY_CHARS` | none | `2000` | The most characters of the task text sent as the query. |
| `NOBLIVION_SUBAGENT_RULES_MODE` | none | `context` | `context` adds the rows to the subagent's context. `rewrite` changes the task prompt instead. |

The subagent rules hook also reads the recall hook settings, with the same
defaults for the ranked index switches. It has its own default cosine
floor of `0.68`. Like the floor of the ranked index, the default floor
applies only when the store answer names the embedding model
`BAAI/bge-small-en-v1.5`. With another model there is no default floor.
A `NOBLIVION_RECALL_INDEX_MIN_SCORE` that you set applies to every model.

## Continuity hook

The continuity hook keeps the shown rules across a context compaction and
prints a short briefing at session start. It is off by default.

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_CONTINUITY` | none | off (switch) | Turns the hook on. |
| `NOBLIVION_CONTINUITY_BRIEFING` | none | off (switch) | The briefing at session start. Off by default (NOBLIVION-223). |
| `NOBLIVION_CONTINUITY_PRECOMPACT_PRINT` | none | on (switch) | Before a compaction, print the saved rules as well as save them. |
| `NOBLIVION_CONTINUITY_BUDGET_S` | none | `4.0` | The time budget, in seconds. |
| `NOBLIVION_CONTINUITY_MAX_CHARS` | none | `1500` | The most characters of the briefing, 500 to 2000. |
| `NOBLIVION_CONTINUITY_QUOTA_DECISION` | none | `2` | The most rows in the decisions section. |
| `NOBLIVION_CONTINUITY_QUOTA_OPEN` | none | `2` | The most rows in the open items section. |
| `NOBLIVION_CONTINUITY_QUOTA_TRAP` | none | `1` | The most rows in the traps section. |
| `NOBLIVION_CONTINUITY_REQUIRE_STATUS` | none | off (switch) | A note needs a `status:` field to count as an open item. |
| `NOBLIVION_CONTINUITY_CURATED` | none | on (switch) | The notes that the curated index files link come first in their sections. Off uses the ranked order only. |
| none | `continuity.decision_files` | `["topic_decisions.md"]` | Index files in the memory folder. The notes they link are the first rows of the decisions section, in file order. |
| none | `continuity.open_files` | `["topic_open_work.md"]` | Index files in the memory folder. The notes they link are the first rows of the open items section, in file order. |

## Guards

See [guards.md](guards.md) for what each guard does.

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_MEMORY_DIR` | none | the session's memory folder (see "The session's memory folder") | One fixed memory folder for every hook and every session. It wins over the folder of the session's `cwd`. When it is set, the store indexes this folder too, in addition to `NOBLIVION_MEMORY_DIRS`. |
| `NOBLIVION_GUARD_OFF` | none | off (switch) | Turns the guard hook off: no deny from a note, no guard rows and no label rows. The credential guard stays on. Set `NOBLIVION_RECALL_GUARD_ONLY_LANDING=0` too, or a landing rule shows only for a prompt that names a landing action. |
| `NOBLIVION_GUARD_TABLE` | none | `<data dir>/guard-tables/<slug of the memory folder>.json` | The guard table file. By default each project has its own table. When this is set, every session uses this one file, and the guard hook does not rebuild it when a memory file changes outside a session start or a memory write. |
| `NOBLIVION_GUARD_LOG` | none | `<data dir>/guard-log.jsonl` | The guard log. |
| `NOBLIVION_GUARD_STATE_DIR` | none | `<data dir>/guard-state` | State per agent and session. |
| `NOBLIVION_GUARD_ROWS_SESSION_CHARS` | none | `6000` | The most characters of guard rows per agent in one session. |
| `NOBLIVION_GUARD_WEAK_SHARE` | none | `4` | A trigger that this many notes share is weak. `0` turns the weak-trigger check off. |
| `NOBLIVION_GUARD_EVERYDAY_TRIGGERS` | `guard.everyday_triggers` | on (switch) | A note whose trigger is an everyday command (`pytest`, `kill`, `git worktree`) shows its row when the note fits the command or the context of the call, at most 3 such rows per call. `python3 -m X` also fires a trigger `X`. Off: these triggers give no row, as before. Needs `NOBLIVION_GUARD_WEAK_SHARE` not `0`. See [guards.md](guards.md). |
| `NOBLIVION_GUARD_QUARANTINE` | `guard.quarantine` | on (switch) | A deny rule with 3 or more overrides and an override rate of 50% or more in 14 days shows as a row only, and the session-start line names it. The credential guard is never quarantined. See [guards.md](guards.md). |
| `NOBLIVION_GUARD_CREDENTIAL` | none | on (switch) | The credential guard. |
| `NOBLIVION_GUARD_CREDENTIAL_SOURCES` | none | on (switch) | The secret sources of the credential guard (`.env` files, cloud and key files, `env`). Off keeps the git URL part. |
| `NOBLIVION_GUARD_LABELS` | none | on (switch) | Label rows at tool time. |
| `NOBLIVION_GUARD_LABEL_SESSION_CHARS` | none | `700` | The most characters of label rows in one session. |
| `NOBLIVION_GUARD_LABELS_FILE_TOOLS` | none | off (switch) | Label rows for Read, Grep and Glob, and for the text of an edit. |
| `NOBLIVION_GUARD_REWRITE` | `guard.rewrite` | off (switch) | When a note's `violates` rule hits and the note carries a valid `rewrite:` field, the guard runs the command in the shape of the rule instead of denying it (see [guards.md](guards.md)). One hit only; any doubt keeps the deny. Off: the `rewrite:` field is ignored. |
| `NOBLIVION_GUARD_ASK` | `guard.ask` | off (switch) | A note marked `on_violation: ask` makes the guard ask the user, with the rule as the reason, instead of denying. Off: the field is ignored and the guard denies. |
| `NOBLIVION_GUARD_ACT_SHADOW` | `guard.act_shadow` | off (switch) | Shadow mode for the two switches above. The guard only logs `would-rewrite` and `would-ask` lines, and denies as before. A switch that is on acts for real. |
| `NOBLIVION_GUARD_REWRITE_DECISION` | `guard.rewrite_decision` | `ask` | `ask` or `allow`. `ask` shows the user the rewritten command to approve. `allow` makes the hook approve it, so the settings prompt for that command is skipped (deny rules in the settings still win). |
| none | `guard.generic_args_extra` | `[]` | More words that do not make a trigger specific. They add to the built-in list. |
| none | `guard.evidence_stop_extra` | `[]` | More words that do not count as evidence. They add to the built-in list. |
| none | `labels.ticket_prefixes` | `[]` | Ticket key prefixes, for example `PROJ`. With none, no ticket labels are made. |
| none | `labels.service_prefixes` | `[]` | Service name prefixes. With none, no service labels are made. |

## Memory sync hook

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_MEMORY_SYNC_CMD` | `sync.index_command` | `<data dir>/venv/bin/noblivion index` when it exists | The command that re-indexes the notes after a write. |
| `NOBLIVION_MEMORY_SIMILAR_HINT` | `memory.similar_hint` | on (switch) | After a write of a memory file that the store has not indexed yet, the memory fields hook asks the running store for the notes nearest to the new rule and description. It names up to 3 notes at a cosine of 0.70 or more that share a trigger or a subject label with the new note, and says to add `supersedes:` or merge. The call stays on the loopback address, starts no store, and stops after 1.5 seconds. With no store the hook says nothing. |
| `NOBLIVION_MEMORY_FIELDS_OFF` | none | off (switch) | Turns the memory fields hook off: no field check and no hint. The hook still rebuilds the guard table after a memory write. |
| `NOBLIVION_MEMORY_SYNC_OFF` | none | off (switch) | Turns the hook off. |
| `NOBLIVION_MEMORY_SYNC_BASH_OFF` | none | off (switch) | Turns off only the check after shell commands. |
| `NOBLIVION_MEMORY_SYNC_STATE_DIR` | none | `<data dir>/cache` | Stamps and the log of the hook. |
| `NOBLIVION_MEMORY_SYNC_DEBOUNCE_S` | none | `3.0` | Seconds the folder must be quiet before a run. |
| `NOBLIVION_MEMORY_SYNC_TIMEOUT_S` | none | `120.0` | The time limit of one index run. |
| `NOBLIVION_MEMORY_SYNC_RETRY_WAIT_S` | none | `5.0` | Seconds between two attempts. |
| `NOBLIVION_MEMORY_SYNC_LOCK_WAIT_S` | none | `400.0` | Seconds to wait for another sync worker. |

## Stop checks

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_STOP_CHECK_MODE` | `stop.mode` | `shadow` | `shadow` runs the checks, logs what would have blocked and never blocks. `enforce` lets the checks block; the maintainers run `enforce`. Any other value means `shadow`. |
| `NOBLIVION_STOP_CHECKS` | `stop.checks` | `commit,tests,notify,deploy,lesson` | The checks that act in `enforce` mode (block, or remind, see `stop.reminders`): a comma list, or `all`, or `none`. A set but empty value means none. The config key takes a list or a comma text. |
| `NOBLIVION_STOP_CHECK_LOG` | none | `<data dir>/stop-check-log.jsonl` | The decision log. |
| `NOBLIVION_STOP_CHECK_STATE` | none | `<data dir>/stop-check-state` | Marker files per session. |
| `NOBLIVION_STOP_REMINDERS` | `stop.reminders` | `notify,lesson` | The checks that only remind in `enforce` mode. A reminder does not block: the next prompt of the session gets it once as extra context. A check that is not in this list blocks. `none` makes every check block. |
| none | `stop.notify_phrases` | `[]` | More regular expressions for the `notify` check, added to the built-in first-person phrases ("I deferred", "I could not finish", "I am blocked"). Example: `["\\bi\\s+stop\\s+here\\b", "^\\s*-?\\s*not\\s+done\\s*:"]`. A phrase that does not compile is skipped. |
| none | `stop.shared_checkouts` | `[]` | Checkouts where an edit is reported instead of asked to be committed. |
| none | `stop.worktree_prefixes` | `[]` | Path prefixes of your git worktrees. Each starts with `/` or `~`. |
| none | `stop.test_command` | `python3 -m pytest -q <absolute test path>` | The test command that the tests check names in its message. |
| none | `stop.deploy_hosts` | `[]` | Hosts of the deploy check. With none, the deploy check is off. |

The env var wins over the config key. To let only the commit and tests
checks block, set this in `<data dir>/config.json`:

```json
{"stop": {"mode": "enforce", "checks": ["commit", "tests"]}}
```

`noblivion stop report [--days N] [--json]` counts the log rows of the last
N days (default 7) per check: would block (shadow mode), blocked (enforce
mode), reminded (enforce mode, a check in `stop.reminders`) and logged only (the check is not in the blocking list).

## Trust

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_TRUST_EVENTS` | `trust.events` | on (switch) | Records which notes were shown, used and contradicted. This is the usage evidence for the retire, promote and demote report. Off stops the spool and the flush. |
| `NOBLIVION_TRUST_RANKING` | `trust.ranking` | `off` | Is `off` by default. The maintainers run `on`. See [trust.md](trust.md). Run `noblivion trust timesplit` to test it on your own store. `off`, `shadow` or `on`. With `shadow` or `on`, the store adds trust values to each index row. The store itself never reorders rows. With `shadow`, the prompt hook computes and logs the trust factor but never applies it. With `on`, the hook applies it when `NOBLIVION_RECALL_INDEX_TRUST` is on. |
| `NOBLIVION_TRUST_CITATION_USE` | `trust.citation_use` | off (switch) | A reply that cites a shown note (its name, or 8 words of its rule in a row) records a `use`. Off by default: its precision on the labelled set was not high at the first run. See [trust.md](trust.md). |
| `NOBLIVION_TRUST_BEHAVIOUR_USE` | `trust.behaviour_use` | off (switch) | A tool call after the showing that follows a shown rule records a `use` with the source `behaviour`: it runs the rule's `complies` command, fires a strong trigger, or edits a file that a `glob:` trigger names, and does not match `violates`. Off by default until a labelled sample shows enough precision. See [trust.md](trust.md). |
| `NOBLIVION_TRUST_CORRECTION_CONTRADICT` | `trust.correction_contradict` | off (switch) | A user correction of a reply that cited a note records a `contradict` for that note. Off by default: a correction does not say whether the note was wrong, and a wrong `contradict` lowers a good note. See [trust.md](trust.md). |
| none | `trust.prior_mined` | `0.3` | The starting trust of a transcript-mined note, more than 0 and at most 1. A memory file starts at `0.5`. |
| `NOBLIVION_TRUST_REPORT_FILE` | none | `<data dir>/cache/trust-report.json` | The cached trust report. |
| `NOBLIVION_DEDUP_STATUS_FILE` | none | `<data dir>/cache/dedup-last-run.json` | The duplicate sweep status. Every `noblivion dedup plan`, `sweep`, `apply` and `undo` writes it. The session start line reads it. |

## Duplicate sweep

| Env var | Config key | Default | Meaning |
| --- | --- | --- | --- |
| `NOBLIVION_DEDUP_JUDGE` | `dedup.judge` | `openrouter` | `openrouter`, or `off`. Any other value counts as `off`. |
| `NOBLIVION_DEDUP_MODEL` | `dedup.model` | none | The judge model on OpenRouter. With no model, `noblivion dedup plan` refuses. |
| none | `dedup.min_cosine` | `0.75` | The lowest vector similarity of a candidate pair. |
| none | `dedup.max_pairs` | `50` | The most judge calls in one `plan` or `sweep` run. |
| none | `dedup.daily_cost_cap_usd` | `0.5` | The most USD of judge spend in one UTC day that `noblivion dedup sweep` allows, all plans of that day counted. `0` stops every sweep before the first call. |
| none | `dedup.timeout_s` | `60` | The time limit of one judge call, in seconds. |
| none | `dedup.min_interval_s` | `1.0` | The shortest time between two judge calls, in seconds. |
| none | `dedup.price_in_per_mtok` | none | Price per million input tokens, for the cost estimate. |
| none | `dedup.price_out_per_mtok` | none | Price per million output tokens, for the cost estimate. |
| none | `dedup.archive_retention_days` | `90` | Days an archived note stays in the database. The archived file is kept. |

`OPENROUTER_API_KEY` holds the API key. It is read only from the
environment, never from the config file.

## Controlled learning consolidation

`learning.json` is separate from the legacy settings parser. Background learning
and consolidation remain opt-in. Set `worker.enable_consolidation` to `true` only
within an explicitly mapped learning scope to enqueue generated-claim work.
Omitting the field keeps extraction without automatic consolidation. The worker
uses the same finite persistent budgets and the explicitly priced zero-dollar
loopback provider; unknown or external provider prices never permit a request.
The request part of the worker settings and the model are frozen for each
durable job. Budget limits and scheduling settings apply to started jobs too (see
[Configuration changes during a job](learning.md#configuration-changes-during-a-job)).
Set `schedule.window` to a daily window in local time, such as
`"22:00-06:00"`. The optional `schedule.merge_share` is a number from 0 to 1
(default 0.15). It reserves that share of the window's model time across the
worker loops for consolidate jobs. Set it to 0 to use job creation order.
With no schedule, learning has no night reservation. When a scheduled window
closes, enabled learning writes a morning report. The store keeps the newest
60 report dates in the data directory's `reports` folder. See
[Morning learning report](learning.md#morning-learning-report).

See [Background learning](learning.md#evidence-linked-consolidation) for the full
context API, hard bounds, extraction coverage and inert-draft policy.

## Removed settings

The transcript miner was removed in 0.1.19. `NOBLIVION_MINER` and the
`miner.*` config keys have no effect. A config file that still holds them is
read without an error.
