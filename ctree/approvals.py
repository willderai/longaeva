"""Approval ledger: data/<profile>/approved.json.

A leaf is served only if its current content hash is in the ledger under its key "<scope>/<id>".
The hash (SHA-256) covers scope, kind, triggers, card and body, so approved text copied under another
scope, another kind or with other triggers is not approved. The ledger is written only by
`python3 -m ctree.approve`, run by a person. Ingest never writes it.
Format 2: {"format": 2, "bootstrap": bool, "approved": {"<scope>/<id>": {"sha256", "how", "approved_by", "approved_at"}}}
A ledger of any other format approves nothing.
"""
import hashlib
import json
import re

FORMAT = 2
_HEX = re.compile(r"[0-9a-f]{64}")
_MAX_LEDGER = 16 * 1024 * 1024


def normalize_triggers(trig):
    """The trigger list as the store keeps it: [{"type", "value"}] with string fields only."""
    if not isinstance(trig, list):
        return []
    return [{"type": t["type"], "value": t["value"]} for t in trig
            if isinstance(t, dict) and isinstance(t.get("type"), str) and isinstance(t.get("value"), str)]


def key(scope, lid):
    return "%s/%s" % (scope, lid)


def content_hash(scope, kind, triggers, card, body):
    """SHA-256 over scope, kind, triggers, card and body, unambiguous (JSON-encoded list)."""
    return hashlib.sha256(json.dumps([scope, kind, normalize_triggers(triggers), card, body],
                                     sort_keys=True).encode("ascii")).hexdigest()


def record_hash(rec):
    return content_hash(rec.get("scope"), rec.get("kind"), rec.get("triggers"), rec.get("card"), rec.get("body"))


def load_ledger(path):
    """"<scope>/<id>" -> sha256 hex. Any problem (missing, bad JSON, too big, bad entry, other format) gives {}."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(_MAX_LEDGER + 1)
        if len(raw) > _MAX_LEDGER:
            return {}
        obj = json.loads(raw.decode("utf-8"))
        if obj.get("format") != FORMAT:
            return {}
        out = {}
        for k, v in obj["approved"].items():
            if not (isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("sha256"), str)
                    and _HEX.fullmatch(v["sha256"])):
                return {}
            out[k] = v["sha256"]
        return out
    except (OSError, ValueError, UnicodeDecodeError, TypeError, KeyError, AttributeError, RecursionError):
        return {}


def is_approved(ledger, rec):
    """rec: a leaf dict with id, scope, kind, triggers, card, body."""
    try:
        return isinstance(ledger, dict) and ledger.get(key(rec["scope"], rec["id"])) == record_hash(rec)
    except (KeyError, TypeError, UnicodeEncodeError):
        return False


def ledger_object(records, how="test"):
    """Ledger dict for the given leaf dicts (used by tests and fixtures, never by serving code)."""
    return {"format": FORMAT, "bootstrap": False,
            "approved": {key(r["scope"], r["id"]): {"sha256": record_hash(r), "how": how,
                                                    "approved_by": "test", "approved_at": "1970-01-01T00:00:00Z"}
                         for r in records}}
