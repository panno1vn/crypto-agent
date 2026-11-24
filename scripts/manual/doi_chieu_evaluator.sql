-- scripts/manual/doi_chieu_evaluator.sql
-- Cách chạy (CHỈ ĐỌC, trên EC2 hoặc local):
--   docker exec -i crypto_postgres sh -c 'PGOPTIONS="-c default_transaction_read_only=on" \
--     psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -x' < scripts/manual/doi_chieu_evaluator.sql
-- Đúng: mọi cột lech_* và thieu_nen = 0. Kiểm 2026-11-24: server 35/35, local 230/230;
-- đột biến phí 0,002→0,004 và cửa sổ 72h→48h đều bị bắt (nhật ký 2026-11-24 mốc 6d).
-- Cập nhật khi đổi FEE / HORIZON / quy tắc chấm trong agent/evaluator.py (tăng EVALUATOR_VERSION).
--
-- Đối chiếu ĐỘC LẬP signal_outcomes (e2) bằng SQL thuần — không dùng agent/evaluator.py.
-- Quy tắc viết lại từ đặc tả (docstring evaluator + MVP_DESIGN §3.4):
--   lệnh vào ở entry lúc as_of; xét nến 15m mở trong [as_of, as_of + 72h);
--   nến đầu tiên chạm SL hoặc TP quyết định; chạm cả hai trong 1 nến → ambiguous_sl (tính SL);
--   không chạm → expired ở close nến 15m cuối; phí 0.1 %/chiều (trừ 2 lần);
--   fwd_return_h = close nến 1h mở lúc as_of + h − 1 so với inputs.close.
WITH sig AS (
  SELECT s.id, s.coin, s.as_of, s.direction, s.should_trade,
         s.entry_price::float8 AS entry, s.stop_loss::float8 AS sl,
         s.take_profit::float8 AS tp, (s.inputs->>'close')::float8 AS close0
  FROM signal_log s
  JOIN signal_outcomes o ON o.signal_id = s.id AND o.evaluator_version = 'e2'
),
c15 AS (
  SELECT sig.id, c.open_time, c.high::float8 AS h, c.low::float8 AS l, c.close::float8 AS cl,
         row_number() OVER (PARTITION BY sig.id ORDER BY c.open_time) AS i,
         count(*) OVER (PARTITION BY sig.id) AS n
  FROM sig
  JOIN ohlcv c ON c.coin = sig.coin AND c.timeframe = '15m'
   AND c.open_time >= sig.as_of AND c.open_time < sig.as_of + interval '72 hours'
  WHERE sig.should_trade
),
cham AS (
  SELECT c15.*,
         CASE WHEN sig.direction = 'long' THEN c15.l <= sig.sl ELSE c15.h >= sig.sl END AS hsl,
         CASE WHEN sig.direction = 'long' THEN c15.h >= sig.tp ELSE c15.l <= sig.tp END AS htp
  FROM c15 JOIN sig USING (id)
),
hit AS (
  SELECT DISTINCT ON (id) id, i, open_time, cl, hsl, htp
  FROM cham WHERE hsl OR htp ORDER BY id, i
),
cuoi AS (SELECT DISTINCT ON (id) id, i, open_time, cl, n FROM c15 ORDER BY id, i DESC),
tinh AS (
  SELECT sig.id, sig.coin, sig.as_of, sig.direction, sig.should_trade, cuoi.n AS n15,
    CASE WHEN NOT sig.should_trade THEN 'no_trade'
         WHEN hit.id IS NULL THEN 'expired'
         WHEN hit.hsl AND hit.htp THEN 'ambiguous_sl'
         WHEN hit.hsl THEN 'sl' ELSE 'tp' END AS outcome,
    CASE WHEN NOT sig.should_trade THEN NULL
         WHEN hit.id IS NULL THEN cuoi.open_time ELSE hit.open_time END AS exit_time,
    CASE WHEN NOT sig.should_trade THEN NULL
         WHEN hit.id IS NULL THEN cuoi.cl WHEN hit.hsl THEN sig.sl ELSE sig.tp END AS exit_price,
    CASE WHEN NOT sig.should_trade THEN NULL
         WHEN hit.id IS NULL THEN cuoi.i ELSE hit.i END AS bars,
    CASE WHEN NOT sig.should_trade THEN NULL
         WHEN hit.id IS NULL THEN cuoi.cl ELSE hit.cl END AS exit_close,
    sig.entry, sig.close0
  FROM sig LEFT JOIN hit USING (id) LEFT JOIN cuoi USING (id)
),
tinh2 AS (
  SELECT t.*,
    CASE WHEN NOT t.should_trade THEN NULL
         WHEN t.direction = 'long' THEN ((t.exit_price - t.entry) / t.entry - 0.002) * 100
         ELSE ((t.entry - t.exit_price) / t.entry - 0.002) * 100 END AS ret,
    CASE WHEN NOT t.should_trade THEN NULL
         ELSE ((t.exit_close - t.entry) / t.entry - 0.002) * 100 END AS bh,
    (SELECT c.close::float8 FROM ohlcv c WHERE c.coin = t.coin AND c.timeframe = '1h'
       AND c.open_time = t.as_of + interval '3 hours') / t.close0 * 100 - 100 AS f4,
    (SELECT c.close::float8 FROM ohlcv c WHERE c.coin = t.coin AND c.timeframe = '1h'
       AND c.open_time = t.as_of + interval '23 hours') / t.close0 * 100 - 100 AS f24,
    (SELECT c.close::float8 FROM ohlcv c WHERE c.coin = t.coin AND c.timeframe = '1h'
       AND c.open_time = t.as_of + interval '71 hours') / t.close0 * 100 - 100 AS f72
  FROM tinh t
),
so AS (
  SELECT t.*, o.outcome AS o_outcome, o.exit_time AS o_exit_time,
         o.exit_price::float8 AS o_exit_price, o.bars_to_exit AS o_bars,
         o.return_pct::float8 AS o_ret, o.bh_return_pct::float8 AS o_bh,
         o.fwd_return_4h::float8 AS o_f4, o.fwd_return_24h::float8 AS o_f24,
         o.fwd_return_72h::float8 AS o_f72,
         (t.should_trade AND t.n15 <> 288) AS thieu_nen,
         t.outcome IS DISTINCT FROM o.outcome AS lech_outcome,
         t.exit_time IS DISTINCT FROM o.exit_time AS lech_exit_time,
         t.bars IS DISTINCT FROM o.bars_to_exit AS lech_bars,
         coalesce(abs(t.exit_price - o.exit_price::float8) > 1e-6, (t.exit_price IS NULL) <> (o.exit_price IS NULL)) AS lech_exit_price,
         coalesce(abs(t.ret - o.return_pct::float8) > 2e-4, (t.ret IS NULL) <> (o.return_pct IS NULL)) AS lech_ret,
         coalesce(abs(t.bh - o.bh_return_pct::float8) > 2e-4, (t.bh IS NULL) <> (o.bh_return_pct IS NULL)) AS lech_bh,
         coalesce(abs(t.f4 - o.fwd_return_4h::float8) > 2e-4, true)
           OR coalesce(abs(t.f24 - o.fwd_return_24h::float8) > 2e-4, true)
           OR coalesce(abs(t.f72 - o.fwd_return_72h::float8) > 2e-4, true) AS lech_fwd
  FROM tinh2 t
  JOIN signal_outcomes o ON o.signal_id = t.id AND o.evaluator_version = 'e2'
)
SELECT 'TONG' AS muc, count(*) AS so_tin_hieu,
       count(*) FILTER (WHERE should_trade) AS co_lenh,
       count(*) FILTER (WHERE thieu_nen) AS thieu_nen,
       count(*) FILTER (WHERE lech_outcome) AS lech_outcome,
       count(*) FILTER (WHERE lech_exit_time) AS lech_exit_time,
       count(*) FILTER (WHERE lech_exit_price) AS lech_exit_price,
       count(*) FILTER (WHERE lech_bars) AS lech_bars,
       count(*) FILTER (WHERE lech_ret) AS lech_ret,
       count(*) FILTER (WHERE lech_bh) AS lech_bh,
       count(*) FILTER (WHERE lech_fwd) AS lech_fwd
FROM so;
