"""Use log and use prior. Standard library only, no model, no network.

The log (data/<profile>/use.jsonl) holds one line per find and per open: time, session id, action, the ids
shown or opened with the scope each one was served from, and, for a find, a salted hash of the query (never
the query text, never leaf text). Counts are kept per (id, scope). A caller's stats are built only from pairs
that are in that caller's readable leaf list, so a count from a scope the caller cannot read never touches its
ranking, the odds shown or anything else, and a hidden item's counts appear nowhere.

The prior: opens per exposure, smoothed toward the caller's own mean, counted only when the open followed a
show in the same session. It applies only after MIN_SESSIONS distinct sessions showed the item, only lifts
(an item shown and ignored does not rise), and the lift is capped at MAX_LIFT, so it reorders near ties but
cannot lift an item with no word match (the factor multiplies a score that is already above zero).
"""
import hashlib
import hmac
import json
import os
import secrets
import time

MIN_SESSIONS = 10      # distinct sessions that showed the item before its use counts at all
SMOOTH = 5.0           # pseudo-exposures at the caller's mean open rate
MAX_LIFT = 0.15        # the prior multiplies a score by at most 1 + MAX_LIFT
LIFT_PER_RATE = 0.5    # lift per unit of (smoothed rate - mean rate), before the cap
MAX_LINE = 100000


def new_session():
    return secrets.token_hex(8)


def load_salt(path):
    """A random per-profile salt kept beside the log (mode 0600). Never printed. '' if it cannot be had."""
    try:
        with open(path, "r") as fh:
            s = fh.read().strip()
        if s:
            return s
    except OSError:
        pass
    try:
        s = secrets.token_hex(16)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(s)
        return s
    except OSError:
        return ""


def query_hash(salt, query):
    return hmac.new(salt.encode("utf-8"), query.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:16]


class UseLog:
    """Append-only writer. Never raises: a log that cannot be written must not break a lookup."""

    def __init__(self, path, session=None, salt=None, clock=time.time):
        self.path = path
        self.session = session or new_session()
        self.salt = load_salt(os.path.join(os.path.dirname(os.path.abspath(path)), "use.salt")) if salt is None else salt
        self.clock = clock

    def write(self, action, leaves, query=None):
        """leaves: the leaf dicts shown (find) or opened (open), in order. Ids, scopes and counts only."""
        if not leaves:
            return
        rec = {"t": int(self.clock()), "s": self.session, "a": action,
               "ids": [lf["id"] for lf in leaves], "sc": [lf["scope"] for lf in leaves]}
        if query is not None:
            rec["q"] = query_hash(self.salt, query)
        try:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")
        except OSError:
            pass


def read_lines(path):
    """Parsed log records in file order; bad lines are skipped."""
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if len(line) > MAX_LINE:
                    continue
                try:
                    d = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if (isinstance(d, dict) and d.get("a") in ("find", "open") and isinstance(d.get("s"), str)
                        and isinstance(d.get("ids"), list) and isinstance(d.get("sc"), list)
                        and len(d["ids"]) == len(d["sc"])
                        and all(isinstance(x, str) for x in d["ids"]) and all(isinstance(x, str) for x in d["sc"])):
                    out.append(d)
    except OSError:
        pass
    return out


class UseStats:
    """Per-caller use counts. Build with UseStats.build(records, leaves): `leaves` is what the caller can read."""

    def __init__(self, exposures, opens, sessions, min_sessions=MIN_SESSIONS):
        self.exposures, self.opens, self.sessions, self.min_sessions = exposures, opens, sessions, min_sessions
        te = sum(exposures.get(k, 0) for k in exposures if len(sessions.get(k, ())) >= min_sessions)
        to = sum(opens.get(k, 0) for k in exposures if len(sessions.get(k, ())) >= min_sessions)
        self.mean = (to / te) if te else 0.0

    @classmethod
    def build(cls, records, leaves, min_sessions=MIN_SESSIONS):
        allowed = {(lf["id"], lf["scope"]) for lf in leaves}   # the served copy of each id only
        exp, opn, ses, pending = {}, {}, {}, {}
        for d in records:
            sid = d["s"]
            for i, sc in zip(d["ids"], d["sc"]):
                k = (i, sc)
                if k not in allowed:
                    continue                      # hidden, draft, other-scope: not counted anywhere
                if d["a"] == "find":
                    exp[k] = exp.get(k, 0) + 1
                    ses.setdefault(k, set()).add(sid)
                    pending[(sid, k)] = pending.get((sid, k), 0) + 1
                elif pending.get((sid, k), 0) > 0:     # an open counts only if the item was shown first
                    pending[(sid, k)] -= 1
                    opn[k] = opn.get(k, 0) + 1
        return cls(exp, opn, ses, min_sessions)

    @classmethod
    def load(cls, path, leaves, min_sessions=MIN_SESSIONS):
        return cls.build(read_lines(path), leaves, min_sessions)

    def odds(self, leaf):
        """(opens, exposures) once the item has enough history, else None."""
        k = (leaf["id"], leaf["scope"])
        if len(self.sessions.get(k, ())) < self.min_sessions:
            return None
        return self.opens.get(k, 0), self.exposures.get(k, 0)

    def factor(self, leaf):
        o = self.odds(leaf)
        if o is None:
            return 1.0
        opens, exp = o
        rate = (opens + SMOOTH * self.mean) / (exp + SMOOTH)
        return 1.0 + min(MAX_LIFT, max(0.0, LIFT_PER_RATE * (rate - self.mean)))
