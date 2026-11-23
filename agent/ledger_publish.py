"""
agent/ledger_publish.py

Công bố hash ngày ra repo git công khai riêng `crypto-agent-ledger`
(docs/MVP_DESIGN.md §3.5, M3 Pan duyệt 2026-10-26). Lớp bất biến thứ 3: chủ
DB tắt được trigger, nhưng không sửa được lịch sử đã đẩy lên GitHub mà không
lộ (force-push đổi hash commit, người đã clone thấy ngay).

LEDGER_DIR là một bản clone của repo ledger. Mỗi lần chạy:
  1. kiểm remote: nhánh trên remote phải là TỔ TIÊN của HEAD local (chỉ
     fast-forward). Remote có commit lạ → raise, KHÔNG pull/merge/force.
  2. `git add` CHỈ file ngày `YYYY-MM-DD.json` + `hashes.txt`. Thay đổi đã
     stage chỉ được là: THÊM file ngày mới, thêm/sửa hashes.txt. Sửa/xóa một
     file ngày đã commit → raise (đó là viết lại lịch sử sổ).
  3. có thay đổi → commit "ledger YYYY-MM-DD <hash12>" (ngày cuối trong
     hashes.txt); không có → không tạo commit rỗng.
  4. HEAD local đi trước remote → `git push` (không bao giờ --force).

Env (publish_from_env):
  LEDGER_PUBLISH  bắt buộc, "git" | "none". "none" = chọn TƯỜNG MINH khi chưa
                  có repo ledger (Pan chưa tạo) — không phải default ngầm.
  LEDGER_DIR      bắt buộc.
  Với "git": LEDGER_SSH_KEY (đường dẫn deploy key CHỈ ghi được repo ledger)
  và LEDGER_SSH_KNOWN_HOSTS (file known_hosts có github.com — kiểm khóa máy
  chủ, không tắt StrictHostKeyChecking). Key không bao giờ nằm trong code.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

from data_pipeline.logger import get_logger

logger = get_logger(__name__)

PUBLISH_MODES = ("git", "none")
REQUIRED_TOOLS = ("git", "ssh")  # git push qua ssh (GIT_SSH_COMMAND)
HASHES_FILE = "hashes.txt"  # trùng agent/ledger_export.HASHES_FILE (test kiểm)
DAY_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
# Danh tính commit cố định: container Airflow không có git config người dùng;
# commit của bot ledger không nên mang tên/email cá nhân của Pan.
GIT_IDENTITY = ("-c", "user.name=crypto-agent ledger", "-c", "user.email=ledger@crypto-agent.invalid")  # fmt: skip
GIT_TIMEOUT_S = 120


class LedgerPublishError(RuntimeError):
    """Không công bố được (remote lệch, thay đổi không hợp lệ, git lỗi)."""


@dataclass(frozen=True)
class PublishResult:
    committed: Optional[str]  # message commit mới, None nếu không có gì mới
    pushed: bool


def _git(
    repo: Path, *args: str, env: Optional[Mapping[str, str]] = None, check=True
) -> subprocess.CompletedProcess:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            env=None if env is None else {**os.environ, **env},
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise LedgerPublishError(f"không chạy được git {' '.join(args)}: {e}") from e
    if check and res.returncode != 0:
        raise LedgerPublishError(
            f"git {' '.join(args)} lỗi (exit {res.returncode}): {res.stderr.strip()}"
        )
    return res


def ssh_command(key_path: str, known_hosts: str) -> str:
    """GIT_SSH_COMMAND: chỉ dùng đúng deploy key, kiểm khóa máy chủ."""
    for label, p in (("LEDGER_SSH_KEY", key_path), ("LEDGER_SSH_KNOWN_HOSTS", known_hosts)):  # fmt: skip
        if not Path(p).is_file():
            raise LedgerPublishError(f"{label}: không thấy file {p}")
    return (
        f"ssh -i {shlex.quote(key_path)} -o IdentitiesOnly=yes "
        f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={shlex.quote(known_hosts)}"
    )


def _check_repo(repo: Path) -> str:
    """LEDGER_DIR phải là GỐC một repo git đang ở một nhánh. Trả tên nhánh."""
    if not repo.is_dir():
        raise LedgerPublishError(f"LEDGER_DIR không tồn tại: {repo}")
    top = _git(repo, "rev-parse", "--show-toplevel").stdout.strip()
    if Path(top).resolve() != repo.resolve():
        raise LedgerPublishError(
            f"LEDGER_DIR {repo} không phải gốc repo ledger (gốc là {top}) — "
            "cần `git clone <repo ledger> LEDGER_DIR`"
        )
    res = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    if res.returncode != 0:
        raise LedgerPublishError(f"{repo}: HEAD không ở nhánh nào (detached)")
    return res.stdout.strip()


def _remote_head(repo: Path, remote: str, branch: str, env) -> Optional[str]:
    """sha nhánh trên remote; None nếu remote chưa có nhánh (repo mới tạo)."""
    out = _git(
        repo, "ls-remote", "--heads", remote, f"refs/heads/{branch}", env=env
    ).stdout.strip()
    if not out:
        return None
    sha = out.split()[0]
    _git(repo, "fetch", "--quiet", remote, f"refs/heads/{branch}", env=env)
    return sha


def _has_commits(repo: Path) -> bool:
    return _git(repo, "rev-parse", "--verify", "--quiet", "HEAD", check=False).returncode == 0  # fmt: skip


def _check_fast_forward(repo: Path, remote_sha: Optional[str]) -> None:
    if remote_sha is None:
        return
    if not _has_commits(repo):
        raise LedgerPublishError(
            f"remote đã có lịch sử ({remote_sha[:12]}) mà clone local rỗng — "
            "clone lại repo ledger thay vì tạo repo mới"
        )
    res = _git(repo, "merge-base", "--is-ancestor", remote_sha, "HEAD", check=False)
    if res.returncode == 1:
        raise LedgerPublishError(
            f"remote có commit {remote_sha[:12]} không nằm trong lịch sử local — "
            "ai đó đã đẩy lên repo ledger. KHÔNG tự merge/force; kiểm tay."
        )
    if res.returncode != 0:
        raise LedgerPublishError(f"git merge-base lỗi: {res.stderr.strip()}")


def _stage(repo: Path) -> list[tuple[str, str]]:
    files = sorted(p.name for p in repo.iterdir() if DAY_FILE.match(p.name))
    if not (repo / HASHES_FILE).is_file():
        raise LedgerPublishError(f"{repo}: thiếu {HASHES_FILE} — chưa chạy export?")
    _git(repo, "add", "--", HASHES_FILE, *files)
    out = _git(repo, "diff", "--cached", "--name-status", "--no-renames").stdout
    changes = [tuple(line.split("\t", 1)) for line in out.splitlines() if line]
    bad = [
        (st, name)
        for st, name in changes
        if not (
            (st == "A" and DAY_FILE.match(name))
            or (name == HASHES_FILE and st in ("A", "M"))
        )
    ]
    # File ngày đã commit mà bị xóa khỏi đĩa: `git add` danh sách file đang có
    # không stage được việc xóa → còn nằm ở thay đổi CHƯA stage.
    unstaged = _git(repo, "diff", "--name-status", "--no-renames").stdout
    bad += [
        tuple(line.split("\t", 1))
        for line in unstaged.splitlines()
        if line
        and (DAY_FILE.match(line.split("\t", 1)[1]) or line.endswith(HASHES_FILE))
    ]
    if bad:
        raise LedgerPublishError(
            f"thay đổi không hợp lệ cho sổ đã công bố (chỉ được THÊM ngày mới): {bad}"
        )
    return changes


def _commit_message(repo: Path) -> str:
    lines = (repo / HASHES_FILE).read_text().split()
    if len(lines) < 2:
        raise LedgerPublishError(f"{HASHES_FILE} rỗng")
    day, h = lines[-2], lines[-1]
    return f"ledger {day} {h[:12]}"


def publish(
    repo: Path,
    *,
    remote: str = "origin",
    git_ssh_command: Optional[str] = None,
) -> PublishResult:
    env = None if git_ssh_command is None else {"GIT_SSH_COMMAND": git_ssh_command}
    branch = _check_repo(repo)
    remote_sha = _remote_head(repo, remote, branch, env)
    _check_fast_forward(repo, remote_sha)

    message = None
    if _stage(repo):
        message = _commit_message(repo)
        _git(repo, *GIT_IDENTITY, "commit", "--quiet", "-m", message)
        logger.info(f"[LEDGER] commit: {message}")

    head = (
        _git(repo, "rev-parse", "HEAD").stdout.strip() if _has_commits(repo) else None
    )
    if head is None or head == remote_sha:
        logger.info(f"[LEDGER] {remote}/{branch} đã cập nhật, không push")
        return PublishResult(message, False)
    _git(repo, "push", "--quiet", remote, f"HEAD:refs/heads/{branch}", env=env)
    logger.info(f"[LEDGER] đã push {head[:12]} lên {remote}/{branch}")
    return PublishResult(message, True)


def publish_mode(env: Mapping[str, str] = os.environ) -> str:
    mode = (env.get("LEDGER_PUBLISH") or "").strip()
    if mode not in PUBLISH_MODES:
        raise LedgerPublishError(
            f"LEDGER_PUBLISH phải là 'git' hoặc 'none' (tường minh), nhận {mode!r}"
        )
    return mode


def publish_config(env: Mapping[str, str] = os.environ) -> Optional[tuple[Path, str]]:
    """
    Kiểm env công bố; gọi ĐẦU task (trước khi ghi ledger_days) để cấu hình sai
    làm đỏ ngay. None = LEDGER_PUBLISH=none; ngược lại (LEDGER_DIR, GIT_SSH_COMMAND).
    """
    if publish_mode(env) == "none":
        return None
    missing = [
        k
        for k in ("LEDGER_DIR", "LEDGER_SSH_KEY", "LEDGER_SSH_KNOWN_HOSTS")
        if not (env.get(k) or "").strip()
    ]
    if missing:
        raise LedgerPublishError(f"LEDGER_PUBLISH=git cần env: {', '.join(missing)}")
    # 2026-11-23: image airflow (Debian) có ssh nhưng KHÔNG có git — trước đây
    # chỉ lộ lúc 00:30 khi push. Kiểm ở đây = preflight lúc dựng + đầu DAG.
    tools_missing = [t for t in REQUIRED_TOOLS if shutil.which(t, path=env.get("PATH")) is None]  # fmt: skip
    if tools_missing:
        raise LedgerPublishError(
            f"LEDGER_PUBLISH=git nhưng không thấy lệnh: {', '.join(tools_missing)} "
            "(cài trong Dockerfile.airflow)"
        )
    ssh = ssh_command(
        env["LEDGER_SSH_KEY"].strip(), env["LEDGER_SSH_KNOWN_HOSTS"].strip()
    )
    repo = Path(env["LEDGER_DIR"].strip())
    _check_repo(repo)  # chưa clone repo ledger vào LEDGER_DIR → đỏ ngay
    return repo, ssh


def publish_from_env(env: Mapping[str, str] = os.environ) -> Optional[PublishResult]:
    """Gọi từ dag_ledger_daily SAU export_through + verify_db."""
    cfg = publish_config(env)
    if cfg is None:
        logger.warning("[LEDGER] LEDGER_PUBLISH=none — KHÔNG công bố hash ngày")
        return None
    repo, ssh = cfg
    return publish(repo, git_ssh_command=ssh)
