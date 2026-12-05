import json
import os
import tempfile
import unittest

from ctree import use
from ctree.search import Index
from ctree.server import Ctx, handle
from ctree.use import UseLog, UseStats


def lf(i, card, body, scope="org.a", kind="rule"):
    return {"id": i, "kind": kind, "scope": scope, "path": ["p", i], "card": card, "body": body,
            "tokens_card": 3, "tokens_body": 20, "version": 1, "triggers": [], "source": "", "title": ""}


# a and b tie on the query word "deploy"; c has no match at all
A = lf("a", "Deploy rollback gate", "deploy gate rollback waves tell after")
B = lf("b", "Deploy rollback gate", "deploy gate rollback waves tell after")
C = lf("c", "Gardening", "tomato staking summer beds")
LEAVES = [A, B, C]


def recs(sessions, shown, opened=(), scope="org.a", i0=0):
    """sessions find lines showing `shown` ids; each also opens `opened` ids."""
    out = []
    for n in range(sessions):
        s = "s%d" % (i0 + n)
        out.append({"s": s, "a": "find", "ids": list(shown), "sc": [scope] * len(shown)})
        if opened:
            out.append({"s": s, "a": "open", "ids": list(opened), "sc": [scope] * len(opened)})
    return out


def ids(rank):
    return [x[0]["id"] for x in rank]


def call(ctx, **args):
    r = handle(ctx, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ctx", "arguments": args}})
    return json.dumps(r["result"], sort_keys=True)


class LogTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "use.jsonl")

    def tearDown(self):
        self.d.cleanup()

    def test_find_and_open_lines_hold_ids_only(self):
        log = UseLog(self.path, session="sess1", salt="pepper", clock=lambda: 1000)
        ctx = Ctx(LEAVES, uselog=log)
        call(ctx, action="find", query="deploy ZEBRAQUERY")
        call(ctx, action="open", ids=["a", "nope"])
        with open(self.path) as fh:
            raw = fh.read()
        self.assertNotIn("zebraquery", raw.lower())            # query text is not stored
        for text in ("rollback", "tomato", "staking"):         # nor leaf text
            self.assertNotIn(text, raw)
        lines = [json.loads(x) for x in raw.splitlines()]
        self.assertEqual([x["a"] for x in lines], ["find", "open"])
        self.assertEqual(lines[0]["ids"], ["a", "b"])           # shown ids, in order
        self.assertEqual(lines[0]["sc"], ["org.a", "org.a"])
        self.assertEqual((lines[0]["s"], lines[0]["t"]), ("sess1", 1000))
        self.assertEqual(lines[1]["ids"], ["a"])               # the id that was not found is not logged
        self.assertEqual(len(lines[0]["q"]), 16)
        self.assertNotIn("q", lines[1])

    def test_query_hash_is_salted_and_groups(self):
        a, b = UseLog(self.path, salt="s1"), UseLog(self.path, salt="s2")
        self.assertEqual(use.query_hash("s1", "x y"), use.query_hash("s1", "x y"))
        self.assertNotEqual(use.query_hash("s1", "x y"), use.query_hash("s2", "x y"))
        self.assertNotIn("x y", use.query_hash("s1", "x y"))
        del a, b

    def test_no_results_and_unwritable_log_are_quiet(self):
        ctx = Ctx(LEAVES, uselog=UseLog(self.path, salt="p"))
        call(ctx, action="find", query="zzzz")
        self.assertFalse(os.path.exists(self.path))
        bad = Ctx(LEAVES, uselog=UseLog(os.path.join(self.d.name, "no", "dir", "use.jsonl"), salt="p"))
        self.assertIn("deploy", call(bad, action="find", query="deploy").lower())

    def test_salt_file_created_private_and_reused(self):
        l1 = UseLog(self.path)
        p = os.path.join(self.d.name, "use.salt")
        self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
        self.assertEqual(UseLog(self.path).salt, l1.salt)


class PriorTests(unittest.TestCase):
    def stats(self, records, leaves=LEAVES, ms=10):
        return UseStats.build(records, leaves, ms)

    def test_off_is_byte_identical(self):
        recs_ = recs(30, ["a", "b"], ["b"])
        plain = Ctx(LEAVES)
        # with the prior on but nothing in the log, or with the prior object absent, find is the same bytes
        self.assertEqual(call(plain, action="find", query="deploy"), call(Ctx(LEAVES, use=None), action="find", query="deploy"))
        self.assertEqual(call(plain, action="find", query="deploy"),
                         call(Ctx(LEAVES, use=self.stats([])), action="find", query="deploy"))
        ix = Index(LEAVES)
        self.assertEqual(ix.rank("deploy"), ix.rank("deploy", use=None))
        self.assertNotEqual(call(plain, action="find", query="deploy"),
                            call(Ctx(LEAVES, use=self.stats(recs_)), action="find", query="deploy"))

    def test_opened_after_shown_ranks_higher_on_a_tie(self):
        ix = Index(LEAVES)
        self.assertEqual(ids(ix.rank("deploy")), ["a", "b"])               # tie broken by id
        st = self.stats(recs(20, ["a", "b"], ["b"]))
        self.assertEqual(ids(ix.rank("deploy", use=st)), ["b", "a"])

    def test_shown_and_ignored_does_not_rise_nor_fall_below_the_plain_order(self):
        ix = Index(LEAVES)
        st = self.stats(recs(20, ["a", "b"]))                              # shown 20 times, never opened
        self.assertEqual(ids(ix.rank("deploy", use=st)), ids(ix.rank("deploy")))
        self.assertEqual(st.factor(A), 1.0)

    def test_minimum_sessions(self):
        ix = Index(LEAVES)
        few = self.stats(recs(9, ["a", "b"], ["b"]))
        self.assertEqual(ids(ix.rank("deploy", use=few)), ["a", "b"])      # 9 sessions: no effect
        self.assertIsNone(few.odds(B))
        many = self.stats(recs(10, ["a", "b"], ["b"]))
        self.assertEqual(ids(ix.rank("deploy", use=many)), ["b", "a"])
        self.assertEqual(many.odds(B), (10, 10))
        # many lines from ONE session are not many sessions
        one = self.stats([dict(r, s="same") for r in recs(30, ["a", "b"], ["b"])])
        self.assertIsNone(one.odds(B))
        self.assertEqual(one.factor(B), 1.0)

    def test_cap_and_no_lift_without_a_word_match(self):
        st = self.stats(recs(50, ["a", "b", "c"], ["c"]))
        self.assertLessEqual(st.factor(C), 1 + use.MAX_LIFT + 1e-9)
        ix = Index(LEAVES)
        self.assertEqual(ids(ix.rank("deploy", use=st)), ["a", "b"])        # c never enters for a query it does not match
        self.assertEqual(ix.rank("zebra", use=st), [])
        # a clear score gap beats the cap: the strong match stays first
        strong = lf("s", "Deploy deploy deploy", "deploy deploy deploy deploy deploy")
        weak = lf("w", "Other thing", "deploy once in a long sentence about other topics entirely and more words here")
        both = [strong, weak, C]
        st2 = UseStats.build(recs(40, ["s", "w"], ["w"]), both, 10)
        self.assertEqual(ids(Index(both).rank("deploy", use=st2))[0], "s")

    def test_opens_count_only_after_a_show_in_the_same_session(self):
        records = [{"s": "x%d" % n, "a": "open", "ids": ["b"], "sc": ["org.a"]} for n in range(40)]
        st = self.stats(records + recs(10, ["a", "b"]))
        self.assertEqual(st.odds(B), (0, 10))

    def test_odds_on_find_lines(self):
        st = self.stats(recs(20, ["a", "b"], ["b"]))
        text = json.loads(call(Ctx(LEAVES, use=st), action="find", query="deploy", bodies=False))["content"][0]["text"]
        self.assertIn("b | rule | Deploy rollback gate | 20t | opened 20 of 20", text)
        self.assertIn("a | rule | Deploy rollback gate | 20t | opened 0 of 20", text)
        few = self.stats(recs(3, ["a", "b"], ["b"]))
        text = json.loads(call(Ctx(LEAVES, use=few), action="find", query="deploy", bodies=False))["content"][0]["text"]
        self.assertNotIn("opened", text)


class AccessTests(unittest.TestCase):
    """Use counts are kept per scope; a count from a scope the caller cannot read changes nothing the caller sees."""
    HID = lf("h", "Deploy rollback gate", "deploy gate rollback waves tell after", scope="org.secret")
    A2 = lf("a", "Deploy rollback gate", "deploy gate rollback waves tell after", scope="org.a")
    B2 = lf("b", "Deploy rollback gate", "deploy gate rollback waves tell after", scope="org.a")

    def caller(self, leaves, records, **kw):
        return Ctx(leaves, use=UseStats.build(records, leaves), **kw)

    def test_hidden_scope_counts_change_nothing_for_the_caller(self):
        visible = [self.A2, self.B2]
        mine = recs(12, ["a", "b"], ["a"])
        hidden = recs(60, ["h", "b"], ["h", "b"], scope="org.secret", i0=1000)   # b is shown under the hidden scope too
        hidden_pairs = [{"s": "z%d" % n, "a": "find", "ids": ["b"], "sc": ["org.secret"]} for n in range(50)]
        base = self.caller(visible, mine)
        other = self.caller(visible, mine + hidden + hidden_pairs)
        for args in (dict(action="find", query="deploy"), dict(action="find", query="deploy gate", bodies=False),
                     dict(action="find", query="h"), dict(action="open", ids=["h", "a"])):
            self.assertEqual(call(base, **args), call(other, **args))
        self.assertEqual(base.root, other.root)
        self.assertEqual(base.use.mean, other.use.mean)         # not even the caller's mean rate moves

    def test_hidden_equals_missing_with_use_on(self):
        visible = [self.A2, self.B2]
        hidden_log = recs(40, ["h"], ["h"], scope="org.secret")
        c = self.caller(visible, hidden_log)
        self.assertEqual(call(c, action="find", query="h"), call(Ctx(visible), action="find", query="h"))
        self.assertEqual(call(c, action="open", ids=["h"]), call(Ctx(visible), action="open", ids=["h"]))
        self.assertEqual(call(c, action="find", query="deploy"), call(Ctx(visible), action="find", query="deploy"))
        self.assertNotIn("opened", call(c, action="find", query="deploy"))

    def test_same_id_in_two_scopes_counts_only_the_scope_served(self):
        mine = lf("a", "Deploy rollback gate", "deploy gate rollback waves tell after", scope="org.a")
        other = lf("b", "Deploy rollback gate", "deploy gate rollback waves tell after", scope="org.a")
        # the log has "a" under a scope the caller cannot read: it is not counted for the caller's "a"
        wrong = recs(30, ["a", "b"], ["a"], scope="org.hidden")
        st = UseStats.build(wrong, [mine, other])
        self.assertIsNone(st.odds(mine))
        self.assertEqual(Index([mine, other]).rank("deploy", use=st), Index([mine, other]).rank("deploy"))

    def test_open_of_a_hidden_id_is_not_logged(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "use.jsonl")
            c = Ctx([self.A2], uselog=UseLog(path, salt="p"))
            call(c, action="open", ids=["h"])
            call(c, action="find", query="h")
            self.assertFalse(os.path.exists(path))

    def test_load_reads_the_log_through_the_readable_list(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "use.jsonl")
            with open(path, "w") as f:
                for r in recs(20, ["a", "b"], ["a"]) + recs(20, ["h"], ["h"], scope="org.secret"):
                    f.write(json.dumps(r) + "\n")
                f.write("not json\n")
            st = UseStats.load(path, [self.A2, self.B2])
            self.assertEqual(st.odds(self.A2), (20, 20))
            self.assertNotIn(("h", "org.secret"), st.exposures)

    def test_draft_or_unserved_leaf_counts_are_dropped(self):
        st = UseStats.build(recs(20, ["a", "gone"], ["gone"]), [self.A2])
        self.assertEqual(set(st.exposures), {("a", "org.a")})


if __name__ == "__main__":
    unittest.main()
