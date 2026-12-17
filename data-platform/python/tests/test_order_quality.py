import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "jobs"))
from order_quality import reconcile


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.order = {"customerId": "c1", "currency": "USD", "totalAmount": "20.00",
                      "items": [{"productId": "p1", "quantity": 2, "unitPrice": "10.00"}]}
        self.source = {"o1": self.order}

    def test_matching_and_decimal_scale(self):
        self.assertTrue(reconcile(self.source, [("o1", dict(self.order, totalAmount=20))])["consistent"])

    def test_missing_and_unexpected(self):
        result = reconcile(self.source, [("o2", self.order)])
        self.assertEqual(result["missing_order_events"], ["o1"])
        self.assertEqual(result["unexpected_order_events"], ["o2"])
        self.assertFalse(result["consistent"])

    def test_duplicates(self):
        result = reconcile(self.source, [("o1", self.order)] * 2)
        self.assertEqual(result["duplicate_order_events"], ["o1"])
        self.assertFalse(result["consistent"])

    def test_field_and_total_mismatch(self):
        actual = dict(self.order, totalAmount="19", currency="EUR")
        result = reconcile(self.source, [("o1", actual)])
        self.assertEqual({r["field"] for r in result["field_discrepancies"]},
                         {"currency", "totalAmount", "item_total"})
        self.assertFalse(result["consistent"])

    def test_item_mismatch_even_when_total_matches(self):
        actual = dict(self.order, items=[{"productId": "p2", "quantity": 1, "unitPrice": 20}])
        self.assertFalse(reconcile(self.source, [("o1", actual)])["consistent"])
