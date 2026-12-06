"""
deploy/cho_khe.sh: chờ khe không DAG rồi chạy lệnh; quá hạn chót → ABORT.

Chạy bash THẬT. Đồng hồ và lệnh kiểm DagRun thay bằng env (biên Airflow), đồng
hồ giả tăng STEP giây mỗi lần đọc nên test không phải chờ thật.
"""

import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "cho_khe.sh"
DAY = int(datetime(2026, 12, 8, tzinfo=timezone.utc).timestamp())
STEP = 10


def _t(hms: str) -> int:
    h, m, s = map(int, hms.split(":"))
    return DAY + h * 3600 + m * 60 + s


def _run(tmp_path, start, deadline, cmd, running="echo 'running: []'"):
    clock = tmp_path / "clock"
    clock.write_text(str(_t(start)))
    env = {
        "PATH": "/usr/bin:/bin",
        "CHO_KHE_NOW": f"read t < {clock}; echo $t; echo $((t + {STEP})) > {clock}",
        "CHO_KHE_RUNNING": running,
        "CHO_KHE_SLEEP": "0",
    }
    return subprocess.run(
        ["bash", str(SCRIPT), deadline, "--", *cmd],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _ran_at(out: str) -> str:
    line = next(x for x in out.splitlines() if "→ chạy" in x)
    return line.split("@ ")[1].split(" ")[0]


def test_trong_khe_va_khong_dag_thi_chay(tmp_path):
    mark = tmp_path / "ran"
    p = _run(tmp_path, "10:01:00", "10:19:30", ["touch", str(mark)])
    assert p.returncode == 0, p.stdout + p.stderr
    assert mark.exists()


def test_ngoai_khe_cho_toi_khe_50_20(tmp_path):
    mark = tmp_path / "ran"
    p = _run(tmp_path, "09:30:00", "10:19:30", ["touch", str(mark)])
    assert p.returncode == 0, p.stdout
    ran = _ran_at(p.stdout)
    assert "09:50:20" <= ran <= "09:59:59", ran


def test_mep_khe_sau_lenh_kiem_running_thi_khong_chay(tmp_path):
    """Đọc 1 (gốc hạn chót) :09:15; t = :09:25 trong khe; sau lệnh kiểm running
    t2 = :09:35 ngoài khe → không chạy ở đó, đợi khe :10:30. (Bản đầu bắt đầu ở
    :09:25 nên t đã ngoài khe: đột biến bỏ kiểm lại khe SỐNG SÓT.)"""
    mark = tmp_path / "ran"
    p = _run(tmp_path, "10:09:15", "10:19:30", ["touch", str(mark)])
    assert p.returncode == 0, p.stdout
    assert "chưa được (10:09:35)" in p.stdout  # đã thử ở mép, bị chặn
    assert _ran_at(p.stdout) >= "10:10:30"


def test_dag_dang_chay_thi_doi(tmp_path):
    n = tmp_path / "n"
    n.write_text("0")
    running = (
        f"read k < {n}; echo $((k + 1)) > {n}; "
        "if [ $k -lt 3 ]; then echo \"running: [('dag_monitor', 'x')]\"; "
        "else echo 'running: []'; fi"
    )
    mark = tmp_path / "ran"
    p = _run(tmp_path, "10:01:00", "10:19:30", ["touch", str(mark)], running=running)
    assert p.returncode == 0, p.stdout
    assert mark.exists() and int(n.read_text()) == 4
    assert p.stdout.count("chưa được") == 3


def test_qua_han_chot_luc_bat_dau_thi_abort(tmp_path):
    mark = tmp_path / "ran"
    p = _run(tmp_path, "10:25:00", "10:19:30", ["touch", str(mark)])
    assert p.returncode == 3
    assert "ABORT" in p.stdout and not mark.exists()


def test_kiem_running_loi_thi_khong_chay_mu_va_abort(tmp_path):
    """Airflow chết: lệnh kiểm in lỗi → không bao giờ là 'running: []'."""
    mark = tmp_path / "ran"
    p = _run(
        tmp_path,
        "10:01:00",
        "10:05:00",
        ["touch", str(mark)],
        running="echo 'Error: No such container: crypto_airflow' >&2; exit 1",
    )
    assert p.returncode == 3
    assert not mark.exists()


def test_ma_thoat_cua_lenh_duoc_giu(tmp_path):
    p = _run(tmp_path, "10:01:00", "10:19:30", ["bash", "-c", "exit 7"])
    assert p.returncode == 7


@pytest.mark.parametrize(
    "args",
    [
        ["10:19:30", "git", "status"],  # thiếu --
        ["10:19", "--", "true"],  # thiếu giây
        ["25:00:00", "--", "true"],
        ["10:19:30", "--"],  # thiếu lệnh
    ],
)
def test_sai_cach_dung_thi_ma_2(args):
    p = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True)
    assert p.returncode == 2


@pytest.mark.parametrize(
    "start,in_slot",
    [
        ("10:00:49", False),
        ("10:00:50", True),
        ("10:09:30", True),
        ("10:09:31", False),
        ("10:10:29", False),
        ("10:10:30", True),
        ("10:14:30", True),
        ("10:14:31", False),
        ("10:15:19", False),
        ("10:15:20", True),
        ("10:19:30", True),
        ("10:19:31", False),
        ("10:50:19", False),
        ("10:50:20", True),
        ("10:59:59", True),
    ],
)
def test_bien_khe(tmp_path, start, in_slot):
    """Đồng hồ theo dãy: (gốc hạn chót, t, t2) = start, rồi nhảy sang ngày sau.
    Trong khe → chạy ở lần thử đầu; ngoài khe → lần đọc kế đã quá hạn → 3."""
    seq = tmp_path / "seq"
    seq.write_text("\n".join([str(_t(start))] * 3) + "\n")
    mark = tmp_path / "ran"
    p = subprocess.run(
        ["bash", str(SCRIPT), "23:59:59", "--", "touch", str(mark)],
        env={
            "PATH": "/usr/bin:/bin",
            "CHO_KHE_NOW": (
                f"if [ -s {seq} ]; then head -1 {seq}; sed -i 1d {seq}; "
                f"else echo {DAY + 2 * 86400}; fi"
            ),
            "CHO_KHE_RUNNING": "echo 'running: []'",
            "CHO_KHE_SLEEP": "0",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if in_slot:
        assert p.returncode == 0 and mark.exists(), p.stdout
    else:
        assert p.returncode == 3 and not mark.exists(), p.stdout
