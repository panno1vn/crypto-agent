# deploy/_lib.sh — hàm dùng chung cho script vận hành trên host (source, không chạy).
# shellcheck shell=bash

die() {
  echo "LỖI  $*" >&2
  exit 1
}

need() {
  local c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || die "thiếu lệnh '$c' trên host"
  done
}

# Đọc MỘT biến từ .env do deploy/ssm_env.py ghi (dạng KEY='value').
# Không `source` cả file: script chỉ cầm đúng secret nó cần.
env_get() {
  local file=$1 key=$2 line
  [ -r "$file" ] || die "không đọc được $file"
  line=$(grep -m1 "^${key}=" "$file") || die "$file thiếu $key"
  line=${line#"${key}="}
  line=${line#\'}
  line=${line%\'}
  [ -n "$line" ] || die "$file: $key rỗng"
  printf '%s' "$line"
}

# Một lượt tại một thời điểm (cron chồng lượt khi lượt trước chậm).
lock_or_die() {
  local lockfile=$1
  exec 9>"$lockfile"
  flock -n 9 || die "lượt khác đang chạy ($lockfile)"
}

# --- Postgres (backup_db.sh, verify_dump.sh) -----------------------------------
# Đếm CHÍNH XÁC mọi bảng schema public (n_live_tup chỉ là ước lượng).
SQL_COUNTS="SELECT table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM public.%I', table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"
SQL_TRIGGERS="SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE NOT t.tgisinternal AND n.nspname = 'public'"
SQL_ALEMBIC="SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version"

# psql trong container stack (user/DB lấy từ env CỦA container, qua socket — pg_hba
# `local all all trust` của image chính thức → host không cầm mật khẩu DB).
pg_live() {
  docker exec -e Q="$2" "$1" sh -c \
    'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -F, -c "$Q"'
}
