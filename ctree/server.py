"""Stdio MCP server (JSON-RPC 2.0, newline-delimited). Read-only. One tool: ctx.

Run from the repo root:
  python3 -m ctree.server --leaves data/crew-alpha/leaves.jsonl --grants data/crew-alpha/grants.json
Logs nothing. Grants are read once at start.
"""
import argparse
import json
import os
import sys

from . import rootcard
from .access import load_grants
from .approvals import load_ledger
from .names import NameMap
from .search import Index, tokens
from .store import ID_RE, KINDS, Store
from .use import UseLog, UseStats

NOT_FOUND = "not found"
NO_RESULTS = "no results"
MAX_FIND, MAX_OPEN, MAX_QUERY = 8, 5, 200
MAX_LINE = 1000000          # chars per input line; a longer line is refused unread
BODY_BUDGET = 1200          # tokens: the most body text one find reply may add
WIN_RATIO = 1.5             # top score must be at least this many times the second to count as a clear winner
SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")

TOOL = {
    "name": "ctx",
    "description": "Look up context. find: search cards (adds the top body when clearly best). open: read bodies by id, file name or title.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["find", "open"]},
            "query": {"type": "string"},
            "kind": {"type": "string", "enum": list(KINDS)},
            "limit": {"type": "integer", "maximum": MAX_FIND},
            "bodies": {"type": "boolean"},
            "ids": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_OPEN},
        },
        "required": ["action"],
    },
}


def clear_winner(ranked, n_query_terms):
    """ranked: [(leaf, score, matched_terms)], best first. The top leaf if its score is at least WIN_RATIO times the
    second's and it matches at least two query terms (one if the query has one); else None."""
    if not ranked:
        return None
    top, s1, m1 = ranked[0]
    if len(ranked) > 1 and s1 < WIN_RATIO * ranked[1][1]:
        return None
    return top if m1 >= min(2, n_query_terms) else None


class Ctx:
    def __init__(self, leaves, resident=(), resident_budget=None, use=None, uselog=None):
        # leaves must already be filtered by the access check (Store.readable).
        # resident is accepted for old callers and ignored: resident text comes from the hook.
        # use: a UseStats built from the same readable leaves (None = no use prior, no odds: today's output).
        # uselog: a UseLog that records ids shown and opened (None = no logging). Neither changes access.
        self.use, self.uselog = use, uselog
        self.by_id = {lf["id"]: lf for lf in leaves}
        self.index = Index(leaves)
        self.names = NameMap(leaves)
        self.root = rootcard.build(leaves)

    def _winner(self, q, ranked, exact):
        """The leaf whose body find may add, or None. An exact match of one leaf always wins; else clear_winner()."""
        if len(exact) == 1:
            return self.by_id[exact[0]]
        if exact:
            return None
        return clear_winner(ranked, len(set(tokens(q))))

    def find(self, args):
        q = args.get("query")
        if not isinstance(q, str):
            return "error: query required", True
        kind = args.get("kind")
        if kind is not None and kind not in KINDS:
            return "error: bad kind", True
        limit = args.get("limit", MAX_FIND)
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = MAX_FIND
        limit = max(1, min(limit, MAX_FIND))
        q = q[:MAX_QUERY]
        exact = [i for i in self.names.lookup(q) if kind is None or self.by_id[i]["kind"] == kind]
        ranked = self.index.rank(q, kind, use=self.use)
        hits = [self.by_id[i] for i in exact]
        hits += [lf for lf, _s, _m in ranked if lf["id"] not in set(exact)]
        hits = hits[:limit]
        if not hits:
            return NO_RESULTS, False
        text = "\n".join(self._line(h) for h in hits)
        if self.uselog is not None:
            self.uselog.write("find", hits, q)
        if args.get("bodies") is not False:
            win = self._winner(q, ranked, exact)
            if win is not None and win["id"] == hits[0]["id"]:
                if win["tokens_body"] <= BODY_BUDGET:
                    text += "\n\nBody included: %s (%dt, %s)\n%s" % (
                        win["id"], win["tokens_body"], "exact name" if exact else "clearly the best match", win["body"])
                else:
                    text += "\n\nNo body included: %s is %dt, over the %dt limit; open it." % (
                        win["id"], win["tokens_body"], BODY_BUDGET)
        return text, False

    def _line(self, h):
        line = "%s | %s | %s | %dt" % (h["id"], h["kind"], h["card"], h["tokens_body"])
        odds = self.use.odds(h) if self.use is not None else None
        if odds is not None:
            line += " | opened %d of %d" % odds
        return line

    def open(self, args):
        ids = args.get("ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            return "error: ids required", True
        if len(ids) > MAX_OPEN:
            return "error: too many ids (max %d)" % MAX_OPEN, True
        parts, opened = [], []
        for i in ids:
            lf = self.by_id.get(i) if ID_RE.fullmatch(i) else None
            if lf is None:
                got = self.names.lookup(i)
                if len(got) == 1:
                    lf = self.by_id[got[0]]
                elif got:
                    parts.append("ambiguous: %d matches, open one by id: %s" % (len(got), " ".join(got[:MAX_FIND])))
                    continue
            parts.append(NOT_FOUND if lf is None else "## %s\n%s" % (lf["id"], lf["body"]))
            if lf is not None:
                opened.append(lf)
        if self.uselog is not None:
            self.uselog.write("open", opened)
        return "\n\n".join(parts), False

    def call(self, params):
        if not isinstance(params, dict) or params.get("name") != "ctx":
            return None
        args = params.get("arguments")
        args = args if isinstance(args, dict) else {}
        action = args.get("action")
        if action == "find":
            text, err = self.find(args)
        elif action == "open":
            text, err = self.open(args)
        else:
            text, err = "error: action must be find or open", True
        return {"content": [{"type": "text", "text": text}], "isError": err}


def handle(ctx, msg):
    """Return a response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    mid, method = msg.get("id"), msg["method"]
    if "id" not in msg:
        return None

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if method == "initialize":
        p = msg.get("params")
        want = p.get("protocolVersion") if isinstance(p, dict) else None
        return ok({"protocolVersion": want if want in SUPPORTED else SUPPORTED[0],
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "ctree", "version": "0.1.0"},
                   "instructions": ctx.root})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [TOOL]})
    if method == "tools/call":
        res = ctx.call(msg.get("params"))
        return ok(res) if res is not None else err(-32602, "unknown tool")
    return err(-32601, "method not found")


def _error(mid, code, text):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}


def _write(fout, resp):
    """Write one response line. Never raises on odd text: falls back to ASCII escapes, then to a
    plain error with no id and no detail."""
    try:
        text = json.dumps(resp, separators=(",", ":"), ensure_ascii=False)
        text.encode("utf-8")
    except (UnicodeEncodeError, RecursionError, ValueError, TypeError):
        try:
            text = json.dumps(resp, separators=(",", ":"))
        except (RecursionError, ValueError, TypeError):
            text = json.dumps(_error(None, -32603, "internal error"), separators=(",", ":"))
    fout.write(text + "\n")
    fout.flush()


def _lines(fin):
    """Yield lines of at most MAX_LINE chars; a longer line is consumed and yielded as None."""
    while True:
        line = fin.readline(MAX_LINE + 1)
        if not line:
            return
        if len(line) > MAX_LINE and not line.endswith("\n"):
            while True:
                rest = fin.readline(65536)
                if not rest or rest.endswith("\n"):
                    break
            yield None
        else:
            yield line


def serve(ctx, fin, fout):
    for line in _lines(fin):
        if line is None:
            _write(fout, _error(None, -32600, "request too large"))
            continue
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            _write(fout, _error(None, -32700, "parse error"))
            continue
        try:
            resp = handle(ctx, msg)
        except Exception:  # no traceback, no leaf text, keep serving
            mid = msg.get("id") if isinstance(msg, dict) else None
            resp = _error(mid if isinstance(mid, (str, int)) and not isinstance(mid, bool) else None,
                          -32603, "internal error")
        if resp is not None:
            _write(fout, resp)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ctree.server")
    ap.add_argument("--leaves", required=True)
    ap.add_argument("--grants", required=True)
    ap.add_argument("--no-use-prior", action="store_true", help="turn off the use prior and the odds on find lines (results are then exactly the no-use results)")
    ap.add_argument("--no-use-log", action="store_true", help="do not append to the use log")
    ap.add_argument("--use-log", help="use log path; default use.jsonl beside the leaves file")
    ap.add_argument("--approved", help="approval ledger; default approved.json beside the leaves file")
    a = ap.parse_args(argv)
    grants = load_grants(a.grants)
    store = Store()
    ledger = load_ledger(a.approved or os.path.join(os.path.dirname(os.path.abspath(a.leaves)), "approved.json"))
    store.load_jsonl(a.leaves, ledger)   # only leaves whose current text a person approved
    leaves = store.readable(grants)
    log_path = a.use_log or os.path.join(os.path.dirname(os.path.abspath(a.leaves)), "use.jsonl")
    use = None if a.no_use_prior else UseStats.load(log_path, leaves)   # read once at start, readable leaves only
    ctx = Ctx(leaves, use=use, uselog=None if a.no_use_log else UseLog(log_path))
    store.db.close()
    serve(ctx, sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
