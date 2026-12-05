"""Access check. Hard-coded, deny by default. No wildcard, no override, no env switch."""
import json
import re

_SCOPE_RE = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*")
_MAX_GRANT_FILE = 65536


def parse_grants(obj):
    """A list of scope-prefix strings (or {"grants": [...]}). Anything else, or any bad
    entry, gives () which means nothing is readable."""
    if isinstance(obj, dict) and set(obj) == {"grants"}:
        obj = obj["grants"]
    if not isinstance(obj, list):
        return ()
    for g in obj:
        if not (isinstance(g, str) and _SCOPE_RE.fullmatch(g)):
            return ()
    return tuple(obj)


def load_grants(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(_MAX_GRANT_FILE + 1)
        if len(raw) > _MAX_GRANT_FILE:
            return ()
        return parse_grants(json.loads(raw.decode("utf-8")))
    except (OSError, ValueError, UnicodeDecodeError, TypeError, RecursionError):
        return ()


def is_readable(scope, grants):
    if not (isinstance(scope, str) and _SCOPE_RE.fullmatch(scope)):
        return False
    for g in grants:
        if scope == g or scope.startswith(g + "."):
            return True
    return False
