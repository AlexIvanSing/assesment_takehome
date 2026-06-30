"""CLI entry point for the reconciliation assistant.

Usage:
    python main.py                 # print table + write output.json
    python main.py --json out.json # choose the JSON output path
    python main.py --use-llm       # rephrase explanations with Claude (needs key)
    python main.py --status Suspicious   # filter the table by status
"""

from __future__ import annotations

import argparse
import json

# Load variables from a local .env file (e.g. ANTHROPIC_API_KEY) if present.
# Optional: if python-dotenv isn't installed, env vars still work normally.
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from data_ingestion import load_all
from reconcile import reconcile


def _row(r: dict) -> tuple[str, ...]:
    inv = r["invoice_id"] or "-"
    pays = ", ".join(r["matched_payment_ids"]) or "-"
    bal = "-" if r["remaining_balance"] in (None, 0, 0.0) else f"{r['remaining_balance']:,.2f}"
    return (inv, pays, r["status"], f"{r['confidence']:.2f}", bal, r["suggested_action"])


def print_table(results: list[dict]) -> None:
    headers = ("INVOICE", "PAYMENT(S)", "STATUS", "CONF", "REMAINING", "SUGGESTED ACTION")
    rows = [headers] + [_row(r) for r in results]
    widths = [max(len(row[i]) for row in rows) for i in range(len(headers))]

    def fmt(row):
        return "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row))

    print(fmt(headers))
    print("  ".join("-" * w for w in widths))
    for r in results:
        print(fmt(_row(r)))


def print_details(results: list[dict]) -> None:
    print("\nDETAILS\n" + "=" * 70)
    for r in results:
        label = r["invoice_id"] or f"(orphan) {', '.join(r['matched_payment_ids'])}"
        print(f"\n[{r['status']}] {label}  (confidence {r['confidence']:.2f})")
        print(f"  {r['explanation']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Invoice/payment reconciliation assistant")
    parser.add_argument("--json", default="output.json", help="JSON output path")
    parser.add_argument("--use-llm", action="store_true", help="use Claude for explanations")
    parser.add_argument("--status", help="filter the table by a single status")
    parser.add_argument("--no-details", action="store_true", help="hide the per-row details")
    args = parser.parse_args()

    invoices, payments, notes = load_all()
    results = reconcile(invoices, payments, notes, use_llm=args.use_llm)

    shown = [r for r in results if not args.status or r["status"] == args.status]
    print_table(shown)
    if not args.no_details:
        print_details(shown)

    with open(args.json, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    print(f"\nWrote {len(results)} results to {args.json}")


if __name__ == "__main__":
    main()
