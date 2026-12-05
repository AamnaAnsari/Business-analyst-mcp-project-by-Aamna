"""Known-value math verification tests (proves zero math hallucinations)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import tests.test_server  # noqa: E402, F401
from server import BusinessAnalystService  # noqa: E402


class TestMathAccuracy(unittest.TestCase):
    """Verify exact arithmetic against a small, hand-calculated fixture."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        data_dir = Path(self.tmp_dir.name)
        fixture = pd.DataFrame(
            [
                {
                    "order_id": 1,
                    "date": "2026-10-05",
                    "product": "Widget A",
                    "category": "Gadgets",
                    "region": "Karachi",
                    "quantity": 2,
                    "unit_price": 50.0,
                    "revenue": 100.0,
                    "refunded": 0,
                    "refund_reason": "",
                    "cost": 40.0,
                },
                {
                    "order_id": 2,
                    "date": "2026-10-12",
                    "product": "Widget B",
                    "category": "Gadgets",
                    "region": "Karachi",
                    "quantity": 1,
                    "unit_price": 50.0,
                    "revenue": 50.0,
                    "refunded": 1,
                    "refund_reason": "Defective",
                    "cost": 20.0,
                },
                {
                    "order_id": 3,
                    "date": "2026-11-05",
                    "product": "Widget A",
                    "category": "Gadgets",
                    "region": "Karachi",
                    "quantity": 3,
                    "unit_price": 50.0,
                    "revenue": 150.0,
                    "refunded": 0,
                    "refund_reason": "",
                    "cost": 60.0,
                },
            ]
        )
        fixture.to_csv(data_dir / "sales.csv", index=False)
        pd.DataFrame(
            [{"region": "Karachi", "annual_revenue_target": 3650.0, "target_margin_pct": 55.0, "manager": "Sana"}]
        ).to_excel(data_dir / "regional_targets.xlsx", index=False, engine="openpyxl")
        self.service = BusinessAnalystService(data_dir)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_exact_sales_summary_gross_and_net_math(self) -> None:
        out = self.service.sales_summary()
        # Gross: rev=300, cost=120, profit=180 (60.0%); Net: rev=250, cost=100, profit=150 (60.0%)
        self.assertIn("Total Orders: 3", out)
        self.assertIn("Total Units Sold: 6", out)
        self.assertIn("Gross Revenue (all orders): $300.00", out)
        self.assertIn("Net Revenue (excl. refunds): $250.00", out)
        self.assertIn("Gross Profit (on Gross Revenue): $180.00 (60.0% gross margin)", out)
        self.assertIn("Net Profit (on Net Revenue, excl. refunds): $150.00 (60.0% net margin)", out)
        self.assertIn("Refunded Orders: 1 (33.3%)", out)

    def test_exact_compare_regions_equal_prior_window(self) -> None:
        # Current: 2026-11-01..2026-11-30 (30 days) -> Net = 150.00
        # Previous: 2026-10-02..2026-10-31 (30 days) -> Net = 100.00 (order 2 refunded) -> +50.0%
        out = self.service.compare_regions("2026-11-01", "2026-11-30")
        self.assertIn("Current (2026-11-01 to 2026-11-30) vs Previous (2026-10-02 to 2026-10-31)", out)
        self.assertIn("Period Shift +50.0%", out)

    def test_exact_prorated_target_vs_actual(self) -> None:
        # 30 days / 365 * 3650 = $300.00 target; Net = 150.00 -> Attainment = 50.0%, Variance = -150.00
        out = self.service.target_vs_actual("Karachi", "2026-11-01", "2026-11-30", prorate=True)
        self.assertIn("Net $150.00", out)
        self.assertIn("Target $300.00", out)
        self.assertIn("Variance -150.00", out)
        self.assertIn("Attainment 50.0%", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
