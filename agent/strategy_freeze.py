"""
agent/strategy_freeze.py — đóng băng LOGIC chiến lược theo version.

strategy_registry chỉ thấy THAM SỐ (strategy_hash); nó tự ghi "thay đổi logic
trong code thì hash không thấy — do code_version + quy trình đóng băng lo".
Module này là phần "quy trình" thành check thực thi được (kế hoạch 17, B3):

  vân tay của một đơn vị = sha256(ast.dump(AST đã bỏ docstring))
  → đổi comment / docstring / định dạng: KHÔNG đổi vân tay
  → đổi logic (biểu thức, hằng số, nhánh, lời gọi): ĐỔI vân tay

Đơn vị khóa (FROZEN):
  - "path"              cả file — module thuần chiến lược;
  - "path::a,b"         chỉ các tên top-level a, b (và mọi tên top-level CÙNG FILE
                        mà chúng tham chiếu, đệ quy) — cho file lẫn phần tín hiệu
                        với phần khác (vd advisory_pipeline: tín hiệu vs giải thích).
Danh sách lấy từ bao đóng import tĩnh của technical_analysis.confluence,
agent.signal_aggregator, agent.risk_manager, rag.news_confirmation,
nlp.sentiment_pipeline (đo 2026-11-23); bỏ logger (chỉ ghi log) và phần giải
thích LLM (đã có prompt_sha256/model trong bảng advisories).

Snapshot: agent/strategy_snapshots/<version>.json. tests/unit/test_strategy_freeze.py
so code hiện tại với snapshot của version MỚI NHẤT → lệch = đỏ.

Đổi logic chiến lược → version mới:
    python -m agent.strategy_freeze snapshot v1.1
Thay đổi KHÔNG đổi hành vi nhưng đụng đơn vị khóa (vd thêm log): ghi đè có lý do
(lý do + đơn vị đổi được lưu trong file, có vết trong git):
    python -m agent.strategy_freeze snapshot v1.0 --reason "..."
Kiểm:  python -m agent.strategy_freeze check
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_DIR = Path(__file__).resolve().parent / "strategy_snapshots"
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"

FROZEN: tuple[str, ...] = (
    # Phân tích kỹ thuật
    "technical_analysis/confluence.py",
    "technical_analysis/fibonacci.py",
    "technical_analysis/indicator_pipeline.py",
    "technical_analysis/indicators.py",
    "technical_analysis/support_resistance.py",
    "technical_analysis/trend.py",
    # Gộp tín hiệu + SL/TP
    "agent/config.py",
    "agent/signal_aggregator.py",
    "agent/risk_manager.py",
    # Tin + xác nhận tin (news_conf đi vào aggregate_signal)
    "rag/config.py",
    "rag/news_confirmation.py",
    "rag/retriever.py",
    "rag/reranker.py",
    "rag/embedder.py",
    "rag/vector_store.py",
    # Sentiment (đầu vào của tín hiệu, trọng số 0.15)
    "nlp/engagement_weighting.py",
    "nlp/sentiment_pipeline.py",
    "nlp/multilingual_analyzer.py",
    "nlp/phobert_analyzer.py",
    "nlp/finbert_analyzer.py",
    "nlp/xlmr_analyzer.py",
    "nlp/schemas.py",
    "data_pipeline/symbols.py",
    # File lẫn: chỉ phần tín hiệu
    "agent/advisory_pipeline.py::compute_signal,latest_close,data_watermarks,SignalRecord",
    "agent/advisory_run.py::log_signals,COINS,ACCOUNT_BALANCE_REF",
    "dags/dag_advisory.py::run_log_signals",
    "data_pipeline/models.py::TIMEFRAME_DURATION",
    # Gắn coin + ngôn ngữ cho tin lúc thu (coins_mentioned → lọc tin, sentiment theo coin)
    "data_pipeline/telegram/historical_scraper.py::extract_coins,detect_language",
)

Reader = Callable[[str], str]


class StrategyFreezeError(RuntimeError):
    """Snapshot/đơn vị khóa không hợp lệ hoặc code lệch snapshot."""


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                node.body = body[1:] or [ast.Pass()]
    return tree


def _digest(nodes: list[ast.AST]) -> str:
    dump = "\n".join(ast.dump(n, include_attributes=False) for n in nodes)
    return hashlib.sha256(dump.encode()).hexdigest()


def _bound_names(stmt: ast.stmt) -> set[str]:
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {stmt.name}
    targets: list[ast.expr] = []
    if isinstance(stmt, ast.Assign):
        targets = stmt.targets
    elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
        targets = [stmt.target]
    return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}


def _select(tree: ast.Module, seeds: list[str], unit: str) -> list[ast.stmt]:
    """Câu lệnh top-level gán các tên seeds + tên cùng file chúng dùng (đệ quy)."""
    defs: dict[str, list[ast.stmt]] = {}
    for stmt in tree.body:
        for name in _bound_names(stmt):
            defs.setdefault(name, []).append(stmt)
    missing = [s for s in seeds if s not in defs]
    if missing:
        raise StrategyFreezeError(f"{unit}: không có tên top-level {missing}")
    wanted, stack = set(), list(seeds)
    while stack:
        name = stack.pop()
        if name in wanted:
            continue
        wanted.add(name)
        for stmt in defs[name]:
            for n in ast.walk(stmt):
                if isinstance(n, ast.Name) and n.id in defs and n.id not in wanted:
                    stack.append(n.id)
    # Giữ thứ tự trong file, mỗi câu lệnh một lần.
    return [s for s in tree.body if _bound_names(s) & wanted]


def _parse_unit(unit: str) -> tuple[str, Optional[list[str]]]:
    path, _, names = unit.partition("::")
    return path, ([n.strip() for n in names.split(",")] if names else None)


def fingerprint(unit: str, read: Reader) -> str:
    path, names = _parse_unit(unit)
    tree = _strip_docstrings(ast.parse(read(path), filename=path))
    assert isinstance(tree, ast.Module)
    return _digest([tree] if names is None else _select(tree, names, unit))


def _read_worktree(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _read_ref(ref: str) -> Reader:
    def read(path: str) -> str:
        res = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{ref}:{path}"],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise StrategyFreezeError(f"git show {ref}:{path}: {res.stderr.strip()}")
        return res.stdout

    return read


def fingerprints(read: Reader = _read_worktree) -> dict[str, str]:
    return {unit: fingerprint(unit, read) for unit in FROZEN}


def _version_key(version: str) -> tuple[int, ...]:
    m = re.fullmatch(r"v(\d+(?:\.\d+)*)", version)
    if not m:
        raise StrategyFreezeError(f"version phải dạng v<số>.<số>: {version!r}")
    return tuple(int(x) for x in m.group(1).split("."))


def snapshot_path(version: str) -> Path:
    _version_key(version)
    return SNAPSHOT_DIR / f"{version}.json"


def latest_version() -> str:
    versions = [p.stem for p in SNAPSHOT_DIR.glob("v*.json")]
    if not versions:
        raise StrategyFreezeError(f"không có snapshot nào trong {SNAPSHOT_DIR}")
    return max(versions, key=_version_key)


def load_snapshot(version: str) -> dict:
    data = json.loads(snapshot_path(version).read_text(encoding="utf-8"))
    if data.get("python") != PYTHON:
        raise StrategyFreezeError(
            f"snapshot {version} tạo bằng Python {data.get('python')}, đang chạy "
            f"{PYTHON} — ast.dump đổi theo phiên bản Python, so sánh vô nghĩa"
        )
    return data


def diff(version: Optional[str] = None, read: Reader = _read_worktree) -> list[str]:
    """Đơn vị lệch snapshot (rỗng = khớp). Danh sách FROZEN đổi cũng tính là lệch."""
    version = version or latest_version()
    frozen = load_snapshot(version)["units"]
    current = fingerprints(read)
    units = sorted(set(frozen) | set(current))
    return [u for u in units if frozen.get(u) != current.get(u)]


def write_snapshot(
    version: str, *, ref: Optional[str] = None, reason: Optional[str] = None
) -> list[str]:
    """Tạo snapshot version mới, hoặc ghi đè version cũ (bắt buộc reason)."""
    path = snapshot_path(version)
    read = _read_ref(ref) if ref else _read_worktree
    units = fingerprints(read)
    if path.exists():
        if not (reason or "").strip():
            raise StrategyFreezeError(
                f"{version} đã có snapshot — đổi logic chiến lược thì tạo version "
                "MỚI; chỉ ghi đè khi KHÔNG đổi hành vi, kèm --reason"
            )
        data = load_snapshot(version)
        changed = sorted(
            u
            for u in set(units) | set(data["units"])
            if units.get(u) != data["units"].get(u)
        )
        data["amendments"].append(
            {
                "date": date.today().isoformat(),
                "ref": ref,
                "reason": reason.strip(),
                "units": changed,
            }
        )
        data["units"] = units
    else:
        changed = sorted(units)
        data = {
            "version": version,
            "python": PYTHON,
            "created": date.today().isoformat(),
            "ref": ref,
            "units": units,
            "amendments": [],
        }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return changed


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m agent.strategy_freeze")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser(
        "check", help="so code với snapshot (mặc định: version mới nhất)"
    )
    c.add_argument("version", nargs="?")
    c.add_argument("--ref", help="so code ở git ref này thay vì cây làm việc")
    s = sub.add_parser("snapshot", help="ghi snapshot")
    s.add_argument("version")
    s.add_argument(
        "--ref", help="lấy code từ git ref (vd commit đang chạy trên server)"
    )
    s.add_argument("--reason", help="bắt buộc khi ghi đè version đã có")
    a = p.parse_args(argv)
    try:
        if a.cmd == "check":
            version = a.version or latest_version()
            bad = diff(version, _read_ref(a.ref) if a.ref else _read_worktree)
            if bad:
                print(f"LỆCH snapshot {version} ({len(bad)} đơn vị):")
                for u in bad:
                    print(f"  {u}")
                return 1
            print(f"OK khớp snapshot {version} ({len(FROZEN)} đơn vị)")
            return 0
        changed = write_snapshot(a.version, ref=a.ref, reason=a.reason)
        print(f"ghi {snapshot_path(a.version)}: {len(changed)} đơn vị mới/đổi")
        return 0
    except StrategyFreezeError as e:
        print(f"LỖI {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
