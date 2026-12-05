"""Parsers: source files -> leaf dicts (SPEC-v0 leaves.jsonl). Standard library only."""
import json
import os
import stat
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from ctree.tokens import TOKENS_PER_BYTE, est_tokens  # noqa: E402  (the one shared estimator)

CARD_MAX_TOKENS = 60    # calibrated tokens (was 25 est = about 37 real, which cut the "use when" half off cards)
CARD_MAX_CHARS = int(CARD_MAX_TOKENS / TOKENS_PER_BYTE)   # bytes; the cut also re-checks the estimator
SKIP_NAMES = re.compile(r"(^\.env|credential|secret|settings.*\.json$|\.pem$|\.key$|id_rsa|token)", re.I)


def cut_card(text, max_chars=CARD_MAX_CHARS):
    """One line, at most CARD_MAX_TOKENS tokens (calibrated estimator)."""
    line = " ".join(text.split())
    if len(line) <= max_chars and est_tokens(line) <= CARD_MAX_TOKENS:
        return line
    n = min(len(line), max_chars) - 1
    while True:
        cut = line[:n].rstrip()
        sp = cut.rfind(" ")
        if sp > n // 2:
            cut = cut[:sp]
        if est_tokens(cut + "…") <= CARD_MAX_TOKENS or n <= 8:
            return cut + "…"
        n -= 4


def slug(text, maxlen=40):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s[:maxlen].strip("-")) or "x"


def is_secret_file(path):
    return bool(SKIP_NAMES.search(os.path.basename(path)))


def read_text(path, root=None):
    """File text, or None. Never follows a symlink: the path itself must not be one (lstat), its realpath must
    be under root (default: the real folder it sits in), and the secret-name filter applies to the link name
    and to the resolved name."""
    if is_secret_file(path):
        return None
    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            return None
        real = os.path.realpath(path)
        base = os.path.realpath(root if root is not None else os.path.dirname(os.path.abspath(path)))
        if os.path.commonpath([real, base]) != base or is_secret_file(real):
            return None
    except (OSError, ValueError):
        return None
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        return f.read()


def make_leaf(kind, scope, path_segs, card, body, source, lid, card_source="author", title=""):
    return {
        "id": lid, "kind": kind, "scope": scope, "path": path_segs, "title": title,
        "card": card, "card_source": card_source, "body": body,
        "tokens_card": est_tokens(card), "tokens_body": est_tokens(body),
        "source": source, "status": "draft", "version": 1,   # only ctree.approve makes a leaf servable
    }


def parse_front_matter(text):
    """Return (dict, body_start_line_index). Simple key: value front matter only."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta, key = {}, None
    for i in range(1, len(lines)):
        ln = lines[i]
        if ln.strip() == "---":
            return meta, i + 1
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", ln)
        if m:
            key = m.group(1)
            val = m.group(2).strip()
            if val in (">", "|", ">-", "|-"):
                val = ""
            meta[key] = val.strip("\"'")
        elif key and ln.startswith((" ", "\t")):
            meta[key] = (meta[key] + " " + ln.strip()).strip()
    return {}, 0


def split_markdown(text):
    """Split by heading. Returns list of (heading_or_None, level, start_line, end_line, section_text).
    Sections are contiguous, so ''.join(section_text) == text."""
    lines = text.splitlines(keepends=True)
    starts, in_fence = [], False
    for i, ln in enumerate(lines):
        if re.match(r"^\s*(```|~~~)", ln):
            in_fence = not in_fence
        if not in_fence:
            m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", ln.rstrip("\r\n"))
            if m:
                starts.append((i, len(m.group(1)), m.group(2)))
    out = []
    if not starts:
        return [(None, 0, 1, len(lines), text)] if text else []
    if starts[0][0] > 0:
        out.append((None, 0, 1, starts[0][0], "".join(lines[: starts[0][0]])))
    for n, (i, lvl, title) in enumerate(starts):
        j = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        out.append((title, lvl, i + 1, j, "".join(lines[i:j])))
    return out


def _unique(lid, seen):
    base, n = lid, 2
    while lid in seen:
        lid = "%s-%d" % (base, n)
        n += 1
    seen.add(lid)
    return lid


_MONTHS = set("jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june july august "
              "september october november december mon tue wed thu fri sat sun monday tuesday wednesday thursday "
              "friday saturday sunday".split())
_HSTOP = set("a an and are as at be by for from how in is it of on or the to we with".split())


def meaningful_words(heading):
    """Alphabetic words of 3+ letters that are not stop words, month or weekday names."""
    return [w for w in re.findall(r"[a-z]{3,}", heading.lower()) if w not in _HSTOP and w not in _MONTHS]


def weak_heading(heading, dup_count=1):
    """Date-only, fewer than 3 meaningful words, or used more than once in the file."""
    return len(meaningful_words(heading)) < 3 or dup_count > 1


def first_sentence(text):
    text = " ".join((text or "").split())
    m = re.search(r"^(.*?[.!?])(\s|$)", text)
    return m.group(1) if m else text


def section_first_sentence(sec):
    """First sentence of a section's body (heading line, fences, tables and comments skipped)."""
    lines = sec.splitlines()
    if lines and re.match(r"^\s*#{1,6}\s", lines[0]):
        lines = lines[1:]
    got, in_fence = [], False
    for ln in lines:
        t = ln.strip()
        if re.match(r"^(```|~~~)", t):
            in_fence = not in_fence
            continue
        if in_fence or not t or t.startswith(("|", "<")) or re.match(r"^[-=_*\s]+$", t):
            if got:
                break
            continue
        t = re.sub(r"^(>\s*|[-*+]\s+|\d+[.)]\s+)+", "", t)
        t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
        t = re.sub(r"[*_`]+", "", t).strip()
        if not t:
            continue
        got.append(t)
        if re.search(r"[.!?:]$", t) or len(" ".join(got)) > CARD_MAX_CHARS:
            break
    return first_sentence(" ".join(got))


_USE_WHEN = re.compile(r"^\s*(?:>\s*)?[*_]*Use when:[*_]*\s*(.*\S)\s*$")


def use_when_line(sec):
    """The author's `Use when:` line directly under a heading (blank lines between are fine), or None.
    Returns the line as written, markers removed: "Use when: ..." """
    lines = sec.splitlines()
    if not lines or not re.match(r"^\s*#{1,6}\s", lines[0]):
        return None
    for ln in lines[1:]:
        if not ln.strip():
            continue
        m = _USE_WHEN.match(ln)
        return "Use when: " + re.sub(r"[*_`]+", "", m.group(1)).strip() if m and m.group(1).strip("*_ ") else None
    return None


def parse_markdown_file(path, rel, kind, scope, seen):
    text = read_text(path)
    if text is None:
        return []
    fm_meta, fm_end = parse_front_matter(text)
    leaves = []
    stem = slug(re.sub(r"\.md$", "", rel, flags=re.I), 50)
    secs = split_markdown(text)
    dups = {}
    for title, *_ in secs:
        if title is not None:
            k = " ".join(title.lower().split())
            dups[k] = dups.get(k, 0) + 1
    for title, lvl, a, b, sec in secs:
        if title is None:
            first = next((l.strip() for l in sec.splitlines() if l.strip() and l.strip() != "---"), "")
            if fm_meta.get("description"):
                card, csrc = cut_card(fm_meta["description"]), "author"
            elif first:
                card, csrc = cut_card(first), "heading+first-sentence"
            else:
                card, csrc = cut_card(os.path.basename(rel)), "heading"
            segs = [stem, "intro"]
            lid = "%s.%s.intro" % (kind, stem)
        else:
            segs = [stem, slug(title, 30)]
            lid = "%s.%s.%s" % (kind, stem, slug(title))
            sent = section_first_sentence(sec) if weak_heading(title, dups[" ".join(title.lower().split())]) else ""
            uw = use_when_line(sec)
            if uw:
                card, csrc = cut_card(uw), "author"      # the author's own line is the card
            elif sent:
                card, csrc = cut_card("%s: %s" % (title, sent)), "heading+first-sentence"
            else:
                card, csrc = cut_card(title), "heading"
        lid = _unique(lid, seen)
        leaves.append(make_leaf(kind, scope, segs, card, sec, "%s:%d-%d" % (rel, a, b), lid, csrc, title or ""))
    return leaves


_INDEX_RE = re.compile(r"^\s*[-*]\s*\[([^\]]*)\]\(([^)]+)\)\s*(.*)$")


def parse_memory_folder(folder, index_name, scope, seen):
    """Index lines are one-line pointers; each pointed file is the body."""
    idx_path = os.path.join(folder, index_name)
    text = read_text(idx_path, folder)
    if text is None:
        return []
    leaves = []
    for n, ln in enumerate(text.splitlines(), 1):
        m = _INDEX_RE.match(ln)
        if not m:
            continue
        target = m.group(2)
        if "/" in target or target.startswith(".") or not target.endswith(".md"):
            continue
        fpath = os.path.join(folder, target)
        if os.path.islink(fpath) or not os.path.isfile(fpath):
            continue
        body = read_text(fpath, folder)
        if body is None:
            continue
        stem = slug(target[:-3], 50)
        lid = _unique("memory.%s" % stem, seen)
        leaves.append(make_leaf("memory", scope, ["memory", stem], cut_card(ln.strip().lstrip("-* ")),
                                body, "%s:1-%d" % (target, body.count("\n") + 1), lid, title=m.group(1)))
    return leaves


def parse_skill(path, rel, scope, seen):
    text = read_text(path)
    if text is None:
        return None
    meta, _ = parse_front_matter(text)
    name = meta.get("name") or os.path.basename(os.path.dirname(path))
    desc = meta.get("description") or name
    lid = _unique("skill.%s" % slug(name, 50), seen)
    return make_leaf("skill", scope, ["skills", slug(name, 50)], cut_card(desc), text,
                     "%s:1-%d" % (rel, text.count("\n") + 1), lid, title=name)


def parse_skill_tree(root, scope, seen):
    """Every SKILL.md under root (no node_modules); same skill name is kept once."""
    leaves, names = [], set()
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in ("node_modules", ".git"))
        if "SKILL.md" in fns:
            p = os.path.join(dp, "SKILL.md")
            text = read_text(p, root)
            if text is None:
                continue
            meta, _ = parse_front_matter(text)
            nm = meta.get("name") or os.path.basename(dp)
            if nm in names:
                continue
            names.add(nm)
            lf = parse_skill(p, os.path.relpath(p, root), scope, seen)
            if lf:
                leaves.append(lf)
    return leaves


def _tool_card(name, desc):
    return cut_card("%s: %s" % (name, first_sentence(desc))) if desc else cut_card(name)


def _mcp_note(name):
    """'mcp__server__tool' -> 'tool (MCP server server)'; other names unchanged."""
    if name.startswith("mcp__") and name.count("__") >= 2:
        _, srv, tool = name.split("__", 2)
        return "%s (MCP tool, server %s)" % (tool, srv)
    return name


def parse_tools_json(path, scope, seen):
    """A JSON dump of tool definitions (name, description, input schema): card = name plus first sentence,
    body = the full definition. Also a plain list of tool names (strings) with no schema: cards only."""
    text = read_text(path)
    if text is None:
        return []
    data = json.loads(text)
    if isinstance(data, dict):
        data = data.get("tools", [])
    leaves = []
    for t in data if isinstance(data, list) else []:
        if isinstance(t, str):
            leaves.append(_name_only_tool(t, os.path.basename(path), scope, seen))
            continue
        if not isinstance(t, dict):
            continue
        name = t.get("name", "tool")
        body = json.dumps(t, indent=2, sort_keys=True)
        card = _tool_card(name, t.get("description", ""))
        lid = _unique("tool.%s" % slug(name, 50), seen)
        leaves.append(make_leaf("tool", scope, ["tools", slug(name, 50)], card, body, "%s:%s" % (os.path.basename(path), name), lid, title=name))
    return leaves


def _name_only_tool(name, srcname, scope, seen):
    """A tool known by name only: the card says what the name says, the body is the same line (no schema exists)."""
    name = name.strip()[:200]
    note = _mcp_note(name)
    card = cut_card(note)
    lf = make_leaf("tool", scope, ["tools", slug(name, 50)], card, note + "\n(name only: no description or schema was available)",
                   "%s:%s" % (srcname, name), _unique("tool.%s" % slug(name, 50), seen), card_source="name", title=name)
    lf["cards_only"] = True
    return lf


def parse_tool_names(path, scope, seen, key="init.tools", servers_key="init.mcp_servers"):
    """Names of the tools and MCP servers a session loads, from the init record of a run dump (a JSON list whose
    first element holds `init`). Only the names are read; nothing else in the file is used or copied."""
    text = read_text(path)
    if text is None:
        return []
    data = json.loads(text)
    node = data[0] if isinstance(data, list) and data else data

    def dig(obj, dotted):
        for part in dotted.split("."):
            obj = obj.get(part) if isinstance(obj, dict) else None
        return obj

    leaves, base = [], os.path.basename(path)
    for n in dig(node, key) or []:
        if isinstance(n, str) and n.strip():
            leaves.append(_name_only_tool(n, base, scope, seen))
    for sv in dig(node, servers_key) or []:
        nm = sv.get("name") if isinstance(sv, dict) else sv
        if isinstance(nm, str) and nm.strip():
            lf = _name_only_tool("mcp server " + nm, base, scope, seen)
            lf["card"] = cut_card("%s (MCP server)" % nm)
            lf["tokens_card"] = est_tokens(lf["card"])
            leaves.append(lf)
    return leaves


# ------------------------------------------------------------------ agents, commands, prompts
def _plain_card(meta, text, fallback):
    """(card, card_source): the front-matter description if there is one, else heading plus first sentence."""
    if meta.get("description"):
        return cut_card(meta["description"]), "author"
    for title, _lvl, _a, _b, sec in split_markdown(text):
        if title:
            sent = section_first_sentence(sec)
            return cut_card("%s: %s" % (title, sent) if sent else title), "heading+first-sentence"
        first = next((l.strip() for l in sec.splitlines() if l.strip() and l.strip() != "---"), "")
        if first:
            return cut_card(first_sentence(first)), "heading+first-sentence"
    return cut_card(fallback), "heading"


def parse_agent_file(path, rel, scope, seen):
    """A subagent definition: front matter (name, description, tools, model) and a body. Card = the description."""
    text = read_text(path)
    if text is None:
        return None
    meta, _ = parse_front_matter(text)
    name = meta.get("name") or re.sub(r"\.md$", "", os.path.basename(path), flags=re.I)
    card, csrc = _plain_card(meta, text, name)
    lid = _unique("agent.%s" % slug(name, 50), seen)
    return make_leaf("agent", scope, ["agents", slug(name, 50)], card, text,
                     "%s:1-%d" % (rel, text.count("\n") + 1), lid, csrc, title=name)


def parse_agent_dir(root, scope, seen):
    leaves = []
    for fn in sorted(os.listdir(root)):
        p = os.path.join(root, fn)
        if fn.lower().endswith(".md") and not os.path.islink(p) and os.path.isfile(p):
            lf = parse_agent_file(p, fn, scope, seen)
            if lf:
                leaves.append(lf)
    return leaves


_VERSION_DIR = re.compile(r"^v?\d+(\.\d+)*$")


def _command_owner(commands_dir):
    """The plugin a commands folder belongs to: the folder above it, or above the version folder."""
    up = os.path.dirname(commands_dir)
    name = os.path.basename(up)
    if _VERSION_DIR.match(name):
        name = os.path.basename(os.path.dirname(up))
    return name


def parse_command_file(path, rel, scope, seen, owner=""):
    """A slash-command file (Markdown, optional front matter). Card = the description line, or heading plus first sentence."""
    text = read_text(path)
    if text is None:
        return None
    meta, _ = parse_front_matter(text)
    stem = re.sub(r"\.md$", "", os.path.basename(path), flags=re.I)
    name = "%s:%s" % (owner, stem) if owner else stem
    card, csrc = _plain_card(meta, text, stem)
    lid = _unique("command.%s" % slug(name, 60), seen)
    return make_leaf("command", scope, ["commands", slug(owner or "own", 30), slug(stem, 40)], card, text,
                     "%s:1-%d" % (rel, text.count("\n") + 1), lid, csrc, title=name)


def parse_command_tree(root, scope, seen):
    """Every .md file in a folder named `commands` under root (no node_modules, no src build copies).
    The same slash name (owner:stem) is kept once, the first found (newer version folders are walked first)."""
    leaves, names = [], set()
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted((d for d in dns if d not in ("node_modules", ".git", "src")), reverse=True)   # newer version folder first
        if os.path.basename(dp) != "commands":
            continue
        owner = "" if dp == root or os.path.dirname(dp) == root.rstrip("/") else _command_owner(dp)
        for fn in sorted(fns):
            if not fn.lower().endswith(".md"):
                continue
            key = "%s:%s" % (owner, fn.lower())
            if key in names:
                continue
            names.add(key)
            p = os.path.join(dp, fn)
            lf = parse_command_file(p, os.path.relpath(p, root), scope, seen, owner)
            if lf:
                leaves.append(lf)
    return leaves


def parse_prompt_file(path, rel, scope, seen):
    """A scheduled or routine prompt file: one leaf per heading section; card = the `Use when:` line if the author
    wrote one, else the front-matter description (whole-file leaf), else heading plus first sentence."""
    text = read_text(path)
    if text is None:
        return []
    meta, _ = parse_front_matter(text)
    if meta.get("description") and not any(t for t, *_ in split_markdown(text) if t):
        card, csrc = _plain_card(meta, text, os.path.basename(rel))
        stem = slug(re.sub(r"\.md$", "", rel, flags=re.I), 50)
        return [make_leaf("prompt", scope, ["prompts", stem], card, text, "%s:1-%d" % (rel, text.count("\n") + 1),
                          _unique("prompt.%s" % stem, seen), csrc, title=os.path.basename(rel))]
    leaves = parse_markdown_file(path, rel, "prompt", scope, seen)
    for lf in leaves:
        lf["path"] = ["prompts"] + lf["path"]
        if lf["card_source"] == "heading" and lf["title"]:     # heading plus first sentence, always, for a prompt
            sent = section_first_sentence(lf["body"])
            if sent:
                lf["card"], lf["card_source"] = cut_card("%s: %s" % (lf["title"], sent)), "heading+first-sentence"
                lf["tokens_card"] = est_tokens(lf["card"])
    return leaves
