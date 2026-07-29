import os
import tempfile
import unittest
from pathlib import Path

from examples.create_demo import create_demo
from wealth_monitor.database import connect
from wealth_monitor.services import lifetime_xirr


class PublicReleaseTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX permissions only")
    def test_existing_database_parent_permissions_are_not_changed(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            os.chmod(parent, 0o755)
            connection = connect(parent / "demo.sqlite")
            connection.close()
            self.assertEqual(parent.stat().st_mode & 0o777, 0o755)

    def test_demo_is_multi_channel_and_calculates_real_returns(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "demo.sqlite"
            create_demo(path)
            conn = connect(path)
            try:
                platforms = {
                    row[0] for row in conn.execute("SELECT DISTINCT platform FROM products")
                }
                self.assertEqual(platforms, {"支付宝", "招商银行", "中信银行"})
                products = [
                    row[0] for row in conn.execute(
                        "SELECT id FROM products WHERE visibility='active'"
                    )
                ]
                self.assertEqual(len(products), 3)
                self.assertTrue(
                    all(lifetime_xirr(conn, product_id, "2026-01-01")["available"]
                        for product_id in products)
                )
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
