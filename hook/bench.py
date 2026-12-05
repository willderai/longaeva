#!/usr/bin/env python3
"""Hook timing at 1x, 10x and 100x library size, on synthetic leaves (no real text).

  python3 hook/bench.py [--sizes 1 10 100] [--runs 7]

1x is 212 leaves of about 1.6 KB (the size of the smallest crew profile). For each size it builds a
temporary profile, compiles the index (ctree/approve/compile.py), then times `python3 -I hook/push.py`
end to end (process start, load, rank, print) with one 8-word prompt, median of --runs, on the
compiled path and on the slow path (compiled file moved away). Prints a Markdown table. Standard library only.
"""
import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from ctree import approvals  # noqa: E402
from ctree.approve import compile as cc  # noqa: E402

BASE_LEAVES = 212
WORDS_PER_BODY = 230


def vocab(rng, n=6000):
    syl = ["ba", "ko", "ri", "tu", "sen", "mar", "lo", "vi", "dan", "pel", "qui", "zor", "fan", "gel", "hun", "jis"]
    seen, out = set(), []
    while len(out) < n:
        w = "".join(rng.choice(syl) for _ in range(rng.randint(2, 4)))
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out


def make_library(n_leaves, seed=0):
    rng = random.Random(seed)
    words = vocab(rng)
    cum, tot = [], 0.0
    for r in range(1, len(words) + 1):
        tot += 1.0 / r
        cum.append(tot)
    leaves, bodies = [], []
    for i in range(n_leaves):
        ws = rng.choices(words, cum_weights=cum, k=WORDS_PER_BODY)
        body = " ".join(ws)
        bodies.append(ws)
        leaves.append({"id": "bench.leaf-%06d" % i, "kind": "doc", "scope": "org.bench", "path": ["bench", "s%d" % (i % 40)],
                       "card": " ".join(ws[:6]), "body": body, "source": "bench.md:1-9", "status": "confirmed", "version": 1,
                       "triggers": [{"type": "command", "value": "bench-cmd-%d" % i}] if i % 33 == 0 else []})
    rank = {w: r for r, w in enumerate(words)}
    q = list(dict.fromkeys(w for w in bodies[n_leaves // 2] if rank[w] > 300))[:8]   # rarer words of one leaf
    return leaves, " ".join(q)


def time_hook(argv, payload, runs):
    ts = []
    for _ in range(runs):
        t = time.perf_counter()
        r = subprocess.run(argv, input=payload, capture_output=True, text=True)
        ts.append((time.perf_counter() - t) * 1000)
        if r.returncode != 0 or r.stderr:
            raise SystemExit("hook failed")
    return statistics.median(ts), r.stdout


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", type=int, nargs="+", default=[1, 10, 100])
    ap.add_argument("--runs", type=int, default=7)
    ap.add_argument("--out", help="also write the table to this file (the replay report includes data/replay/hook-bench.md)")
    a = ap.parse_args(argv)
    rows = []
    for x in a.sizes:
        d = tempfile.mkdtemp(prefix="ctree-bench-")
        leaves, query = make_library(BASE_LEAVES * x)
        lp = os.path.join(d, "leaves.jsonl")
        with open(lp, "w") as f:
            for l in leaves:
                f.write(json.dumps(l) + "\n")
        with open(os.path.join(d, "approved.json"), "w") as f:
            json.dump(approvals.ledger_object(leaves), f)
        with open(os.path.join(d, "grants.json"), "w") as f:
            json.dump(["org.bench"], f)
        t = time.perf_counter()
        cc.compile_profile(d)
        comp_s = time.perf_counter() - t
        cmd = [sys.executable, "-I", os.path.join(HERE, "push.py"), "--leaves", lp]
        payload = json.dumps({"prompt": query})
        fast, out_fast = time_hook(cmd, payload, a.runs)
        os.rename(os.path.join(d, "compiled.sqlite"), os.path.join(d, "compiled.off"))
        slow, out_slow = time_hook(cmd, payload, max(3, a.runs // 2))
        rows.append((x, len(leaves), os.path.getsize(lp) / 1e6, os.path.getsize(os.path.join(d, "compiled.off")) / 1e6,
                     comp_s, slow, fast, out_fast == out_slow, bool(out_fast)))
        for n in os.listdir(d):
            os.remove(os.path.join(d, n))
        os.rmdir(d)
    lines = ["| Library | Leaves | Leaves file (MB) | Compiled file (MB) | Compile at approve (s) | Hook, slow path (ms) | Hook, compiled (ms) | Same output | Pushed something |",
             "|---|---|---|---|---|---|---|---|---|"]
    for x, n, mb, cmb, cs, slow, fast, same, nonempty in rows:
        lines.append("| %dx | %d | %.1f | %.1f | %.1f | %.0f | %.0f | %s | %s |" % (x, n, mb, cmb, cs, slow, fast, "yes" if same else "NO", "yes" if nonempty else "no"))
    print("\n".join(lines))
    if a.out:
        with open(a.out, "w") as f:
            f.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
