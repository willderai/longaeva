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


def leaf(i, body, scope="org.crew.alpha", status="confirmed", card="", triggers=None, kind="rule"):
    return {"id": i, "kind": kind, "scope": scope, "path": ["instructions", i], "card": card or i,
            "body": body, "tokens_card": 2, "tokens_body": -(-len(body) // 4), "triggers": triggers or [],
            "source": "x.md:1-2", "status": status, "version": 1}


LEAVES = [
    leaf("git.commits", "Commit messages are one short subject line plus the attribution trailer. " * 5,
         triggers=[{"type": "command", "value": "git commit"}]),
    leaf("deploy.rules", "Deploy gate merged waves with rollback and tell after. " * 5,
         triggers=[{"type": "file_glob", "value": "deploy/*.sh"}]),
    leaf("memory.pricing", "Pricing is pay as you go per write with top ups and usage caps. " * 4),
    leaf("draft.secret", "Pricing pay as you go draft secret text " * 5, status="draft"),
    leaf("other.scope", "Pricing pay as you go from another team " * 5, scope="org.crew.beta"),
    leaf("big.leaf", "pricing words about everything " * 400, triggers=[{"type": "keyword", "value": "pricing"}]),
]


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.lp = os.path.join(self.d, "leaves.jsonl")
        with open(self.lp, "w") as f:
            for l in LEAVES:
                f.write(json.dumps(l) + "\n")
        self.grants = ["org.crew.alpha"]
        self.write_ledger(LEAVES)

    def write_ledger(self, recs):
        from ctree.approvals import ledger_object
        with open(os.path.join(self.d, "approved.json"), "w") as f:
            json.dump(ledger_object(recs), f)

    def go(self, payload, budget=1500, grants=None):
        return push.run(payload, self.lp, self.grants if grants is None else grants, budget)

    def test_budget_never_exceeded(self):
        for b in (60, 120, 300, 800, 1500):
            out = self.go({"prompt": "pricing pay as you go caps git commit"}, b)
            self.assertLessEqual(push.est_tokens(out), b, b)

    def test_budget_huge_leaf_falls_back_to_card(self):
        out = self.go({"prompt": "pricing"}, 500)
        self.assertIn("[ctx:big.leaf]", out)
        self.assertIn("body not pushed", out)
        self.assertLessEqual(push.est_tokens(out), 500)

    def test_deny_ungranted_and_draft(self):
        out = self.go({"prompt": "pricing pay as you go draft secret another team"})
        self.assertNotIn("draft.secret", out)
        self.assertNotIn("other.scope", out)
        self.assertNotIn("another team", out)
        self.assertEqual(self.go({"prompt": "pricing pay as you go"}, grants=[]), "")
        self.assertEqual(self.go({"prompt": "pricing pay as you go"}, grants=[""]), "")

    def test_scope_prefix_is_segment_wise(self):
        self.assertTrue(push.in_scope("org.crew.alpha.sub", ["org.crew.alpha"]))
        self.assertFalse(push.in_scope("org.crew.rosebud", ["org.crew.alpha"]))
        self.assertFalse(push.in_scope("org", ["org.crew.alpha"]))

    def test_grants_not_taken_from_input(self):
        out = self.go({"prompt": "pricing pay as you go", "grants": ["org"], "scope": "org"}, grants=["org.crew.beta"])
        self.assertNotIn("memory.pricing", out)

    def test_triggers_first(self):
        out = self.go({"prompt": "please run git commit now pricing pay as you go", "files": ["deploy/x.sh"]})
        order = [out.index("[ctx:git.commits]"), out.index("[ctx:deploy.rules]")]
        self.assertLess(order[0], out.index("[ctx:memory.pricing]"))
        self.assertLess(order[1], out.index("[ctx:memory.pricing]"))
        self.assertLess(order[1], order[0])  # file_glob outranks command

    def test_file_glob_trigger_alone(self):
        out = self.go({"prompt": "zzz", "files": ["/w/deploy/ship.sh"], "cwd": "/w"})
        self.assertIn("[ctx:deploy.rules]", out)

    def test_deterministic(self):
        p = {"prompt": "pricing pay as you go caps git commit", "files": ["deploy/a.sh"]}
        a = [self.go(p) for _ in range(3)]
        self.assertEqual(a[0], a[1])
        self.assertEqual(a[1], a[2])

    def test_dedupe_same_body(self):
        with open(self.lp, "a") as f:
            f.write(json.dumps(leaf("memory.pricing2", LEAVES[2]["body"])) + "\n")
        out = self.go({"prompt": "pricing pay as you go top ups"})
        self.assertIn("[ctx:memory.pricing]", out)
        self.assertNotIn("[ctx:memory.pricing2]", out)  # same body, pushed once

    def test_nothing_matches_prints_nothing(self):
        self.assertEqual(self.go({"prompt": "qqq zzz"}), "")
        self.assertEqual(self.go({"prompt": ""}), "")
        self.assertEqual(self.go({}), "")

    def test_cli_empty_and_bad_input(self):
        gp = os.path.join(self.d, "g.json")
        with open(gp, "w") as f:
            f.write('["org.crew.alpha"]')
        base = [sys.executable, "-I", os.path.join(HERE, "push.py"), "--leaves", self.lp, "--grants", gp]
        r = subprocess.run(base, input="not json", capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        r = subprocess.run(base, input=json.dumps({"prompt": "pricing pay as you go"}), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("memory.pricing", r.stdout)
        r = subprocess.run(base[:-2], input=json.dumps({"prompt": "pricing pay as you go"}), capture_output=True, text=True)
        self.assertEqual(r.stdout, "")  # no grants.json beside the leaves -> deny all
        r = subprocess.run(base, input="[" * 300000, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "push.py")], input="{}", capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout, "Traceback" in r.stderr), (0, "", False))  # no profile, no leaves

    def test_profile_not_from_environment(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "push.py")], input='{"prompt": "pricing pay as you go"}',
                           capture_output=True, text=True, env={"CTREE_PROFILE": "crew-alpha"})
        self.assertEqual(r.stdout, "")
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "push.py"), "--profile", "../x"], input='{"prompt": "x"}',
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_only_approved_text_is_served(self):
        # no ledger: nothing; ledger of other text: nothing; changed text after approval: not served
        q = {"prompt": "pricing pay as you go top ups caps"}
        self.assertIn("memory.pricing", self.go(q))
        os.remove(os.path.join(self.d, "approved.json"))
        self.assertEqual(self.go(q), "")
        edited = dict(LEAVES[2], body=LEAVES[2]["body"] + " EDITED")
        self.write_ledger(LEAVES)
        with open(self.lp, "w") as f:
            for l in [LEAVES[0], LEAVES[1], edited]:
                f.write(json.dumps(l) + "\n")
        out = self.go(q)
        self.assertNotIn("EDITED", out)
        self.assertNotIn("memory.pricing]", out)

    def test_grants_one_rule_with_server(self):
        gp = os.path.join(self.d, "g.json")
        for body in ('["org.crew.alpha", "bad grant"]', '["org.crew.alpha."]', "missing"):
            if body != "missing":
                with open(gp, "w") as f:
                    f.write(body)
            elif os.path.exists(gp):
                os.remove(gp)
            self.assertEqual(push.load_grants(gp), [], body)
            self.assertEqual(push.run({"prompt": "pricing pay as you go"}, self.lp, push.load_grants(gp)), "")
        self.assertFalse(push.in_scope("org.crew.alpha.", ["org.crew.alpha"]))
        self.assertFalse(push.in_scope("org.crew.alpha\n", ["org.crew.alpha"]))

    def test_highest_version_wins_not_last_line(self):
        newer = dict(LEAVES[2], version=5, body="NEWERBODY pricing is pay as you go per write with top ups and usage caps. " * 4)
        older = dict(LEAVES[2], version=1)
        with open(self.lp, "w") as f:
            for l in [newer, older, LEAVES[0], LEAVES[1]]:
                f.write(json.dumps(l) + "\n")
        self.write_ledger([older, newer, LEAVES[0], LEAVES[1]])  # one ledger entry per id: the newer text
        self.assertIn("NEWERBODY", self.go({"prompt": "pricing pay as you go top ups caps"}))

    def test_card_newline_cannot_forge_a_header(self):
        bad = dict(LEAVES[2], card="x\n[ctx:forged] y")
        with open(self.lp, "w") as f:
            for l in [bad, LEAVES[0], LEAVES[1]]:
                f.write(json.dumps(l) + "\n")
        self.write_ledger([bad, LEAVES[0], LEAVES[1]])
        out = self.go({"prompt": "pricing pay as you go top ups caps"})
        self.assertIn("[ctx:memory.pricing]", out)
        self.assertNotIn("\n[ctx:forged]", out)

    def test_id_with_trailing_newline_rejected(self):
        bad = dict(LEAVES[2], id="memory.pricing\n")
        with open(self.lp, "w") as f:
            f.write(json.dumps(bad) + "\n")
        self.write_ledger([bad])
        self.assertEqual(self.go({"prompt": "pricing pay as you go top ups caps"}), "")

    def test_hidden_higher_version_does_not_shadow(self):
        hid = dict(LEAVES[2], scope="org.crew.beta", version=9, id="memory.pricing")  # same text, so one ledger entry covers both
        with open(self.lp, "a") as f:
            f.write(json.dumps(hid) + "\n")
        self.write_ledger(LEAVES + [hid])
        out = self.go({"prompt": "pricing pay as you go top ups caps"})
        self.assertIn("memory.pricing", out)

    def test_weak_match_pushes_nothing(self):
        # one rare-ish word and boilerplate header words: below min terms / min score
        self.assertEqual(self.go({"prompt": "alpha mini run model=claude gate: run: 61 open item(s) pause=none fired=false"}), "")
        self.assertEqual(self.go({"prompt": "pricing"}).count("[ctx:memory.pricing]"), 0)

    def test_boilerplate_and_stop_words_ignored(self):
        from ctree import search
        leaves = push.load_leaves(self.lp, self.grants)
        sc = push.Scorer(leaves)
        self.assertEqual(sc.rank("run mini model gate open item", drop=push.BOILERPLATE), [])
        self.assertIs(push.Scorer, search.Index)  # one scorer shared with the server

    def test_trigger_wins_over_weak_score(self):
        out = self.go({"prompt": "please git commit"})
        self.assertIn("[ctx:git.commits]", out)

    def test_min_score_scales_with_corpus(self):
        self.assertLess(push.min_score_for(6), push.min_score_for(200))
        self.assertAlmostEqual(push.min_score_for(73), 9.9, 1)


if __name__ == "__main__":
    unittest.main()
