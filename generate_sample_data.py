"""Generate realistic sample sales data (CSV, SQLite, and Excel) for the Business Analyst MCP server."""

from __future__ import annotations

import logging
import random
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger(__name__)


class SampleDataGenerator:
    """Creates a realistic 12-month sales dataset with deliberate business patterns."""

    PRODUCTS: list[tuple[str, str, float, float]] = [
        ("Wireless Mouse", "Accessories", 25.0, 11.0),
        ("Mechanical Keyboard", "Accessories", 85.0, 42.0),
        ("USB-C Hub", "Accessories", 45.0, 20.0),
        ("Bluetooth Earbuds", "Audio", 60.0, 26.0),
        ("Noise-Canceling Headphones", "Audio", 140.0, 68.0),
        ("27-inch Monitor", "Displays", 260.0, 155.0),
        ("Laptop Stand", "Ergonomics", 38.0, 15.0),
        ("Webcam HD", "Video", 70.0, 32.0),
    ]

    REGIONS: list[str] = ["Karachi", "Lahore", "Islamabad", "Faisalabad"]

    REFUND_REASONS: list[str] = [
        "Defective",
        "Wrong Item Sent",
        "Not as Described",
        "Damaged in Transit",
        "Customer Changed Mind",
    ]

    def __init__(
        self,
        num_rows: int = 2000,
        end_date: date | None = None,
        months: int = 12,
        seed: int = 42,
    ) -> None:
        self.num_rows = num_rows
        self.end_date = end_date or date(2026, 11, 30)
        self.start_date = self.end_date - timedelta(days=months * 30 - 1)
        self.rng = random.Random(seed)

    def _pick_region(self, order_date: date) -> str:
        """Bias Faisalabad to decline in the second half of the year while others grow."""
        progress = (order_date - self.start_date).days / max(
            1, (self.end_date - self.start_date).days
        )
        faisalabad_weight = max(0.06, 0.24 - 0.18 * progress)
        karachi_weight = 0.34 + 0.08 * progress
        lahore_weight = 0.26 + 0.06 * progress
        islamabad_weight = 0.16 + 0.04 * progress
        weights = [karachi_weight, lahore_weight, islamabad_weight, faisalabad_weight]
        return self.rng.choices(self.REGIONS, weights=weights, k=1)[0]

    def _pick_refund(self, product: str, order_date: date) -> tuple[int, str]:
        """Bake in a high refund rate for Bluetooth Earbuds (especially last month)."""
        is_last_month = order_date >= date(self.end_date.year, self.end_date.month, 1)

        if product == "Bluetooth Earbuds":
            rate = 0.38 if is_last_month else 0.28
            if self.rng.random() < rate:
                reason = self.rng.choices(
                    self.REFUND_REASONS,
                    weights=[0.55, 0.10, 0.15, 0.12, 0.08],
                    k=1,
                )[0]
                return 1, reason
            return 0, ""

        base_rate = 0.08 if product == "USB-C Hub" else 0.035
        if self.rng.random() < base_rate:
            return 1, self.rng.choice(self.REFUND_REASONS)
        return 0, ""

    def generate(self) -> pd.DataFrame:
        """Build and return the synthetic sales DataFrame."""
        total_days = (self.end_date - self.start_date).days
        rows: list[dict[str, object]] = []

        for idx in range(1, self.num_rows + 1):
            order_date = self.start_date + timedelta(
                days=self.rng.randint(0, total_days)
            )
            product, category, unit_price, unit_cost = self.rng.choice(self.PRODUCTS)
            region = self._pick_region(order_date)
            quantity = self.rng.choices([1, 2, 3, 4, 5], weights=[45, 25, 15, 10, 5], k=1)[0]
            revenue = round(quantity * unit_price, 2)
            cost = round(quantity * unit_cost, 2)
            refunded, refund_reason = self._pick_refund(product, order_date)

            rows.append(
                {
                    "order_id": 1000 + idx,
                    "date": order_date.isoformat(),
                    "product": product,
                    "category": category,
                    "region": region,
                    "quantity": quantity,
                    "unit_price": unit_price,
                    "revenue": revenue,
                    "refunded": refunded,
                    "refund_reason": refund_reason,
                    "cost": cost,
                }
            )

        df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
        df["order_id"] = range(1001, 1001 + len(df))
        return df

    @staticmethod
    def _build_regional_targets() -> pd.DataFrame:
        """Create a companion Excel dataset with annual regional targets."""
        return pd.DataFrame(
            [
                {"region": "Karachi", "annual_revenue_target": 150000.0, "target_margin_pct": 48.0, "manager": "Sana Tariq"},
                {"region": "Lahore", "annual_revenue_target": 115000.0, "target_margin_pct": 47.0, "manager": "Bilal Ahmed"},
                {"region": "Islamabad", "annual_revenue_target": 75000.0, "target_margin_pct": 48.0, "manager": "Zainab Raza"},
                {"region": "Faisalabad", "annual_revenue_target": 65000.0, "target_margin_pct": 46.0, "manager": "Hamza Khan"},
            ]
        )

    def save(self, data_dir: Path) -> tuple[Path, Path, Path]:
        """Persist generated datasets to CSV, SQLite, and Excel inside data_dir."""
        data_dir.mkdir(parents=True, exist_ok=True)
        df = self.generate()

        csv_path = data_dir / "sales.csv"
        db_path = data_dir / "business.db"
        xlsx_path = data_dir / "regional_targets.xlsx"

        df.to_csv(csv_path, index=False)
        logger.info("Saved %d rows to %s", len(df), csv_path)

        with sqlite3.connect(db_path) as conn:
            df.to_sql("sales", conn, if_exists="replace", index=False)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_date ON sales(date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_product ON sales(product)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_region ON sales(region)")
            conn.commit()
        logger.info("Saved SQLite table 'sales' to %s", db_path)

        targets_df = self._build_regional_targets()
        targets_df.to_excel(xlsx_path, index=False, engine="openpyxl")
        logger.info("Saved %d rows to %s", len(targets_df), xlsx_path)

        return csv_path, db_path, xlsx_path


def main() -> None:
    project_root = Path(__file__).resolve().parent
    generator = SampleDataGenerator(num_rows=2000)
    generator.save(project_root / "data")


if __name__ == "__main__":
    main()
