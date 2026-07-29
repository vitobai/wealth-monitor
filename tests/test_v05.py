import tempfile
import unittest
from pathlib import Path

from wealth_monitor.database import connect
from wealth_monitor.importers import upsert_product
from wealth_monitor.services import lifetime_xirr, my_interval_return, product_interval_return
from wealth_monitor.app import ConversationEntry, apply_conversation_entry, parse_conversation


class V05ReturnTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.directory.name) / "test.sqlite")
        self.conn.execute("INSERT INTO users(id,display_name) VALUES('u','U')")
        upsert_product(self.conn, product_id="fund", user_id="u", name="测试基金", platform="测试", category="权益", kind="fund", source_code="000001", visibility="active")

    def tearDown(self):
        self.conn.close()
        self.directory.cleanup()

    def test_snapshot_return_adjusts_recorded_buy(self):
        self.conn.execute("INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source) VALUES('a','u','fund','2026-01-01','100','test')")
        self.conn.execute("INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source) VALUES('b','u','fund','2026-01-31','220','test')")
        self.conn.execute("INSERT INTO events(id,user_id,product_id,event_date,event_type,cash_cny) VALUES('e','u','fund','2026-01-16','buy','100')")
        result = my_interval_return(self.conn, "fund", "1m", "2026-01-31")
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["rate"], 20 / 150)
        self.assertEqual(result["method"], "现金流调整收益（Modified Dietz）")

    def test_actual_snapshot_range_uses_nearby_report_dates(self):
        self.conn.execute("INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source) VALUES('a','u','fund','2026-03-12','100','test')")
        self.conn.execute("INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source) VALUES('b','u','fund','2026-07-29','110','test')")
        result = my_interval_return(self.conn, "fund", "custom", "2026-07-28", "2026-03-13", "2026-07-28")
        self.assertTrue(result["available"])
        self.assertEqual((result["actual_start"], result["actual_end"]), ("2026-03-12", "2026-07-29"))

    def test_nav_return_uses_actual_quote_dates(self):
        self.conn.execute("INSERT INTO nav_quotes(product_id,nav_date,nav,source) VALUES('fund','2026-01-01','1.0','test')")
        self.conn.execute("INSERT INTO nav_quotes(product_id,nav_date,nav,source) VALUES('fund','2026-01-31','1.1','test')")
        result = product_interval_return(self.conn, "fund", "1m", "2026-01-31")
        self.assertTrue(result["available"])
        self.assertEqual(result["actual_start"], "2026-01-01")
        self.assertAlmostEqual(result["rate"], 0.1)

    def test_conversation_can_draft_a_new_product_snapshot(self):
        parsed = parse_conversation(self.conn, "u", "新产品债券，2026.7.29 当前市值20000元")
        self.assertIsNone(parsed["product"]["id"])
        self.assertEqual(parsed["product"]["name"], "新产品债券")
        self.assertEqual(parsed["kind"], "snapshot")
        self.assertTrue(parsed["can_apply"])

    def test_conversation_matches_code_and_writes_trade_with_snapshot(self):
        parsed = parse_conversation(
            self.conn, "u", "000001，2026.7.29 买入100元，10份，手续费1元，交易后市值101元"
        )
        self.assertEqual(parsed["product"]["id"], "fund")
        self.assertEqual(parsed["shares"], 10)
        self.assertEqual(parsed["fee_cny"], 1)
        self.assertEqual(parsed["post_market_value_cny"], 101)
        result = apply_conversation_entry(
            self.conn,
            "u",
            "测试记录",
            ConversationEntry(
                product_id="fund", product_name="错误名称", platform="错误平台", asset_class="固收",
                source_code="999999", event_date="2026-07-29", kind="buy", amount_cny="100",
                shares="10", fee_cny="1", post_market_value_cny="101", note="验证闭环",
            ),
        )
        self.assertEqual(result["product_id"], "fund")
        self.assertEqual(
            (result["entry"]["product_name"], result["entry"]["platform"], result["entry"]["source_code"]),
            ("测试基金", "测试", "000001"),
        )
        event = self.conn.execute(
            "SELECT event_type,cash_cny,shares,fee_cny FROM events WHERE product_id='fund'"
        ).fetchone()
        self.assertEqual(tuple(event), ("用户买入", "100", "10", "1"))
        self.assertEqual(
            self.conn.execute("SELECT market_value_cny FROM snapshots WHERE product_id='fund'").fetchone()[0],
            "101",
        )
        self.assertEqual(
            self.conn.execute("SELECT body FROM remarks WHERE product_id='fund'").fetchone()[0],
            "验证闭环",
        )

    def test_zero_snapshot_closes_product_and_positive_snapshot_reopens_it(self):
        for day, value, visibility in (
            ("2026-07-29", "0", "closed"),
            ("2026-07-30", "100", "active"),
        ):
            apply_conversation_entry(
                self.conn,
                "u",
                "持仓更新",
                ConversationEntry(
                    product_id="fund", product_name="测试基金", platform="测试", asset_class="权益",
                    source_code="000001", event_date=day, kind="snapshot", amount_cny=value,
                ),
            )
            self.assertEqual(
                self.conn.execute("SELECT visibility FROM products WHERE id='fund'").fetchone()[0],
                visibility,
            )

    def test_lifetime_xirr_uses_recorded_cashflows(self):
        self.conn.execute("INSERT INTO events(id,user_id,product_id,event_date,event_type,cash_cny) VALUES('e','u','fund','2025-01-01','buy','100')")
        self.conn.execute("INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source) VALUES('b','u','fund','2026-01-01','110','test')")
        result = lifetime_xirr(self.conn, "fund", "2026-01-01")
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["annualized_rate"], 0.1, places=5)

    def test_lifetime_xirr_treats_cross_ta_inbound_as_product_contribution(self):
        self.conn.execute("INSERT INTO events(id,user_id,product_id,event_date,event_type,cash_cny,shares) VALUES('e','u','fund','2025-01-01','用户跨TA转换','100','80')")
        self.conn.execute("INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source) VALUES('b','u','fund','2026-01-01','110','test')")
        result = lifetime_xirr(self.conn, "fund", "2026-01-01")
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["annualized_rate"], 0.1, places=5)

    def test_lifetime_return_includes_cash_dividend(self):
        self.conn.execute("INSERT INTO events(id,user_id,product_id,event_date,event_type,cash_cny) VALUES('buy','u','fund','2025-01-01','buy','100')")
        self.conn.execute("INSERT INTO events(id,user_id,product_id,event_date,event_type,cash_cny) VALUES('dividend','u','fund','2025-07-01','机构分红','5')")
        self.conn.execute("INSERT INTO snapshots(id,user_id,product_id,as_of_date,market_value_cny,source) VALUES('b','u','fund','2026-01-01','105','test')")
        result = lifetime_xirr(self.conn, "fund", "2026-01-01")
        self.assertTrue(result["available"])
        self.assertEqual(result["withdrawals_cny"], 5)
        self.assertEqual(result["cumulative_profit_cny"], 10)
        self.assertAlmostEqual(result["cumulative_rate"], 0.1)

    def test_lifetime_return_includes_purchase_fee(self):
        self.conn.execute(
            """INSERT INTO events(
                 id,user_id,product_id,event_date,event_type,cash_cny,fee_cny
               ) VALUES('buy','u','fund','2025-01-01','buy','100','2')"""
        )
        self.conn.execute(
            """INSERT INTO snapshots(
                 id,user_id,product_id,as_of_date,market_value_cny,source
               ) VALUES('b','u','fund','2026-01-01','112.2','test')"""
        )
        result = lifetime_xirr(self.conn, "fund", "2026-01-01")
        self.assertTrue(result["available"])
        self.assertEqual(result["contributions_cny"], 102)
        self.assertAlmostEqual(result["annualized_rate"], 0.1, places=5)


if __name__ == "__main__":
    unittest.main()
