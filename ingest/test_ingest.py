import json, os, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sources as S

FX = os.path.join(HERE, "fixtures")


class T(unittest.TestCase):
    def md(self):
        return S.parse_markdown_file(os.path.join(FX, "INSTR.md"), "INSTR.md", "rule", "org.t", set())

    def test_stable_ids(self):
        a = [l["id"] for l in self.md()]
        b = [l["id"] for l in self.md()]
        self.assertEqual(a, b)
        self.assertEqual(len(a), len(set(a)))
        for i in a:
            self.assertRegex(i, r"^[a-z0-9._-]+$")

    def test_no_leaf_lost(self):
        with open(os.path.join(FX, "INSTR.md")) as f:
            src = f.read()
        ls = self.md()
        self.assertEqual("".join(l["body"] for l in ls), src)
        self.assertEqual(len(ls), 4)  # intro, Top, Sub one, Sub two (fenced # ignored)

    def test_card_cap(self):
        ls = S.parse_memory_folder(os.path.join(FX, "mem"), "MEMORY.md", "org.t", set())
        ls += [S.parse_skill_tree(os.path.join(FX, "skills"), "org.t", set())[0]]
        for l in ls:
            self.assertLessEqual(l["tokens_card"], S.CARD_MAX_TOKENS)
            self.assertNotIn("\n", l["card"])

    def test_memory_pointer(self):
        ls = S.parse_memory_folder(os.path.join(FX, "mem"), "MEMORY.md", "org.t", set())
        self.assertEqual(len(ls), 2)
        self.assertTrue(ls[0]["card"].startswith("[Alpha note]"))
        self.assertEqual(ls[0]["body"], "Alpha body\nmore\n")

    def test_front_matter(self):
        with open(os.path.join(FX, "skills", "alpha", "SKILL.md")) as f:
            meta, end = S.parse_front_matter(f.read())
        self.assertEqual(meta["name"], "alpha-skill")
        self.assertTrue(meta["description"].startswith("Does the alpha"))
        self.assertEqual(end, 4)
        l = S.parse_skill_tree(os.path.join(FX, "skills"), "org.t", set())[0]
        self.assertEqual(l["id"], "skill.alpha-skill")
        self.assertTrue(l["card"].startswith("Does the alpha"))

    def test_tool(self):
        l = S.parse_tools_json(os.path.join(FX, "tools.json"), "org.t", set())[0]
        self.assertEqual(l["card"], "read_file: Read a file from disk.")
        self.assertIn("input_schema", l["body"])

    def test_fields(self):
        l = self.md()[0]
        self.assertEqual((l["status"], l["version"]), ("draft", 1))
        self.assertEqual(l["tokens_body"], S.est_tokens(l["body"]))

    def test_secret_skipped(self):
        self.assertTrue(S.is_secret_file("/x/.env"))
        self.assertTrue(S.is_secret_file("/x/settings.json"))

    def _md(self, text):
        import tempfile
        d = tempfile.mkdtemp()
        f = os.path.join(d, "X.md")
        with open(f, "w") as fh:
            fh.write(text)
        return S.parse_markdown_file(f, "X.md", "rule", "org.t", set())

    def test_weak_heading_rules(self):
        self.assertTrue(S.weak_heading("2026-11-20"))
        self.assertTrue(S.weak_heading("November 20, 2026"))
        self.assertTrue(S.weak_heading("Git commits"))
        self.assertFalse(S.weak_heading("How we write commit messages"))
        self.assertTrue(S.weak_heading("How we write commit messages", dup_count=2))

    def test_card_source_and_first_sentence(self):
        ls = self._md("# 2026-11-20\nDeploy gate merged waves with rollback. Tell after.\n\n"
                      "# How we write commit messages\nOne line.\n\n"
                      "# Notes\nFirst dup.\n\n# Notes\nSecond dup.\n")
        by = {l["id"]: l for l in ls}
        d = by["rule.x.2026-11-20"]
        self.assertEqual(d["card_source"], "heading+first-sentence")
        self.assertEqual(d["card"], "2026-11-20: Deploy gate merged waves with rollback.")
        self.assertEqual(by["rule.x.how-we-write-commit-messages"]["card_source"], "heading")
        self.assertEqual(by["rule.x.how-we-write-commit-messages"]["card"], "How we write commit messages")
        self.assertEqual(by["rule.x.notes"]["card_source"], "heading+first-sentence")
        self.assertIn("Second dup.", by["rule.x.notes-2"]["card"])
        for l in ls:
            self.assertLessEqual(l["tokens_card"], S.CARD_MAX_TOKENS)

    def test_ids_unchanged_by_card_source(self):
        self.assertEqual([l["id"] for l in self.md()], ["rule.instr.intro", "rule.instr.top",
                                                       "rule.instr.sub-one", "rule.instr.sub-two"])

    def test_author_card_source(self):
        ls = S.parse_memory_folder(os.path.join(FX, "mem"), "MEMORY.md", "org.t", set())
        self.assertEqual({l["card_source"] for l in ls}, {"author"})

    # ---- one calibrated estimator, card cap re-checked against it
    def test_estimator_is_the_shared_one(self):
        from ctree import tokens
        self.assertIs(S.est_tokens, tokens.est_tokens)
        self.assertEqual(tokens.est_tokens("x" * 1000), 374)
        self.assertEqual(tokens.est_tokens(""), 0)
        self.assertEqual(tokens.est_tokens("é" * 100), 75)       # bytes, not characters

    def test_long_card_cut_to_cap_in_real_tokens(self):
        for text in ("word " * 200, "é" * 400, "x" * 500):
            c = S.cut_card(text)
            self.assertLessEqual(S.est_tokens(c), S.CARD_MAX_TOKENS)
            self.assertNotIn("\n", c)
        short = "Commit messages: one short subject line plus trailer."
        self.assertEqual(S.cut_card(short), short)

    # ---- author-written "Use when:" cards
    def test_use_when_line_is_the_card(self):
        ls = self._md("# Commit messages\nUse when: you are about to write a commit message.\n\nWrite one short subject line.\n\n"
                      "# Deploys\n\nUse when: shipping a wave to production.\nBody text.\n\n"
                      "# Plain\nNo author line here, just text.\n\n"
                      "# Later\nSome text first.\nUse when: not directly under the heading.\n")
        by = {l["id"]: l for l in ls}
        c = by["rule.x.commit-messages"]
        self.assertEqual((c["card"], c["card_source"]), ("Use when: you are about to write a commit message.", "author"))
        self.assertIn("Use when: you are about", c["body"])             # the line stays in the body
        self.assertEqual(by["rule.x.deploys"]["card"], "Use when: shipping a wave to production.")   # blank line allowed
        self.assertEqual(by["rule.x.deploys"]["card_source"], "author")
        self.assertNotEqual(by["rule.x.plain"]["card_source"], "author")
        self.assertNotEqual(by["rule.x.later"]["card_source"], "author")  # not directly under the heading
        self.assertEqual(c["title"], "Commit messages")
        self.assertEqual("".join(l["body"] for l in ls), "# Commit messages\nUse when: you are about to write a commit message.\n\nWrite one short subject line.\n\n"
                         "# Deploys\n\nUse when: shipping a wave to production.\nBody text.\n\n"
                         "# Plain\nNo author line here, just text.\n\n"
                         "# Later\nSome text first.\nUse when: not directly under the heading.\n")

    def test_use_when_markers_and_empty(self):
        ls = self._md("# A heading here\n**Use when:** you debug the hook.\n\n# Empty one\nUse when:\nMore.\n\n# Other\nuse when: lower case is not the marker.\n")
        by = {l["id"]: l for l in ls}
        self.assertEqual(by["rule.x.a-heading-here"]["card"], "Use when: you debug the hook.")
        self.assertNotEqual(by["rule.x.empty-one"]["card_source"], "author")
        self.assertNotEqual(by["rule.x.other"]["card_source"], "author")


class CardCheck(unittest.TestCase):
    def setUp(self):
        import cardcheck
        self.cc = cardcheck

    def leaf(self, i, card, body, src="heading"):
        return {"id": i, "kind": "rule", "card": card, "body": "# Title\n" + body, "card_source": src}

    def test_lists_missing_author_cards_and_scores_cards(self):
        leaves = [self.leaf("a", "Use when: deploying waves with rollback gates", "Deploy waves through the rollback gate and tell after.", "author"),
                  self.leaf("b", "Pricing caps", "Pay as you go pricing with usage caps and top ups."),
                  self.leaf("c", "Other", "Gardening tomato staking notes for summer beds.")]
        r = self.cc.check(leaves)
        self.assertEqual((r["total"], r["author"]), (3, 1))
        self.assertEqual([i for i, _s in r["no_author"]], ["b", "c"])
        ranks = {i: rk for i, rk, _w in r["scores"]}
        self.assertEqual(ranks["a"], 1)                 # its own words find its own section first
        self.assertEqual(ranks["b"], 1)
        self.assertIsNone(ranks["c"])                   # "Other" shares no words with any body: no result
        self.assertEqual(r["first"], 2)

    def test_card_text_cannot_find_its_section_by_being_in_the_body(self):
        lf = self.leaf("a", "Use when: zebra crossing", "Use when: zebra crossing\nsecond line unrelated stripes.", "author")
        other = self.leaf("b", "Road markings town", "zebra crossing rules about road markings in the town")
        r = self.cc.check([lf, other])
        ranks = {i: rk for i, rk, _w in r["scores"]}
        self.assertNotEqual(ranks["a"], 1)             # the copied line is stripped, so it cannot win by being copied
        self.assertEqual(ranks["b"], 1)

    def test_report_text_and_no_body_text(self):
        import io
        out = io.StringIO()
        self.cc.report(self.cc.check([self.leaf("a", "Deploy waves", "Deploy waves quickly. SECRETBODYWORD")]), out)
        self.assertIn("no author card: a", out.getvalue())
        self.assertNotIn("SECRETBODYWORD", out.getvalue())

    def test_module_runs_from_repo_root(self):
        import subprocess
        r = subprocess.run([sys.executable, "-m", "ingest.cardcheck", "../x"], capture_output=True, text=True,
                           cwd=os.path.dirname(HERE))
        self.assertNotEqual(r.returncode, 0)


class Symlinks(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.out = os.path.join(self.t, "outside.txt")
        with open(self.out, "w") as f:
            f.write("OUTSIDE-SECRET-TEXT")
        self.mem = os.path.join(self.t, "mem")
        os.mkdir(self.mem)

    def test_memory_symlink_to_outside_file_skipped(self):
        with open(os.path.join(self.mem, "MEMORY.md"), "w") as f:
            f.write("- [Linked](notes.md) a pointer\n- [Real](real.md) fine\n")
        os.symlink(self.out, os.path.join(self.mem, "notes.md"))
        with open(os.path.join(self.mem, "real.md"), "w") as f:
            f.write("real body")
        ls = S.parse_memory_folder(self.mem, "MEMORY.md", "org.t", set())
        self.assertEqual(len(ls), 1)
        self.assertNotIn("OUTSIDE", json.dumps(ls))

    def test_symlinked_index_and_skill_skipped(self):
        os.symlink(self.out, os.path.join(self.mem, "MEMORY.md"))
        self.assertEqual(S.parse_memory_folder(self.mem, "MEMORY.md", "org.t", set()), [])
        sk = os.path.join(self.t, "skills", "x")
        os.makedirs(sk)
        os.symlink(self.out, os.path.join(sk, "SKILL.md"))
        self.assertEqual(S.parse_skill_tree(os.path.join(self.t, "skills"), "org.t", set()), [])

    def test_read_text_refuses_outside_root_and_secret_target(self):
        inside = os.path.join(self.mem, "a.md")
        with open(inside, "w") as f:
            f.write("ok")
        self.assertEqual(S.read_text(inside, self.mem), "ok")
        self.assertIsNone(S.read_text(inside, os.path.join(self.t, "elsewhere")))
        env = os.path.join(self.t, ".env")
        with open(env, "w") as f:
            f.write("K=V")
        os.symlink(env, os.path.join(self.mem, "harmless.md"))
        self.assertIsNone(S.read_text(os.path.join(self.mem, "harmless.md"), self.mem))


if __name__ == "__main__":
    unittest.main()
