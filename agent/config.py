"""
agent/config.py

Ngày 31 — Cấu hình tầng agent (Signal Aggregator).

Trọng số mặc định — CHỐT Ở N32 (2026-10-08) bằng backtest ablation, MLflow
experiment `Crypto_Agent_Ablation_Day32`, cửa sổ cố định 2026-06-06 →
2026-08-16, 5 coin, 2 chiều, phí 0.1%, 80 lệnh tổng (chi tiết:
docs/GHI_CHU_NGAY32.md):
  run 2271ec40… ta_only            mean_total_return -1.645%
  run 1f4104be… TA .85/sent .15    mean_total_return -2.160%
  run 57de1968… TA .70/.15/.15     mean_total_return -3.381%
  (run gốc 10-08 mất vì MLflow chạy trên tmpfs; 3 run trên tái tạo
  2026-10-09 từ cache CSV, khớp từng dòng.)
- Kiểm lại 2026-10-09, cửa sổ 06-06 → 10-07 (cùng trọng số): news vẫn kém;
  sentiment đổi dấu (+1.0 điểm %), chưa đủ để tăng. Run d9104f21…,
  67776105…, 11f94676…
- (10-08) Sentiment không cải thiện ở mọi quantile/trọng số đã thử → hạ về
  0.05. SAU ĐÓ phát hiện (nợ #16) coins_mentioned sai: BTC sót 40% tin,
  ETH/SOL ~1/3 tag gắn nhầm → sentiment theo coin bị nhiễu.
- **2026-10-25, sau re-tag (nợ #16): NÂNG sentiment lên 0.15 (TA 0.85).**
  Đúng cấu hình nhánh ta_sentiment đã đo. Sentiment ≥ TA ở cả 2 cửa sổ có
  đoạn đánh giá gần độc lập: 06-06→08-16 tốt 3/kém 1 coin (mean -1.387 →
  -0.903, run af8e1ad4… / 0087dba3…), 06-06→10-07 tốt 4/kém 0 (21.548 →
  23.950, run 4c118ac3… / a41e3bc4…). Có dấu hiệu, chưa kiểm định thống
  kê; mỗi coin chênh vài lệnh. Đo lại bằng walk-forward N67-68.
- **2026-10-26: MỌI số ở trên đo trên dữ liệu hỏng + look-ahead** (nến dở bị
  đóng băng; backtest thấy nến 1d/4h chưa đóng — docs/WEEK5.md mục 3.1). Đo
  lại cùng tham số trên dữ liệu sạch: 06-06→08-16 TA −7.676 / +sent −7.598
  (run ca7995c8… / 418b44bb…), 06-06→10-07 9.297 / 9.091 (6b890905… /
  db7dc4dd…); sent − TA theo coin dấu lẫn lộn → KHÔNG phân biệt được với
  TA-only. Cơ sở "sentiment ≥ TA" ở trên không còn. Pan GIỮ 0.85/0.15/0
  (2026-10-26): không hại đo được, giữ lớp sentiment trong sản phẩm, đo tiếp
  bằng signal_log forward. Cả chiến lược thua buy & hold ở 2 cửa sổ.
- News = 0.0: kém hơn TA-only ở 14/15 cặp (quantile, coin) và trùng nguồn
  với sentiment (nợ #11). Sau re-tag: news − sentiment kém 4/5 coin
  (06-06→08-16), lẫn lộn 3/2 (06-06→10-07) → giữ 0. Có dấu hiệu. Dữ liệu
  sạch 2026-10-26: kém 3/5 (08-16), tốt 4/5 (10-07) — vẫn lẫn lộn, giữ 0.
- Ngưỡng should_trade 0.65 lấy từ safety check tuần 7 của roadmap, CHƯA đo.

Đọc từ env để N32 đổi được mà không sửa code. Giá trị sai (không phải số,
âm, tổng trọng số != 1) raise ngay lúc load_signal_weights(), không âm thầm
chuẩn hóa lại.
"""

import os

from dotenv import load_dotenv

load_dotenv()

SIGNAL_WEIGHT_TECHNICAL: float = float(os.getenv("SIGNAL_WEIGHT_TECHNICAL", "0.85"))
SIGNAL_WEIGHT_SENTIMENT: float = float(os.getenv("SIGNAL_WEIGHT_SENTIMENT", "0.15"))
SIGNAL_WEIGHT_NEWS: float = float(os.getenv("SIGNAL_WEIGHT_NEWS", "0.00"))

SIGNAL_MIN_CONFIDENCE_TO_TRADE: float = float(
    os.getenv("SIGNAL_MIN_CONFIDENCE_TO_TRADE", "0.65")
)
