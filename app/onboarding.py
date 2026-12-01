"""Human-confirmed onboarding: turn a rejected/held real invoice into a vendor + PO, then re-check it.

Design rule: the invoice never approves itself. The AI's reading only *pre-fills* a form; an admin reviews
and confirms it (with CSRF + session), the change is written to the audit log, and only then does a
re-check run every rule again. Failures that onboarding must never paper over (blocked vendor, duplicate,
arithmetic errors, low confidence) are not eligible.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from .db import AuditEvent, POLine, PurchaseOrder, Run, SessionLocal, Vendor, utcnow
from .rules import GSTIN_RE

FIXABLE = {"VENDOR_UNKNOWN", "PO_MISSING", "PO_NOT_FOUND"}
CENT = Decimal("0.01")


class OnboardLine(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    quantity: Decimal = Field(gt=0, le=Decimal("1000000"))
    unit_price: Decimal = Field(ge=0, le=Decimal("1000000000"))


class OnboardBody(BaseModel):
    vendor_name: str = Field(min_length=2, max_length=200)
    gstin: str | None = Field(default=None, max_length=20)
    po_number: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9][A-Za-z0-9/_-]*$")
    po_description: str = Field(min_length=2, max_length=300)
    tax_rate_percent: Decimal = Field(ge=0, le=Decimal("40"))
    lines: list[OnboardLine] = Field(min_length=1, max_length=50)

    @field_validator("vendor_name", "po_description")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = re.sub(r"\s+", " ", v).strip()
        if len(v) < 2:
            raise ValueError("too short")
        return v

    @field_validator("gstin")
    @classmethod
    def _gstin(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = v.replace(" ", "").upper()
        if not GSTIN_RE.match(v):
            raise ValueError("not a valid GSTIN")
        return v


class OnboardError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def eligibility(run: Run) -> tuple[bool, str]:
    """Can this run be fixed by adding a vendor and/or PO? Returns (eligible, reason shown to the user)."""
    if run.status == "running":
        return False, "This run is still in progress."
    if not run.extraction:
        return False, "Nothing was read from this document, so there is nothing to onboard."
    if run.decision == "APPROVE":
        return False, "This invoice was already approved."
    rules_hit = {r.get("rule") for r in (run.reasons or []) if r.get("severity") in ("hold", "reject")}
    if not rules_hit & FIXABLE:
        return False, "Only an unknown vendor or a missing purchase order can be fixed by onboarding."
    blockers = rules_hit - FIXABLE
    if blockers:
        names = ", ".join(sorted(blockers))
        return False, f"Other issues must be resolved first ({names}); onboarding would not make this invoice payable."
    return True, ""


def _money(x) -> Decimal | None:
    if x is None:
        return None
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


async def _next_id(session, model, column, prefix: str, width: int, start: int) -> str:
    existing = set((await session.scalars(select(column))).all())
    n = start
    while f"{prefix}{n:0{width}d}" in existing:
        n += 1
    return f"{prefix}{n:0{width}d}"


async def build_draft(run: Run) -> dict:
    """Pre-fill the onboarding form from the AI's reading. Nothing is saved here."""
    ok, reason = eligibility(run)
    if not ok:
        return {"eligible": False, "reason": reason}
    ex = run.extraction
    rate = _money(ex.get("tax_rate_percent")) or Decimal("18.00")
    inclusive = bool(ex.get("prices_include_tax"))
    lines = []
    for li in ex.get("line_items") or []:
        qty = _money(li.get("quantity")) or Decimal("1")
        price = _money(li.get("unit_price"))
        if price is None and li.get("amount") is not None:
            price = (_money(li["amount"]) / qty).quantize(CENT)
        if price is None:
            continue
        if inclusive:
            price = (price / (1 + rate / 100)).quantize(CENT)
        lines.append({"description": (li.get("description") or "Item")[:300], "quantity": str(qty), "unit_price": str(price)})
    if not lines:
        net = _money(ex.get("subtotal")) or _money(ex.get("total")) or Decimal("0")
        lines = [{"description": "Invoice total (no line items read)", "quantity": "1", "unit_price": str(net)}]

    async with SessionLocal() as s:
        vendor = await s.get(Vendor, run.vendor_id) if run.vendor_id else None
        gstin = (ex.get("vendor_gstin") or "").replace(" ", "").upper() or None
        if vendor is None and gstin:
            vendor = (await s.scalars(select(Vendor).where(Vendor.gstin == gstin))).first()
        ref = (ex.get("po_reference") or "").strip()
        ref_free = bool(ref) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/_-]{2,31}", ref) and await s.get(PurchaseOrder, ref) is None
        po_number = ref if ref_free else await _next_id(s, PurchaseOrder, PurchaseOrder.po_number, "PO-", 4, 2001)
    return {
        "eligible": True,
        "vendor": {"exists": vendor is not None, "vendor_id": vendor.vendor_id if vendor else None,
                   "name": vendor.name if vendor else (ex.get("vendor_name") or ""),
                   "gstin": vendor.gstin if vendor else gstin, "status": vendor.status if vendor else None},
        "po": {"po_number": po_number, "uses_invoice_reference": bool(ref_free),
               "description": f"Raised for invoice {ex.get('invoice_number') or 'without number'}"[:300],
               "tax_rate_percent": str(rate), "lines": lines, "prices_were_tax_inclusive": inclusive},
    }


async def onboard(run: Run, body: OnboardBody, actor: str) -> dict:
    """Create the vendor (if needed) and the PO in one transaction, with an audit trail."""
    ok, reason = eligibility(run)
    if not ok:
        raise OnboardError(409, reason)
    async with SessionLocal() as s:
        vendor = await s.get(Vendor, run.vendor_id) if run.vendor_id else None
        if vendor is None and body.gstin:
            vendor = (await s.scalars(select(Vendor).where(Vendor.gstin == body.gstin))).first()
        if vendor is not None and vendor.status != "approved":
            raise OnboardError(409, f"{vendor.name} is {vendor.status} in the vendor master and can't be given a PO.")
        if await s.get(PurchaseOrder, body.po_number) is not None:
            raise OnboardError(409, f"PO {body.po_number} already exists. Choose another PO number.")
        # An invoice that quotes a PO number must get exactly that PO, or the re-check would still fail.
        quoted = (run.extraction.get("po_reference") or "").strip()
        rules_hit = {r.get("rule") for r in (run.reasons or [])}
        if "PO_NOT_FOUND" in rules_hit and quoted:
            norm = lambda x: re.sub(r"[^A-Z0-9]", "", x.upper())  # noqa: E731
            if norm(quoted) != norm(body.po_number):
                raise OnboardError(400, f"The invoice quotes PO {quoted}; create the PO with that number.")

        created_vendor = False
        if vendor is None:
            vendor = Vendor(vendor_id=await _next_id(s, Vendor, Vendor.vendor_id, "V", 3, 1), name=body.vendor_name,
                            aliases=[], gstin=body.gstin, status="approved", onboarded_from_run=run.id, onboarded_at=utcnow())
            s.add(vendor)
            await s.flush()
            created_vendor = True
        lines = [POLine(description=l.description, quantity=l.quantity.quantize(CENT), unit_price=l.unit_price.quantize(CENT))
                 for l in body.lines]
        net = sum((l.quantity * l.unit_price for l in lines), Decimal("0")).quantize(CENT)
        if net <= 0:
            raise OnboardError(400, "The purchase order total must be more than zero.")
        po = PurchaseOrder(po_number=body.po_number, vendor_id=vendor.vendor_id, description=body.po_description,
                           tax_rate_percent=body.tax_rate_percent.quantize(CENT), status="open", net_amount=net,
                           billed_amount=Decimal("0"), created_from_run=run.id, lines=lines)
        s.add(po)
        if created_vendor:
            s.add(AuditEvent(actor=actor, action="vendor.onboarded", run_id=run.id,
                             detail={"vendor_id": vendor.vendor_id, "name": vendor.name, "gstin": vendor.gstin}))
        s.add(AuditEvent(actor=actor, action="po.created", run_id=run.id,
                         detail={"po_number": po.po_number, "vendor_id": vendor.vendor_id, "net_amount": str(net),
                                 "lines": len(lines)}))
        await s.commit()
        return {"vendor_id": vendor.vendor_id, "vendor_created": created_vendor, "po_number": po.po_number,
                "net_amount": str(net)}


async def audit_for_run(run_id: str) -> list[dict]:
    async with SessionLocal() as s:
        rows = (await s.scalars(select(AuditEvent).where(AuditEvent.run_id == run_id).order_by(AuditEvent.at))).all()
    from .pipeline import _iso_utc
    return [{"at": _iso_utc(a.at), "actor": a.actor, "action": a.action, "detail": a.detail} for a in rows]
