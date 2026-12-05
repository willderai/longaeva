"""Leaf store: loads leaves.jsonl into SQLite. Only confirmed, well-formed leaves are kept.
When an approval ledger is given (ctree.approvals), a leaf is also kept only if its current
content hash is in the ledger. The access filter runs before the highest version is chosen,
so a leaf the caller may not read never shadows one it may."""
import json
import re
import sqlite3

from . import approvals
from .tokens import est_tokens

ID_RE = re.compile(r"[a-z0-9._-]+")
SCOPE_RE = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*")
VERSION_MAX = 2 ** 31
KINDS = ("rule", "memory", "skill", "tool", "doc", "prompt", "agent", "command")


def _clean(rec):
    """Return a servable row dict, or None. Anything not confirmed is dropped here."""
    if not isinstance(rec, dict) or rec.get("status") != "confirmed":
        return None
    lid, kind, scope = rec.get("id"), rec.get("kind"), rec.get("scope")
    card, body, path = rec.get("card"), rec.get("body"), rec.get("path")
    if not (isinstance(lid, str) and ID_RE.fullmatch(lid)):
        return None
    if kind not in KINDS:
        return None
    if not (isinstance(scope, str) and SCOPE_RE.fullmatch(scope)):
        return None
    if not (isinstance(card, str) and isinstance(body, str)):
        return None
    try:
        card.encode("utf-8"), body.encode("utf-8")   # a lone surrogate cannot be stored or sent
    except UnicodeEncodeError:
        return None
    if not (isinstance(path, list) and path and all(isinstance(p, str) and p for p in path)):
        return None
    version = rec.get("version")
    version = version if isinstance(version, int) and not isinstance(version, bool) else 0
    version = max(-VERSION_MAX, min(VERSION_MAX, version))  # a huge number must not abort the load
    trig = approvals.normalize_triggers(rec.get("triggers"))
    # source and title are lookup aids for the exact-name map only; they are not served as text
    src, title = rec.get("source"), rec.get("title")
    return {"id": lid, "kind": kind, "scope": scope, "path": path, "card": card,
            "body": body, "version": version, "triggers": trig,
            "source": src if isinstance(src, str) else "", "title": title if isinstance(title, str) else ""}


class Store:
    def __init__(self, db_path=":memory:"):
        self.db = sqlite3.connect(db_path)
        self.db.execute("DROP TABLE IF EXISTS leaves")
        self.db.execute(
            "CREATE TABLE leaves (id TEXT NOT NULL, kind TEXT NOT NULL, scope TEXT NOT NULL,"
            " path TEXT NOT NULL, card TEXT NOT NULL, body TEXT NOT NULL, version INTEGER NOT NULL,"
            " triggers TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',"
            " PRIMARY KEY (id, scope))")

    def load_records(self, records, approved=None):
        """approved: None = no ledger check (in-memory use and tests); a dict id -> sha256 = ledger."""
        best = {}
        for rec in records:
            row = _clean(rec)
            if row is None:
                continue
            if approved is not None and not approvals.is_approved(approved, row):
                continue
            key = (row["id"], row["scope"])
            if key not in best or row["version"] >= best[key]["version"]:
                best[key] = row
        with self.db:
            self.db.execute("DELETE FROM leaves")
            self.db.executemany(
                "INSERT INTO leaves VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(r["id"], r["kind"], r["scope"], json.dumps(r["path"]), r["card"], r["body"],
                  r["version"], json.dumps(r["triggers"]), r["source"], r["title"]) for r in best.values()])
        return len(best)

    def load_jsonl(self, path, approved=None):
        def gen():
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        yield json.loads(line)
                    except (ValueError, RecursionError):
                        continue
        return self.load_records(gen(), approved)

    def readable(self, grants):
        """All leaves the grants allow, ordered by id. The access check is applied here,
        in Python, so nothing unreadable is handed to search, the root card or the server.
        Among readable copies of one id the highest version wins (then the later scope)."""
        from .access import is_readable
        best = {}
        for lid, kind, scope, path, card, body, version, trig, src, title in self.db.execute(
                "SELECT id,kind,scope,path,card,body,version,triggers,source,title FROM leaves ORDER BY id, scope"):
            if not is_readable(scope, grants):
                continue
            if lid in best and best[lid]["version"] > version:
                continue
            best[lid] = {"id": lid, "kind": kind, "scope": scope, "path": json.loads(path),
                         "card": card, "body": body, "version": version, "triggers": json.loads(trig),
                         "source": src, "title": title, "tokens_card": est_tokens(card), "tokens_body": est_tokens(body)}
        return [best[k] for k in sorted(best)]
