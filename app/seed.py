"""Load master data (vendors, POs) from CSV and reset demo state."""
from __future__ import annotations

import csv
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import delete, func, select

from .config import ROOT
from .db import AuditEvent, LedgerEntry, POLine, PurchaseOrder, Run, SessionLocal, StageEvent, Vendor

DATA = ROOT / "data"


def _rows(name: str) -> list[dict]:
    with open(DATA / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


async def load_master_data(force: bool = False) -> None:
    async with SessionLocal() as s:
        if not force and (await s.scalar(select(func.count()).select_from(Vendor))):
            return
        await s.execute(delete(LedgerEntry))
        await s.execute(delete(POLine))
        await s.execute(delete(PurchaseOrder))
        await s.execute(delete(Vendor))
        for r in _rows("vendors.csv"):
            s.add(Vendor(vendor_id=r["vendor_id"], name=r["name"], aliases=[a for a in r["aliases"].split("|") if a],
                         gstin=r["gstin"] or None, status=r["status"]))
        await s.flush()
        lines = defaultdict(list)
        for r in _rows("po_lines.csv"):
            lines[r["po_number"]].append(r)
        for r in _rows("purchase_orders.csv"):
            po_lines = [POLine(description=l["description"], quantity=Decimal(l["quantity"]),
                               unit_price=Decimal(l["unit_price"])) for l in lines[r["po_number"]]]
            net = sum((l.quantity * l.unit_price for l in po_lines), Decimal("0"))
            s.add(PurchaseOrder(po_number=r["po_number"], vendor_id=r["vendor_id"], description=r["description"],
                                tax_rate_percent=Decimal(r["tax_rate_percent"]), status=r["status"],
                                net_amount=net, billed_amount=Decimal("0"), lines=po_lines))
        await s.commit()


async def reset_demo(clear_runs: bool) -> None:
    """Restore PO balances and empty the ledger (optionally also run history)."""
    async with SessionLocal() as s:
        await s.execute(delete(LedgerEntry))
        if clear_runs:
            await s.execute(delete(AuditEvent))
            await s.execute(delete(StageEvent))
            await s.execute(delete(Run))
        await s.commit()
    await load_master_data(force=True)
