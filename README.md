# Longaeva (prototype)

> DRAFT: the name, this README and the licence holder are drafts awaiting the owner's review.

Status: **experimental prototype, no real outcomes yet.** Token figures in `docs/SPEC-v0.md` are design targets or
estimates from a calibration set, not measured results of this repo.

A local tool that turns what an agent loads up front (instruction files, memory files, skills, tool descriptions) into a
tree of leaves. The agent starts with one small root card and one `ctx` tool, finds leaves by search and loads a leaf's
body only when needed. Access is deny-by-default by scope prefix; a leaf is served only when a person has approved its
exact text.

| Folder | What |
|---|---|
| `ctree/` | store, access check, search (BM25), root card, approval ledger, MCP server |
| `ingest/` | reads source files and writes `data/<profile>/leaves.jsonl`; census of token counts |
| `hook/` | push hook: delivers matching leaves at prompt, session start and tool time |
| `docs/SPEC-v0.md` | build spec v0 |

Python 3.9+, standard library only, no network, no model.

## Try it (fixtures only)

```sh
python3 ingest/build.py example                          # writes data/example/leaves.jsonl (drafts)
python3 -m ctree.approve example                         # a person reads every body, then approves: --yes-ids id=HASH ...
python3 -m unittest discover -s ctree -t . && python3 -m unittest discover -s ingest && python3 -m unittest discover -s hook
```

The approve command prints each leaf's id and hash. Copy them from its output, for example:

```sh
python3 -m ctree.approve example --yes-ids memory.alpha=e762d8054d74b17231827fbcbd06ecf9b5d819b75bdfb256aa715163e7da2517
```

See `ctree/README.md` for the server and `hook/README.md` for the hook. `data/` is git-ignored: your own leaves never
leave your machine.

## Tests

Each folder has its own tests (`ctree/test_*.py`, `ingest/test_*.py`, `hook/test_*.py`).
