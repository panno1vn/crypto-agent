"""
Mọi check_* trong agent/monitor.py phải được dags/dag_monitor.py gọi.

check_trader từng nằm trong monitor.py mà chưa nối vào DAG (B9, nối có chủ ý
ở bước deploy trader). Check viết xong mà quên nối thì test tích hợp vẫn xanh
(chúng gọi thẳng hàm) còn server không bao giờ cảnh báo → test này đọc AST cả
hai file, không mock, không cần Airflow.
"""

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _defined_checks() -> set[str]:
    tree = ast.parse((REPO / "agent" / "monitor.py").read_text())
    return {
        n.name
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name.startswith("check_")
    }


def _called_checks() -> set[str]:
    """Lời gọi `m.check_xxx(...)` (dag_monitor import `agent.monitor as m`)."""
    tree = ast.parse((REPO / "dags" / "dag_monitor.py").read_text())
    return {
        n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "m"
        and n.func.attr.startswith("check_")
    }


def test_dag_monitor_import_monitor_as_m():
    """_called_checks dựa vào bí danh `m`; đổi bí danh thì test trên rỗng giả."""
    # AST, không so chuỗi: "as mon" chứa chuỗi con "as m" (đột biến M3 sống sót)
    tree = ast.parse((REPO / "dags" / "dag_monitor.py").read_text())
    aliases = {
        a.asname
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module == "agent"
        for a in n.names
        if a.name == "monitor"
    }
    assert aliases == {"m"}, aliases


def test_moi_check_deu_duoc_dag_monitor_goi():
    defined = _defined_checks()
    assert len(defined) >= 11, defined  # bắt lỗi đọc sai file → tập rỗng
    missing = defined - _called_checks()
    assert (
        not missing
    ), f"check có trong agent/monitor.py nhưng DAG không gọi: {missing}"


def test_dag_monitor_khong_goi_check_khong_ton_tai():
    extra = _called_checks() - _defined_checks()
    assert not extra, f"DAG gọi check không có trong agent/monitor.py: {extra}"
