"""BM25 keyword search over card + body of an already-readable leaf list.

This is the one scorer: the ctx server (find), and the push hook use it.
"""
import math
import re

BM25_K1, B = 1.5, 0.75
_TOK = re.compile(r"[a-z0-9]+")
STOP = frozenset("""a an and are as at be but by can do for from has have how i if in into is it its me my no not of on
or our so that the this to up us was we what when where which who will with you your about all any also been just more
new now one only other out over per some than then them there these they those use used using via were would should
could""".split())


def tokens(text):
    """Lowercase word tokens; stop words and pure numbers are dropped (they carry no topic)."""
    return [t for t in _TOK.findall(text.lower()) if len(t) > 1 and t not in STOP and not t.isdigit()]


class Index:
    def __init__(self, leaves):
        self.leaves = list(leaves)
        self.tf, self.len, df = [], [], {}
        for lf in self.leaves:
            toks = tokens(lf["card"] + " " + lf["card"] + " " + lf["body"])  # card weighted x2
            counts = {}
            for t in toks:
                counts[t] = counts.get(t, 0) + 1
            self.tf.append(counts)
            self.len.append(len(toks))
            for t in counts:
                df[t] = df.get(t, 0) + 1
        self.df = df
        self.avg = (sum(self.len) / len(self.len)) if self.len else 0.0

    def rank(self, query, kind=None, min_terms=1, min_score=0.0, drop=frozenset(), use=None):
        """All matching leaves as (leaf, score, matched_terms), best first, ties by id.
        `drop` is a set of extra words ignored in the query (for example boilerplate header words).
        `use` is an optional ctree.use.UseStats: it multiplies a score that is already above zero by a small capped
        factor, so it can reorder near ties and cannot lift an item with no word match. None gives today's ranking."""
        q = sorted(set(t for t in tokens(query) if t not in drop))
        n = len(self.leaves)
        if not q or n == 0:
            return []
        scored = []
        for i, lf in enumerate(self.leaves):
            if kind is not None and lf["kind"] != kind:
                continue
            s, m = 0.0, 0
            for t in q:
                f = self.tf[i].get(t)
                if not f:
                    continue
                m += 1
                d = self.df[t]
                idf = math.log(1 + (n - d + 0.5) / (d + 0.5))
                s += idf * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - B + B * self.len[i] / self.avg))
            if s > 0 and m >= min_terms and s >= min_score:
                if use is not None:
                    s *= use.factor(lf)
                scored.append((-round(s, 9), lf["id"], lf, m))
        scored.sort(key=lambda x: (x[0], x[1]))
        return [(x[2], -x[0], x[3]) for x in scored]

    def find(self, query, kind=None, limit=8):
        return [lf for lf, _s, _m in self.rank(query, kind)[:limit]]
