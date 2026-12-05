# hook: prompt-time push

`push.py` reads one JSON object on stdin and prints text to add to the prompt. It prints nothing when no leaf matches. Python 3 standard library only. No model call, no network. Same input and same leaves file give the same bytes.

## Input

```json
{"prompt": "task text", "cwd": "/path", "files": ["recent/file.py"], "command": "optional"}
```

Only `prompt` is required. `grants` or `scope` in the input are ignored.

## Choosing what to push

1. Trigger matches, in order: `file_glob` (against `files`), `command`, `keyword` (against the prompt). Ties by leaf id.
2. Then keyword score (`ctree/search.py` BM25, the same scorer as the server) on the prompt. Stop words, numbers and boilerplate header words (run, mini, model, gate, open, item, pause, ...) are ignored. A leaf needs at least 2 matching terms and a BM25 total of at least 2.3 x ln(leaves+1). A weak match pushes nothing; trigger matches always win.
3. Duplicate ids and duplicate bodies are pushed once. At most 8 leaves.
4. Fixed budget, default 1,500 est tokens (chars/4), counting the header. A body that does not fit becomes a one-line card with "open it with ctx"; if even that does not fit the leaf is skipped.

## Access

Deny by default. A leaf is read only if `status` is `confirmed` and its `scope` equals or sits under a granted prefix (segment-wise: `org.crew.alpha` does not grant `org.crew.rosebud`). Grants come only from a local file, one prefix per line (`# comments` allowed), default `data/<profile>/grants.txt`. No file or an empty file means nothing is pushed.

## Run it by hand

```
echo '{"prompt":"how do we write commit messages"}' | python3 hook/push.py --profile crew-alpha
python3 hook/push.py --leaves data/crew-alpha/leaves.jsonl --grants data/crew-alpha/grants.txt --budget 1000 < input.json
```

Any error exits 0 with no output, so the hook cannot block a prompt.

## How it would be wired into a client (text only, not done)

A client that supports a user-prompt hook (Claude Code's `UserPromptSubmit` is the model) would get one entry in its settings that runs `python3 /path/to/context-tree/hook/push.py --profile <profile>` with the prompt JSON on stdin. Whatever the script prints on stdout is added to the context for that turn. The client's hook payload carries `prompt` and `cwd`; a small wrapper can add `files` from the session's recently touched paths. The grants file is written by the operator on the machine, not by the agent. The same profile's `ctx` MCP tool (from `ctree/`) is registered separately so the agent can `find` and `open` anything the push missed.

Tests: `python3 -m unittest hook.test_push` from the repo root.

## Speed: the compiled index

`python3 -m ctree.approve` writes `data/<profile>/compiled.sqlite` (also `python3 -m ctree.approve.compile <profile>`). It holds only leaves that were approved, confirmed and readable under the profile's grants, with their BM25 posting lists. The hook opens it read-only (never pickle) and reads only the posting lists of the query's words, so its time stays near flat as the library grows. If the file is missing or stale (leaves file, ledger or grants changed since it was compiled), the hook uses the slow path: load, re-check approvals, re-index. Same output either way (tested). Timings: `python3 hook/bench.py`; numbers are in `docs/REPLAY-RESULTS.md`.

## Session start (role binding)

`python3 hook/push.py --profile crew-alpha --session-start < payload.json` prints the leaves listed in `data/crew-alpha/resident.txt` (or `resident.<role>.txt` with `--role <role>`), in file order, within `--budget` (default 3,000 tokens; a body that does not fit becomes a card line). It needs no task text, so it works for scheduled runs. Only approved, confirmed, readable leaves are shown; others are skipped like missing ones. The text has no dates or counts, so it caches.

## Tool time

`python3 hook/push.py --profile crew-alpha --tool-time [--seen-file F] < payload.json`, with a tool-call payload (`tool_name`, `tool_input.file_path` / `path` / `notebook_path` / `command`), prints JSON `{"hookSpecificOutput": {"hookEventName": ..., "additionalContext": ...}}` with the leaves whose `file_glob` or `command` trigger matches. Keyword triggers and scoring need task text and are not used. `--seen-file` lists ids already pushed this session so they are not repeated. Unverified against the client: that a PreToolUse or PostToolUse hook accepts this output shape; check before wiring it.

Budgets are tokens by the shared estimator (`ctree/tokens.py`, 0.374 per byte), not chars/4.
