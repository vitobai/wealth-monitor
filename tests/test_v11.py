import unittest

from wealth_monitor.services import portfolio_review, product_recommendation


def product(lifetime=0.03, recent=0.025, asset_class="固收", value="100000"):
    return {
        "id": "fund",
        "name": "测试产品",
        "visibility": "active",
        "asset_class": asset_class,
        "market_value_cny": value,
        "returns": {
            "lifetime_xirr": {"available": True, "annualized_rate": lifetime},
            "product_interval": {"available": True, "rate": 0.001},
        },
        "my_snapshot_return": {
            "available": True,
            "coverage_days": 120,
            "annualized_rate": recent,
        },
    }


class V11RecommendationTests(unittest.TestCase):
    def test_fixed_income_below_target_twice_is_review(self):
        result = product_recommendation(product(lifetime=0.015, recent=0.012), 500000)
        self.assertEqual(result["level"], "review")
        self.assertAlmostEqual(result["annual_gap_cny"], 500)

    def test_healthy_fixed_income_is_green(self):
        result = product_recommendation(product(), 1000000)
        self.assertEqual(result["level"], "keep")

    def test_missing_recent_snapshot_is_watch_not_false_green(self):
        item = product()
        item["my_snapshot_return"] = {"available": False}
        result = product_recommendation(item, 1000000)
        self.assertEqual(result["level"], "watch")

    def test_fixed_income_uses_market_signal_without_pretending_it_is_personal_return(self):
        item = product(lifetime=0.015)
        item["my_snapshot_return"] = {"available": False}
        item["market_windows"] = {
            "3m": {"available": True, "coverage_days": 90, "annualized_rate": 0.01},
        }
        result = product_recommendation(item, 1000000)
        self.assertEqual(result["level"], "review")
        self.assertIn("产品近3月", result["reason"])
        self.assertIn("fixed_income_market_below_target", result["rules"])

    def test_portfolio_review_is_one_aggregate_conclusion(self):
        items = [product()]
        items[0]["recommendation"] = product_recommendation(items[0], 1000000)
        result = portfolio_review(
            items,
            {"available": True, "annualized_rate": 0.04, "coverage_ratio": 0.9},
            {"available": True, "rate": 0.01},
        )
        self.assertEqual(result["level"], "keep")
        self.assertIn("组合完整年化", result["detail"])


if __name__ == "__main__":
    unittest.main()
