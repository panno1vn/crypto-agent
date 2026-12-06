"""
Trader chạy container riêng, image nhẹ (requirements-trader.txt, Dockerfile.trader;
D-2026-12-05a). Bắt TRƯỚC khi build những lỗi chỉ lộ ra lúc container khởi động:

- Mọi file dự án trader cần (bắc cầu, KỂ CẢ import trong thân hàm: bot.config
  trong run.main_async, binance trong keys.py) phải được Dockerfile.trader chép.
- Mọi thư viện ngoài trader import phải có trong requirements-trader.txt, và bản
  ghim phải TRÙNG requirements.txt (bản đã chạy test ở local).
- Không kéo thư viện nặng / sai môi trường (torch, airflow, telegram, chroma).
- SQLAlchemy phải là 2.x: trader dùng async_sessionmaker (lý do không dùng image
  Airflow ghim 1.4).
"""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = (ROOT / "Dockerfile.trader").read_text()
REQ = (ROOT / "requirements-trader.txt").read_text()
PROJECT = {"trader", "agent", "rag", "data_pipeline", "bot", "nlp",
           "technical_analysis", "ledger", "dags", "execution", "api"}  # fmt: skip
# tên import → tên gói PyPI (khi khác nhau)
PYPI = {
    "binance": "python_binance",
    "Crypto": "pycryptodome",
    "dotenv": "python-dotenv",
    "sqlalchemy": "SQLAlchemy",
}
FORBIDDEN_PKGS = {"torch", "apache-airflow", "python-telegram-bot", "chromadb",
                  "sentence-transformers", "transformers"}  # fmt: skip


def _imports(path: Path) -> set[str]:
    """Mọi import, kể cả trong thân hàm (trader import lười binance, bot.config)."""
    out = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.add(node.module)
            out |= {f"{node.module}.{a.name}" for a in node.names}
    return out


def _file(mod: str) -> Path | None:
    p = ROOT / (mod.replace(".", "/") + ".py")
    if p.exists():
        return p
    p = ROOT / mod.replace(".", "/") / "__init__.py"
    return p if p.exists() else None


def _closure() -> tuple[set[str], set[str]]:
    """(file dự án cần, tên top-level thư viện ngoài) từ mọi trader/*.py."""
    todo = [f"trader.{p.stem}" for p in (ROOT / "trader").glob("*.py")]
    seen: set[str] = set()
    files: set[str] = set()
    third: set[str] = set()
    while todo:
        mod = todo.pop()
        if mod in seen:
            continue
        seen.add(mod)
        path = _file(mod)
        if (
            path is None
        ):  # vd "trader.store" đã tính, "data_pipeline.models.X" là tên trong module
            continue
        files.add(str(path.relative_to(ROOT)))
        for imp in _imports(path):
            parts = imp.split(".")
            if parts[0] in PROJECT:
                todo += [".".join(parts[:k]) for k in range(1, len(parts) + 1)]
            elif parts[0] not in sys.stdlib_module_names:
                third.add(parts[0])
    return files, third


def _copied() -> set[str]:
    """File Dockerfile.trader chép (dòng COPY, nối dòng `\\`); thư mục → mọi .py."""
    text = DOCKERFILE.replace("\\\n", " ")
    out: set[str] = set()
    for line in text.splitlines():
        if not line.startswith("COPY "):
            continue
        srcs = line.split()[1:-1]
        for s in srcs:
            if s.endswith("/"):
                out |= {str(p.relative_to(ROOT)) for p in (ROOT / s).glob("*.py")}
            else:
                out.add(s)
    return out


def _pins(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([A-Za-z0-9_.-]+)==(\S+)", line.strip())
        if m:
            out[m.group(1).lower().replace("_", "-")] = m.group(2)
    return out


def test_dockerfile_chep_du_moi_file_trader_can():
    files, _ = _closure()
    missing = sorted(files - _copied())
    assert missing == [], f"Dockerfile.trader thiếu COPY: {missing}"


def test_trader_khong_import_module_nang_cua_du_an():
    files, _ = _closure()
    heavy = {
        f for f in files if f.split("/")[0] in {"nlp", "technical_analysis", "dags"}
    }
    assert heavy == set()
    # bot: chỉ config (BOT_COINS), không kéo python-telegram-bot vào image trader
    assert {f for f in files if f.startswith("bot/")} == {
        "bot/__init__.py",
        "bot/config.py",
    }


def test_thu_vien_ngoai_deu_co_trong_requirements_trader():
    _, third = _closure()
    pins = _pins(REQ)
    missing = sorted(
        t for t in third if PYPI.get(t, t).lower().replace("_", "-") not in pins
    )
    assert missing == [], f"requirements-trader.txt thiếu: {missing}"


def test_ban_ghim_trung_requirements_local():
    local = _pins((ROOT / "requirements.txt").read_text())
    pins = _pins(REQ)
    diff = {k: (v, local.get(k)) for k, v in pins.items() if local.get(k) != v}
    assert diff == {}


def test_khong_thu_vien_nang_va_sqlalchemy_2():
    pins = _pins(REQ)
    assert not {p.lower() for p in FORBIDDEN_PKGS} & set(pins)
    assert pins["sqlalchemy"].startswith("2.")


def test_base_image_cung_digest_voi_bot_va_khong_chay_root():
    bot = (ROOT / "Dockerfile.bot").read_text()
    base = re.search(r"^FROM (\S+)$", DOCKERFILE, re.M).group(1)
    assert base == re.search(r"^FROM (\S+)$", bot, re.M).group(1)
    assert "@sha256:" in base
    assert re.search(r"^USER (?!root)\S+$", DOCKERFILE, re.M)
    assert not re.search(r"^EXPOSE\b", DOCKERFILE, re.M)  # chỉ lệnh, không tính comment
    assert "pip check" in DOCKERFILE
