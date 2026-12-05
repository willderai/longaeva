#!/usr/bin/env python3
"""Prompt-time push hook for the context tree (standard library only).

stdin : JSON object with the prompt text under "prompt" (or "user_prompt"),
        optionally "cwd" and "files" / "recent_files" (list of paths) and
        "command" (a command about to run).
stdout: text to add to the context, or nothing.

No model, no network. Deterministic for the same input and the same leaves file.
Deny by default, by the same code as the ctx server (ctree.access, ctree.store,
ctree.approvals): a leaf is read for output only if it is confirmed, its current text
is in the approval ledger (approved.json beside the leaves file), and its scope is
under a granted prefix. Grants come from a local grants.json (the server's format),
never from the hook input. The profile is an argument, never read from the environment.

  python3 hook/push.py --profile crew-alpha < payload.json                  prompt-time push (task text)
  python3 hook/push.py --profile crew-alpha --session-start < payload.json  role-bound resident set, no task text
  python3 hook/push.py --profile crew-alpha --tool-time < payload.json      leaves whose file_glob/command trigger
                                                                           matches the tool call about to run
  python3 hook/push.py --leaves L.jsonl [--grants G.json] [--approved A.json] < payload.json

Speed: `python3 -m ctree.approve` compiles the index into compiled.sqlite beside the leaves file. The hook
opens it read-only and reads only the posting lists of the query's words, so its time does not grow with the
library. If that file is missing or stale (leaves, ledger or grants changed since), the hook falls back to the
slow path: load, re-check approvals and re-index every prompt. Same output either way.
"""
import fnmatch
import hashlib
import itertools
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from ctree import access, approvals, search  # noqa: E402
from ctree.compiled import Compiled  # noqa: E402
from ctree.store import Store  # noqa: E402
from ctree.tokens import est_tokens  # noqa: E402  (the one shared estimator)

DEFAULT_BUDGET = 1500          # tokens (calibrated estimator) for a prompt-time or tool-time push
RESIDENT_BUDGET = 3000         # tokens for the session-start resident set
MAX_STDIN = 1000000
PROFILE_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
INTRO = "[context-tree] Pushed leaves for this task (call ctx open <id> for others):"
INTRO_RESIDENT = "[context-tree] Always-on leaves for this role (call ctx open <id> for others):"
INTRO_TOOL = "[context-tree] Leaves for the tool call you are making (call ctx open <id> for others):"
# Words that head every crew run's task line or every instruction file; they match many leaves and say nothing.
BOILERPLATE = frozenset("""run runs running mini model cap gate open item items claude sonnet opus haiku min mins minutes
hours agent agents file files section note notes rule rules task tasks work step steps
forced permit permits fired false true none pause controls""".split())
MIN_TERMS = 2          # at least this many distinct query terms must match
MIN_SCORE_PER_LOGN = 2.3  # BM25 total must reach this x ln(leaves+1), about two rare terms; below that push nothing
TRIG_ORDER = {"file_glob": 0, "command": 1, "keyword": 2}


def min_score_for(n_leaves):
    return MIN_SCORE_PER_LOGN * math.log(n_leaves + 1)


in_scope = access.is_readable   # one access rule, in ctree/access.py


def load_grants(path):
    """The server's grants.json format and rules; a bad entry or a missing file gives []: nothing served."""
    return list(access.load_grants(path))


def load_leaves(path, grants, approved_path=None):
    """Return readable leaves only (confirmed, approved text, granted scope), sorted by id.
    Same loader as the server. approved_path defaults to approved.json beside the leaves file."""
    st = Store()
    try:
        st.load_jsonl(path, approvals.load_ledger(approved_path or os.path.join(os.path.dirname(os.path.abspath(path)), "approved.json")))
    except OSError:
        return []
    out = st.readable(tuple(access.parse_grants(list(grants))))
    st.db.close()
    return out


Scorer = search.Index  # the one scorer, shared with the ctx server and the replay


def trigger_hits(leaf, prompt, cwd, files, command):
    """Best (lowest) trigger rank for this leaf, or None."""
    best = None
    low = prompt.lower()
    for t in leaf.get("triggers") or []:
        if not isinstance(t, dict) or not isinstance(t.get("value"), str) or not t["value"]:
            continue
        typ, val = t.get("type"), t["value"]
        ok = False
        if typ == "file_glob":
            for f in files:
                rel = os.path.relpath(f, cwd) if cwd and os.path.isabs(f) and f.startswith(cwd) else f
                if fnmatch.fnmatch(f, val) or fnmatch.fnmatch(rel, val) or fnmatch.fnmatch(os.path.basename(f), val):
                    ok = True
                    break
        elif typ == "command":
            hay = (command + "\n" + prompt).lower()
            ok = re.search(r"(?<![\w-])" + re.escape(val.lower()) + r"(?![\w-])", hay) is not None
        elif typ == "keyword":
            ok = re.search(r"(?<![\w-])" + re.escape(val.lower()) + r"(?![\w-])", low) is not None
        if ok:
            r = TRIG_ORDER.get(typ, 9)
            best = r if best is None else min(best, r)
    return best


def _assemble(intro, cands, budget, max_leaves):
    """Fixed-budget text for candidate leaves in order: full body if it fits, else a card line, else skipped."""
    used = est_tokens(intro) + 1
    parts, pushed = [], []
    seen_ids, seen_bodies = set(), set()
    for l in cands:
        if len(pushed) >= max_leaves:
            break
        h = hashlib.sha256(l["body"].encode("utf-8", "replace")).hexdigest()
        if l["id"] in seen_ids or h in seen_bodies:
            continue
        head = "[ctx:%s] %s" % (l["id"], " ".join(str(l.get("card", "")).split()))
        full = head + "\n" + l["body"].strip()
        stub = head + " (body not pushed; open it with ctx)"
        for text in (full, stub):
            cost = est_tokens(text) + 1
            if used + cost <= budget:
                parts.append(text)
                used += cost
                seen_ids.add(l["id"])
                seen_bodies.add(h)
                pushed.append(dict(l, _pushed="body" if text is full else "card"))
                break
    if not parts:
        return "", []
    return intro + "\n" + "\n".join(parts) + "\n", pushed


def select(leaves, scorer, prompt, cwd="", files=(), command="", budget=DEFAULT_BUDGET, min_terms=MIN_TERMS, max_leaves=8,
           min_score=None, n_leaves=None, intro=INTRO):
    """Return (text, [pushed leaf dicts]). Pure function of its inputs. leaves: the leaves to test triggers on
    (all readable leaves, or just those that declare triggers); n_leaves: how many readable leaves there are
    (sets the score floor; default len(leaves)); scorer: anything with rank(...) or None for triggers only."""
    if min_score is None:
        min_score = min_score_for(len(leaves) if n_leaves is None else n_leaves)
    trig = []
    for l in leaves:
        r = trigger_hits(l, prompt, cwd, list(files), command)
        if r is not None:
            trig.append((r, l["id"], l))
    trig.sort(key=lambda x: (x[0], x[1]))
    cands = (l for _r, _i, l in trig)
    if scorer is not None:
        cands = itertools.chain(cands, (l for l, _s, _m in scorer.rank(prompt, min_terms=min_terms, min_score=min_score, drop=BOILERPLATE)))
    return _assemble(intro, cands, budget, max_leaves)


def default_paths(profile):
    if not isinstance(profile, str) or not PROFILE_RE.fullmatch(profile):
        raise ValueError("bad profile name")
    d = os.path.join(ROOT, "data", profile)
    return os.path.join(d, "leaves.jsonl"), os.path.join(d, "grants.json")


COMPILED_NAME = "compiled.sqlite"


def _paths(leaves_path, approved_path):
    ap = approved_path or os.path.join(os.path.dirname(os.path.abspath(leaves_path)), "approved.json")
    return ap, os.path.join(os.path.dirname(os.path.abspath(leaves_path)), COMPILED_NAME)


def open_compiled(leaves_path, grants, approved_path=None):
    """The compiled index if it is present and current for these inputs, else None (slow path)."""
    ap, cp = _paths(leaves_path, approved_path)
    return Compiled.open(cp, leaves_path, ap, access.parse_grants(list(grants)))


def run(payload, leaves_path, grants, budget=DEFAULT_BUDGET, approved_path=None):
    """Prompt-time push."""
    if not isinstance(payload, dict):
        return ""
    prompt = payload.get("prompt") or payload.get("user_prompt") or ""
    if not isinstance(prompt, str) or not prompt.strip():
        return ""
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
    files = payload.get("files") or payload.get("recent_files") or []
    files = [f for f in files if isinstance(f, str)] if isinstance(files, list) else []
    command = payload.get("command") if isinstance(payload.get("command"), str) else ""
    comp = open_compiled(leaves_path, grants, approved_path)
    if comp is not None:
        try:
            if comp.n == 0:
                return ""
            return select(comp.triggered(), comp, prompt, cwd, files, command, budget, n_leaves=comp.n)[0]
        finally:
            comp.close()
    leaves = load_leaves(leaves_path, grants, approved_path)
    if not leaves:
        return ""
    text, _ = select(leaves, Scorer(leaves), prompt, cwd, files, command, budget)
    return text


def read_resident_ids(path):
    """Ids from a resident.txt (one per line, # comments), in file order, no duplicates."""
    try:
        with open(path, encoding="utf-8") as fh:
            ids = [l.strip() for l in fh if l.strip() and not l.startswith("#")]
    except OSError:
        return []
    return list(dict.fromkeys(ids))


def session_start(leaves_path, grants, resident_path, budget=RESIDENT_BUDGET, approved_path=None):
    """Role-bound resident set: no task text needed. Same bytes every time for the same files (file order),
    so it caches. Only leaves that are approved, confirmed and readable are shown; others are skipped silently."""
    ids = read_resident_ids(resident_path)
    if not ids:
        return ""
    comp = open_compiled(leaves_path, grants, approved_path)
    if comp is not None:
        try:
            found = [comp.get(i) for i in ids]
        finally:
            comp.close()
    else:
        by_id = {l["id"]: l for l in load_leaves(leaves_path, grants, approved_path)}
        found = [by_id.get(i) for i in ids]
    return _assemble(INTRO_RESIDENT, [l for l in found if l is not None], budget, len(ids))[0]


TOOL_FILE_KEYS = ("file_path", "path", "notebook_path")


def tool_time(payload, leaves_path, grants, budget=DEFAULT_BUDGET, approved_path=None, seen=()):
    """Leaves whose file_glob or command trigger matches the tool call in `payload` (tool_input.file_path /
    path / notebook_path / command). Keyword triggers and scoring need task text and are not used here.
    `seen`: ids already pushed this session, skipped. Returns (text, [pushed ids])."""
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input"), dict):
        return "", []
    ti = payload["tool_input"]
    files = [ti[k] for k in TOOL_FILE_KEYS if isinstance(ti.get(k), str) and ti[k]]
    command = ti["command"] if isinstance(ti.get("command"), str) else ""
    if not files and not command:
        return "", []
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
    comp = open_compiled(leaves_path, grants, approved_path)
    if comp is not None:
        try:
            cands = comp.triggered()
        finally:
            comp.close()
    else:
        cands = [l for l in load_leaves(leaves_path, grants, approved_path) if l.get("triggers")]
    cands = [l for l in cands if l["id"] not in set(seen)
             and any(t.get("type") in ("file_glob", "command") for t in l["triggers"])]
    # a keyword-only trigger never fires at tool time: select() is given no prompt, so it cannot match
    text, pushed = select(cands, None, "", cwd, files, command, budget, intro=INTRO_TOOL)
    return text, [p["id"] for p in pushed]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", help="profile under data/ (letters, digits, dashes); not read from the environment")
    ap.add_argument("--leaves")
    ap.add_argument("--grants", help="grants.json, default beside the leaves file")
    ap.add_argument("--approved", help="approved.json, default beside the leaves file")
    ap.add_argument("--budget", type=int, default=None, help="tokens; default %d (%d for --session-start)" % (DEFAULT_BUDGET, RESIDENT_BUDGET))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--session-start", action="store_true", help="print the role's resident set; needs no task text")
    g.add_argument("--tool-time", action="store_true", help="print leaves whose trigger matches this tool call")
    ap.add_argument("--role", help="resident.<role>.txt beside the leaves file instead of resident.txt (letters, digits, dashes)")
    ap.add_argument("--resident", help="resident list file, default resident.txt beside the leaves file")
    ap.add_argument("--seen-file", help="--tool-time: file of ids already pushed this session; read, and appended to")
    a = ap.parse_args(argv)
    try:
        if a.leaves:
            lp = a.leaves
            gp = a.grants or os.path.join(os.path.dirname(os.path.abspath(lp)), "grants.json")
        else:
            lp, gp = default_paths(a.profile)
            gp = a.grants or gp
        grants = load_grants(gp)
        raw = sys.stdin.read(MAX_STDIN + 1)
        if len(raw) > MAX_STDIN:
            return 0
        if a.session_start:
            if a.role is not None and not PROFILE_RE.fullmatch(a.role):
                return 0
            rp = a.resident or os.path.join(os.path.dirname(os.path.abspath(lp)), "resident.%s.txt" % a.role if a.role else "resident.txt")
            out = session_start(lp, grants, rp, a.budget or RESIDENT_BUDGET, a.approved)
        elif a.tool_time:
            payload = json.loads(raw)
            seen = []
            if a.seen_file:
                try:
                    with open(a.seen_file, encoding="utf-8") as fh:
                        seen = [l.strip() for l in fh if l.strip()]
                except OSError:
                    seen = []
            text, ids = tool_time(payload, lp, grants, a.budget or DEFAULT_BUDGET, a.approved, seen)
            if a.seen_file and ids:
                with open(a.seen_file, "a", encoding="utf-8") as fh:
                    fh.write("".join(i + "\n" for i in ids))
            name = payload.get("hook_event_name") if isinstance(payload, dict) else None
            out = json.dumps({"hookSpecificOutput": {"hookEventName": name if name in ("PreToolUse", "PostToolUse") else "PostToolUse",
                                                      "additionalContext": text}}) + "\n" if text else ""
        else:
            out = run(json.loads(raw), lp, grants, a.budget or DEFAULT_BUDGET, a.approved)
    except Exception:  # a hook must never break the prompt, and never prints a traceback
        return 0
    if out:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
