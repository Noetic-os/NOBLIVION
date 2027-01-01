<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# Changelog

All notable changes to NOBLIVION. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow
[Semantic Versioning](https://semver.org/).

## Unreleased

## 0.1.61 - 2027-01-01

- The night miner tries grammar first and uses JSON schema if grammar fails. If the model changes or a JSON answer breaks the required form, the miner clears its remembered replies and checks the model server again on retry.
- The first support check of the night miner now rejects a lesson below a score of 0.50, not 0.90. The old limit removed about half of the useful lessons of the current model. The three later support checks stay at 95 percent certainty (NOBLIVION-296).

## 0.1.60 - 2026-12-28

- Before the night miner saves new or revised lesson text, three checks must each confirm that the quotes support the lesson with at least 95 percent certainty. The miner stops at the first valid rejection and counts it. It retries an unusable reply twice, then leaves the job for retry if it still has no usable reply. Each saved revision records the lowest certainty (NOBLIVION-296).

## 0.1.59 - 2026-12-26

- Learning capture skips blank or unsafe records, counts refusals, and saves the other records. A queue drain keeps refused batches for retry and delivers the other due batches with a short pause between sends. It stops after 32 refusals or a delivery failure. Schema version 10 adds an index that speeds up learning prune. Doctor shows pending learning jobs while the store runs (NOBLIVION-143).
- A consolidation job skips a support or equivalence check when an old guidance claim lacks typed user proof. The job records the reason and continues (NOBLIVION-302).
- Learning capture skips request blobs, compact summaries and agent briefs. Preferences, workflows and decisions need typed user proof for older miner results, edits that change text or evidence, and explicit claims. `noblivion learning exclude-notes --file <json>` counts reviewed notes. Add `--apply` to exclude them, record the reasons and withdraw their claims. Use `undo-exclude-notes` with the same file to restore the notes. The next merge derives their claims again (NOBLIVION-302).

## 0.1.58 - 2026-12-26

- The offline miner checks one lesson per request, rejects one-message preferences, code-only proof, pasted user text and unquoted numbers, and drops claims that the check marks as unquoted (NOBLIVION-295). It also checks standing rules, quoted commands, comments, sentence boundaries and negation. A second request checks for contradictions and lasting use. A one-token gate checks usefulness and support before these requests.

- The offline miner compares lessons without thinking, copies both statements, and uses code to choose the action (NOBLIVION-295).
- The offline miner corrects shifted line numbers, tests copied unsupported words against the proof, and checks a lesson once more after removal of unsupported sentences (NOBLIVION-295).
- The offline miner checks file paths and command options against quotes and adds missing path evidence from the same source (NOBLIVION-295).
- The offline miner extends partial line quotes to sentence boundaries within the visible source text (NOBLIVION-295).
- The offline miner asks for each statement of a lesson whether the quotes say it, and removes an added statement or drops the lesson (NOBLIVION-295).
- The offline miner reads at most 12,000 characters in one request, because smaller requests find more useful notes (NOBLIVION-295).
- `tools/eval_thresholds.py` also measures the subagent rules floor on 36 made-up task texts, which are longer than prompts. The floor stays 0.68: it shows 16 of the 29 expected notes and 6 wrong ones there. This curve is a report without a gate; the gate on the prompts does not change (NOBLIVION-79).
- A config file that is missing, empty or does not name a `recall.env` variable now gives the same prompt recall as the shipped file: the ranked index with rule rows, apply lines, re-rank, dedupe and label rows, 9000 characters and 2000 query characters. A switch that you removed from `recall.env` is on again; set it to `"0"` to turn it off (NOBLIVION-61).
- The offline miner is cheaper: the read step lists at most 12 short points and 8 lessons, and the written check runs only when a quote gate scores below 0.9 (NOBLIVION-295).
- The store can save the lessons of the new miner: a note then shows when the lesson applies and why, and each change records its miner and job. The new category `fix` never becomes `proven_fix`. Schema version 9 adds five empty columns to `learning_revisions`; the store makes a backup first (NOBLIVION-296).
- The nightly run uses the new miner by default. Set `"miner": "old"` in `learning.json` to keep the old one. Each call of the new miner reserves 300 seconds, so check `budget.max_seconds` and `budget.max_busy_share` before you update. A model server without token probabilities or grammars keeps the old miner, and the log and the morning report say so. One lesson that fails its validation no longer fails its job. The morning report names the miner and counts strengthened and dropped lessons (NOBLIVION-296).
- With the new miner, the nightly run reads the newest session text first; the reserved share for merging does not change. `noblivion learning undo-night --date YYYY-MM-DD` counts the note changes of the new miner in one night, and `--apply` undoes them. A note that changed later is listed and not touched (NOBLIVION-296).
- A learning worker takes its next job without a long lock on the store. On a large store the planning of batch items held the write lock for 2 to 4 seconds, so other writes failed with "database is locked" and a learning job could lose an attempt (NOBLIVION-296).
- A learning job that meets a locked database goes back to the queue with `DatabaseLocked`, waits `worker.retry_delay` seconds and keeps its attempt. Before, a slow disk could use up the attempts of a job. Other database errors still count an attempt (NOBLIVION-296).
- The new miner keeps fewer wrong lessons: a lesson needs a score of 0.90 for its quotes, before 0.85, and each statement needs 0.70, before 0.5. Before a lesson strengthens a note, one more short question asks whether the note already says the same; if not, the lesson becomes a new note. A lesson with quotes from tool output only no longer replaces the text of a note, because tool output can show an old copy: it becomes a conflict (NOBLIVION-296).

## 0.1.57 - 2026-12-23

- New miner for a local model, for offline evaluation only: it writes lessons in its own words, takes exact proof from line numbers in code, checks each lesson in a separate request and compares it with the closest notes. `tools/eval_miner.py` runs it on a copy of the store. The nightly run does not use it yet (NOBLIVION-295).

## 0.1.56 - 2026-12-22

- `noblivion learning prune` and the hourly prune also drop the source links and budget rows of finished consolidation and draft jobs past retention, drop the source links of done and cancelled draft jobs at once, and clear the saved progress of finished job rows that stay. The output counts these rows as `progress_cleared` (NOBLIVION-143).
- Consolidate jobs continue when a proposal, support check or equivalence check reaches the model output limit. Split proposal units, record saturated single notes and skip checks with overflow. Resume jobs with a saved output-limit hold without sending the held request again (NOBLIVION-294).
- One bad answer or a few transient errors no longer end a consolidate job. An invalid reply, a failed format retry, or an answer that the store refuses twice splits the proposal unit or skips that one check, and the job records the reason. A finished step renews the attempts of the job, so only repeated failures at the same step exhaust it (NOBLIVION-280).

## 0.1.55 - 2026-12-22

- Consolidate jobs keep finished units when notes change, check current revisions before saving claims, and defer new notes to a later slice or pass. Keep note IDs and revisions in slice progress and load note text when needed. Ask again when the store refuses a saved answer. Protect merges with answered calls from cancellation by newer copies (NOBLIVION-294).

## 0.1.54 - 2026-12-22

- The learning night alert no longer appears after a night with only successful merges or only cancelled jobs (NOBLIVION-294).

- Extract jobs in large folders store a digest of every managed note revision and keep only the selected nearest notes in comparison progress. Refreshes reuse valid comparisons and select from the full current note set. Jobs with a saved list snapshot can resume (NOBLIVION-293).

- Reserve 15% of each configured learning window for consolidation by default, rotate folders, and return a merge lease at a call boundary when its share is used and other work is due. Write private morning reports with queue, lesson, call and merge counts. Show a recent alert in the store log, learning status and SessionStart when work waited without a saved or updated lesson. Add `noblivion learning night-report` (NOBLIVION-294).

## 0.1.53 - 2026-12-22

- Learning context matches prompt words before loading and checking evidence. A context or summary request timeout no longer pauses recall in other sessions. The store logs the method and path of a disconnected request without its query text (NOBLIVION-291).

## 0.1.52 - 2026-12-14

- `noblivion learning exclude-noise-facts` shows other active notes that share sources with matching facts. Apply keeps those notes active and reports active note counts before and after cleanup (NOBLIVION-289).

- Learning skips more raw fact fragments, including bare paths, code fragments, test totals, diagnostic lines, and one-time check results. New extraction jobs use the expanded gate and prompt. Started extraction jobs keep their saved contract (NOBLIVION-289).

## 0.1.51 - 2026-12-14

- `noblivion learning exclude-injected` previews active notes learned from injected Claude Code records and excludes them with `--apply`. Back up the database before applying (NOBLIVION-288).

- Learning skips facts that are raw transcript fragments, and `noblivion learning exclude-noise-facts` previews or excludes matching stored facts (NOBLIVION-289).

## 0.1.50 - 2026-12-13

- Claude Code learning capture now skips `isMeta` user records. Claude Code writes skill bodies and tool guides into the transcript as such records; capture marked them as direct user text, so a tool's design guide became learned user preferences (NOBLIVION-288).
- An extract job whose source text fails the secret check in a later window now fails permanently before the first model call, with the same error "unsafe final provider context". Before, the earlier windows used model time first. The worker checks the first request of every pending window up front; the check before each call stays, because a continuation also holds model output (NOBLIVION-285).

## 0.1.49 - 2026-11-26

- A consolidate job finishes in a large folder instead of failing with DerivationCoverageExhausted. The job works in slices of at most 512 notes and keeps the slice cursor across a restart. A proposal reply with twelve claims splits its unit in two halves instead of failing the job. The support check and the equivalence check see only the unit the claim came from; a check that does not fit, or a single note that still fills a reply, is recorded and does not fail the job (NOBLIVION-284).

## 0.1.48 - 2026-11-25

- One consolidate job per folder per night. A new consolidate request on a folder with a pending job that has not started joins that job and adds no row; the job reads the current notes at its first lease. Two consolidate jobs on one folder are never leased at once, and a newer job waits while an older started job on the folder waits for its retry. With a night window, a folder whose consolidate job finished (done or exhausted) in this window waits for the next one. Leasing a job cancels the copies on its folder that have not started, with the last error "folded into the leased consolidate job (NOBLIVION-269)"; the rows stay. A consolidate job follows the folder controls, so a pause or opt-out of one session does not stop it; a folder pause or opt-out still does (NOBLIVION-269).

## 0.1.47 - 2026-11-25

- A consolidate job no longer fails when the model proposes one claim that a content guard rejects. The job drops that claim, records the fixed reason in its progress and stages the rest. Before, the saved reply failed the same check on every retry until the job was exhausted (NOBLIVION-280).

## 0.1.46 - 2026-11-24

- A failed learning job now keeps the fixed message of a LearningError in its last error, so the cause of a failed consolidate job can be read (NOBLIVION-280).

## 0.1.45 - 2026-11-22

- Two flaky fallback tests no longer fail on a slow runner: one counts connections to the store instead of timing the hook, the other lifts the corpus read limit (NOBLIVION-251, NOBLIVION-273).
- Shorten recall rule headers while keeping fetch directions for bare rows and the reminder that earlier rules still apply (NOBLIVION-161).
- Wait for the evaluation store health response before calling real hooks, and include child stderr on failure (NOBLIVION-279).

- The prompt context hook shows a learned note once per session. A note with a new revision shows again (NOBLIVION-282).
- A learned note needs more than plain words in common with the prompt: more plain words are ignored, a trailing dot is cut from a word, and a long prompt needs three shared words (NOBLIVION-283).
- Codex guards receive a host-local journal with usable prompt context. Remote bridges can bind recall to their own MCP server to prevent conflicts between configured workspaces.

## 0.1.44 - 2026-11-22

- Learning context: a note now enters the prompt context only when it shares two real words with the prompt (one, when the prompt holds one real word), and ten words that appear in every prompt on a host (`home`, `phoenix`, `status`, `summary`, `command`, `background`, `each`, `one`, `no`, `not`) no longer count. One shared word of any kind used to be enough, so a long prompt matched notes of other work (NOBLIVION-160). On 60 recent prompts replayed against a copy of the live store, rows fell from 655 to 455 and the injected size from about 63,400 to 47,500 tokens (-25%).
## 0.1.43 - 2026-11-21

- Learning context: the prompt context no longer holds open conflicts, the lines labelled `unresolved/not admitted`. They are proposals that were not admitted, and they were about 47% of the rows in a measured session. `/learning/context` leaves them out of `context` and `conflicts` unless the caller sets `include_conflicts` (`noblivion learning context --include-conflicts`). A conflict whose proposal came from another scope is never shown, even on request, when its target note is in this scope. The hooks do not ask for conflicts. `noblivion_recall` is unchanged (NOBLIVION-276, NOBLIVION-160).

## 0.1.42 - 2026-11-21

- Batch learning: a batch item now takes the creation time of the oldest waiting job whose text it reads, not the plan time. The claim runs the oldest job first over all job kinds, so an item used to wait behind every older extract and consolidate job (NOBLIVION-275).
- The long-run health check C2 now leaves a registered warm-up window (`warmup_days`, 2 virtual days, chosen from the recorded run-d RSS, which settles during day 2; written into the test rules and the run record) out of the `memory_trend` fit, so the one-time day-1 RSS rise no longer fails it; a climb after day 1 still fails. The window counts the days that have rows, so a partial run with rows on day 1 only is fitted whole, and the written rule says the window covers memory only, not latency (NOBLIVION-214).
- A note over 256 KB that only grows at its end now takes a new file hash without a row rewrite: no `content_rev` bump and no chunk sync. The store logs the held-delete warning, and the skipped-file summary, once for each held line until the root is fine again (NOBLIVION-85).
- Hooks: at SessionStart the Claude `learning_capture` hook now writes the fresh-start note and the session scope only. It reads no transcript, queues no batch and wakes no delivery. Capture runs at PreCompact and SessionEnd, as before; Codex capture is unchanged. `CLAUDE_CAPTURE_EVENTS` is now `{PreCompact, SessionEnd}` and `CLAUDE_NOTE_EVENTS` is `{SessionStart}` (NOBLIVION-149).

## 0.1.41 - 2026-11-20

- Batch learning: a batch item now replaces a capture job that holds no saved work (no page receipt, no window position, no decision, no partial-work key, no `--omit-withheld` mark), even when the job has attempts, budget rows or a frozen configuration, for example after a provider outage and a retry. Before, such a job counted as started: the item stopped before its text and the job ran on its own. Capture extension still uses the stricter unstarted test. A job with a page receipt keeps its text and runs to its end as before (NOBLIVION-267).

## 0.1.40 - 2026-11-20

- `doctor`, `learning` and the Codex installer now accept `--root -home-user-project` without an equals sign, as `explain` already did; the join step moved to `noblivion.cli_args` (NOBLIVION-239).
- A nested correction or proof reference without a `source_id` now drops only its own candidate instead of the whole response, and a page whose candidates all failed says "every candidate failed a candidate check" (NOBLIVION-237).
- A learning job whose sources are gone is cancelled with `last_error` "job sources missing (0 present)" instead of with no reason. A started job whose sources changed or lost rows now fails with "job sources missing or changed (N present)" instead of "window configuration changed during a job", and `retry` and `retry_by_error` refuse such a job (NOBLIVION-240).
- `noblivion learning status` counts done jobs whose model proposed no candidate in any window (`zero_proposal_jobs`, per contract and model), and the job keeps a `zero_proposals` flag (NOBLIVION-271).
- `noblivion learning retry --omit-withheld` lets a job that waits on notes withheld for a
  secret finish without them; off by default, their text never reaches a prompt (NOBLIVION-263).
- The hook input check of NOBLIVION-118 now also reads the session transcript:
  once for each session, on PreToolUse, PostToolUse and Stop, it counts the
  JSON lines in the last 4 MB. When 30 or more lines have none in the message
  shape that the hooks read, `input-drift.log` gets one `"kind": "transcript"`
  line and the user gets one `systemMessage` with the Claude Code version and
  the last tested version. A healthy session pays one read.
- Error recall in the store and fused modes now sends the tool names of the
  failed command (`git rev-parse`, `docker exec`) as `target`, so the label
  boost of NOBLIVION-104 works; prompt and subagent recall send none, and no
  quoted text or flag value of the command is sent (NOBLIVION-115).
- A very deeply nested `config.json` no longer stops `noblivion index` or
  `scripts/install.sh` with a RecursionError traceback; it is read as broken
  JSON, like other broken config files (NOBLIVION-92).
- The learning and capture secret check now also finds a JSON Web Key private
  member, an age secret key, a named seed or `priv:` hex value, "the secret/token
  is <value>", a password word with its value on the next line, and line-start
  secrets after `\r`, U+2028 or other line breaks; an unnamed hex or base64 key
  body stays an accepted limit, and so does a hash prefix such as `sha256abcd1234` after "the token is", which is still withheld (NOBLIVION-262).
- The learning context and the final provider check now also check each note
  and message string as raw text, so a line-start secret or a value on the next
  line is withheld; the whole-note marker swap needs the raw guard first, and a
  context checkpointed before this is isolated again, not failed. Plain words after a marker stay shown with the marker replaced, as before; a word with a digit and a letter after it, a key with a value, or a tail that fails the secret check is withheld (NOBLIVION-259).
- The full health answer now counts a row whose vector is of an older text
  in `embedding.missing_vectors`, and gives `embedding.chunk_vectors_pending`
  for the chunks, so it no longer reports 0 before the backfill is done
  (NOBLIVION-44).
- `scripts/uninstall.sh` now also stops a new store that waits for the lock
  of an old store after a version restart. Before, such a store could start
  later on the kept database from the deleted venv (NOBLIVION-88).
- The learning extractor refuses status and raw-output statements (wait or countdown lines, empty-result markers, on/off lines, bare URLs, dict or JSON dumps, table headers, grep or ls listings) as `statement is operational noise`. The session-start summary and prompt context skip such stored notes and rank the rest by category, then newest first. `noblivion learning noise-scan` counts the stored notes the check would refuse and changes nothing (NOBLIVION-272).
- `NOBLIVION_GUARD_OFF` turns off the note rules of the guard hook (the
  credential guard stays on), `NOBLIVION_MEMORY_FIELDS_OFF` turns off the
  memory fields hook, `NOBLIVION_RECALL_INDEX_MAX_CHARS` is clamped to 10000,
  and the recall docs state the shipped query and output limits (NOBLIVION-61).
- Two hooks that rotate one log at the same time no longer lose the full
  `<name>.1`: the rotation holds a lock on `<name>.lock` and reads the size
  again under it. The next stamp write removes a `.store.hung.*` temp file
  that a killed hook left behind (NOBLIVION-83).
- The trust flush, continuity and error recall logs now move to `<name>.1`
  past 5 MB, and the trust flush sends nothing while `store.hung` is in force
  and writes that stamp when its proof or POST times out (NOBLIVION-81).

## 0.1.39 - 2026-11-19

- Per-session batch learning (NOBLIVION-267), off by default. With
  `"batch": {"enabled": true}` in `learning.json`, the worker runs one batch
  item per session instead of one extract job per capture. An item reads only
  the text after the session's watermark, with no earlier context, and at most
  200,000 characters. When it commits, the watermark moves to its last source
  and the session's unstarted capture jobs that it covers are cancelled with
  the reason `batch`, in the same transaction. A capture job is cancelled only
  when an item or a done job read all of its text: text that an item skipped
  because a started job reads it is never cancelled unread. A retried item whose
  text done capture jobs already read is cancelled at claim. Started jobs keep
  their work and run as before. Items are planned only when a worker may claim, so the night
  window and the load probe apply. With no block, or `"enabled": false`,
  learning works as before.
- With the flag on, a capture job that waits for a pending or leased item of
  its session does not keep an idle store up; the item counts for itself.
- Schema version 8 adds the tables `learning_batch_items` (with the watermark
  at plan time) and `learning_session_watermarks`, and an index on `learning_budget(job_id)`
  (the planner asks each pending job for a budget charge; a claim on a store
  with 62,000 sources and 21,600 budget rows took 0.33 s without it and
  0.03 s with it). No existing row changes. An older release
  refuses the new schema; the migration backup restores the old one.
- `noblivion learning batch-report` adds a `batch` part: items per status, jobs
  cancelled with the reason `batch`, sessions with a watermark and the measured
  model seconds per done item. `noblivion learning status` shows the flag under
  `settings.batch`.
- The first prompt in a project no longer builds the guard table inside the
  prompt hook (NOBLIVION-227). The label rows read the table as it is; when it
  is missing, a detached `guard_table.py --rebuild` builds it and that one
  prompt gets no label rows.
- The joined context of a prompt keeps to one budget of 9,500 characters
  (NOBLIVION-84). Claude Code passes a longer `additionalContext` only as a
  file path and a short preview. Over the budget the learning context gives way
  first, then the other parts from the last one back, each cut at a line break.
- The hook redactor reads each key name once (NOBLIVION-80). Three key-name
  rules and the JWT rule in `hooks/memory_text.py` started again at each `-` of
  a long word, so inputs like `"a-" * 50000` took time in the square or cube of
  their length. They now start once per word; the redacted text is the same.
- The credential guard has a budget of 0.5 seconds per call (NOBLIVION-174).
  Its git probes and folder walks stop there, and a check that stopped and
  found nothing tells the user and logs `credential check timeout`. The error
  line of a guard timeout now holds the step that ran (`stage`) and the time
  used (`ms`). The cause of the logged timeout is not proven yet.
- A label row for a note in the global folder or a shared root now shows
  (NOBLIVION-168). The label rows read the note from the folder its index
  number names (the new table key `folders`), not from the project folder
  only. The guard table version goes to 6, so each table is rebuilt once.
- The order of the prompt rows and the subagent rule rows no longer depends on
  the row limit (NOBLIVION-233). The own-row and older-note steps work on a
  fixed count of top rows (5 for the prompt hook, 3 for the subagent hook);
  the limit only cuts. At the default limits the output is the same.
- The keyword-only gate keeps the rows of a short title prompt (NOBLIVION-231).
  A top row with one informative word of the prompt now passes when it holds
  0.25 of the score the prompt can reach (`GATE_ONE_WORD_SCORE_SHARE`, from the
  recorded off-topic share of 0.211 at most). Only stores with no embedder use
  this gate.
- The text search for a store that does not answer charges the prompt words
  that no note holds (NOBLIVION-226), as the store's keyword gate does. A topic
  word among words from outside the notes no longer carries the share alone.
  The fresh-note rows of a healthy store are unchanged. `FALLBACK_MIN_SHARE`
  stays 0.3: no recorded value exists to set it again.
- The recall nudge adds its line once per session and kind of call, ticket or
  merge (NOBLIVION-223). A later call of the same kind logs `skip_once`.
- The stop check `tests` counts a test run that failed (NOBLIVION-223). A
  turn that ran the tests after its last code change and reports a failure is
  no longer blocked with "no test ran".
- The guard rows budget of a session counts the shown text too
  (NOBLIVION-223). Once the shown rows reach 6,000 characters, a later row
  shows its rule line only, without Apply. Which rows show does not change.
- The recall moments are stated once, in the `noblivion_recall` tool
  description; the MCP server instructions keep only the recall-before-remember
  sentence. The session briefing of the continuity hook is off by default
  (NOBLIVION-223): `NOBLIVION_CONTINUITY_BRIEFING=1` turns it on.
- The first search of a new store process no longer builds the postings of
  every row in both keyword indexes (NOBLIVION-184). A row enters the indexes
  at the first use of a pool that holds it; scores are the same. A search with
  no `root` still indexes every row at its first use.
- The long-run harness gives the memory-sync worker the indexer command of its
  build (`NOBLIVION_MEMORY_SYNC_CMD`, NOBLIVION-192). Before, the worker logged
  `no_indexer` and a new note waited for the 30 s periodic scan of the store.

## 0.1.38 - 2026-11-18

- Learning can run only in a night window (NOBLIVION-266). A new optional
  `schedule` block in `learning.json`, `{"window": "22:00-06:00"}`, names one
  daily window in local time; it may cross midnight. Outside it the worker
  loops claim no job, and a started job stops before its next call with its
  attempt returned and its progress kept, and goes on at the window start.
  No block: no window, as before.
- A strict load probe (NOBLIVION-266). `load_probe.strict` (default false) also
  reads `running_gauge` (default `num_requests_running`). Learning then calls
  only while no request waits and no request of another client runs, and it
  waits while the metrics page cannot be read. Without `strict` the probe works
  as before and an unreadable page lets learning go on.
- `noblivion learning status` shows the window, whether it is open now and the
  strict flag under `settings`.
- New read-only command `noblivion learning batch-report` (NOBLIVION-265). It sizes
  the learning queue for batch learning: sessions behind the pending jobs, the
  characters each job status reads, the part an earlier job of the same session
  also holds, and how many pending jobs hold stored work. No model call, no write.

## 0.1.37 - 2026-11-17

- Learning status shows output and thinking tokens per call (NOBLIVION-261).
  `provider_actual` adds `completion_tokens`, `reasoning_tokens`, their means per
  call, and the counts of calls that reported them. A server without
  `completion_tokens_details` that returns the thinking text apart gives an
  estimate from the text share, counted in `reasoning_estimated`. No text is kept.
- A change of `provider.reasoning_effort` no longer fails started jobs
  (NOBLIVION-261). A started job keeps the effort it froze and sends it on every
  call. A started job with no work freezes again under the new effort. A change
  of model or endpoint still fails a started job.
- The documented A/B result: on recorded extraction windows, `"none"` cut output
  tokens by more than 99% but kept no lesson, so `"low"` stays the default.

## 0.1.36 - 2026-11-17

- Learning can step aside on a shared local model server (NOBLIVION-260). The
  optional `load_probe` block of `learning.json` names a loopback metrics page
  and a gauge (default `num_requests_waiting`). While other requests wait, the
  worker loops claim no job and a job that reaches a call goes back to pending
  with its attempt returned and no lease held, with a bounded back-off of 1
  second up to `max_backoff_seconds` (default 30). A new budget key
  `budget.max_busy_share` (0 to 1, default 1 = off) caps the share of the
  `max_concurrency` call slots that learning keeps busy over a rolling hour;
  a call that would pass it is refused and retried later, with the attempt
  returned. Both are policy budgets read live every 5 seconds and not part of a
  started job's frozen settings, so a change fails no job. With no probe and
  no cap, behaviour is unchanged and no request is made. Details and limits:
  `docs/learning.md`. The probe read is bounded in total by `timeout_seconds`,
  a gauge with a namespace prefix (`vllm:num_requests_waiting`) matches, a job
  that stepped aside keeps an idle store up until its retry, and a cap that
  allows less than one call an hour turns learning off with a warning.

## 0.1.35 - 2026-11-17

- A started learning job of extraction contract 1 or 2 whose semantic stage
  has no answered comparison now uses the nearest-target selection of contract
  3 (NOBLIVION-257): each new add candidate is compared with its 16 nearest
  notes and 16 nearest earlier candidates (8 + 8 when 16 + 16 exceeds the task
  bound), so its semantic calls no longer grow with the note count. Before,
  only such a job over its task bound did this. A job with at least one
  answered comparison keeps the full comparison; an answer that a refresh kept
  (in `covered`, or a candidate a comparison turned into a conflict or left
  unvalidated) counts as answered, and so does a rejected answer that waits for
  its re-ask or format retry, because these name a task or batch by its index.
  The job keeps its contract, windows, stored extraction answers and frozen
  fingerprint. The stage records the switch in
  `nearest_upgrade`, and a refresh after a note-set change selects again
  instead of returning to the full comparison. A contract 2 stage drops the
  batch digest it stored before its first batch call, so the new batches do
  not fail it with "semantic batches changed during a job".
- A read-only legacy note whose only secret signal is an old redaction marker
  after a key no longer makes its learning job wait until it is exhausted
  (NOBLIVION-258). The neutral mark `[...]` reads as a value there
  (`TOKEN=[...]`), so the note stayed withheld and every new note of the job
  in that scope waited on it (`ContextDependencyDeferred`). When the mark
  fails, each whole marker line is now replaced by `[line withheld]`. A whole
  marker line is a name, `=` or `:`, and one redactor token (`***REDACTED***`,
  `[REDACTED]`, `[REDACTED_EMAIL]`) with only spaces or tabs around them. In
  any other withheld line one span `NAME=<marker>`, `NAME: <marker>` or
  `NAME: <scheme> <marker>` is replaced by `[...]`, name and `=`/`:` included,
  but only when it ends the line: only closing punctuation (`.,;)]}"'`) may
  follow it, nothing may follow a scheme span, and no `@`, other line break or
  non-ASCII space may follow it. No word character (Unicode) may be glued to
  either end. The redactor may have masked only the head of a value (a value
  with spaces, a password with `@`, `Digest` parameters), and the rest of a
  value may sit on the next line (an open quote, a shell continuation, a
  folded header, an indented continuation, also past a blank line). So every
  line after a withheld marker line or a cut span must be blank, through the
  end of the text. A line counts as blank only with spaces, tabs and a CR. This fails
  closed: when a span cannot be cut, a cut line still fails the line check on
  its own, non-blank text follows a withheld line, a marker or an upper-case
  `REDACT` is left, or a line fails the secret check without a marker, the
  note stays withheld as before. Lines are cut at a
  newline only, and each part between other line breaks is checked on its own.
  The raw statement must be one that the redactor leaves unchanged, with no
  natural-language secret (also read with its lines joined into one), no
  failed redaction and no key text: a run of 40 base64 characters with upper
  case, lower case and a digit, a line of 32 or more hex characters, an armor
  line, or the words of a PuTTY or OpenVPN key file. The result must pass the
  unchanged secret check as raw text and as encoded note, and so must the kept
  lines joined without the placeholder lines, both with newlines and as one
  line. A statement with "private key" in any case is now withheld before the
  whole-note swap too, so neither path shows it. The line path adds no secret
  check of its own: text that the shared check misses reaches the model, as in
  any note without a marker.
  Learning status counts these notes as `ContextLegacyLineWithheld`. A note
  that is not read-only, or holds any other secret signal, is withheld as
  before. A waiting job builds its context again when it resumes, so no job
  fingerprint changes; jobs that were exhausted this way can be retried with
  `noblivion learning retry --root <root> --error ContextDependencyDeferred`.

## 0.1.34 - 2026-11-16

- `noblivion_recall` can read the older version of a corrected note
  (NOBLIVION-189). `history: true` with one `fetch_id` of a current note
  returns the archived notes that its `supersedes:` line replaced. The fetch
  checks the exact project and root, the current file on disk, the
  learning ledger and memory-use controls, so a forgotten, excluded, edited,
  removed or other-scope note is refused. Ordinary search and fetch are
  unchanged. To keep the tool list within its size budget, the `fetch_id`
  text drops ", instead of query" (the tool text still says it), the three
  host-hook fields say "Host hook sets.", and `include_mined` no longer
  lists its default in the schema (the default is still `false`).
- The semantic calls of a learning job no longer grow with the note count
  (NOBLIVION-243). New jobs start under extraction contract version 3. It keeps
  the windows and batches of version 2, but compares each new add candidate only
  with its 16 nearest managed notes and its 16 nearest earlier candidates of the
  job, not with every note of the scope. Four of the 16 places go to the best
  BM25 keyword matches, the others to the highest cosine similarity of the
  embeddings (stored note vectors; a note without one and each candidate are
  embedded with the store's model). A scope with at most 16 notes is still
  compared whole, and each selected pair still needs one explicit relation. The
  selection is stored with the semantic stage, so a resume builds the same
  tasks. Without an embedding model, or with a remote model that may not receive
  transcript-derived text, the keyword matches come first and the rest of the
  scope fills the free places in a fixed order, so each candidate still gets
  16 note targets. The job lease is renewed for each embedding call. When the
  model is set up but gives no vector (it still loads, or a call fails), the
  job waits 5 minutes as `SemanticEmbeddingUnavailable` and keeps its attempt,
  for up to 288 such waits. A job of version 1 or 2 with partial work keeps its version
  and its full comparison. When that full comparison exceeds the task bound of
  the job and no comparison has run yet, the job takes the nearest selection
  (16 + 16, else 8 + 8) instead of failing with "semantic reconciliation exceeds
  bounded task count". So `noblivion learning retry --root <root> --error
  "ValidationError: semantic reconciliation exceeds bounded task count"` can
  now finish such jobs.
- The stored semantic stage of a learning job keeps the note snapshot once,
  not one copy per new add (NOBLIVION-243). With about 50 adds and 275 notes
  the copies made the job progress exceed its 1 MiB limit, and the job failed
  with `LearningError` after all its semantic calls.

## 0.1.33 - 2026-11-16

- A hung provider no longer exhausts learning jobs (NOBLIVION-255). A provider
  that accepts the connection and never answers ended each call as
  `Provider:timeout`, which counts an attempt, so a job ended after about
  15 minutes and the worker loops did not pause. Now a call that times out with
  no answer is followed by a one-token request to the same chat completions
  path and model, with a deadline of at most 20 seconds. If that request gets
  no answer either, or meets an outage error, the call is
  `Provider:unavailable`: the job waits and keeps its attempt, and the worker
  loops pause, as for a refused connection. If it gets an answer, the server is
  up and the request itself is too slow, so the timeout still counts an
  attempt. A busy server can keep the one-token request in its queue, so a
  check with no answer makes the call `Provider:unavailable` only when no call
  of the store got a real answer in the time of one call and one check before
  it. The check does not use `GET /health` or `GET /v1/models`, because a
  server can answer those and still hang on completions. The check runs inside
  the budget reservation of the call that timed out, and its time counts in
  that call's measured seconds and in `provider_metrics.seconds` of the job.

## 0.1.32 - 2026-11-16

- A provider outage no longer exhausts learning jobs (NOBLIVION-253). A
  refused, reset or unreachable connection and a 429, 502, 503 or 504 answer
  are now `Provider:unavailable`. The job waits with a delay that grows from
  `retry_delay` to 15 minutes and keeps its attempt, for up to 200 such waits.
  A successful provider call starts the delay of the job at `retry_delay`
  again. The worker loops pause together while the provider is down, and only
  a real provider answer ends the pause. Any other 4xx or 5xx answer, a 500
  included, still counts an attempt as `Provider:transport`.
  `noblivion learning status` shows `provider` as `unreachable` for the whole
  store, with the waiting job count and the time the outage began, and
  `noblivion learning retry --error <code>` retries every exhausted job of a
  scope with that last error.

## 0.1.31 - 2026-11-16

- New learning jobs need fewer model calls (NOBLIVION-241). They start under
  extraction contract version 2: a window holds two times `window_chars`, a
  window or split piece with no tool text and no direct user text gets a
  `no_lesson` receipt with no model call, and one semantic call compares up to
  8 candidates and 64 (candidate, target) pairs. Every pair still needs one
  explicit relation, and every evidence and secret check stays. A job measured about 57
  calls (median) and 87 (p90) under version 1. On 470 recorded jobs of a live store
  the simulated median falls from about 67 to about 19 calls per job (p90 123
  to 35) at today's note count. Three times `window_chars` gave 3 `length`
  results and 4 rejected replies in 30 window calls on the local model; two
  times gave 1 and 3. A job that an older release froze but that has
  no partial work (no completed window, page receipt, semantic stage,
  decision, format retry, output-limit hold, length split or rejected window)
  freezes again under version 2
  when a worker leases it, so the waiting backlog also needs fewer calls. A
  job with partial work keeps contract version 1 and resumes with version 1
  windows and calls. Consolidation and draft jobs keep version 1.
- A version 2 job whose semantic batches differ on resume from the batches it
  started with fails with `semantic batches changed during a job`. Before, the
  stored batch counter could skip or repeat comparisons (NOBLIVION-241).
- A version 2 semantic batch whose answer parses but does not match the
  batch is asked again up to 2 times, as in version 1. Past that bound each
  task of the batch is asked alone with the version 1 prompt, so one bad item
  drops only its own candidate. A batch sends only the tasks whose candidate
  is still an add. A version 2
  job keeps its finished batch comparisons when another job stores notes, as
  version 1 does (NOBLIVION-250).

## 0.1.30 - 2026-11-15

- A learning job no longer starts its semantic stage again from the first
  comparison when another job in the same root stores notes. The job keeps
  each comparison whose note is still current with the same revision. It
  compares only with new or revised notes. A candidate that a removed or
  revised note blocked is compared again with all current notes. The refresh
  builds the comparisons for every current note. The write transaction still
  stores an add only when its snapshot equals the current note set. The job progress and `learning status` show
  `semantic_restarts` and `semantic_reused`. The job fingerprint stays the
  same, so started jobs keep their progress, also a stage that 0.1.29 saved
  (NOBLIVION-250).
- Learning no longer stops 30 minutes after the last prompt. The store does
  not stop for idle while one of its learning workers holds a job, or while a
  pending job can run now within the budget. A job that no worker can take
  (paused, scope not enabled, budget spent, no attempts left) does not keep the
  store up. At a clean stop (SIGTERM or idle) the store gives back the jobs
  its workers hold: each job is pending again, keeps its progress, and does
  not lose an attempt. Before, each stop cost each leased job one attempt
  through "lease expired" (NOBLIVION-248).

## 0.1.29 - 2026-11-15

- One exhausted extraction window no longer fails a whole learning job. When a
  continuation page drops all twelve of its candidates, that window stops with
  an `exhausted` page receipt, and the job goes on with its next window, as for
  a rejected window. No dropped candidate is stored. The job progress and
  `learning status` show the count as `exhausted_windows`. The hard decision
  limit still ends the job. The job fingerprint stays the same, so started
  jobs go on, and an explicit retry of a job that an older release exhausted
  this way finishes (NOBLIVION-247).
- One bad semantic comparison answer no longer fails a whole learning job. An
  answer that parses but does not match its task, for example "invalid semantic
  target" or "incomplete semantic comparison", is asked again up to two times
  with a fixed note. Each call is charged to the budget. After the last try the
  one affected candidate is not stored, and the job goes on. When two windows
  give one logical key two different decisions, all decisions with that key are
  dropped, and the job goes on. The job progress and `learning status` show
  the counts (`semantic_reasks`, `rejected_candidates`) without candidate text.
  The job fingerprint stays the same, so started and retried jobs go on
  (NOBLIVION-240).

## 0.1.28 - 2026-11-14

- A learning window whose model output reaches the output token cap no longer
  defers its job every hour without end. The worker splits that window in two
  halves and goes on with each half. A single part is not split below 2048
  characters, and nothing splits past three levels. At that floor the piece
  gets a `rejected` page receipt and the job goes on. A cut-off output is never
  stored as candidates. The window plan and the job fingerprint stay the same, so a
  started job goes on. A job that an older release deferred on this result
  resumes with the split. A deferral that gives the attempt back, for a length
  result of a semantic call or for `ContextDependencyDeferred`, now happens at
  most 24 times per job. After that each deferral counts an attempt, so the job
  ends (NOBLIVION-245).

## 0.1.27 - 2026-11-14

- A learning window whose model response fails a response failure class (for
  example an authority claim or quoted evidence) no longer fails the whole
  extraction job. No candidate of the response is stored, as before, and the
  budget still charges the call. The window gets a `rejected` page receipt,
  its unit index goes into `rejected_windows` in the job progress, and the job
  goes on with the next window. Learning status shows the count in
  `rejected_windows`, and an explicit retry keeps these receipts. A schema or
  unclassified failure still fails the job. A started job keeps its execution
  fingerprint. A `rejected` receipt written by an older release still fails
  the job (NOBLIVION-244).

## 0.1.26 - 2026-11-14

- The store runs up to `budget.max_concurrency` learning worker loops, so model
  calls run in parallel on a model server that serves several requests at once.
  Before, the store ran one loop and `max_concurrency` only limited
  reservations. Each loop claims jobs through the job lease with its own
  database connection. One supervisor prunes, projects and indexes. A change
  of `max_concurrency` in `learning.json` takes effect without a restart, up
  and down. The loops of one store take turns for call slots, and a started
  job uses the current budget on its next call, so a scale-up or a scale-down
  does not defer a started job with `BudgetExceeded`. A worker that waits for
  a call slot renews its job lease. The default stays 1, and at most 16 loops
  run (NOBLIVION-242).
- Learning jobs now run back to back. Before, one job started every 5 seconds;
  now a worker loop claims the next job as soon as its last job is done, also
  at `max_concurrency` 1. At N loops, `max_calls` and `max_seconds` therefore
  run out about N times faster in wall time. `max_seconds` charges at least
  `worker.timeout_seconds` for each call. Jobs that add notes to one root at
  the same time may repeat their semantic comparison, and each repeat is one
  more model call (NOBLIVION-242).
- A call refused only because `max_concurrency` reservations are open is
  retried after `worker.poll_seconds`, not after the budget window. Before, a
  store that stopped during a model call left that call reserved for up to
  `timeout_seconds` + 30 seconds, and the next process deferred each job it
  claimed in that time by an hour. The job keeps its attempt, and
  `noblivion learning status` shows "waiting for a call slot". A worker that
  waits for a call slot also checks for a stop before it takes a free slot, so
  no new call starts during a shutdown (NOBLIVION-242).

## 0.1.25 - 2026-11-14

- One extraction candidate that fails a check of its own values no longer ends
  the whole learning job. The worker drops that candidate and keeps the valid
  rest of the model response. These checks drop: text length, logical key,
  scope, the evidence checks (exact unique quote, statement in the evidence,
  general-scope evidence, no question, human, direct-human and observed-fact
  evidence, evidence inside the model window), the observed and effective
  dates, the reconciliation target, the correction and the fix proof. These
  still reject the whole response: a secret, invalid JSON, the response
  envelope, the candidate schema (fields, field types, enum values), an
  authority claim, quoted or injected evidence and an unknown source. A dropped
  candidate is checked for these too, in all its fields and references, so the
  order of checks or evidence items does not change the result. What a
  candidate needs to be accepted does not change, and an explicit edit keeps the
  strict check. Saturation counts the raw proposals, so a page of twelve with a
  dropped candidate still asks for the rest. Started jobs keep their frozen
  fingerprint (NOBLIVION-237).
- A read-only legacy note that holds only an old redaction marker, such as
  `***REDACTED***`, goes to the model with the neutral mark `[...]`. Before,
  the secret check withheld the note and every new note of the job waited on
  it. The unchanged secret check runs again on the result: a live secret, a
  natural-language secret or a failed redaction still withholds the note
  (NOBLIVION-237).
- `noblivion learning status` shows `candidate_mismatches`: text-free counts of
  dropped and rejected candidates by class. An exact-quote failure has a detail:
  `repeated`, `whitespace`, `case`, `typography` or `absent`. Each job keeps a
  record per page with the cited source IDs. The records of one job use at
  most 256 KiB, so they cannot push the progress row past its 1 MiB limit
  (NOBLIVION-237).
- Pruning keeps the sources of an exhausted job while the job is within
  `retention_days`, so `noblivion learning retry` can still run it. Retry does
  not reset the age of the job: the next prune cancels a retried job that is
  still pending when its creation and its newest capture are older than
  `pending_days` (14 days by default) (NOBLIVION-237).

- A change to the learning budget, `enable_consolidation`, `max_attempts`,
  `lease_seconds`, `retry_delay`, `poll_seconds` or `timeout_seconds` in
  `learning.json` no longer fails started jobs with `window configuration
  changed during a job`. A started job freezes only the request part: windows,
  context and output size, coverage limits, provider, model, reasoning mode and
  a new version of the learning prompts and schemas. Jobs started by 0.1.24 and
  earlier continue when their stored configuration proves the frozen value and
  its request part is unchanged. A test fails when a new worker or budget field
  is not classified (NOBLIVION-236).

- Gate 0 of `tools/eval_suite.py` reads dated bench amendments
  (`gate0/amendments_*.json`). An amendment can name an equivalent lesson for a
  case; a check then passes on that lesson too and records it in a `matched`
  key. The frozen case files stay unchanged, the amendment files count in the
  bench digest, and an amendment that names an unknown case or a note that is
  not in the memory stops the run (NOBLIVION-228).

- Gate 0 of `tools/eval_suite.py` reads the rows the model sees in the JSON
  output of the guard, error recall and subagent hooks. A found lesson now has a
  rank on those checks; before, the rank was always empty. Pass counts do not
  change (NOBLIVION-228).
- Error recall now acts on a Bash failure that has an exit code and no error
  line (`gh pr checks` exits 8 while a check is pending). It shows a note only
  when the note's description or rule names the command and its subcommand and
  speaks of an exit code. A pipeline, a list of statements and a command whose
  exit is an answer (`grep`, `diff`, `test`) are skipped (NOBLIVION-228).
- The hook re-rank and the store's keyword values for it give a stop word
  (`the`, `between`, `until`) a score only where it is rare, in at most 1 of 20
  files, as the store's match rule does. A row that shares only `the` with the
  prompt no longer gets a keyword rank it did not earn (NOBLIVION-82).
- In keyword-only mode (no embedder) the prompt index no longer gives rows to an off-topic
  prompt that shares one rare ordinary word with a note ("capital", "translate") while its other
  words are in no note. The rare-word rule of the relevance gate now also needs the top row to
  reach 0.12 of the BM25 score that the query can reach, where a word the pool does not hold
  counts at the highest idf (`GATE_MIN_SCORE_SHARE`). On the 5,000-note scale fixture the
  off-topic prompts with 0 rows went from 85 of 100 to 95 of 100 (19 of 20 in each project);
  no on-topic set lost a hit. Hybrid answers and the search route are unchanged.
  `tools/eval_keyword_gate.py` measures it (NOBLIVION-153).
- The doctor knows the `stop.notify_phrases` config key (a list of regular expressions for
  the `notify` stop check), so a valid config no longer warns `config_unknown_keys`. The test
  that scans the hooks for the keys they read now also finds a read through a module alias
  such as `_CFG` (NOBLIVION-230).

## 0.1.24 - 2026-11-14

- The doctor knows the `recall.nudge`, `recall.nudge_shadow`, `recall.nudge_tools`,
  `recall.nudge_commands` and `stop.reminders` config keys, so a valid config no longer
  warns `config_unknown_keys`.
- A compaction now also resets the guard's show state of the agent: the row and full-text show
  counts, the row, label and everyday budgets. Rows shown before the compaction show again with
  their text. Deny counts, failed run-first commands and the table error note stay (NOBLIVION-56).
- The prompt hook no longer goes silent when the store is down, cold, slow or paused
  after a timeout: it shows rows from a local text search of the note files, marked
  `[fallback]` and redacted as the store redacts its rows, and says so once per
  session. A note written in the last minute that the store has not indexed yet is
  added the same way, marked `[new note]`. With a healthy store and no new note, the
  output is unchanged (NOBLIVION-224).
- The `store.hung` pause is probed after 5 seconds and removed when the store answers
  (NOBLIVION-224). A slow trust report no longer pauses the prompt rows (NOBLIVION-89).
  A shorter call no longer replaces the budget of a longer one in the pause, and a new
  store with a reused pid and port no longer counts as the store that hung (NOBLIVION-90).
- The guard now checks text that `echo` or `printf` pipes to a shell (`echo '...' | bash`)
  and the stdin of a container shell (`docker exec -i`, `podman exec -i`, `docker compose
  exec`, `kubectl exec -i`) as commands, so a deny rule fires on them. The same text read by
  any other program stays data (NOBLIVION-96).
- The redactor (NOBLIVION-74) now masks a YAML list item
  `- pass: value`, `PASS: value` in capitals when the value is random
  (`Zx9qLm2Pw7Rt`; a test name stays), a token key with a whole number of 10
  or more digits (`token: 1234567890`; a count of 9 digits or fewer stays), and
  the short last line of a key block whose END line is cut off. It keeps
  `pass: test_name`, `x_pass: in-progress` and `mkdir -p x`: two joined words
  are not a secret value, and `-p` counts only before a value that looks like a
  secret. Both redactors, the store and the hooks, follow the same rules.
- After a redactor version change the index scan also redacts the stored text
  of rows that have no file to read: mined rows, imported rows, archived and
  deleted rows, and rows whose file or folder is missing (NOBLIVION-73). Before,
  these rows kept text of the old rules. The scan result reports them as
  `redacted_in_place`.
- The stored head of a file over 256 KB keeps no part of a secret that runs on
  for more than 64 KB after the limit: a key block with a late END line, a long
  `<password>` value, a long email name in a run with no space (NOBLIVION-91).
  The wider redaction now ends with an end for each such rule, so a secret
  still open there is masked from its start and the head stops in front of it.
- The redactor masks a key block with no END line and a header name with a
  digit (`X-Key-1:`), and the data lines of a cluster Secret in JSON
  (`"kind": "Secret"`) and with the `!!str` tag. A UTF-16 or UTF-32 file with
  a byte order mark is read as text. The redactor version is 6, so the first
  index scan after the update writes the notes again (NOBLIVION-91).
- The index route redacts a start of a long title or summary line, not the
  whole line: a 256 KB line cost about 0.14 s for each row (NOBLIVION-86).
- A fault in one background jobs tick no longer stops the jobs loop; a stopped loop
  shows as `index_state: stopped` in /health. A stalled embedding server costs one
  batch timeout and one row timeout, and the jobs stop before the HTTP server.
- Embedding backfill notices a new vector size from the model. A failed backfill
  pass or a failed consent read retries later instead of waiting for new content.
- Duplicate merge planning stops when dedup consent is revoked or unreadable.
- Show one notice for each session when the Claude Code hook input lacks a field that the
  hooks read (for example after a field is renamed), and write one line for each session to
  `input-drift.log` in the data dir. The hooks still fail open and never block the prompt.
  Complete input gives the same output as before (NOBLIVION-118).

## 0.1.23 - 2026-11-09

- Turn on automatic learning for stores with an explicit scope and valid local
  model configuration. Existing contribution controls and explicit opt-outs still apply.
- Keep guard deadlines effective when Python cleanup swallows an alarm; preserve nested
  rebuild limits and restore signal state.
- Inspect repeated credential-path arguments once per command stage, preserving decisions
  while avoiding repeated filesystem work.
- Repeated embedding backfills skip unchanged note text and hashing while retaining
  missing-vector repair, retry, consent, model and chunker invalidation checks.
- Multi-root recall reads and publishes the corpus cache once per load, while preserving
  root precedence, changed-file detection and lazy token reads.

## 0.1.22 - 2026-11-09

- Codex journals now mask secrets identified by structured field names while preserving
  safe surrounding fields. The adapter reuses its loaded redactor across event values.
- Recall computes label boosts once per file and stops writing the unused candidate ID
  map to its session cache. Ranked results and displayed-row fetch behavior stay the same.

## 0.1.21 - 2026-11-02

- Explicit memory saves accept optional `supersedes` filenames for existing notes in the
  same memory folder. The normal indexer archives their rows after the new note is saved;
  source files remain unchanged. Invalid or unsafe targets are rejected before writing.

## 0.1.20 - 2026-11-01

- The remote Codex bridge has an explicit read-only health command for scope, versions,
  local controls and capture counts. Unknown acknowledgement and chat-control state stay
  explicit. Doctor checks remote routing and recall matchers without running SSH commands.

- Learning now isolates unsafe or oversized existing notes and defers claims whose
  reconciliation depends on withheld statements. Safe statements and evidence remain
  usable; hidden correction evidence produces a visible deferred conflict.
- Learning reports distinct provider failures and measured call durations separately
  from reserved budgets. Output-limit responses hold an identical request without
  exhausting retries. A reviewed change to model, reasoning mode or output limit can
  resume the held request while preserving validated pages and budget charges.
- Codex capture runs at session points. Retention preserves late sources and conflict evidence
  while removing expired work; diagnostics report database size and job counts.
- Put the marketplace description in its supported metadata field so the Claude plugin validator accepts the package.

- Memory fetches and expanded top hits wrap long lines instead of clipping their tails. Output
  remains bounded and sanitized, and a top hit that exceeds the body limits is labelled partial.

## 0.1.19 - 2026-10-31

- Zero-token replay against 0.1.18, on one stored input set (gate 0 and the replay suite, no model
  calls; the host was busy, so the milliseconds are not comparable): gate 0 cases 12 to 14 of 14, checks
  40 to 43, delivery not lower. Re-sent tokens in the replay 30.5M to 15.3M (-50%), prompt characters per
  hook event 1,306 to 330, guard characters per call 137 to 74, subagent characters per show 2,353 to 862,
  fixed characters per API call 3,082 to 2,452. Prompt rows per prompt
  rose from 1.81 to 2.08. Keyword-only test 4 slots with the lesson in rows fell from 7 to 6. A paid
  comparison against stock Claude Code memory has not been run for this build.
- Upgrade: the one-process hook dispatcher replaces the separate hook commands on install. The warm
  prompt hook (`mcp_tool`) is off until the file `warm-prompt-hooks` exists in the data folder.

- The recall hook no longer builds a keyword index on every prompt (NOBLIVION-157). The store keeps the
  sub-token words of every file in a second shared index and answers the two BM25 values of the re-rank
  (`lex`, asked for with `lex=1` on the index route) for the rows it returns; the hook uses them and the
  re-ranked order, the fused scores and the join count are the same. The corpus cache keeps no tokens any
  more (cache format 4); an older store that sends no values makes the hook read the tokens from the files
  as before. On the scale fixture at 20,000 notes, with the biggest project of 4,445 notes, the hook
  process takes 264 ms at p50 and 269 ms at p95 (before: 731 ms and 784 ms at a busier host); the corpus
  load is 42 ms (was 318 ms) and the 293 ms BM25 build is gone. The store process peaks at 828 MB.
- One hook command per event (NOBLIVION-162, step 1 of 2). `hooks/dispatch.py EVENT` runs the modules
  of SessionStart, UserPromptSubmit and PreCompact one after the other in one Python process, and prints
  one merged answer. `hooks.json` starts it in place of the old commands: a prompt starts 1 hook, was 3;
  a session start 1 waited for and 1 in the background, was 6 and 1; a PreCompact 1, was 2. Measured on a
  scratch HOME with a local fake store (30 interleaved runs of both builds, the commands of an event
  started in parallel as Claude Code does): CPU of a prompt 107 ms to 50 ms, of a session start 146 ms to
  55 ms; per turn of 1 prompt, 3 Bash calls and 1 stop, 14 processes to 12 and 372 ms of CPU to 317 ms.
  The wait does not fall: the old commands ran side by side and the modules now run in turn (a prompt
  49 ms to 51 ms), so this step saves CPU and process starts, not time. Rules:
  - The deny paths stay their own command hooks: `guard_hook.py` with the credential guard is not in the
    dispatcher, so a deny and a fault there are those of one process. The background hooks
    (`memory_sync_hook`, `trust_flush`, `version_check`) and the Stop check stay their own commands too,
    because Claude Code would wait for them inside the dispatcher.
  - A module runs as its own process would: its own stdin, `sys.argv`, environment and working
    directory, and a time limit of the old `timeout` of its hook (the dispatcher's limit is their sum, at
    most 60 s). A module that raises, exits, runs too long or changes the environment does not change what
    another module prints. Exit 2 stays a blocking error; any other non-zero code drops the stdout of that
    module, as Claude Code does.
  - One module with output: its stdout passes through byte for byte. Several: the `systemMessage` and
    `additionalContext` texts join with a line break in the old order, and plain text counts as context.
    The model reads the contexts of one event as one block, not as one block for each hook.
  - `tests/test_hook_dispatch.py` runs the old commands and the dispatcher on the same events (prompt,
    each session source, each compact trigger) and compares exit code and stdout of every module.
- The prompt hook can run with no new Python process (NOBLIVION-162, step 2 of 2), off by default. Create
  the file `warm-prompt-hooks` in the data dir and `hooks.json` hands the prompt to an `mcp_tool` hook: the
  MCP server of the plugin, already running, forks a child that runs `dispatch.py UserPromptSubmit` and
  returns its answer as the hook output (the tool `noblivion_prompt_hook`, listed only while the file is
  there). The prompt command in `hooks.json` now starts with a shell test of that file and steps aside when
  it is there; without the file nothing changes, and the `mcp_tool` hook answers an empty text. Remove the
  file to go back. Measured on a scratch HOME with a store of 1,191 notes (40 interleaved runs of both
  paths, the hooks of the event started side by side): the wait of a prompt 155 ms to 122 ms at the
  median, CPU of a prompt 77 ms to 47 ms, Python processes started by a prompt 1 to 0. The rows are the
  same: 108 recorded prompts give the same bytes through both paths (the store time in the
  header masked), and `tests/test_hook_warm_prompt.py` holds the cases. Rules:
  - A store that is down or slow ends the prompt with no rows and no error, as for the command. A fault in
    the child, or a module that exits 2, gives a tool error, which Claude Code treats as a non-blocking
    error: a warm hook never blocks a prompt. The deny paths (`guard_hook.py` with the credential guard)
    stay command hooks, because a failed `mcp_tool` or `http` hook lets the call go ahead before Claude
    Code 2.1.295.
  - The child loads the hook modules fresh and leaves the server as it was, so no state passes from one
    prompt to the next; the rows already shown stay in the session files, as before. A platform without
    `fork` gets no rows from the warm hook: leave the file out there.
  - `type: "http"` is not used: it needs the port and the token of the store in `hooks.json`, and the
    token is a file (the port changes at each start) that Claude Code cannot put into a header.
  - Not checked in a live Claude Code session (no model call was made): that Claude Code fills the
    `input` fields from the prompt event and finds the tool in the server of the plugin as
    `plugin:noblivion:noblivion`. Both follow its documentation and the strings of the installed 2.1.261.
- Note hygiene: a replaced note leaves the rows (NOBLIVION-156). A note with `supersedes: <note name>` in
  its front matter withdraws the named note of the same memory folder at index time, by the path of
  `status: superseded` (the row is archived and the file stays; the next scan brings it back when the line
  goes). After a memory write, the memory fields hook names up to 3 stored notes at a cosine of 0.70 or more
  that share a trigger or a subject label, and says to add `supersedes:` or merge
  (`NOBLIVION_MEMORY_SIMILAR_HINT`, on; it needs a running store and starts none). When two shown prompt
  rows are notes that share 2 or more rare triggers (held by at most 3 notes; 46 such pairs among 814
  real notes, against 1,017 pairs that share any 2), the newer note (the later `modified:` line, else the later
  file time) goes first and the older row ends with "older, a newer note exists"
  (`NOBLIVION_RECALL_OLDER_MARK`, on). `noblivion doctor --duplicates` lists note pairs at a cosine of 0.92
  or more from the local vectors, with no paid call, and `noblivion dedup pairs --min-cosine` takes any
  cosine. `phrase:` is no longer named in the note schema line: no check ever required it, and recall keeps
  its words as keyword text. The scale fixture writes the 20 older and newer pairs of test C21 apart from
  the scales (`supersede/`). The corpus cache file format changes (one more column), so each hook rebuilds
  its cache once.
- The store keeps one inverted index for all pools (NOBLIVION-157). Before, it kept every word of every
  note as its own string, twice, and built a keyword index for each pool again after any change. Now a word is
  one entry in a shared term table, a unit keeps its term counts, and a pool is a filter over the same
  postings with its own document frequencies, so a score is the score of the pool alone, as before. A changed
  note takes its own units out and puts new ones in; a cached pool follows by the units that entered or left
  it. On the scale fixture at 20,000 notes the store process peaks at 721 MB (was 1,768 MB). Scores equal
  `bm25.BM25` over the same pool (tests compare to 1e-9 and the order exactly). New:
  `tools/eval/profile_recall_scale.py`, which times the store, `Ranker.search` and the recall hook on the
  scale fixture. The hook still builds its own keyword index per prompt; moving that into the store is the
  next step of this ticket.
- Guard rules keep firing outside the repository their remedy names (NOBLIVION-173, amends NOBLIVION-155
  part b). The repository a note names now comes from its `violates` regex and its triggers only. A path in
  the rule, the apply text or the examples is the remedy, not the place of the hazard, and scoped the rule
  to that repository: two notes lost their deny or row in the eval suite gate 0 (cases 3a and 7a). The guard
  table is rebuilt once (table version 5).
- Subagent rules show less and match the right task more often (NOBLIVION-159). A subagent sees at most 3
  rows (`NOBLIVION_SUBAGENT_RULES_ROWS`), and only row 1 carries its apply text
  (`NOBLIVION_SUBAGENT_RULES_APPLY_ROWS`); before, up to 5 rows carried it. The cut is by rank, behind the
  relevance floor and the rank-1 rescue. The score window stays off. The measure: on the 10 subagent
  tasks of the held-out dev split, 3 rows hold a relevant note for 9 tasks, the same as 5 rows, and 2 rows
  hold one for 7. When 2 or more saved task texts of any type wait, the hook now waits up to 0.25 s for the
  subagent's meta file, and the log names the way with the count (`SubagentStart:meta:wait2`). Before, only
  texts of one type started the wait, so a second agent of another type was matched by order.
- Landing rules are acted on at the command, not in the prompt (NOBLIVION-164). A note for landing work
  (scope `tool`, and at least half of its command triggers are `git push`, `git worktree`, `git merge`,
  `gh pr`, a merge script or a full test suite run) is no prompt row unless the prompt names a landing action
  (merge, push, pull request, `PR`, worktree, rebase, release, deploy, the test suite). A task that does not
  land code no longer reads a rule that sends the model to a worktree, a push and a pull request, and the
  model no longer follows it. The guard shows the note at the landing action (`git push`, `git worktree add`,
  `git merge`, `gh pr create|merge|edit|ready`, a merge script) as a strong row that needs no evidence in the
  call: `gh pr` and `git push` are shared by many notes, so the grading kept the row away from that command.
  Off with `NOBLIVION_RECALL_GUARD_ONLY_LANDING=0` (`recall.guard_only_landing`). The memory corpus cache
  holds `scope` and `triggers` now (cache format 2: the cache is rebuilt once). `tools/eval_suite.py` indexes
  a seed database of an older schema after the store has migrated it. Replay of 1,451 landing commands of 33
  sessions: a landing note was shown at 615 before and at 1,126 after. In the transcripts of the two bench
  campaigns, a run whose prompt does not name a landing action made 11.8 process calls with NOBLIVION and 6.1
  with stock memory (26 and 28 runs); a run whose prompt names one made 5.7 and 6.8 (6 and 4 runs).
- `noblivion explain --hubs` lists the hub notes of the prompt hook as candidates for `MEMORY.md`
  (NOBLIVION-114). A hub is a note shown in more than half of the sessions of the window
  (`recall.hub_days`). It costs its row on every prompt and would cost it once per session in the
  index. The command reads the hub counts only, needs no prompt, writes nothing and never edits an
  index. Two other parts of this ticket were built and measured, and are not in this release: (a)
  embedding the `rule:` and `apply:` lines in the summary chunk moved the gate 0 lesson cosine to the
  prompt by +0.0010 (case 2a) and -0.0009 (6b), and not at all in 6a and 5b (the notes have no such
  lines); no case crossed the 0.68 floor,
  on 50 dev prompts it moved the 101 relevant and 312 other labelled notes by +0.0002 and -0.0001 on
  average, and it lost gate 0 case 1c (a copy of the lesson fell from 0.6851 to 0.6727); (b) counting
  hubs over the first `prompt_rows` rows, not the whole candidate list, raised the hub share of shown
  rows from 0.062 to 0.095 (fewer notes count as hubs). Neither is shipped.
- Guard precision (NOBLIVION-155). Four changes. (a) A deny rule with 3 or more overrides and an
  override rate of 50% or more in 14 days (counted from the `deny` and `override` lines of the guard
  log) shows as a row only; the guard log gets a `quarantined` line and the session-start line names the
  rule ("overridden 32 of 53"). The credential guard is never quarantined. Off with
  `NOBLIVION_GUARD_QUARANTINE=0` (`guard.quarantine`). Replay of 21 days of one guard log
  (`tools/replay_guard_quarantine.py`): of 231 rule denies, the 6 rules that the log shows as overridden
  held 131, and the replay drops 106 of them; the 12 other rules held 100 and the replay keeps all 100.
  (b) New optional note field `where:`, path globs over the working directory, the `git -C` target and the
  `cd` target; a note without it that names a git repository by its path fires only in that repository
  (a linked work tree counts). (c) The deny, the rewrite and the compliant-form check read `python3 -m X`,
  a venv python and `uv run X` as `X`, and `.venv/bin/X` as `X`; `python -u -m X` stays as it was.
  Replay of 105,303 logged Bash calls with one `pytest` rule: 3 hits and 1 rewrite before, 18 hits and 5
  rewrites after, 0 rewrites that apply twice. (d) The memory fields check and the table build report a
  `violates` regex that ends in a fixed path (`docker cp .*:/app/`); the rule is kept.
- Prompt recall keeps the notes of the project folder (NOBLIVION-160, amends NOBLIVION-121 for the notes of
  the project folder only). In a project folder the home notes outranked the folder's own notes, and
  `rules_only` hid every own note without `rule:` and `apply:`. Three rules, behind the new switch
  `recall.own_rows` (on): one of the shown rows is the best row of the project folder that passed the floor,
  when none of the first rows is one; one description row (name and description, 150 characters together,
  no apply text) may show for a project note with no rule fields that is in the first 3 rows (not for a hub
  note); a row of the home folder or of another shared root needs the floor plus the new setting
  `recall.shared_root_margin` (0.02), except the store's rank 1, which the floor and the rescue judge as
  before. The score window of NOBLIVION-151 stays off, so this uses the rank-1 rescue and the weak-match pull
  hit. Replay of the real prompts of two project folders (613 typed prompts, a read-only copy of the notes):
  rows from the project folder's own notes 0 of 951 before and 240 of 891 after (0 of 130 and 26 of 130 in
  the folder with 26 prompts); characters per prompt 763 before and 613 after (2,291 and 2,195 in that
  folder). `tools/eval_suite.py` now reports `own_rows` and rows per folder.
- Keyword-only mode shows rows only when the top row is relevant, and the embedder is warm at the first
  prompt (NOBLIVION-153, takes in NOBLIVION-97 and NOBLIVION-82). Without a cosine no floor can judge a
  row, so every prompt with one non-stop word got its five rows. The prompt index now keeps the rows only
  when the top row holds 2 informative words of the query (document frequency at or under the point where
  the words hold half of all word uses), or when every term of the query that the pool knows is rare (the
  rarest tenth of the word uses) and in the top row, or when the query names a label of the top row.
  A pool under 20 units passes. The search route and hybrid answers are not changed. The store also embeds
  one throw-away query after its model loads and before it reports `ready`, so the first prompt after a
  start does not run over the 1 s query limit and fall back to keyword. A stop word that is in at most
  1/20 of the notes now counts as a match term, so a note whose key word is `until` or `between` is
  found. Measure on a copy of one install store (4,346 units): 20 generic off-topic prompts showed rows
  on 20 of 20 before and 5 of 20 after; 50 dev-split real prompts kept the relevant row in the top 5 on
  22 of 24 where it was there before. The target of at most 2 of 20 is not reached.
- Learning loop writes far less (NOBLIVION-143). Off by default as before. A Claude Code session is
  captured at start, at each compaction and at the end only; the capture hook ignores other events. A
  session has at most one pending extraction job, which later batches join up to about 200,000
  characters. A job names its sources as a range (`learning_job_ranges`, `learning_sources.seq`,
  schema version 7) and not as one row per source. The session-start hook records whether a prompt
  context has any note or claim to use, and the prompt hook makes no store call for a session that
  started with none. New `noblivion learning prune` (counts without `--apply`) and an opt-in hourly
  `"prune"` block in `learning.json` drop stale pending jobs, dead links and unused old sources. The
  measure, with `tools/replay_learning_growth.py` (20 made-up sessions of 80 tool calls, new
  database): per-event capture left 1,600 jobs, 84,660 job-source rows and 25.5 MB; capture at
  session points left 160 jobs, 9,120 rows and 7.5 MB; this change leaves 20 jobs, 0 job-source rows
  (20 range rows) and 5.6 MB, which is the source text. The decision to remove the loop is open
  until 30 days of yield data.
- The credential guard covers more secret sources (NOBLIVION-72). Besides git URLs, it denies a Bash, Read or
  Grep call that would print a file from a closed list: `.env*` (not a template such as `.env.example`),
  `~/.aws/credentials`, `~/.netrc`, `~/.docker/config.json`, `~/.kube/config`, a private key file, a file in
  `/run/secrets`, and a bare `env` or `printenv`. A counting `grep`, `wc`, `sed -i`, a write to a file, and a
  `$( )` that goes into a variable or an argument (`T=$(grep ^T= .env | cut -d= -f2)`) pass. The new class
  takes a `# guard-ok: <reason>` override in Bash and logs `credential-override`; a git URL still has no
  override, also in a command that holds both. The deny text is about 300 characters with one safe form
  (`grep -c '^NAME=' FILE`); the git URL text is unchanged. `NOBLIVION_GUARD_CREDENTIAL_SOURCES=0` turns off
  the new class only. The measure: a replay of 226,107 Bash, Read and Grep calls (2,822 local transcripts, no
  model call, counts only) through the hook code gives 337 would-deny calls (0.15 %, 233 different calls)
  when a grep counts only if its pattern matches a line of a typical file, and 1,259 (0.56 %) when every grep
  that can print counts. The check takes 0.2 ms at the median and 6.4 ms at p99. New: `tools/replay_credential_sources.py`.
- Recall in one call (NOBLIVION-161). A `noblivion_recall` query answer ends with the full text of its
  first hit when that hit clearly leads: a note file, score 0.80 or more, every other hit at least 0.05
  lower (`hooks/recall_hook.py` `leading_hit`). `fetch_id` takes a list of up to 5 ids. The prompt row
  header drops its fetch sentence when every shown row carries an APPLY block. The `recall-first` skill
  says to call recall in the same message as the next independent tool call. The tool list is 1,815
  characters, from 2,457 (descriptions cut; the three reserved fields stay in the schema because
  this change cannot show that Claude Code passes a field the schema lacks). The measure, on the 60 recorded
  query answers of the bench (50 with scores): the lead test fires for 12, and for 5 of them the first
  hit is the lesson of the run. Of the 13 runs that got their lesson through the recall tool, 13 keep it:
  the 8 whose lesson was in a hit line get a superset, and for the 5 that came through a `fetch_id`
  the fetch sentence stays, because the lesson sat on a bare row of a mixed index in 2 of them. Of 55
  recorded prompt headers, 2 drop the sentence.
- Stop checks remind and do not block for the soft rules (NOBLIVION-112). A block makes Claude Code
  run one more model call. In `enforce` mode the `notify` and `lesson` checks (`stop.reminders`,
  `NOBLIVION_STOP_REMINDERS`) now keep their text, and the next prompt hook of the session sends it once
  as `additionalContext`. The `commit`, `tests` and `deploy` checks still block, and a block carries
  the reminders in the same message. On the measured install, 19 of 21 blocks in 502 stops were
  `notify`. The default mode stays `shadow`. The phrases of one report format ("I stop here", a
  "Not done:" label line) are no longer built in to `notify`: add them with `stop.notify_phrases`
  (a list of regular expressions). The correction detector for the `lesson` check has three more
  phrases ("I asked for", "you derailed", "the message above is unreadable"). On 50 labelled prompts
  (16 true corrections, dev split) it marks 13 of 16 with no false mark, was 10 of 16. `noblivion stop
  report` counts reminders.
- Remove the transcript miner (NOBLIVION-154). The SessionEnd hook, the Codex SessionEnd mine step, the
  `noblivion mine` command, its documentation page and its settings table are gone. Error recall no longer
  asks the store for mined rows, so `fused` and `store` modes show memory files only. The measure: a
  replay of 621 logged error queries (422 distinct) against the 502 mined `tool_error` rows, behind the
  error-recall quote gate and the 0.39 coverage floor, gave a gate-passing hit for 25 queries (8 distinct
  errors, 13 query and row pairs). None of the 13 holds a cause or a fix; 8 of 13 only repeat the same
  error the model just saw (0.62, Wilson 95% interval 0.36 to 0.82), so precision on a hit that helps is
  0 of 13. In 21 days of live use one mined row was shown. `src/noblivion/miner.py` stays as a library
  (the importer and the Codex journal share it). Rows already in a store stay and still answer
  `noblivion_recall` with `include_mined`.
- Error recall shows less and shows it more exactly (NOBLIVION-113). A show is the rule and the apply
  (about 300 characters) and the way to fetch the full note, not the body. A note shows once per agent
  of a session. For a command that exits 0, the hook reads stderr and reads stdout only when stderr is
  empty. A note must hold one rare name from the error (an identifier, a module name, a path tail, a
  quoted value) besides quoting its message, so one generic message such as `column ... does not exist`
  no longer shows one migration note every time. A true hit that holds no such name is no longer shown.
- Prompt recall ranks on the text of a task file (NOBLIVION-158). When the prompt is, or starts with, the
  path of a readable `.md` or `.txt` file under the home folder, the query is the first 2,000
  characters of that file and not the path. The hook reads at most 8,000 bytes of a regular file, and
  not through a link that leaves the home folder, a file whose name holds `credential`, `secret`,
  `token` or `password`, or a key folder such as `.ssh`. Any other prompt keeps the prompt text.
  New setting `NOBLIVION_RECALL_TASK_FILE` (config key `recall.task_file`), on by default; the
  `recall.log` note `:taskfile` marks a call that used file text. Replay of 98 path prompts of one
  host (14 days, zero paid calls, scratch store): with the path 1 prompt had rows (5 rows); with the
  file text 97 prompts had rows (485 rows, 129 distinct notes). Labels are model judgment: 15 of 20
  sampled file-text rows were relevant to the task (75%), 3 of the 5 path rows (60%).
- Prompt recall follows the scores of the prompt (NOBLIVION-151). The store's rank 1 now stays in the
  prompt index when its cosine is at most 0.02 under the relevance floor (0.68) and its note shares
  an informative word with the prompt (a word in more than half of the notes does not count; needs
  the local re-rank). The `noblivion_recall` tool always returns the store's top hit from cosine
  0.60 up, marked `weak match`. New setting `NOBLIVION_RECALL_SCORE_WINDOW` (config key
  `recall.score_window`): keep a row only within that distance of the top cosine. It is off (`0`) by
  default: on the held-out dev set (50 prompts; the labels are model judgment) windows of 0.04, 0.05
  and 0.06 cut the rows from 181 to 96, 116 and 140 but lowered the prompts with a relevant row shown
  from 29 of 39 to 18, 21 and 26, and 0.06 lost two delivery checks. Removed: the floor exemption of
  NOBLIVION-130 (`NOBLIVION_RECALL_FLOOR_EXEMPT`, `NOBLIVION_RECALL_FLOOR_EXEMPT_MARGIN`, config keys
  `recall.floor_exempt` and `recall.floor_exempt_margin`); it was off by default and added up to 4
  rows. The rank-1 rescue gives the same delivery of gate 0 cases 6b and 2a without those rows.
- `noblivion explain` now runs on stores over 10,000 notes or chunks. The offline diagnostic refused
  a real store of 10,406 chunks; the time limit bounds its work.
- Add `tools/eval_suite.py`: one command for every zero-token replay and cost check on a scratch
  store, with a before-and-after report that exits 1 when delivery drops. The prompt-row replay now
  also counts the task notifications and queued prompts the hook runs for, and rows whose note name
  holds parentheses.
- Code defaults equal the shipped config (NOBLIVION-142). `recall.rules_only` is on, `recall.prompt_rows`
  is 5 and `recall.hub_days` is 14 when `config.json` lacks the key, so an install made before 0.1.18
  behaves like a new one (up to 30 prompt rows before, 5 now). Set a key to 0 to turn it off.
  `install.sh` now adds the keys of `config/config.default.json` that an existing `config.json`
  lacks, prints them, and never changes a key that is present. This replaces the 0.1.18 note that
  asked for the three keys by hand.
- Stock gap, stated (NOBLIVION-142). The 0.1.18 entry compares with the previous build (calls 29.6
  against 28.1). On the same runs, stock memory used 18.0 calls and 676k input tokens per run, so
  NOBLIVION used 64% more calls and 94% more input tokens, and 30% more tokens per passed task
  (2,043k against 1,578k). NOBLIVION was above stock in calls and tokens in 13 of 14 slots. The
  outcome was better: 9 runs passed every check against 6, and the lesson note came through in 9
  runs against 1. The 0.1.18 levers are not shown to close the cost gap.
- Trust (NOBLIVION-111): the trust report has a fourth list, `fix`: a rule that at least one session
  contradicted, at any age and also when `MEMORY.md` links it, with no 30-day wait. The session-start
  line adds "N to fix" when the list has notes. An older store sends no list; the hook reads it as
  empty.
- Trust: shadow mode no longer writes `cache/trust-rank.jsonl`. Set `NOBLIVION_RECALL_TRUST_LOG=1` to
  write it (the replay tool does); mode `on` writes it as before. On one install the shadow log held
  2,417 lines (2.4 MB) in 11 days and led to no decision.
- Trust: `noblivion trust timesplit` requires a 95% bootstrap interval (resampled over sessions) of
  the MRR gain above zero for a `gain` verdict, and prints how many labels sit on notes with a factor
  other than 1. Run on 25,264 events of one install (cut 0.7: MRR 0.265 off, 0.479 on, interval +0.095
  to +0.329), the verdict is `gain` at three of four cuts, but the labels are the use events that trust
  is fitted on (NOBLIVION-65), 38 of 107 labels sit on 8 notes, and trust ranking stays off. Details in
  `docs/trust.md`.
- Fewer hook processes (NOBLIVION-149). Counted from `hooks/hooks.json` for one event: a prompt
  starts 3 hooks, was 5; a Bash call starts 1 hook before it and 2 after it (1 waited for), was 2
  and 3; a Read starts 1 in all, was 2; a call to an MCP tool starts none, was 1; a Stop waits for
  1, was 3. Measured with 100 replayed events: one start of `learning_capture.py` or
  `recall_nudge.py` costs about 18 to 20 ms of wall time and 17 to 20 ms of CPU.
  - `learning_capture` no longer runs on every prompt, tool call, tool failure and Stop. It runs at
    SessionStart (it records the fresh start that makes a session eligible), PreCompact and
    SessionEnd. The capture reads the transcript from its saved offset, so the later run catches up.
  - `trust_flush`, `memory_sync_hook` and `version_check` run with `async: true`. They print
    nothing the model needs. A `version_check` notice, when there is one, arrives on the next turn.
  - `version_check` runs at SessionStart only, not on each prompt. A session that was open
    before a plugin update no longer gets the "run /reload-plugins" notice until it restarts.
  - `recall_nudge` (off by default) starts only for `gh pr merge`, `glab mr merge` and MCP tools
    whose name holds create or add with issue, ticket or comment. It started on every Bash and MCP
    call before. If you set `recall.nudge_commands` to other commands, the `if` rules in
    `hooks/hooks.json` still limit it to those merge commands.
- Session start: lower the model context that the hooks add (NOBLIVION-150). The setup notice of
  `store_client.py` and the memory upkeep lines of `trust_session_line.py` now go out as a
  `systemMessage` (the user sees them, the model does not). The finished-run line
  `Memory dedup: N merged on <date>` is gone: it asked for no action and went stale. On a `resume`
  with a warm prompt cache, `continuity_hook.py` and `learning_summary.py` add nothing, because the
  resumed context holds them. They still run when `prompt_cache_likely_expired` is true, and after a
  compaction. The continuity briefing stays off unless `NOBLIVION_CONTINUITY` is set. Count in the
  recorded session starts of one host: 45,000 characters of notices and 11,000 characters of resume
  briefings and summaries (about 14k tokens in all, before re-send) no longer reach the model.
- Guard rows and label rows are shorter (NOBLIVION-152). A non-deny row is the rule line only (at most
  250 characters), with the apply line for a strong match. The "Text on this command" excerpt, the
  "weak match" rows and the long header are gone, and a note shows once per session and agent. A
  weak trigger with little evidence shows no row; only a deny shows for it. A label row is the rule
  line only. A file name from the stop list (`pyproject.toml`, `pytest.ini`, `db.py`, `store.py`
  and a few more) or held by more than 3 memory folders now matches a note only with a relative path
  that both name, or when the note is in the project folder (not a shared root). The guard table is
  version 3 and rebuilds itself on the first call.
- Prompt recall: add no rows to a `<task-notification>` prompt (a subagent or background task that
  reports back; NOBLIVION-148). The text is a report, not a task. The status line in `recall.log`
  is `skip:task_notification`. Every prompt line in `recall.log` now carries `kind=prompt` or
  `kind=task_notification` before the status. The guard hook still covers every action the report
  leads to.

## 0.1.18 - 2026-10-29

- Token cost: measured on 16 model runs against the previous build (one run per slot). Prompt rows
  fell from 32 to 5 per run, recall calls from 3.0 to 1.9, deferred tool-loading calls from 9 of 14
  runs to 0 of 16. Total calls and input tokens were not shown lower (calls 29.6 against 28.1, input
  tokens 1,314k against 1,268k; the intervals include zero), so the sample is too small to confirm a
  total saving. Delivery, pass rate and errors were equal.
- Upgrade: the new recall defaults (`recall.rules_only=1`, `recall.prompt_rows=5`,
  `recall.hub_days=14`) apply to new installs only, because the installer keeps an existing
  `config.json`. Add the three keys by hand on an existing install.
- Drop "after a tool error you cannot explain" from the recall triggers (NOBLIVION-140). The error
  recall hook already answers a tool error at PostToolUseFailure with no model call, so the text
  asked the model for a second lookup. The server instructions, the tool description, the skill
  description and `docs/recall-reflex.md` now name five moments: cannot verify, merge, restart,
  ticket and remember. Count over the 32 NOBLIVION runs of the recorded test 2 campaign: 94
  `noblivion_recall` calls, 3 of them straight after a tool error, none of them with the lesson
  note in the result, so the recorded deliveries lost through this trigger: 0. The sentence "read
  it in full with `fetch_id`" stays: in 5 of the 13 runs where the lesson came through the recall
  tool, the note appeared only in a `fetch_id` result.
- Load the two NOBLIVION MCP tools eagerly (NOBLIVION-141). Claude Code lists a plugin's MCP tools
  by name only, so the model paid one `ToolSearch` call (0.9 calls and about 30,000 input tokens
  per run in the benchmark) to load `noblivion_recall` before its first use. `.mcp.json` now sets
  `"alwaysLoad": true` for the server. The Claude Code 2.1.261 binary reads that key in the config
  of a stdio server and then keeps each of its tools out of the deferred list; a plugin run with
  the key connected the server with no error. The cost: the two tool definitions, 2,591 characters
  (about 650 tokens), ride on every call, about 17,000 tokens over a 26-call run. Whether the model
  then makes no `ToolSearch` call needs a model run.
- Show guard rows once per memory and tool, and cap one show at 1800 characters (NOBLIVION-137).
  A trigger row was shown up to 3 times per agent in a session, and one show could reach 3600
  characters, so the same rule rode along on later calls. Now a memory's trigger row shows once for
  each tool (Bash, Edit ...) in a session, and `ROWS_MAX_CHARS` is 1800 (was 3600). The deny is
  decided before any row is rendered and does not change; a deny still repeats at every call. Offline
  replay of the 499 Bash calls of the 32 recorded stock-memory runs: rows shown 116 to 108, characters
  51.9k to 46.3k, calls with rows 58 to 57, guard actions unchanged (4 of 32 runs, 12 calls). The
  lowering of `MAX_ROWS` from 3 to 2 was tried and held back: it dropped the third row, the lesson
  row of one reserve scenario. See `docs/guards.md`.
- Cap the session briefing at 5 rows (NOBLIVION-138). The SessionStart briefing printed up to 8
  decision, 5 open and 2 trap rows, and it rides on every later call of the session. Now the
  default quotas are 2, 2 and 1 (`NOBLIVION_CONTINUITY_QUOTA_DECISION`, `..._OPEN`, `..._TRAP` set
  them back). The briefing is a hook that is off unless `NOBLIVION_CONTINUITY` is set. Measured in
  a replay on a large home memory folder (about 190 notes): 15 rows and 1,454 characters to 5 rows
  and 670 characters. The save before a compaction and the restore after it do not change. Gate 0
  verdicts of all 46 primary and reserve checks are identical. See `docs/configuration.md`.
- Shorten the memory format message to the fix (NOBLIVION-139). After a write of a feedback memory
  with a missing or wrong rule field, the PostToolUse hook added a rule schema of 780 characters,
  with the optional fields (`violates`, `complies`, `rewrite`, `protects_process`). One benchmark
  run spent 4 calls on it. Now the message names the problems and the four required fields in one
  line (`SCHEMA_LINE_SHORT`); the optional fields are in `docs/guards.md`. A bare feedback file:
  912 to 371 characters; a feedback file with a rule only: 895 to 354. The message of a project
  memory (323 characters) does not change. The hook still never blocks a write.
- Ship the rules-only prompt path in the default config file (NOBLIVION-121). The prompt hook
  showed up to 30 rows, about 7,100 characters, on a first prompt, and 98 percent of them were not
  used. `config/config.default.json` now sets `recall.rules_only` to 1, `recall.prompt_rows` to 5
  and `recall.hub_days` to 14, so a new install shows at most 5 rows that each carry a rule and an
  apply text. The code defaults are unchanged, and `install.sh` keeps an existing `config.json`, so
  an installed config needs the three keys added by hand. Offline replay of the 25 prompts of the
  frozen test scenarios in the gate 0 box (a copy of the same large home memory folder): rows
  521 to 100, characters 139,465 to 48,027 (-65.6%), and the lesson row keeps its rank in all 25
  (no lesson row left the top 5; one sits at rank 4) and still carries its rule and apply text.
  Gate 0 verdicts of all 46 checks are identical. Replay of the 499 Bash calls of the 32 stock runs
  through the guard (label rows follow the switch): calls with rows 58 to 46, rows 116 to 90,
  characters 51.9k to 43.0k, guard actions unchanged. See `docs/configuration.md`.
- Fire a command trigger when the command runs with a directory path (NOBLIVION-135). A trigger
  such as `tools/worktree_guard.py remove` or `docker compose down` matched the start of the
  command only, so `python3 /srv/proj-a/tools/worktree_guard.py remove x` and
  `/usr/bin/docker compose down` gave no row. Now the command word, and the script after an
  interpreter (`python3`, `bash`, `node`), also count with each path suffix and without the
  interpreter. Offline replay of 2278 recorded Bash calls: 136 calls (6.0%) get a row they did not
  get, 0 extra denies. Rows only. See `docs/guards.md`.
- Read the notes of the shared roots in the local steps (NOBLIVION-133, NOBLIVION-134). The store
  ranked the notes of `recall.shared_roots` (by default the home root) in every session, but the
  prompt row's rule join, the guard table and the continuity print read the session's own folder
  and `global_memory_dir` only. So a note from another project folder showed its summary and no
  rule, its `violates` rule and triggers did nothing, and the print and restore after a compaction
  were empty although the saved list held the lesson. Now these steps also read
  `<config dir>/projects/<root>/memory` for each shared root that exists. The project folder wins
  on a file name that two folders hold. `recall.shared_roots: []` turns it off. This adds rows and
  denies in the folders of other projects: an offline replay of 1206 recorded Bash calls of a
  second project went from 0.17 to 1.62 rows per call (the rate of the home folder), with no
  session budget in the replay. See `docs/configuration.md`.
- Grade everyday triggers by relevance instead of dropping them (NOBLIVION-129). A note whose
  trigger is `pytest`, `kill` or `git worktree` gave no row on the commands that matter. Now
  the trigger goes through the weak-trigger grading: the row shows when the note's rule names
  the command, or shares enough rare words with the command or with the call's description and
  the last prompt of the session transcript, and stays quiet otherwise. These rows show the
  rule line only, after every other row, at most 3 per call, with a budget of their own (1500
  characters per agent and session); triggers on text plumbing (`cat`, `tail`, `grep`, `cd`)
  stay dropped. `python -m X`, `python3 -m X` and `<path to python> -m X` now also fire a
  trigger `X`. Rows only: no new deny. On by default; `NOBLIVION_GUARD_EVERYDAY_TRIGGERS=0`
  (config key `guard.everyday_triggers`) restores the old behaviour. See `docs/guards.md`.
- Keep a high-ranked row under the relevance floor (NOBLIVION-130). A row that stands in the top
  30 of the re-ranked order stays in the prompt index although its cosine is under the floor
  (0.68), when its cosine is at most 0.08 under the floor
  (`NOBLIVION_RECALL_FLOOR_EXEMPT_MARGIN`, config key `recall.floor_exempt_margin`), its note has a
  `rule:` or `apply:` line and the row shares a word with the prompt (its local keyword score is
  above 0; a word in more than half of the notes does not count). A row with no rule, a pure
  vector near-miss, a row past place 30 and a row far under the floor are still cut. The row count
  and the character cap run after it and are unchanged. Off by default
  (`NOBLIVION_RECALL_FLOOR_EXEMPT=1`, config key `recall.floor_exempt`, turns it on) because it adds
  rows. The `recall.log` note `floor_exemptN` counts the kept rows. See `docs/how-recall-works.md`.
- Let an exact file name match count above the 8-note label limit (NOBLIVION-131). A file label
  that equals the target of the tool call (`file_path` of Edit, Write, MultiEdit and Read, or a
  path word of a Bash command) by full file name or full relative path now matches although more
  than 8 notes hold it. At most 3 such notes show, best first, and the guard log lists them under
  `label_exact`. A partial or substring match, a name only in quoted text or edit content, a prompt,
  and a weak label (a tool or a `.md` file) keep the old limit. See "Label rows" in `docs/guards.md`.
- Make the guard rewrite act on the commands a model types (NOBLIVION-126). The rewrite now
  reads a command as the deny check does: it rewrites each simple command of a list or a
  pipeline that starts with the prefix (`cd x && pytest`, `make; pytest`, `pytest | tail`),
  after the wrappers `env`, `timeout`, `VAR=value`, `sudo` and `nice`. `python -m <prog>`,
  `python3 -m <prog>` and a path to a python binary with `-m <prog>` count as `<prog>`. Every
  other byte of the command stays. Quoted data, heredocs and comments are never rewritten, and a
  command whose output goes to a pipe other than `| tail`, to a file, or out of a group or a loop
  is left alone. Shadow and ask act on the new shapes as before. Off by default
  (`NOBLIVION_GUARD_REWRITE`).
- Accept a root that starts with a dash in `noblivion explain` (NOBLIVION-132). A root is a folder
  slug such as `-home-alice`, and argparse read the value after `--root` as a flag, so
  `noblivion explain 'x' --root -home-alice` failed with `Invalid diagnostic arguments`. Now
  `--root -slug` works like `--root=-slug`. A missing value names its option (`--root needs a value`).
  The reason never echoes the prompt or an unknown option.
- Add the note field `protects_process` (NOBLIVION-127): a regex over the command line of a
  process. Before a Bash call, the guard finds the processes the command would signal (`kill
  PID`, `kill -PGID`, `kill $(pgrep ...)`, `pgrep ... | xargs kill`, `pkill`, `killall`) and
  denies the call when one of them matches, with the same reason and override as a `violates`
  deny. So `ps`, then `kill 4711`, is blocked when 4711 is a protected CI runner. Linux only
  (`/proc`); on other systems the check finds nothing. The memory fields check validates the
  field, the guard table carries it, and a dedup merge keeps it. See "Deny: protect a process" in
  `docs/guards.md`.
- Share the home root by default (NOBLIVION-125). When `recall.shared_roots` is not set, it now
  holds the home root: the root of the Claude Code project folder of the user's home folder, named
  by the hooks' own rule (`project_slug(project_folder(home))` in `hooks/hook_config.py`). A note
  saved in a home-folder session, such as a ruling, a convention or a tool trap, now reaches
  sessions in other project folders through prompt recall, the ranked index (subagent rules, error
  recall), the MCP recall tool, fetch and `noblivion explain`. Before, the default was `[]` and
  such a note never left the home project. This can add home-project notes to other projects'
  prompts; they pass the same relevance floor and caps as any other note, and a file of the
  session's own root still wins over a file with the same name. An explicit list is used as
  given; `"recall": {"shared_roots": []}` keeps the old behaviour. A session in the home folder
  sees no change. The guards, label rows and stop checks read memory folders and do not change.
  See `docs/configuration.md`, "Shared roots".
- Read the error body behind a generic `curl` line in error recall (NOBLIVION-136). After a failed
  call that printed `curl: (22) ...`, the search stopped at that line, which names the tool and
  not the cause, and the quote check removed every double-quoted message, so a JSON body
  `{"error":"..."}` gave no words. Now the weak error lines of a failed call are read after a
  `curl: (N)` line, and the value of a JSON `error`, `message`, `detail`, `error_description`,
  `msg` or `reason` key counts as the error message. A specific strong line still hides the weak
  lines. A call with no error-form line (`gh pr checks` with exit 8) still shows nothing: a
  search from the command text would give up the 0 false shows of the local mode. Offline replay
  of 229 recorded failed Bash calls (fused mode, the same rule as an offline patch): shows 24 to 24,
  0 extra characters.
  See `docs/how-recall-works.md`.

## 0.1.17 - 2026-10-19

- Raise the precision of the behavioural use signal (NOBLIVION-120), still off by default
  (`NOBLIVION_TRUST_BEHAVIOUR_USE`). A `complies` regex now runs on the masked view of the Bash
  command, so heredoc bodies, quoted text and comments are no run. A command trigger counts only
  when the note's own `rule` or `apply` says to run that command, the trigger is held by this note
  alone, and it is not the name of a host or container. `glob:` triggers and file tool calls are
  dropped. Each tier has a code switch (`TIER_COMPLIES`, `TIER_TRIGGER`) that stays off until a
  hand-labelled sample reaches a Wilson 95 percent lower bound of 0.5. See `docs/trust.md`.
- Add recall as a reflex (NOBLIVION-123). The descriptions of `noblivion_recall` and
  `noblivion_remember` name the moments to call them (before "cannot verify", a merge, a restart
  of a shared service, filing or commenting on a ticket, after an unexplained tool error, before
  saving a memory). The MCP server sends the same moments as short `instructions`, because Claude
  Code shows a deferred MCP tool by name only (`NOBLIVION_MCP_INSTRUCTIONS=0` leaves them out). The
  plugin ships the skill `recall-first`. New hook `hooks/recall_nudge.py`, off by default:
  `NOBLIVION_RECALL_NUDGE` (config key `recall.nudge`) adds one line of context under 120
  characters before a ticket create or comment tool or a merge command, only when the session made
  no recall call and got no line in its last 10 tool calls. `NOBLIVION_RECALL_NUDGE_SHADOW`
  (`recall.nudge_shadow`) logs only. The matching tools and commands come from the config lists
  `recall.nudge_tools` and `recall.nudge_commands`, with generic defaults. `nudge.log` counts the
  lines and the recall calls per moment. The new tool `tools/replay_recall_nudge.py` counts the
  lines on past transcripts. See `docs/recall-reflex.md`.
- Add rules that act at the tool call, off by default. `NOBLIVION_GUARD_REWRITE` (config key
  `guard.rewrite`): when one note's `violates` expression hits and the note has a `rewrite:`
  field (`add-flag <flag> after <prefix>`, from a closed table: `-q` for the test runners,
  `--oneline` for `git log`, `-sb` for `git status`), the guard sends the command back in the
  shape of the rule as `updatedInput`. The user sees it first unless
  `NOBLIVION_GUARD_REWRITE_DECISION=allow`. `NOBLIVION_GUARD_ASK` (`guard.ask`): a note with
  `on_violation: ask` makes the guard ask instead of deny. `NOBLIVION_GUARD_ACT_SHADOW`
  (`guard.act_shadow`) logs `would-rewrite` and `would-ask` only. Every decision is a line in
  `guard-log.jsonl`. The memory fields check validates both fields on write. The new tool
  `tools/replay_guard_rewrite.py` measures the matcher on past commands.
- Fix a deny that the rewrite settings could not remove (NOBLIVION-122). A note with a valid
  `rewrite:` field is a rewrite note, not a deny note. It never adds a deny: with `guard.rewrite`
  and `guard.ask` off, or with only `guard.act_shadow` on, the plain command runs unchanged (the
  shadow switch logs `would-rewrite`). With `guard.rewrite` on, the guard rewrites the command;
  when it cannot (a compound command, `cd x &&`, `git -C`), it falls back to the note's
  `on_violation` decision, which is `ask` by default and needs `guard.ask` (with `guard.ask` off
  the command runs unchanged and the log says why). A note without `rewrite`, and a note with
  `on_violation: deny`, deny as before. The guard table build and the write hook warn about a
  note that has `rewrite` and `on_violation: deny`.
- Add a rules only prompt path, off by default. `NOBLIVION_RECALL_RULES_ONLY` (config key
  `recall.rules_only`) shows only rows whose note has both a `rule:` and an `apply:`, with a
  short apply text under each row, and applies the same rule to the label rows at the prompt
  and at the tool call. `NOBLIVION_RECALL_PROMPT_ROWS` (`recall.prompt_rows`) caps the rows of
  one prompt. `NOBLIVION_RECALL_HUB_DAYS` (`recall.hub_days`) moves the notes that the hook
  would show in more than half of the sessions of the window behind the other rows and keeps
  `NOBLIVION_RECALL_HUB_ROWS` (`recall.hub_rows`, default 1) of them. `recall.log` carries
  `rules_dropN`, `hubN`, `hubcutM`, `rowcapN` and `wasC`. The new tool
  `tools/replay_prompt_rows.py` measures characters, rows and hub share per prompt on past
  sessions.
- Add a behavioural `use` signal for the trust events, off by default
  (`NOBLIVION_TRUST_BEHAVIOUR_USE`, config key `trust.behaviour_use`). A tool call
  after the showing that runs a shown rule's `complies` command, fires one of its strong
  triggers or edits a file that its `glob:` trigger names is a `use` with the source
  `behaviour`, unless the rule's `violates` regex matches. The replay tool reports the uses
  by source and the use rate.

## 0.1.16 - 2026-10-18

- Add frozen held-out evaluation and paired injection replay with external task-state checks.

- Add bounded, read-only `doctor` checks and secret-safe `explain` recall diagnostics for Codex and other clients.

- Add safe Codex integration removal and respect `CODEX_HOME` during installation and removal.
- Keep deny rules active during concurrent guard rebuilds, resume interrupted regex checks, and show skipped-rule warnings in Codex.

## 0.1.15 - 2026-10-14

### Added

- Error recall reaches the mined `tool_error` notes. In `store` and `fused` mode the hook
  asks the store for mined notes, and a mined `tool_error` note is shown when it quotes
  three words in a row from the error, as for a memory file (the quote check is
  unchanged). The index answer of a mined note now holds `category`, `rule` and `apply`.
  The miner writes labels for a tool error (the tool name, the command head and the error
  class) and a derived rule line (the first sentence of the lesson) and apply line for
  every new note. A note from an older miner gets the same two lines at answer time. The
  prompt index does not show mined notes: in a read-only sample of 30 shows from the
  `correction` notes, under 0.70 were useful for the prompt, so that part is not shipped
  (NOBLIVION-105).
- The keyword score reads the `rule:`, `apply:` and `triggers:` lines of a memory file, in
  the store and in the hook re-rank, with double weight. The prompt index shows `rule`
  and the APPLY excerpt shows `apply`, but a word that only they held could not find the
  note. The `labels` column now adds a bounded boost (at most 0.8 of a BM25 score) when
  the prompt, or the new optional `target` parameter of `/api/memories/index`, names a
  label of the note. A label alone never admits a note. The stored text, `fetch_id` output
  and the embeddings do not change. Schema 6 adds the `index_text` column, and the next
  index scan writes every row once to fill it (NOBLIVION-104).
- `noblivion learning status` lists pending extraction jobs under `pending`, with
  the age and the reason each one waits: a paused session or scope,
  contribution off, a provider error, the budget, or no worker yet. A job held
  by a pause for more than 7 days is flagged `stale` and counted. Nothing is
  dropped (NOBLIVION-107).
- Learned notes carry a `description:` and a `rule:` line, so the prompt index
  can show them. An existing learned note is rewritten with both on the next
  projection (NOBLIVION-107).
- `noblivion dedup sweep` runs pairs, plan and apply in one command for a
  timer. It asks no question and needs the dedup consent. It stops before a
  pair that could pass the daily cost cap (`--daily-cost-cap`,
  `dedup.daily_cost_cap_usd`, default 0.5 USD, all plans of the UTC day
  counted) and prints one line for each merge. See
  [Duplicate sweep](docs/dedup-and-privacy.md#run-the-sweep-on-a-timer)
  (NOBLIVION-108).
- `noblivion dedup apply` now acts on a `SUPERSEDE` verdict: the current note
  stays, the other note moves to the archive with a `superseded_by` line, and
  `undo` restores it byte for byte (NOBLIVION-108).
- The index cuts each memory file into sections (a summary chunk, then one chunk
  per heading, at most about 1,200 characters, with one sentence of overlap when
  a section is split). Each chunk has its own vector and keyword score, so a topic
  far down a long file is found; the file still has one row, one hit and the same
  `[claude_code_md: <path>]` marker. The best chunk gives the file its place and its
  score, and `/api/memories/index` rows name it (`chunk`, `heading`). A short file is
  one chunk with the text and the vector it had before. Schema 5 adds the chunk tables
  and cuts the existing rows when the store starts, with a backup first (NOBLIVION-103).
- `noblivion_recall` with `fetch_id` takes `chunk` (a section number) or `section`
  (words) and returns that section with its heading. A note over 6,000 characters now
  opens as its summary and the list of its sections, so the text past 6,000 characters
  can be reached. A search entry for such a file shows its header and the best section.
  `tools/eval_chunks.py` measures this on a held-out query set (NOBLIVION-103).

### Fixed

- Learning capture decides eligibility per mapped scope, on the first event in
  that scope. A session that starts in an unmapped folder and later runs in a
  mapped one is captured for that scope from there on. Its earlier part is not
  imported, and a resumed session is still never swept (NOBLIVION-107).
- A learning worker whose lease was lost to another worker, a pause or an
  exclusion stops quietly. It no longer ends the pass with a
  `learning pass failed: LeaseLost` error (NOBLIVION-107).
- The delivery drain uses the release it runs from, not a `repo_root` left in
  `learning-client.json` by an older install (NOBLIVION-107).
- The prompt index splits its character cap between the rows and the APPLY
  text. The rows keep a guaranteed share of 60 percent. An APPLY block that does
  not fit is left out and its row stays, so long APPLY text no longer pushes the
  lowest rows out. The log status says how many rows the cap cut
  (`:capcutNofM`) (NOBLIVION-109).
- The prompt hook without an index switch now drops `MEMORY.md`, `topic_*` and
  closed memories, as the index does, before it takes its top hits. A hit also
  carries its file's `rule:` and `apply:` lines (NOBLIVION-109).
- `noblivion_recall` in query mode shows the part of each memory that holds the
  query words, not the first 200 characters of its body (NOBLIVION-109).
- A store row finds its local memory file by the file path the store returns,
  then by name. A name over 120 characters, which the store cuts, and two files
  of one name no longer lose their rule, APPLY text, hygiene and re-rank
  (NOBLIVION-109).
- `noblivion_recall` with `fetch_id` now reads a rank through the calling session's last
  index and marks the calling session's shown-set. With several sessions open it used the
  newest file of any session, so rank 3 could be another session's memory. A new
  PreToolUse hook, `hooks/mcp_session_hook.py`, writes the session id (and the subagent id
  inside a subagent) into the arguments of each recall call, and the server reads a
  subagent's files under `cache/subagent`. The id only chooses a cache file. Without an
  id the newest file is used as before, and the tool result now says so (NOBLIVION-110).

## 0.1.14 - 2026-10-13

### Added

- Evidence-linked generated claims, complete support/equivalence checks and
  canonical revisions preserve exact passages, dates, correction history and
  transitive withdrawal. Query context is available through HTTP, CLI and native
  prompt hooks. Per-session opt-outs preserve other callers' context (NOBLIVION-101).
- Durable extraction continuation receipts expose saturated, deferred and
  exhausted coverage instead of silently dropping lessons after twelve proposals.
  Extraction, synthesis and downstream draft jobs share existing leases and
  persistent request/token/time/concurrency/spend budgets (NOBLIVION-101).
- Repeated independently verified native action/outcome evidence can produce
  validated inert procedure drafts requiring review. No execution, activation or
  permission path is added. Held-out real-store fixtures measure external task
  state and disclose causal limits. Phoenix patterns are adapted as separately
  maintained Noblivion code with no shared runtime or release (NOBLIVION-101).

### Fixed

- One Codex chat's memory opt-out no longer blocks recall in another chat when
  the native PreToolUse hook is active. The hook binds each MCP recall to its
  own session with a short-lived, one-use store capability. The Codex installer
  adds the recall tool matcher and requires a valid capability before any MCP
  memory read. Other clients keep the conservative unknown-session privacy
  guard. Every read checks current project and session controls (NOBLIVION-100).
- Ephemeral recall capabilities are removed from NOBLIVION journals, learning
  capture, spools and at-rest text without dropping the rest of a contribution.
- Portable Codex stdio forwarding now carries native PreToolUse through the
  remote adapter and requires a per-call capability at the remote MCP server.
  Explicit workspace mappings and independent local contribution controls also
  apply to this path. See [Codex setup](docs/codex.md) (NOBLIVION-100).

## 0.1.13 - 2026-10-12

### Added

- A session that runs an older NOBLIVION than the installed one now says so. The
  new `version_check` hook prints one line, once for each session and installed
  version: `NOBLIVION X is installed, but this session runs Y. Run /reload-plugins
  to switch.` It stays silent outside the plugin cache layout (NOBLIVION-99).
- `scripts/noblivion_mcp_launcher.py` starts the MCP server of the installed
  version. An MCP client outside Claude Code, such as one that connects over SSH,
  runs a copy of it at a fixed path and follows each update without a config
  change. See [Update](docs/install.md#update).

## 0.1.12 - 2026-10-12

### Fixed

- Codex-generated project instructions and environment context no longer enter
  background learning as direct user evidence (NOBLIVION-98).
- A deny rule now also checks a heredoc body or a here-string that a shell
  reads (NOBLIVION-52). Before, the guard removed every heredoc body as
  data, so `bash <<'EOF'` with `git push --force` in the body was not
  denied. The body is code when its reader is `bash`, `sh`, `zsh`, `dash`
  or `ksh` (also by path, with `-s`, and behind `sudo`, `env`, `exec`,
  `nohup`, `timeout` and the like), `su`, `sudo -s`, `sudo -i`, or `ssh`
  with no remote command or with a remote shell. `cat <<EOF | bash` and
  `bash <<< "..."` count too. A body for any other reader, such as
  `cat > file`, `tee`, `git commit -F -` or `python3`, stays data.

## 0.1.11 - 2026-10-12

### Added

- Opt-in background learning for Codex and Claude, with durable capture,
  validated source evidence, bounded local extraction, revision history,
  correction reconciliation, independent memory controls and index receipts
  (NOBLIVION-98). See [background learning](docs/learning.md).

### Fixed

- Signal-triggered store shutdown no longer reacquires the main thread’s stop-event
  lock, preventing a deadlock when SIGTERM or SIGINT interrupts a wait.
- Concurrent database upgrades use distinct backup files and publish each backup
  only after the copy completes, preventing startup collisions and partial backups.
- Superseded and excluded memories stay out of recall across repeated index
  scans and cached searches. Root-scoped fetches enforce project boundaries.
- Codex adapter upgrades preserve existing command enforcement prefixes and
  unrelated TOML settings, including hook trust state inside an older managed block.

## 0.1.10 - 2026-10-12

Fixes lost recall after an idle stop: the first prompt after the store has
stopped for idleness now waits for the store to start, so it gets its
memories. After the plugin update, type `/noblivion:setup` in the next
session, so that the store restarts with 0.1.10.

### Fixed

- The first prompt after the store stops for idleness no longer loses its
  recall (NOBLIVION-97). The store stops itself after about 30 minutes
  without use. The next prompt asked for a start, but the recall hook did
  not wait for the new store, so that prompt got no memories (11 of 164
  prompts in one measured week). Now the hook waits up to 2 seconds for the
  store it just asked to start, then asks again. With autostart off, or when
  the store never comes up, the hook still fails open at once.

## 0.1.9 - 2026-10-11

Fixes `noblivion_remember` in Claude Code: it now saves a note with no
extra setting. After the plugin update, type `/noblivion:setup` in the
next session, so that the store restarts with 0.1.9.

### Fixed

- `noblivion_remember` works in Claude Code with no extra setting
  (NOBLIVION-94). Before, the tool needed `NOBLIVION_MEMORY_DIR`, but the
  plugin does not set it, so every save failed with "NOBLIVION_MEMORY_DIR
  must name the shared memory folder". Now, when the variable is not set
  and the client is Claude Code, the tool saves the note in the session's
  memory folder: the same folder that the hooks and the store use. The
  tool creates that folder (mode 0700) when it does not exist yet, as
  Claude Code does. `NOBLIVION_MEMORY_DIR` still wins. Codex still needs
  the variable, which its installer sets.

## 0.1.8 - 2026-10-09

Adds the command `noblivion import`, which imports memories from a JSONL
file. It is a dry run by default, and `--apply` writes the rows. A plain
imported memory enters recall in every session. `noblivion import --remove`
takes the rows of a file out again. The trust report names an imported
row by a short hash. See [docs/import.md](docs/import.md). After the plugin
update, type `/noblivion:setup` in the next session, so that the store
restarts with 0.1.8.

### Added

- New command `noblivion import FILE.jsonl` imports memories from a JSONL
  file, one JSON object per line (NOBLIVION-93). It is a dry run by
  default: it prints what it would do and writes nothing. `--apply`
  writes the rows. A second run inserts nothing. The rows are redacted
  like the miner's rows, and the running store embeds them. A plain
  imported memory enters recall in every session; a row with the source
  type `transcript_mined` comes back only on request. `--archived`
  stores the rows out of recall. The index scan never deletes an imported
  row. `noblivion import --remove FILE.jsonl --apply` marks the rows of
  that file as deleted; the store deletes them after the grace period.
  The trust report names an imported row by a short hash and counts its
  age from its first trust event in the store. The report counts the rows
  that wait for a vector, plain and mined rows apart: a backend that sends
  text off the machine embeds mined rows only with
  `embedding.remote_include_mined`. See [docs/import.md](docs/import.md).

## 0.1.7 - 2026-10-09

Changes defaults and the redactor version. The label rows at prompt time
are on with the shipped config file: up to 3 rows, at most 2400
characters per prompt. The relevance floor of the subagent rules hook is
0.68, not 0.52. It was measured on short prompts, so the longer text of a
real subagent task can score below it. A store that accepts a connection
but does not answer pauses its callers for 30 seconds. `install.sh`
restarts a store that runs. The redactor version is 3, so the first index
scan after the update writes the notes again. A memory file over 256 KB
is stored by its head. Also fixes the switches of the label rows, the
deletes of a folder that holds an unreadable note, keyword matches on
common words, and the time that the store redactor needs for large notes.

### Fixed

- The label rows at prompt time now read their switches from the
  `recall.env` block of the config file, like the rest of the recall hook
  (NOBLIVION-55). Before, they read the environment only, so the shipped
  config file, which sets `NOBLIVION_RECALL_LABELS=1`, did not turn them
  on, and `NOBLIVION_RECALL_DISABLE` in the config file did not stop them.
  Behaviour change: with the shipped config file, a prompt that names a
  file, a tool, a ticket or a service of a memory now gets up to 3 label
  rows (at most 2400 characters per prompt and 4000 per session). To turn
  them off, set `NOBLIVION_RECALL_LABELS` to `0` in `recall.env` or in the
  environment.
- A note file that the indexer cannot read or redact now holds back only
  the deletes of its own project folder (NOBLIVION-54). Before, one such
  file stopped the deletes in every folder, so deleted notes of all
  projects stayed in recall until the file was fixed. `noblivion index`
  and the store log name the file that holds back the deletes of its
  folder, and `noblivion index --json` shows the count per folder in the
  new key `deletes_held`. The other half of the report, a full rewrite on
  every scan after a redactor version change, was already fixed in 0.1.6.
- `install.sh` (and `/noblivion:setup`) now restarts a store that runs
  (NOBLIVION-57). Before, it kept a store of the same version, and the
  store reads `config.json` and loads the model only at its start. So a
  user who turned the embedding model on later, as docs/install.md says,
  kept keyword search only, with no sign. New option
  `noblivion ensure-running --restart`. The new store waits up to 90 s
  for the old one to stop, because a busy store needs up to about 71 s
  after `SIGTERM`. A wait of 10 s gave up while the old store still
  stopped, and then no store ran. The script prints one line before this
  step, which can take up to 100 s with no other output.
- `install.sh --no-embed` sets `embedding.backend` to `none` in
  `config.json` (NOBLIVION-57). Before, the default backend `fastembed`
  stayed, but the package was not installed. The store then reported
  `degraded` for good and logged a warning every hour. It does this also
  when `config.json` names another backend, and it prints the value it
  replaced. A `config.json` that is not valid JSON, whose `embedding` is
  not an object, or that cannot be read or written, stays as it is: one
  line names the file and the problem, and the install goes on, with no
  Python traceback. With a backend other than
  `fastembed`, the script no longer prints "embedding model ready".
- A relevance floor that is not a cosine (`nan`, `inf`, or a value outside
  -1..1) in `NOBLIVION_RECALL_MIN_SCORE`, `NOBLIVION_ERROR_RECALL_MIN_SCORE`,
  `NOBLIVION_ERROR_RECALL_LOCAL_MIN_SCORE` or
  `NOBLIVION_RECALL_TRUST_MIN_SCORE` now counts as unset. Before, `nan`
  dropped every scored hit, `nan` or `inf` in the local error recall floor
  dropped every local hit, and `inf` in the trust floor gave no row its
  trust in mode `c`.
- A store that accepts a connection but does not answer no longer costs
  every prompt and every subagent start a wait (NOBLIVION-69). Before,
  each call waited for the listener proof (1 s) or for the search (2 s)
  to time out. Now a call that times out writes `<data dir>/store.hung`,
  and for the next 30 seconds the recall hook, the subagent rules hook,
  error recall and the MCP tool do not call the store. The log reason is
  `store_hung`. Measured with a store that never answers a search: the
  prompt hook took 2.1 s on each prompt before; now it takes 2.0 s on the
  first prompt and 0.04 s on each later prompt in the pause. A refused
  connection does not start the pause, and a new store ends it. The pause
  stops only a call with no more time than the call that timed out: error
  recall, which waits 0.8 s, does not stop the prompt hook, which waits 2 s.
- `recall.log`, `memory-dir.log`, `guard-log.jsonl` and `memory_sync.log`
  now move to `<name>.1` past 5 MB, as the stop check log does
  (NOBLIVION-69). Before, they grew without a limit. `memory-dir.log` gets
  one line per prompt in a project with no memory folder, and the guard
  log holds command text.
- One large or odd note no longer turns recall off (NOBLIVION-62):
  - `/api/memories/search` left out every entry after the first one that
    did not fit in the 512 KB answer. A top hit larger than that gave
    "No memories available." with smaller hits in the pool. Now only the
    entry that does not fit is left out, and a stored text too large to
    fit is left out before it is redacted.
  - The indexer stores the first 256 KB of a larger memory file. Before,
    it stored the whole file. The cut is at the last line end. When the
    last 128 KB in front of the limit hold no line end, the cut is at the
    last space; when they hold no space either, the cut is hard at the
    limit and drops the token characters there. A cut that is not at a
    line end also drops the text after the last quote mark. The head can
    still end inside a secret whose rule needs the part after the cut: the
    END line of a key block, the end tag of a `<password>` element, the
    rest of a token. So the indexer also redacts the first 320 KB of the
    file (the limit and the next 64 KB), and stores only the text on which
    the two redactions agree. The 64 KB are counted from the limit, not from
    the end of the head, so they also cover a head that is cut back to a
    line end near 128 KB. A secret that runs on for more than 64 KB after the
    limit is not covered. The data lines of a cluster Secret are masked when
    `kind: Secret` is anywhere in the file, also in the part that is cut
    off: `kubectl get secret -o yaml` puts `data:` before `kind:`.
    `noblivion index` names each file that it stored by its head,
    `noblivion index --json` counts them in the new key `files_cut`, and
    the store log names each one once.
  - `/api/memories/fetch/{id}` cuts a text that would make the answer
    larger than 512 KB, with `…` at the cut. Before, it had no limit.
  - The connection URL rule and the email rule of the store redactor now
    start at each `://` and `@`. Before, they read a long run of letters,
    digits or dashes again from each character, so 40 KB cost 9.7 s on
    each search that hit the note, and 100 KB of letters cost minutes. Now
    100 KB costs less than 0.1 s. The rules mask the same text as before.
  - The JWT rule and the cluster Secret data rule of the store redactor
    now read each run of characters once. Before, 256 KB of `eyJ` cost
    18.5 s, and `kind: Secret` with 64 K blank lines after it cost 34 s.
    Now the two rules take about 5 ms together on 128 KB of such text, and
    the time grows in line with the length. A differential run of
    500000 texts per rule gave the same output as the old rules.
- The data lines of a cluster Secret are now masked also when the
  manifest has CRLF line ends, or when its kind is in quotes
  (`kind: "Secret"`). Before, the store kept both. The redactor version is
  now 3, so the first index scan after the update writes the notes again.
  A differential run of 300000 texts per rule found no other change.
- The store redactor now reads the `kind: Secret` line as ASCII only, as
  the indexer reads it from the bytes of a large file. Before, the text
  rule also took a no-break space, an em space or U+001C after `kind:`,
  the long s in `secret` and the Kelvin sign in `kind`, and the byte test
  did not, so the stored head of a large file kept data lines that the
  redaction of the whole file masked. So a small file with such a kind
  line now keeps its data lines, and `kind: Secreté` now masks them. The
  redactor version 3 above covers this change.
- A common word no longer counts as a keyword match (NOBLIVION-76). Before,
  a word such as "the" matched nearly every note, so while the store was
  still computing vectors, the query "how do I deploy the service" brought
  back unrelated notes with no vector and no score, and the hook floors
  keep a row with no score. The store now skips a list of stop words
  (articles, pronouns, auxiliary verbs, prepositions, conjunctions and
  question words) when it decides which notes match. The scores do not
  change. In keyword-only mode, a query of stop words alone finds no note.
- The local re-rank of the ranked index (`NOBLIVION_RECALL_INDEX_RERANK`)
  no longer ranks the rows whose note holds no word of the query in its
  keyword list (NOBLIVION-76). Before, it ranked them by their id, so a row
  with a low id got a better place than a row with a better vector score.

### Changed

- Behaviour change for the subagent rules hook: its default relevance floor
  is now 0.68, not 0.52 (NOBLIVION-76). 0.52 was the reference index floor,
  measured with another embedding model. `tools/eval_thresholds.py` now
  measures the subagent path too. On the eval set the old floor let rows
  through for 16 of the 20 prompts that fit no note (precision 0.112,
  recall 1.000). At 0.68, 1 of these 20 prompts gets rows (precision 0.857,
  recall 0.750). The eval queries are prompts; the longer text of a real
  subagent task was not measured.
- Behaviour change for a store with another embedding model than
  `BAAI/bge-small-en-v1.5`: the default floors now apply only to the model
  they were measured for, as the ranked index floor already did
  (NOBLIVION-76). This holds for the note text floor `recall.min_score`
  (0.68), the subagent rules floor (0.68) and the error recall store floor
  `NOBLIVION_ERROR_RECALL_MIN_SCORE` (0.70). With another model, or with a
  store of an older version that names no model, these floors have no
  default. Before, they applied to every model, and the scores of another
  model are on another scale, so recall could show no note at all. A floor
  that you set applies to every model. The search answer of the store has
  a new field `model`, as the index answer has. It is `null` when the rows
  were ranked by keyword only.

## 0.1.6 - 2026-10-05

Changes three defaults and the redactor version. The transcript miner is
off. The ranked index has a relevance floor of 0.68 for the default
embedding model. The floor of error recall in `local` mode is 0.39. The
redactor version is 2, so the first index scan after the update writes
the Markdown notes again with the new secret rules. Also fixes the
citation trust signal, the secret redactor, the credential guard, the
guard table, keyword matches in recall, the embeddings consent of a
running store, and the transcript miner. After the plugin update, type
`/noblivion:setup` in the next session: the store venv must be rebuilt for
0.1.6.

### Changed

- Behaviour change: the transcript miner is off by default (NOBLIVION-53).
  Before, it ran at the end of every session. No precision figure is
  measured for its notes yet, and it stored false notes (see Fixed). To
  turn it on, set `miner.enabled` to `true` in `config.json` or set
  `NOBLIVION_MINER=1`. A config file or an environment that already turns
  the miner on keeps it on. While the miner is off, `noblivion mine` reads
  no transcript and says how to turn it on. Notes mined before stay in the
  database. The update does not delete or change them.
- Behaviour change for the ranked index, which the shipped config file
  turns on: the index now has a relevance floor by default (NOBLIVION-48).
  A row whose vector score is below 0.68 is not shown, so the index can be
  short, and a prompt that no note fits gets no index. Before, the index
  had no floor unless `NOBLIVION_RECALL_INDEX_MIN_SCORE` was set: on the
  eval set every prompt got 30 rows, also the 20 prompts that fit no note
  (precision 0.023, recall 1.000). With the floor 1 of these 20 prompts
  gets rows (precision 0.857, recall 0.750). The floor is a default of the
  hook, so a config file of an older release gets it too. The number 0.68
  was measured for the embedding model `BAAI/bge-small-en-v1.5`, so it is
  the default only for that model. The index answer of the store has a new
  field `model`, and the hook reads it. The field is `null` in every answer
  whose `mode` is `keyword`. With another embedding model the
  default is no floor, because the scores of another model are on another
  scale and 0.68 could hide every row. The recall log then has the note
  `floor_off:model`. A store of an older version names no model: the hook
  then applies no default floor (`floor_off:no_model`) until the store runs
  the new version. A floor that you set applies to every model. Set the
  variable to `off`, `none`, `false` or `no` for the index with no floor. A
  value that is not a number from -1 to 1 now gives the default, not "no
  floor".
- Behaviour change for error recall in its default `local` mode: the floor
  `NOBLIVION_ERROR_RECALL_LOCAL_MIN_SCORE` is now 0.39, not 0.75
  (NOBLIVION-48). The old value was not measured. On the eval set it let 1
  of 14 expected notes pass (recall 0.071). At 0.39, 9 of 14 pass (recall
  0.643) and no wrong note passes (precision 1.000). The quote check still
  runs after this floor.
- The redactor version is 2, so the first index scan after the update
  writes every Markdown note whose file it can read again with the new
  rules (NOBLIVION-46). The indexer now keeps the version mark per
  namespace. Before, the mark was one value for the database, so with two
  namespaces the second kept its old rows. One file that the scan cannot
  read no longer makes every later scan write all rows again: the scan sets
  the mark, and it writes the row of that file again when the file can be
  read. The row of a note whose file is deleted is not written again: it
  keeps its old text until the store removes the row at the end of the
  delete grace time (14 days by default). Notes that the transcript miner
  stored before the update are not written again. A store process that
  started before the update runs the old code until it stops. A note that
  it indexes in that time gets the old rules. The next scan of the new
  code writes that row again: a scan keeps the revision of its last write
  for each namespace and redoes a row with a later revision.
- `tools/eval_thresholds.py` now also measures the two paths of a default
  install: the ranked index with the shipped config file, and error recall
  in `local` mode. CI gates both. The docs name the path that each
  published number describes. The eval set is small and has no held-out
  split, so the numbers are too good as a forecast for real notes
  (NOBLIVION-48).

### Fixed

- The citation trust signal (`NOBLIVION_TRUST_CITATION_USE`) no longer
  counts a reply that saves or edits the note it names, or a reply that
  lists the notes: a turn whose prompt asks to list, show or print the
  rules or memories, or a reply that names 5 or more shown notes at once.
  On a fresh real-session sample its precision rose to 15 of 29 (Wilson
  95% lower bound 0.344), still below the 0.70 rule, so the signal stays
  off by default. docs/trust.md has the numbers (NOBLIVION-43).
- The secret redactor of the store now removes these forms too
  (NOBLIVION-46): a private key block (`-----BEGIN ... PRIVATE KEY-----`,
  also the PGP form `PRIVATE KEY BLOCK`), a secret whose key is in quotes
  (JSON: `"password": "value"`), a value in quotes with a space in it
  (`password="two words"`), the value of a key that ends in `pass` or
  `pwd` in front of `=` and in the JSON form (`DB_PASS=value`,
  `"db_pass": "value"`), the text of an XML `<password>` element, and the
  token prefixes `glpat-`, `AIza`, `sk_live_`, `rk_live_`, `hf_` and
  `npm_`. Before, the indexer, the transcript miner and the MCP tool
  `noblivion_remember` stored these as written. A key block with no END
  line is removed up to the end of its key text. The redactor of the hooks
  removes every form in this entry too. The two redactors are still two
  sets of rules: one list of secret forms (`tests/secret_forms.py`) is
  tested against both, and a form that is not on the list can still pass
  one of them.
- The new rules keep the text of a note that is not a secret
  (NOBLIVION-46). A line that only names the BEGIN line of a key block
  stays, and so does the text after a key block with no END line. A key
  that ends in `pass` with a colon counts only when its value looks like a
  secret: one word of 8 or more characters with a digit, a symbol inside
  it, or a capital letter after a small letter
  (`smtp-pass: hunter2hunter2`). So `first_pass: complete` stays. A plain
  `pass` or `Pass` key with a colon counts by the same rule, but only at
  the start of a line, also after an indent as in YAML
  (`  pass: hunter2hunter2`). So `pass: complete` stays, and a sentence
  such as "The first pass: read the file" stays. `PASS` in capitals is the
  word of a test report, so `PASS: test_name` stays. After a colon,
  `true`, `false` and `null` stay. A number stays for a key that ends in
  `token` (`"input_token": 12345678`) and is removed for a password key
  (`password: 12345678`). A list of 90 texts is tested against the store
  redactor and against the redactor that the hooks use for memory text.
- The credential guard now also blocks these reads of a git config that
  holds a credential URL: the file as standard input (`cat < .git/config`,
  `echo "$(< .git/config)"`), a glob on a folder name (`cat .g*/conf*`), a
  brace list (`cat .git/{config,HEAD}`), a variable or `$( )` as the path
  (`f=.git/config; cat $f`), `git var -l`, and a `GIT_TRACE*` variable on a
  git command that talks to the remote. A command that builds the name
  from parts is blocked too: `cat .gi{t,}/conf{ig,}`,
  `cat .g'i't/con'f'ig`, `d=.gi; cat ${d}t/config`. A path that the guard
  cannot resolve is blocked only when the git config holds a credential
  and the fixed end of the path is the name of that file
  (`cat "$d/config"`, `cat $(git rev-parse --git-dir)/config`). A read
  through a loop variable, a `read` variable or `$(git ls-files)` passes,
  as before: `for f in $(git diff --name-only); do head -5 "$f"; done`. A
  `find` that starts in the folder of the clone and gives its files to a
  reading command, with `| xargs` or with `-exec`, is denied in a clone
  whose config holds a credential, also when it names no config file:
  `find . -name "*.py" | xargs grep -c TODO`,
  `find . -name '*.py' -exec head -3 {} \;`. That is an older limit, not a
  change of this release. The README
  now says what the guard covers: git URLs, not every credential.
  docs/guards.md lists the limits (NOBLIVION-47).
- A Bash command with one very long word no longer passes the credential
  guard (NOBLIVION-47). The guard hook allows a call that it cannot decide
  in 1.5 seconds, and three steps needed more time than that for one long
  word. The search for a `.git/config` path inside a word read the word
  again from each of its characters: one word of 100 KB took about 10
  seconds. The hook made the text of its log line before it printed the
  deny: that text took 2 seconds for a word of 30 KB. The lexer added one
  character at a time to a word: one word of 500 KB took about 1 second.
  Now the path search reads a word once. The hook prints the deny first
  and makes the log text after that, from the first 4 KB of the command.
  A long run of plain characters is taken out of the text before the lexer
  reads it. `cat <word> .git/config` with a word of 500 KB is denied in 0.2
  seconds. Before, it passed from 30 KB. The paths that the search finds
  are the same.
- A deny of a rule from the guard table is no longer lost for a long
  command (NOBLIVION-47). A refused override (`# guard-ok:`) with a reason
  of 30 KB passed, because the hook read the reason for its log before it
  printed the deny. A command with one word of 500 KB that broke a rule
  passed, because the credential guard reads each command first and its
  lexer needed over 1 second for that word. A deny of a shorter long
  command was printed, but its log line was lost. Now the reason and the
  command are read for the log after the print, and a denied call does not
  search the rows before it. The log text of a command or a reason over
  4 KB is made from its first 4 KB, with a note of the full length. The
  time limit stays: docs/guards.md names the commands that can still run
  out of it.
- Hybrid ranking no longer gives a keyword rank to a note that matches no
  word of the query (NOBLIVION-49). Before, the keyword list held the whole
  pool, and the notes with a keyword score of 0 were ordered by id. So the
  oldest notes got a fused score for a query they do not match. A note with
  no vector yet and no matching word was returned with no score, and the
  hook floors keep a row with no score: during a first backfill or a model
  change, old notes that had nothing to do with the prompt reached the
  context. Now the keyword list holds only the notes that match, as in
  keyword-only mode, and a note with no vector and no match is not returned.
  A note matches when it holds any word of the query, also a common word
  such as "the": the store has no stop-word list. So a note with no vector
  yet still comes back, with no score, when it shares only such a word with
  the prompt. During a backfill fewer unrelated notes reach the context
  than before, not none.
- Recall no longer misses a note whose only matching word is in exactly
  half of the notes of its pool (NOBLIVION-49). Such a word has a keyword
  weight of 0, so the note had a keyword score of 0, and the store read a
  score of 0 as "matches no word". With 4 notes and `deploy` in 2 of them,
  the prompt `how do I deploy` found nothing in keyword-only mode. In
  hybrid mode, with the entry above, a matching note with no vector yet
  was not returned. The store now compares the words: a note matches when
  it holds a word of the query. The keyword scores are unchanged. When
  every matching note has a keyword score below 0, the keyword order is not
  used in hybrid mode, as before: with two notes that both hold a word, the
  note with more uses of it has the lower score. The vector order then
  decides, and a matching note with no vector yet is still returned.
- A rule that the guard table build skips no longer goes unnoticed
  (NOBLIVION-50). A rule whose `violates` matches the empty command or an
  everyday command, or is too slow, does not block. Before, only
  `guard_table.py --rebuild --report` listed it. Now the session start
  prints one line that names the skipped rules and the reason.
- The guard table no longer goes stale (NOBLIVION-50). Before, a rule that
  a shell command deleted, edited or moved (`rm`, `sed`, `mv`, `git
  checkout`) kept its old effect until the next session, and a write of a
  `project_*.md` file did not rebuild the table. Now the table holds a
  stamp of the memory files (names, sizes, change times). The guard hook
  rebuilds the table before a call when the stamp changed, and a write of
  a memory file of any kind rebuilds it. The check adds about 0.3 ms to a
  call with 200 notes. A table that `NOBLIVION_GUARD_TABLE` names is not
  checked on each call. A build measures the speed of each `violates`
  expression once and keeps the result in the file `<table>.probes`, so a
  rebuild measures only a new or changed expression: in a test with 650
  rules, a rebuild after one change took about 0.2 seconds, and the first
  build about 7 seconds. A rebuild in the guard hook has a limit of 6 seconds.
  When it is not done in that time, the rules of the last build stay in
  force, and one line tells the user so for that change of the folder.
- A deny check that runs out of time is no longer silent (NOBLIVION-50).
  The call is still allowed after 1.5 seconds, but one line now says that
  the deny rules were not checked for this call. Before, only the guard
  log recorded the timeout.
- `noblivion consent embeddings --revoke` now takes effect on a running
  store at once. Before, the store read the consent only when it started, so
  every prompt and every backfill text still went to the remote embedding
  service until the store exited. The store now reads the consent before
  each remote call: each prompt embedding, each backfill batch and each
  single-row retry. Without the consent it sends nothing, and recall uses
  keyword search only. The same rule applies to an Ollama server that is not
  on this machine. A local backend does not pay for the check. A prompt
  embedding that still waits when its 1 second limit ends is no longer sent
  later. A new consent takes effect within seconds, without a restart. The
  health answer has a new field `embedding.consent`: `not_needed`, `given`
  or `missing` (NOBLIVION-51).
- A store whose embedding backend is `failed` no longer starts a thread
  and writes the line `embedding state: failed` to `store.log` every 0.5
  seconds (NOBLIVION-51). A failed model load and a start without the
  consent did this before, and with the entry above a consent revoke did it
  too: about 170,000 log lines a day. Now the store starts the backend
  again only when a start can change the state: when the hourly retry time
  is over, or when the consent is back. A new consent still takes effect
  within seconds, without a restart.
- A consent read that fails no longer ends the background jobs of the
  store (NOBLIVION-51). With the consent check above, the store reads the
  embeddings consent of a remote backend on each tick of its jobs loop and
  before each remote call. When that read failed with a database error (for
  example `database is locked`), the jobs loop ended: no index scan, no
  backfill and no maintenance until a restart. A search at that moment
  returned an error and no rows. Now the store sends nothing for that
  call. The search answers by keyword, the jobs loop goes on and reads
  again on the next tick, and `store.log` gets one line for each run of
  failed reads. A read that fails is not a revoke: the backend keeps its
  state. A local backend reads no consent and was not affected.
- The transcript miner no longer stores an ordinary request as a
  `correction` note (NOBLIVION-53). Its own word list read "Run the tests
  again please", "Is there no index on this table?" and "Please revert the
  last commit" as corrections. The miner now uses the correction test of
  the stop checks and the trust signals (`is_correction` in
  `hooks/stop_checks.py`), so one rule says what a correction is. When that
  file does not load, the miner stores no correction.
- The transcript miner takes a `review_request_changes` note only from the
  result of a reviewer agent call, the `Agent` or `Task` tool
  (NOBLIVION-53). Before, the text `**Verdict:** REQUEST_CHANGES` in any
  tool result made a note that said "Independent review": a web page, a
  file or shell output could put its own text there, a shell command
  included.
- docs/transcript-miner.md no longer says that the miner removes text that
  looks like an instruction to the model. The injection filter masks a
  fixed list of phrases. An instruction in plain words passes
  (NOBLIVION-53).

## 0.1.5 - 2026-10-04

Adds the real-session trust results and the replay tool that produced
them. On 521 real sessions the time-split test found no gain, and the
citation signal had low precision, so trust ranking and both trust signals
stay off by default. Also fixes three store and migration bugs. After the
plugin update, type `/noblivion:setup` in the next session: the store venv
must be rebuilt for 0.1.5.

### Added

- `tools/replay_transcripts.py` replays past Claude Code sessions offline
  through the prompt hook and the Stop flush's citation and correction
  scan, with the original times, into a scratch store. Then `noblivion
  trust timesplit` and the trust report run on real history
  (NOBLIVION-39).
- docs/trust.md has a new section "Real-session results (0.1.5)": counts,
  time-split results and the measured precision of the two transcript
  signals on one developer's real sessions, with the rules that set the
  defaults. Citation precision was 7 of 40 (Wilson 95% lower bound
  0.087), the correction signal had no event, and the time-split verdict
  was `no gain`, so the citation signal, the correction signal and trust
  ranking all stay off by default (NOBLIVION-39).

### Fixed

- `noblivion migrate-from-legacy` and the migration check in the setup
  script follow `CLAUDE_CONFIG_DIR` (NOBLIVION-40). Before, they read
  `~/.claude` also when another profile was in use, so `--apply` could
  change the settings and hooks of a profile without the plugin. With
  another profile, `~/.mcp.json` is left alone. New option `--config-dir`.
- The embed backfill no longer writes a vector of an older text
  (NOBLIVION-41). A pass that read a row before it changed could overwrite
  the vector of the new text, so recall ranked the row by its old text until
  the next pass. The write now checks the current text of the row in the
  same transaction.
- The `ensure-running` concurrency test accepts `running` from a caller that
  starts late and finds the store already up. It still asserts one `started`
  and one store process.
- With periodic indexing off (`NOBLIVION_INDEX_INTERVAL_S=0`), the store
  now runs an embed backfill pass when `content_rev` moves. Before, rows
  that `noblivion index` added or changed kept an old vector, or had none,
  until the store restarted (NOBLIVION-42).

## 0.1.4 - 2026-10-04

Adds the time-split test for trust ranking and two optional trust signals.
Both signals and trust ranking stay off by default. After the plugin update,
type `/noblivion:setup` in the next session: the store venv must be rebuilt
for 0.1.4.

### Added

- `noblivion trust timesplit`: the time-split test for trust ranking
  (NOBLIVION-38). It computes trust from the events before a cut and
  measures on the newer sessions whether the used notes rank higher with
  trust on than off (MRR and hit@k). It runs on your own store, per prompt
  when the hook's trust log exists, else per session. It changes no
  setting. Trust ranking stays off by default.
- A citation in a reply can count as a `use` (NOBLIVION-38): the reply
  names a shown note or repeats 8 words of its rule in a row. Setting
  `NOBLIVION_TRUST_CITATION_USE` or `trust.citation_use`, off by default.
  Its precision on a labelled set of made-up sessions was 0.67 at the first
  run.
- A user correction can count as a `contradict` (NOBLIVION-38): the user
  corrects a reply that cited a note shown in the last 2 prompts, on that
  note's topic. Setting `NOBLIVION_TRUST_CORRECTION_CONTRADICT` or
  `trust.correction_contradict`, off by default. Its precision on the
  labelled set is 0.80, and a correction does not say whether the note was
  wrong.
- With one of these settings on, the prompt hook writes the name and rule
  of each shown note once per session to
  `<data dir>/cache/by-session/<session id>.trust-shown.jsonl`. The trust
  flush removes it with the other session files.

## 0.1.3 - 2026-10-04

Makes the hooks correct for users other than the author: the memory folder,
the per-project guards and the stop checks. After the plugin update, type
`/noblivion:setup` in the next session: the store venv must be rebuilt for
0.1.3.

### Changed

- Behaviour change for readers of the trust report: a guard that only shows
  a rule (guard rows or label rows) no longer counts as a use
  (NOBLIVION-34). Only a guard deny, or a fetch with the MCP tool, is a use.
  Use counts in the report fall, so fewer notes reach "promote" and more
  can reach "retire". `NOBLIVION_RECALL_TRUST_MODE=a` now has no effect.
  Spooled guard-row events from an older version are not sent. Events the
  store already holds still count.
- The docs, the report text and the package description now call trust
  usage evidence for the retire, promote and demote report. Trust does not
  measure whether a note is correct, and trust ranking stays off by
  default until a time-split test shows a ranking gain (NOBLIVION-34).
- Behaviour change: the stop checks run in shadow mode by default
  (NOBLIVION-32). They run and log what would have blocked, but never block.
  Before, the commit, tests, notify and lesson checks blocked for every new
  user. Set `NOBLIVION_STOP_CHECK_MODE=enforce`, or the new config key
  `stop.mode`, to let them block. The new config key `stop.checks` chooses
  the blocking checks, like `NOBLIVION_STOP_CHECKS`. The log rows now hold
  `mode` and `would_block`.
- The `notify` check fires only when the session has a `PushNotification`
  tool, read from the transcript's tool list. Without one, it does not fire
  and the log row notes `notify_skipped`.
- Behaviour change: three score thresholds are now measured for the shipped
  model `BAAI/bge-small-en-v1.5` (NOBLIVION-33). The search floor
  `recall.min_score` goes from 0.3 to 0.68: at 0.3 it cut nothing, because
  this model gives an unrelated prompt a cosine of about 0.5 to 0.6. The
  hook and the MCP search tool now return fewer, more relevant hits. The
  error recall store floor goes from 0.60 to 0.70. The dedup cosine
  `dedup.min_cosine` goes from 0.82 to 0.75, so fewer duplicate pairs are
  missed. Set the env var or config key to keep an old value. The measured
  numbers are in the design doc, section 18.

### Added

- A new trust event kind, `contradict` (NOBLIVION-34). The guard records it
  when Claude Code overrides a deny with `# guard-ok: <reason>`. It is a
  trial and takes 2 uses off, so a note's trust value can now fall, also
  below its prior. The store keeps it in the existing `contradiction` rows;
  no migration is needed. Report rows carry `contradict_sessions`.
- `tools/eval_thresholds.py` and the made-up eval set
  `tools/eval/thresholds.json` measure precision and recall per threshold
  through a real store. CI job `real-model` installs the `embed` extra,
  runs the real-model tests and fails when a shipped threshold misses its
  floor. Each threshold names its model in `THRESHOLD_MODEL`; a test fails
  when the default model changes.
- `noblivion stop report [--days N] [--json]` counts the stop check log rows
  per check: would block, blocked, and logged only.
- An optional user-wide memory folder: `NOBLIVION_GLOBAL_MEMORY_DIR`, or the
  config key `global_memory_dir` (NOBLIVION-31). Default: none. When it is
  set, the store indexes it and searches it in every session, and recall, the
  guard table and the stop checks read it after the project folder. A file of
  the project folder wins over a file with the same name in the global folder,
  in the store and in the hooks. A file of the session's root now also wins
  over a file with the same name in a `recall.shared_roots` root.
- A Codex adapter (`codex/adapter.py`, `scripts/install_codex.py`). Codex
  uses the same store and the same memory files as Claude Code, with prompt
  recall, guards and task continuity. See `docs/codex.md` and
  `docs/shared-memory.md`.
- The MCP tool `noblivion_remember` saves a verified, redacted Markdown note
  in the memory folder. `NOBLIVION_SOURCE_CLIENT` names the client in the
  note (`claude_code` or `codex`).

### Fixed

- The store starts on macOS (NOBLIVION-35). The stdlib HTTP server looked up
  the host name of 127.0.0.1 when it bound the port. On macOS that lookup can
  block for 20 s or more, so the store wrote no `store.json` within the 10 s
  start wait and `/noblivion:setup` and the SessionStart hook reported "no
  answer from the store". The store now binds without a name lookup.
- The hooks find the memory folder from the session's project dir
  (`CLAUDE_PROJECT_DIR`), not from the `cwd` of the hook event
  (NOBLIVION-37). Before, a Bash `cd` into another git repository moved
  recall, the guards and the stop checks to that repository's memory folder,
  while Claude Code kept its auto memory on the project the session started
  in. The event `cwd` is still used when `CLAUDE_PROJECT_DIR` is not set or
  is not an existing folder (Codex, a hook run by hand). The Codex adapter
  drops a `CLAUDE_PROJECT_DIR` it inherits from an outer Claude Code session.
- The hooks find the session's memory folder the way Claude Code does
  (NOBLIVION-30). A session started in a subfolder of a git repository, or in
  a linked worktree, now uses the memory folder of the main checkout, so it
  gets recall. The hooks also follow `autoMemoryDirectory` in the Claude Code
  settings files, `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_PROJECT_DIR_NAME`. One
  rule, `resolve_memory_dir` in `hooks/hook_config.py`, serves the recall,
  error recall, subagent rules and trust flush hooks. When the folder does
  not exist, the recall hook writes one line to
  `<data dir>/cache/memory-dir.log`; the error recall hook writes one
  `memory_dir_missing` record to its log.
- The store's default folder list follows `CLAUDE_CONFIG_DIR` and the
  `autoMemoryDirectory` of the user and managed settings files.
  `scripts/install_codex.py` checks the same list.
- Every hook now uses the project memory folder of the session
  (NOBLIVION-31). Before, the guard table, the guard hook, the stop checks,
  continuity, the memory fields hook and the memory sync hook used the memory
  folder of the home folder unless `NOBLIVION_MEMORY_DIR` was set. For a user
  who did not start Claude Code in the home folder, the guards did nothing,
  and the lesson stop check asked Claude to save rules in a folder that recall
  did not search. Each hook now finds the folder from the `cwd` of its hook
  event (`resolve_memory_dir`). `NOBLIVION_MEMORY_DIR` still wins. The
  home-folder default (`default_memory_dir`) is removed.
- The guard table is kept per project, in
  `<data dir>/guard-tables/<slug of the memory folder>.json`, so two sessions
  in two projects do not overwrite each other's table. The SessionStart
  rebuild reads the `cwd` from its hook event. The guard hook builds a
  missing table once. `NOBLIVION_GUARD_TABLE` still names one fixed file.
- The memory sync hook keeps its Bash stamp per project folder, and gives the
  indexer the project folder.

## 0.1.2 - 2026-10-04

Fixes from the first real install on a second host. After the plugin
update, type `/noblivion:setup` in the next session: the store venv must be
rebuilt for 0.1.2.

### Added

- The slash command `/noblivion:setup` (`skills/setup/SKILL.md`). It runs
  `install.sh` with the plugin data dir that Claude Code fills in, so the
  setup works from the chat, also in the VS Code chat with no terminal. The
  SessionStart line now names it first and the terminal command second.
  (NOBLIVION-29)
- `install.sh` starts the store at the end (`noblivion ensure-running`).
  Memory recall works from the next prompt of the session that ran it. So
  the path from `claude plugin install` to working recall is at most two
  sessions, not three. `--no-start` skips the start. An empty `--data-dir`
  is refused. (NOBLIVION-29)

### Fixed

- After `claude plugin uninstall`, the data dir came back at once with an
  empty `noblivion.db`. Cause: `uninstall.sh` sent SIGTERM to the store and
  did not wait. The store was still stopping when Claude Code deleted the
  data dir, and its stop opened a new connection for the WAL checkpoint;
  `db.connect` made the folder and the file again. Now only `install.sh`
  makes the data dir. `db.connect` opens an existing database only unless
  the caller asks to create one. Only the store and `noblivion index` make
  a new database, and only after `install.sh` has run (the install stamp in
  `venv/`). `mine`, `trust`, `dedup` and `consent` exit with code 6 without
  a database. The launcher, the store and every hook never make a missing
  data dir. A running store stops when its data dir is deleted.
  `uninstall.sh` waits until the store has exited. (NOBLIVION-28)

## 0.1.1 - 2026-10-04

Fixes from the fresh-install test of 0.1.0. After the plugin update, run
the install command that the first session prints, because the store venv
must be rebuilt for 0.1.1.

### Fixed

- The MCP tool `noblivion_recall` answered `store_down` in every session.
  `.mcp.json` passed the literal text `${CLAUDE_PLUGIN_DATA}` to the MCP
  server. The `env` block is gone: Claude Code sets the variable by itself.
  A data dir value that still holds `${` now counts as unset. A test fails
  on any variable in the plugin JSON files that Claude Code does not expand
  in that field. The MCP server reports the plugin version. (NOBLIVION-24)
- A store that could not start was silent. The store now logs the bind
  error with its reason and writes it to `<data dir>/store.error`.
  `noblivion ensure-running` waits up to 10 seconds for the store, prints
  `failed` with the reason and exits with code 1. The SessionStart hook
  shows one line with the reason. (NOBLIVION-25)
- The data dir could be mode 0775 when Claude Code made it before the
  install. `install.sh`, the SessionStart hook, the launcher and the store
  now set it to 0700, and the hooks make their folders with mode 0700.
  (NOBLIVION-27)
- The first session of a fresh install printed
  `guard table: rebuild failed: memory folder ... does not exist`. No
  memory folder now means no guards, with no error line. (NOBLIVION-27)

### Changed

- The default store port is `0`: the system picks a free port, and the
  hooks read it from `store.json`. The fixed port 8894 was taken on a test
  host. Set `port` in `config.json` to use a fixed port. (NOBLIVION-25)
- The uninstall steps keep the database by default. `uninstall.sh` and
  `docs/install.md` now say to run
  `claude plugin uninstall noblivion --keep-data`, and say that without
  `--keep-data` Claude Code deletes the whole data dir, the database
  included. (NOBLIVION-26)
- The install docs use the HTTPS URL for `marketplace add` (the short form
  `<owner>/NOBLIVION` can clone over SSH) and show the terminal commands
  `claude plugin marketplace add`, `claude plugin install` and
  `claude plugin list`. (NOBLIVION-27)

## 0.1.0 - 2026-10-03

First release.

- The Claude Code plugin: hooks for recall, guards, stop checks,
  continuity, memory sync, the trust flush, the store start and the
  transcript miner; the MCP tool `noblivion_recall`.
- The local store: SQLite, keyword and optional vector search, served on
  `127.0.0.1` with a token handshake.
- Trust scoring, the transcript miner and opt-in dedup.
- `scripts/install.sh`, `scripts/uninstall.sh` and
  `noblivion migrate-from-legacy`.
