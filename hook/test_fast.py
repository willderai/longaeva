"""Compiled index, role-bound resident set and tool-time triggers."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import push  # noqa: E402
from ctree import approvals, search  # noqa: E402
from ctree.approve import compile as cc  # noqa: E402
from ctree.compiled import Compiled  # noqa: E402
from ctree.store import Store  # noqa: E402


def leaf(i, body, scope="org.crew.alpha", status="confirmed", card="", triggers=None, kind="rule"):
    return {"id": i, "kind": kind, "scope": scope, "path": ["instructions", i], "card": card or i,
            "body": body, "triggers": triggers or [], "source": "x.md:1-2", "status": status, "version": 1}


LEAVES = [
    leaf("git.commits", "Commit messages are one short subject line plus the attribution trailer. " * 5,
         triggers=[{"type": "command", "value": "git commit"}]),
    leaf("deploy.rules", "Deploy gate merged waves with rollback and tell after. " * 5,
         triggers=[{"type": "file_glob", "value": "deploy/*.sh"}]),
    leaf("memory.pricing", "Pricing is pay as you go per write with top ups and usage caps. " * 4),
    leaf("res.one", "Resident rule one: never push to main. " * 3, card="Never push to main"),
    leaf("res.two", "Resident rule two: write the run row last. " * 3, card="Run row last"),
    leaf("kw.only", "Keyword only trigger text about zebras. " * 3, triggers=[{"type": "keyword", "value": "zebra"}]),
    leaf("draft.secret", "Draft secret deploy text " * 5, status="draft", triggers=[{"type": "file_glob", "value": "deploy/*.sh"}]),
    leaf("other.scope", "Pricing from another team " * 5, scope="org.crew.beta",
         triggers=[{"type": "file_glob", "value": "deploy/*.sh"}]),
    leaf("unapproved", "Never approved text about deploy " * 5, triggers=[{"type": "file_glob", "value": "deploy/*.sh"}]),
]
APPROVED = [l for l in LEAVES if l["id"] != "unapproved"]
GRANTS = ["org.crew.alpha"]


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.lp = os.path.join(self.d, "leaves.jsonl")
        self.ap = os.path.join(self.d, "approved.json")
        self.gp = os.path.join(self.d, "grants.json")
        self.cp = os.path.join(self.d, "compiled.sqlite")
        self.rp = os.path.join(self.d, "resident.txt")
        self.write(LEAVES)
        self.dump(approvals.ledger_object(APPROVED), self.ap)
        self.dump(GRANTS, self.gp)
        self.compile()

    @staticmethod
    def put(path, text):
        with open(path, "w") as f:
            f.write(text)

    @staticmethod
    def dump(obj, path):
        with open(path, "w") as f:
            json.dump(obj, f)

    def write(self, recs):
        with open(self.lp, "w") as f:
            for l in recs:
                f.write(json.dumps(l) + "\n")

    def compile(self):
        return cc.compile_files(self.lp, self.ap, self.gp, self.cp)

    def fast_ok(self):
        c = push.open_compiled(self.lp, GRANTS)
        if c:
            c.close()
        return c is not None


class CompiledIndex(Base):
    def test_same_output_as_slow_path(self):
        prompts = ["pricing pay as you go top ups caps", "please git commit now", "deploy gate merged waves rollback tell after",
                   "resident rule write run row", "zebra", "nothing relevant here at all", "commit trailer subject line pricing caps"]
        files = [[], ["deploy/x.sh"]]
        fast = [push.run({"prompt": p, "files": f}, self.lp, GRANTS) for p in prompts for f in files]
        self.assertTrue(self.fast_ok())
        os.remove(self.cp)
        self.assertFalse(self.fast_ok())
        slow = [push.run({"prompt": p, "files": f}, self.lp, GRANTS) for p in prompts for f in files]
        self.assertEqual(fast, slow)
        self.assertTrue(any(fast))

    def test_compiled_path_does_not_load_the_library(self):
        real = push.load_leaves
        push.load_leaves = lambda *a, **k: (_ for _ in ()).throw(AssertionError("slow path used"))
        try:
            out = push.run({"prompt": "pricing pay as you go top ups caps"}, self.lp, GRANTS)
            self.assertIn("memory.pricing]", out)
            self.assertIn("res.one", push.session_start(self.lp, GRANTS, self._res()))
            self.assertTrue(push.tool_time({"tool_input": {"file_path": "deploy/a.sh"}}, self.lp, GRANTS)[1])
        finally:
            push.load_leaves = real

    def _res(self):
        self.put(self.rp, "res.one\n")
        return self.rp

    def test_scores_equal_the_one_scorer(self):
        st = Store()
        st.load_jsonl(self.lp, approvals.load_ledger(self.ap))
        leaves = st.readable(GRANTS)
        ix, comp = search.Index(leaves), Compiled.open(self.cp, self.lp, self.ap, tuple(GRANTS))
        for q in ("pricing pay as you go", "deploy waves", "run row write resident", "commit subject trailer", "zzz"):
            a = [(l["id"], s, m) for l, s, m in ix.rank(q)]
            b = [(l["id"], s, m) for l, s, m in comp.rank(q)]
            self.assertEqual(a, b, q)
        self.assertEqual([x[0]["id"] for x in ix.rank("pricing", min_terms=1, min_score=1.0, drop={"caps"})],
                         [x[0]["id"] for x in comp.rank("pricing", min_terms=1, min_score=1.0, drop={"caps"})])
        comp.close()

    def test_only_approved_readable_leaves_are_inside(self):
        comp = Compiled.open(self.cp, self.lp, self.ap, tuple(GRANTS))
        for hidden in ("draft.secret", "other.scope", "unapproved"):
            self.assertIsNone(comp.get(hidden), hidden)
        self.assertEqual(comp.n, len(APPROVED) - 2)
        self.assertEqual({l["id"] for l in comp.triggered()}, {"git.commits", "deploy.rules", "kw.only"})
        comp.close()

    def test_stale_inputs_fall_back_to_the_full_check(self):
        q = {"prompt": "pricing pay as you go top ups caps"}
        self.assertIn("memory.pricing]", push.run(q, self.lp, GRANTS))
        # text edited after approval: the compiled file is stale, the slow path does not serve it
        edited = [dict(l, body=l["body"] + " EDITED") if l["id"] == "memory.pricing" else l for l in LEAVES]
        self.write(edited)
        self.assertFalse(self.fast_ok())
        out = push.run(q, self.lp, GRANTS)
        self.assertNotIn("EDITED", out)
        self.assertNotIn("memory.pricing]", out)
        # ledger revoked: stale, nothing served
        self.write(LEAVES)
        self.compile()
        self.assertTrue(self.fast_ok())
        self.dump(approvals.ledger_object([]), self.ap)
        self.assertFalse(self.fast_ok())
        self.assertEqual(push.run(q, self.lp, GRANTS), "")

    def test_different_grants_never_use_the_compiled_file(self):
        self.assertFalse(push.open_compiled(self.lp, ["org.crew.beta"]))
        self.assertFalse(push.open_compiled(self.lp, ["org.crew"]))
        self.assertEqual(push.run({"prompt": "pricing pay as you go"}, self.lp, []), "")
        out = push.run({"prompt": "pricing from another team"}, self.lp, ["org.crew.beta"])
        self.assertNotIn("memory.pricing", out)

    def test_garbage_compiled_file_is_ignored(self):
        self.put(self.cp, "not a database")
        self.assertFalse(self.fast_ok())
        self.assertIn("memory.pricing]", push.run({"prompt": "pricing pay as you go top ups caps"}, self.lp, GRANTS))

    def test_no_pickle(self):
        with open(os.path.join(os.path.dirname(HERE), "ctree", "compiled.py")) as f:
            src = f.read()
        self.assertNotIn("import pickle", src)
        self.assertNotIn("pickle.load", src)


class SessionStart(Base):
    def go(self, **kw):
        return push.session_start(self.lp, GRANTS, self.rp, **kw)

    def test_resident_in_file_order_without_task_text(self):
        self.put(self.rp, "# comment\nres.two\nres.one\nres.two\n")
        out = self.go()
        self.assertLess(out.index("[ctx:res.two]"), out.index("[ctx:res.one]"))
        self.assertEqual(out.count("[ctx:res.two]"), 1)
        self.assertIn("Resident rule one", out)
        self.assertEqual(out, self.go())                           # same bytes every time, so it caches
        self.assertNotRegex(out, r"20\d\d-\d\d")                   # no dates or counts

    def test_hidden_draft_unapproved_unknown_are_skipped_like_missing(self):
        self.put(self.rp, "res.one\ndraft.secret\nother.scope\nunapproved\nno.such\n")
        out = self.go()
        for bad in ("draft.secret", "other.scope", "unapproved", "no.such", "Draft secret", "another team"):
            self.assertNotIn(bad, out, bad)
        self.put(self.rp, "res.one\n")
        self.assertEqual(out, self.go())
        os.remove(self.cp)       # same on the slow path
        self.put(self.rp, "res.one\ndraft.secret\nother.scope\nunapproved\nno.such\n")
        self.assertEqual(out, self.go())

    def test_budget_turns_bodies_into_cards(self):
        self.put(self.rp, "res.one\nres.two\n")
        out = self.go(budget=90)
        self.assertLessEqual(push.est_tokens(out), 90)
        self.assertFalse("Resident rule one" in out and "Resident rule two" in out)   # the second does not fit whole

    def test_no_resident_file_prints_nothing(self):
        self.assertEqual(self.go(), "")

    def test_cli_session_start_and_role(self):
        self.put(self.rp, "res.one\n")
        self.put(os.path.join(self.d, "resident.qa.txt"), "res.two\n")
        base = [sys.executable, "-I", os.path.join(HERE, "push.py"), "--leaves", self.lp, "--session-start"]
        r = subprocess.run(base, input="{}", capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("[ctx:res.one]", r.stdout)
        r = subprocess.run(base + ["--role", "qa"], input='{"source":"startup"}', capture_output=True, text=True)
        self.assertIn("[ctx:res.two]", r.stdout)
        self.assertNotIn("[ctx:res.one]", r.stdout)
        r = subprocess.run(base + ["--role", "../x"], input="{}", capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, ""))


class ToolTime(Base):
    def go(self, tool_input, **kw):
        return push.tool_time({"tool_name": "Read", "tool_input": tool_input}, self.lp, GRANTS, **kw)

    def test_file_glob_fires_on_a_touching_call(self):
        text, ids = self.go({"file_path": "deploy/run.sh"})
        self.assertEqual(ids, ["deploy.rules"])
        self.assertIn("Deploy gate merged waves", text)
        self.assertEqual(self.go({"file_path": "src/app.py"}), ("", []))

    def test_command_fires_on_bash(self):
        text, ids = self.go({"command": "git commit -m x"})
        self.assertEqual(ids, ["git.commits"])
        self.assertEqual(self.go({"command": "git status"}), ("", []))

    def test_keyword_trigger_and_scoring_never_fire(self):
        self.assertEqual(self.go({"command": "echo zebra"}), ("", []))
        self.assertEqual(self.go({"file_path": "zebra.txt"}), ("", []))

    def test_hidden_draft_unapproved_never_pushed(self):
        text, ids = self.go({"file_path": "deploy/run.sh"})
        self.assertEqual(ids, ["deploy.rules"])               # draft.secret, other.scope, unapproved all match the glob
        for bad in ("Draft secret", "another team", "Never approved"):
            self.assertNotIn(bad, text)
        os.remove(self.cp)                                    # slow path agrees
        self.assertEqual(self.go({"file_path": "deploy/run.sh"}), (text, ids))

    def test_seen_ids_are_not_pushed_twice(self):
        self.assertEqual(self.go({"file_path": "deploy/run.sh"}, seen=["deploy.rules"]), ("", []))

    def test_budget(self):
        text, _ = self.go({"file_path": "deploy/run.sh"}, budget=30)
        self.assertLessEqual(push.est_tokens(text), 30)

    def test_bad_payloads(self):
        for p in (None, [], {}, {"tool_input": "x"}, {"tool_input": {}}, {"tool_input": {"file_path": 5}}):
            self.assertEqual(push.tool_time(p, self.lp, GRANTS), ("", []))

    def test_cli_json_output_and_seen_file(self):
        seen = os.path.join(self.d, "seen.txt")
        cmd = [sys.executable, "-I", os.path.join(HERE, "push.py"), "--leaves", self.lp, "--tool-time", "--seen-file", seen]
        inp = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "deploy/a.sh"}})
        r = subprocess.run(cmd, input=inp, capture_output=True, text=True)
        o = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(o["hookEventName"], "PreToolUse")
        self.assertIn("[ctx:deploy.rules]", o["additionalContext"])
        with open(seen) as f:
            self.assertEqual(f.read(), "deploy.rules\n")
        r2 = subprocess.run(cmd, input=inp, capture_output=True, text=True)
        self.assertEqual((r2.returncode, r2.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
