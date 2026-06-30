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

import json
import re

import llm
from matching import number_from_field, vendor_similarity

# The CLOSED set of structured hints a note can produce. Both the keyword
# extractor and the LLM extractor are validated against exactly this set, so the
# LLM can never introduce a tag the rule engine doesn't understand.
ALLOWED_FLAGS = ("duplicate", "partial", "discount", "currency_review", "typo")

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
    """Deterministic keyword extractor (the default / fallback)."""
    low = text.lower()
    return {flag for flag, words in _FLAG_KEYWORDS.items() if any(w in low for w in words)}


def _flags_prompt(text: str) -> str:
    """Structured-output prompt: the LLM may only emit tags from the closed set."""
    return (
        "You classify a finance operational note into structured tags.\n"
        f"Return ONLY a JSON array using zero or more of this EXACT closed set:\n"
        f"{list(ALLOWED_FLAGS)}\n"
        "Meaning: duplicate=possible double payment; partial=partial payment with a "
        "remaining balance; discount=a discount/adjustment was applied; "
        "currency_review=a currency concern needs manual review; typo=a name/typo issue.\n"
        "Use a tag ONLY if the note clearly implies it. Return [] if none apply.\n"
        "Output ONLY the JSON array, no prose.\n\n"
        f'NOTE: "{text}"'
    )


def _parse_flags(raw: str | None) -> set[str] | None:
    """Parse + VALIDATE the LLM output against ALLOWED_FLAGS. None => fall back.

    Anything outside the closed set is silently dropped, so a hallucinated tag
    can never reach the rule engine.
    """
    if not raw:
        return None
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end == -1:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    return {f for f in data if isinstance(f, str) and f in ALLOWED_FLAGS}


def _llm_flags(text: str) -> set[str] | None:
    """Ask Claude for the flags; None on any failure so the caller falls back."""
    return _parse_flags(llm.complete(_flags_prompt(text), max_tokens=80))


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


def interpret_notes(notes: list[dict], invoices: list[dict],
                    use_llm: bool = False) -> dict[str, dict]:
    """Return {invoice_id: {"flags": set[str], "texts": [str, ...]}}.

    Invoice resolution is always deterministic (ids/PO don't vary). Only the
    free-text FLAG extraction optionally uses the LLM, which is the part that is
    brittle to wording -- and even then it validates against ALLOWED_FLAGS and
    falls back to keywords. Notes remain a *secondary* signal: the rule engine's
    structured checks (amount/currency/reference) still gate every decision.
    """
    result: dict[str, dict] = {}
    for note in notes:
        text = note.get("text", "")
        invoice_id = _resolve_invoice(text, invoices)
        if invoice_id is None:
            continue
        flags = _llm_flags(text) if use_llm else None
        if flags is None:  # no key, error, or invalid output -> keyword fallback
            flags = _flags_for_text(text)
        entry = result.setdefault(invoice_id, {"flags": set(), "texts": []})
        entry["flags"] |= flags
        entry["texts"].append(text)
    return result
