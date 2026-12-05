"""python3 ingest/census.py <profile>: counts and est tokens only (no private text)."""
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from ctree import rootcard  # noqa: E402
from ctree.tokens import TOKENS_PER_BYTE, est_tokens  # noqa: E402

ROOT_CARD_CAP = rootcard.CAP
# What a session loads today for each kind: the whole text, only a one-line listing (the card), or nothing until used.
LOADS_TODAY = {"rule": "full text", "memory": "index line", "skill": "card", "tool": "card (name)", "agent": "card",
               "command": "card", "prompt": "nothing until run", "doc": "nothing until read"}


def main():
    name = sys.argv[1]
    d = os.path.join(ROOT, "data", name)
    leaves = [json.loads(l) for l in open(os.path.join(d, "leaves.jsonl"))]
    prof = json.load(open(os.path.join(HERE, "profiles", name + ".json")))
    kinds = {}
    for l in leaves:
        k = kinds.setdefault(l["kind"], {"leaves": 0, "body_tokens": 0, "card_tokens": 0, "author_cards": 0,
                                         "cards_only": 0, "draft": 0, "loads_today": LOADS_TODAY.get(l["kind"], "?")})
        k["leaves"] += 1
        k["author_cards"] += l.get("card_source") == "author"
        k["cards_only"] += bool(l.get("cards_only"))      # no body exists beyond the name: the card is all there is
        k["draft"] += l.get("status") != "confirmed"
        l["tokens_body"], l["tokens_card"] = est_tokens(l["body"]), est_tokens(l["card"])   # stored values may predate the calibration
        k["body_tokens"] += l["tokens_body"]
        k["card_tokens"] += l["tokens_card"]
    today = sum(k["body_tokens"] for k in kinds.values())
    cards = sum(k["card_tokens"] for k in kinds.values())
    # Root card: the real one (ctree/rootcard.py), plus nothing: it holds no counts and no resident text.
    root_tokens = est_tokens(rootcard.build(leaves))
    med = int(statistics.median(l["tokens_body"] for l in leaves)) if leaves else 0
    after3 = root_tokens + 3 * med
    # Realistic start-up today: instruction bodies in full, memory index file, skill/tool cards only.
    idx = 0
    for s in prof["sources"]:
        if s["kind"] == "memory_folder":
            p = os.path.join(os.path.expanduser(s["path"]), s.get("index", "MEMORY.md"))
            if os.path.isfile(p):
                idx += est_tokens(open(p, encoding="utf-8", errors="replace").read())
    realistic = kinds.get("rule", {}).get("body_tokens", 0) + idx + sum(kinds.get(x, {}).get("card_tokens", 0) for x in ("skill", "tool", "agent", "command"))
    out = {
        "profile": name, "tokens_are": "calibrated est (utf-8 bytes x %s)" % TOKENS_PER_BYTE, "kinds": kinds,
        "all_bodies_tokens": today, "all_cards_tokens": cards, "root_card_tokens": root_tokens,
        "median_leaf_tokens": med, "root_plus_3_leaves": after3,
        "ratio_today_over_root": round(today / root_tokens, 1) if root_tokens else None,
        "ratio_today_over_root_plus_3": round(today / after3, 1) if after3 else None,
        "realistic_startup_tokens": realistic, "memory_index_tokens": idx,
        "ratio_realistic_over_root": round(realistic / root_tokens, 1) if root_tokens else None,
        "ratio_realistic_over_root_plus_3": round(realistic / after3, 1) if after3 else None,
    }
    json.dump(out, open(os.path.join(d, "census.json"), "w"), indent=2, sort_keys=True)
    md = ["# Census: %s (est tokens = utf-8 bytes x %s, counts only)" % (name, TOKENS_PER_BYTE), "",
          "| kind | leaves | full bodies (est tok) | cards only (est tok) | loads today | author cards | name-only leaves |",
          "|---|---|---|---|---|---|---|"]
    for kd in sorted(kinds):
        k = kinds[kd]
        md.append("| %s | %d | %d | %d | %s | %d | %d |" % (kd, k["leaves"], k["body_tokens"], k["card_tokens"], k["loads_today"],
                                                  k["author_cards"], k["cards_only"]))
    md.append("| total | %d | %d | %d | | %d | %d |" % (len(leaves), today, cards, sum(k["author_cards"] for k in kinds.values()),
                                               sum(k["cards_only"] for k in kinds.values())))
    md += ["", "- Root card (cap %d): %d est tokens" % (ROOT_CARD_CAP, root_tokens),
           "- Median leaf body: %d est tokens" % med,
           "- All bodies / root card: %sx" % out["ratio_today_over_root"],
           "- All bodies / (root card + 3 median leaves = %d): %sx" % (after3, out["ratio_today_over_root_plus_3"]),
           "- Realistic start-up today (instruction bodies + memory index file + skill/tool/agent/command cards): %d est tokens; / root card %sx; / (root + 3 leaves) %sx"
           % (realistic, out["ratio_realistic_over_root"], out["ratio_realistic_over_root_plus_3"]), ""]
    open(os.path.join(ROOT, "docs", "CENSUS-%s.md" % name), "w").write("\n".join(md))
    print("\n".join(md))


if __name__ == "__main__":
    main()
