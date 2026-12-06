#!/usr/bin/env bash
# deploy/cho_khe.sh — chờ KHE KHÔNG CÓ DAG nào chạy rồi mới chạy một lệnh;
# quá hạn chót thì ABORT, không chạy gì.
#
#   deploy/cho_khe.sh <hạn chót HH:MM:SS UTC, hôm nay> -- <lệnh> [tham số…]
#   vd: bash cho_khe.sh 10:19:30 -- git checkout --quiet v1.0-dev-20261208
#
# Vì sao (go-live 1/12): lệnh "kiểm khe rồi làm ngay" chạy trễ ~5 phút vì chờ
# duyệt, ra ngoài khe, phải ABORT. Thao tác gắn với cửa sổ thời gian thì script
# phải TỰ CHỜ khe trên server, không giả định lệnh chạy lúc mình gõ.
#
# Khe (giây trong giờ, UTC; đo DagRun 27–29/11 và 1/12): :00:50–:09:30,
# :10:30–:14:30, :15:20–:19:30, :50:20–:00:00. Cron 9 DAG chỉ theo phút trong
# giờ nên khe lặp lại MỖI giờ. Trong khe còn phải thấy `running: []`.
#
# Đóng khi lỗi: lệnh kiểm `running` lỗi (Airflow chết…) ≠ "running: []" → chờ
# tiếp rồi ABORT ở hạn chót, không bao giờ chạy mù. Khe được kiểm LẠI sau lệnh
# kiểm running (~2 s), để không chạy lệnh ở mép khe.
#
# Tự đứng một mình (không source _lib.sh): ngày deploy chạy được từ
# `git show <tag>:deploy/cho_khe.sh` TRƯỚC khi checkout tag đó.
#
# Thay được cho test (không cần Airflow / đồng hồ thật):
#   CHO_KHE_NOW      lệnh in epoch giây UTC     (mặc định: date -u +%s)
#   CHO_KHE_RUNNING  lệnh in "running: [...]"   (mặc định: hỏi DagRun trong crypto_airflow)
#   CHO_KHE_SLEEP    giây giữa 2 lần thử        (mặc định: 5)
#
# Mã thoát: 2 sai cách dùng; 3 quá hạn chót (không chạy gì); còn lại = mã của lệnh.
set -uo pipefail

usage() {
  echo "Dùng: $0 <HH:MM:SS UTC> -- <lệnh> [tham số…]" >&2
  exit 2
}

[ $# -ge 3 ] && [ "$2" = "--" ] || usage
[[ $1 =~ ^([01][0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])$ ]] || usage
deadline_sod=$((10#${BASH_REMATCH[1]} * 3600 + 10#${BASH_REMATCH[2]} * 60 + 10#${BASH_REMATCH[3]}))
shift 2

SLEEP=${CHO_KHE_SLEEP:-5}

now() {
  if [ -n "${CHO_KHE_NOW:-}" ]; then
    bash -c "$CHO_KHE_NOW"
  else
    date -u +%s
  fi
}

running() {
  if [ -n "${CHO_KHE_RUNNING:-}" ]; then
    bash -c "$CHO_KHE_RUNNING" 2>&1
    return
  fi
  docker exec crypto_airflow python -c "
from airflow.models import DagRun
from airflow.utils.session import create_session
with create_session() as s:
    print('running:', s.query(DagRun.dag_id, DagRun.run_id).filter(DagRun.state == 'running').all())" 2>&1 | grep -v -i warning
}

hms() { printf '%02d:%02d:%02d' $(($1 % 86400 / 3600)) $(($1 % 3600 / 60)) $(($1 % 60)); }

in_slot() {
  local s=$(($1 % 3600))
  { [ $s -ge 50 ] && [ $s -le 570 ]; } ||
    { [ $s -ge 630 ] && [ $s -le 870 ]; } ||
    { [ $s -ge 920 ] && [ $s -le 1170 ]; } ||
    [ $s -ge 3020 ]
}

t=$(now)
deadline=$((t - t % 86400 + deadline_sod))
echo "cho_khe: bắt đầu $(hms "$t") UTC, hạn chót $(hms "$deadline"), lệnh: $*"

while :; do
  t=$(now)
  if [ "$t" -gt "$deadline" ]; then
    echo "ABORT: quá hạn chót $(hms "$deadline") (bây giờ $(hms "$t")), KHÔNG chạy lệnh"
    exit 3
  fi
  if in_slot "$t"; then
    r=$(running)
    t2=$(now)
    if [ "$r" = "running: []" ] && in_slot "$t2" && [ "$t2" -le "$deadline" ]; then
      echo "cho_khe: $r @ $(hms "$t2") UTC → chạy"
      "$@"
      rc=$?
      echo "cho_khe: xong @ $(hms "$(now)") UTC, mã $rc"
      exit $rc
    fi
    echo "cho_khe: trong khe nhưng chưa được ($(hms "$t2")): ${r:0:200}"
  fi
  sleep "$SLEEP"
done
