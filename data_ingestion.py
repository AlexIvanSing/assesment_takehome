"""Data loading for the reconciliation assistant.

Reads the three raw sources (invoices.csv, payments.csv, notes.json) and
returns plain Python structures (list[dict]) so the rest of the pipeline does
not depend on pandas internals. Amounts are coerced to float and ids/strings
are stripped so downstream matching does not fight whitespace.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"


def _clean(value: str) -> str:
    return (value or "").strip()


def load_invoices(path: str | Path | None = None) -> list[dict]:
    path = Path(path) if path else DATA_DIR / "invoices.csv"
    rows: list[dict] = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append(
                {
                    "invoice_id": _clean(row["invoice_id"]),
                    "vendor": _clean(row["vendor"]),
                    "invoice_date": _clean(row["invoice_date"]),
                    "due_date": _clean(row["due_date"]),
                    "currency": _clean(row["currency"]),
                    "amount": float(row["amount"]),
                    "po_number": _clean(row["po_number"]),
                    "status": _clean(row["status"]),
                }
            )
    return rows


def load_payments(path: str | Path | None = None) -> list[dict]:
    path = Path(path) if path else DATA_DIR / "payments.csv"
    rows: list[dict] = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rows.append(
                {
                    "payment_id": _clean(row["payment_id"]),
                    "payment_date": _clean(row["payment_date"]),
                    "payer_name": _clean(row["payer_name"]),
                    "currency": _clean(row["currency"]),
                    "amount": float(row["amount"]),
                    "reference": _clean(row["reference"]),
                }
            )
    return rows


def load_notes(path: str | Path | None = None) -> list[dict]:
    path = Path(path) if path else DATA_DIR / "notes.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_all() -> tuple[list[dict], list[dict], list[dict]]:
    return load_invoices(), load_payments(), load_notes()
