"""Person-run approval step. Not reachable from the ctx tool, the hook or ingest.
It lives in its own sub-package because it is the one part of ctree that writes files;
the serving modules (ctree/*.py) stay read-only and never import it.

  python3 -m ctree.approve <profile>                       show pending leaves: full body, escaped, plus the
                                                           diff against the approved version when there is one,
                                                           and each leaf's hash (read-only)
  python3 -m ctree.approve <profile> --yes-ids a=HASH b=HASH   approve those ids, only if the current text still
                                                           has that hash (HASH = 12+ hex chars of the hash
                                                           shown); an id without a hash is refused
  python3 -m ctree.approve <profile> --approve-all-unreviewed   one time, no ledger yet: prints a warning and every
                                                           body, then needs the typed phrase to approve them all
  python3 -m ctree.approve <profile> --upgrade-ledger      one time: carry a format-1 ledger to format 2

Approving records, per "<scope>/<id>", the SHA-256 of scope, kind, triggers, card and body, who approved
(the OS user) and when (UTC), in data/<profile>/approved.json. It sets the leaf's status to confirmed in
leaves.jsonl, keeps a text snapshot (approved.snapshot.jsonl) so the next review can show a diff, and
recompiles the search index (compiled.sqlite) for the hook. A leaf whose text, scope, kind or triggers
change after approval is pending again and is not served until it is approved again.
The only approve-everything path is --approve-all-unreviewed: it shows every body, warns, needs a typed
confirmation on a terminal, and approves exactly the text it showed. Agents must not run this: only a person's explicit instruction counts.
What this does not protect against is in ctree/README.md.
"""
import argparse
import datetime
import difflib
import hashlib
import json
import os
import re
import sys
import unicodedata

from ..approvals import FORMAT, key, load_ledger, normalize_triggers, record_hash
from ..store import ID_RE
from ..tokens import est_tokens

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROFILE_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def safe_text(text):
    """Text for the reviewer's screen: control characters (including ANSI escapes), format characters
    (bidirectional marks, zero-width, tag characters), line and paragraph separators and lone surrogates
    are shown as <U+XXXX>. Newlines stay."""
    out = []
    for c in str(text):
        if c != "\n" and (unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp", "Co", "Cn")):
            out.append("<U+%04X>" % ord(c))
        else:
            out.append(c)
    return "".join(out)


def approver():
    """The OS user running this command. Recorded, not trusted: see the README."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError, OSError):
        return "unknown"


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_leaves(path):
    recs = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    d = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(d, dict) and isinstance(d.get("id"), str) and ID_RE.fullmatch(d["id"]) \
                        and isinstance(d.get("card"), str) and isinstance(d.get("body"), str) \
                        and isinstance(d.get("scope"), str) and isinstance(d.get("kind"), str):
                    recs.append(d)
    return recs


def _write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _snap_rec(d):
    return {"id": d["id"], "scope": d["scope"], "kind": d["kind"], "triggers": normalize_triggers(d.get("triggers")),
            "card": d["card"], "body": d["body"]}


def _snapshot(path):
    out = {}
    try:
        for d in _read_leaves(path):
            out[key(d["scope"], d["id"])] = d
    except OSError:
        pass
    return out


def pending(recs, ledger):
    """Leaves whose current hash is not in the ledger, in (scope, id) order; one per (scope, id): the highest version."""
    best = {}
    for d in recs:
        v = d.get("version") if isinstance(d.get("version"), int) else 0
        k = key(d["scope"], d["id"])
        if k not in best or v >= best[k][0]:
            best[k] = (v, d)
    return [d for _v, d in (best[k] for k in sorted(best)) if ledger.get(key(d["scope"], d["id"])) != record_hash(d)]


def _render(d):
    return "scope: %s\nkind: %s\ntriggers: %s\ncard: %s\n%s" % (
        d["scope"], d["kind"], json.dumps(normalize_triggers(d.get("triggers")), sort_keys=True), d["card"], d["body"])


def show(pend, snap, out):
    """Full escaped body of every pending leaf, a diff against the approved version when one exists, and the
    hash an approval of exactly this text must quote."""
    out.write("%d pending leaf(s)\n" % len(pend))
    for d in pend:
        h = record_hash(d)
        out.write("\n== %s | scope: %s | kind: %s | card: %s | %dt | source: %s\n" % (
            safe_text(d["id"]), safe_text(d["scope"]), safe_text(d["kind"]), safe_text(d["card"]),
            est_tokens(d["body"]), safe_text(d.get("source", ""))))
        out.write("hash: %s\n" % h)
        trig = normalize_triggers(d.get("triggers"))
        if trig:
            out.write("triggers: %s\n" % safe_text(json.dumps(trig, sort_keys=True)))
        old = snap.get(key(d["scope"], d["id"]))
        if old is None:
            out.write("(new, no approved version)\n")
        else:
            diff = list(difflib.unified_diff(safe_text(_render(old)).splitlines(), safe_text(_render(d)).splitlines(),
                                              "approved", "pending", lineterm="", n=1))
            out.write("-- diff against the approved version\n" + "\n".join(diff) + "\n")
        out.write("-- full body (escaped)\n%s\n-- end of body\n" % safe_text(d["body"]))


def _load_ledger_obj(ap):
    """The ledger file as an object; refuses a ledger of another format."""
    if not os.path.exists(ap):
        return {"format": FORMAT, "bootstrap": False, "approved": {}}
    try:
        with open(ap, encoding="utf-8") as fh:
            o = json.load(fh)
    except (OSError, ValueError):
        o = None
    if not (isinstance(o, dict) and o.get("format") == FORMAT and isinstance(o.get("approved"), dict)):
        raise SystemExit("approved.json is not a format-%d ledger: run --upgrade-ledger (or remove it) first" % FORMAT)
    return o


def _finish(ddir, recs, ledger_obj, snap):
    lp, ap, sp = (os.path.join(ddir, n) for n in ("leaves.jsonl", "approved.json", "approved.snapshot.jsonl"))
    new_lines = []
    for d in recs:   # flip status for ids whose text matches the ledger
        e = ledger_obj["approved"].get(key(d["scope"], d["id"]))
        if e is not None and e["sha256"] == record_hash(d):
            d = dict(d, status="confirmed")
        new_lines.append(json.dumps(d, sort_keys=True, ensure_ascii=False))
    _write_atomic(sp, "".join(json.dumps(snap[k], sort_keys=True, ensure_ascii=False) + "\n" for k in sorted(snap)))
    _write_atomic(ap, json.dumps(ledger_obj, sort_keys=True, indent=1) + "\n")
    _write_atomic(lp, "".join(l + "\n" for l in new_lines))
    from .compile import compile_profile
    compile_profile(ddir)    # last: its fingerprint covers the files written above


def approve(ddir, ids=None, bootstrap=False, who=None, when=None, expect=None):
    """Record approvals. Returns the list of approved ids. ids: explicit list of leaf ids (every pending
    scope of that id). bootstrap: every pending leaf, only if no ledger exists yet. expect: {"<scope>/<id>":
    hash}; when given, a leaf is approved only if its current hash equals the one the person was shown."""
    lp, ap, sp = (os.path.join(ddir, n) for n in ("leaves.jsonl", "approved.json", "approved.snapshot.jsonl"))
    recs = _read_leaves(lp)
    if os.path.exists(ap) and bootstrap:
        raise SystemExit("refusing --bootstrap: approved.json already exists (bootstrap is one time)")
    ledger_obj = _load_ledger_obj(ap)
    who, when = who or approver(), when or now_utc()
    pend = pending(recs, load_ledger(ap))
    if bootstrap:
        chosen, how = pend, "bootstrap"
        ledger_obj["bootstrap"] = True
    else:
        want = set(ids or [])
        chosen, how = [d for d in pend if d["id"] in want], "yes-ids"
        missing = want - {d["id"] for d in chosen}
        if missing:
            sys.stderr.write("not pending (skipped): %s\n" % " ".join(sorted(missing)))
    if expect is not None:
        stale = [key(d["scope"], d["id"]) for d in chosen if expect.get(key(d["scope"], d["id"])) != record_hash(d)]
        if stale:
            sys.stderr.write("text changed since it was shown (skipped): %s\n" % " ".join(sorted(stale)))
        chosen = [d for d in chosen if key(d["scope"], d["id"]) not in stale]
    snap = _snapshot(sp)
    for d in chosen:
        ledger_obj["approved"][key(d["scope"], d["id"])] = {
            "sha256": record_hash(d), "how": how, "approved_by": who, "approved_at": when}
        snap[key(d["scope"], d["id"])] = _snap_rec(d)
    _finish(ddir, recs, ledger_obj, snap)
    return sorted({d["id"] for d in chosen})


def _v1_hash(card, body):
    return hashlib.sha256(json.dumps([card, body]).encode("ascii")).hexdigest()


def upgrade_ledger(ddir, who=None, when=None):
    """One time: a format-1 ledger (id -> hash of card and body) becomes format 2 for exactly the leaves whose
    current card and body still match their old entry. Nothing new is approved; every other leaf is pending.
    The old file is kept as approved.v1.json."""
    lp, ap = os.path.join(ddir, "leaves.jsonl"), os.path.join(ddir, "approved.json")
    try:
        with open(ap, encoding="utf-8") as fh:
            old = json.load(fh)
        old_ap = old["approved"]
        assert isinstance(old_ap, dict) and old.get("format", 1) == 1
    except (OSError, ValueError, KeyError, AssertionError, TypeError):
        raise SystemExit("no format-1 approved.json to upgrade")
    recs = _read_leaves(lp)
    who, when = who or approver(), when or now_utc()
    ledger_obj = {"format": FORMAT, "bootstrap": bool(old.get("bootstrap")), "approved": {}}
    snap = {}
    for d in recs:
        e = old_ap.get(d["id"])
        if isinstance(e, dict) and e.get("sha256") == _v1_hash(d["card"], d["body"]):
            ledger_obj["approved"][key(d["scope"], d["id"])] = {
                "sha256": record_hash(d), "how": "upgrade-v1:%s" % e.get("how", "?"), "approved_by": who, "approved_at": when}
            snap[key(d["scope"], d["id"])] = _snap_rec(d)
    os.replace(ap, os.path.join(ddir, "approved.v1.json"))
    _finish(ddir, recs, ledger_obj, snap)
    return len(ledger_obj["approved"])


CONFIRM_PHRASE = "approve all %d unreviewed"


def _split_id_hash(tok):
    i, _, h = tok.partition("=")
    if not (ID_RE.fullmatch(i) and re.fullmatch(r"[0-9a-f]{12,64}", h)):
        raise SystemExit("--yes-ids needs id=HASH (12+ hex chars of the hash shown by the review); "
                         "run without flags first and read the bodies: %r" % safe_text(tok))
    return i, h


def main(argv=None, stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    ap = argparse.ArgumentParser(prog="ctree.approve")
    ap.add_argument("profile")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--yes-ids", nargs="+", metavar="ID=HASH")
    g.add_argument("--approve-all-unreviewed", action="store_true",
                   help="one time, no ledger yet: show every body, then approve all after a typed confirmation")
    g.add_argument("--upgrade-ledger", action="store_true", help="one time: format-1 ledger to format 2, same text only")
    a = ap.parse_args(argv)
    if not PROFILE_RE.fullmatch(a.profile):
        raise SystemExit("bad profile name")
    ddir = os.path.join(ROOT, "data", a.profile)
    lp, apath, sp = (os.path.join(ddir, n) for n in ("leaves.jsonl", "approved.json", "approved.snapshot.jsonl"))
    if not os.path.exists(lp):
        raise SystemExit("no leaves.jsonl for %s" % a.profile)
    if a.upgrade_ledger:
        print("carried %d approval(s) to format 2" % upgrade_ledger(ddir))
        return 0
    if a.yes_ids:
        pairs = [_split_id_hash(t) for t in a.yes_ids]
        pend = pending(_read_leaves(lp), load_ledger(apath))
        expect, ids = {}, []
        for i, h in pairs:
            ids.append(i)
            for d in pend:
                if d["id"] == i and record_hash(d).startswith(h):
                    expect[key(d["scope"], i)] = record_hash(d)
        done = approve(ddir, ids, False, expect=expect)
        print("approved %d leaf(s)" % len(done))
        return 0
    recs = _read_leaves(lp)
    pend = pending(recs, load_ledger(apath))
    show(pend, _snapshot(sp), stdout)
    if a.approve_all_unreviewed:
        if os.path.exists(apath):
            raise SystemExit("refusing --approve-all-unreviewed: approved.json already exists (one time only)")
        want = CONFIRM_PHRASE % len(pend)
        stdout.write("\nWARNING: this approves all %d leaves above without a per-leaf decision. Anything hostile "
                     "in them will be served to agents.\nType exactly: %s\n> " % (len(pend), want))
        stdout.flush()
        if stdin.readline().strip() != want:
            raise SystemExit("not confirmed; nothing approved")
        done = approve(ddir, None, True, expect={key(d["scope"], d["id"]): record_hash(d) for d in pend})
        print("approved %d leaf(s) (all unreviewed, as confirmed)" % len(done))
    return 0
