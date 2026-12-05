import json, os, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
import sources as S
import build as B
from ctree.store import KINDS, Store


def put(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)
    return p


class Kinds(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.r = self.d.name

    def tearDown(self):
        self.d.cleanup()

    def test_store_knows_the_new_kinds(self):
        for k in ("prompt", "agent", "command"):
            self.assertIn(k, KINDS)

    def test_agent_card_is_the_description(self):
        put(self.r, "agents/critic.md", "---\nname: critic-x\ndescription: Checks the maths of a paper. Use with a lead.\ntools: Read, Grep\nmodel: sonnet\n---\n\nYou are the critic.\n")
        put(self.r, "agents/bare.md", "# Bare agent\nDoes one thing well. More text.\n")
        put(self.r, "agents/notes.txt", "ignored")
        ls = S.parse_agent_dir(os.path.join(self.r, "agents"), "org.t.agents", set())
        by = {l["id"]: l for l in ls}
        self.assertEqual(sorted(by), ["agent.bare", "agent.critic-x"])
        c = by["agent.critic-x"]
        self.assertEqual((c["kind"], c["card"], c["card_source"]), ("agent", "Checks the maths of a paper. Use with a lead.", "author"))
        self.assertIn("model: sonnet", c["body"])                 # the body is the whole file, front matter included
        self.assertEqual(by["agent.bare"]["card"], "Bare agent: Does one thing well.")
        self.assertEqual(by["agent.bare"]["card_source"], "heading+first-sentence")
        self.assertEqual(c["status"], "draft")

    def test_command_card_description_or_heading_sentence(self):
        put(self.r, "plugins/p1/commands/deploy.md", "---\ndescription: Deploy to Vercel\n---\nRun the deploy.\n")
        put(self.r, "plugins/p1/commands/plain.md", "# Plain command\nDo the plain thing. Then stop.\n")
        put(self.r, "plugins/p1/1.2.3/commands/deploy.md", "---\ndescription: Old copy\n---\nx\n")
        put(self.r, "plugins/p2/src/commands/hidden.md", "build copy\n")
        put(self.r, "plugins/p2/node_modules/x/commands/hidden2.md", "nope\n")
        ls = S.parse_command_tree(os.path.join(self.r, "plugins"), "org.t.commands", set())
        by = {l["id"]: l for l in ls}
        self.assertEqual(sorted(by), ["command.p1-deploy", "command.p1-plain"])    # one copy per name, no src or node_modules
        self.assertEqual((by["command.p1-deploy"]["card"], by["command.p1-deploy"]["card_source"]), ("Deploy to Vercel", "author"))
        self.assertEqual(by["command.p1-plain"]["card"], "Plain command: Do the plain thing.")
        self.assertEqual(by["command.p1-plain"]["card_source"], "heading+first-sentence")
        self.assertEqual(by["command.p1-deploy"]["title"], "p1:deploy")

    def test_own_commands_folder_has_no_owner(self):
        put(self.r, "commands/ship.md", "---\ndescription: Ship it\n---\nGo.\n")
        ls = S.parse_command_tree(os.path.join(self.r, "commands"), "org.t.commands", set())
        self.assertEqual([l["id"] for l in ls], ["command.ship"])

    def test_prompts_one_leaf_per_section_with_heading_and_sentence(self):
        p = put(self.r, "sched.md", "# Schedule\nIntro line.\n\n### Backlog driver\nPass one. Then two.\n\n### Evening note\nWrite the note.\n")
        ls = S.parse_prompt_file(p, "sched.md", "org.t.prompts", set())
        self.assertTrue(all(l["kind"] == "prompt" for l in ls))
        by = {l["title"]: l for l in ls}
        self.assertEqual(by["Backlog driver"]["card"], "Backlog driver: Pass one.")
        self.assertEqual(by["Evening note"]["card_source"], "heading+first-sentence")
        self.assertEqual("".join(l["body"] for l in ls), open(p).read())    # nothing lost
        q = put(self.r, "one.md", "---\ndescription: Weekly digest prompt\n---\nWrite the digest.\n")
        one = S.parse_prompt_file(q, "one.md", "org.t.prompts", set())
        self.assertEqual((len(one), one[0]["card"], one[0]["card_source"]), (1, "Weekly digest prompt", "author"))

    def test_tool_definitions_card_and_full_body(self):
        p = put(self.r, "tools.json", json.dumps({"tools": [
            {"name": "Search", "description": "Search the web. Returns links.", "input_schema": {"type": "object"}}]}))
        (t,) = S.parse_tools_json(p, "org.t.tools", set())
        self.assertEqual(t["card"], "Search: Search the web.")
        self.assertIn('"input_schema"', t["body"])
        self.assertNotIn("cards_only", t)

    def test_plain_list_of_tool_names_is_cards_only(self):
        p = put(self.r, "names.json", json.dumps(["Bash", "mcp__clerk__list_users", "Bash"]))
        ls = S.parse_tools_json(p, "org.t.tools", set())
        self.assertEqual([l["id"] for l in ls], ["tool.bash", "tool.mcp-clerk-list-users", "tool.bash-2"])
        self.assertTrue(all(l.get("cards_only") for l in ls))
        self.assertEqual(ls[0]["card"], "Bash")
        self.assertIn("list_users (MCP tool, server clerk)", ls[1]["card"])

    def test_tool_names_from_init_list_read_names_only(self):
        p = put(self.r, "init.json", json.dumps([{"init": {"cwd": "/private/path", "env": {"K": "SECRETVALUE"},
                                                          "tools": ["Read", "mcp__x__y"], "mcp_servers": [{"name": "srv", "status": "ok"}]}}]))
        ls = S.parse_tool_names(p, "org.t.tools", set())
        self.assertEqual(len(ls), 3)
        blob = json.dumps(ls)
        self.assertNotIn("SECRETVALUE", blob)
        self.assertNotIn("/private/path", blob)
        self.assertEqual({l["card_source"] for l in ls}, {"name"})
        self.assertIn("srv (MCP server)", [l["card"] for l in ls])

    def test_build_reads_the_new_source_kinds_as_drafts(self):
        put(self.r, "agents/a.md", "---\nname: a\ndescription: An agent.\n---\nbody\n")
        put(self.r, "commands/c.md", "---\ndescription: A command.\n---\nbody\n")
        put(self.r, "s.md", "### P one\nDo it.\n")
        put(self.r, "init.json", json.dumps([{"init": {"tools": ["Read"]}}]))
        prof = {"name": "t", "sources": [
            {"path": os.path.join(self.r, "agents"), "kind": "agents", "scope": "org.t"},
            {"path": os.path.join(self.r, "commands"), "kind": "commands", "scope": "org.t"},
            {"path": os.path.join(self.r, "s.md"), "kind": "prompts", "scope": "org.t"},
            {"path": os.path.join(self.r, "init.json"), "kind": "tool_names", "scope": "org.t"}]}
        pp = os.path.join(self.r, "prof.json")
        json.dump(prof, open(pp, "w"))
        _prof, leaves, missing = B.build(pp)
        self.assertEqual(sorted(l["kind"] for l in leaves), ["agent", "command", "prompt", "tool"])
        self.assertEqual({l["status"] for l in leaves}, {"draft"})
        self.assertEqual(missing, [])

    def test_census_counts_kinds_apart_on_drafts(self):
        import subprocess
        name = "zz-test-kinds"
        d = os.path.join(ROOT, "data", name)
        prof = os.path.join(HERE, "profiles", name + ".json")
        doc = os.path.join(ROOT, "docs", "CENSUS-%s.md" % name)
        try:
            os.makedirs(d)
            leaves = [S.make_leaf("agent", "org.t", ["a"], "c", "body one", "x", "agent.a"),
                      S.make_leaf("command", "org.t", ["c"], "c", "body two", "y", "command.c", "heading"),
                      S.make_leaf("prompt", "org.t", ["p"], "c", "body three", "z", "prompt.p"),
                      S.make_leaf("tool", "org.t", ["t"], "Bash", "Bash\n(name only)", "w", "tool.bash", "name")]
            leaves[3]["cards_only"] = True
            with open(os.path.join(d, "leaves.jsonl"), "w") as f:
                for l in leaves:
                    f.write(json.dumps(l) + "\n")
            json.dump({"name": name, "sources": []}, open(prof, "w"))
            r = subprocess.run([sys.executable, os.path.join(HERE, "census.py"), name], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            c = json.load(open(os.path.join(d, "census.json")))
            self.assertEqual({k: v["leaves"] for k, v in c["kinds"].items()}, {"agent": 1, "command": 1, "prompt": 1, "tool": 1})
            self.assertEqual(c["kinds"]["agent"]["author_cards"], 1)
            self.assertEqual(c["kinds"]["command"]["author_cards"], 0)
            self.assertEqual(c["kinds"]["tool"]["cards_only"], 1)
            self.assertEqual(c["kinds"]["agent"]["draft"], 1)
        finally:
            for p in (prof, doc):
                if os.path.exists(p):
                    os.remove(p)
            for fn in os.listdir(d) if os.path.isdir(d) else []:
                os.remove(os.path.join(d, fn))
            if os.path.isdir(d):
                os.rmdir(d)


if __name__ == "__main__":
    unittest.main()
