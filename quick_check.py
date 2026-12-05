from server import service

print("=== compare_regions (H1 vs H2) ===")
print(service.compare_regions())

print("\n=== compare_regions (Nov 2026) ===")
print(service.compare_regions("2026-11-01", "2026-11-30"))

print("\n=== target_vs_actual Karachi ===")
print(service.target_vs_actual("Karachi"))

print("\n=== sales_summary (Nov) ===")
print(service.sales_summary("2026-11-01", "2026-11-30"))

print("\n=== SQL guard tests ===")
tests = [
    "DROP TABLE sales",
    "SELECT 1; DROP TABLE sales",
    "WITH x AS (SELECT 1) DELETE FROM sales",
    "dRoP TABLE sales",
    "SELECT 1 /* x */; DROP TABLE sales",
    "ATTACH DATABASE 'x.db' AS x",
    "PRAGMA writable_schema=1",
    "SELECT product, COUNT(*) FROM sales WHERE refund_reason='Defective' GROUP BY product",
    "SELECT * FROM sales WHERE product LIKE '%update%' LIMIT 3",
]
for q in tests:
    print(f"\n> {q}\n{service.run_sql_query(q)[:200]}")

print("\n=== Edge cases ===")
print(service.sales_summary("2027-01-01", "2027-03-31"))
print(service.sales_summary("2026-13-45", "2026-12-02"))
print(service.describe_data("../../secrets.txt"))