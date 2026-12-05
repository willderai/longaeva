import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FX = os.path.join(ROOT, "ctree", "fixtures")


def run(msgs, grants="grants.json", extra=("--no-use-log",)):
    inp = "".join(json.dumps(m) + "\n" for m in msgs)
    p = subprocess.run([sys.executable, "-B", "-m", "ctree.server", "--leaves",
                        os.path.join(FX, "leaves.jsonl"), "--grants", os.path.join(FX, grants), *extra],
                       input=inp, capture_output=True, text=True, cwd=ROOT, timeout=30,
                       env={"PYTHONPATH": ROOT})
    return p, [json.loads(l) for l in p.stdout.splitlines()]


class RoundTrip(unittest.TestCase):
    def test_round_trip(self):
        p, out = run([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "ctx", "arguments": {"action": "find", "query": "commit subject"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "ctx", "arguments": {"action": "open", "ids": ["rule.git.commits", "doc.draft.plan"]}}},
            {"jsonrpc": "2.0", "id": 5, "method": "nope"},
        ])
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stderr, "")
        self.assertEqual([o["id"] for o in out], [1, 2, 3, 4, 5])  # no reply to the notification
        self.assertIn("Context tree", out[0]["result"]["instructions"])
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        tools = out[1]["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["ctx"])
        self.assertIn("rule.git.commits", out[2]["result"]["content"][0]["text"])
        body = out[3]["result"]["content"][0]["text"]
        self.assertIn("one short subject line", body)
        self.assertTrue(body.endswith("not found"))
        self.assertNotIn("SECRETDRAFT", p.stdout)
        self.assertEqual(out[4]["error"]["code"], -32601)

    def test_bad_input_and_empty_grants(self):
        inp = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "ctx", "arguments": {"action": "open", "ids": ["rule.git.commits"]}}}]
        p, out = run(inp, grants="empty.json")
        self.assertEqual(out[0]["result"]["content"][0]["text"], "not found")
        p = subprocess.run([sys.executable, "-B", "-m", "ctree.server", "--leaves",
                            os.path.join(FX, "leaves.jsonl"), "--grants", os.path.join(FX, "grants.json"), "--no-use-log"],
                           input="garbage\n[1]\n", capture_output=True, text=True, cwd=ROOT,
                           timeout=30, env={"PYTHONPATH": ROOT})
        codes = [json.loads(l)["error"]["code"] for l in p.stdout.splitlines()]
        self.assertEqual(codes, [-32700, -32600])

    def test_schema_small(self):
        _, out = run([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
        size = -(-len(json.dumps(out[0]["result"]["tools"], separators=(",", ":"))) // 4)
        self.assertLessEqual(size, 150)

    def test_use_log_flags(self):
        import tempfile
        find = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "ctx", "arguments": {"action": "find", "query": "commit messages"}}}]
        with tempfile.TemporaryDirectory() as d:
            lp = os.path.join(d, "use.jsonl")
            _, out = run(find, extra=("--use-log", lp))
            self.assertFalse(out[0]["result"]["isError"])
            lines = [json.loads(x) for x in open(lp).read().splitlines()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["a"], "find")
            self.assertNotIn("messages", open(lp).read())          # no query text
            self.assertTrue(os.path.exists(os.path.join(d, "use.salt")))
            lp2 = os.path.join(d, "off.jsonl")
            _, out2 = run(find, extra=("--no-use-log", "--use-log", lp2))
            self.assertFalse(os.path.exists(lp2))
            _, out3 = run(find, extra=("--no-use-prior", "--no-use-log"))
            self.assertEqual(out2[0]["result"], out3[0]["result"])


if __name__ == "__main__":
    unittest.main()
