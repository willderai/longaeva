"""One-call lookup, exact-name map, shared token estimator."""
import json
import os
import re
import unittest

from ctree import server, tokens
from ctree.search import Index
from ctree.server import BODY_BUDGET, NO_RESULTS, NOT_FOUND, WIN_RATIO, Ctx
from ctree.store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def mk(lid, scope="org.a", card="card", body="body", status="confirmed", source="", title="", kind="memory"):
    return {"id": lid, "kind": kind, "scope": scope, "path": ["m", lid], "card": card, "body": body,
            "status": status, "version": 1, "source": source, "title": title}


def ctx_for(records, grants=("org.a",)):
    s = Store()
    s.load_records(records)
    return Ctx(s.readable(grants))


WIN = [mk("pricing.main", card="Pricing pay as you go per write", body="pricing pay as you go per write with top ups and usage caps"),
       mk("deploy.main", card="Deploy gate", body="deploy gate merged waves rollback tell after"),
       mk("garden.main", card="Gardening", body="tomato staking and summer beds")]


class OneCallFind(unittest.TestCase):
    def test_clear_winner_body_is_included_and_named(self):
        text, err = ctx_for(WIN).find({"query": "pricing pay as you go caps"})
        self.assertFalse(err)
        self.assertIn("Body included: pricing.main", text)
        self.assertIn("with top ups and usage caps", text)
        self.assertEqual(text.count("Body included:"), 1)
        self.assertTrue(text.splitlines()[0].startswith("pricing.main | memory | Pricing"))    # cards still come first

    def test_no_clear_winner_no_body(self):
        two = [mk("a.one", card="needle alpha", body="needle alpha text"), mk("b.one", card="needle alpha", body="needle alpha text")]
        text, _ = ctx_for(two).find({"query": "needle alpha"})
        self.assertNotIn("Body included", text)
        self.assertNotIn("alpha text", text)

    def test_margin_is_a_ratio_of_the_top_two_scores(self):
        recs = [mk("c.top", card="zebra stripes pattern", body="zebra stripes crossing"), mk("c.next", card="zebra", body="zebra herd grass " * 3),
                mk("c.fill1", body="grass"), mk("c.fill2", body="water")]
        ctx = ctx_for(recs)
        ranked = Index(ctx.by_id.values()).rank("zebra stripes")
        ratio = ranked[0][1] / ranked[1][1]
        self.assertGreater(ratio, 1.0)
        old = server.WIN_RATIO
        try:
            server.WIN_RATIO = ratio * 0.99
            self.assertIn("Body included: c.top", ctx.find({"query": "zebra stripes"})[0])
            server.WIN_RATIO = ratio * 1.01
            self.assertNotIn("Body included", ctx.find({"query": "zebra stripes"})[0])
        finally:
            server.WIN_RATIO = old
        self.assertEqual(WIN_RATIO, 1.5)

    def test_single_weak_match_on_a_multiword_query_is_not_a_winner(self):
        text, _ = ctx_for(WIN).find({"query": "pricing zzzmissing qqqmissing"})
        self.assertNotIn("Body included", text)       # only one of the query's words matched

    def test_body_over_budget_is_not_included_and_says_so(self):
        big = [mk("big.one", card="Huge note about kiwis", body="kiwis " * 2500), mk("small.one", body="something else")]
        self.assertGreater(tokens.est_tokens(big[0]["body"]), BODY_BUDGET)
        text, _ = ctx_for(big).find({"query": "huge kiwis note"})
        self.assertIn("No body included: big.one", text)
        self.assertNotIn("kiwis kiwis", text)
        self.assertLess(tokens.est_tokens(text), 120)

    def test_budget_edge(self):
        edge = mk("edge.one", card="edge case", body="word " * 400)
        n = tokens.est_tokens(edge["body"])
        old = server.BODY_BUDGET
        try:
            server.BODY_BUDGET = n
            self.assertIn("Body included: edge.one", ctx_for([edge, mk("o.o", body="x")]).find({"query": "edge case word"})[0])
            server.BODY_BUDGET = n - 1
            self.assertIn("No body included: edge.one", ctx_for([edge, mk("o.o", body="x")]).find({"query": "edge case word"})[0])
        finally:
            server.BODY_BUDGET = old

    def test_bodies_false_turns_it_off(self):
        ctx = ctx_for(WIN)
        on = ctx.find({"query": "pricing pay as you go caps"})[0]
        off = ctx.find({"query": "pricing pay as you go caps", "bodies": False})[0]
        self.assertIn("Body included", on)
        self.assertNotIn("Body included", off)
        self.assertNotIn("usage caps", off)
        self.assertEqual(on.split("\n\n")[0], off)         # same cards either way
        self.assertIn("Body included", ctx.find({"query": "pricing pay as you go caps", "bodies": "no"})[0])  # only a real false

    def test_schema_has_bodies_flag_and_stays_small(self):
        props = server.TOOL["inputSchema"]["properties"]
        self.assertEqual(props["bodies"], {"type": "boolean"})
        self.assertLessEqual(tokens.est_tokens(json.dumps(server.TOOL, separators=(",", ":"))), 220)

    def test_hidden_best_match_never_gives_a_body(self):
        vis = [mk("v.one", card="alpha beta", body="alpha beta gamma"), mk("v.two", body="beta delta")]
        hid = [mk("h.one", scope="org.hidden", card="alpha beta alpha beta", body="alpha beta SECRETHIDDEN alpha beta alpha"),
               mk("d.one", status="draft", card="alpha beta alpha", body="alpha beta SECRETDRAFT")]
        a = ctx_for(vis).find({"query": "alpha beta"})
        b = ctx_for(vis + hid).find({"query": "alpha beta"})
        self.assertEqual(a, b)
        self.assertNotIn("SECRET", b[0])

    def test_find_tool_reply_over_the_wire(self):
        r = server.handle(ctx_for(WIN), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "ctx", "arguments": {"action": "find", "query": "pricing caps", "bodies": False}}})
        self.assertNotIn("Body included", r["result"]["content"][0]["text"])


NAMED = [mk("memory.pricing", card="Pricing is pay as you go", body="pricing body", source="memory/pricing.md:1-5", title="Pricing"),
         mk("rule.a.one", kind="rule", card="First rule", body="alpha rule", source="CLAUDE.md:1-9", title="Git commits"),
         mk("rule.a.two", kind="rule", card="Second rule", body="beta rule", source="CLAUDE.md:10-20", title="Deploys"),
         mk("rule.noise", kind="rule", card="Commits and deploys and pricing", body="git commits git commits pricing deploys " * 5),
         mk("hid.title", scope="org.hidden", card="Hidden card", body="SECRETHIDDEN", source="secret/HIDDEN.md:1-2", title="Hidden title"),
         mk("draft.title", status="draft", card="Draft card", body="SECRETDRAFT", source="draft.md:1-2", title="Draft title")]


class ExactNames(unittest.TestCase):
    def setUp(self):
        self.c = ctx_for(NAMED)

    def first_id(self, q, **kw):
        text, _ = self.c.find(dict(query=q, **kw))
        return text.splitlines()[0].split(" | ")[0]

    def test_exact_id_goes_first_and_wins_the_body(self):
        text, _ = self.c.find({"query": "memory.pricing"})
        self.assertTrue(text.startswith("memory.pricing | "))
        self.assertIn("Body included: memory.pricing (", text)
        self.assertIn("exact name", text)

    def test_exact_title_goes_first_ahead_of_a_better_scoring_noise_leaf(self):
        self.assertEqual(self.first_id("Git commits"), "rule.a.one")
        self.assertEqual(self.first_id("  git   COMMITS "), "rule.a.one")      # case and spacing do not matter
        # without the map the noise leaf would win this query
        self.assertEqual(Index(self.c.by_id.values()).rank("Git commits")[0][0]["id"], "rule.noise")

    def test_exact_card_text_works_as_a_title(self):
        self.assertEqual(self.first_id("Pricing is pay as you go"), "memory.pricing")

    def test_exact_file_name_lists_that_files_leaves_first_no_body(self):
        text, _ = self.c.find({"query": "CLAUDE.md"})
        ids = [l.split(" | ")[0] for l in text.splitlines()[:2]]
        self.assertEqual(ids, ["rule.a.one", "rule.a.two"])
        self.assertNotIn("Body included", text)                             # two leaves: not one clear answer
        self.assertEqual(self.first_id("memory/pricing.md"), "memory.pricing")
        self.assertEqual(self.first_id("pricing.md"), "memory.pricing")

    def test_kind_filter_applies_to_the_exact_hit(self):
        self.assertEqual(self.c.find({"query": "memory.pricing", "kind": "rule"})[0].splitlines()[0].split(" | ")[0] == "memory.pricing", False)

    def test_open_by_exact_id_file_name_or_title(self):
        self.assertEqual(self.c.open({"ids": ["memory.pricing"]})[0], "## memory.pricing\npricing body")
        self.assertEqual(self.c.open({"ids": ["Pricing"]})[0], "## memory.pricing\npricing body")
        self.assertEqual(self.c.open({"ids": ["Deploys"]})[0], "## rule.a.two\nbeta rule")
        out = self.c.open({"ids": ["CLAUDE.md"]})[0]
        self.assertTrue(out.startswith("ambiguous: 2 matches"))
        self.assertIn("rule.a.one rule.a.two", out)
        self.assertNotIn("alpha rule", out)                                 # ambiguity opens nothing

    def test_hidden_draft_and_unknown_names_all_answer_alike(self):
        miss_find = self.c.find({"query": "zzzqqq"})
        miss_open = self.c.open({"ids": ["zzzqqq"]})
        self.assertEqual(miss_find, (NO_RESULTS, False))
        for name in ("hid.title", "Hidden title", "HIDDEN.md", "secret/HIDDEN.md", "Hidden card",
                     "draft.title", "Draft title", "draft.md", "Draft card"):
            self.assertEqual(self.c.open({"ids": [name]}), (NOT_FOUND, False), name)
            text, _ = self.c.find({"query": name})
            self.assertNotIn("SECRET", text, name)
            self.assertNotIn("hid.title", text)
            self.assertNotIn("draft.title", text)
        for name in ("hid.title", "Hidden title", "HIDDEN.md"):
            self.assertEqual(self.c.find({"query": name}), miss_find, name)
        self.assertEqual(self.c.open({"ids": ["Hidden title"]}), self.c.open({"ids": ["no such name"]}))

    def test_same_title_in_an_unreadable_scope_is_not_a_match(self):
        recs = [mk("pub.one", title="Shared title", card="pub card", body="public"),
                mk("priv.one", scope="org.private", title="Shared title", card="priv card", body="PRIVATE")]
        c = ctx_for(recs)
        self.assertEqual(c.open({"ids": ["Shared title"]})[0], "## pub.one\npublic")      # not "ambiguous": nothing is revealed
        self.assertNotIn("PRIVATE", c.find({"query": "Shared title"})[0])

    def test_name_lookup_is_bounded(self):
        self.assertEqual(self.c.names.lookup("x" * 1000), [])
        self.assertEqual(self.c.names.lookup(""), [])
        self.assertEqual(self.c.names.lookup(None), [])


class Estimator(unittest.TestCase):
    def test_constant_and_rounding(self):
        self.assertEqual(tokens.TOKENS_PER_BYTE, 0.374)
        self.assertEqual(tokens.est_tokens("a" * 100), 38)      # 37.4 rounds up
        self.assertEqual(tokens.est_tokens("é" * 50), 38)       # 100 bytes
        self.assertEqual(tokens.est_tokens("\ud800"), 1)        # a lone surrogate must not raise

    def test_no_other_chars_per_four_estimator_in_the_code(self):
        bad = re.compile(r"len\([^)]*\)\)?\s*//?\s*4\b|ceil\(len\(|\)\s*//\s*4\b")
        for d in ("ctree", "hook", "ingest"):
            for dp, _dn, fns in os.walk(os.path.join(ROOT, d)):
                for fn in fns:
                    if not fn.endswith(".py") or fn.startswith("test_") or fn == "tokens.py":
                        continue
                    with open(os.path.join(dp, fn)) as f:
                        for n, line in enumerate(f, 1):
                            code = line.split("#")[0]
                            self.assertIsNone(bad.search(code), "%s/%s:%d %s" % (d, fn, n, line.strip()))

    def test_root_card_and_store_use_it(self):
        s = Store()
        s.load_records([mk("t.one", card="c" * 40, body="b" * 100)])
        lf = s.readable(("org.a",))[0]
        self.assertEqual((lf["tokens_card"], lf["tokens_body"]), (tokens.est_tokens("c" * 40), tokens.est_tokens("b" * 100)))


if __name__ == "__main__":
    unittest.main()
