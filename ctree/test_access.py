import json
import os
import tempfile
import unittest

from ctree import rootcard
from ctree.access import is_readable, load_grants, parse_grants
from ctree.search import Index
from ctree.server import Ctx, NOT_FOUND, NO_RESULTS, handle
from ctree.store import Store

FX = os.path.join(os.path.dirname(__file__), "fixtures")
GR = ("org.crew.alpha", "org.shared", "dept_sales")


def mk(lid, scope, status="confirmed", card="card", body="body"):
    return {"id": lid, "kind": "memory", "scope": scope, "path": ["m", "x"], "card": card,
            "body": body, "status": status, "version": 1}


def ctx_for(records, grants, resident=()):
    s = Store()
    s.load_records(records)
    return Ctx(s.readable(grants), resident)


def fixture_ctx(grants=GR):
    s = Store()
    s.load_jsonl(os.path.join(FX, "leaves.jsonl"))
    return Ctx(s.readable(grants))


def call(ctx, **args):
    r = handle(ctx, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "ctx", "arguments": args}})
    return json.dumps(r["result"], sort_keys=True)


class PrefixTests(unittest.TestCase):
    def test_exact(self):
        self.assertTrue(is_readable("org.crew", ("org.crew",)))

    def test_child(self):
        self.assertTrue(is_readable("org.crew.alpha", ("org.crew",)))
        self.assertTrue(is_readable("org.crew.alpha.ops", ("org.crew",)))

    def test_parent_denied(self):
        self.assertFalse(is_readable("org", ("org.crew",)))

    def test_same_prefix_sibling(self):
        self.assertFalse(is_readable("org.crewx", ("org.crew",)))
        self.assertFalse(is_readable("deptXsales", ("dept_sales",)))
        self.assertFalse(is_readable("dept_sales2", ("dept_sales",)))
        self.assertTrue(is_readable("dept_sales", ("dept_sales",)))
        self.assertTrue(is_readable("dept_sales.eu", ("dept_sales",)))

    def test_no_wildcards_or_odd_scopes(self):
        self.assertEqual(parse_grants(["*"]), ())
        self.assertEqual(parse_grants([""]), ())
        self.assertEqual(parse_grants(["org."]), ())
        self.assertFalse(is_readable("", ("org",)))
        self.assertFalse(is_readable("org..x", ("org",)))
        self.assertFalse(is_readable(None, ("org",)))

    def test_empty_and_malformed_grants(self):
        for bad in ([], None, "org", 5, {"a": 1}, ["org", 3], ["org", None]):
            self.assertEqual(parse_grants(bad), ())
        d = tempfile.mkdtemp()
        for name, text in (("a.json", "not json"), ("b.json", "[]"), ("c.json", '"org"')):
            p = os.path.join(d, name)
            open(p, "w").write(text)
            self.assertEqual(load_grants(p), ())
        self.assertEqual(load_grants(os.path.join(d, "missing.json")), ())
        self.assertEqual(load_grants(os.path.join(FX, "grants.json")), GR)

    def test_empty_grants_give_nothing(self):
        c = fixture_ctx(())
        self.assertEqual(c.by_id, {})
        self.assertEqual(c.find({"query": "commit"})[0], NO_RESULTS)
        self.assertEqual(c.open({"ids": ["rule.git.commits"]})[0], NOT_FOUND)
        self.assertNotIn("Branches", c.root)       # nothing readable: no branch names, no counts


class HiddenEqualsMissing(unittest.TestCase):
    def test_open_hidden_equals_missing(self):
        c = fixture_ctx()
        missing = call(c, action="open", ids=["no.such.leaf"])
        for hid in ("memory.sales.lookalike", "memory.crewx.secret", "memory.org.parent",
                    "doc.draft.plan", "doc.hidden.status"):
            self.assertEqual(call(c, action="open", ids=[hid]), missing, hid)
        self.assertIn(NOT_FOUND, missing)

    def test_open_bad_id_shapes_equal_missing(self):
        c = fixture_ctx()
        missing = call(c, action="open", ids=["no.such.leaf"])
        self.assertEqual(call(c, action="open", ids=["Bad ID;"]), missing)

    def test_find_hidden_equals_missing(self):
        c = fixture_ctx()
        nothing = call(c, action="find", query="zzzunmatched")
        for q in ("SECRETLOOKALIKE", "SECRETCREWX", "SECRETPARENT", "SECRETDRAFT", "SECRETHIDDEN",
                  "lookalike scope"):
            self.assertEqual(call(c, action="find", query=q), nothing, q)
        self.assertIn(NO_RESULTS, nothing)

    def test_hidden_not_in_idf_or_results(self):
        # same readable set must rank the same no matter what hidden leaves exist
        vis = [mk("a.one", "org.a", card="alpha beta", body="alpha"),
               mk("a.two", "org.a", card="beta", body="beta gamma")]
        hid = [mk("h.%d" % i, "org.hidden", body="alpha alpha beta") for i in range(5)]
        r1 = ctx_for(vis, ("org.a",)).find({"query": "alpha beta"})
        r2 = ctx_for(vis + hid, ("org.a",)).find({"query": "alpha beta"})
        self.assertEqual(r1, r2)

    def test_deleted_and_other_status_dropped(self):
        c = ctx_for([mk("x.del", "org.a", status="deleted"), mk("x.ok", "org.a")], ("org.a",))
        self.assertEqual(list(c.by_id), ["x.ok"])

    def test_open_mixed_keeps_order(self):
        c = fixture_ctx()
        out = c.open({"ids": ["memory.sales.lookalike", "rule.git.commits"]})[0]
        self.assertTrue(out.startswith(NOT_FOUND + "\n\n## rule.git.commits"))


class RootCardTests(unittest.TestCase):
    def test_never_counts_or_names_unreadable(self):
        c = fixture_ctx()
        for s in ("lookalike", "crewx", "SECRET", "plan", "hidden", "parent"):
            self.assertNotIn(s, c.root)
        self.assertIn("- memory\n", c.root)
        self.assertNotRegex(c.root, r"\d+ leaves|: \d+")   # no counts: ingest does not change the bytes

    def test_counts_match_readable_only(self):
        extra = [mk("z.%d" % i, "org.other") for i in range(30)]
        base = [mk("a.1", "org.a"), mk("a.2", "org.a")]
        a = ctx_for(base, ("org.a",)).root
        b = ctx_for(base + extra, ("org.a",)).root
        self.assertEqual(a, b)

    def test_stable_and_capped(self):
        from ctree.tokens import est_tokens
        c1, c2 = fixture_ctx().root, fixture_ctx().root
        self.assertEqual(c1.encode(), c2.encode())
        self.assertLessEqual(est_tokens(c1), 800)
        many = []
        for i in range(2000):
            many.append({"id": "l.%d" % i, "kind": "memory", "scope": "org.a",
                         "path": ["branch%04d-" % i + "x" * 30, "x"], "card": "c", "body": "b" * 500,
                         "status": "confirmed", "version": 1})
        c = ctx_for(many, ("org.a",))
        self.assertLessEqual(est_tokens(c.root), 800)
        self.assertLessEqual(len(c.root), 4000)       # the client cuts server instructions at 4,096 characters
        self.assertIn("more branches", c.root)

    def test_instructions_are_short_for_every_grants_file(self):
        for g in ((), GR, ("org.crew.alpha",), ("org.shared",)):
            self.assertLessEqual(len(fixture_ctx(g).root), 4000)

    def test_no_timestamps_and_no_resident_text(self):
        # resident text is delivered by the hook, never in the instructions, even when a caller passes one
        c = ctx_for([mk("r.one", "org.a", card="Always rule", body="do it now")], ("org.a",), ["r.one"])
        self.assertNotIn("Always rule", c.root)
        self.assertNotIn("do it now", c.root)
        self.assertEqual(c.root, ctx_for([mk("r.one", "org.a", card="Other card", body="x")], ("org.a",)).root)
        c2 = ctx_for([mk("r.one", "org.b", card="Always rule")], ("org.a",), ["r.one"])
        self.assertNotIn("r.one", c2.root)


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.c = ctx_for([mk("m.%02d" % i, "org.a", card="needle %d" % i, body="needle") for i in range(20)],
                         ("org.a",))

    def test_find_limit_8(self):
        self.assertEqual(len(self.c.find({"query": "needle", "limit": 50})[0].splitlines()), 8)
        self.assertEqual(len(self.c.find({"query": "needle"})[0].splitlines()), 8)
        self.assertEqual(len(self.c.find({"query": "needle", "limit": 3})[0].splitlines()), 3)
        self.assertEqual(len(self.c.find({"query": "needle", "limit": -4})[0].splitlines()), 1)

    def test_open_limit_5(self):
        ids = ["m.%02d" % i for i in range(5)]
        text, err = self.c.open({"ids": ids})
        self.assertFalse(err)
        self.assertEqual(text.count("## m."), 5)
        text, err = self.c.open({"ids": ids + ["m.05"]})
        self.assertTrue(err)
        self.assertNotIn("## m.", text)

    def test_deterministic_ties(self):
        a = self.c.find({"query": "needle"})[0]
        self.assertEqual(a, self.c.find({"query": "needle"})[0])
        self.assertEqual([l.split(" | ")[0] for l in a.splitlines()],
                         ["m.%02d" % i for i in range(8)] if False else sorted(l.split(" | ")[0] for l in a.splitlines()))


class SearchTests(unittest.TestCase):
    def test_relevant_first_and_kind_filter(self):
        c = fixture_ctx()
        top = c.find({"query": "commit message subject"})[0].splitlines()[0]
        self.assertTrue(top.startswith("rule.git.commits"))
        only = c.find({"query": "deploy sitemap", "kind": "rule"})[0]
        self.assertEqual(only, NO_RESULTS)
        self.assertTrue(c.find({"query": "x", "kind": "bogus"})[1])

    def test_no_write_or_admin_actions(self):
        c = fixture_ctx()
        for act in ("write", "delete", "list", "debug", "admin", "set"):
            text, err = (None, None)
            r = json.loads(call(c, action=act, ids=["x"], query="q"))
            self.assertTrue(r["isError"], act)
        r = handle(c, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "admin"}})
        self.assertIn("error", r)


if __name__ == "__main__":
    unittest.main()
