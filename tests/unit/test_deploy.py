"""
tests/unit/test_deploy.py

Script vận hành trên host EC2 (deploy/, bộ deploy phần 3) — phần chạy được không
cần Docker/AWS. Phần cần Docker thật: tests/integration/test_deploy_scripts.py.
aws CLI thay bằng runner giả (luật repo: chỉ giả ở biên network/credential).
"""

import ast
import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from deploy import dump_check, ssm_env, summarize_resources

ROOT = Path(__file__).parents[2]
DEPLOY = ROOT / "deploy"
REQUIRED = ssm_env.required_vars(ssm_env.COMPOSE.read_text())


# --------------------------------------------------------------------------
# Python 3.9 trên host (Amazon Linux 2023)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(DEPLOY.glob("*.py")), ids=lambda p: p.name)
def test_cu_phap_python_3_9(path):
    ast.parse(path.read_text(), feature_version=(3, 9))
    # `X | Y` trong chú thích kiểu chỉ an toàn nhờ __future__.annotations
    if path.name != "__init__.py":
        assert "from __future__ import annotations" in path.read_text()


# --------------------------------------------------------------------------
# ssm_env
# --------------------------------------------------------------------------


def _params(values: dict, typ="SecureString") -> list:
    return [
        {"Name": f"{ssm_env.SSM_PATH}/{k}", "Value": v, "Type": typ}
        for k, v in values.items()
    ]


FAKE_TOKEN = "1234567890:" + "A" * 35  # đúng dạng BotFather, không phải token thật


def _good() -> dict:
    values = {k: f"gia-tri-{k.lower()}" for k in REQUIRED}
    values.update({k: FAKE_TOKEN for k in ssm_env.BOT_TOKEN_VARS})
    return values


def test_bien_bat_buoc_lay_tu_compose_prod():
    assert {"POSTGRES_PASSWORD", "APP_DB_PASSWORD", "TELEGRAM_BOT_TOKEN"} <= REQUIRED
    assert set(ssm_env.OPS_VARS) <= REQUIRED
    # +BOT_USAGE_HASH_KEY (2026-11-21), +TRADER_ALLOWED_TG_IDS (2026-12-04, lệnh trader),
    # +TRADER_DB_PASSWORD (2026-12-05, role trader_rw),
    # +TRADER_KEY_ENC_KEY (2026-12-05, service crypto_trader)
    # +STATUS_S3_URI (2026-12-16, service crypto_publisher, file 19 D5)
    assert len(REQUIRED) == 22


def _runner(params):
    def run(cmd, **kw):
        assert cmd[:3] == ["aws", "ssm", "get-parameters-by-path"]
        assert "--with-decryption" in cmd and ssm_env.SSM_PATH in cmd
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"Parameters": params}), ""
        )

    return run


def test_ghi_env_quyen_600_nhay_don_khong_in_gia_tri(tmp_path, capsys):
    values = {**_good(), "HEARTBEAT_URL": "https://hc-ping.com/abc$def"}
    out = tmp_path / ".env"
    assert ssm_env.main([str(out)], runner=_runner(_params(values))) == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    text = out.read_text()
    assert "HEARTBEAT_URL='https://hc-ping.com/abc$def'\n" in text  # $ giữ nguyên
    printed = capsys.readouterr().out
    assert "22 biến" in printed
    assert not any(v in printed for v in values.values())


@pytest.mark.parametrize(
    "mutate,expect",
    [
        (lambda v: v.pop("APP_DB_PASSWORD"), "thiếu trong SSM"),
        (lambda v: v.update(APP_DB_PASWORD="x"), "thừa"),
        (lambda v: v.update(APP_DB_PASSWORD="co'nhay"), "nháy đơn"),
        (lambda v: v.update(APP_DB_PASSWORD="hai\ndong"), "xuống dòng"),
        (lambda v: v.update(APP_DB_PASSWORD=""), "rỗng"),
        # EC2 2026-11-21: 2 chuỗi dán dính (dài 88) → bot InvalidToken, restart mãi
        (
            lambda v: v.update(TELEGRAM_BOT_TOKEN=FAKE_TOKEN + ":" + FAKE_TOKEN),
            "TELEGRAM_BOT_TOKEN: không đúng dạng token bot",
        ),
        (lambda v: v.update(ALERT_BOT_TOKEN="1234567890:ngan"), "ALERT_BOT_TOKEN"),
    ],
)
def test_ssm_sai_thi_dung_va_khong_ghi_file(tmp_path, capsys, mutate, expect):
    values = _good()
    mutate(values)
    out = tmp_path / ".env"
    assert ssm_env.main([str(out)], runner=_runner(_params(values))) == 1
    printed = capsys.readouterr().out
    assert expect in printed
    assert FAKE_TOKEN not in printed  # chỉ độ dài, không bao giờ giá trị
    assert not out.exists()


def test_tham_so_string_thuong_bi_tu_choi():
    params = _params(_good())
    params[0]["Type"] = "String"
    with pytest.raises(RuntimeError, match="cần SecureString"):
        ssm_env.to_env(params, REQUIRED)


def test_aws_loi_thi_bao_ma_loi(tmp_path, capsys):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 254, "", "AccessDeniedException: ...")

    assert ssm_env.main([str(tmp_path / ".env")], runner=run) == 1
    assert "exit 254" in capsys.readouterr().out


def test_ghi_de_nguyen_tu_khong_de_file_tam(tmp_path):
    out = tmp_path / ".env"
    out.write_text("cu\n")
    ssm_env.write_atomic(out, "moi\n")
    assert out.read_text() == "moi\n"
    assert [p.name for p in tmp_path.iterdir()] == [".env"]


# --------------------------------------------------------------------------
# summarize_resources
# --------------------------------------------------------------------------


def _csv(tmp_path, avail_mb, gap_at=None):
    lines = ["ts_utc,entity,metric,value"]
    minute = 0
    for i, a in enumerate(avail_mb):
        minute += 15 if i == gap_at else 5
        ts = f"2026-11-28T{minute // 60:02d}:{minute % 60:02d}:00Z"
        lines += [
            f"{ts},host,mem_total_mb,7936",
            f"{ts},host,mem_avail_mb,{a}",
            f"{ts},host,cpu_steal,{i}",
            f"{ts},crypto_airflow,mem_mb,{3000 + i}",
            f"{ts},crypto_airflow,cpu_pct,50",
        ]
    p = tmp_path / "2026-11-28.csv"
    p.write_text("\n".join(lines) + "\n")
    return p


def test_ram_trong_min_duoi_1gb_thi_nang_r7g(tmp_path):
    out = "\n".join(
        summarize_resources.summarize(
            summarize_resources.load([str(_csv(tmp_path, [3000, 900, 2500]))])
        )
    )
    assert "NÂNG r7g.large: RAM trống MIN 900 MB" in out
    assert "Lỗ mẫu > 10 phút: 0" in out


def test_ram_du_thi_giu_t4g_va_bao_lo_mau(tmp_path):
    out = "\n".join(
        summarize_resources.summarize(
            summarize_resources.load(
                [str(_csv(tmp_path, [3000, 2000, 2500], gap_at=2))]
            )
        )
    )
    assert "GIỮ t4g.large (trống MIN 2000 MB" in out
    assert "Lỗ mẫu > 10 phút: 1" in out and "CẢNH BÁO: có lỗ mẫu" in out


def test_header_la_thi_bao_loi(tmp_path, capsys):
    p = tmp_path / "x.csv"
    p.write_text("a,b\n1,2\n")
    assert summarize_resources.main([str(p)]) == 1
    assert "header lạ" in capsys.readouterr().out


# --------------------------------------------------------------------------
# dump_check
# --------------------------------------------------------------------------

COUNTS = "advisories,225\nalembic_version,1\nsignal_log,240\n"


def _manifest():
    return dump_check.build_manifest(
        dump_check.parse_counts(COUNTS),
        10,
        "3d8e5f1a7c92",
        "a" * 64,
        1,
        "img",
        "v",
        "db",
    )


def test_khoi_phuc_du_hoac_nhieu_hon_la_ok():
    restored = {"advisories": 226, "alembic_version": 1, "signal_log": 240}
    assert dump_check.compare(_manifest(), restored, 10, "3d8e5f1a7c92") == []


def test_khoi_phuc_thieu_dong_thieu_bang_thieu_trigger_deu_bao():
    errors = dump_check.compare(
        _manifest(), {"advisories": 224, "alembic_version": 1}, 8, "khac"
    )
    text = "\n".join(errors)
    assert "advisories: khôi phục 224 dòng < 225" in text
    assert "thiếu bảng signal_log" in text
    assert "trigger: khôi phục 8 ≠ 10" in text
    assert "alembic" in text


def test_cli_manifest_roi_compare(tmp_path, capsys):
    # Đi qua main() đúng như backup_db.sh / verify_dump.sh gọi (lỗi đếm đối số
    # 2026-11-20 chỉ lộ ở đây, không lộ khi gọi hàm bên trong).
    counts = tmp_path / "c.csv"
    counts.write_text(COUNTS)
    args = [str(counts), "10", "rev", "a" * 64, "1", "img", "v", "db"]
    assert dump_check.main(["manifest", *args]) == 0
    manifest = tmp_path / "m.json"
    manifest.write_text(capsys.readouterr().out)
    assert json.loads(manifest.read_text())["counts"]["signal_log"] == 240
    assert dump_check.main(["compare", str(manifest), str(counts), "10", "rev"]) == 0
    assert "khôi phục OK (3 bảng, 466 dòng" in capsys.readouterr().out
    assert dump_check.main(["compare", str(manifest), str(counts), "9", "rev"]) == 1
    assert dump_check.main(["manifest", *args[:-1]]) == 2


def test_manifest_tu_choi_sha_va_alembic_rong():
    with pytest.raises(ValueError, match="sha256"):
        dump_check.build_manifest({"t": 1}, 10, "x", "ngan", 1, "i", "v", "d")
    with pytest.raises(ValueError, match="alembic"):
        dump_check.build_manifest({"t": 1}, 10, "", "a" * 64, 1, "i", "v", "d")


# --------------------------------------------------------------------------
# crontab, IAM, quyền thực thi
# --------------------------------------------------------------------------

CRON = (DEPLOY / "crontab").read_text()
JOBS = [
    ln
    for ln in CRON.splitlines()
    if ln.strip() and not ln.startswith("#") and not re.match(r"[A-Z_]+=", ln)
]


def test_crontab_moi_dong_5_truong_va_script_ton_tai_chay_duoc():
    assert len(JOBS) == 3
    for job in JOBS:
        fields = job.split()
        assert all(re.fullmatch(r"[0-9*/,-]+", f) for f in fields[:5]), job
        script = fields[5].replace("__REPO__/", "")
        assert os.access(ROOT / script, os.X_OK), script
        assert ">>__OPS__/cron.log 2>&1" in job


def test_crontab_backup_sau_dag_ledger_daily():
    backup = next(j for j in JOBS if "backup_db.sh" in j).split()
    ledger = re.search(
        r'schedule_interval="(\d+) (\d+) ',
        (ROOT / "dags/dag_ledger_daily.py").read_text(),
    )
    assert (int(backup[1]), int(backup[0])) > (
        int(ledger.group(2)),
        int(ledger.group(1)),
    )


def test_iam_chi_doc_ssm_va_chi_ghi_s3():
    doc = json.loads((DEPLOY / "iam-ops-policy.json").read_text())
    actions = {s["Action"] for s in doc["Statement"]}
    assert actions == {"ssm:GetParametersByPath", "s3:PutObject"}
    text = json.dumps(doc)
    assert '"*"' not in text and "s3:GetObject" not in text and "Delete" not in text
    assert f"parameter{ssm_env.SSM_PATH}" in text
    # publisher (2026-12-16): ghi ĐÚNG 1 object của bucket trang, không cả bucket
    puts = [s["Resource"] for s in doc["Statement"] if s["Action"] == "s3:PutObject"]
    assert "arn:aws:s3:::<STATUS_BUCKET>/status.json" in puts
    assert not any(r.endswith("/*") and "STATUS" in r for r in puts)


@pytest.mark.parametrize(
    "name", ["backup_db.sh", "verify_dump.sh", "record_resources.sh", "clean_logs.sh"]
)
def test_script_bash_strict_mode(name):
    text = (DEPLOY / name).read_text()
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert ":-" not in text.replace("${PG_CONTAINER:-crypto_postgres}", "").replace(
        "${AF_CONTAINER:-crypto_airflow}", ""
    )


def test_lenh_kiem_placeholder_bo_dong_chu_thich():
    # EC2 2026-11-21: lệnh kiểm cũ `crontab -l | grep -c __` in 1 dù cài đúng —
    # chính dòng chú thích hướng dẫn chứa "__". Lệnh kiểm phải bỏ dòng '#'.
    raw = (ROOT / "deploy/crontab").read_text()
    assert "crontab -l | grep -v '^#' | grep -c __" in raw
    rendered = raw.replace("__REPO__", "/repo").replace("__OPS__", "/ops")
    assert [
        ln for ln in rendered.splitlines() if not ln.startswith("#") and "__" in ln
    ] == []
