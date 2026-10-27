"""
tests/unit/test_alerting.py

agent/alerting: kênh cảnh báo không phụ thuộc DB + on_failure_callback cho
mọi DAG (sự cố 2026-10-27: env Postgres hỏng → mọi DAG đỏ, monitor chết theo,
không ai được báo).
"""

import ast
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import alerting

REPO = Path(__file__).resolve().parents[2]


def _ctx(exc):
    ti = SimpleNamespace(dag_id="dag_x", task_id="t", try_number=3)
    return {
        "task_instance": ti,
        "run_id": "scheduled__2026-10-27T00:30",
        "exception": exc,
    }


def test_format_che_mat_khau_trong_dsn_va_cat_ngan():
    exc = RuntimeError(
        "không nối được postgresql://admin:S3cr3t@postgres:5432/db " + "x" * 500
    )
    msg = alerting.format_task_failure(_ctx(exc))
    assert "S3cr3t" not in msg and "postgresql://admin:***@postgres" in msg
    assert "dag_x.t · scheduled__2026-10-27T00:30 · lần thử 3" in msg
    assert (
        msg.endswith("…") and len(msg.splitlines()[-1]) <= alerting.MAX_ERROR_CHARS + 1
    )


def test_on_task_failure_gui_canh_bao(monkeypatch):
    sent = []
    monkeypatch.setattr(alerting, "send_alert", sent.append)
    alerting.on_task_failure(
        _ctx(RuntimeError("Thiếu env Postgres bắt buộc: POSTGRES_PORT"))
    )
    assert len(sent) == 1 and "POSTGRES_PORT" in sent[0] and "TASK ĐỎ" in sent[0]


def test_monitor_do_co_chu_dich_khong_gui_lai(monkeypatch):
    sent = []
    monkeypatch.setattr(alerting, "send_alert", sent.append)
    alerting.on_task_failure(_ctx(alerting.AlreadyAlerted("ohlcv_fresh: cũ")))
    assert sent == []


def test_on_task_failure_khong_raise_khi_kenh_hong(monkeypatch):
    monkeypatch.setenv("ALERT_CHANNEL", "sai")
    alerting.on_task_failure(_ctx(ValueError("x")))  # chỉ ghi log lỗi, không raise


def test_alerting_khong_keo_theo_db():
    # Đường cảnh báo không được import thứ nó báo hỏng (SQLAlchemy/models).
    code = (
        "import sys, agent.alerting; print(sorted(m for m in sys.modules "
        "if m.split('.')[0] in ('sqlalchemy', 'asyncpg', 'psycopg2') "
        "or m == 'data_pipeline.models'))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "[]"


def _dag_callbacks(path: Path) -> list[bool]:
    """Mỗi lời gọi DAG(...) trong file: default_args có on_failure_callback=on_task_failure?"""
    tree = ast.parse(path.read_text())
    module_dicts = {
        t.id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
        for t in node.targets
        if isinstance(t, ast.Name)
    }
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "DAG":
            kw = {k.arg: k.value for k in node.keywords}
            d = kw.get("default_args")
            if isinstance(d, ast.Name):
                d = module_dicts.get(d.id)
            ok = isinstance(d, ast.Dict) and any(
                isinstance(k, ast.Constant)
                and k.value == "on_failure_callback"
                and getattr(v, "id", None) == "on_task_failure"
                for k, v in zip(d.keys, d.values)
            )
            out.append(ok)
    return out


DAG_FILES = sorted((REPO / "dags").glob("*.py"))


@pytest.mark.parametrize("path", DAG_FILES, ids=lambda p: p.name)
def test_moi_dag_co_canh_bao_khi_task_do(path):
    found = _dag_callbacks(path)
    if not found:
        pytest.skip("không định nghĩa DAG")
    assert all(
        found
    ), f"{path.name}: thiếu default_args['on_failure_callback'] = on_task_failure"
