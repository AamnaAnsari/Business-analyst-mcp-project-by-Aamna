"""Local Business Data & Report Analyst MCP Server."""

from __future__ import annotations

import logging
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

import pandas as pd
from pydantic import Field

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:  # Fallback for MCP SDK v2+
    from mcp.server.mcpserver import MCPServer as FastMCP  # type: ignore[no-redef]

# MCP uses stdout for JSON-RPC; all logs must go to stderr.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("business-analyst-mcp")


class DataSecurityGuard:
    """Enforces path sandboxing, read-only SQL validation, and input bounds."""

    MAX_ROWS = 100
    BLOCKED_SQL_KEYWORDS = re.compile(
        r"\b(DROP|DELETE|UPDATE|INSERT|ALTER|CREATE|ATTACH|DETACH|PRAGMA|REPLACE|VACUUM)\b",
        re.IGNORECASE,
    )
    SQL_COMMENTS = re.compile(r"(--[^\n]*|/\*.*?\*/)", re.DOTALL)
    QUOTED_LITERALS = re.compile(r"'[^']*'|\"[^\"]*\"")

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.resolve()

    def resolve_data_path(self, filename: str) -> Path:
        """Resolve a filename strictly inside data_dir, blocking path traversal."""
        if not filename or not filename.strip():
            raise ValueError("Dataset name cannot be empty.")

        candidate = (self.data_dir / filename.strip()).resolve()
        if not candidate.is_relative_to(self.data_dir):
            raise ValueError("Access denied: path must stay inside the data/ directory.")
        if not candidate.exists() or not candidate.is_file():
            raise FileNotFoundError(f"Dataset '{filename}' not found in data/.")
        return candidate

    @staticmethod
    def validate_date(value: str, label: str) -> str | None:
        """Validate YYYY-MM-DD format; return None if empty."""
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            datetime.strptime(cleaned, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"Invalid {label} '{value}'. Expected YYYY-MM-DD.") from exc
        return cleaned

    def validate_date_range(
        self, start_date: str, end_date: str
    ) -> tuple[str | None, str | None]:
        """Validate optional start/end dates and ensure chronological order."""
        start = self.validate_date(start_date, "start_date")
        end = self.validate_date(end_date, "end_date")
        if start and end and start > end:
            raise ValueError(f"start_date ({start}) cannot be after end_date ({end}).")
        return start, end

    def validate_sql(self, query: str) -> str:
        """Allow only single-statement read-only SELECT/WITH queries without comments."""
        if self.SQL_COMMENTS.search(query):
            raise ValueError("SQL comments (-- or /* */) are not allowed.")
        cleaned = query.strip().rstrip(";").strip()
        if not cleaned:
            raise ValueError("SQL query cannot be empty.")

        # Strip string literals before checking semicolons or keywords to avoid false positives.
        unquoted = self.QUOTED_LITERALS.sub("''", cleaned)
        if ";" in unquoted:
            raise ValueError("Multiple SQL statements are not allowed.")
        if not re.match(r"^(SELECT|WITH)\b", unquoted, re.IGNORECASE):
            raise ValueError("Only read-only SELECT queries are permitted.")
        if self.BLOCKED_SQL_KEYWORDS.search(unquoted):
            raise ValueError("Write or schema-modifying SQL keywords are blocked.")
        return cleaned


class BusinessAnalystService:
    """Core OOP analytics engine backing the MCP tools, resources, and prompts."""

    DEFAULT_CSV = "sales.csv"
    DEFAULT_DB = "business.db"
    DEFAULT_TARGETS = "regional_targets.xlsx"
    SUPPORTED_EXTENSIONS = {".csv", ".db", ".sqlite", ".xlsx"}

    def __init__(self, data_dir: Path | None = None) -> None:
        base_dir = data_dir or (Path(__file__).resolve().parent / "data")
        self.guard = DataSecurityGuard(base_dir)

    def _read_dataset_df(self, dataset: str) -> tuple[Path, pd.DataFrame]:
        """Load any supported dataset (.csv, .xlsx, .db/.sqlite) into a DataFrame."""
        path = self.guard.resolve_data_path(dataset)
        ext = path.suffix.lower()
        if ext == ".csv":
            return path, pd.read_csv(path)
        if ext == ".xlsx":
            return path, pd.read_excel(path, engine="openpyxl")
        if ext in {".db", ".sqlite"}:
            with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
                tables = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
                if not tables:
                    raise ValueError(f"SQLite database '{path.name}' has no tables.")
                return path, pd.read_sql_query(f'SELECT * FROM "{tables[0][0]}"', conn)
        raise ValueError(f"Unsupported file type '{path.suffix}'. Use .csv, .xlsx, or .db.")

    def _load_sales(self, start_date: str = "", end_date: str = "") -> pd.DataFrame:
        """Load sales.csv with explicit Gross and Net (excl. refunds) columns."""
        csv_path = self.guard.resolve_data_path(self.DEFAULT_CSV)
        df = pd.read_csv(csv_path)
        start, end = self.guard.validate_date_range(start_date, end_date)
        if start:
            df = df[df["date"] >= start]
        if end:
            df = df[df["date"] <= end]
        df = df.copy()
        non_refunded = df["refunded"] == 0
        df["net_revenue"] = df["revenue"].where(non_refunded, 0.0)
        df["net_cost"] = df["cost"].where(non_refunded, 0.0)
        df["profit"] = df["revenue"] - df["cost"]
        df["net_profit"] = df["net_revenue"] - df["net_cost"]
        return df

    def list_datasets(self) -> str:
        """List available CSV, Excel, and SQLite files in data/ with their schemas."""
        if not self.guard.data_dir.exists():
            return "Error: data/ directory does not exist."

        files = sorted(
            p for p in self.guard.data_dir.iterdir()
            if p.is_file() and p.suffix.lower() in self.SUPPORTED_EXTENSIONS
        )
        if not files:
            return "No datasets found in data/."

        lines = ["Available datasets in data/:"]
        for path in files:
            ext = path.suffix.lower()
            if ext == ".csv":
                df = pd.read_csv(path, nrows=5)
                with path.open(encoding="utf-8") as fh:
                    row_count = sum(1 for _ in fh) - 1
                lines.append(
                    f"- {path.name} ({row_count} rows): {', '.join(df.columns)}"
                )
            elif ext == ".xlsx":
                df = pd.read_excel(path, engine="openpyxl")
                lines.append(
                    f"- {path.name} ({len(df)} rows, Excel): {', '.join(df.columns)}"
                )
            else:
                with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
                    tables = [
                        r[0]
                        for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    ]
                    table_info = []
                    for tbl in tables:
                        cols = [
                            c[1] for c in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()
                        ]
                        table_info.append(f"{tbl}({', '.join(cols)})")
                lines.append(f"- {path.name} (SQLite): {'; '.join(table_info)}")
        return "\n".join(lines)

    def describe_data(self, dataset: str = "sales.csv") -> str:
        """Return row count, date range, column types, and null counts."""
        try:
            path, df = self._read_dataset_df(dataset)
            lines = [f"Dataset: {path.name}", f"Rows: {len(df):,}", f"Columns: {len(df.columns)}"]
            if "date" in df.columns and not df.empty:
                lines.append(f"Date Range: {df['date'].min()} to {df['date'].max()}")
            lines.append("\nColumn Profile (dtype | nulls):")
            for col in df.columns:
                lines.append(f"- {col}: {df[col].dtype} | {int(df[col].isna().sum())} nulls")
            return "\n".join(lines)
        except Exception as exc:
            logger.warning("describe_data failed: %s", exc)
            return f"Error describing dataset: {exc}"

    def preview_dataset(self, dataset: str = "sales.csv", n: int = 10) -> str:
        """Return the first N rows (max 100) of any CSV, Excel, or SQLite dataset."""
        try:
            limit = max(1, min(int(n), self.guard.MAX_ROWS))
            path, df = self._read_dataset_df(dataset)
            if df.empty:
                return f"Dataset '{path.name}' is empty (0 rows)."
            preview_df = df.head(limit)
            return (
                f"Preview of {path.name} (showing {len(preview_df)} of {len(df):,} rows):\n"
                + preview_df.to_string(index=False)
            )
        except Exception as exc:
            logger.warning("preview_dataset failed: %s", exc)
            return f"Error previewing dataset: {exc}"

    def sales_summary(self, start_date: str = "", end_date: str = "") -> str:
        """Compute Gross/Net revenue, profit, margins, orders, units, and AOV."""
        try:
            df = self._load_sales(start_date, end_date)
            if df.empty:
                return "No sales records match the requested date range."

            gross_rev = float(df["revenue"].sum())
            net_rev = float(df["net_revenue"].sum())
            gross_cost = float(df["cost"].sum())
            net_cost = float(df["net_cost"].sum())
            gross_profit = float(df["profit"].sum())
            net_profit = float(df["net_profit"].sum())
            orders = int(len(df))
            units = int(df["quantity"].sum())
            aov = gross_rev / orders
            gross_margin = (gross_profit / gross_rev * 100) if gross_rev else 0.0
            net_margin = (net_profit / net_rev * 100) if net_rev else 0.0
            refunds = int(df["refunded"].sum())

            return (
                f"Sales Summary ({df['date'].min()} to {df['date'].max()}):\n"
                f"- Total Orders: {orders:,}\n"
                f"- Total Units Sold: {units:,}\n"
                f"- Gross Revenue (all orders): ${gross_rev:,.2f}\n"
                f"- Net Revenue (excl. refunds): ${net_rev:,.2f}\n"
                f"- Gross Cost (all orders): ${gross_cost:,.2f}\n"
                f"- Gross Profit (on Gross Revenue): ${gross_profit:,.2f} ({gross_margin:.1f}% gross margin)\n"
                f"- Net Profit (on Net Revenue, excl. refunds): ${net_profit:,.2f} ({net_margin:.1f}% net margin)\n"
                f"- Average Order Value (Gross): ${aov:,.2f}\n"
                f"- Refunded Orders: {refunds:,} ({refunds / orders * 100:.1f}%)"
            )
        except Exception as exc:
            logger.warning("sales_summary failed: %s", exc)
            return f"Error computing sales summary: {exc}"

    def top_products(
        self,
        metric: str = "revenue",
        n: int = 5,
        start_date: str = "",
        end_date: str = "",
    ) -> str:
        """Rank top products by gross revenue, net_revenue, units, or profit."""
        try:
            valid_metrics = {"revenue", "net_revenue", "units", "profit"}
            chosen = metric.strip().lower()
            if chosen not in valid_metrics:
                return f"Invalid metric '{metric}'. Choose from: {', '.join(sorted(valid_metrics))}."

            limit = max(1, min(int(n), self.guard.MAX_ROWS))
            df = self._load_sales(start_date, end_date)
            if df.empty:
                return "No sales records match the requested date range."

            grouped = (
                df.groupby("product", as_index=False)
                .agg(
                    revenue=("revenue", "sum"),
                    net_revenue=("net_revenue", "sum"),
                    units=("quantity", "sum"),
                    profit=("profit", "sum"),
                    orders=("order_id", "count"),
                )
                .sort_values(chosen, ascending=False)
                .head(limit)
            )

            lines = [f"Top {len(grouped)} Products by {chosen} ({df['date'].min()} to {df['date'].max()}):"]
            for rank, row in enumerate(grouped.itertuples(index=False), start=1):
                lines.append(
                    f"{rank}. {row.product} — Gross: ${row.revenue:,.2f} | Net: ${row.net_revenue:,.2f} | "
                    f"Units: {row.units:,} | Gross Profit: ${row.profit:,.2f} | Orders: {row.orders:,}"
                )
            return "\n".join(lines)
        except Exception as exc:
            logger.warning("top_products failed: %s", exc)
            return f"Error ranking top products: {exc}"

    def refund_analysis(self, start_date: str = "", end_date: str = "") -> str:
        """Calculate refund rate per product and list top refund reasons."""
        try:
            df = self._load_sales(start_date, end_date)
            if df.empty:
                return "No sales records match the requested date range."

            by_product = (
                df.groupby("product", as_index=False)
                .agg(orders=("order_id", "count"), refunds=("refunded", "sum"))
            )
            by_product["refund_rate"] = by_product["refunds"] / by_product["orders"] * 100
            by_product = by_product.sort_values("refund_rate", ascending=False)

            lines = [f"Refund Analysis ({df['date'].min()} to {df['date'].max()}):"]
            lines.append("By Product:")
            for row in by_product.itertuples(index=False):
                lines.append(
                    f"- {row.product}: {row.refund_rate:.1f}% ({int(row.refunds)}/{int(row.orders)} orders)"
                )

            refunded_df = df[df["refunded"] == 1]
            if not refunded_df.empty:
                reasons = (
                    refunded_df["refund_reason"]
                    .replace("", "Unspecified")
                    .fillna("Unspecified")
                    .value_counts()
                    .head(5)
                )
                lines.append("\nTop Refund Reasons:")
                for reason, count in reasons.items():
                    lines.append(f"- {reason}: {int(count)}")
            return "\n".join(lines)
        except Exception as exc:
            logger.warning("refund_analysis failed: %s", exc)
            return f"Error analyzing refunds: {exc}"

    def monthly_trend(self, metric: str = "revenue") -> str:
        """Show month-over-month totals and percentage growth."""
        try:
            valid_metrics = {"revenue", "net_revenue", "orders", "units", "profit"}
            chosen = metric.strip().lower()
            if chosen not in valid_metrics:
                return f"Invalid metric '{metric}'. Choose from: {', '.join(sorted(valid_metrics))}."

            df = self._load_sales()
            if df.empty:
                return "No sales data available."

            df["month"] = df["date"].str.slice(0, 7)
            monthly = (
                df.groupby("month", as_index=False)
                .agg(
                    revenue=("revenue", "sum"),
                    net_revenue=("net_revenue", "sum"),
                    orders=("order_id", "count"),
                    units=("quantity", "sum"),
                    profit=("profit", "sum"),
                )
                .sort_values("month")
                .tail(self.guard.MAX_ROWS)
            )
            monthly["pct_change"] = monthly[chosen].pct_change() * 100

            rev_note = " (Gross)" if chosen == "revenue" else " (Net, excl. refunds)" if chosen == "net_revenue" else ""
            lines = [f"Monthly Trend ({chosen}{rev_note}):"]
            for row in monthly.itertuples(index=False):
                val = getattr(row, chosen)
                val_str = f"${val:,.2f}" if chosen in {"revenue", "net_revenue", "profit"} else f"{int(val):,}"
                growth = "—" if pd.isna(row.pct_change) else f"{row.pct_change:+.1f}%"
                lines.append(f"- {row.month}: {val_str} (MoM: {growth})")
            return "\n".join(lines)
        except Exception as exc:
            logger.warning("monthly_trend failed: %s", exc)
            return f"Error computing monthly trend: {exc}"

    def compare_regions(self, start_date: str = "", end_date: str = "") -> str:
        """Compare regional Net Revenue against an explicit prior window of equal length."""
        try:
            full_df = self._load_sales()
            if full_df.empty:
                return "No sales data available."

            start_clean, end_clean = self.guard.validate_date_range(start_date, end_date)

            if start_clean or end_clean:
                cur_start_str = start_clean or str(full_df["date"].min())
                cur_end_str = end_clean or str(full_df["date"].max())
                cur_start_dt = datetime.strptime(cur_start_str, "%Y-%m-%d")
                cur_end_dt = datetime.strptime(cur_end_str, "%Y-%m-%d")
                span_days = max(1, (cur_end_dt - cur_start_dt).days + 1)

                prev_end_dt = cur_start_dt - timedelta(days=1)
                prev_start_dt = prev_end_dt - timedelta(days=span_days - 1)
                prev_start_str = prev_start_dt.strftime("%Y-%m-%d")
                prev_end_str = prev_end_dt.strftime("%Y-%m-%d")

                cur_df = full_df[(full_df["date"] >= cur_start_str) & (full_df["date"] <= cur_end_str)]
                prev_df = full_df[(full_df["date"] >= prev_start_str) & (full_df["date"] <= prev_end_str)]
                label = f"Current ({cur_start_str} to {cur_end_str}) vs Previous ({prev_start_str} to {prev_end_str})"
            else:
                min_dt = datetime.strptime(str(full_df["date"].min()), "%Y-%m-%d")
                max_dt = datetime.strptime(str(full_df["date"].max()), "%Y-%m-%d")
                mid_dt = min_dt + (max_dt - min_dt) // 2
                prev_start_str = min_dt.strftime("%Y-%m-%d")
                prev_end_str = mid_dt.strftime("%Y-%m-%d")
                cur_start_str = (mid_dt + timedelta(days=1)).strftime("%Y-%m-%d")
                cur_end_str = max_dt.strftime("%Y-%m-%d")

                cur_df = full_df
                prev_df = full_df[full_df["date"] <= prev_end_str]
                h2_df = full_df[full_df["date"] >= cur_start_str]
                label = f"Full Period ({prev_start_str} to {cur_end_str}) | H2 ({cur_start_str} to {cur_end_str}) vs H1 ({prev_start_str} to {prev_end_str})"

            if cur_df.empty:
                return "No sales records match the requested date range."

            summary = (
                cur_df.groupby("region", as_index=False)
                .agg(
                    orders=("order_id", "count"),
                    revenue=("revenue", "sum"),
                    net_revenue=("net_revenue", "sum"),
                    net_profit=("net_profit", "sum"),
                    refunds=("refunded", "sum"),
                )
                .sort_values("net_revenue", ascending=False)
            )

            lines = [f"Region Performance Comparison [{label} | Metric: Net Revenue]:"]
            for row in summary.itertuples(index=False):
                if start_clean or end_clean:
                    cur_net = float(row.net_revenue)
                    prev_net = float(prev_df[prev_df["region"] == row.region]["net_revenue"].sum())
                else:
                    cur_net = float(h2_df[h2_df["region"] == row.region]["net_revenue"].sum())
                    prev_net = float(prev_df[prev_df["region"] == row.region]["net_revenue"].sum())

                shift_str = (
                    f"{(cur_net - prev_net) / prev_net * 100:+.1f}%"
                    if prev_net > 0
                    else "N/A (no prior data)"
                )
                aov = row.revenue / row.orders
                refund_rate = row.refunds / row.orders * 100
                net_margin = (row.net_profit / row.net_revenue * 100) if row.net_revenue else 0.0
                lines.append(
                    f"- {row.region}: Net ${row.net_revenue:,.2f} (Gross ${row.revenue:,.2f}) | "
                    f"Net Margin {net_margin:.1f}% | Orders {row.orders:,} | AOV ${aov:,.2f} | "
                    f"Refund {refund_rate:.1f}% | Period Shift {shift_str}"
                )
            return "\n".join(lines)
        except Exception as exc:
            logger.warning("compare_regions failed: %s", exc)
            return f"Error comparing regions: {exc}"

    def target_vs_actual(
        self,
        region: str = "",
        start_date: str = "",
        end_date: str = "",
        prorate: bool = True,
    ) -> str:
        """Compare regional Net Revenue & Net Margin against regional_targets.xlsx."""
        try:
            _, targets_df = self._read_dataset_df(self.DEFAULT_TARGETS)
            sales_df = self._load_sales(start_date, end_date)
            if sales_df.empty:
                return "No sales records match the requested date range."

            span_start = datetime.strptime(start_date.strip() or str(sales_df["date"].min()), "%Y-%m-%d")
            span_end = datetime.strptime(end_date.strip() or str(sales_df["date"].max()), "%Y-%m-%d")
            span_days = max(1, (span_end - span_start).days + 1)
            scale = (span_days / 365.0) if prorate else 1.0

            if region.strip():
                match = targets_df[targets_df["region"].str.lower() == region.strip().lower()]
                if match.empty:
                    valid = ", ".join(targets_df["region"].tolist())
                    return f"Region '{region}' not found in targets. Choose from: {valid}."
                targets_df = match

            mode_label = f"Pro-rated ({span_days} days / 365)" if prorate else "Full Annual Target"
            lines = [
                f"Target vs Actual ({span_start.date()} to {span_end.date()} | {mode_label} | Basis: Net Revenue & Net Margin):"
            ]
            for row in targets_df.itertuples(index=False):
                reg_sales = sales_df[sales_df["region"] == row.region]
                gross_rev = float(reg_sales["revenue"].sum())
                net_rev = float(reg_sales["net_revenue"].sum())
                net_profit = float(reg_sales["net_profit"].sum())
                net_margin_pct = (net_profit / net_rev * 100) if net_rev else 0.0
                target_amt = float(row.annual_revenue_target) * scale
                variance = net_rev - target_amt
                attainment = (net_rev / target_amt * 100) if target_amt else 0.0
                lines.append(
                    f"- {row.region} (Mgr: {row.manager}): Net ${net_rev:,.2f} (Gross ${gross_rev:,.2f}) vs "
                    f"Target ${target_amt:,.2f} | Variance {variance:+,.2f} | Attainment {attainment:.1f}% | "
                    f"Net Margin {net_margin_pct:.1f}% (Target {row.target_margin_pct:.1f}%)"
                )
            return "\n".join(lines)
        except Exception as exc:
            logger.warning("target_vs_actual failed: %s", exc)
            return f"Error comparing target vs actual: {exc}"

    def run_sql_query(self, query: str) -> str:
        """Execute a read-only SELECT query against data/business.db (max 100 rows)."""
        try:
            cleaned_sql = self.guard.validate_sql(query)
            db_path = self.guard.resolve_data_path(self.DEFAULT_DB)

            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
                df = pd.read_sql_query(cleaned_sql, conn)

            if df.empty:
                return "Query executed successfully, but returned 0 rows."

            truncated = len(df) > self.guard.MAX_ROWS
            df_out = df.head(self.guard.MAX_ROWS)
            result = df_out.to_string(index=False)
            if truncated:
                result += f"\n\n(Showing first {self.guard.MAX_ROWS} of {len(df):,} rows.)"
            return result
        except Exception as exc:
            logger.warning("run_sql_query failed: %s", exc)
            return f"SQL Error: {exc}"


# --- FastMCP Server Wiring ---
mcp = FastMCP("business-analyst")
service = BusinessAnalystService()


@mcp.resource("schema://datasets")
def dataset_schema() -> str:
    """Expose available CSV, Excel, and SQLite datasets and their schemas upfront."""
    return service.list_datasets()


@mcp.prompt()
def monthly_executive_report(month: str = "2026-11") -> str:
    """One-click executive report template with MoM comparison, target attainment, and max 5 risks."""
    return (
        f"Generate a concise, skimmable executive business report for {month}. "
        f"Call sales_summary, top_products, refund_analysis, compare_regions, and target_vs_actual "
        f"for {month} (passing start_date and end_date for that month). "
        f"Call monthly_trend for month-over-month comparison. "
        f"Also call compare_regions with EMPTY dates to get the full-period H1-vs-H2 result for every region. "
        f"Always distinguish Gross Revenue vs. Net Revenue (excl. refunds) and Gross Margin vs. Net Margin. "
        f"Include a 'Structural trends' section using the full-period H1-vs-H2 result for every region, "
        f"and flag any region with a decline over 20%, even if the latest month looks strong. "
        f"Do not describe a month-over-month jump on a base under 20 orders as growth or recovery. "
        f"Do not make claims about products or regions that are not in tool output. "
        f"Under Risks, include a MAXIMUM of 5 bullet points ordered by severity, keeping only risks directly "
        f"linked to target misses, refund spikes, or regional/product trends (each risk on its own bullet). "
        f"Output exactly these sections in order: Headline, Key metrics, Regional performance vs target, "
        f"Structural trends, Refund analysis, Risks (max 5, severity order), and Action items "
        f"(exactly 3, no more, no fewer)."
    )


@mcp.tool()
def list_datasets() -> str:
    """List all available CSV, Excel (.xlsx), and SQLite datasets in data/ with column names.

    Use this first to discover available filenames and columns. Do not use for row-level
    values (use preview_dataset) or null/dtype profiling (use describe_data).
    Returns: A formatted list of dataset filenames, row counts or table names, and columns.
    """
    return service.list_datasets()


@mcp.tool()
def describe_data(
    dataset: Annotated[
        str,
        Field(description="Filename inside data/ to profile (e.g., 'sales.csv', 'business.db', or 'regional_targets.xlsx')."),
    ] = "sales.csv",
) -> str:
    """Profile a dataset's row count, date range, column data types, and null counts.

    Use this to inspect schema quality and date boundaries before querying. Do not use to
    read actual row values (use preview_dataset) or compute KPIs (use sales_summary).
    Returns: Dataset summary with row count, column count, date range, dtypes, and nulls.
    """
    return service.describe_data(dataset)


@mcp.tool()
def preview_dataset(
    dataset: Annotated[
        str,
        Field(description="Filename inside data/ to preview (e.g., 'regional_targets.xlsx', 'sales.csv', or 'business.db')."),
    ] = "sales.csv",
    n: Annotated[
        int,
        Field(description="Number of leading rows to return, clamped between 1 and 100. Defaults to 10."),
    ] = 10,
) -> str:
    """Return the first N raw rows of any CSV, Excel (.xlsx), or SQLite dataset in data/.

    Use this when you need to inspect actual cell values (such as regional targets or sample
    records). Do not use for aggregations or totals (use sales_summary or run_sql_query).
    Returns: Formatted table showing up to N rows (max 100) and total row count.
    """
    return service.preview_dataset(dataset, n)


@mcp.tool()
def sales_summary(
    start_date: Annotated[
        str,
        Field(description="Optional inclusive start date in YYYY-MM-DD format (e.g., '2026-11-01'). Leave empty for earliest date."),
    ] = "",
    end_date: Annotated[
        str,
        Field(description="Optional inclusive end date in YYYY-MM-DD format (e.g., '2026-11-30'). Leave empty for latest date."),
    ] = "",
) -> str:
    """Compute overall business KPIs for an optional date range.

    Use this for company-wide totals: orders, units, Gross Revenue (all orders), Net Revenue
    (excluding refunds), Gross/Net Profit and Margins, AOV, and refund rate. Do not use for
    product rankings (use top_products) or regional breakdowns (use compare_regions).
    Returns: Multi-line KPI summary with explicit Gross vs. Net revenue and margin labels.
    """
    return service.sales_summary(start_date, end_date)


@mcp.tool()
def top_products(
    metric: Annotated[
        str,
        Field(description="Ranking metric: one of 'revenue' (gross), 'net_revenue' (excl. refunds), 'units', or 'profit'."),
    ] = "revenue",
    n: Annotated[
        int,
        Field(description="Number of top products to return, clamped between 1 and 100. Defaults to 5."),
    ] = 5,
    start_date: Annotated[
        str,
        Field(description="Optional inclusive start date in YYYY-MM-DD format. Leave empty for all dates."),
    ] = "",
    end_date: Annotated[
        str,
        Field(description="Optional inclusive end date in YYYY-MM-DD format. Leave empty for all dates."),
    ] = "",
) -> str:
    """Rank the top N products by revenue, net_revenue, units sold, or gross profit.

    Use this to identify best-performing products. Do not use to rank by refund rate or
    inspect refund reasons (use refund_analysis).
    Returns: Ranked list showing Gross Revenue, Net Revenue, Units, Gross Profit, and Orders.
    """
    return service.top_products(metric, n, start_date, end_date)


@mcp.tool()
def refund_analysis(
    start_date: Annotated[
        str,
        Field(description="Optional inclusive start date in YYYY-MM-DD format. Leave empty for all dates."),
    ] = "",
    end_date: Annotated[
        str,
        Field(description="Optional inclusive end date in YYYY-MM-DD format. Leave empty for all dates."),
    ] = "",
) -> str:
    """Analyze refund rates by product and list the top 5 refund reasons.

    Use this to diagnose product quality issues or high refund spikes. Do not use for
    revenue/profit rankings (use top_products).
    Returns: Products sorted descending by refund rate %, plus top 5 refund reasons.
    """
    return service.refund_analysis(start_date, end_date)


@mcp.tool()
def monthly_trend(
    metric: Annotated[
        str,
        Field(description="Time-series metric: one of 'revenue' (gross), 'net_revenue' (excl. refunds), 'orders', 'units', or 'profit'."),
    ] = "revenue",
) -> str:
    """Compute month-over-month totals and percentage growth across all available months.

    Use this for company-wide monthly time-series and MoM % growth. Do not use for regional
    comparisons (use compare_regions).
    Returns: Chronological monthly series with MoM percentage change.
    """
    return service.monthly_trend(metric)


@mcp.tool()
def compare_regions(
    start_date: Annotated[
        str,
        Field(description="Optional inclusive start date (YYYY-MM-DD). When provided, compares against an equal-length preceding window; when empty, compares H2 vs H1."),
    ] = "",
    end_date: Annotated[
        str,
        Field(description="Optional inclusive end date (YYYY-MM-DD). Leave empty for full-period H2 vs H1 comparison."),
    ] = "",
) -> str:
    """Compare regional sales, Net Margin, AOV, refund rate, and Net Revenue period shift.

    Use this for side-by-side regional performance and growth/decline trends. Do not use to
    compare against budget targets (use target_vs_actual).
    Returns: Regional breakdown with explicit comparison date windows and Net Revenue % shift.
    """
    return service.compare_regions(start_date, end_date)


@mcp.tool()
def target_vs_actual(
    region: Annotated[
        str,
        Field(description="Optional region name (e.g., 'Karachi', 'Lahore', 'Islamabad', 'Faisalabad'). Leave empty for all regions."),
    ] = "",
    start_date: Annotated[
        str,
        Field(description="Optional inclusive start date in YYYY-MM-DD format. Leave empty for earliest date."),
    ] = "",
    end_date: Annotated[
        str,
        Field(description="Optional inclusive end date in YYYY-MM-DD format. Leave empty for latest date."),
    ] = "",
    prorate: Annotated[
        bool,
        Field(description="If True, pro-rates annual targets by (period_days / 365). Set False to compare against full annual target."),
    ] = True,
) -> str:
    """Compare regional Net Revenue and Net Margin against targets in regional_targets.xlsx.

    Use this to measure target attainment %, dollar variance, and margin vs. target. Do not
    use for period-over-period growth (use compare_regions).
    Returns: Per-region manager, Net/Gross Revenue, Target, Variance, Attainment %, and Net Margin.
    """
    return service.target_vs_actual(region, start_date, end_date, prorate)


@mcp.tool()
def run_sql_query(
    query: Annotated[
        str,
        Field(description="Single read-only SQLite SELECT or WITH query against the 'sales' table in data/business.db. No comments or write statements."),
    ],
) -> str:
    """Execute a read-only SQL SELECT query against data/business.db (capped at 100 rows).

    Use this only for custom ad-hoc slices or multi-column SQL aggregations not covered by
    the dedicated analytics tools. Enforces ?mode=ro and blocks writes/comments.
    Returns: Formatted query result table (max 100 rows) or a clear SQL validation error.
    """
    return service.run_sql_query(query)


if __name__ == "__main__":
    logger.info("Starting Business Analyst MCP server (stdio)...")
    mcp.run()
