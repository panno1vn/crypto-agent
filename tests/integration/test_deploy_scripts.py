"""
tests/integration/test_deploy_scripts.py

Script vận hành (deploy/*.sh) chạy THẬT với Docker local:
- backup_db.sh trên Postgres tạm (image GHIM DIGEST của docker-compose.prod.yml): đếm →
  pg_dump → thử khôi phục → "S3" → heartbeat; lỗi thì ping /fail;
- verify_dump.sh bắt bản dump thiếu dòng / sai sha256;
- record_resources.sh + summarize_resources (test tự bật 1 container để đo);
- clean_logs.sh trong container từ image Airflow thật (GNU find, uid 50000) —
  cần image build ở local → marker `local_image`, CI bỏ qua TƯỜNG MINH.
2026-11-23 (CI): trước đây fixture lấy image từ container `crypto_postgres` và
test tài nguyên cần stack dev ĐANG CHẠY → xanh ở laptop, đỏ trên runner CI.
`aws` và `curl` là stub ghi lại lệnh (biên network/credential — luật repo).
"""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
DEPLOY = ROOT / "deploy"
AIRFLOW_IMAGE = "crypto-agent-airflow:latest"


def _prod_pg_image() -> str:
    """Image Postgres của prod (ghim digest index đa kiến trúc → pull được trên amd64)."""
    compose = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())
    image = compose["services"]["postgres"]["image"]
    assert "@sha256:" in image, f"image Postgres prod phải ghim digest: {image}"
    return image


FAKE_AWS = """#!/usr/bin/env bash
echo "$*" >>"$FAKE_S3/calls.log"
[ "$1 $2" = "s3 cp" ] || { echo "fake aws: không hỗ trợ $*" >&2; exit 2; }
shift 2; args=()
for a in "$@"; do case $a in --*) ;; *) args+=("$a") ;; esac; done
dst=${args[1]#s3://}
mkdir -p "$FAKE_S3/$(dirname "$dst")"; cp "${args[0]}" "$FAKE_S3/$dst"
"""
FAKE_CURL = """#!/usr/bin/env bash
echo "$*" >>"$FAKE_CURL_LOG"
"""


def _sh(*cmd, check=True, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, check=check, **kw)


@pytest.fixture
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("aws", FAKE_AWS), ("curl", FAKE_CURL)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "s3").mkdir()
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "BACKUP_S3_URI='s3://bk-test/crypto-agent'\n"
        "BACKUP_HEARTBEAT_URL='https://hc.invalid/uuid-test'\n"
    )
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_S3": str(tmp_path / "s3"),
        "FAKE_CURL_LOG": str(tmp_path / "curl.log"),
        "OPS_DIR": str(tmp_path / "ops"),
        "ENV_FILE": str(dotenv),
    }


SCHEMA = """
CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY);
INSERT INTO alembic_version VALUES ('rev_test');
CREATE TABLE signal_log (id bigserial PRIMARY KEY, v text);
CREATE FUNCTION forbid() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'append-only'; END $$;
CREATE TRIGGER signal_log_no_update_delete BEFORE UPDATE OR DELETE ON signal_log
  FOR EACH ROW EXECUTE FUNCTION forbid();
CREATE TRIGGER signal_log_no_truncate BEFORE TRUNCATE ON signal_log
  FOR EACH STATEMENT EXECUTE FUNCTION forbid();
INSERT INTO signal_log (v) SELECT 'x' || g FROM generate_series(1, 240) g;
CREATE TABLE ohlcv (id bigserial PRIMARY KEY, close numeric);
INSERT INTO ohlcv (close) SELECT g FROM generate_series(1, 1000) g;
"""


@pytest.fixture
def pg():
    image = _prod_pg_image()
    name = f"crypto_bktest_pg_{os.getpid()}"
    _sh("docker", "rm", "-f", name, check=False)
    _sh(
        "docker", "run", "-d", "--rm", "--name", name, "--network", "none",
        "-e", "POSTGRES_USER=bk_super", "-e", "POSTGRES_PASSWORD=khong-dung",
        "-e", "POSTGRES_DB=bk_db", image,
    )  # fmt: skip
    try:
        for _ in range(90):
            if _sh("docker", "exec", name, "pg_isready", "-q", "-h", "127.0.0.1",
                   "-U", "bk_super", check=False).returncode == 0:  # fmt: skip
                break
            time.sleep(1)
        else:
            pytest.fail("Postgres tạm không lên")
        _sh("docker", "exec", "-i", name, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
            "-U", "bk_super", "-d", "bk_db", input=SCHEMA)  # fmt: skip
        yield name
    finally:
        _sh("docker", "rm", "-f", name, check=False)


def _backup(env, pg):
    return _sh(
        str(DEPLOY / "backup_db.sh"), env["ENV_FILE"], check=False,
        env={**env, "PG_CONTAINER": pg},
    )  # fmt: skip


def _s3_files(env, suffix):
    return sorted((Path(env["FAKE_S3"]) / "bk-test/crypto-agent").glob(f"*{suffix}"))


def test_backup_thu_khoi_phuc_roi_day_s3_va_ping(env, pg):
    r = _backup(env, pg)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (
        "dump_check: khôi phục OK (3 bảng, 1241 dòng, 2 trigger, alembic rev_test)"
        in r.stdout
    )
    dumps, manifests = _s3_files(env, ".dump"), _s3_files(env, ".manifest.json")
    assert len(dumps) == len(manifests) == 1
    m = json.loads(manifests[0].read_text())
    assert m["counts"] == {"alembic_version": 1, "ohlcv": 1000, "signal_log": 240}
    assert m["db"] == "bk_db" and m["triggers"] == 2 and "@sha256:" in m["pg_image"]
    calls = Path(env["FAKE_CURL_LOG"]).read_text()
    assert "https://hc.invalid/uuid-test" in calls and "/fail" not in calls

    time.sleep(1)  # tên file theo giây
    assert _backup(env, pg).returncode == 0
    assert len(_s3_files(env, ".dump")) == 2
    local = sorted(p.name for p in (Path(env["OPS_DIR"]) / "backup").glob("db_*"))
    assert len(local) == 3  # chỉ bản mới nhất: .counts, .dump, .manifest.json

    # Bản trên "S3" khôi phục được độc lập (cách Pan kiểm từ laptop).
    dump, manifest = _s3_files(env, ".dump")[0], _s3_files(env, ".manifest.json")[0]
    r = _sh(str(DEPLOY / "verify_dump.sh"), str(dump), str(manifest), check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_verify_bat_dump_thieu_dong_va_sai_sha(env, pg, tmp_path):
    assert _backup(env, pg).returncode == 0
    dump, manifest = _s3_files(env, ".dump")[0], _s3_files(env, ".manifest.json")[0]
    m = json.loads(manifest.read_text())

    m["counts"]["signal_log"] += 1  # manifest nói có nhiều dòng hơn bản dump
    bad = tmp_path / "thieu.json"
    bad.write_text(json.dumps(m))
    r = _sh(str(DEPLOY / "verify_dump.sh"), str(dump), str(bad), check=False)
    assert r.returncode == 1
    assert "signal_log: khôi phục 240 dòng < 241 lúc đếm (mất dữ liệu)" in r.stdout

    m["sha256"] = "0" * 64
    bad.write_text(json.dumps(m))
    r = _sh(str(DEPLOY / "verify_dump.sh"), str(dump), str(bad), check=False)
    assert r.returncode == 1 and "sha256" in r.stderr


def test_backup_loi_thi_ping_fail_va_khong_day_s3(env):
    r = _backup(env, "crypto_khong_ton_tai")
    assert r.returncode != 0
    assert "/fail" in Path(env["FAKE_CURL_LOG"]).read_text()
    assert _s3_files(env, ".dump") == []


def test_ghi_tai_nguyen_roi_tong_hop(env):
    # Tự bật 1 container để có dòng số liệu container — không dựa stack dev.
    name = f"crypto_restest_{os.getpid()}"
    _sh("docker", "rm", "-f", name, check=False)
    _sh("docker", "run", "-d", "--rm", "--name", name, "--network", "none",
        "--entrypoint", "sleep", _prod_pg_image(), "120")  # fmt: skip
    try:
        r = _sh(str(DEPLOY / "record_resources.sh"), check=False, env=env)
    finally:
        _sh("docker", "rm", "-f", name, check=False)
    assert r.returncode == 0, r.stderr
    csvs = list((Path(env["OPS_DIR"]) / "resources").glob("*.csv"))
    rows = csvs[0].read_text().splitlines()
    assert rows[0] == "ts_utc,entity,metric,value"
    assert any(",host,mem_avail_mb," in x for x in rows)
    assert any(f",{name},mem_mb," in x for x in rows)
    r = _sh("python3", "-m", "deploy.summarize_resources", str(csvs[0]), cwd=ROOT)
    assert "KẾT LUẬN RAM:" in r.stdout


@pytest.mark.local_image
def test_clean_logs_xoa_file_cu_giu_file_moi(env):
    name = f"crypto_logtest_{os.getpid()}"
    _sh("docker", "rm", "-f", name, check=False)
    _sh("docker", "run", "-d", "--rm", "--name", name, "--entrypoint", "sleep",
        AIRFLOW_IMAGE, "300")  # fmt: skip
    try:
        _sh("docker", "exec", name, "bash", "-c", """
            set -e; cd /opt/airflow/logs
            mkdir -p 'dag_id=a/run_id=cu' 'dag_id=a/run_id=moi' rong_cu
            echo x > 'dag_id=a/run_id=cu/1.log'; touch -d '20 days ago' 'dag_id=a/run_id=cu/1.log'
            echo y > 'dag_id=a/run_id=moi/1.log'
            echo z > pipeline.log
            touch -d '2 hours ago' rong_cu
        """)  # fmt: skip
        r = _sh(
            str(DEPLOY / "clean_logs.sh"),
            check=False,
            env={**env, "AF_CONTAINER": name},
        )
        assert r.returncode == 0, r.stderr
        assert "xóa 1 file > 14 ngày" in r.stdout
        left = _sh(
            "docker", "exec", name, "find", "/opt/airflow/logs", "-mindepth", "1"
        ).stdout
        assert "run_id=cu/1.log" not in left and "rong_cu" not in left
        # thư mục vừa bị xóa file có mtime = bây giờ → -mmin +60 giữ lại, lượt
        # ngày mai mới xóa (tránh đua với Airflow vừa tạo thư mục cho task)
        assert "run_id=cu\n" in left
        assert "run_id=moi/1.log" in left and "pipeline.log" in left
    finally:
        _sh("docker", "rm", "-f", name, check=False)
