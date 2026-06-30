"""Signal extraction and payment->invoice matching.

This module is deliberately rule-based. It produces *signals* (which reference
matched, how similar the vendor names are) that the reconciliation engine turns
into a status and a confidence score. No LLM is involved in any matching
decision.
"""

from __future__ import annotations

import re

# --- vendor similarity (rapidfuzz if available, stdlib fallback otherwise) ---
try:
    from rapidfuzz import fuzz

    def vendor_similarity(a: str, b: str) -> float:
        """0-100 similarity, order-insensitive (token sort)."""
        return float(fuzz.token_sort_ratio(a or "", b or ""))

except ImportError:  # pragma: no cover - fallback path
    from difflib import SequenceMatcher

    def _norm(s: str) -> str:
        return " ".join(sorted((s or "").lower().split()))

    def vendor_similarity(a: str, b: str) -> float:
        return SequenceMatcher(None, _norm(a), _norm(b)).ratio() * 100.0


# --- reference parsing --------------------------------------------------------
# References are messy free text: "Payment for invoice 1001", "INV1002",
# "Partial payment PO-8893", "PO-8894", "Invoice 1005 discount applied".
# We extract invoice numbers and PO numbers SEPARATELY so we can tell *which*
# signal matched (an explicit invoice id is stronger than a PO number) and so we
# can explain it to the operator.
_INV_RE = re.compile(r"(?:INV|invoice)[-#\s]?0*(\d+)", re.IGNORECASE)
_PO_RE = re.compile(r"PO[-#\s]?0*(\d+)", re.IGNORECASE)
_NUM_RE = re.compile(r"0*(\d{3,})")


def refs_from_reference(reference: str) -> dict[str, set[int]]:
    """Pull invoice-number and PO-number signals out of a free-text reference."""
    text = reference or ""
    return {
        "invoice": {int(n) for n in _INV_RE.findall(text)},
        "po": {int(n) for n in _PO_RE.findall(text)},
    }


def number_from_field(value: str) -> int | None:
    """Pull the numeric id out of a clean field like 'INV-1001' or 'PO-8891'."""
    m = _NUM_RE.search(str(value or ""))
    return int(m.group(1)) if m else None


def reference_match(invoice: dict, payment: dict) -> str | None:
    """Does this payment's reference point at this invoice?

    Returns the match type ('invoice_id' or 'po_number') or None. An explicit
    invoice id wins over a PO number when both are present.
    """
    refs = refs_from_reference(payment["reference"])
    inv_num = number_from_field(invoice["invoice_id"])
    po_num = number_from_field(invoice["po_number"])

    if inv_num is not None and inv_num in refs["invoice"]:
        return "invoice_id"
    if po_num is not None and po_num in refs["po"]:
        return "po_number"
    return None
