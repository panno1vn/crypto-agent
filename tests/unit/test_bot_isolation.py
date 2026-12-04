"""
Bot chạy container riêng, image nhẹ (requirements-bot.txt, Dockerfile.bot).

- bot/ KHÔNG được import agent/, rag/, nlp/, technical_analysis/ (kéo torch).
- Mọi module data_pipeline / trader mà bot import phải được Dockerfile.bot chép
  vào image; mọi thư viện ngoài bot import phải có trong requirements-bot.txt.
Thiếu → image build xong vẫn chết lúc khởi động: test này bắt trước khi build.
- trader/ (lệnh B9, 2026-12-04): chỉ theo import CẤP MODULE (chạy lúc import).
  exchange.py import python-binance bên TRONG hàm của client thật, bot không
  gọi tới; image bot không có python-binance. Kiểm thật bằng cách import
  bot.app trong tiến trình con với `binance` bị chặn.
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = {"agent", "rag", "nlp", "technical_analysis", "torch", "airflow"}
# tên import → tên gói trên PyPI (khi khác nhau)
PYPI = {
    "telegram": "python-telegram-bot",
    "dotenv": "python-dotenv",
    "sqlalchemy": "sqlalchemy",
}


def _imports(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.add(node.module)
    return out


def _top_imports(path: Path) -> set[str]:
    """Chỉ import ở cấp module (không vào thân hàm/lớp)."""
    out = set()
    for node in ast.parse(path.read_text(), filename=str(path)).body:
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.add(node.module)
            if node.module == "trader":  # from trader import store
                out |= {f"trader.{a.name}" for a in node.names}
    return out


def _closure_trader(mods: set[str]) -> set[str]:
    todo = [m for m in mods if m.startswith("trader.")]
    seen: set[str] = set()
    while todo:
        m = todo.pop()
        if m in seen:
            continue
        seen.add(m)
        todo += [x for x in _top_imports(ROOT / (m.replace(".", "/") + ".py"))
                 if x.startswith("trader.")]  # fmt: skip
    return seen


def _bot_imports() -> set[str]:
    out = set().union(*(_imports(p) for p in sorted((ROOT / "bot").rglob("*.py"))))
    for p in sorted((ROOT / "bot").rglob("*.py")):
        out |= {m for m in _top_imports(p) if m.startswith("trader.")}
    return out


def _all_needed() -> set[str]:
    """Module bot cần lúc import: bot/ + data_pipeline (bắc cầu, cả trong
    trader) + trader (bắc cầu cấp module)."""
    trader = _closure_trader(_bot_imports())
    via_trader = set().union(
        *(_top_imports(ROOT / (m.replace(".", "/") + ".py")) for m in trader)
    )
    return _bot_imports() | trader | via_trader


def _closure_data_pipeline(mods: set[str]) -> set[str]:
    """Module data_pipeline bot cần, kể cả import bắc cầu trong data_pipeline."""
    todo = [m for m in mods if m.startswith("data_pipeline.")]
    seen: set[str] = set()
    while todo:
        m = todo.pop()
        if m in seen:
            continue
        seen.add(m)
        f = ROOT / (m.replace(".", "/") + ".py")
        todo += [x for x in _imports(f) if x.startswith("data_pipeline.")]
    return seen


def test_bot_khong_import_goi_nang():
    bad = {m for m in _bot_imports() if m.split(".")[0] in FORBIDDEN}
    assert bad == set(), f"bot/ import gói kéo torch/airflow: {bad}"


def test_dockerfile_bot_chep_du_module_data_pipeline():
    dockerfile = (ROOT / "Dockerfile.bot").read_text()
    copied = set(re.findall(r"data_pipeline/(\w+)\.py", dockerfile))
    need = {m.split(".")[1] for m in _closure_data_pipeline(_all_needed())}
    assert need, "bot phải dùng data_pipeline.models"
    assert need <= copied, f"Dockerfile.bot thiếu data_pipeline: {need - copied}"
    assert "__init__" in copied


def test_requirements_bot_du_thu_vien_ngoai():
    stdlib = __import__("sys").stdlib_module_names
    local = {"bot", "data_pipeline", "trader"}
    mods = _all_needed() | set().union(
        *(_imports(ROOT / (m.replace(".", "/") + ".py"))
          for m in _closure_data_pipeline(_all_needed()))  # fmt: skip
    )
    third = {m.split(".")[0] for m in mods} - set(stdlib) - local - {"__future__"}
    reqs = {
        line.split("==")[0].strip().lower()
        for line in (ROOT / "requirements-bot.txt").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }
    missing = {m for m in third if PYPI.get(m, m).lower() not in reqs}
    assert missing == set(), f"requirements-bot.txt thiếu: {missing}"
    assert not any(r.startswith(("torch", "sentence", "apache-airflow")) for r in reqs)


def test_dockerfile_bot_chep_du_module_trader_va_khong_chep_key():
    dockerfile = (ROOT / "Dockerfile.bot").read_text()
    copied = set(re.findall(r"trader/(\w+)\.py", dockerfile))
    need = {m.split(".")[1] for m in _closure_trader(_bot_imports())}
    assert "stats" in need and "store" in need, need
    assert need <= copied, f"Dockerfile.bot thiếu trader: {need - copied}"
    assert "__init__" in copied
    # bot không giữ key ví, không gọi sàn
    assert not ({"keys", "crypto", "run", "vi"} & (need | copied))


def test_bot_app_import_duoc_khi_khong_co_binance():
    import subprocess
    import sys

    code = (
        "import sys\n"
        "for m in ('binance', 'torch', 'airflow', 'cryptography.fernet'):\n"
        "    sys.modules[m] = None\n"
        "import bot.app\n"
        "print('ok')\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT
    )
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip() == "ok"
