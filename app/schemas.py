"""Pydantic schemas shared by the extractor, the rules engine and the API."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str
    quantity: float | None = None
    unit_price: float | None = None
    amount: float | None = None


class FieldConfidence(BaseModel):
    """Extractor's confidence (0.0-1.0) that each key field was read correctly."""

    vendor_name: float
    invoice_number: float
    invoice_date: float
    po_reference: float
    total: float


class InvoiceExtraction(BaseModel):
    """Structured fields read from an invoice document. Missing values are null, never guessed."""

    is_invoice: bool = Field(description="False if the document is not a vendor invoice at all.")
    vendor_name: str | None
    vendor_gstin: str | None
    invoice_number: str | None
    invoice_date: str | None = Field(description="ISO date YYYY-MM-DD, or null if absent/unreadable.")
    po_reference: str | None = Field(description="Purchase order number exactly as printed, or null if none.")
    currency: str | None = Field(description="ISO 4217 code, e.g. INR.")
    line_items: list[LineItem]
    subtotal: float | None = Field(description="Pre-tax amount. Null if not printed and cannot be read.")
    tax_amount: float | None
    tax_rate_percent: float | None
    prices_include_tax: bool = Field(description="True if line prices/total are stated as tax-inclusive.")
    total: float | None = Field(description="Final amount payable.")
    confidence: FieldConfidence
    notes: str | None = Field(description="One short sentence on anything unusual (illegible, handwritten, stamped...).")


StageStatus = Literal["running", "passed", "warning", "failed", "skipped"]
Decision = Literal["APPROVE", "HOLD", "REJECT"]


class StageResult(BaseModel):
    stage: str
    title: str
    status: StageStatus
    message: str
    detail: dict = Field(default_factory=dict)
    duration_ms: int = 0
