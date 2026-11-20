#!/usr/bin/env bash
# deploy/backup_db.sh — sao lưu DB nghiệp vụ hằng ngày (cron 01:10 UTC, sau
# dag_ledger_daily 00:30 → bản sao lưu có hash ngày hôm qua).
#
#   đếm dòng → pg_dump -Fc → THỬ KHÔI PHỤC (verify_dump.sh) → S3 → heartbeat
#
# Chỉ bản đã khôi phục được mới lên S3. IAM role chỉ có s3:PutObject (không đọc,
# không xóa) → máy bị chiếm cũng không xóa được bản cũ; bucket bật versioning
# để ghi đè không mất bản trước (checklist 14).
# Không sao lưu: airflow_db (lịch sử chạy DAG, dựng lại được), Chroma (embed lại
# từ telegram_messages được), file hash ngày (đã ở repo công khai).
#
# Heartbeat (healthchecks.io, check RIÊNG của backup): OK → ping URL; lỗi → URL/fail
# (báo ngay); cron không chạy → healthchecks báo khi quá hạn. Một cơ chế, ba ca.
#
# Dùng: backup_db.sh <file .env>   (.env do deploy/ssm_env.py ghi)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/_lib.sh"

ENV_FILE=${1:?Dùng: backup_db.sh <file .env>}
: "${OPS_DIR:?Thiếu OPS_DIR (thư mục số liệu vận hành)}"
PG_CONTAINER=${PG_CONTAINER:-crypto_postgres} # = container_name của compose prod; test đổi
need docker aws curl python3 sha256sum flock

s3=$(env_get "$ENV_FILE" BACKUP_S3_URI)
s3=${s3%/}
hb=$(env_get "$ENV_FILE" BACKUP_HEARTBEAT_URL)
case $s3 in s3://?*/?*) ;; *) die "BACKUP_S3_URI phải dạng s3://bucket/thư-mục" ;; esac

work="$OPS_DIR/backup"
mkdir -p "$work"
lock_or_die "$work/.lock"

ping_hb() { curl -fsS -m 10 --retry 3 --data-raw "$2" "$hb$1" >/dev/null; }
on_exit() {
  local rc=$?
  if [ "$rc" -ne 0 ]; then
    ping_hb /fail "backup_db thất bại (exit $rc) — xem $OPS_DIR/cron.log" || true
  fi
}
trap on_exit EXIT

stamp=$(date -u +%Y%m%dT%H%M%SZ)
base="$work/db_$stamp"

pg_live "$PG_CONTAINER" "$SQL_COUNTS" >"$base.counts"
triggers=$(pg_live "$PG_CONTAINER" "$SQL_TRIGGERS")
alembic=$(pg_live "$PG_CONTAINER" "$SQL_ALEMBIC")
docker exec "$PG_CONTAINER" sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' >"$base.dump"
# Gán vào biến TRƯỚC (lỗi trong `x=$(...)` dừng script theo set -e; lỗi trong
# $(...) đặt làm đối số thì bị nuốt, đối số rỗng lọt qua).
sha=$(sha256sum "$base.dump" | cut -d' ' -f1)
size=$(stat -c %s "$base.dump")
# Digest index đa kiến trúc (RepoDigests), không phải tag: verify_dump chạy đúng
# bản Postgres này cả trên EC2 arm64 lẫn laptop amd64. Image không có digest → lỗi.
image_id=$(docker inspect -f '{{.Image}}' "$PG_CONTAINER")
image=$(docker image inspect -f '{{index .RepoDigests 0}}' "$image_id")
dump_ver=$(docker exec "$PG_CONTAINER" pg_dump --version)
db=$(docker exec "$PG_CONTAINER" printenv POSTGRES_DB)
PYTHONPATH="$here/.." python3 -m deploy.dump_check manifest "$base.counts" "$triggers" \
  "$alembic" "$sha" "$size" "$image" "$dump_ver" "$db" >"$base.manifest.json"

"$here/verify_dump.sh" "$base.dump" "$base.manifest.json"

key=$(basename "$base")
aws s3 cp --only-show-errors "$base.dump" "$s3/$key.dump"
aws s3 cp --only-show-errors "$base.manifest.json" "$s3/$key.manifest.json"

# Giữ bản mới nhất ở máy (khôi phục nhanh khi DB hỏng mà máy còn), xóa bản cũ hơn.
find "$work" -maxdepth 1 -type f -name 'db_*' ! -name "$key.*" -delete
msg="backup_db: OK $key ($((size / 1024)) KiB, alembic $alembic) → $s3/"
ping_hb "" "$msg"
echo "$msg"
