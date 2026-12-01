"""Database models (SQLAlchemy 2.0, async). Works on SQLite (dev) and PostgreSQL (prod)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import JSON, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .config import get_settings

Money = Numeric(14, 2, asdecimal=True)


def utcnow() -> datetime:
    """Current UTC time as a *naive* datetime.

    Columns are TIMESTAMP WITHOUT TIME ZONE and always hold UTC. Postgres' asyncpg driver rejects
    timezone-aware values for such columns (SQLite silently accepts them), so we strip tzinfo here;
    the API re-labels values as UTC before sending them to the browser.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Vendor(Base):
    __tablename__ = "vendors"
    vendor_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    gstin: Mapped[str | None] = mapped_column(String(15), index=True)
    status: Mapped[str] = mapped_column(String(16), default="approved")
    # Set when an admin onboarded the vendor from an invoice run (None for master data loaded from CSV).
    onboarded_from_run: Mapped[str | None] = mapped_column(String(36), nullable=True)
    onboarded_at: Mapped[datetime | None] = mapped_column(nullable=True)


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    po_number: Mapped[str] = mapped_column(String(32), primary_key=True)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.vendor_id"), index=True)
    description: Mapped[str] = mapped_column(String(300))
    tax_rate_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    status: Mapped[str] = mapped_column(String(16), default="open")
    net_amount: Mapped[Decimal] = mapped_column(Money)
    billed_amount: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    created_from_run: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lines: Mapped[list["POLine"]] = relationship(back_populates="po", cascade="all, delete-orphan", lazy="selectin")


class POLine(Base):
    __tablename__ = "po_lines"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    po_number: Mapped[str] = mapped_column(ForeignKey("purchase_orders.po_number"), index=True)
    description: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    unit_price: Mapped[Decimal] = mapped_column(Money)
    po: Mapped[PurchaseOrder] = relationship(back_populates="lines")


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    finished_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)  # running|completed|error
    source: Mapped[str] = mapped_column(String(16))  # sample|upload
    filename: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64), index=True)
    file_kind: Mapped[str | None] = mapped_column(String(32))
    extractor: Mapped[str] = mapped_column(String(16))
    decision: Mapped[str | None] = mapped_column(String(16), index=True)
    headline: Mapped[str | None] = mapped_column(Text)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    next_action: Mapped[str | None] = mapped_column(Text)
    vendor_id: Mapped[str | None] = mapped_column(String(16))
    vendor_name: Mapped[str | None] = mapped_column(String(200))
    invoice_number: Mapped[str | None] = mapped_column(String(64))
    invoice_date: Mapped[str | None] = mapped_column(String(10))
    po_number: Mapped[str | None] = mapped_column(String(32))
    total: Mapped[Decimal | None] = mapped_column(Money)
    currency: Mapped[str | None] = mapped_column(String(3))
    extraction: Mapped[dict | None] = mapped_column(JSON)
    duration_ms: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(Text)
    # A re-check run points at the run whose AI reading it reused.
    parent_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    events: Mapped[list["StageEvent"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="StageEvent.seq", lazy="selectin"
    )


class StageEvent(Base):
    __tablename__ = "stage_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int]
    stage: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16))
    message: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    duration_ms: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    run: Mapped[Run] = relationship(back_populates="events")


class AuditEvent(Base):
    """Append-only record of human decisions that change master data (who, what, when, from which run)."""

    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(48))
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class LedgerEntry(Base):
    """Invoices that were approved and 'posted' - the source of truth for duplicates and PO consumption."""

    __tablename__ = "ledger"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"), nullable=True)
    vendor_id: Mapped[str] = mapped_column(String(16))
    invoice_number: Mapped[str] = mapped_column(String(64))
    invoice_number_norm: Mapped[str] = mapped_column(String(64))
    invoice_date: Mapped[str | None] = mapped_column(String(10))
    file_sha256: Mapped[str] = mapped_column(String(64), index=True)
    po_number: Mapped[str | None] = mapped_column(String(32))
    net_amount: Mapped[Decimal] = mapped_column(Money)
    total: Mapped[Decimal] = mapped_column(Money)
    posted_at: Mapped[datetime] = mapped_column(default=utcnow)

    __table_args__ = (Index("ix_ledger_vendor_invoice", "vendor_id", "invoice_number_norm"),)


_settings = get_settings()
engine = create_async_engine(
    _settings.database_url,
    pool_pre_ping=True,
    **({} if _settings.database_url.startswith("sqlite") else {"pool_size": 5, "max_overflow": 5}),
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def create_all() -> None:
    """Create tables directly (tests / quick local runs). Production uses Alembic migrations."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_session():
    async with SessionLocal() as session:
        yield session


__all__ = ["AsyncSession", "AuditEvent", "Base", "LedgerEntry", "POLine", "PurchaseOrder", "Run", "SessionLocal", "StageEvent", "Vendor", "engine"]
