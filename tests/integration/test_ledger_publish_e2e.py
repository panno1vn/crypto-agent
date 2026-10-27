"""
Đầu-cuối hash ngày (MVP_DESIGN §3.5, M3): Postgres test thật → export_through
vào một clone git → verify_db → publish (remote = repo bare cục bộ) → người
ngoài clone remote và kiểm bằng scripts/verify_ledger_files.py (chỉ file).
Ngày mới hôm sau → thêm đúng 1 commit; chạy lại → không commit rỗng.
"""

import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.ledger_export import export_through, verify_db
from agent.ledger_publish import publish
from tests.integration.test_ledger_export import D1, D3, _seed

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_ledger_files.py"


@pytest.fixture
def factory(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.mark.asyncio
async def test_db_den_repo_cong_khai_nguoi_ngoai_kiem_duoc(factory, tmp_path):
    remote, ledger = tmp_path / "remote.git", tmp_path / "ledger"
    git("init", "-q", "--bare", "-b", "main", str(remote))
    git("clone", "-q", str(remote), str(ledger))
    await _seed(factory)

    await export_through(factory, ledger, until=D3 - timedelta(days=1))
    await verify_db(factory, ledger)
    r1 = publish(ledger)
    assert r1.pushed and r1.committed.startswith("ledger 2026-10-21 ")

    await export_through(factory, ledger, until=D3)
    await verify_db(factory, ledger)
    r2 = publish(ledger)
    assert r2.pushed and r2.committed.startswith("ledger 2026-10-22 ")
    assert publish(ledger).committed is None  # chạy lại DAG cùng ngày

    outsider = tmp_path / "outsider"
    git("clone", "-q", str(remote), str(outsider))
    assert git("-C", str(outsider), "log", "--format=%s").count("ledger ") == 2
    res = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(outsider)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout
    assert f"OK: 3 ngày, chuỗi liền, ngày cuối {D3}" in res.stdout
    assert {p.name for p in outsider.glob("*.json")} == {
        f"{D1 + timedelta(days=i)}.json" for i in range(3)
    }
