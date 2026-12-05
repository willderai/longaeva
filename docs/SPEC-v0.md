# Context tree: build spec v0 (2026-12-02)

Goal: a tree that serves skills, tools and context at 10x-100x fewer tokens with accuracy and use the same.

This spec is the common core of the design notes behind the prototype.

## What it is
A standalone local tool. It turns everything an agent loads up front (instruction files, memory files, skills, tool descriptions) into a tree of leaves. The agent starts with one small root card and one tool, and loads a leaf's body only when it needs it.

## Measured starting point (r5-stage0-results.md, r5-data.md)
- Crew start-up load is about 70.8k tokens: client base 39.1k (not ours), our instruction files 25.2k, skills/plugins/hooks 4.4-7.3k, MCP tool text 2.0k.
- In 451 crew runs: no skill calls, no MCP tool calls, 12 of about 122 offered tools used.
- A keyword ranker plus a hot set surfaced only about half of 164 real memory reads, so push alone is not enough. Pull (find) must exist.

## Parts and owners (one builder each, no builder edits another's folder)
1. `ingest/` reads sources and writes leaves. Also the census: tokens before and after.
2. `ctree/` is the store, the access check, the root card and the MCP server.
3. `hook/`: the push hook.

## Shared file format: `data/<profile>/leaves.jsonl`
One JSON object per line:
- `id`: stable, `[a-z0-9._-]+`, derived from kind, source path and heading.
- `kind`: `rule` | `memory` | `skill` | `tool` | `doc`.
- `scope`: dot path, for example `org.crew.alpha`. Access is by scope prefix.
- `path`: place in the tree, list of short segments, for example `["instructions","git","commits"]`.
- `card`: one line, at most 25 tokens (est = chars/4), written by the source's author where one exists (a skill's description, a memory index line, a heading). Never written by a model in this build.
- `body`: the full text.
- `tokens_card`, `tokens_body`: ints, est = ceil(chars/4).
- `triggers`: optional list of `{type: "file_glob"|"command"|"keyword", value}`.
- `source`: file path and line range it came from.
- `status`: `confirmed` | `draft`. Ingest writes `draft` (or `confirmed` only for text already in the approval ledger). A leaf is served only if it is `confirmed` and the SHA-256 of its card and body is in `data/<profile>/approved.json`, written by the person-run `python3 -m ctree.approve <profile>` (`--yes-ids id=HASH`, or one-time `--approve-all-unreviewed` with a typed confirmation). Text that changes after approval is not served until approved again. The server and the hook use the same loader and access code.
- `version`: int.
Profiles: `crew-alpha` (an example agent's launch setup) and your own interactive profile. `data/` is git-ignored and never leaves this machine.

## Behaviour
- **Root card:** at most 800 tokens. It lists top-level branches with counts, the resident leaves' cards, and how to call the tool. Bytes are stable: fixed order, no timestamps, so it caches.
- **Resident set:** leaves that are always shown in full. Default: empty. A leaf is resident only by an explicit list in `data/<profile>/resident.txt`.
- **One tool, `ctx`,** with `action: "find" | "open"`. `find(query, kind?, limit<=8)` returns cards only, by one search over all readable leaves (BM25-style keyword scoring, stdlib). `open(ids<=5)` returns bodies. No level-by-level walk.
- **Push:** the hook adds matching bodies at prompt time by trigger and by task text, inside a fixed budget (default 1,500 tokens). It never calls a model.
- **Access:** deny by default. A caller has a list of granted scope prefixes, fixed at server start from a local file. A leaf is readable only if its scope is under a grant. Hidden, draft and deleted leaves answer exactly like missing ones: same bytes, no counts. No admin or debug route that lists hidden leaves. All of this is hard-coded and tested.
- **Writes:** none through the tool in this build. Leaves change only by re-running ingest on reviewed files. A skill is an instruction, so a writable tree would be a prompt-injection channel.
- **No network, no model calls, standard library only.** Python 3, sqlite3, unittest.

## Done means
Each part has unit tests run with `python3 -m unittest`, a README section, and one local commit. Report pass and fail counts from the test output.

## Changes in wave 4 (2026-12-02)
- Tokens: one estimator, UTF-8 bytes x 0.374 (`ctree/tokens.py`), replaces chars/4 everywhere. Root card cap 800 tokens and 4,000 characters; card cap 60 tokens; find body budget 1,200; push budget 1,500; resident budget 3,000 at session start.
- `find` adds the top body when it is a clear winner (score at least 1.5x the second, at least two query terms, within 1,200 tokens); `bodies=false` turns it off. Exact id, file name or title resolves by dictionary lookup first, in `find` and `open`.
- The root card holds no counts and no resident text. Resident text comes from the hook at session start (by role); leaves with `file_glob` or `command` triggers are pushed at tool time. The hook reads a search index compiled at approve time.
- Cards: an author line `Use when: ...` directly under a heading is that section's card (`card_source: author`). `python3 -m ingest.cardcheck <profile>` lists sections with no author card and scores each card.
- Approval: hash covers scope, kind, triggers, card, body; ledger key `<scope>/<id>`, format 2, with approver and time; no `--yes-all`; review text is escaped. Limits: `ctree/README.md`.

## Changes in wave 5 (2026-12-02)
- Ranking by use: `use.jsonl` log, capped use prior (10 sessions minimum, at most +15%), odds on find lines, per-scope counts; flag `--no-use-prior`. See `ctree/README.md`. Check: `docs/USE-PRIOR-RESULTS.md`.
- Kinds: `prompt`, `agent`, `command` beside the five old ones. Sources: `agents` (folder of subagent files), `commands` (every `commands` folder under a root, one copy per `owner:name`), `prompts` (one leaf per heading), `tool_names` (names from a run's init record, cards only), and `tools` accepts a plain list of names. Name-only tool leaves carry `cards_only: true` and `card_source: name`. The census counts kinds apart with author cards, name-only leaves and what loads today.
