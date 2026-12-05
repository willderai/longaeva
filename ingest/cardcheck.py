#!/usr/bin/env python3
"""python3 -m ingest.cardcheck <profile>

Reads data/<profile>/leaves.jsonl (any status; it never writes). Prints:
  1. the sections with no author-written card (a `Use when:` line, a skill/tool description or a memory
     index line is an author card; a bare heading or heading + first sentence is not);
  2. a score for every card: search the profile for the card's own words and see where its section ranks.
     The index holds each section's body with its heading line and the card text taken out, so a card cannot
     find its section just by being copied into it. Rank 1 is a pass.
No model, no network. Numbers and ids only; no body text is printed.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from ctree.search import Index, tokens  # noqa: E402

MIN_CONTENT_WORDS = 5
TOP_K = 8


def strip_for_index(lf):
    """Body without its first heading line and without any line carrying the card text."""
    card = " ".join(lf["card"].split()).rstrip("…").strip().lower()
    lines = lf["body"].splitlines()
    if lines and re.match(r"^\s*#{1,6}\s", lines[0]):
        lines = lines[1:]
    keep = [l for l in lines if not (card and card in " ".join(l.lower().split()))]
    return "\n".join(keep)


def check(leaves):
    """Return dict(total, author, no_author=[(id, card_source)], scores=[(id, rank or None, n_words)], ...)."""
    pool = [dict(id=l["id"], kind=l.get("kind", "doc"), card="", body=strip_for_index(l)) for l in leaves]
    ix = Index(pool)
    scores = []
    for l in leaves:
        q = l["card"].rstrip("…")
        words = len(set(tokens(q)))
        ranked = [x[0]["id"] for x in ix.rank(q)]
        rank = ranked.index(l["id"]) + 1 if l["id"] in ranked else None
        scores.append((l["id"], rank, words))
    no_author = [(l["id"], l.get("card_source", "author")) for l in leaves if l.get("card_source", "author") != "author"]
    n = len(scores)
    first = sum(1 for _i, r, _w in scores if r == 1)
    top = sum(1 for _i, r, _w in scores if r is not None and r <= TOP_K)
    return dict(total=n, author=n - len(no_author), no_author=no_author, scores=scores, first=first, top=top,
                short=[i for i, _r, w in scores if w < MIN_CONTENT_WORDS])


def report(res, out):
    n = res["total"] or 1
    out.write("sections: %d; with an author card: %d; without: %d\n" % (res["total"], res["author"], len(res["no_author"])))
    for lid, src in res["no_author"]:
        out.write("no author card: %s (%s)\n" % (lid, src))
    out.write("card finds its own section first: %d of %d (%.0f%%); in the top %d: %d (%.0f%%)\n" % (
        res["first"], res["total"], 100.0 * res["first"] / n, TOP_K, res["top"], 100.0 * res["top"] / n))
    for lid, rank, words in res["scores"]:
        if rank != 1:
            out.write("card does not rank first: %s rank %s (%d content words)\n" % (lid, rank if rank else "none", words))
    for lid in res["short"]:
        out.write("card has fewer than %d content words: %s\n" % (MIN_CONTENT_WORDS, lid))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", argv[0]):
        raise SystemExit("usage: python3 -m ingest.cardcheck <profile>")
    leaves = []
    with open(os.path.join(ROOT, "data", argv[0], "leaves.jsonl"), encoding="utf-8") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("card"), str) and isinstance(d.get("body"), str):
                leaves.append(d)
    report(check(leaves), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
