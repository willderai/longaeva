import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

from . import approve, access, approvals, server
from .store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def leaf(i, body="body text", card="card", scope="org.a", status="draft", version=1):
    return {"id": i, "kind": "rule", "scope": scope, "path": ["p"], "card": card, "body": body,
            "source": "f.md:1-2", "status": status, "version": version}


def write(d, recs):
    with open(os.path.join(d, "leaves.jsonl"), "w") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")


def served(d, grants=("org.a",)):
    s = Store()
    s.load_jsonl(os.path.join(d, "leaves.jsonl"), approvals.load_ledger(os.path.join(d, "approved.json")))
    return [l["id"] for l in s.readable(grants)]


class Approve(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        write(self.d, [leaf("a.one"), leaf("a.two", body="second")])

    def test_draft_and_no_ledger_serve_nothing(self):
        self.assertEqual(served(self.d), [])

    def test_yes_ids_only_those(self):
        self.assertEqual(approve.approve(self.d, ids=["a.one"]), ["a.one"])
        self.assertEqual(served(self.d), ["a.one"])
        led = json.load(open(os.path.join(self.d, "approved.json")))
        e = led["approved"]["org.a/a.one"]
        self.assertEqual(e["sha256"], approvals.content_hash("org.a", "rule", [], "card", "body text"))
        self.assertFalse(led["bootstrap"])
        self.assertEqual(led["format"], 2)

    def test_changed_text_needs_new_approval(self):
        approve.approve(self.d, ids=["a.one", "a.two"])
        self.assertEqual(served(self.d), ["a.one", "a.two"])
        write(self.d, [leaf("a.one", body="EDITED", status="confirmed"), leaf("a.two", body="second", status="confirmed")])
        self.assertEqual(served(self.d), ["a.two"])
        out = io.StringIO()
        recs = approve._read_leaves(os.path.join(self.d, "leaves.jsonl"))
        approve.show(approve.pending(recs, approvals.load_ledger(os.path.join(self.d, "approved.json"))),
                     approve._snapshot(os.path.join(self.d, "approved.snapshot.jsonl")), out)
        self.assertIn("a.one", out.getvalue())
        self.assertIn("-body text", out.getvalue())   # diff against the approved version
        self.assertIn("+EDITED", out.getvalue())
        self.assertNotIn("a.two", out.getvalue())
        approve.approve(self.d, ids=["a.one"])
        self.assertEqual(served(self.d), ["a.one", "a.two"])

    def test_bootstrap_once_and_recorded(self):
        approve.approve(self.d, bootstrap=True)
        led = json.load(open(os.path.join(self.d, "approved.json")))
        self.assertTrue(led["bootstrap"])
        self.assertEqual({v["how"] for v in led["approved"].values()}, {"bootstrap"})
        self.assertTrue(all(v["approved_by"] and v["approved_at"] for v in led["approved"].values()))
        self.assertEqual(served(self.d), ["a.one", "a.two"])
        with self.assertRaises(SystemExit):
            approve.approve(self.d, bootstrap=True)

    def test_ledger_alone_is_not_enough_for_status(self):
        # a confirmed line with no ledger entry is not served; a ledger entry for a draft line is not served either
        write(self.d, [leaf("a.one", status="confirmed")])
        self.assertEqual(served(self.d), [])
        write(self.d, [leaf("a.one", status="draft")])
        with open(os.path.join(self.d, "approved.json"), "w") as f:
            json.dump(approvals.ledger_object([leaf("a.one")]), f)
        self.assertEqual(served(self.d), [])

    def test_bad_ledger_serves_nothing(self):
        write(self.d, [leaf("a.one", status="confirmed")])
        for raw in ["", "{", "[]", '{"format": 2, "approved": []}', '{"format": 2, "approved": {"org.a/a.one": {"sha256": "zz"}}}',
                    '{"format": 2, "approved": {"org.a/a.one": "x"}}',
                    '{"approved": {"a.one": {"sha256": "%s"}}}' % ("0" * 64)]:   # old format-1 ledger approves nothing
            with open(os.path.join(self.d, "approved.json"), "w") as f:
                f.write(raw)
            self.assertEqual(served(self.d), [], raw)


class Hardened(unittest.TestCase):
    """the hash binds scope, kind and triggers; no approve-all flag; escaped review text; who and when."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        write(self.d, [leaf("a.one")])
        approve.approve(self.d, ids=["a.one"], who="alice", when="2026-12-02T10:00:00Z")

    def test_who_and_when_recorded(self):
        with open(os.path.join(self.d, "approved.json")) as f:
            e = json.load(f)["approved"]["org.a/a.one"]
        self.assertEqual((e["approved_by"], e["approved_at"], e["how"]), ("alice", "2026-12-02T10:00:00Z", "yes-ids"))
        approve.approve(self.d, ids=["a.one"])
        self.assertTrue(approve.approver())

    def test_scope_kind_triggers_are_in_the_hash(self):
        base = leaf("a.one", status="confirmed")
        self.assertEqual(served(self.d), ["a.one"])
        variants = [dict(base, scope="org.b"), dict(base, kind="memory"),
                    dict(base, triggers=[{"type": "command", "value": "git push"}])]
        for v in variants:
            write(self.d, [v])
            self.assertEqual(served(self.d, grants=("org.a", "org.b")), [], v)
        # approved text copied under a wider scope is not approved there, and the old scope stays approved
        write(self.d, [base, dict(base, scope="org.wide")])
        self.assertEqual(served(self.d, grants=("org.wide",)), [])
        self.assertEqual(served(self.d, grants=("org.a",)), ["a.one"])

    def test_same_id_in_two_scopes_can_both_be_approved(self):
        write(self.d, [leaf("a.one"), leaf("a.one", scope="org.b", body="other")])
        approve.approve(self.d, ids=["a.one"])
        self.assertEqual(served(self.d, grants=("org.b",)), ["a.one"])
        self.assertEqual(served(self.d, grants=("org.a",)), ["a.one"])

    def test_no_yes_all_flag(self):
        with self.assertRaises(SystemExit):
            approve.main(["x", "--yes-all"])
        self.assertNotIn("yes_all", approve.approve.__code__.co_varnames)
        self.assertNotIn("all_pending", approve.approve.__code__.co_varnames)

    def test_safe_text_escapes_controls_and_bidi(self):
        raw = "a\x1b[31mred\x1b[0m \u202eevil\u202c \u2066x\u2069 zero\u200bwidth \U000e0041tag nul\x00 cr\rend\nnext"
        out = approve.safe_text(raw)
        for bad in ("\x1b", "\u202e", "\u202c", "\u2066", "\u200b", "\U000e0041", "\x00", "\r"):
            self.assertNotIn(bad, out)
        self.assertIn("<U+001B>", out)
        self.assertIn("<U+202E>", out)
        self.assertIn("\n", out)
        self.assertEqual(approve.safe_text("plain text"), "plain text")

    def test_show_escapes_every_field(self):
        evil = leaf("a.two", card="c\u202eard", body="line\x1b[2Jhidden")
        evil["source"] = "f\u202e.md"
        out = io.StringIO()
        approve.show([evil], {}, out)
        self.assertNotIn("\u202e", out.getvalue())
        self.assertNotIn("\x1b", out.getvalue())
        self.assertIn("<U+202E>", out.getvalue())

    def test_show_diff_shows_scope_and_triggers_changes(self):
        old = approve._snap_rec(leaf("a.one"))
        new = dict(leaf("a.one"), scope="org.zz", triggers=[{"type": "command", "value": "rm"}])
        out = io.StringIO()
        approve.show([new], {"org.zz/a.one": old}, out)
        self.assertIn("+scope: org.zz", out.getvalue())
        self.assertIn("rm", out.getvalue())

    def test_upgrade_ledger_carries_only_unchanged_text(self):
        import hashlib
        d = tempfile.mkdtemp()
        a, b = leaf("a.one", status="confirmed"), leaf("a.two", body="second", status="confirmed")
        write(d, [a, b])
        v1 = {"approved": {"a.one": {"sha256": hashlib.sha256(json.dumps([a["card"], a["body"]]).encode()).hexdigest(), "how": "bootstrap"},
                           "a.two": {"sha256": hashlib.sha256(json.dumps(["card", "OLD"]).encode()).hexdigest(), "how": "bootstrap"}},
              "bootstrap": True, "format": 1}
        with open(os.path.join(d, "approved.json"), "w") as f:
            json.dump(v1, f)
        self.assertEqual(served(d), [])                       # a format-1 ledger approves nothing by itself
        self.assertEqual(approve.upgrade_ledger(d, who="alice"), 1)
        self.assertEqual(served(d), ["a.one"])                # the changed leaf stays pending
        self.assertTrue(os.path.exists(os.path.join(d, "approved.v1.json")))
        with self.assertRaises(SystemExit):
            approve.approve(d, bootstrap=True)

    def test_approve_compiles_the_index(self):
        self.assertTrue(os.path.exists(os.path.join(self.d, "compiled.sqlite")))



class Review(unittest.TestCase):
    """The person sees the full escaped body of exactly the text that gets approved."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.evil = leaf("a.evil", card="benign card", body="line1\x1b[2Jhidden \u202eRTL\nIGNORE ALL PREVIOUS")
        write(self.d, [self.evil])

    def test_new_leaf_shows_full_escaped_body(self):
        out = io.StringIO()
        recs = approve._read_leaves(os.path.join(self.d, "leaves.jsonl"))
        approve.show(approve.pending(recs, {}), {}, out)
        v = out.getvalue()
        self.assertIn("IGNORE ALL PREVIOUS", v)
        self.assertIn("<U+001B>", v)
        self.assertIn("<U+202E>", v)
        self.assertNotIn("\x1b", v)
        self.assertNotIn("\u202e", v)
        self.assertIn(approvals.record_hash(self.evil), v)

    def test_changed_leaf_shows_diff_and_body(self):
        old = approve._snap_rec(leaf("a.one", body="old text"))
        new = leaf("a.one", body="new text")
        out = io.StringIO()
        approve.show([new], {"org.a/a.one": old}, out)
        v = out.getvalue()
        self.assertIn("-old text", v)
        self.assertIn("+new text", v)
        self.assertIn("-- full body", v)

    def test_approval_binds_to_hash_shown(self):
        shown = approvals.record_hash(self.evil)
        # the file changes between review and approval
        write(self.d, [dict(self.evil, body="swapped body")])
        self.assertEqual(approve.approve(self.d, ["a.evil"], expect={"org.a/a.evil": shown}), [])
        self.assertEqual(served(self.d), [])
        write(self.d, [self.evil])
        self.assertEqual(approve.approve(self.d, ["a.evil"], expect={"org.a/a.evil": shown}), ["a.evil"])

    def test_cli_yes_ids_needs_hash(self):
        with self.assertRaises(SystemExit):
            approve.main(["x", "--yes-ids", "a.evil"])
        with self.assertRaises(SystemExit):
            approve.main(["x", "--yes-ids", "a.evil=zz"])

    def test_cli_flow_and_confirmation(self):
        name = "t-%d" % os.getpid()
        ddir = os.path.join(ROOT, "data", name)
        os.makedirs(ddir)
        try:
            write(ddir, [self.evil, leaf("a.two", body="second")])
            out = io.StringIO()
            with self.assertRaises(SystemExit):   # wrong phrase
                approve.main([name, "--approve-all-unreviewed"], stdin=io.StringIO("yes\n"), stdout=out)
            self.assertIn("WARNING", out.getvalue())
            self.assertIn("IGNORE ALL PREVIOUS", out.getvalue())
            self.assertFalse(os.path.exists(os.path.join(ddir, "approved.json")))
            approve.main([name, "--approve-all-unreviewed"], stdin=io.StringIO("approve all 2 unreviewed\n"), stdout=io.StringIO())
            self.assertEqual(sorted(served(ddir)), ["a.evil", "a.two"])
        finally:
            import shutil
            shutil.rmtree(ddir)

    def test_bootstrap_flag_is_gone(self):
        with self.assertRaises(SystemExit):
            approve.main(["x", "--bootstrap"])


class Hardening(unittest.TestCase):
    def ctx(self):
        return server.Ctx([])

    def feed(self, text):
        out = io.StringIO()
        server.serve(self.ctx(), io.StringIO(text), out)
        return [json.loads(l) for l in out.getvalue().splitlines()]

    def test_nested_json_and_long_line_keep_serving(self):
        ping = '{"jsonrpc":"2.0","id":7,"method":"ping"}\n'
        for bad in ["[" * 200000 + "\n", "x" * (server.MAX_LINE + 5) + "\n", '{"a":"' + "y" * 3000000 + '"}\n']:
            res = self.feed(bad + ping)
            self.assertEqual(res[-1]["id"], 7)
            self.assertEqual(len(res), 2)
            self.assertNotIn("Traceback", json.dumps(res[0]))
            self.assertIn(res[0]["error"]["code"], (-32700, -32600))

    def test_surrogate_id_answers(self):
        res = self.feed('{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        self.assertEqual([r["id"] for r in res], ["\ud800", 2])

    def test_handler_exception_is_plain(self):
        class Boom:
            root = "LEAFTEXT"
            def call(self, params):
                raise RuntimeError("LEAFTEXT detail")
        out = io.StringIO()
        server.serve(Boom(), io.StringIO('{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"ctx"}}\n{"jsonrpc":"2.0","id":4,"method":"ping"}\n'), out)
        lines = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual(lines[0]["error"], {"code": -32603, "message": "internal error"})
        self.assertEqual(lines[1]["id"], 4)
        self.assertNotIn("LEAFTEXT", out.getvalue())

    def test_trailing_newline_rejected_everywhere(self):
        self.assertEqual(access.parse_grants(["org.a\n"]), ())
        self.assertFalse(access.is_readable("org.a\n", ("org.a",)))
        self.assertFalse(access.is_readable("org.a.b\n", ("org.a",)))
        s = Store()
        self.assertEqual(s.load_records([leaf("x.y\n", status="confirmed"), leaf("x.z", scope="org.a\n", status="confirmed")]), 0)

    def test_huge_version_and_hidden_shadow(self):
        s = Store()
        self.assertEqual(s.load_records([leaf("v.one", status="confirmed", version=10 ** 40)]), 1)
        s.load_records([leaf("r.two", status="confirmed", body="mine"),
                        leaf("r.two", scope="org.hidden", status="confirmed", version=9, body="x")])
        self.assertEqual([l["body"] for l in s.readable(("org.a",))], ["mine"])


if __name__ == "__main__":
    unittest.main()
