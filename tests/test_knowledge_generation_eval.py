import unittest

from app.generation_eval import aggregate_judge_scores, parse_judge_json


class GenerationEvalTests(unittest.TestCase):
    def test_parse_plain_json(self):
        result = parse_judge_json(
            '{"faithfulness": 1, "relevance": 1, "key_points": 0, "reason": "ok"}'
        )
        self.assertEqual(result["faithfulness"], 1)
        self.assertEqual(result["relevance"], 1)
        self.assertEqual(result["key_points"], 0)
        self.assertEqual(result["reason"], "ok")

    def test_parse_fenced_json(self):
        result = parse_judge_json(
            '说明\n```json\n{"faithfulness": true, "relevance": "1", '
            '"key_points": 0, "reason": "有依据"}\n```'
        )
        self.assertEqual(result["faithfulness"], 1)
        self.assertEqual(result["relevance"], 1)
        self.assertEqual(result["key_points"], 0)

    def test_parse_rejects_invalid_output(self):
        with self.assertRaises(ValueError):
            parse_judge_json("不是 JSON")
        with self.assertRaises(ValueError):
            parse_judge_json('{"faithfulness": 2, "relevance": 1, "key_points": 0}')

    def test_aggregate_groups_answerable_and_failures(self):
        records = [
            {
                "answerable": True,
                "judge": {
                    "faithfulness": 1,
                    "relevance": 1,
                    "key_points": 1,
                    "reason": "",
                },
            },
            {
                "answerable": False,
                "judge": {
                    "faithfulness": 0,
                    "relevance": 1,
                    "key_points": 1,
                    "reason": "",
                },
            },
            {"answerable": True, "judge": None},
        ]

        metrics = aggregate_judge_scores(records)

        self.assertEqual(metrics["total"], 3)
        self.assertEqual(metrics["judged"], 2)
        self.assertEqual(metrics["judge_failures"], 1)
        self.assertAlmostEqual(metrics["faithfulness"], 0.5)
        self.assertEqual(metrics["relevance"], 1.0)
        self.assertEqual(metrics["key_points"], 1.0)
        self.assertEqual(metrics["answerable"]["count"], 1)
        self.assertEqual(metrics["unanswerable"]["count"], 1)
