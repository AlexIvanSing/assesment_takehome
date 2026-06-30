"""Tests for the matching logic and the tricky reconciliation edge cases.

Run with:  pytest -q
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from data_ingestion import load_all
from matching import number_from_field, reference_match, refs_from_reference
from notes import _parse_flags
from reconcile import reconcile


@pytest.fixture(scope="module")
def results():
    invoices, payments, notes = load_all()
    return {r["invoice_id"]: r for r in reconcile(invoices, payments, notes)}, \
        reconcile(invoices, payments, notes)


# --- signal extraction --------------------------------------------------------
@pytest.mark.parametrize(
    "reference,expected_inv,expected_po",
    [
        ("Payment for invoice 1001", {1001}, set()),
        ("INV1002", {1002}, set()),
        ("Partial payment PO-8893", set(), {8893}),
        ("Invoice 1005 discount applied", {1005}, set()),
        ("Payment for INV-1007", {1007}, set()),
        ("No invoice reference", set(), set()),
    ],
)
def test_reference_extraction(reference, expected_inv, expected_po):
    refs = refs_from_reference(reference)
    assert refs["invoice"] == expected_inv
    assert refs["po"] == expected_po


def test_number_from_clean_field():
    assert number_from_field("INV-1001") == 1001
    assert number_from_field("PO-8891") == 8891


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('["duplicate"]', {"duplicate"}),
        ('here you go: ["discount", "typo"]', {"discount", "typo"}),
        ('["duplicate", "banana", "explode"]', {"duplicate"}),  # invalid tags dropped
        ("[]", set()),
        ("not json at all", None),                              # -> caller falls back
        (None, None),
    ],
)
def test_llm_flag_parsing_is_validated(raw, expected):
    assert _parse_flags(raw) == expected


def test_reference_match_types():
    inv = {"invoice_id": "INV-1001", "po_number": "PO-8891", "vendor": "ACME"}
    assert reference_match(inv, {"reference": "Payment for invoice 1001"}) == "invoice_id"
    inv2 = {"invoice_id": "INV-1003", "po_number": "PO-8893", "vendor": "Blue Ocean"}
    assert reference_match(inv2, {"reference": "Partial payment PO-8893"}) == "po_number"


# --- end-to-end edge cases ----------------------------------------------------
def test_exact_match_with_typo(results):
    by_id, _ = results
    r = by_id["INV-1001"]
    assert r["status"] == "Matched"
    assert r["matched_payment_ids"] == ["PAY-9001"]
    assert r["remaining_balance"] == 0.0
    assert r["confidence"] >= 0.9


def test_partial_match_has_remaining_balance(results):
    by_id, _ = results
    r = by_id["INV-1003"]
    assert r["status"] == "Partial Match"
    assert r["remaining_balance"] == pytest.approx(1300.0)


def test_discount_is_matched_not_partial(results):
    by_id, _ = results
    r = by_id["INV-1005"]
    assert r["status"] == "Matched"
    assert r["remaining_balance"] == 0.0


def test_duplicate_is_suspicious(results):
    by_id, _ = results
    r = by_id["INV-1007"]
    assert r["status"] == "Suspicious"
    assert set(r["matched_payment_ids"]) == {"PAY-9007", "PAY-9008"}


def test_currency_mismatch_needs_review(results):
    by_id, _ = results
    r = by_id["INV-1008"]
    assert r["status"] == "Needs Review"
    assert r["matched_payment_ids"] == ["PAY-9009"]


def test_po_match_with_unknown_payer_still_matches(results):
    by_id, _ = results
    r = by_id["INV-1004"]
    assert r["status"] == "Matched"
    assert r["matched_payment_ids"] == ["PAY-9004"]


def test_orphan_payment_is_unmatched(results):
    _, all_results = results
    orphans = [r for r in all_results if r["invoice_id"] is None]
    assert len(orphans) == 1
    assert orphans[0]["matched_payment_ids"] == ["PAY-9010"]
    assert orphans[0]["status"] == "Unmatched"


def test_every_payment_is_accounted_for(results):
    _, all_results = results
    seen = {pid for r in all_results for pid in r["matched_payment_ids"]}
    assert seen == {f"PAY-900{i}" for i in range(1, 10)} | {"PAY-9010"}


def test_output_has_all_required_fields(results):
    _, all_results = results
    required = {"invoice_id", "matched_payment_ids", "status", "confidence",
                "remaining_balance", "suggested_action", "explanation"}
    for r in all_results:
        assert required <= set(r)
