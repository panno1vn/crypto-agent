#!/usr/bin/env bash
# deploy/clean_logs.sh — xóa log task Airflow cũ hơn KEEP_DAYS ngày (cron hằng ngày).
#
# Vì sao chạy TRONG container: file log thuộc uid 50000 (user airflow), thư mục
# 775 thuộc 50000:0 → user trên host (uid 1000) không xóa được.
# Đo 2026-11-20 (local): 171 file / 19,2 MB log task trong 24 giờ chưa đủ lịch;
# đủ lịch ước ~50 MB/ngày → 90 ngày ~4,5 GB nếu không dọn, ~0,7 GB nếu giữ 14 ngày.
# pipeline.log và dag_processor_manager.log chỉ lớn dần (~1 MB/ngày) → -mtime
# không bao giờ chạm; 90 ngày ~90 MB, chấp nhận (record_resources theo dõi đĩa).
set -euo pipefail
. "$(dirname "$0")/_lib.sh"

AF_CONTAINER=${AF_CONTAINER:-crypto_airflow} # = container_name của compose prod; test đổi
KEEP_DAYS=14
need docker

# Thư mục rỗng chỉ xóa khi đã rỗng > 60 phút: tránh xóa thư mục Airflow vừa tạo
# cho task đang chạy mà chưa kịp ghi file.
docker exec -e KEEP_DAYS="$KEEP_DAYS" "$AF_CONTAINER" bash -c '
  set -euo pipefail
  cd /opt/airflow/logs
  n=$(find . -type f -mtime +"$KEEP_DAYS" -print -delete | wc -l)
  find . -mindepth 1 -type d -empty -mmin +60 -delete
  echo "clean_logs: xóa $n file > $KEEP_DAYS ngày; còn $(du -sh . | cut -f1)"
'
