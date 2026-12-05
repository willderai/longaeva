"""Read side of the compiled index: data/<profile>/compiled.sqlite, written at approve time
(ctree/approve/compile.py). The hook opens it read-only and scores a query by reading only the
posting lists of the query's words, so its time does not grow with the number of leaves.

The file holds only leaves that were approved, confirmed and readable under the profile's grants when
it was compiled, plus a fingerprint of the inputs. open() returns None when the file is missing, from
another format, or stale (leaves file, ledger or grants changed since): the caller then falls back to
the slow path, which re-checks everything. SQLite only, never pickle: a writable pickle is code execution.
Scores are the same BM25 as ctree.search.Index, term by term in the same order.
"""
import json
import math
import os
import sqlite3

from .search import B, BM25_K1, tokens
from .tokens import est_tokens

FORMAT = 1


def stat_key(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def fingerprint(leaves_path, approved_path, grants):
    return {"format": FORMAT, "leaves": stat_key(leaves_path), "approved": stat_key(approved_path),
            "grants": list(grants)}


class Compiled:
    def __init__(self, db):
        self.db = db
        self.n = int(self._meta("n"))
        self.avg = json.loads(self._meta("avg"))

    def _meta(self, k):
        return self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()[0]

    @classmethod
    def open(cls, path, leaves_path, approved_path, grants):
        if not os.path.isfile(path):
            return None
        try:
            db = sqlite3.connect("file:%s?mode=ro" % path.replace("?", "%3f").replace("#", "%23"), uri=True)
            row = db.execute("SELECT v FROM meta WHERE k='fingerprint'").fetchone()
            if row is None or json.loads(row[0]) != fingerprint(leaves_path, approved_path, grants):
                db.close()
                return None
            return cls(db)
        except (sqlite3.Error, ValueError, TypeError, OSError):
            return None

    def close(self):
        self.db.close()

    def _leaf(self, row):
        i, lid, kind, scope, path, card, body, version, trig, src, title = row
        return {"id": lid, "kind": kind, "scope": scope, "path": json.loads(path), "card": card, "body": body,
                "version": version, "triggers": json.loads(trig), "source": src, "title": title,
                "tokens_card": est_tokens(card), "tokens_body": est_tokens(body)}

    _COLS = "i,id,kind,scope,path,card,body,version,triggers,source,title"

    def get(self, lid):
        r = self.db.execute("SELECT %s FROM leaves WHERE id=?" % self._COLS, (lid,)).fetchone()
        return self._leaf(r) if r else None

    def triggered(self):
        """Every leaf that declares a trigger (a small set), in id order."""
        rows = self.db.execute("SELECT %s FROM leaves WHERE i IN (SELECT i FROM trig) ORDER BY id" % self._COLS)
        return [self._leaf(r) for r in rows]

    def rank(self, query, kind=None, min_terms=1, min_score=0.0, drop=frozenset()):
        """Generator of (leaf, score, matched_terms), best first, ties by id; leaf rows are read one at a time."""
        q = sorted(set(t for t in tokens(query) if t not in drop))
        if not q or self.n == 0:
            return
        score, matched = {}, {}
        for t in q:
            row = self.db.execute("SELECT tid, df FROM terms WHERE term=?", (t,)).fetchone()
            if row is None:
                continue
            tid, d = row
            idf = math.log(1 + (self.n - d + 0.5) / (d + 0.5))
            for i, f, ln in self.db.execute("SELECT i, tf, len FROM post WHERE tid=?", (tid,)):
                score[i] = score.get(i, 0.0) + idf * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - B + B * ln / self.avg))
                matched[i] = matched.get(i, 0) + 1
        scored = []
        for i, s in score.items():
            if s > 0 and matched[i] >= min_terms and s >= min_score:
                scored.append((-round(s, 9), i, matched[i]))
        scored.sort(key=lambda x: (x[0], x[1]))   # i follows id order, so ties break by id as in Index.rank
        for ns, i, m in scored:
            r = self.db.execute("SELECT %s FROM leaves WHERE i=?" % self._COLS, (i,)).fetchone()
            lf = self._leaf(r)
            if kind is not None and lf["kind"] != kind:
                continue
            yield lf, -ns, m
