"""Unit tests for BusinessAnalystService, DataSecurityGuard, and Day 2 differentiators."""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

# Provide a minimal FastMCP stub if mcp is not installed in the test environment.
if "mcp" not in sys.modules:
    mcp_mod = types.ModuleType("mcp")
    mcp_server_mod = types.ModuleType("mcp.server")
    mcp_fastmcp_mod = types.ModuleType("mcp.server.fastmcp")

    class _StubFastMCP:
        def __init__(self, name: str) -> None:
            self.name = name

        def tool(self):
            return lambda fn: fn

        def resource(self, _uri: str):
            return lambda fn: fn

        def prompt(self):
            return lambda fn: fn

        def run(self) -> None:
            pass

    mcp_fastmcp_mod.FastMCP = _StubFastMCP
    sys.modules["mcp"] = mcp_mod
    sys.modules["mcp.server"] = mcp_server_mod
    sys.modules["mcp.server.fastmcp"] = mcp_fastmcp_mod

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import server  # noqa: E402
from server import BusinessAnalystService  # noqa: E402


class TestBusinessAnalystService(unittest.TestCase):
    """Test core analytics tools, Day 2 differentiators, edge cases, and security."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.service = BusinessAnalystService(PROJECT_ROOT / "data")

    def test_list_datasets(self) -> None:
        out = self.service.list_datasets()
        self.assertIn("sales.csv", out)
        self.assertIn("business.db", out)
        self.assertIn("regional_targets.xlsx", out)

    def test_describe_data_csv_db_and_xlsx(self) -> None:
        self.assertIn("Rows: 2,000", self.service.describe_data("sales.csv"))
        self.assertIn("Rows: 2,000", self.service.describe_data("business.db"))
        xlsx_out = self.service.describe_data("regional_targets.xlsx")
        self.assertIn("Rows: 4", xlsx_out)
        self.assertIn("annual_revenue_target", xlsx_out)

    def test_preview_dataset(self) -> None:
        out = self.service.preview_dataset("regional_targets.xlsx", n=4)
        self.assertIn("Karachi", out)
        self.assertIn("150000", out)

    def test_target_vs_actual_karachi_and_prorate(self) -> None:
        prorated = self.service.target_vs_actual("Karachi", "2026-11-01", "2026-11-30", prorate=True)
        self.assertIn("Karachi", prorated)
        self.assertIn("Attainment", prorated)
        self.assertIn("Net Margin", prorated)
        self.assertIn("Pro-rated (30 days / 365)", prorated)

        full_year = self.service.target_vs_actual("Karachi", prorate=False)
        self.assertIn("Target $150,000.00", full_year)

    def test_mcp_resource_and_prompt(self) -> None:
        schema_out = server.dataset_schema()
        self.assertIn("sales.csv", schema_out)
        self.assertIn("regional_targets.xlsx", schema_out)

        prompt_out = server.monthly_executive_report("2026-11")
        self.assertIn("2026-11", prompt_out)
        self.assertIn("MAXIMUM of 5", prompt_out)
        self.assertIn("target_vs_actual", prompt_out)

    def test_sales_summary_gross_and_net_basis(self) -> None:
        full = self.service.sales_summary()
        self.assertIn("Gross Revenue (all orders):", full)
        self.assertIn("Net Revenue (excl. refunds):", full)
        self.assertIn("gross margin)", full)
        self.assertIn("net margin)", full)

    def test_top_products_metrics(self) -> None:
        for metric in ("revenue", "net_revenue", "units", "profit"):
            out = self.service.top_products(metric=metric, n=3)
            self.assertIn(f"Top 3 Products by {metric}", out)

    def test_refund_analysis_baked_in_pattern(self) -> None:
        out = self.service.refund_analysis("2026-11-01", "2026-11-30")
        first_product_line = [
            line for line in out.splitlines() if line.startswith("- ")
        ][0]
        self.assertIn("Bluetooth Earbuds", first_product_line)
        self.assertIn("Top Refund Reasons:", out)

    def test_monthly_trend(self) -> None:
        out = self.service.monthly_trend("net_revenue")
        self.assertIn("Monthly Trend (net_revenue", out)
        self.assertIn("MoM:", out)

    def test_compare_regions_full_year_and_explicit_window(self) -> None:
        full = self.service.compare_regions()
        self.assertIn("H2 (", full)
        self.assertIn("H1 (", full)
        faisalabad_line = next(line for line in full.splitlines() if "Faisalabad:" in line)
        self.assertIn("Period Shift -", faisalabad_line)

        nov = self.service.compare_regions("2026-11-01", "2026-11-30")
        self.assertIn("Current (2026-11-01 to 2026-11-30) vs Previous (2026-10-02 to 2026-10-31)", nov)

    def test_run_sql_query_valid_false_positive_and_row_limit(self) -> None:
        agg = self.service.run_sql_query(
            "SELECT region, COUNT(*) AS orders FROM sales GROUP BY region ORDER BY orders DESC"
        )
        self.assertIn("Karachi", agg)

        # False-positive check: 'delete' inside a string literal must NOT be blocked.
        false_pos = self.service.run_sql_query("SELECT * FROM sales WHERE product='delete'")
        self.assertIn("returned 0 rows", false_pos)

        limited = self.service.run_sql_query("SELECT * FROM sales")
        self.assertIn("Showing first 100 of 2,000 rows.", limited)

    def test_security_path_traversal_blocked(self) -> None:
        self.assertIn("Access denied", self.service.describe_data("../server.py"))
        self.assertIn("Access denied", self.service.preview_dataset("/etc/passwd"))

    def test_security_sql_attacks_blocked(self) -> None:
        bad_queries = [
            "DROP TABLE sales",
            "dRoP TABLE sales",
            "DELETE FROM sales WHERE order_id = 1001",
            "UPDATE sales SET revenue = 0",
            "INSERT INTO sales (order_id) VALUES (9999)",
            "SELECT 1; DROP TABLE sales",
            "SELECT 1 /* */; DROP TABLE sales",
            "WITH x AS (SELECT 1) DELETE FROM sales",
            "ATTACH DATABASE 'evil.db' AS evil",
            "PRAGMA writable_schema=1",
            "SELECT * FROM sales -- bypass",
        ]
        for sql in bad_queries:
            out = self.service.run_sql_query(sql)
            self.assertIn("SQL Error:", out, msg=f"Failed to block: {sql}")

    def test_edge_cases_bad_dates_and_empty_results(self) -> None:
        self.assertIn("Invalid start_date", self.service.sales_summary("2026-13-99", ""))
        self.assertIn("cannot be after", self.service.sales_summary("2026-11-30", "2026-11-01"))
        self.assertIn("No sales records match", self.service.sales_summary("2030-01-01", "2030-01-31"))
        self.assertIn("Invalid metric", self.service.top_products("margin"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
