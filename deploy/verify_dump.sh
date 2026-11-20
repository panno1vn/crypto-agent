#!/usr/bin/env bash
# deploy/verify_dump.sh — THỬ KHÔI PHỤC một bản dump và so với manifest của nó.
#
# Dùng: verify_dump.sh <file.dump> <file.manifest.json>
#   backup_db.sh gọi mỗi đêm TRƯỚC khi đẩy lên S3; Pan chạy được trên laptop với
#   bản tải về từ S3 (cần docker + python3).
#
# Postgres tạm: CÙNG image (digest trong manifest), --network none (không ai kết
# nối vào được), xóa ngay khi xong. Khôi phục --no-owner --no-acl: role prod
# (crypto_app, bot_rw) không có trong server tạm; quyền do service migrate
# (agent.db_roles apply) cấp lại khi khôi phục thật.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/_lib.sh"

dump=${1:?Dùng: verify_dump.sh <file.dump> <file.manifest.json>}
manifest=${2:?Dùng: verify_dump.sh <file.dump> <file.manifest.json>}
need docker python3 sha256sum
[ -s "$dump" ] || die "$dump rỗng hoặc không có"

field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$manifest" "$1"; }
want=$(field sha256)
got=$(sha256sum "$dump" | cut -d' ' -f1)
[ "$got" = "$want" ] || die "sha256 của $dump không khớp manifest (file hỏng hoặc nhầm cặp)"
image=$(field pg_image)

name="crypto_restore_check_$$"
counts=$(mktemp)
trap 'rm -f "$counts"; docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
docker run -d --rm --name "$name" --network none \
  -e POSTGRES_PASSWORD="khong-dung-$$" "$image" >/dev/null

# Chờ qua TCP 127.0.0.1, không qua socket: lúc khởi tạo, entrypoint chạy một
# server TẠM chỉ nghe socket rồi tắt đi bật lại → pg_isready qua socket báo
# "sẵn sàng" quá sớm.
ready=0
for _ in $(seq 90); do
  if docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres; then ready=1; break; fi
  sleep 1
done
[ "$ready" = 1 ] || die "Postgres tạm không lên sau 90 giây"

psql_tmp() {
  docker exec "$name" psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres \
    -d restore_check -tA -F, -c "$1"
}
docker exec "$name" createdb -h 127.0.0.1 -U postgres restore_check
docker exec -i "$name" pg_restore -h 127.0.0.1 -U postgres -d restore_check \
  --no-owner --no-acl --exit-on-error <"$dump"

psql_tmp "$SQL_COUNTS" >"$counts"
triggers=$(psql_tmp "$SQL_TRIGGERS")
alembic=$(psql_tmp "$SQL_ALEMBIC")
PYTHONPATH="$here/.." python3 -m deploy.dump_check compare "$manifest" "$counts" \
  "$triggers" "$alembic"
