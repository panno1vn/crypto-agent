"""
Bot chạy container riêng, image nhẹ (requirements-bot.txt, Dockerfile.bot).

- bot/ KHÔNG được import agent/, rag/, nlp/, technical_analysis/ (kéo torch).
- Mọi module data_pipeline mà bot import phải được Dockerfile.bot chép vào
  image; mọi thư viện ngoài bot import phải có trong requirements-bot.txt.
Thiếu → image build xong vẫn chết lúc khởi động: test này bắt trước khi build.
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


def _bot_imports() -> set[str]:
    return set().union(*(_imports(p) for p in sorted((ROOT / "bot").rglob("*.py"))))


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
    need = {m.split(".")[1] for m in _closure_data_pipeline(_bot_imports())}
    assert need, "bot phải dùng data_pipeline.models"
    assert need <= copied, f"Dockerfile.bot thiếu data_pipeline: {need - copied}"
    assert "__init__" in copied


def test_requirements_bot_du_thu_vien_ngoai():
    stdlib = __import__("sys").stdlib_module_names
    local = {"bot", "data_pipeline"}
    mods = _bot_imports() | set().union(
        *(_imports(ROOT / (m.replace(".", "/") + ".py"))
          for m in _closure_data_pipeline(_bot_imports()))  # fmt: skip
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
