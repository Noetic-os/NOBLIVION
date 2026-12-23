<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# How recall works

This page tells you how a note in a memory folder gets into the context of
a Claude Code prompt.

## The parts

- **Memory files.** Markdown files in `~/.claude/projects/<project>/memory/`.
  You or Claude Code write them. They are the source of truth.
- **The store.** One local process. It reads the memory files into a
  SQLite database, keeps a search index in memory, and answers search
  requests over HTTP on `127.0.0.1`.
- **The hooks.** Small Python scripts that Claude Code runs on events. They
  ask the store for notes and print the notes into the context.
- **The MCP tool** `noblivion_recall`. Claude Code calls it to search or
  to open one note.

## The store

### Start and stop

1. At session start, a hook runs `noblivion ensure-running`.
2. When no store runs, this command starts one in the background.
3. The store takes a lock file, `store.lock`. A second store sees the lock
   and exits.
4. The store binds to `127.0.0.1` on a free port that the system picks
   (config key `port`, default `0`). It writes the port and its process id
   to `store.json` in the data dir. The hooks read the port from there.
5. When no request comes for 30 minutes, the store stops. Learning work that
   can run now keeps the store up until it is done.

A hook that finds no store also asks for a start, at most once every 30
seconds. The hook does not wait for the start. It prints nothing for this
prompt. The next prompt finds the store.

The store never listens on another address than `127.0.0.1`. When it
cannot bind to a fixed port, it exits. It does not move to another port by
itself. It writes the reason to `store.error`, and the session start shows
one line with that reason.

### The handshake

The hooks and the store share a secret: the `token` file in the data dir,
mode 0600. Before a hook sends a prompt, it checks that the process on the
port is really the store:

1. The hook sends a random number (a nonce) to `/health`, with no token.
2. The store answers with a proof: an HMAC-SHA256 of the nonce, keyed with
   the token.
3. The hook computes the same value and compares the two.
4. Only when they match does the hook send the token and the prompt.

A foreign process on the port cannot make the proof. So it never gets the
token or a prompt. The hook remembers a good proof for 30 seconds.

### The indexer

The store scans the memory folders at start and then every 30 seconds.

- **Folders.** Every `~/.claude/projects/*/memory` folder, or the folders
  in `memory_dirs`.
- **Files.** Each non-empty `*.md` file at the top of a folder. Files in
  sub-folders and files whose names start with `.` are skipped.
- **Sections.** The store also cuts each note into sections of about 1,200
  characters: one summary (title and description), then one per heading,
  and a long section in parts that overlap by one sentence. A short note is
  one section. The store ranks the sections and shows one note per hit, so a
  topic far down a long note is found. Open that section with
  `noblivion_recall` and `fetch_id` with `chunk` or `section`. A note over
  6,000 characters opens as its summary and the list of its sections.
- **Size.** The indexer stores the first 256 KB of a larger file, up to
  the last whole line. A line longer than 128 KB is cut at a space, else
  hard at 256 KB without the token there. Recall and `/fetch` show that
  part only, and `noblivion index` names the file. Split a note that is
  larger than 256 KB.
- **Root.** The name of the project folder that holds the memory folder.
  Each note belongs to one root.
- **Fields.** The `name` and `description` fields of the front matter, and
  the body.
- **Category.** `MEMORY.md` is an index file. Other files get their
  category from the start of the file name: `feedback_`, `project_`,
  `reference_`, `topic_` or `user_`. Else the `type` field decides. Else
  the category is `reference`.
- **Changes.** The indexer compares a hash of each file. It writes only
  the files that changed. A renamed file keeps its id and its trust
  history.
- **Deletes.** A deleted file is marked as deleted. The store removes the
  row after 14 days.
- **Shrink guard.** When a scan would delete more than 10% of the notes,
  the indexer deletes none of them. It also deletes nothing in a project
  folder when it cannot read or redact a file of that folder.
  `noblivion index` names the file. Run `noblivion index --allow-shrink`
  when you really removed many files.
- **Redaction.** The indexer removes secrets (keys, private key blocks,
  tokens, passwords) from the text before it stores the text. A file that
  cannot be redacted is not stored. When an update changes the redaction
  rules, the next scan writes every note again with the new rules. A note
  that this scan cannot read is written again by the first later scan that
  can read it. The row of a deleted note is not written again. It keeps its
  old text until the store removes it.

After Claude Code writes a memory file, the memory sync hook runs
`noblivion index` at once. You do not have to wait for the next scan.

### Ranking

The store ranks the notes of the session's root and of the shared roots.
When `recall.shared_roots` is not set, the shared root is the home root: the
root of the Claude Code project folder of your home folder. So a note saved
in a session in your home folder can reach a session in any other project
folder. It passes the same relevance floor and the same caps as any other
note. Set `recall.shared_roots` to `[]` to turn this off (see
[Shared roots](configuration.md#shared-roots)).

It also ranks the notes that `noblivion import` added (see
[Import memories from a JSONL file](import.md)). They belong to no
project folder, so every session searches them.

1. **Keyword score.** BM25, a standard keyword score, over the note text.
   The `rule:`, `apply:` and `triggers:` lines of a note count too, with
   double weight, because the prompt index shows them. A note also gets a
   small bonus when the prompt names one of its labels, such as a file
   name or a ticket key.
2. **Vector score.** The cosine similarity between the vector of the
   prompt and the vector of each note.
3. **Fusion.** Reciprocal rank fusion joins the two ranked lists into one.
   The keyword list holds only the notes that match a word of the prompt.
   A note that has no vector yet and matches no word is not returned.

Before the store returns a note, it removes secrets and masks text that
tries to give the model new instructions, for example "ignore all previous
instructions". This applies to every text field it returns: the note
text, the title and the summary.

Without an embedding model, the store uses the keyword score only. This
is keyword-only mode. Recall still works, but it finds fewer notes that
use other words than the prompt.

### Embedding backends

| Backend | Where it runs | Text leaves the machine |
| --- | --- | --- |
| `fastembed` (default) | in the store, on the CPU | no |
| `ollama` on `127.0.0.1` | a local Ollama server | no |
| `ollama` on another host | a remote Ollama server | yes, needs consent |
| `openrouter` | a hosted service | yes, needs consent |
| `none` | no vectors: keyword-only mode | no |

The default model is `BAAI/bge-small-en-v1.5`. When the model changes, the
store computes the vectors again in the background. A slow embedding of
the prompt (more than 1 second) gives a keyword-only answer for that
prompt.

## What the prompt hook adds

On each prompt, the recall hook sends the prompt and the root of the
session to the store. For the note text, the prompt is cut to 300
characters. For the ranked index, it is cut to
`NOBLIVION_RECALL_INDEX_QUERY_CHARS` (2000 by default). It has a total
budget of 2 seconds. It always exits with code 0, so it never blocks a prompt.

The hook has two output shapes.

### Note text (`NOBLIVION_RECALL_INDEX` off)

The hook asks for the 5 best hits. It drops a hit whose vector score is
below `recall.min_score` (default 0.68). The default was measured for the
default embedding model, `BAAI/bge-small-en-v1.5`. The store names its
model in each answer, and the hook uses the default only for that model.
With another model there is no default floor, so set `recall.min_score` to
a value that fits its scores. A value that you set applies to every model.
In keyword-only mode a hit has no
vector score and always passes. It prints their text under a header
that starts with `GROUNDED MEMORY`. The output is at most 4000
characters. A note shown earlier in the same session is not shown again.

### Ranked index (default)

With `NOBLIVION_RECALL_INDEX` on, the hook shows up to 30 rows. It
prints one short line per note: its id, its rule or its title, and a
summary. The output is at most `NOBLIVION_RECALL_INDEX_MAX_CHARS`
characters: 9000 by default, and never more than 10000. Claude Code opens
the notes it needs with the MCP tool. This shape is on by default, with
rule rows, apply lines and a local re-rank, also when the config file is
missing or empty. See
[configuration.md](configuration.md#ranked-index).

The hook drops a row whose vector score is below
`NOBLIVION_RECALL_INDEX_MIN_SCORE` (default 0.68). So the index can be
short, and a prompt that no note fits gets no index.
In keyword-only mode a row has no vector score and always passes. Set the
variable to `off` to get every row.

The default 0.68 belongs to the default embedding model,
`BAAI/bge-small-en-v1.5`. Another model puts its scores on another scale,
and 0.68 could hide every row. So the store names its model in each index
answer, and the hook uses the default only for that model. With another
model the index has no floor until you set the variable, and the line in
`recall.log` has the note `floor_off:model`. A store of an older version
names no model. The hook then uses no default floor (`floor_off:no_model`)
until the store runs the new version. A floor that you set applies to
every model.

#### Score window and rank-1 rescue

The floor alone gives the same answer to a prompt with one clear match and to
a prompt with a dozen loose ones. Two more rules make the row count follow the
scores of the prompt:

- The window. A row stays only when its score is at most
  `NOBLIVION_RECALL_SCORE_WINDOW` (`recall.score_window`) under the top score of
  the rows that passed the floor. The default is `0`, no window: windows of 0.04,
  0.05 and 0.06 cut the rows on the dev set of the held-out set from 181 to 96,
  116 and 140, but the prompts with a relevant row shown fell from 29 of 39 to
  18, 21 and 26, and 0.06 lost two delivery checks. A relevant row is as often
  far under the top score as an irrelevant one. The labels of that set are
  model judgment, not human. The row count (`recall.prompt_rows`, 5) is a
  ceiling, not a target.
- The rescue. The store's rank 1 stays although it is under the floor, when its
  score is at most 0.02 under the floor and its file shares an informative word
  with the prompt. A word that is in more than half of the notes (such as
  "the") does not count. It needs the re-rank (`NOBLIVION_RECALL_INDEX_RERANK`)
  and a memory folder. The window then applies to it too.

When no row passes the floor and the rescue does not apply, the prompt gets no
rows. The line in `recall.log` has the notes `windowNofM` (N rows kept of M) and
`rescue1`.

The pull path (the `noblivion_recall` tool with a query) is the other side of
the same rule. It always returns the store's top hit when its score is 0.60 or
more, even under the floor, and marks it `weak match` in its line.

When the first hit clearly leads, the answer also holds its full text after
the hit lines, under `TOP HIT IN FULL:`, so one call does the work of a query
and a `fetch_id`. A hit leads when it is a note file (not a mined row, not a
weak match), scores 0.80 or more, and every other hit scores at least 0.05
less. A hit line that already shows the whole note adds no second copy.

#### Rows of the project folder

In a project folder the home root outranks the notes of the folder, and the
rules-only path (below) hides every project note that has no `rule:` and
`apply:`. A replay of one project folder showed 0 own rows of 130. With
`NOBLIVION_RECALL_OWN_ROWS` (`recall.own_rows`, on) three rules bring them back:

- One of the shown rows is reserved for the best row of the project folder that
  passed the floor, when none of the first rows is one.
- One description row may show: the name and the description (150 characters
  together, no apply text) of a project note with no `rule:` and `apply:` that is
  in the first 3 rows of the ranking. At most one shows.
- A row of the home folder or of another shared root needs the floor plus
  `NOBLIVION_RECALL_SHARED_ROOT_MARGIN` (`recall.shared_root_margin`, `0.02`).
  The store's rank 1 is left out: the floor and the rescue judge it as before.

The row count stays at most `recall.prompt_rows` (5). The line in `recall.log`
has the notes `own1` (a project row was moved in), `desc1` (the description row)
and `shared_cutN` (rows the margin cut). This amends the rule of NOBLIVION-121
for the notes of the project folder only.

#### Notes that replace notes

An old rule that stays in the folder can rank above the ruling that replaced it. Four things
handle it (NOBLIVION-156):

- `supersedes: <note name>` in the front matter of the new note (one name, or `[a, b]`; the
  file name without `.md`; the old note must be in the same memory folder). The indexer
  withdraws the old note by the same path as `status: superseded`: its row is archived and
  recall does not show it. The file stays. When the line goes, or the new note is deleted, the
  next scan brings the old note back. A note that is itself withdrawn names nothing.
- After a memory write, the memory fields hook names up to 3 stored notes at a cosine of 0.70
  or more that share a trigger or a subject label with the new note, and says to add
  `supersedes:` or merge (`NOBLIVION_MEMORY_SIMILAR_HINT`, on). It needs a running store and
  starts none.
- When two shown rows are notes that share 2 or more `triggers:` items (a command or `phrase:`
  item that at most 3 notes of the folder hold; `glob:` and `tool:` items do not count), the
  newer note goes first and the older row ends with "older, a newer note exists" (`NOBLIVION_RECALL_OLDER_MARK`,
  on). The newer note has the later `modified:` line, else the later file time. The mark can
  fall on a note that is still valid; the note stays shown. Log note: `olderN`.
- `noblivion doctor --duplicates` lists note pairs at a cosine of 0.92 or more, from local
  vectors, with no paid call (see `docs/diagnostics.md`).

An explicit `noblivion_remember` save can also name the notes it replaces:

```json
{
  "title": "The upload limit is now 200 units",
  "rule": "Use the 200-unit upload limit.",
  "apply": "Check upload sizes against the current limit.",
  "body": "The verified service change replaces the previous 100-unit limit.",
  "evidence": "The service specification and its boundary test both confirm 200 units.",
  "supersedes": ["reference_old_limit.md"]
}
```

Recall and read the old note first. Supply its exact source filename in the configured
memory folder, with or without the final `.md`, rather than its display title or database
id. The optional list accepts 1 to 8 existing regular files. Spelling is case-sensitive;
paths, symlinks, duplicate targets, the new note itself and identifiers containing secrets
are rejected before saving. Targets in another memory folder cannot be named.

Use a distinct title for a correction. Repeating the same save and target set is safe;
changing the targets of an already-saved title requires the existing direct edit path.
Omitting `supersedes` keeps the ordinary save behavior. Saving writes the new note and
schedules the normal indexer. It does not edit the old files or mean that their rows are
already archived. After indexing, ordinary recall filters the archived rows as described
above. The link identifies a source filename, not a particular content revision; the save
does not compare revisions or infer which statement is correct.

`phrase:` items in `triggers:` are never needed. Recall keeps their words as keyword text.

### Rules only prompt path

The ranked index can fill a prompt with rows that give the model little to
act on: project and reference notes, and general notes that fit almost every
prompt. These settings, all on by default, shorten it. Each has an env var
and a config key. The env var wins.

| Setting | What it does |
| --- | --- |
| `NOBLIVION_RECALL_RULES_ONLY` (`recall.rules_only`) | Shows only a row whose file has both a `rule:` and an `apply:`. Each row carries a short apply text under it (400, 250 and 150 characters for ranks 1, 2 to 3 and 4 to 5). Label rows follow the same rule. A project or reference note stays reachable with the `noblivion_recall` tool. |
| `NOBLIVION_RECALL_PROMPT_ROWS` (`recall.prompt_rows`) | The most rows one prompt shows. Default `5`; `0` means no cap. |
| `NOBLIVION_RECALL_HUB_DAYS` (`recall.hub_days`) | Hub rows. A note that the hook would show in more than half of the sessions of the last N days (default: 14, `0` = off) is a hub. A hub row goes behind the other rows, and `NOBLIVION_RECALL_HUB_ROWS` (default 1) of them may stay. The hook counts in `<cache folder>/hub-stats.json`, and calls no note a hub before the window holds 10 sessions. `noblivion explain --hubs` lists the hub notes as candidates for `MEMORY.md`; it only reports. |
| `NOBLIVION_RECALL_GUARD_ONLY_LANDING` (`recall.guard_only_landing`) | A rule for landing work (a note with scope `tool`, mostly `git push`, `git worktree`, `git merge`, `gh pr`, merge-script or full-suite triggers) is not a prompt row, unless the prompt names a landing action (merge, push, pull request, `PR`, worktree, rebase, release, deploy, the test suite). The guard shows the note at the command. A task that does not land code then does not read, and does not follow, a rule for landing. A prompt that names the action keeps the rows, so the lesson reaches the model before the command. On by default. |

The settings work with the rule rows (`NOBLIVION_RECALL_INDEX_RULE_ROWS`) and
need a memory folder. The line in `recall.log` has these notes:

| Note | Meaning |
| --- | --- |
| `rules_dropN` | Rows of the ranked list that had no rule or no apply text. |
| `hubN`, `hubcutM` | Hub rows among the rows that would show, and hub rows left out. |
| `rowcapN` | Rows that the row cap left out. |
| `wasC` | The characters the index would have had without these settings. `chars` is the number now. |
| `rules_only_off:...` | The switch was set and ignored: no rule rows, or no memory folder. |

To undo, set the settings to `0`. An unset setting has its default, which is on.

The tool `tools/replay_prompt_rows.py` replays past prompts through the hook
with one set of settings per run, and reports the characters and rows per
prompt and the share of hub rows. See the header of the file.

### Measured floors

Each floor is measured on a made-up set of 36 notes, 57 prompts (20 of
them fit no note), 36 subagent task texts (10 of them fit no note) and 24
error lines (10 of them fit no note). The vector
score floors are measured with the default embedding model,
`BAAI/bge-small-en-v1.5`, and belong to that model. The `local`
error recall floor uses no model. Each number describes one path only.

| Path | Floor | Precision | Recall | Prompts, task texts or error lines that fit no note and still get rows |
| --- | --- | --- | --- | --- |
| Note text (index off) | 0.68 | 0.857 | 0.750 | 1 of 20 |
| Ranked index (shipped config file), no floor | none | 0.023 | 1.000 | 20 of 20 |
| Ranked index (shipped config file) | 0.68 | 0.800 | 0.800 | 3 of 20 |
| Subagent rules, prompts, old floor | 0.52 | 0.253 | 0.975 | 17 of 20 |
| Subagent rules, prompts (shipped config file) | 0.68 | 0.800 | 0.800 | 3 of 20 |
| Subagent rules, task texts (shipped config file) | 0.68 | 0.727 | 0.552 | 0 of 10 |
| Error recall, `local` mode (default) | 0.39 | 1.000 | 0.643 | 0 of 10 |
| Error recall, `store` mode | 0.70 | 1.000 | 0.857 | 0 of 10 |

A subagent gets a task text, which is longer than a prompt. For such a text
the subagent rules hook shows only about half of the notes that fit. A lower
floor adds more wrong notes than right ones.

The set is small. It has no held-out part: each floor is chosen and
scored on the same prompts. So these numbers are too good as a forecast
for your notes. The error recall numbers are before the quote check (see
"Other recall hooks"). The design document, section 18, has the method.

### Safety of injected text

- The hook adds only notes from your memory files. It never adds a
  transcript-mined note.
- It frames the notes as memory notes, not as instructions.
- It removes control characters and replaces `<` and `>`.
- It cuts each title, summary and row to a fixed length.

A memory file is still text that the model reads. Review new memory files,
the same way you review code.

## The MCP tool

Claude Code can call `noblivion_recall` with these arguments:

| Argument | Meaning |
| --- | --- |
| `query` | What to find, free text, cut to 300 characters. |
| `k` | The most hits, 1 to 20. Default 5. |
| `fetch_id` | The id of one note to open, or a list of up to 5 ids. A long note opens as its summary and the list of its sections. |
| `chunk` | With one `fetch_id`: the number of one section to read. |
| `section` | With one `fetch_id`: words. The section that best matches them is read. Use `chunk` or `section`, not both. |
| `include_mined` | `true` lists the ranked index with the transcript-mined notes. Default `false`. |
| `history` | With one `fetch_id` of a current note: read the older notes that its `supersedes:` line replaced. |

Give `query` or `fetch_id`, not both. `chunk` and `section` go with
`fetch_id` only. An opened note starts with
`GROUNDED MEMORY <id>:`. The trust flush reads this line to record that the
note was used.

A historical fetch (`history: true`) starts with
`HISTORICAL MEMORY <old id>, replaced by <id>:`. It records no use and
changes no later search. It returns an older note only when all of these
are true:

- The current note is live, in the exact project and root of the request,
  and its file on disk still holds the indexed bytes.
- The current note names the older note in `supersedes:`. One step only: the
  fetch does not follow a chain.
- The older note is archived, not deleted, in the same project and root, and
  its file on disk still holds the indexed bytes with an active `status:`.
- A learning note, current or older, is still active in the learning ledger,
  and memory use is allowed for the root and the session.

Every refusal gives the same answer, so the answer does not tell whether a
refused note exists. Ordinary search and fetch never return an archived note.

## Other recall hooks

- **Error recall.** When a shell command fails, the hook searches the
  memory files for the error. By default it searches the files directly,
  with no store. A note must hold enough of the words of the error: a
  share of at least 0.39, where a rare word counts more. Then the hook
  shows the note only when it quotes three words in a row from the error
  message and holds one rare name from the error: an identifier, a module
  name, a path tail, a missing command or a quoted value that at most 2% of
  the notes hold (10% when the name is in the title or rule of the note). An
  exception class counts only when at most 0.5% of the notes hold it. A note
  that holds every value the message quotes (`'NoneType' ... '__dict__'`)
  passes too. An error with no name at all (`fatal: not a git
  repository`) needs a run of four words. A message such as `column "x"
  does not exist` therefore shows a note only when the note names the
  column. For a command that exits 0, the hook reads stderr and reads
  stdout only when stderr is empty. A note shows once per agent of a
  session. A show is the rule and the apply (about 300 characters) and the
  way to fetch the full note, not the body. It shows at most 2 notes.
  - A failed `curl` call prints a line that names the tool (`curl: (22)
    The requested URL returned error: 400`) and the error body after it.
    The hook searches the body lines too. The message of a JSON body
    (`{"error":"description is not valid"}`) counts as the error message
    for the quote check. The keys are `error`, `message`, `detail`,
    `error_description`, `msg` and `reason`.
  - A call that fails with an exit code and no line of error form (for
    example `gh pr checks` with exit 8 prints a table) is searched by the
    command head: the tool and its subcommand (`gh pr checks`). A note shows
    only when its description or its rule names that head and speaks of an
    exit code (`non-zero exit`, `exits 8`). A pipeline, a list of statements,
    a one-word command and a command whose exit is an answer (`grep`, `diff`,
    `test`) show nothing. On the 100 sessions of the eval suite, this gives 0
    new shows; on gate 0 it delivers case 8a.
- **Subagent rules.** When Claude Code starts a subagent, the hook sends
  the task text to the store and adds up to 8 matching rules to the
  subagent's context.
- **Continuity.** Off by default. Before a context compaction, it saves
  the rules that were shown. After the compaction, it prints them again.
  At session start, it prints a short briefing.

## When the store is down

- The prompt hook and the subagent hook print nothing. They exit with code
  0 and ask for a store start.
- The MCP tool returns an error: `memory store not running`.
- Error recall in its default mode does not need the store.
- The guards do not need the store. They read the memory files directly.

See [troubleshooting.md](troubleshooting.md).
