"""Compile the search index at approve time (see ctree/compiled.py for the read side).

  python3 -m ctree.approve.compile <profile>

Loads leaves with the same code the server uses (approved, confirmed, readable under the profile's
grants.json), builds the same BM25 statistics, and writes data/<profile>/compiled.sqlite atomically.
A profile with no grants file compiles an empty index.
"""
import json
import os
import sqlite3
import sys

from .. import access, approvals
from ..compiled import FORMAT, fingerprint
from ..search import Index
from ..store import Store


def compile_files(leaves_path, approved_path, grants_path, out_path):
    grants = access.load_grants(grants_path)
    st = Store()
    st.load_jsonl(leaves_path, approvals.load_ledger(approved_path))
    leaves = st.readable(grants)
    st.db.close()
    ix = Index(leaves)
    tmp = out_path + ".tmp"
    for p in (tmp, tmp + "-journal"):
        if os.path.exists(p):
            os.remove(p)
    db = sqlite3.connect(tmp)
    db.executescript("""
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE leaves (i INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, scope TEXT NOT NULL,
            path TEXT NOT NULL, card TEXT NOT NULL, body TEXT NOT NULL, version INTEGER NOT NULL,
            triggers TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL);
        CREATE TABLE trig (i INTEGER PRIMARY KEY);
        CREATE TABLE terms (term TEXT PRIMARY KEY, tid INTEGER NOT NULL, df INTEGER NOT NULL) WITHOUT ROWID;
        CREATE TABLE post (tid INTEGER NOT NULL, i INTEGER NOT NULL, tf INTEGER NOT NULL, len INTEGER NOT NULL,
            PRIMARY KEY (tid, i)) WITHOUT ROWID;
    """)
    tids = {t: n for n, t in enumerate(sorted(ix.df), 1)}
    with db:
        for i, lf in enumerate(leaves):
            db.execute("INSERT INTO leaves VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (i, lf["id"], lf["kind"], lf["scope"], json.dumps(lf["path"]), lf["card"], lf["body"],
                        lf["version"], json.dumps(lf["triggers"]), lf.get("source", ""), lf.get("title", "")))
            if lf["triggers"]:
                db.execute("INSERT INTO trig VALUES (?)", (i,))
        db.executemany("INSERT INTO terms VALUES (?,?,?)", [(t, tids[t], d) for t, d in ix.df.items()])
        db.executemany("INSERT INTO post VALUES (?,?,?,?)",
                       [(tids[t], i, f, ix.len[i]) for i in range(len(leaves)) for t, f in ix.tf[i].items()])
        db.executemany("INSERT INTO meta VALUES (?,?)", [
            ("n", str(len(leaves))), ("avg", json.dumps(ix.avg)), ("format", str(FORMAT)),
            ("fingerprint", json.dumps(fingerprint(leaves_path, approved_path, grants)))])
    db.close()
    os.replace(tmp, out_path)
    return len(leaves)


def compile_profile(ddir):
    return compile_files(os.path.join(ddir, "leaves.jsonl"), os.path.join(ddir, "approved.json"),
                         os.path.join(ddir, "grants.json"), os.path.join(ddir, "compiled.sqlite"))


def main(argv=None):
    from . import PROFILE_RE, ROOT
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not PROFILE_RE.fullmatch(argv[0]):
        raise SystemExit("usage: python3 -m ctree.approve.compile <profile>")
    n = compile_profile(os.path.join(ROOT, "data", argv[0]))
    print("compiled %d leaf(s) -> data/%s/compiled.sqlite" % (n, argv[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
