"""
scripts/verify_ledger_files.py (bản độc lập cho người ngoài) phải cho kết quả
GIỐNG agent/ledger_export.verify_files trên cùng thư mục — hai bản kiểm lệch
nhau là đúng kiểu bug "hai bản sao trôi khác nhau" (docs/context/05).
"""

import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from agent.ledger_export import (
    GENESIS,
    HASHES_FILE,
    canonical_day,
    sha256,
    verify_files,
)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_ledger_files.py"
D0 = date(2026, 10, 20)


def load_script():
    import importlib.util

    spec = importlib.util.spec_from_file_location("verify_ledger_files", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build(d: Path, n: int) -> None:
    prev, lines = GENESIS, []
    for i in range(n):
        day = D0 + timedelta(days=i)
        rows = {"signal_log": [{"id": i, "p": "1.5"}], "advisories": [],
                "signal_outcomes": [], "signal_corrections": []}  # fmt: skip
        content = canonical_day(day, prev, rows)
        (d / f"{day.isoformat()}.json").write_bytes(content)
        prev = sha256(content)
        lines.append(f"{day.isoformat()} {prev}\n")
    (d / HASHES_FILE).write_text("".join(lines))


def tamper_edit(d):
    p = d / "2026-10-21.json"
    p.write_bytes(p.read_bytes().replace(b'"id":1', b'"id":7'))


def tamper_delete_middle(d):
    (d / "2026-10-21.json").unlink()


def tamper_hashes(d):
    (d / HASHES_FILE).write_text(
        (d / HASHES_FILE).read_text().replace("2026-10-22 ", "2026-10-22 0")
    )


def tamper_rename(d):
    (d / "2026-10-22.json").rename(d / "2026-10-23.json")


@pytest.mark.parametrize(
    "tamper", [None, tamper_edit, tamper_delete_middle, tamper_hashes, tamper_rename]
)
def test_ban_doc_lap_khop_ban_trong_agent(tmp_path, tamper):
    build(tmp_path, 3)
    if tamper:
        tamper(tmp_path)
    expected = verify_files(tmp_path)
    assert load_script().verify(tmp_path) == expected
    assert (expected == []) == (tamper is None)


def test_cli_exit_code(tmp_path):
    build(tmp_path, 2)
    ok = subprocess.run([sys.executable, "-I", str(SCRIPT), str(tmp_path)],
                        capture_output=True, text=True)  # fmt: skip
    assert ok.returncode == 0 and "OK: 2 ngày" in ok.stdout
    tamper_edit_first = tmp_path / "2026-10-20.json"
    tamper_edit_first.write_bytes(tamper_edit_first.read_bytes() + b" ")
    bad = subprocess.run([sys.executable, "-I", str(SCRIPT), str(tmp_path)],
                         capture_output=True, text=True)  # fmt: skip
    assert bad.returncode == 1 and "LỖI" in bad.stdout


def test_script_chi_dung_thu_vien_chuan():
    import ast

    tree = ast.parse(SCRIPT.read_text())
    mods = {
        a.name.split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import)
        for a in n.names
    }
    mods |= {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
    }
    assert mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names)
