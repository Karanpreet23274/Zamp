"""Deterministic business rules. Pure functions - no I/O - so every decision is testable and explainable.

Each check returns Findings. A Finding carries a rule id, a severity and a plain-English message.
The decision engine maps severities to an outcome:
    any 'reject'  -> REJECT
    any 'hold'    -> HOLD (needs a human)
    otherwise     -> APPROVE   ('info' findings are recorded as notes)
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from rapidfuzz import fuzz, process

from .schemas import InvoiceExtraction

Severity = Literal["info", "hold", "reject"]
CENT = Decimal("0.01")
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_LEGAL_SUFFIXES = re.compile(r"\b(pvt|private|ltd|limited|llp|inc|co|company|industries|the)\b\.?", re.I)


@dataclass
class Finding:
    rule: str
    severity: Severity
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class VendorRec:
    vendor_id: str
    name: str
    aliases: list[str]
    gstin: str | None
    status: str


@dataclass
class POLineRec:
    description: str
    quantity: Decimal
    unit_price: Decimal


@dataclass
class PORec:
    po_number: str
    vendor_id: str
    status: str
    net_amount: Decimal
    billed_amount: Decimal
    tax_rate_percent: Decimal
    lines: list[POLineRec] = field(default_factory=list)

    @property
    def remaining(self) -> Decimal:
        return self.net_amount - self.billed_amount


@dataclass
class LedgerRec:
    vendor_id: str
    invoice_number: str
    invoice_number_norm: str
    invoice_date: str | None
    total: Decimal
    file_sha256: str
    run_id: str | None


def money(x: float | Decimal | None) -> Decimal | None:
    if x is None:
        return None
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt_inr(x: Decimal | None) -> str:
    if x is None:
        return "-"
    neg = x < 0
    whole, frac = f"{abs(x):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{'-' if neg else ''}₹{whole}.{frac}"


def tolerance(amount: Decimal, pct: Decimal, abs_cap: Decimal) -> Decimal:
    """Allowed variance: pct of amount or abs_cap, whichever is lower."""
    return min((abs(amount) * pct / 100).quantize(CENT), abs_cap)


def normalize_invoice_number(num: str | None) -> str:
    """INV-0457, inv 457 and INV/457 all normalise to INV457 (strip separators and leading zeros)."""
    if not num:
        return ""
    tokens = re.findall(r"[A-Za-z]+|\d+", num.upper())
    return "".join((t.lstrip("0") or "0") if t.isdigit() else t for t in tokens)


def _clean_name(name: str) -> str:
    return re.sub(r"\s+", " ", _LEGAL_SUFFIXES.sub(" ", name.lower())).strip()


# ---------------------------------------------------------------- stage: validate
def validate_fields(ex: InvoiceExtraction, today: date, min_conf: float, max_age_days: int,
                    pct: Decimal, abs_cap: Decimal) -> tuple[list[Finding], dict]:
    f: list[Finding] = []
    detail: dict = {}
    if not ex.is_invoice:
        return [Finding("NOT_AN_INVOICE", "reject", "The document does not look like a vendor invoice.")], detail

    for name, label in (("invoice_number", "invoice number"), ("invoice_date", "invoice date"),
                        ("total", "total amount"), ("vendor_name", "vendor name")):
        if getattr(ex, name) in (None, ""):
            f.append(Finding("MISSING_FIELD", "hold", f"The {label} is missing - ask the vendor for a corrected invoice."))

    # Date sanity
    if ex.invoice_date:
        try:
            d = date.fromisoformat(ex.invoice_date)
            if d > today:
                f.append(Finding("FUTURE_DATE", "hold", f"Invoice is dated in the future ({d.isoformat()})."))
            elif (today - d).days > max_age_days:
                f.append(Finding("STALE_INVOICE", "hold", f"Invoice is {(today - d).days} days old (limit {max_age_days})."))
        except ValueError:
            f.append(Finding("BAD_DATE", "hold", f"Invoice date '{ex.invoice_date}' could not be read as a date."))

    # Arithmetic
    total = money(ex.total)
    lines_sum = money(sum((li.amount or 0) for li in ex.line_items)) if ex.line_items else None
    for li in ex.line_items:
        if li.quantity is not None and li.unit_price is not None and li.amount is not None:
            calc = money(li.quantity * li.unit_price)
            if abs(calc - money(li.amount)) > Decimal("1.00"):
                f.append(Finding("LINE_MATH", "hold",
                                 f"Line '{li.description[:40]}': {li.quantity:g} × {li.unit_price:g} = {fmt_inr(calc)}, "
                                 f"but invoice shows {fmt_inr(money(li.amount))}."))
    net, tax = money(ex.subtotal), money(ex.tax_amount)
    rate = Decimal(str(ex.tax_rate_percent)) if ex.tax_rate_percent is not None else None
    if ex.prices_include_tax and total is not None:
        if net is None or tax is None:
            r = rate if rate is not None else Decimal("18")
            net = (total / (1 + r / 100)).quantize(CENT)
            tax = total - net
            f.append(Finding("TAX_INCLUSIVE", "info",
                             f"Prices are GST-inclusive; derived net {fmt_inr(net)} + tax {fmt_inr(tax)} at {r:g}%."))
    if net is None and lines_sum is not None and not ex.prices_include_tax:
        net = lines_sum
    if lines_sum is not None and net is not None and not ex.prices_include_tax:
        if abs(lines_sum - net) > tolerance(net, pct, abs_cap):
            f.append(Finding("SUBTOTAL_MISMATCH", "hold",
                             f"Line items add up to {fmt_inr(lines_sum)} but subtotal says {fmt_inr(net)}."))
    if net is not None and tax is not None and total is not None:
        if abs(net + tax - total) > Decimal("1.00"):
            f.append(Finding("TOTAL_MISMATCH", "hold",
                             f"Subtotal {fmt_inr(net)} + tax {fmt_inr(tax)} = {fmt_inr(net + tax)}, "
                             f"but total says {fmt_inr(total)}."))
    if net is None and total is not None:
        net = total  # last resort; flagged by reconciliation if it matters

    # GSTIN format (Indian GST registration)
    if ex.vendor_gstin and not GSTIN_RE.match(ex.vendor_gstin.replace(" ", "").upper()):
        f.append(Finding("BAD_GSTIN", "hold", f"Vendor GSTIN '{ex.vendor_gstin}' is not a valid GSTIN format."))

    # Confidence of the reader
    low = [k.replace("_", " ") for k, v in ex.confidence.model_dump().items()
           if v < min_conf and getattr(ex, k, None) not in (None, "")]
    if low:
        f.append(Finding("LOW_CONFIDENCE", "hold",
                         f"The document was hard to read; verify by eye: {', '.join(low)}."))

    detail.update(net_amount=str(net) if net is not None else None, tax_amount=str(tax) if tax is not None else None,
                  total=str(total) if total is not None else None,
                  lines_sum=str(lines_sum) if lines_sum is not None else None)
    return f, detail


# ---------------------------------------------------------------- stage: vendor
def match_vendor(ex: InvoiceExtraction, vendors: list[VendorRec]) -> tuple[VendorRec | None, list[Finding], dict]:
    gstin = (ex.vendor_gstin or "").replace(" ", "").upper()
    if gstin:
        for v in vendors:
            if v.gstin and v.gstin.upper() == gstin:
                f = _vendor_status(v)
                name_score = fuzz.token_sort_ratio(_clean_name(ex.vendor_name or ""), _clean_name(v.name))
                if ex.vendor_name and name_score < 60:
                    f.append(Finding("VENDOR_NAME_MISMATCH", "hold",
                                     f"GSTIN belongs to {v.name}, but the invoice is issued by '{ex.vendor_name}'."))
                return v, f, {"method": "GSTIN exact match", "score": 100}
    if not ex.vendor_name:
        return None, [Finding("VENDOR_UNKNOWN", "reject", "No vendor name or GSTIN found on the invoice.")], {}
    choices = {}
    for v in vendors:
        for n in [v.name, *v.aliases]:
            choices[_clean_name(n)] = v
    best = process.extractOne(_clean_name(ex.vendor_name), list(choices), scorer=fuzz.token_sort_ratio)
    if best and best[1] >= 88:
        v = choices[best[0]]
        f = _vendor_status(v)
        if gstin and v.gstin and gstin != v.gstin.upper():
            f.append(Finding("GSTIN_MISMATCH", "hold",
                             f"Name matches {v.name} but GSTIN {gstin} differs from the vendor master ({v.gstin})."))
        return v, f, {"method": "Name match", "score": round(best[1])}
    return None, [Finding("VENDOR_UNKNOWN", "reject",
                          f"'{ex.vendor_name}' is not in the approved vendor master - start vendor onboarding first.")], \
        {"closest": best[0] if best else None, "score": round(best[1]) if best else 0}


def _vendor_status(v: VendorRec) -> list[Finding]:
    if v.status == "blocked":
        return [Finding("VENDOR_BLOCKED", "reject", f"{v.name} is blocked in the vendor master - payments are not allowed.")]
    if v.status != "approved":
        return [Finding("VENDOR_NOT_APPROVED", "hold", f"{v.name} has status '{v.status}', not approved.")]
    return []


# ---------------------------------------------------------------- stage: PO match
def _po_similarity(ex: InvoiceExtraction, po: PORec, net: Decimal | None) -> float:
    """0..1 score: how well invoice lines describe this PO's lines, plus amount fit."""
    if not po.lines or not ex.line_items:
        return 0.0
    desc_scores = []
    for li in ex.line_items:
        desc_scores.append(max(fuzz.token_set_ratio(li.description.lower(), pl.description.lower()) for pl in po.lines) / 100)
    score = sum(desc_scores) / len(desc_scores)
    if net is not None and po.remaining > 0:
        score = 0.85 * score + 0.15 * (1.0 if net <= po.remaining else 0.0)
    return round(score, 3)


def match_po(ex: InvoiceExtraction, vendor: VendorRec | None, pos: list[PORec], net: Decimal | None,
             min_score: float) -> tuple[PORec | None, list[Finding], dict]:
    if ex.po_reference:
        ref = re.sub(r"[^A-Z0-9]", "", ex.po_reference.upper())
        po = next((p for p in pos if re.sub(r"[^A-Z0-9]", "", p.po_number.upper()) == ref), None)
        if po is None:
            return None, [Finding("PO_NOT_FOUND", "hold",
                                  f"PO '{ex.po_reference}' does not exist in the procurement system.")], {"method": "explicit"}
        f = []
        if vendor and po.vendor_id != vendor.vendor_id:
            f.append(Finding("PO_VENDOR_MISMATCH", "hold",
                             f"{po.po_number} was raised for a different vendor ({po.vendor_id})."))
        if po.status != "open":
            f.append(Finding("PO_CLOSED", "hold", f"{po.po_number} is {po.status}."))
        return po, f, {"method": "Explicit PO on invoice", "confidence": 1.0}

    if vendor is None:
        return None, [Finding("PO_MISSING", "hold", "No PO reference and vendor unknown - cannot infer a PO.")], {}
    candidates = [p for p in pos if p.vendor_id == vendor.vendor_id and p.status == "open"]
    scored = sorted(((_po_similarity(ex, p, net), p) for p in candidates), key=lambda t: t[0], reverse=True)
    ranking = [{"po_number": p.po_number, "score": s} for s, p in scored]
    if not scored or scored[0][0] < min_score:
        return None, [Finding("PO_MISSING", "hold",
                              "No PO number on the invoice and no open PO for this vendor matches the items - "
                              "route to procurement.")], {"method": "Inferred", "candidates": ranking}
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.10:
        return None, [Finding("PO_AMBIGUOUS", "hold",
                              f"No PO number on the invoice; it could match {scored[0][1].po_number} or "
                              f"{scored[1][1].po_number}. A buyer must choose.")], {"method": "Inferred", "candidates": ranking}
    best_score, po = scored[0]
    return po, [Finding("PO_INFERRED", "info",
                        f"No PO number printed; matched to {po.po_number} from vendor + line items "
                        f"(confidence {best_score:.2f}).")], {"method": "Inferred from line items", "confidence": best_score,
                                                             "candidates": ranking}


# ---------------------------------------------------------------- stage: reconcile
def reconcile(ex: InvoiceExtraction, po: PORec | None, net: Decimal | None, tax: Decimal | None,
              pct: Decimal, abs_cap: Decimal) -> tuple[list[Finding], dict]:
    if po is None or net is None:
        return [], {}
    f: list[Finding] = []
    tol = tolerance(po.remaining if po.remaining > 0 else po.net_amount, pct, abs_cap)
    over = net - po.remaining
    detail = {"po_net": str(po.net_amount), "already_billed": str(po.billed_amount),
              "remaining_before": str(po.remaining), "invoice_net": str(net), "tolerance": str(tol),
              "remaining_after": str(po.remaining - net)}
    if po.remaining <= 0:
        f.append(Finding("PO_EXHAUSTED", "hold", f"{po.po_number} is already fully billed."))
    elif over > tol:
        f.append(Finding("OVER_PO_BALANCE", "hold",
                         f"Invoice net {fmt_inr(net)} exceeds the remaining balance on {po.po_number} "
                         f"({fmt_inr(po.remaining)}) by {fmt_inr(over)} - beyond the {fmt_inr(tol)} tolerance."))
    elif over > 0:
        f.append(Finding("WITHIN_TOLERANCE", "info",
                         f"Invoice is {fmt_inr(over)} over the remaining PO balance, within the {fmt_inr(tol)} tolerance."))
    if po.billed_amount > 0 and over <= tol:
        f.append(Finding("PARTIAL_BILLING", "info",
                         f"{po.po_number} already has {fmt_inr(po.billed_amount)} billed; this invoice uses "
                         f"{fmt_inr(net)} of the remaining {fmt_inr(po.remaining)}."))

    # Unit price check against PO lines (catches silent price increases)
    for li in ex.line_items:
        if li.unit_price is None:
            continue
        best = max(po.lines, key=lambda pl: fuzz.token_set_ratio(li.description.lower(), pl.description.lower()), default=None)
        if best is None or fuzz.token_set_ratio(li.description.lower(), best.description.lower()) < 80:
            continue
        price = money(li.unit_price)
        if ex.prices_include_tax:
            price = (price / (1 + po.tax_rate_percent / 100)).quantize(CENT)
        if price - best.unit_price > tolerance(best.unit_price, pct, abs_cap):
            f.append(Finding("PRICE_VARIANCE", "hold",
                             f"'{li.description[:40]}' billed at {fmt_inr(price)}/unit vs PO price {fmt_inr(best.unit_price)}."))

    # Tax rate check
    if tax is not None and net and net > 0:
        eff = (tax / net * 100).quantize(Decimal("0.1"))
        if abs(eff - po.tax_rate_percent) > Decimal("0.5"):
            f.append(Finding("TAX_RATE_MISMATCH", "hold",
                             f"Tax charged is {eff}% but {po.po_number} specifies {po.tax_rate_percent:g}%."))
        detail["effective_tax_rate"] = str(eff)
    return f, detail


# ---------------------------------------------------------------- stage: duplicates
def check_duplicates(ex: InvoiceExtraction, vendor: VendorRec | None, sha256: str, total: Decimal | None,
                     ledger: list[LedgerRec], window_days: int) -> tuple[list[Finding], dict]:
    f: list[Finding] = []
    for e in ledger:
        if e.file_sha256 == sha256:
            return [Finding("DUPLICATE_FILE", "reject",
                            f"This exact file was already processed and paid as {e.invoice_number}.")], \
                {"matched_run_id": e.run_id, "match": "identical file"}
    if vendor is None:
        return f, {}
    norm = normalize_invoice_number(ex.invoice_number)
    vendor_entries = [e for e in ledger if e.vendor_id == vendor.vendor_id]
    for e in vendor_entries:
        if norm and e.invoice_number_norm == norm:
            same = e.invoice_number == (ex.invoice_number or "")
            how = "the same invoice number" if same else f"'{ex.invoice_number}' ≈ '{e.invoice_number}' after normalising"
            return [Finding("DUPLICATE_INVOICE", "reject",
                            f"Already paid: {vendor.name} invoice {e.invoice_number} ({fmt_inr(e.total)}) - {how}.")], \
                {"matched_run_id": e.run_id, "match": how, "normalized": norm}
    if total is not None and ex.invoice_date:
        try:
            d = date.fromisoformat(ex.invoice_date)
        except ValueError:
            d = None
        for e in vendor_entries:
            if d and e.invoice_date and abs(e.total - total) <= Decimal("1.00"):
                if abs((date.fromisoformat(e.invoice_date) - d).days) <= window_days:
                    f.append(Finding("POSSIBLE_DUPLICATE", "hold",
                                     f"Same vendor and amount ({fmt_inr(total)}) as invoice {e.invoice_number} "
                                     f"posted within {window_days} days - confirm this is a separate supply."))
                    return f, {"matched_run_id": e.run_id, "match": "same amount, close date"}
    return f, {"checked_against": len(vendor_entries), "normalized": norm}


# ---------------------------------------------------------------- decision
NEXT_ACTIONS = {
    "VENDOR_BLOCKED": "Do not pay. Notify procurement/compliance that a blocked vendor submitted an invoice.",
    "VENDOR_UNKNOWN": "Return to sender, or start vendor onboarding if this supplier is legitimate.",
    "DUPLICATE_INVOICE": "Do not pay. Reply to the vendor with the original payment reference.",
    "DUPLICATE_FILE": "Do not pay. This file was already processed.",
    "NOT_AN_INVOICE": "Discard or forward to the right team - this is not an invoice.",
    "OVER_PO_BALANCE": "Route to the PO owner: approve a PO amendment or ask the vendor to re-bill within the PO.",
    "PO_AMBIGUOUS": "Ask the requester which PO this belongs to, or ask the vendor to quote the PO number.",
    "PO_MISSING": "Ask procurement to raise/identify a PO, or request the PO number from the vendor.",
    "PO_NOT_FOUND": "Check the PO number with the vendor; it may be mistyped or from another entity.",
    "LOW_CONFIDENCE": "A reviewer should compare the flagged fields against the original document.",
    "MISSING_FIELD": "Ask the vendor for a corrected invoice with the missing details.",
    "POSSIBLE_DUPLICATE": "Confirm with the vendor that this is a separate supply before paying.",
    "PRICE_VARIANCE": "Ask the buyer to confirm the new price or request a credit note.",
    "TAX_RATE_MISMATCH": "Ask the vendor for a corrected tax invoice.",
}
_PRIORITY = ["VENDOR_BLOCKED", "DUPLICATE_FILE", "DUPLICATE_INVOICE", "NOT_AN_INVOICE", "VENDOR_UNKNOWN",
             "OVER_PO_BALANCE", "PO_AMBIGUOUS", "PO_NOT_FOUND", "PO_MISSING", "PRICE_VARIANCE", "TAX_RATE_MISMATCH",
             "POSSIBLE_DUPLICATE", "MISSING_FIELD", "LOW_CONFIDENCE"]


def decide(findings: list[Finding], vendor_name: str | None, total: Decimal | None, po_number: str | None) -> dict:
    rejects = [x for x in findings if x.severity == "reject"]
    holds = [x for x in findings if x.severity == "hold"]
    infos = [x for x in findings if x.severity == "info"]
    who = vendor_name or "Unknown vendor"
    amt = fmt_inr(total)
    if rejects:
        decision, key = "REJECT", rejects
        headline = f"Reject {who} invoice for {amt}: {rejects[0].message}"
    elif holds:
        decision, key = "HOLD", holds
        more = f" (+{len(holds) - 1} more issue{'s' if len(holds) > 2 else ''})" if len(holds) > 1 else ""
        headline = f"Hold {who} invoice for {amt} for review: {holds[0].message}{more}"
    else:
        decision, key = "APPROVE", []
        headline = f"Approve {who} invoice for {amt}" + (f" against {po_number}." if po_number else ".")
    rules = [x.rule for x in key]
    action = next((NEXT_ACTIONS[r] for r in _PRIORITY if r in rules), None)
    if decision == "APPROVE":
        action = "Posted to the ledger and scheduled for payment per terms."
    ordered = rejects + holds + infos
    return {"decision": decision, "headline": headline, "next_action": action,
            "reasons": [x.to_dict() for x in ordered]}


def today() -> date:
    return date.today()


__all__ = [
    "Finding", "LedgerRec", "PORec", "POLineRec", "VendorRec", "check_duplicates", "decide", "fmt_inr", "match_po",
    "match_vendor", "money", "normalize_invoice_number", "reconcile", "timedelta", "today", "tolerance", "validate_fields",
]
