"""Root card: short, byte-stable, readable leaves only. It goes in the MCP server instructions.

The client cuts server instructions at 4,096 characters, so the card keeps to MAX_CHARS and CAP
tokens (ctree.tokens), whichever is smaller. It holds no counts and no timestamps, so ingest or
approval does not change its bytes except when a branch name appears or disappears. Resident text
is not here: the hook delivers it at session start (hook/push.py --session-start).
"""
from .tokens import est_tokens

CAP = 800           # tokens (calibrated estimator)
MAX_CHARS = 4000    # the client's limit on server instructions is 4,096 characters

HEAD = ("Context tree: rules, memory, skills, tools, prompts, agents and commands sit behind one tool, ctx. "
        "Look up what the task needs; do not guess ids.\n")
TAIL = ("ctx(action=\"find\", query, kind?, limit<=8, bodies?): cards with ids. When one hit is clearly best "
        "its body is included and the reply says so; bodies=false turns that off.\n"
        "ctx(action=\"open\", ids<=5): full bodies. An exact id, file name or title also works.\n"
        "Always-on rules for your role arrive at session start through the hook.\n")


def build(leaves):
    leaves = sorted(leaves, key=lambda l: l["id"])
    branches = sorted({lf["path"][0] for lf in leaves})
    used = est_tokens(HEAD) + est_tokens(TAIL) + est_tokens("Branches:\n") + est_tokens("- (more branches: use find)\n")
    chars = len(HEAD) + len(TAIL) + len("Branches:\n") + len("- (more branches: use find)\n")
    lines, shown = [], 0
    for name in branches:
        ln = "- %s\n" % name
        if used + est_tokens(ln) > CAP or chars + len(ln) > MAX_CHARS:
            break
        used += est_tokens(ln)
        chars += len(ln)
        lines.append(ln)
        shown += 1
    body = ""
    if branches:
        body = "Branches:\n" + "".join(lines)
        if shown < len(branches):
            body += "- (more branches: use find)\n"
    return HEAD + body + TAIL
