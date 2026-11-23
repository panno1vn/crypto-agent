"""
agent/ledger_publish.py với git THẬT: remote là repo bare trong tmp_path
(không mạng). Kiểm: push thành công, chạy lại không tạo commit rỗng, remote có
commit lạ → raise (không force), sửa/xóa file ngày đã công bố → raise.
"""

import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

from agent import ledger_export
from agent.ledger_export import GENESIS, canonical_day, sha256, verify_files
from agent.ledger_publish import (
    HASHES_FILE,
    LedgerPublishError,
    publish,
    publish_config,
    publish_from_env,
    publish_mode,
    ssh_command,
)

D0 = date(2026, 10, 20)
ID = ["-c", "user.name=t", "-c", "user.email=t@t.invalid"]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def repos(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True
    )
    ledger = tmp_path / "ledger"
    subprocess.run(
        ["git", "clone", "-q", str(remote), str(ledger)],
        check=True,
        capture_output=True,
    )
    return remote, ledger


def write_days(ledger: Path, n: int) -> list[str]:
    """Ghi n ngày nối chuỗi (đúng định dạng export_through) + hashes.txt."""
    prev, lines, hashes = GENESIS, [], []
    for i in range(n):
        d = D0 + timedelta(days=i)
        content = canonical_day(d, prev, {"signal_log": [{"id": i}], "advisories": [],
                                          "signal_outcomes": [], "signal_corrections": []})  # fmt: skip
        (ledger / f"{d.isoformat()}.json").write_bytes(content)
        prev = sha256(content)
        hashes.append(prev)
        lines.append(f"{d.isoformat()} {prev}\n")
    (ledger / HASHES_FILE).write_text("".join(lines))
    assert verify_files(ledger) == []
    return hashes


def log(repo: Path, ref: str = "HEAD") -> list[str]:
    return git(repo, "log", "--format=%s", ref).splitlines()


def test_hashes_file_trung_ledger_export():
    assert HASHES_FILE == ledger_export.HASHES_FILE


def test_push_lan_dau_vao_repo_rong(repos):
    remote, ledger = repos
    hashes = write_days(ledger, 2)
    r = publish(ledger)
    msg = f"ledger 2026-10-21 {hashes[-1][:12]}"
    assert r.committed == msg and r.pushed
    assert log(remote, "main") == [msg]
    assert git(remote, "show", "main:hashes.txt").endswith(hashes[-1])


def test_chay_lai_khong_tao_commit_rong(repos):
    remote, ledger = repos
    write_days(ledger, 1)
    publish(ledger)
    r = publish(ledger)
    assert r.committed is None and not r.pushed
    assert len(log(remote, "main")) == 1


def test_ngay_moi_thi_commit_tiep_fast_forward(repos):
    remote, ledger = repos
    write_days(ledger, 1)
    publish(ledger)
    hashes = write_days(ledger, 3)  # export ghi lại hashes.txt + thêm 2 ngày
    r = publish(ledger)
    assert r.pushed and r.committed == f"ledger 2026-10-22 {hashes[-1][:12]}"
    assert len(log(remote, "main")) == 2


def test_commit_xong_ma_push_loi_thi_lan_sau_push_bu(repos):
    remote, ledger = repos
    write_days(ledger, 1)
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'tu choi (gia lap mang loi)' >&2\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(LedgerPublishError, match="push"):
        publish(ledger)
    assert len(log(ledger)) == 1  # đã commit ở local, chưa lên remote
    hook.unlink()
    r = publish(ledger)
    assert r.committed is None and r.pushed  # không commit mới, chỉ push bù
    assert log(remote, "main") == log(ledger)


def test_remote_co_commit_la_thi_raise_khong_force(repos, tmp_path):
    remote, ledger = repos
    write_days(ledger, 1)
    publish(ledger)
    other = tmp_path / "other"
    subprocess.run(
        ["git", "clone", "-q", str(remote), str(other)], check=True, capture_output=True
    )
    (other / "README.md").write_text("người khác đẩy\n")
    git(other, "add", "README.md")
    git(other, *ID, "commit", "-qm", "commit lạ")
    git(other, "push", "-q", "origin", "main")
    foreign = git(remote, "rev-parse", "main")
    write_days(ledger, 2)
    with pytest.raises(LedgerPublishError, match="không nằm trong lịch sử local"):
        publish(ledger)
    assert git(remote, "rev-parse", "main") == foreign  # remote không bị ghi đè


@pytest.mark.parametrize("action", ["sua", "xoa"])
def test_sua_hoac_xoa_ngay_da_cong_bo_thi_raise(repos, action):
    remote, ledger = repos
    write_days(ledger, 2)
    publish(ledger)
    day = ledger / "2026-10-20.json"
    if action == "sua":
        day.write_bytes(day.read_bytes().replace(b'"id":0', b'"id":9'))
    else:
        day.unlink()
    with pytest.raises(LedgerPublishError, match="chỉ được THÊM ngày mới"):
        publish(ledger)
    assert len(log(remote, "main")) == 1


def test_khong_phai_goc_repo_thi_raise(repos):
    _, ledger = repos
    sub = ledger / "con"
    sub.mkdir()
    with pytest.raises(LedgerPublishError, match="không phải gốc repo"):
        publish(sub)


def test_thieu_hashes_txt_thi_raise(repos):
    _, ledger = repos
    with pytest.raises(LedgerPublishError, match="thiếu hashes.txt"):
        publish(ledger)


@pytest.mark.parametrize("value", [None, "", "  ", "GIT", "true"])
def test_ledger_publish_phai_tuong_minh(value):
    env = {} if value is None else {"LEDGER_PUBLISH": value}
    with pytest.raises(LedgerPublishError, match="LEDGER_PUBLISH"):
        publish_mode(env)


def test_none_thi_khong_cong_bo():
    assert publish_from_env({"LEDGER_PUBLISH": "none"}) is None


def test_git_thieu_env_ssh_thi_raise():
    with pytest.raises(
        LedgerPublishError, match="LEDGER_SSH_KEY, LEDGER_SSH_KNOWN_HOSTS"
    ):
        publish_from_env({"LEDGER_PUBLISH": "git", "LEDGER_DIR": "/x"})


def test_ssh_command_kiem_file_va_khong_tat_kiem_host(tmp_path):
    key, kh = tmp_path / "id ed25519", tmp_path / "known_hosts"
    with pytest.raises(LedgerPublishError, match="LEDGER_SSH_KEY"):
        ssh_command(str(key), str(kh))
    key.write_text("x")
    kh.write_text("x")
    cmd = ssh_command(str(key), str(kh))
    assert "StrictHostKeyChecking=yes" in cmd and "IdentitiesOnly=yes" in cmd
    assert f"'{key}'" in cmd  # đường dẫn có dấu cách được quote


def _git_env(tmp_path, ledger: Path, **extra) -> dict:
    key, kh = tmp_path / "id_ed25519", tmp_path / "known_hosts"
    key.write_text("x")
    kh.write_text("x")
    env = {"LEDGER_PUBLISH": "git", "LEDGER_DIR": str(ledger),
           "LEDGER_SSH_KEY": str(key), "LEDGER_SSH_KNOWN_HOSTS": str(kh)}  # fmt: skip
    env.update(extra)
    return env


def test_git_khong_co_lenh_git_thi_raise(repos, tmp_path):
    """EC2 2026-11-23: image airflow có ssh, KHÔNG có git → phải đỏ ở preflight."""
    _, ledger = repos
    empty = tmp_path / "bin_rong"
    empty.mkdir()
    with pytest.raises(LedgerPublishError, match="không thấy lệnh: git, ssh"):
        publish_config(_git_env(tmp_path, ledger, PATH=str(empty)))


def test_git_ledger_dir_chua_clone_thi_raise(tmp_path):
    plain = tmp_path / "ledger_thuong"
    plain.mkdir()
    (plain / ".git").write_text("")  # không phải repo thật
    with pytest.raises(LedgerPublishError):
        publish_config(_git_env(tmp_path, tmp_path / "khong_co"))
    with pytest.raises(LedgerPublishError, match="git rev-parse"):
        publish_config(_git_env(tmp_path, plain))


def test_git_du_dieu_kien_thi_tra_repo_va_ssh(repos, tmp_path):
    _, ledger = repos
    repo, ssh = publish_config(_git_env(tmp_path, ledger))
    assert repo == ledger and "StrictHostKeyChecking=yes" in ssh
