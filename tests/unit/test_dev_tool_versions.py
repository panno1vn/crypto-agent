"""
Phiên bản black/isort/flake8: .pre-commit-config.yaml PHẢI khớp requirements.txt.

2026-11-23 (B2 CI): .venv có black 26.5.1, pre-commit ghim 23.11.0 → hai bản
format ngược nhau (commit b362640 format confluence.py bằng black 26, pre-commit
23 lại muốn đổi về). CI chạy pre-commit trên toàn repo sẽ đỏ vì lệch công cụ,
không vì lỗi code. Nâng một phía thì phải nâng phía kia trong cùng commit.
"""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
# repo pre-commit → tên gói trên PyPI
TOOLS = {
    "https://github.com/psf/black": "black",
    "https://github.com/PyCQA/isort": "isort",
    "https://github.com/PyCQA/flake8": "flake8",
}


def _precommit_revs() -> dict[str, str]:
    cfg = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    return {TOOLS[r["repo"]]: r["rev"] for r in cfg["repos"] if r["repo"] in TOOLS}


def _requirement_pins() -> dict[str, str]:
    pins = {}
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;#]+)", line.strip())
        if m:
            pins[m.group(1).lower()] = m.group(2)
    return pins


def test_precommit_co_du_3_cong_cu():
    assert set(_precommit_revs()) == set(TOOLS.values())


@pytest.mark.parametrize("tool", sorted(TOOLS.values()))
def test_phien_ban_precommit_khop_requirements(tool):
    revs, pins = _precommit_revs(), _requirement_pins()
    assert tool in pins, f"{tool} không ghim (==) trong requirements.txt"
    assert revs[tool] == pins[tool], (
        f"{tool}: pre-commit {revs[tool]} ≠ requirements.txt {pins[tool]} — "
        "đổi cả hai trong cùng commit (black khác bản → format ngược nhau)"
    )
