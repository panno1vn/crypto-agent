# WEEK5.md — Tổng kết Tuần 5 (N29–35)

> Mọi con số trỏ về 1 MLflow run, 1 file log, hoặc 1 `GHI_CHU_NGAYxx.md` / nhật ký. Ô chưa có nguồn ghi `CHƯA ĐO`.
> Viết 2026-10-26. Tuần 5 theo lịch v3 là 26/10 → 1/11; N29–34 làm sớm (2026-10-06 → 10-25).

## 1. Mục tiêu vs thực tế

| Mốc | Kế hoạch | Thực tế |
|---|---|---|
| N29–30 Risk Manager | SL/TP Long/Short × 3 mức rủi ro, NaN ATR | Xong (commit `b3d9726`), sizing theo % rủi ro, chặn ở balance |
| N31 Signal Aggregator | Gộp TA + sentiment + news | Xong (`d55ef62`); sentiment và news cùng nguồn (nợ #11) |
| N32 Ablation | Trọng số có cơ sở | Đã chạy 3 lần; **lần 3 (2026-10-26, dữ liệu sạch + hết look-ahead) làm mất cơ sở của trọng số hiện tại** — mục 3.1 |
| N33 Ollama | RAM/VRAM/latency, kiến trúc | Xong; Pan chốt `qwen2.5:3b` local/dự phòng, prod Bedrock, advisory = DAG mỗi giờ |
| N34 AgentOutput + RAGAS | 20/20 hợp lệ, RAGAS judge local | Xong; guardrail bằng code |
| N35 Review | E2E, RAGAS > 0.70, WEEK5 | E2E xong; faithfulness đạt, relevancy không; chấm mù v2 chờ Pan |

Lệch lớn nhất: tuần này phát hiện **dữ liệu giá gốc bị hỏng và backtest nhìn thấy tương lai** (mục 3.1). Mọi số backtest trước 2026-10-26 bị thổi phồng; trọng số aggregator phải quyết lại.

## 2. Số liệu

| Hạng mục | Số đo | Nguồn | Trạng thái |
|---|---|---|---|
| Unit + integration test | 465 passed (436 unit + 29 integration) | pytest phiên 2026-10-26 | ✅ |
| Risk Manager | 20 test: Long/Short × 3 mức (parametrize), ATR 0/âm/NaN/inf/None, không S/R, balance 0 | `tests/unit/test_risk_manager.py` | ✅ |
| Ollama latency (prompt advisory thật 1398 token, 1 lạnh + 5 nóng) | 3b GPU p50 1,5 s; 7b GPU 5,5 s; 3b CPU 4 luồng 25,0 s; 7b CPU 71,2 s | MLflow `Crypto_Agent_LLM_Day33`: `e18d1c26…`, `626ff766…`, `a3f4cb10…`, `0ccd94f4…` | ✅ < 30 s trừ 7b CPU |
| RAM model PyTorch cùng process | embedder + reranker + PhoBERT + FinBERT: RSS 2.374 MB | `af06237c…`, `GHI_CHU_NGAY33.md` §2 | ✅ không OOM; XLM-R chưa đo |
| AgentOutput Pydantic | 20/20 hợp lệ (3b) | MLflow `19330283…` | ✅ |
| Chấm mù N33 (Pan, ngữ cảnh v1) | 3b 20/20 qua cổng, TB 9,70; 7b 19/20, 9,20 | `quality_qwen2.5:3b` `fe3bdc01…`, `:7b` `4c33d7c5…` | ⚠️ thẻ chấm thiếu `should_trade` → chấm sát: 3b 15/20, 7b 16/20 (KHÔNG đạt 18/20). Số chính thức vẫn là điểm Pan |
| Vi phạm guardrail lần sinh đầu, A/B ngữ cảnh | 3b v1 7/20 → v2 0/20; 7b 2/20 → 0/20 | `logs/n35/context_ab.json`, tính lại bằng guardrail hiện tại 2026-10-26 | ✅ (chỉ lỗi thuộc mẫu guardrail) |
| RAGAS Faithfulness (judge qwen2.5:7b, 3b, n=20) | v1 0,647 (19/20) → **v2 0,756** | MLflow `ragas_n35_context_v1` `8f7eb08d…`, `_v2` `65b23830…` | ✅ > 0,70 |
| RAGAS Answer Relevancy | cosine thuần v2 0,520; noncommittal 18/20 | cùng run | ❌ < 0,70 — xem 3.4 |
| Judge vs Pan (N33, 40 câu) | faithfulness TB khi Pan cho tiêu chí 1 = 1: 0,750, = 2: 0,792; 3b 0,724 / 7b 0,853 | MLflow `ragas_n33_vs_pan` `8ad41190…` | ⚠️ khớp thứ hạng model, không đủ tin từng câu |
| Context Recall | N/A — thiếu ground truth (25 câu hỏi + nhãn tay của Pan chưa có) | — | ⬜ |
| Rerank on/off ở tầng sinh | CHƯA ĐO | — | ⬜ |
| E2E 5 coin (3b, live 2026-10-26 10:15 UTC) | 5/5 `expl=ok`, khởi động 19,4 s, 5 coin 12,1 s | `logs/n35/e2e_20261026T1715.json` | ✅ |
| Ablation N32 (lần 3, dữ liệu sạch) | xem 3.1 | MLflow `Crypto_Agent_Ablation_Day32` | ⚠️ |

## 3. Phát hiện quan trọng

### 3.1 Dữ liệu OHLCV hỏng + look-ahead trong backtest → số N32 cũ bị thổi phồng
Nhật ký: `docs/nhat-ky/2026-10-26_bug_ohlcv-ghi-nen-chua-dong-roi-dong-bang-as-of-nhin-thay-nen.md`.
- Sync ghi nến đang chạy rồi `ON CONFLICT DO NOTHING` đóng băng: **1.218 nến lệch Binance** (mỗi coin 90/4646 nến 1h, 22/194 nến 1d). Đã sửa code + sửa dữ liệu; `reconcile_ohlcv.py check` → lệch 0.
- `as_of` lọc `open_time <= as_of` → backtest thấy nến 1d của chính ngày đó (đóng muộn tới 23 h) và nến 4h đang chạy; 2 khung này chiếm 70% phiếu confluence. Đã sửa: chỉ nến đã đóng.

Ablation chạy lại, cùng tham số các run đã dùng để chốt trọng số (env 0.70/0.15/0.15, recompute 4, calib 0.5, q 0.75/0.25, SL 2 %, TP 4 %, phí 0,1 %, 2 chiều):

| Cửa sổ | Lần | TA / +sent / +news (mean return %) | sent − TA theo coin (BTC, ETH, SOL, BNB, XRP) | Buy & hold đoạn đánh giá |
|---|---|---|---|---|
| 06-06 → 08-16 | cũ (`af8e1ad4…`, `0087dba3…`, `718150c6…`) | −1,387 / −0,903 / −2,080 | +1,21 +1,12 −0,74 0 +0,84 (tốt 3/kém 1) | |
| | **mới** (`ca7995c8…`, `418b44bb…`, `0f7bfd1c…`) | **−7,676 / −7,598 / −8,723** | +0,57 +0,21 0 0 −0,39 (tốt 2/kém 1/hòa 2) | −1,055 |
| 06-06 → 10-07 | cũ (`4c118ac3…`, `a41e3bc4…`, `5f44526d…`) | 21,548 / 23,950 / 24,022 | +5,08 +4,76 +0,72 0 +1,46 (tốt 4) | |
| | **mới** (`6b890905…`, `db7dc4dd…`, `ffe3390f…`) | **9,297 / 9,091 / 11,131** | −2,12 +1,82 +0,30 +0,94 −1,96 (tốt 3/kém 2) | +42,789 |

Đọc (có dấu hiệu, n nhỏ, chưa kiểm định):
- TA-only giảm 6,3 điểm % (cửa sổ ngắn) và 12,3 điểm % (cửa sổ dài) khi bỏ dữ liệu hỏng + look-ahead. Tách bằng chẩn đoán (ngữ nghĩa `as_of` cũ trên dữ liệu ĐÃ SỬA, không log MLflow; cùng script chạy không vá khớp từng coin với run mới): 06-06→08-16: hỏng + look-ahead −1,39 → sạch + look-ahead −0,01 → sạch −7,68; 06-06→10-07: 21,55 → 28,16 → 9,30. **Look-ahead thổi phồng +7,7 và +18,9 điểm %**; dữ liệu hỏng lại kéo xuống (−1,4 và −6,6 điểm). Gần như toàn bộ "lợi nhuận" backtest cũ đến từ việc nhìn thấy nến 1d/4h tương lai.
- **Cơ sở của trọng số 0.85/0.15/0 không còn**: lý do Pan nâng sentiment (2026-10-25) là "sentiment ≥ TA ở cả 2 cửa sổ"; số mới: chênh trung bình +0,08 và −0,21 điểm, dấu lẫn lộn → không phân biệt được với 0.
- Chiến lược thua buy & hold ở cả 2 cửa sổ (−7,7 vs −1,1; 9,3 vs 42,8). Đúng tinh thần "kết quả nào cũng chấp nhận, miễn trung thực" — nhưng là thông tin Pan cần trước khi chạy cho người dùng thật.

### 3.2 Thẻ chấm mù thiếu đáp án `should_trade` (lỗi thiết kế của Claude)
E2E 2026-10-25 lộ 3b nói "không có tín hiệu giao dịch" ở 4/4 coin có lệnh; cùng lỗi ở 5/20 câu 3b Pan đã chấm qua vì thẻ không ghi đáp án. Đã sửa thẻ; ngữ cảnh v2 (dòng "Kết luận của hệ thống") + luật nhất quán trong guardrail. Chấm lại: `logs/n35/cham_mu_v2.html` (chờ Pan).

### 3.3 Replay không tái lập
Chạy lại E2E cùng `as_of` ra tín hiệu khác — chính là cách 3.1 lộ ra. Sau sửa, replay mốc 2026-10-25 14:57: BTC short 0.85 có lệnh → 0.36 không lệnh; BNB 0.72 có lệnh → 0.32 không.

### 3.4 Answer Relevancy không đo đúng thứ cần đo
RAGAS Answer Relevancy gốc = cosine(câu hỏi, câu hỏi sinh ngược từ trả lời) × (không dè dặt). Guardrail BẮT câu trả lời dè dặt ("đây không phải lời khuyên…", nêu thiếu dữ liệu) → noncommittal 18/20 → điểm gốc ≈ 0; Ollama chỉ trả 1 generation thay vì 3. Cosine thuần 0,52 với một câu hỏi cố định ("Giải thích tín hiệu…") đo độ giống bề mặt, không đo giải thích có đúng trọng tâm. Đề xuất: không dùng relevancy làm cổng; tiêu chí 2 của chấm mù (đúng hướng / đúng `should_trade`) + luật nhất quán của guardrail là thước đo trực tiếp hơn (Pan quyết, D7).

### 3.5 Sentiment có dự báo giá không (nợ #17, đo 2026-10-26)
5 coin × độ trễ 0 / 4 giờ / 24 giờ (khung 4 h, Pearson + Spearman + tỉ lệ cùng dấu): **không phép thử nào có ý nghĩa sau hiệu chỉnh Bonferroni** (15 phép thử, α = 0,0033); mọi |r| < 0,1; tỉ lệ cùng dấu 0,45-0,53. Với BTC (n = 971) phép đo đủ mạnh để thấy |r| ≥ 0,12 (80 % power) → nếu có hiệu ứng thì rất nhỏ, kể cả tính tới nhiễu của PhoBERT (F1 0,64). Giới hạn: coin ít tin (BNB n = 155) chỉ thấy được |r| ≥ 0,31. MLflow `Crypto_Agent_Signal_Validation_No17`: `08eaabdd…` (lag 0), `e8eed802…` (lag 1), `800d8a09…` (lag 6). Đọc: sentiment Telegram là lớp ngữ cảnh/giải thích, không phải nguồn dự báo giá.

## 4. Milestone Tuần 5 — trạng thái thật

- [x] Risk Manager: SL/TP đúng Long/Short × 3 mức, xử lý NaN ATR (20 test)
- [x] Signal Aggregator: trọng số **có đo**, nhưng số đo không phân biệt 0.85/0.15/0 với TA-only — Pan giữ 0.85/0.15/0 (2026-10-26), lý do ghi đúng như vậy trong `agent/config.py`
- [x] N32 trả lời rõ (bản sạch): TA+sentiment ≈ TA; +news lẫn lộn; tất cả thua buy & hold
- [x] Ollama < 30 s/query (3b mọi cấu hình, 7b GPU), không OOM cùng embedder + reranker
- [x] RAGAS: Faithfulness 0,756 > 0,70 ✅. Answer Relevancy (0,52) bỏ khỏi cổng theo D7 (Pan 2026-10-26, lý do 3.4), vẫn báo cáo
- [x] Kiến trúc process chốt (nợ #3, Pan duyệt 2026-10-25)
- [x] Pydantic AgentOutput 20/20; E2E confluence → aggregator → risk → LLM → JSON
- [ ] Chấm mù v2 (con số chất lượng chính thức N35) — Pan

## 5. Quyết định của Pan (chốt 2026-10-26)
1. **Trọng số aggregator — GIỮ 0.85/0.15/0.** Các phương án đã cân nhắc: (a) giữ 0.85/0.15/0 — không hại đo được, giữ lớp sentiment trong sản phẩm, đo tiếp bằng `signal_log` forward; (b) TA-only 1.0/0/0 — không thêm thành phần khi không có bằng chứng; (c) 0.95/0.05/0 như N32 gốc. Đề xuất của Claude: (a), nhưng sửa lý do trong `agent/config.py` thành "không phân biệt được với TA-only", vì cả (a) lẫn (b) đều không có bằng chứng thắng.
2. **D7 — bỏ Answer Relevancy khỏi cổng.** Cổng chất lượng = Faithfulness ≥ 0,70 + chấm mù tiêu chí 2 (đúng hướng / `should_trade`) + luật nhất quán của guardrail; Relevancy vẫn báo cáo kèm giải thích (3.4).
3. **Chấm mù v2: chấm sau, viết MVP trước.** `logs/n35/cham_mu_v2.html` → `logs/n35/diem_cham_v2.json`.
4. **Giữ lịch go-live 1/12.** Câu hỏi: vẫn go-live closed beta với chiến lược này (kết quả âm vẫn là bằng chứng vận hành trung thực), hay dành thời gian tuần 6 cho chiến lược trước? Đề xuất: giữ lịch — mục tiêu v3 là bằng chứng vận hành, và đổi chiến lược bây giờ không có dữ liệu sạch để chọn tốt hơn.

## 6. Chuyển sang tuần 6
- Thiết kế MVP (`docs/MVP_DESIGN.md`): `dag_advisory`, `signal_log` append-only, evaluator, bot — đưa `reconcile_ohlcv.py check` (cửa sổ gần) vào preflight/evaluator.
- Rerank on/off ở tầng sinh; Context Recall (cần 25 câu + nhãn tay của Pan).
- Nợ #18 (`POSTGRES_*` default im lặng ở 3 DAG + `ohlcv_pipeline.py`).
- Cập nhật `docs/context/05` (lớp look-ahead), `07` (chỉ ghi nến đã đóng).

## 7. Commit
Xem `git log` 2026-10-26.
