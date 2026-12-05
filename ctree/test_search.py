import unittest

from ctree import search


def lf(i, card, body, kind="rule"):
    return {"id": i, "kind": kind, "card": card, "body": body}


L = [lf("a", "Deploy rollback", "deploy gate rollback waves " * 3),
     lf("b", "Pricing caps", "pricing top ups usage caps " * 3),
     lf("c", "Other", "gardening tomato staking")]


class T(unittest.TestCase):
    def test_stop_words_and_numbers_dropped(self):
        self.assertEqual(search.tokens("The 61 open items and the gate"), ["open", "items", "gate"])

    def test_rank_returns_score_and_matched(self):
        r = search.Index(L).rank("deploy rollback")
        self.assertEqual(r[0][0]["id"], "a")
        self.assertEqual(r[0][2], 2)

    def test_min_terms_min_score_drop(self):
        ix = search.Index(L)
        self.assertEqual([x[0]["id"] for x in ix.rank("deploy pricing", min_terms=2)], [])
        top = ix.rank("deploy")[0][1]
        self.assertEqual(ix.rank("deploy", min_score=top + 1), [])
        self.assertEqual(ix.rank("deploy", drop={"deploy"}), [])

    def test_find_matches_rank_order(self):
        ix = search.Index(L)
        self.assertEqual([l["id"] for l in ix.find("pricing deploy")], [x[0]["id"] for x in ix.rank("pricing deploy")])
