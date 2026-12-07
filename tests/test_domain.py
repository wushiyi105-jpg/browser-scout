import unittest

from app import domain


def payload(sources, limit="2", fields="price,seat", topic="CRM 价格与坐席"):
    return {"topic": topic, "source_limit": limit, "fields": fields, "sources": sources}


SOURCES = (
    "crm-a | https://a.example/pricing | A CRM | 官方定价页 | 3 | price=99;seat=5\n"
    "crm-b | https://b.example/pricing | B CRM | 官方定价页 | 5 | price=120;seat=8\n"
    "crm-c | https://c.example/pricing | C CRM | 代理商报价 | 4 | price=88"
)


class DomainTests(unittest.TestCase):
    def test_create_ranks_priority_and_excludes_overflow(self):
        result = domain.create(payload(SOURCES))
        self.assertEqual(result["status"], "collected")
        self.assertEqual([item["id"] for item in result["selected"]], ["crm-b", "crm-c"])
        self.assertEqual([item["id"] for item in result["excluded"]], ["crm-a"])
        self.assertEqual(result["excluded"][0]["reason"], "超出上限")
        self.assertEqual(result["selected_count"], 2)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(result["utilization"], 1.0)
        self.assertEqual(result["missing_count"], 1)
        self.assertIn("seat", result["selected"][1]["missing"])
        self.assertTrue(result["checks"][2]["ok"])

    def test_missing_fields_break_priority_ties(self):
        sources = (
            "a | https://a.example | A | 摘要 | 4 | price=1;seat=2\n"
            "b | https://b.example | B | 摘要 | 4 | price=3"
        )
        result = domain.create(payload(sources, limit="1"))
        self.assertEqual(result["selected"][0]["id"], "a")
        self.assertEqual(result["excluded"][0]["id"], "b")

    def test_legacy_four_part_source_gets_generated_id(self):
        result = domain.create(payload("https://a.example | A | 官方页 | price=9;seat=2", limit="1"))
        source = result["selected"][0]
        self.assertEqual(source["id"], "s1")
        self.assertEqual(source["priority"], 3)
        self.assertEqual(source["url"], "https://a.example")

    def test_validation_rejects_bad_url_duplicate_and_fields(self):
        with self.assertRaisesRegex(ValueError, "URL"):
            domain.create(payload("a | ftp://a.example | A | 摘要 | 3 | price=1", limit="1"))
        with self.assertRaisesRegex(ValueError, "重复"):
            domain.create(
                payload(
                    "a | https://a.example | A | 摘要 | 3 | price=1\na | https://b.example | B | 摘要 | 3 | price=2",
                    limit="2",
                )
            )
        with self.assertRaisesRegex(ValueError, "至少需要一个比较字段"):
            domain.create(payload("a | https://a.example | A | 摘要 | 3 | price=1", fields=""))
        with self.assertRaisesRegex(ValueError, "来源上限"):
            domain.create(payload(SOURCES, limit="0"))

    def test_rescout_keeps_same_sources_and_updates_status(self):
        record = {"id": "r1", "result": domain.create(payload(SOURCES))}
        result = domain.act(record, "rescout", {"source_limit": "3"})
        self.assertEqual(result["status"], "rescouted")
        self.assertEqual(result["selected_count"], 3)
        self.assertEqual(result["excluded"], [])
        self.assertEqual(sorted(item["id"] for item in result["selected"]), ["crm-a", "crm-b", "crm-c"])
        with self.assertRaisesRegex(ValueError, "未知操作"):
            domain.act(record, "drop", {})

    def test_judge_flags_high_priority_exclusion_and_missing(self):
        record = {"id": "r1", "result": domain.create(payload(SOURCES, limit="1"))}
        judged = domain.local_output("judge", record, [record])
        self.assertEqual(judged["verdict"], "needs_review")
        self.assertEqual(judged["risk"], "medium")
        self.assertEqual(judged["confidence"], 0.86)
        self.assertTrue(any(item["source_id"] == "crm-c" for item in judged["findings"]))
        clean = domain.create(payload(SOURCES, limit="3"))
        clean["selected"][0]["missing"] = []
        clean["selected"][1]["missing"] = []
        clean["selected"][2]["missing"] = []
        clean["missing_count"] = 0
        self.assertEqual(domain.local_output("judge", {"id": "r2", "result": clean}, [])["verdict"], "usable")

    def test_explain_and_generate_keep_urls(self):
        record = {"id": "r1", "result": domain.create(payload(SOURCES))}
        explained = domain.local_output("explain", record, [record])
        self.assertIn("上限 2 条", explained["body"])
        self.assertIn("https://b.example/pricing", explained["citations"])
        self.assertTrue(explained["uncertainties"])
        generated = domain.local_output("generate", record, [record])
        self.assertIn("https://b.example/pricing", generated["markdown"])
        self.assertIn("| 来源 | price | seat |", generated["markdown"])
        self.assertTrue(generated["editable"])
        self.assertTrue(generated["suggestions"])

    def test_observe_branches_on_actual_tool_results(self):
        record = {"id": "r1", "result": domain.create(payload(SOURCES))}
        observed = domain.local_observe(record)
        self.assertEqual(observed["branch"], "excluded")
        self.assertEqual(
            [step["tool"] for step in observed["steps"]],
            ["list_excluded", "source_detail", "field_policy", "finish"],
        )
        self.assertEqual(observed["status"], "needs_attention")
        clean = {"id": "r2", "result": domain.create(payload(SOURCES, limit="3"))}
        clean_observed = domain.local_observe(clean)
        self.assertEqual(clean_observed["branch"], "clean")
        self.assertEqual(
            [step["tool"] for step in clean_observed["steps"]],
            ["list_excluded", "field_policy", "finish"],
        )

    def test_tools_reject_unknown_ids_and_tools(self):
        record = {"id": "r1", "result": domain.create(payload(SOURCES))}
        detail = domain.run_tool(record, "source_detail", {"id": "crm-a"})
        self.assertFalse(detail["source"]["selected"])
        with self.assertRaisesRegex(ValueError, "不存在"):
            domain.run_tool(record, "source_detail", {"id": "nope"})
        with self.assertRaisesRegex(ValueError, "未登记"):
            domain.run_tool(record, "shell", {})

    def test_memo_is_bounded_and_snapshot_has_no_secrets(self):
        record = {"id": "r1", "result": domain.create(payload(SOURCES))}
        result = domain.save_memo(record, {"memo": "已核对官网"})
        self.assertEqual(result["memo"], "已核对官网")
        snap = domain.snapshot(result)
        self.assertIn("selected", snap)
        self.assertNotIn("api_key", snap)
        with self.assertRaisesRegex(ValueError, "500"):
            domain.save_memo(record, {"memo": "x" * 501})

    def test_demo_is_self_contained(self):
        result = domain.demo()
        self.assertEqual(result["action"]["status"], "rescouted")
        self.assertEqual(result["action"]["limit"], 1)
        self.assertEqual(result["action"]["selected_count"], 1)


if __name__ == "__main__":
    unittest.main()
