"""python3 ingest/build.py <profile>  ->  data/<profile>/leaves.jsonl"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import sources  # noqa: E402
sys.path.insert(0, ROOT)
from ctree.approvals import is_approved, load_ledger  # noqa: E402


def build(profile_path):
    with open(profile_path) as f:
        prof = json.load(f)
    seen, leaves, missing = set(), [], []
    for src in prof["sources"]:
        p = os.path.expanduser(src["path"])
        kind, scope = src["kind"], src["scope"]
        if not os.path.exists(p):
            missing.append(src["path"])
            continue
        rel = os.path.relpath(p, os.path.expanduser(src["root"])) if src.get("root") else os.path.basename(p)
        if kind == "instructions":
            leaves += sources.parse_markdown_file(p, rel, "rule", scope, seen)
        elif kind == "doc":
            # a file the agent reads on demand (routine, memory file, skill file); not auto-loaded
            leaves += sources.parse_markdown_file(p, rel, "doc", scope, seen)
        elif kind == "memory_folder":
            leaves += sources.parse_memory_folder(p, src.get("index", "MEMORY.md"), scope, seen)
        elif kind == "skills":
            leaves += sources.parse_skill_tree(p, scope, seen)
        elif kind == "tools":
            leaves += sources.parse_tools_json(p, scope, seen)
        elif kind == "tool_names":
            leaves += sources.parse_tool_names(p, scope, seen)
        elif kind == "agents":
            leaves += sources.parse_agent_dir(p, scope, seen)
        elif kind == "commands":
            leaves += sources.parse_command_tree(p, scope, seen)
        elif kind == "prompts":
            leaves += sources.parse_prompt_file(p, rel, scope, seen)
        else:
            raise SystemExit("unknown kind %s" % kind)
    return prof, leaves, missing


def main():
    name = sys.argv[1]
    prof, leaves, missing = build(os.path.join(HERE, "profiles", name + ".json"))
    out = os.path.join(ROOT, "data", name)
    os.makedirs(out, exist_ok=True)
    # New or changed leaves stay draft. A leaf whose card and body match the person-approved ledger keeps
    # status confirmed, so re-ingest of unchanged files does not need a new approval.
    ledger = load_ledger(os.path.join(out, "approved.json"))
    kept = 0
    for lf in leaves:
        if is_approved(ledger, lf):
            lf["status"] = "confirmed"
            kept += 1
    with open(os.path.join(out, "leaves.jsonl"), "w") as f:
        for lf in leaves:
            f.write(json.dumps(lf, sort_keys=True, ensure_ascii=False) + "\n")
    cs = {}
    for lf in leaves:
        cs[lf["card_source"]] = cs.get(lf["card_source"], 0) + 1
    print("card_source", json.dumps(cs, sort_keys=True))
    print("draft (need ctree.approve): %d, still approved: %d" % (len(leaves) - kept, kept))
    print("%s: %d leaves -> data/%s/leaves.jsonl" % (name, len(leaves), name))
    for m in missing:
        print("missing source (skipped): %s" % m)


if __name__ == "__main__":
    main()
