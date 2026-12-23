<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# 0002: The miner for a local model

Status: chosen for build under NOBLIVION-295. It is not live. The held-out test decides if it can go live.

## Goal

Find lasting lessons in work sessions with one local 27B model on one GPU.
- Noise: at most 10 lessons in 100.
- Cost: at most one fifth of the output tokens of the old miner.
- Every lesson has exact source text as proof.

## What the review measured

All runs use the same 9 seen session parts with 23 useful notes. A note counts as found when a lesson
from the same source rows holds at least half of its words. This is a tuning measure, not a quality result.

| Design | Notes found | Notes kept after the check | Output tokens |
|---|---|---|---|
| First build: pick, distil, check, repair, compare, with thinking | 6 | 2 | 334,295 |
| One pass, no thinking, plain answer | 5 | 2 | 15,404 |
| One pass, no thinking, points first | 13 | 8 | 67,196 |
| The same with 8,000 characters for each request and typed points | 15 | 9 | 124,797 |
| Line shift, copied unsupported words, trim | 10 | 7 | check 22,000 for 209 lessons; full run not measured yet |

The read step varies between runs, so compare settings by the average of three runs or more. The read step
alone found on average 8.4 notes with 20,000 characters for each request (five runs, 5 to 11) and 11.0
with 12,000 (three runs, 10 to 12). A second read with other borders found 14, but its lessons take the
full run over the cost limit.

The one-pass numbers hold the read and check steps only. Questions and compare add to them.

Causes of the poor first build:
- The model copies quotes badly: 166 of 448 copied quotes were not in the source.
- Many small steps lose lessons at each step, and thinking takes most of the tokens.
- The JSON schema mode of the server allows endless blank space. 22 of 56 answers were lost to it.
- With a length limit on a field, that mode also forbids `"` and `\`, so many source lines cannot be copied.
- The check gave its verdict before its reason. Without thinking it refused 20 of 45 good lessons.

## Design

One step reads, code takes the proof, one step checks. No step uses thinking.

1. **Rows and lines.** Use the present rows (at most 3,000 characters). Split each row into lines of at most
   400 characters. Pack at most 12,000 characters in one request. Give a number only to lines of a human
   user row or a tool output row. Other rows are context without numbers, so the model cannot cite them.
2. **Read, no thinking.** The answer has `points` first (1 to 20: line number and a short text), then
   `lessons` (at most 12). A lesson has `lines` (1 to 3 ranges), category, scope, title, when, lesson.
   Without the points the model often answers with an empty list. The model copies no text and gives no `why`.
3. **Code takes the proof.** The cited line numbers give exact offsets in the source row. The stored quote is
   that source text. Compare words in the title, when and lesson with the cited lines. Give rare words in
   the request more weight. If the score is below 0.2 and one offset for all cited ranges gives a score
   more than 1.7 times as high, use the shifted lines. On a tie use the offset closest to zero.
   Refuse a lesson with no valid line or with more than 30 cited lines. Apply the rules for roles,
   secrets, injection and authority to the selected proof. Each number in a lesson must stand in its proof.
4. **Check, no thinking, reason first.** Six lessons in one request. The order of the answer fields is:
   id, proof (200 characters), extra (160), supported, need (160), clear, lasting, useful.
   Proof shows the main statement. Extra copies the words that the quotes fail to show. Need gives a
   later task or question. If supported is no and proof is present, code sets supported to yes when
   extra has at least 12 letters and digits and occurs in the joined quotes after removal of all other
   characters and conversion to lower case. If supported is still no, proof is present and extra occurs
   in the lesson, remove the full sentences that hold extra. Keep the first sentence. If the remaining
   text has at least 40 characters, give it a new id. Drop duplicates. Check the trimmed lessons once
   more in groups of six. Refuse missing answers and lessons that fail this check. Count shifted and
   trimmed lessons.
5. **Questions.** Ask for the 2 to 3 questions only for lessons that passed the check.
6. **Compare, no thinking.** Compare each lesson only with its listed targets. The order of the
   answer fields is id, note, note_says (200 characters), lesson_says (200 characters), both_true,
   newer. The model copies both statements before it answers yes or no. Code names the action.
   An empty note means add. If both_true is yes, strengthen. If both_true is no and newer is yes,
   update. If both are no, conflict. Ask once more for unusable answers. The planted test had 72
   equal and 45 contradicting notes. The new form got 70 and 43 right with 11,499 output tokens.
   The earlier form with thinking got 50 and 42 right with 56,131 output tokens. On the real
   notes of 13 seen parts, the new form used 7,834 output tokens. The earlier form used 89,704.

There is no pick step.

## Answer format

Send a grammar, not a JSON schema. The grammar has fixed spacing (`, ` and `: `), so blank space cannot run away.
Each text field is one plain character set with a limit: `c ::= [^\0-\x1f\"\\]` and `"\"" c{0, 601} "\""`.
Do not add an escape branch below a long repeat. That form slowed the model server to about one token each
second for all its users. Measure a new grammar form offline before you send it to a shared server.

## Lost requests

Halve a read request that ends with `length`, `timeout` or `unsafe_request`, down to one row. Then a row that
the secret filter refuses costs only that row.

## Known limits

- The check catches 174 of 182 planted errors, including 44 of 49 negated rules.
- It refuses 9 of 37 lessons that a reviewer called good.
- Very dense text holds more points than one answer takes.
- Own labels of a sample on seen parts show about 8 clear noise lessons in 100.

## Acceptance

1. Tune only on seen parts. Then freeze the prompts.
2. Run the held-out parts once.
3. Label the kept lessons. A person checks 20 of them.
4. Go live only when the noise and cost targets pass and the operator signs off.
