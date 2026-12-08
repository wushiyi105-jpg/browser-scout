import unittest

from app import domain


def payload(sources, limit="2", fields="price,seat", topic="CRM 价格与坐席"):
    return {"topic": topic, "source_limit": limit, "fields": fields, "sources": sources}


SOURCES = (
    "crm-a | https://a.example/pricing | A CRM | 官方定价页 | 3 | price=99;seat=5\n"
    "crm-b | https://b.example/pricing | B CRM | 官方定价页 | 5 | price=120;seat=8\n"
    "crm-c | https://c.example/pricing | C CRM | 代理商报价 | 4 | price=88"
)


def plan(selected, excluded, **overrides):
    value = {
        "verdict": "usable",
        "risk": "low",
        "confidence": 0.9,
        "summary": "按字段完整度选定正式来源",
        "selected": selected,
        "excluded": [{"source_id": source_id, "reason": reason} for source_id, reason in excluded],
        "findings": [],
    }
    value.update(overrides)
    return value


class DomainTests(unittest.TestCase):
    def test_create_builds_ranked_candidates_but_no_formal_selection(self):
        result = domain.create(payload(SOURCES))
        self.assertEqual(result["status"], "awaiting_model")
        self.assertEqual([item["id"] for item in result["candidates"]], ["crm-b", "crm-c", "crm-a"])
        self.assertEqual(result["selected"], [])
        self.assertEqual(result["selected_count"], 0)
        self.assertFalse(result["model_routed"])
        self.assertEqual(result["route_digest"], "")

    def test_missing_fields_break_candidate_ties(self):
        sources = (
            "a | https://a.example | A | 摘要 | 4 | price=1;seat=2\n"
            "b | https://b.example | B | 摘要 | 4 | price=3"
        )
        result = domain.create(payload(sources, limit="1"))
        self.assertEqual(result["candidates"][0]["id"], "a")
        self.assertEqual(result["candidates"][1]["id"], "b")

    def test_legacy_four_part_source_gets_generated_id(self):
        result = domain.create(payload("https://a.example | A | 官方页 | price=9;seat=2", limit="1"))
        source = result["candidates"][0]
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

    def test_model_plan_selects_formal_sources_and_explains_exclusions(self):
        result = domain.create(payload(SOURCES))
        route = domain._plan_route(result, plan(["crm-b", "crm-a"], [("crm-c", "缺 seat，暂不采用")]))
        updated = domain.apply_route(result, route, "run-1")
        self.assertEqual(updated["status"], "routed")
        self.assertTrue(updated["model_routed"])
        self.assertEqual([item["id"] for item in updated["selected"]], ["crm-b", "crm-a"])
        self.assertEqual([item["id"] for item in updated["excluded"]], ["crm-c"])
        self.assertEqual(updated["excluded"][0]["reason"], "缺 seat，暂不采用")
        self.assertEqual(updated["route_run_id"], "run-1")
        self.assertEqual(len(updated["route_digest"]), 64)

    def test_model_plan_rejects_limit_omission_overlap_and_bad_reason(self):
        result = domain.create(payload(SOURCES))
        with self.assertRaisesRegex(ValueError, "超过来源上限"):
            domain._plan_route(result, plan(["crm-a", "crm-b", "crm-c"], []))
        with self.assertRaisesRegex(ValueError, "覆盖全部候选"):
            domain._plan_route(result, plan(["crm-b"], [("crm-a", "优先级较低")]))
        with self.assertRaisesRegex(ValueError, "同时采用和舍弃"):
            domain._plan_route(result, plan(["crm-b"], [("crm-b", "冲突"), ("crm-a", "优先级较低")]))
        with self.assertRaisesRegex(ValueError, "不存在"):
            domain._plan_route(result, plan(["nope"], [("crm-a", "x"), ("crm-b", "y"), ("crm-c", "z")]))
        with self.assertRaisesRegex(ValueError, "理由"):
            domain._plan_route(result, plan(["crm-b", "crm-a"], [("crm-c", "")]))

    def test_empty_selection_is_explicit_needs_review(self):
        result = domain.create(payload(SOURCES, limit="1"))
        route = domain._plan_route(
            result,
            plan([], [("crm-a", "需要补证"), ("crm-b", "需要补证"), ("crm-c", "需要补证")], verdict="needs_review"),
        )
        updated = domain.apply_route(result, route, "run-empty")
        self.assertEqual(updated["status"], "needs_review")
        self.assertTrue(updated["model_routed"])
        self.assertEqual(updated["selected_count"], 0)
        self.assertEqual(len(updated["excluded"]), 3)

    def test_rescout_requires_model_route_and_resets_formal_selection(self):
        created = domain.create(payload(SOURCES))
        with self.assertRaisesRegex(ValueError, "模型选源"):
            domain.act({"id": "r1", "result": created}, "rescout", {"source_limit": "3"})
        routed = domain.apply_route(created, domain._plan_route(created, plan(["crm-b", "crm-c"], [("crm-a", "优先级较低")])), "run-1")
        updated = domain.act({"id": "r1", "result": routed}, "rescout", {"source_limit": "3"})
        self.assertEqual(updated["status"], "awaiting_model")
        self.assertEqual(updated["selected"], [])
        self.assertEqual(updated["limit"], 3)
        self.assertEqual(len(updated["candidates"]), 3)
        self.assertFalse(updated["model_routed"])

    def test_memo_requires_model_route(self):
        created = domain.create(payload(SOURCES))
        with self.assertRaisesRegex(ValueError, "模型选源"):
            domain.save_memo({"id": "r1", "result": created}, {"memo": "先记一笔"})
        routed = domain.apply_route(created, domain._plan_route(created, plan(["crm-b", "crm-c"], [("crm-a", "优先级较低")])), "run-1")
        result = domain.save_memo({"id": "r1", "result": routed}, {"memo": "已核对官网"})
        self.assertEqual(result["memo"], "已核对官网")
        snap = domain.snapshot(result)
        self.assertIn("candidates", snap)
        self.assertNotIn("api_key", snap)
        with self.assertRaisesRegex(ValueError, "500"):
            domain.save_memo({"id": "r1", "result": routed}, {"memo": "x" * 501})

    def test_fetch_requires_model_route(self):
        created = domain.create(payload(SOURCES))
        with self.assertRaisesRegex(ValueError, "模型选源"):
            domain.fetch_sources({"id": "r1", "result": created})

    def test_demo_stops_at_awaiting_model(self):
        result = domain.demo()
        self.assertEqual(result["created"]["status"], "awaiting_model")
        self.assertIn("awaiting_model", result["note"])


if __name__ == "__main__":
    unittest.main()
