"""Operational-notes interpretation (the 'assisted reasoning' layer).

Notes are short, human-written messages ("ACME confirmed payment...", "possible
duplicate...", "EUR payment should be reviewed"). They do NOT decide a match;
they add context flags that nudge confidence and feed the explanation.

This implementation is a deterministic keyword/regex interpreter so the tool
runs offline with no API key. It is structured exactly like the contract a real
LLM call would fulfill (note text -> {invoice_id, flags}). See explain.py and
the README for the LLM prompt this mirrors.
"""

from __future__ import annotations

import re

from matching import number_from_field, vendor_similarity

# A flag is a structured hint extracted from a note. Each maps to keywords.
_FLAG_KEYWORDS = {
    "duplicate": ["twice", "duplicate", "same payment", "second payment", "double"],
    "partial": ["partial", "remaining balance", "rest will be paid", "next week"],
    "discount": ["discount", "adjustment", "early payment"],
    "currency_review": ["eur", "currency", "manually reviewed", "manual review"],
    "typo": ["typo", "misspelled", "bank export"],
}

_INV_TOKEN = re.compile(r"INV[-#\s]?0*(\d+)", re.IGNORECASE)
_PO_TOKEN = re.compile(r"PO[-#\s]?0*(\d+)", re.IGNORECASE)


def _flags_for_text(text: str) -> set[str]:
    low = text.lower()
    return {flag for flag, words in _FLAG_KEYWORDS.items() if any(w in low for w in words)}


def _resolve_invoice(text: str, invoices: list[dict]) -> str | None:
    """Map a note to an invoice via INV id, then PO number, then vendor name."""
    inv_ids = {int(n) for n in _INV_TOKEN.findall(text)}
    po_ids = {int(n) for n in _PO_TOKEN.findall(text)}

    for inv in invoices:
        if number_from_field(inv["invoice_id"]) in inv_ids:
            return inv["invoice_id"]
    for inv in invoices:
        if number_from_field(inv["po_number"]) in po_ids:
            return inv["invoice_id"]

    # No explicit id -> fall back to vendor name mention (e.g. the Nova note).
    best, best_score = None, 0.0
    for inv in invoices:
        # compare the vendor name against the note text token-wise
        score = vendor_similarity(inv["vendor"], text)
        if inv["vendor"].lower() in text.lower():
            score = max(score, 95.0)
        if score > best_score:
            best, best_score = inv["invoice_id"], score
    return best if best_score >= 90 else None


def interpret_notes(notes: list[dict], invoices: list[dict]) -> dict[str, dict]:
    """Return {invoice_id: {"flags": set[str], "texts": [str, ...]}}."""
    result: dict[str, dict] = {}
    for note in notes:
        text = note.get("text", "")
        invoice_id = _resolve_invoice(text, invoices)
        if invoice_id is None:
            continue
        entry = result.setdefault(invoice_id, {"flags": set(), "texts": []})
        entry["flags"] |= _flags_for_text(text)
        entry["texts"].append(text)
    return result
