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

The one-pass numbers hold the read and check steps only. Questions and compare add to them.

Causes of the poor first build:
- The model copies quotes badly: 166 of 448 copied quotes were not in the source.
- Many small steps lose lessons at each step, and thinking takes most of the tokens.
- The JSON schema mode of the server allows endless blank space. 22 of 56 answers were lost to it.
- With a length limit on a field, that mode also forbids `"` and `\`, so many source lines cannot be copied.
- The check gave its verdict before its reason. Without thinking it refused 20 of 45 good lessons.

## Design

One step reads, code takes the proof, one step checks. The model thinks only in the compare step.

1. **Rows and lines.** Use the present rows (at most 3,000 characters). Split each row into lines of at most
   400 characters. Pack at most 20,000 characters in one request. Give a number only to lines of a human
   user row or a tool output row. Other rows are context without numbers, so the model cannot cite them.
2. **Read, no thinking.** The answer has `points` first (1 to 20: line number and a short text), then
   `lessons` (at most 12). A lesson has `lines` (1 to 3 ranges), category, scope, title, when, lesson.
   Without the points the model often answers with an empty list. The model copies no text and gives no `why`.
3. **Code takes the proof.** The cited line numbers give exact offsets in the source row. The stored quote is
   that source text. Refuse a lesson with no valid line or with more than 30 cited lines. Keep the present rules
   for roles, secrets, injection and authority, and the rule that each number in a lesson stands in its proof.
4. **Check, no thinking, reason first.** Six lessons in one request. The order of the answer fields is:
   weakest claim, proof words, supported, doubt, clear, lasting, useful.
5. **Questions.** Ask for the 2 to 3 questions only for lessons that passed the check.
6. **Compare.** Unchanged, with low thinking. It is the next step to make cheaper.

There is no pick step and no repair step.

## Answer format

Send a grammar, not a JSON schema. The grammar has fixed spacing (`, ` and `: `), so blank space cannot run away.
Each text field is one plain character set with a limit: `c ::= [^\0-\x1f\"\\]` and `"\"" c{0, 601} "\""`.
Do not add an escape branch below a long repeat. That form slowed the model server to about one token each
second for all its users. Measure a new grammar form offline before you send it to a shared server.

## Lost requests

Halve a read request that ends with `length`, `timeout` or `unsafe_request`, down to one row. Then a row that
the secret filter refuses costs only that row.

## Known limits

- The check finds fewer negated rules than the check with thinking: 39 of 49 against 48 of 49.
- It refuses 17 of 37 lessons that a reviewer called good.
- Very dense text holds more points than one answer takes.
- The noise share of this design is not measured yet.

## Acceptance

1. Tune only on seen parts. Then freeze the prompts.
2. Run the held-out parts once.
3. Label the kept lessons. A person checks 20 of them.
4. Go live only when the noise and cost targets pass and the operator signs off.
