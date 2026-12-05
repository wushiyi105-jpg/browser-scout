import unittest
from app import domain


class BrowserScoutTest(unittest.TestCase):
    def test_missing_field_is_flagged(self):
        result = domain.create({"topic": "t", "sources": "https://a.example | A | s | price=1", "fields": "price,seat"})
        self.assertEqual(result["sources"][0]["missing"], ["seat"])

    def test_report_has_url(self):
        result = domain.create({"topic": "t", "sources": "https://a.example | A | s | price=1", "fields": "price"})
        reported = domain.act({"result": result}, "report", {})
        self.assertIn("https://a.example", reported["markdown"])
