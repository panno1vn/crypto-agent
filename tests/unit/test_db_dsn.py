"""
Nợ #18: DSN Postgres không có default im lặng.

- rag.config.get_db_dsn: thiếu/rỗng bất kỳ POSTGRES_* nào → raise nêu tên.
- data_pipeline.binance.ohlcv_pipeline: IMPORT không dựng engine, không cần
  env (unit test / reconcile / dag_monitor chỉ cần TIMEFRAMES, COINS).
- Không còn file nào trong dags/, migrations/, data_pipeline/binance/ tự dựng
  DSN bằng os.environ.get("POSTGRES_...", <default>).
"""

import ast
from pathlib import Path

import pytest

from rag.config import DB_ENV_VARS, get_db_dsn

ROOT = Path(__file__).resolve().parents[2]
FULL = {
    "POSTGRES_USER": "admin",
    "POSTGRES_PASSWORD": "pw",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "POSTGRES_DB": "crypto_agent",
}


@pytest.fixture
def env(monkeypatch):
    for k, v in FULL.items():
        monkeypatch.setenv(k, v)
    return monkeypatch


def test_du_env(env):
    assert get_db_dsn() == "postgresql://admin:pw@postgres:5432/crypto_agent"


@pytest.mark.parametrize("name", DB_ENV_VARS)
def test_thieu_tung_bien_raise_dung_ten(env, name):
    env.delenv(name)
    with pytest.raises(RuntimeError, match=name):
        get_db_dsn()


@pytest.mark.parametrize("name", DB_ENV_VARS)
def test_bien_rong_coi_nhu_thieu(env, name):
    env.setenv(name, "  ")
    with pytest.raises(RuntimeError, match=name):
        get_db_dsn()


def test_port_khong_phai_so(env):
    env.setenv("POSTGRES_PORT", "5432/x")
    with pytest.raises(RuntimeError, match="POSTGRES_PORT"):
        get_db_dsn()


def test_import_ohlcv_pipeline_khong_dung_engine():
    from data_pipeline.binance import ohlcv_pipeline

    assert ohlcv_pipeline._engine_cache is None
    assert not hasattr(ohlcv_pipeline, "engine")
    assert not hasattr(ohlcv_pipeline, "TIMEFRAME_SECONDS")


def test_engine_luoi_doc_env_luc_dung(env):
    from data_pipeline.binance import ohlcv_pipeline

    env.setattr(ohlcv_pipeline, "_engine_cache", None)
    env.delenv("POSTGRES_HOST")
    with pytest.raises(RuntimeError, match="POSTGRES_HOST"):
        ohlcv_pipeline._engine()
    env.setenv("POSTGRES_HOST", "postgres")
    eng = ohlcv_pipeline._engine()
    assert eng.url.host == "postgres" and eng.url.drivername == "postgresql+asyncpg"
    assert ohlcv_pipeline._engine() is eng  # cache


def _default_postgres_getenv(path: Path) -> list[str]:
    """os.environ.get("POSTGRES_X", default) / os.getenv("POSTGRES_X", default)."""
    out = []
    for node in ast.walk(ast.parse(path.read_text())):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("get", "getenv")
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
            and str(node.args[0].value).startswith("POSTGRES_")
        ):
            out.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    return out


def test_khong_con_default_postgres_trong_code_chay_that():
    files = [
        *sorted((ROOT / "dags").glob("*.py")),
        ROOT / "migrations" / "env.py",
        *sorted((ROOT / "data_pipeline" / "binance").glob("*.py")),
        ROOT / "rag" / "config.py",
    ]
    found = [v for f in files for v in _default_postgres_getenv(f)]
    assert found == [], f"default im lặng cho POSTGRES_*: {found}"


def test_guard_bat_duoc_mau_cu(tmp_path):
    global ROOT
    bad = tmp_path / "x.py"
    bad.write_text("import os\nh = os.environ.get('POSTGRES_HOST', 'localhost')\n")
    old, ROOT = ROOT, tmp_path
    try:
        assert _default_postgres_getenv(bad) == ["x.py:2"]
    finally:
        ROOT = old
