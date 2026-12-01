"""Generate realistic demo invoices (varied layouts, one scanned) + a manifest.

Run:  python scripts/make_samples.py
Output: data/samples/*.pdf and data/samples/manifest.json

The manifest lists each sample (id, title, expected outcome) and the ground-truth
extraction used ONLY by the offline mock extractor (EXTRACTOR=mock) for tests.
"""
from __future__ import annotations

import hashlib
import io
import json
import random
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "samples"

BUYER = ("Meridian Retail Pvt Ltd", "4th Floor, Orbit Tower, Andheri East, Mumbai 400069", "27AAECM4321D1Z3")


def inr(x: float) -> str:
    """Indian digit grouping: 191160 -> 1,91,160.00"""
    neg = x < 0
    s = f"{abs(x):.2f}"
    whole, frac = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + "." + frac


def draw_invoice(inv: dict, style: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    W, H = A4
    accent = {"modern": colors.HexColor("#1f4fd1"), "classic": colors.black, "minimal": colors.HexColor("#0f766e")}[style]

    # Header
    if style == "modern":
        c.setFillColor(accent)
        c.rect(0, H - 38 * mm, W, 38 * mm, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 18)
        c.drawString(18 * mm, H - 17 * mm, inv["vendor"])
        c.setFont("Helvetica", 9)
        c.drawString(18 * mm, H - 24 * mm, inv["vendor_addr"])
        c.drawString(18 * mm, H - 29 * mm, f"GSTIN: {inv['gstin']}")
        c.setFont("Helvetica-Bold", 22)
        c.drawRightString(W - 18 * mm, H - 20 * mm, inv.get("doc_title", "TAX INVOICE"))
        c.setFillColor(colors.black)
        y = H - 50 * mm
    elif style == "classic":
        c.setFont("Times-Bold", 20)
        c.drawCentredString(W / 2, H - 20 * mm, inv["vendor"].upper())
        c.setFont("Times-Roman", 10)
        c.drawCentredString(W / 2, H - 26 * mm, inv["vendor_addr"])
        c.drawCentredString(W / 2, H - 31 * mm, f"GSTIN {inv['gstin']}")
        c.line(15 * mm, H - 35 * mm, W - 15 * mm, H - 35 * mm)
        c.setFont("Times-Bold", 14)
        c.drawCentredString(W / 2, H - 43 * mm, inv.get("doc_title", "TAX INVOICE"))
        y = H - 54 * mm
    else:  # minimal
        c.setFillColor(accent)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(18 * mm, H - 20 * mm, inv.get("doc_title", "Invoice"))
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 11)
        c.drawRightString(W - 18 * mm, H - 20 * mm, inv["vendor"])
        c.setFont("Helvetica", 8.5)
        c.drawRightString(W - 18 * mm, H - 25 * mm, inv["vendor_addr"])
        c.drawRightString(W - 18 * mm, H - 29.5 * mm, f"GST No. {inv['gstin']}")
        y = H - 44 * mm

    font, bold = ("Times-Roman", "Times-Bold") if style == "classic" else ("Helvetica", "Helvetica-Bold")

    # Meta block
    c.setFont(bold, 10)
    c.drawString(18 * mm, y, "Bill To")
    c.setFont(font, 9.5)
    c.drawString(18 * mm, y - 5 * mm, BUYER[0])
    c.drawString(18 * mm, y - 10 * mm, BUYER[1])
    c.drawString(18 * mm, y - 15 * mm, f"GSTIN: {BUYER[2]}")

    meta = []
    if inv.get("number_label", "Invoice No.") and inv.get("number"):
        meta.append((inv.get("number_label", "Invoice No."), inv["number"]))
    meta.append(("Invoice Date", inv["date_display"]))
    if inv.get("po"):
        meta.append((inv.get("po_label", "PO Number"), inv["po"]))
    meta.append(("Payment Terms", inv.get("terms", "Net 30")))
    my = y
    for k, v in meta:
        c.setFont(bold, 9.5)
        c.drawString(W - 85 * mm, my, f"{k}:")
        c.setFont(font, 9.5)
        c.drawString(W - 50 * mm, my, v)
        my -= 5 * mm

    # Table
    ty = y - 28 * mm
    cols = [18 * mm, 110 * mm, 128 * mm, 156 * mm]
    if style == "modern":
        c.setFillColor(colors.HexColor("#eef2ff"))
        c.rect(15 * mm, ty - 2 * mm, W - 30 * mm, 8 * mm, fill=1, stroke=0)
        c.setFillColor(colors.black)
    c.setFont(bold, 9.5)
    unit_hdr = "Rate (incl. GST)" if inv.get("inclusive") else "Rate"
    for x, h in zip(cols, ["Description", "Qty", unit_hdr, "Amount (INR)"]):
        c.drawString(x, ty, h)
    if style != "modern":
        c.line(15 * mm, ty - 2.5 * mm, W - 15 * mm, ty - 2.5 * mm)
    ry = ty - 9 * mm
    c.setFont(font, 9.5)
    for d, q, p in inv["lines"]:
        c.drawString(cols[0], ry, d)
        c.drawString(cols[1], ry, f"{q:g}")
        c.drawString(cols[2], ry, inr(p))
        c.drawString(cols[3], ry, inr(q * p))
        ry -= 7 * mm
    c.line(15 * mm, ry + 2 * mm, W - 15 * mm, ry + 2 * mm)

    # Totals
    ry -= 4 * mm
    rows = []
    if inv.get("inclusive"):
        rows.append(("Total (inclusive of GST)", inr(inv["total"]), True))
    else:
        rows.append(("Subtotal", inr(inv["subtotal"]), False))
        for label, amt in inv["tax_rows"]:
            rows.append((label, inr(amt), False))
        rows.append(("Total Payable", inr(inv["total"]), True))
    for label, val, strong in rows:
        c.setFont(bold if strong else font, 11 if strong else 9.5)
        c.drawRightString(150 * mm, ry, label)
        c.drawRightString(W - 18 * mm, ry, f"INR {val}")
        ry -= 6.5 * mm

    # Footer notes
    ry -= 6 * mm
    c.setFont(font, 8.5)
    for note in inv.get("notes", []):
        c.drawString(18 * mm, ry, note)
        ry -= 4.5 * mm
    c.setFont(font, 8)
    c.setFillColor(colors.grey)
    c.drawString(18 * mm, 18 * mm, f"Bank: HDFC Bank  |  A/C ending {inv.get('acct', '4471')}  |  This is a computer generated invoice.")
    c.showPage()
    c.save()
    return buf.getvalue()


def to_scanned_pdf(pdf_bytes: bytes) -> bytes:
    """Rasterise to a slightly rotated, noisy, greyscale image-only PDF (no text layer)."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=130)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")
    img = img.rotate(-1.3, expand=True, fillcolor=245)
    rnd = random.Random(7)
    px = img.load()
    for _ in range(int(img.width * img.height * 0.004)):
        x, y = rnd.randrange(img.width), rnd.randrange(img.height)
        px[x, y] = rnd.choice((90, 140, 200))
    img = img.filter(ImageFilter.GaussianBlur(0.5))
    out = io.BytesIO()
    img.save(out, format="PDF", resolution=130)
    return out.getvalue()


def gst(subtotal: float, interstate: bool) -> list[tuple[str, float]]:
    if interstate:
        return [("IGST @ 18%", round(subtotal * 0.18, 2))]
    half = round(subtotal * 0.09, 2)
    return [("CGST @ 9%", half), ("SGST @ 9%", half)]


def build() -> list[dict]:
    S = []

    def add(sid, title, scenario, expected, inv, style, scanned=False, conf=None, truth_overrides=None):
        sub = round(sum(q * p for _, q, p in inv["lines"]), 2)
        if inv.get("inclusive"):
            total = sub
            net = round(total / 1.18, 2)
            tax = round(total - net, 2)
            inv.update(subtotal=net, total=total)
            truth_sub, truth_tax = net, tax
        else:
            rows = gst(sub, inv.get("interstate", False))
            tax = round(sum(a for _, a in rows), 2)
            inv.update(subtotal=sub, tax_rows=rows, total=round(sub + tax, 2))
            if inv.get("total_error"):  # a typo in the printed total
                inv["total"] = round(inv["total"] + inv["total_error"], 2)
            truth_sub, truth_tax = sub, tax
        pdf = draw_invoice(inv, style)
        if scanned:
            pdf = to_scanned_pdf(pdf)
        fname = f"{sid}.pdf"
        (OUT / fname).write_bytes(pdf)
        truth = {
            "is_invoice": True,
            "vendor_name": inv["vendor"],
            "vendor_gstin": inv["gstin"],
            "invoice_number": inv.get("number"),
            "invoice_date": inv["date_iso"],
            "po_reference": inv.get("po"),
            "currency": "INR",
            "line_items": [{"description": d, "quantity": q, "unit_price": p, "amount": round(q * p, 2)} for d, q, p in inv["lines"]],
            "subtotal": truth_sub,
            "tax_amount": truth_tax,
            "tax_rate_percent": 18.0,
            "prices_include_tax": bool(inv.get("inclusive")),
            "total": inv["total"],
            "confidence": conf or {"vendor_name": 0.98, "invoice_number": 0.97, "invoice_date": 0.97, "po_reference": 0.97, "total": 0.98},
            "notes": None,
        }
        if truth_overrides:
            truth.update(truth_overrides)
        S.append({
            "id": sid, "file": fname, "title": title, "scenario": scenario, "expected": expected,
            "sha256": hashlib.sha256(pdf).hexdigest(), "ground_truth": truth,
        })

    add("01_happy_sahyadri", "Clean invoice, exact PO match", "Happy path", "APPROVE", {
        "vendor": "Sahyadri Electricals Pvt Ltd", "vendor_addr": "Plot 14, MIDC Bhosari, Pune 411026", "gstin": "27AAHCS2468M1Z9",
        "number": "SE/26-27/1182", "date_iso": "2026-11-18", "date_display": "18 Nov 2026", "po": "PO-1006",
        "lines": [("LED panel light 2x2 ft 40W", 120, 1150), ("MCB 32A double pole", 60, 400)],
    }, "modern")

    add("02_split_a_brightline", "Split PO - phase 1 of 2", "Edge: split PO (part 1)", "APPROVE", {
        "vendor": "Brightline IT Services LLP", "vendor_addr": "22 Residency Road, Bengaluru 560025", "gstin": "29AAKFB5678K1Z2",
        "number": "BIT-2026-0311", "date_iso": "2026-11-05", "date_display": "05-11-2026", "po": "PO-1002", "po_label": "Your PO Ref",
        "interstate": True, "notes": ["Phase 1 billing against PO-1002 (Oct-Nov support)."],
        "lines": [("IT support retainer - Q4 (Phase 1: Oct-Nov)", 1, 60000)],
    }, "minimal")

    add("03_split_b_brightline", "Split PO - phase 2 exceeds remaining balance", "Edge: split PO over-billing", "HOLD", {
        "vendor": "Brightline IT Services LLP", "vendor_addr": "22 Residency Road, Bengaluru 560025", "gstin": "29AAKFB5678K1Z2",
        "number": "BIT-2026-0342", "date_iso": "2026-11-26", "date_display": "26-11-2026", "po": "PO-1002", "po_label": "Your PO Ref",
        "interstate": True, "notes": ["Phase 2 billing incl. additional on-site support days."],
        "lines": [("IT support retainer - Q4 (Phase 2: Dec)", 1, 40000), ("Additional on-site support (4 days)", 4, 2000)],
    }, "minimal")

    add("04_dup_original_northwind", "Freight invoice (original)", "Edge: duplicate (original)", "APPROVE", {
        "vendor": "Northwind Logistics Pvt Ltd", "vendor_addr": "Okhla Industrial Area Phase II, New Delhi 110020", "gstin": "07AACCN9012P1Z8",
        "number": "INV-0457", "date_iso": "2026-11-10", "date_display": "10/11/2026", "po": "PO-1003", "interstate": True,
        "lines": [("Mumbai-Pune FTL trip (20 ft container)", 6, 15000)],
    }, "classic")

    add("05_dup_resubmit_northwind", "Same invoice resubmitted as INV-457", "Edge: duplicate resubmission", "REJECT", {
        "vendor": "Northwind Logistics Pvt Ltd", "vendor_addr": "Okhla Industrial Area Phase II, New Delhi 110020", "gstin": "07AACCN9012P1Z8",
        "number": "INV-457", "date_iso": "2026-11-10", "date_display": "10 November 2026", "po": "PO-1003", "interstate": True,
        "doc_title": "TAX INVOICE (REMINDER)", "terms": "Overdue - pay immediately",
        "notes": ["Payment reminder: this invoice is now overdue."],
        "lines": [("Mumbai-Pune FTL trip (20 ft container)", 6, 15000)],
    }, "modern")

    add("06_no_po_kaveri", "No PO reference, GST-inclusive pricing", "Edge: missing PO + tax-inclusive", "APPROVE", {
        "vendor": "Kaveri Packaging Industries", "vendor_addr": "GIDC Estate, Vatva, Ahmedabad 382445", "gstin": "24AAGCK7890R1Z4",
        "number": "KPI/2611/078", "date_iso": "2026-11-21", "date_display": "21.11.2026", "po": None, "inclusive": True,
        "notes": ["All rates are inclusive of GST @ 18%.", "Delivered to Bhiwandi warehouse, challan no. 5531."],
        "lines": [("Corrugated box 5-ply 18x12x12 in", 2000, 21.24)],
    }, "classic")

    add("07_scanned_acme", "Scanned paper invoice (image only)", "Edge: scanned document", "APPROVE", {
        "vendor": "Acme Office Supplies Pvt Ltd", "vendor_addr": "Shop 3, Lamington Road, Mumbai 400007", "gstin": "27AABCA1234F1Z5",
        "number": "ACM/1123", "date_iso": "2026-11-23", "date_display": "23 Nov 2026", "po": "PO-1001",
        "lines": [("A4 copier paper (ream of 500 sheets)", 100, 250), ("Laser toner cartridge 88A", 10, 1500)],
    }, "classic", scanned=True,
        conf={"vendor_name": 0.95, "invoice_number": 0.9, "invoice_date": 0.92, "po_reference": 0.9, "total": 0.94})

    add("08_blocked_zenith", "Invoice from a blocked vendor", "Edge: blocked vendor", "REJECT", {
        "vendor": "Zenith Facility Management", "vendor_addr": "Anna Salai, Chennai 600002", "gstin": "33AAFCZ3456Q1Z1",
        "number": "ZFM-NOV-221", "date_iso": "2026-11-28", "date_display": "28 Nov 2026", "po": "PO-1007", "interstate": True,
        "lines": [("Housekeeping staff - monthly", 1, 85000)],
    }, "minimal")
    add("09_messy_kaveri", "No invoice number, total doesn't add up", "Edge: missing data + math error", "HOLD", {
        "vendor": "Kaveri Packaging Industries", "vendor_addr": "GIDC Estate, Vatva, Ahmedabad 382445", "gstin": "24AAGCK7890R1Z4",
        "number": None, "date_iso": "2026-11-27", "date_display": "27.11.2026", "po": "PO-1005", "total_error": 900,
        "notes": ["Handwritten correction on total. Please process urgently."],
        "lines": [("Bubble wrap roll 1m x 100m", 50, 450)],
    }, "minimal")
    return S


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    samples = build()
    (OUT / "manifest.json").write_text(json.dumps(samples, indent=2), encoding="utf-8")
    for s in samples:
        print(f"{s['file']:<34} expected {s['expected']}")


if __name__ == "__main__":
    main()
