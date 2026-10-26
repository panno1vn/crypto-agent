"""
tests/unit/test_sqlalchemy14_guard.py

Code chạy trong container Airflow (dags/ + các package được mount) phải chạy
trên SQLAlchemy 1.4 (pin của Airflow 2.8). Môi trường test local là 2.0, nên
test thường KHÔNG bắt được API chỉ có ở 2.0.

Bug thật 2026-10-26 12:51 UTC: dag_advisory import `async_sessionmaker` →
ImportError ở lượt chạy đầu (3 lần retry). Test này quét AST mọi `from
sqlalchemy... import X` trong các thư mục đó.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONTAINER_DIRS = ("dags", "agent", "data_pipeline", "rag", "nlp", "technical_analysis")
SA20_ONLY = {
    "async_sessionmaker",
    "async_scoped_session",
    "DeclarativeBase",
    "MappedAsDataclass",
    "Mapped",
    "mapped_column",
}


def _violations(path: Path) -> list[str]:
    out = []
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "sqlalchemy"
        ):
            for alias in node.names:
                if alias.name in SA20_ONLY:
                    out.append(f"{path.relative_to(ROOT)}:{node.lineno} {alias.name}")
    return out


def test_code_trong_container_khong_dung_api_sqlalchemy_2_0():
    found = [
        v
        for d in CONTAINER_DIRS
        for p in sorted((ROOT / d).rglob("*.py"))
        for v in _violations(p)
    ]
    assert found == [], f"API chỉ có ở SQLAlchemy 2.0 (container là 1.4): {found}"


def test_guard_bat_duoc_dung_loi_cu(tmp_path):
    bad = tmp_path / "x.py"
    bad.write_text("from sqlalchemy.ext.asyncio import async_sessionmaker\n")
    global ROOT
    old, ROOT = ROOT, tmp_path
    try:
        assert _violations(bad) == ["x.py:1 async_sessionmaker"]
    finally:
        ROOT = old


@pytest.mark.parametrize("d", CONTAINER_DIRS)
def test_thu_muc_ton_tai(d):
    assert (ROOT / d).is_dir()
