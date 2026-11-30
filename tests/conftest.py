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
