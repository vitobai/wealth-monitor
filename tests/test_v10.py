import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from wealth_monitor.database import backup_database, connect
from wealth_monitor.importers import account_fingerprint, upsert_product
from wealth_monitor.market_data import refresh_policy
from wealth_monitor.services import (
    annualize,
    event_cashflow,
    product_event_cashflow,
    product_interval_return,
    refresh_nav,
    xirr,
    xirr_roots,
)


class V10Tests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "test.sqlite"
        self.conn = connect(self.path)
        self.conn.execute("INSERT INTO users(id,display_name) VALUES('u','U')")

    def tearDown(self):
        self.conn.close()
        self.directory.cleanup()

    def add_fund(self, product_id: str, code: str):
        upsert_product(
            self.conn, product_id=product_id, user_id="u", name=f"基金{code}",
            platform="测试", category="权益", kind="fund", source_code=code, visibility="active",
        )

    def test_schema_and_backup_are_recoverable(self):
        self.assertEqual(
            self.conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0], "1"
        )
        self.conn.commit()
        destination = Path(self.directory.name) / "backup.sqlite"
        backup_database(self.path, destination)
        restored = connect(destination)
        self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        restored.close()

    def test_account_reference_is_one_way_fingerprint(self):
        result = account_fingerprint("example-account")
        self.assertTrue(result.startswith("sha256:"))
        self.assertNotIn("example-account", result)

    def test_cashflow_types_are_explicit(self):
        self.assertEqual(event_cashflow({"event_type": "机构分红", "cash_cny": "10"}), -10)
        self.assertEqual(event_cashflow({"event_type": "机构强赎", "cash_cny": "10"}), -10)
        self.assertEqual(event_cashflow({"event_type": "用户跨TA转换", "cash_cny": "10"}), 0)
        self.assertEqual(product_event_cashflow({"event_type": "用户跨TA转换", "cash_cny": "10", "shares": "8"}), 10)
        self.assertEqual(event_cashflow({"event_type": "单独费用", "cash_cny": "10"}), 10)
        self.assertIsNone(event_cashflow({"event_type": "未知操作", "cash_cny": "10"}))

    def test_trade_fees_are_included_in_real_cashflows(self):
        self.assertEqual(
            event_cashflow({"event_type": "买入", "cash_cny": "100", "fee_cny": "1"}),
            101,
        )
        self.assertEqual(
            event_cashflow({"event_type": "卖出", "cash_cny": "100", "fee_cny": "1"}),
            -99,
        )

    def test_xirr_refuses_multiple_valid_roots(self):
        cashflows = [
            (date(2021, 1, 1), -100),
            (date(2022, 1, 1), 230),
            (date(2023, 1, 1), -132),
        ]
        roots = xirr_roots(cashflows)
        self.assertEqual(len(roots), 2)
        self.assertAlmostEqual(roots[0], 0.1, places=5)
        self.assertAlmostEqual(roots[1], 0.2, places=5)
        self.assertIsNone(xirr(cashflows))

    def test_short_period_is_not_forced_into_misleading_annualization(self):
        self.assertIsNone(annualize(0.01, 20))
        self.assertAlmostEqual(annualize(0.1, 365), 0.1)

    def test_periodic_refresh_is_due_only_once_after_cutoff(self):
        self.add_fund("fund", "000001")
        policy = refresh_policy(self.conn, "u", datetime(2026, 7, 30, 20, 30))
        self.assertTrue(policy["due"])
        self.conn.execute(
            """INSERT INTO refresh_jobs(id,user_id,status,requested_products,total_products,requested_at)
               VALUES('job','u','completed','[]',0,'2026-07-30 20:31:00')"""
        )
        self.assertFalse(refresh_policy(self.conn, "u", datetime(2026, 7, 30, 21, 0))["due"])

    def test_product_return_prefers_cumulative_nav(self):
        self.add_fund("fund", "000001")
        for quote_kind, end_value in (("unit", "1.5"), ("cumulative", "1.2")):
            self.conn.execute(
                "INSERT INTO nav_quotes(product_id,nav_date,nav,source,quote_kind) VALUES(?,?,?,?,?)",
                ("fund", "2026-01-01", "1.0", f"test-{quote_kind}", quote_kind),
            )
            self.conn.execute(
                "INSERT INTO nav_quotes(product_id,nav_date,nav,source,quote_kind) VALUES(?,?,?,?,?)",
                ("fund", "2026-01-31", end_value, f"test-{quote_kind}", quote_kind),
            )
        result = product_interval_return(self.conn, "fund", "1m", "2026-01-31")
        self.assertEqual(result["quote_kind"], "cumulative")
        self.assertAlmostEqual(result["rate"], 0.2)

    def test_refresh_isolated_per_fund_and_persists_status(self):
        self.add_fund("good", "000001")
        self.add_fund("bad", "000002")
        today = date.today().isoformat()

        def fake_fetch(code, _start, _end):
            if code == "000002":
                raise TimeoutError("source timeout")
            return [
                {"nav_date": today, "nav": "1.0", "quote_kind": "unit", "published_at": None, "raw_ref": "test"},
                {"nav_date": today, "nav": "1.1", "quote_kind": "cumulative", "published_at": None, "raw_ref": "test"},
            ]

        with patch("wealth_monitor.market_data.fetch_public_nav", side_effect=fake_fetch):
            result = refresh_nav(self.conn, "u", product_ids=["good", "bad"])
        self.assertEqual(result["success_count"], 1)
        self.assertEqual(result["failure_count"], 1)
        states = {
            row["product_id"]: row["status"]
            for row in self.conn.execute("SELECT product_id,status FROM product_refresh_status")
        }
        self.assertEqual(states, {"good": "success", "bad": "failed"})
        job = self.conn.execute("SELECT success_count,failure_count,status FROM refresh_jobs").fetchone()
        self.assertEqual(tuple(job), (1, 1, "completed_with_errors"))


if __name__ == "__main__":
    unittest.main()
