#!/usr/bin/env bash
# deploy/record_resources.sh — ghi MỘT mẫu tài nguyên (host + từng container).
#
# Vì sao: chọn t4g.large (8 GB) hay r7g.large (16 GB) bằng SỐ ĐO của đợt 48 giờ
# (V3.4: nâng nếu RAM trống < 1 GB hoặc CPU credit tụt; MVP_DESIGN §5). Cron
# gọi mỗi 5 phút; tổng hợp bằng `python3 -m deploy.summarize_resources`.
#
# Định dạng "dài" (1 dòng = 1 số đo) → thêm số đo không phá file cũ:
#   ts_utc,entity,metric,value
#   entity = "host" hoặc tên container.
# File theo ngày UTC: $OPS_DIR/resources/YYYY-MM-DD.csv
#
# CPU credit của t4g KHÔNG đọc được từ trong máy (CloudWatch CPUCreditBalance);
# cpu_steal cao là dấu hiệu bị bóp khi hết credit.
set -euo pipefail
. "$(dirname "$0")/_lib.sh"

: "${OPS_DIR:?Thiếu OPS_DIR (thư mục số liệu vận hành, vd /home/ec2-user/crypto-ops)}"
need docker vmstat df awk

dir="$OPS_DIR/resources"
mkdir -p "$dir"
lock_or_die "$dir/.lock"
ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
out="$dir/$(date -u +%F).csv"
[ -s "$out" ] || echo "ts_utc,entity,metric,value" >"$out"

rows=$(mktemp)
trap 'rm -f "$rows"' EXIT

# --- host -------------------------------------------------------------------
awk -v ts="$ts" '
  /^MemTotal:/     {t=$2}
  /^MemAvailable:/ {a=$2}
  /^SwapTotal:/    {st=$2}
  /^SwapFree:/     {sf=$2}
  END {
    printf "%s,host,mem_total_mb,%.0f\n", ts, t/1024
    printf "%s,host,mem_avail_mb,%.0f\n", ts, a/1024
    printf "%s,host,swap_used_mb,%.0f\n", ts, (st-sf)/1024
  }' /proc/meminfo >>"$rows"
awk -v ts="$ts" '{printf "%s,host,load1,%s\n", ts, $1}' /proc/loadavg >>"$rows"
# vmstat 1 2: dòng cuối = 1 giây vừa đo (dòng đầu là trung bình từ lúc boot).
vmstat 1 2 | tail -1 | awk -v ts="$ts" '{
  printf "%s,host,cpu_user,%s\n%s,host,cpu_sys,%s\n%s,host,cpu_idle,%s\n", ts, $13, ts, $14, ts, $15
  printf "%s,host,cpu_iowait,%s\n%s,host,cpu_steal,%s\n", ts, $16, ts, $17
}' >>"$rows"
df -P / | tail -1 | awk -v ts="$ts" '{gsub("%","",$5); printf "%s,host,disk_root_used_pct,%s\n", ts, $5}' >>"$rows"

# --- container ----------------------------------------------------------------
# MemUsage dạng "1.2GiB / 7.6GiB" (đơn vị nhị phân của docker) → MB.
docker stats --no-stream --format '{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}' |
  awk -F'|' -v ts="$ts" '
    function mb(s,   n, u) {
      n = s + 0; u = s; sub(/^[0-9.]+/, "", u)
      if (u == "B") return n / 1048576
      if (u == "KiB" || u == "kB") return n / 1024
      if (u == "MiB" || u == "MB") return n
      if (u == "GiB" || u == "GB") return n * 1024
      if (u == "TiB" || u == "TB") return n * 1048576
      print "đơn vị lạ: " s > "/dev/stderr"; exit 1
    }
    {
      cpu = $2; gsub("%", "", cpu)
      split($3, m, " / ")
      printf "%s,%s,cpu_pct,%s\n", ts, $1, cpu
      printf "%s,%s,mem_mb,%.1f\n", ts, $1, mb(m[1])
    }' >>"$rows"

# Ghi một lần: lượt lỗi giữa chừng không để lại mẫu nửa vời.
cat "$rows" >>"$out"
