# ctree

Local, read-only context server. Standard library only, no network, no model calls.
Spec: `docs/SPEC-v0.md`.

## Files
- `store.py` loads `leaves.jsonl` into SQLite; only `confirmed`, well-formed leaves are kept.
- `access.py` hard-coded deny-by-default scope check.
- `search.py` BM25 over card + body of readable leaves. The one scorer: the server, and the push hook use it. `Index.rank` returns (leaf, score, matched terms) with optional min terms, min score and dropped words.
- `tokens.py` the one token estimator (UTF-8 bytes x 0.374, measured in Stage 0). Every cap and budget uses it; no other file holds a tokens-per-byte number.
- `rootcard.py` root card: at most 800 tokens and 4,000 characters (the client cuts server instructions at 4,096), no counts, no resident text, byte-stable.
- `names.py` exact-name map: id, file name, title (and card text) to leaves, by dictionary lookup, over readable leaves only.
- `compiled.py` read side of `compiled.sqlite`, the search index the hook opens (written by `approve/compile.py` at approve time).
- `approvals.py` the ledger: hash of scope, kind, triggers, card and body, keyed by `<scope>/<id>`.
- `approve/` the person-run approval step (the only part that writes files).
- `use.py` the use log (`data/<profile>/use.jsonl`: time, session, ids and scopes shown or opened, salted query hash; never leaf or query text) and the use prior built from it.
- `server.py` stdio MCP server, one tool `ctx` (`find`, `open`). No write, debug or admin action.

## The tool
- `find(query, kind?, limit<=8, bodies?)`: an exact id, file name or title (a dictionary lookup, before any scoring) goes first, then BM25 hits. It returns cards, and also the full body of the top hit when that hit is a clear winner: it is an exact one-leaf name match, or its score is at least 1.5 times the second (`WIN_RATIO`) and it matches at least two query terms (one if the query has one), and the body is within 1,200 tokens (`BODY_BUDGET`). The reply says which body was included, or that a winner was too big to include. `bodies=false` turns it off. Leaves the caller may not read are not in the map, the scores or the body: they answer like missing ones.
- `open(ids<=5)`: bodies by id; an exact file name or title also works. A name that matches several leaves answers with their ids and opens nothing.

## Use log and use prior (wave 5)
The server appends one line per find (ids shown, in order) and per open (ids opened) to `use.jsonl` beside the leaves file, with a session id (random per server start) and a time. Ids, scopes and counts only; a find also stores an HMAC of the query under a random per-profile salt (`use.salt`, mode 0600) for grouping. Not written when a find has no hits or an open finds nothing, so a hidden id leaves no trace. `--no-use-log` stops logging; `--use-log PATH` moves it.

The prior (`ctree/search.py`, `Index.rank(..., use=)`): opens per exposure, smoothed toward the caller's mean rate, counted only when the open followed a show in the same session. It applies after 10 distinct sessions showed the item, only lifts (shown and ignored: no change), and multiplies a score that is already above zero by at most 1.15, so it reorders near ties and cannot lift an item with no word match. Find lines then end with `| opened 12 of 20` once an item has that history. `--no-use-prior` turns both off and results are the same bytes as before the prior existed. The stats are read once at start from `use.jsonl`.

Access: counts are per (id, scope) and are built only from the leaves the caller can read (served copy of each id). Hidden-scope counts do not reach the ranking, the odds, the mean rate, the root card or `ingest/resident.py --from use`, not even as a session count. Tested against the same hidden-equals-missing cases as the access rules (`ctree/test_use.py`). The hook's compiled index does not use the prior. Check on crew logs: `python3 replay/useprior.py --legacy-ledger` (`docs/USE-PRIOR-RESULTS.md`).

## Session start and tool time (hook)
Resident text is not in the server instructions. `hook/push.py --session-start` prints the role's resident set (`resident.txt`, or `resident.<role>.txt` with `--role`) in file order, no task text needed, same bytes every time. `hook/push.py --tool-time` prints leaves whose `file_glob` or `command` trigger matches the tool call. See `hook/README.md`.

## Approval, and what it does not protect against
A leaf is served only if the SHA-256 of its scope, kind, triggers, card and body is in `data/<profile>/approved.json` under `<scope>/<id>`, and its status is `confirmed`. Text copied to another scope or kind, or with other triggers, is not approved there. `python3 -m ctree.approve <profile>` shows each pending leaf's full body (a diff first when an approved version exists) and its hash, with control characters, ANSI escapes, bidirectional marks, zero-width and tag characters escaped as `<U+XXXX>`. `--yes-ids id=HASH ...` approves a named id only if its text still has the hash that was shown; an id without a hash is refused. `--approve-all-unreviewed` (one time, only when no ledger exists) prints a warning and every body, then needs the typed phrase `approve all N unreviewed`, and approves exactly the text it showed. `--upgrade-ledger` carries a format-1 ledger over for unchanged text only. There is no other approve-everything path. Each entry records who approved (the OS user name) and when (UTC). Approving also recompiles `compiled.sqlite`.

What this does not protect against: any process running as the same OS user can write `approved.json`, `leaves.jsonl` and `compiled.sqlite`, run the approve command with `--yes-ids`, or delete the ledger and run `--approve-all-unreviewed` again (the typed phrase is read from stdin, so a script can supply it). The ledger stops silent edits by tools that do not know about it and records who approved what; it does not stop an agent or script that runs as the person. The recorded approver name is the OS user, so it cannot tell a person from a process running as that person. The compiled index is checked by file size and modification time, not by content, so a writer can fake it too.

What would close it: give the data folder to a separate OS user (for example `ctree`) with mode 0755 on the folder and 0644 on the files; run ingest and approve as that user (`sudo -u ctree ...`, which needs the person's password or Touch ID); keep the server and hook reading as the normal user. Then an agent running as the normal user cannot write the ledger. This is a system change and is not done here.

## Access rules
Grants are a JSON list of scope prefixes, e.g. `["org.crew.alpha", "org.shared"]`, read once at start.
A leaf is readable only if its scope equals a grant or is under it on a dot boundary
(`org.crew` covers `org.crew.alpha`, not `org.crewx`). No wildcards. A missing, empty or malformed
grants file means nothing is readable. Draft, hidden, deleted and unreadable leaves answer exactly
like missing ones (`not found` / `no results`).

## Run
From the repo root:

    python3 -m ctree.server --leaves data/crew-alpha/leaves.jsonl \
        --grants data/crew-alpha/grants.json

It speaks newline-delimited JSON-RPC on stdin/stdout and logs nothing.
Fixtures to try: `ctree/fixtures/leaves.jsonl`, `ctree/fixtures/grants.json`.

## Register in an MCP client (text only, not done for you)
Add to the client's MCP config:

    {"mcpServers": {"ctree": {
      "command": "python3",
      "args": ["-m", "ctree.server", "--leaves", "data/crew-alpha/leaves.jsonl",
               "--grants", "data/crew-alpha/grants.json"],
      "cwd": "/path/to/context-tree"}}}

## Tests

    python3 -m unittest discover -s ctree -t .
