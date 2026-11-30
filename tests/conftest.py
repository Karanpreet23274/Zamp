import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest
from argon2 import PasswordHasher

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TEST_PASSWORD = "test-only-password-123"
_db = Path(tempfile.gettempdir()) / f"invoice_agent_test_{os.getpid()}.db"
if _db.exists():
    _db.unlink()

# Must be set before the app (and its cached settings) are imported.
os.environ.update({
    "APP_ENV": "development",
    "EXTRACTOR": "mock",
    "ANTHROPIC_API_KEY": "",
    "DATABASE_URL": f"sqlite+aiosqlite:///{_db.as_posix()}",
    "SESSION_SECRET": "test-session-secret-not-for-production-use-0123456789",
    "ADMIN_PASSWORD_HASH": PasswordHasher().hash(TEST_PASSWORD),
    "RATE_LIMIT_RUNS": "1000/minute",
    "RATE_LIMIT_DEFAULT": "10000/minute",
})


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session", autouse=True)
def reject_tz_aware_timestamps():
    """Postgres (asyncpg) rejects timezone-aware datetimes for TIMESTAMP WITHOUT TIME ZONE columns,
    while SQLite accepts them silently. Fail any test that would send one, so SQLite tests catch it."""
    from datetime import datetime

    from sqlalchemy import event, inspect
    from sqlalchemy.orm import Session

    # Checked at ORM flush time: SQLite's driver turns datetimes into text before the cursor sees them.
    def check(session, flush_context, instances):
        for obj in list(session.new) + list(session.dirty):
            state = inspect(obj)
            for attr in state.mapper.column_attrs:
                v = getattr(obj, attr.key, None)
                if isinstance(v, datetime) and v.tzinfo is not None:
                    raise AssertionError(f"tz-aware datetime in {type(obj).__name__}.{attr.key} (breaks on Postgres)")

    # Column defaults (e.g. created_at=utcnow) are applied after before_flush, so check the default too.
    from app.db import utcnow
    if utcnow().tzinfo is not None:
        raise AssertionError("app.db.utcnow() returns a tz-aware datetime (breaks on Postgres)")

    event.listen(Session, "before_flush", check)
    yield
    event.remove(Session, "before_flush", check)


@pytest.fixture
async def client():
    import httpx

    from app import pipeline
    from app.db import create_all
    from app.main import app
    from app.security import limiter
    from app.seed import load_master_data, reset_demo

    limiter.reset()
    await create_all()
    await load_master_data()
    await reset_demo(clear_runs=True)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c
    while pipeline._tasks:
        await asyncio.sleep(0.05)


async def wait_for_run(client, run_id: str, timeout: float = 20) -> dict:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        data = (await client.get(f"/api/runs/{run_id}")).json()
        if data["run"]["status"] != "running":
            return data
        await asyncio.sleep(0.1)
    raise AssertionError("run did not finish")
