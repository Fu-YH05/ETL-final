import unittest

from tools.evaluate_round2_consistency import compare


class Round2ConsistencyTests(unittest.TestCase):
    def test_pending_and_three_way_agreement(self):
        first = [
            {"evaluation_id": "a", "gold_label": "match"},
            {"evaluation_id": "b", "gold_label": "uncertain"},
            {"evaluation_id": "c", "gold_label": "not_match"},
        ]
        second = [
            {"evaluation_id": "a", "gold_label": "match"},
            {"evaluation_id": "b", "gold_label": "not_match"},
            {"evaluation_id": "c", "gold_label": ""},
        ]
        result = compare(first, second)
        self.assertEqual(result["completed"], 2)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(result["agreement_count"], 1)
        self.assertEqual(result["agreement_rate"], 0.5)
        self.assertEqual(result["transition_counts"]["uncertain->not_match"], 1)
        self.assertEqual(
            result["disagreements"],
            [{"evaluation_id": "b", "round1": "uncertain", "round2": "not_match"}],
        )


if __name__ == "__main__":
    unittest.main()
