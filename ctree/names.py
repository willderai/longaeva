"""Exact-name map: id, file name, title (and card text) to leaves, by dictionary lookup.

Built only from leaves the caller may already read, so a hidden, draft or unapproved leaf is not in
it and an exact lookup of its name answers like a missing one. Used by find and open before scoring.
"""
import re

_SRC_LINES = re.compile(r":\d+-\d+$")
MAX_NAME = 200


def norm(text):
    return " ".join(text.lower().split())


def source_file(source):
    """'dir/File.md:12-30' -> 'dir/File.md'; '' when there is none."""
    return _SRC_LINES.sub("", source) if isinstance(source, str) else ""


class NameMap:
    def __init__(self, leaves):
        self.ids = {}       # normalised id -> leaf id
        self.files = {}     # normalised file name or path -> [leaf ids]
        self.titles = {}    # normalised title or card -> [leaf ids]
        for lf in sorted(leaves, key=lambda l: l["id"]):
            self.ids[norm(lf["id"])] = lf["id"]
            f = source_file(lf.get("source", ""))
            if f:
                for k in {norm(f), norm(f.rsplit("/", 1)[-1])}:
                    self.files.setdefault(k, []).append(lf["id"])
            for t in (lf.get("title"), lf["card"]):
                if isinstance(t, str) and t.strip():
                    ids = self.titles.setdefault(norm(t), [])
                    if lf["id"] not in ids:
                        ids.append(lf["id"])

    def lookup(self, name):
        """Leaf ids that name exactly, best kind of match first: one id, else the file's leaves,
        else the leaves titled so. [] when nothing matches."""
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
            return []
        k = norm(name)
        if k in self.ids:
            return [self.ids[k]]
        out = []
        for table in (self.files, self.titles):
            for lid in table.get(k, ()):
                if lid not in out:
                    out.append(lid)
        return out
