// site/app.js — đọc status.json (trader/publish.py) mỗi 15 s và vẽ trang.
// Dữ liệu CHỈ gán qua textContent (không innerHTML): chuỗi từ DB/sàn không
// thể chèn HTML vào trang.
"use strict";

// Địa chỉ status.json đọc từ <meta name="status-url"> trong index.html:
// chạy local = "status.json" cạnh trang; trên GitHub Pages workflow thay bằng
// URL CloudFront (vars.STATUS_URL). Thiếu meta → báo lỗi, không đoán địa chỉ.
const META = document.querySelector('meta[name="status-url"]');
const STATUS_URL = META && META.content.trim() ? META.content.trim() : null;
// publisher đẩy S3 mỗi 15 s, CloudFront giữ bản tối đa 10 s → đọc mỗi 15 s.
const REFRESH_MS = 15000;
// Nhịp trader cũ hơn mức này → coi như chết (cùng ngưỡng check_trader: 5 phút).
const BEAT_STALE_S = 300;
// File cũ hơn mức này → publisher hoặc S3 có vấn đề (12 lần đẩy liền trượt).
const FILE_STALE_S = 180;
const SCHEMA = 1;
const CODES = ["C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9"];
const open = new Set(); // signal_id đang mở phiếu, giữ qua các lần tải lại
// signal_id → chữ "hành động" lần vẽ trước. Dòng mới hoặc đổi hành động (vào
// lệnh, đóng lệnh…) được tô sáng một lần để người xem thấy ngay thay đổi.
const seen = new Map();
let fresh = new Set();

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else if (k === "onclick") e.addEventListener("click", v);
    else e.setAttribute(k, v);
  }
  for (const c of kids.flat()) {
    if (c === null || c === undefined) continue;
    e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return e;
}

function vn(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  const p = (n) => String(n).padStart(2, "0");
  const v = new Date(d.getTime() + 7 * 3600 * 1000);
  return `${p(v.getUTCDate())}/${p(v.getUTCMonth() + 1)} ${p(v.getUTCHours())}:${p(v.getUTCMinutes())}`;
}

function ago(iso, now) {
  if (!iso) return "chưa có";
  const s = Math.round((now - new Date(iso).getTime()) / 1000);
  if (s < 90) return `${s} s trước`;
  if (s < 5400) return `${Math.round(s / 60)} phút trước`;
  return `${Math.round(s / 3600)} giờ trước`;
}

function mark(ok, code) {
  const pre = code ? `${code}: ` : "";
  if (ok === true) return el("span", { class: "ok", title: pre + "đạt" }, "✓");
  if (ok === false) return el("span", { class: "bad", title: pre + "trượt" }, "✗");
  return el("span", { class: "na", title: pre + "chưa áp dụng" }, "–");
}

function table(head, rows, emptyText) {
  if (!rows.length) return el("div", { class: "empty" }, emptyText);
  return el("table", {}, el("thead", {}, el("tr", {}, head.map((h) => el("th", {}, h)))), el("tbody", {}, rows));
}

function statusBar(st, now) {
  const hb = st.heartbeat;
  const age = hb.last_ok_at ? (now - new Date(hb.last_ok_at).getTime()) / 1000 : Infinity;
  const alive = age <= BEAT_STALE_S;
  const fileAge = (now - new Date(st.generated_at).getTime()) / 1000;
  return [
    el("span", { class: "chip " + (alive ? "ok" : "bad") },
      alive ? `trader sống · vòng ok ${ago(hb.last_ok_at, now)}` : `trader KHÔNG chạy · vòng ok cuối ${ago(hb.last_ok_at, now)}`),
    el("span", { class: "chip" }, `strategy ${st.strategy_version} · trader ${st.trader_version}`),
    el("span", { class: "chip warn" }, "Binance Futures Testnet: tiền ảo"),
    el("span", { class: "chip" + (st.wallet.autotrade ? "" : " warn") }, `ví ${st.wallet.name}: auto-trade ${st.wallet.autotrade ? "BẬT" : "TẮT"}`),
    el("span", { class: "chip warn" }, "dữ liệu chưa niêm phong"),
    el("span", { class: "chip" + (fileAge > FILE_STALE_S ? " bad" : "") }, `cập nhật ${ago(st.generated_at, now)}`),
  ];
}

function tiles(st) {
  const c = st.compliance;
  const th = c.thresholds;
  const tile = (k, v, d, cls) => el("div", { class: "tile" }, el("div", { class: "k" }, k), el("div", { class: "v " + (cls || "") }, v), el("div", { class: "d" }, d));
  return [
    tile("C1 · tín hiệu có quyết định", `${c.c1.decided} / ${c.c1.pushed}`, c.c1.detail, c.c1.ok ? "ok" : "bad"),
    tile("Lệnh qua đủ C2–C9 (đã kết thúc)", `${c.fully_passed} / ${c.checked}`, `${c.entered} lệnh đã vào; lệnh đang mở chưa tính`, c.fully_passed === c.checked ? "ok" : "bad"),
    tile("Tổng thời gian vị thế không có SL", `${c.naked_total_s.toFixed(2)} s`, `ngưỡng tạm mỗi lệnh ${th.naked_max_s} s (C7)`),
    tile("Tín hiệu có kiểm trượt", String(c.failed_signal_ids.length),
      c.failed_signal_ids.length ? `signal_id: ${c.failed_signal_ids.join(", ")}` : "không có", c.failed_signal_ids.length ? "bad" : "ok"),
  ];
}

function hours72(asOf, now) {
  const left = new Date(asOf).getTime() + 72 * 3600 * 1000 - now;
  if (left <= 0) return "quá 72 giờ";
  return `còn ${Math.floor(left / 3600000)} giờ ${Math.floor((left % 3600000) / 60000)} phút`;
}

function openTable(st, now) {
  const rows = st.open_positions.map((t) =>
    el("tr", {},
      el("td", {}, t.coin), el("td", {}, t.direction),
      el("td", { class: "num" }, t.qty ?? "—"), el("td", { class: "num" }, t.entry_avg_price ?? "—"),
      el("td", { class: "num" }, `${t.stop_loss} ↔ ${t.sl_trigger ?? "—"}`),
      el("td", { class: "num" }, `${t.take_profit} ↔ ${t.tp_trigger ?? "—"}`),
      el("td", {}, t.status), el("td", {}, hours72(t.as_of, now))));
  return table(["coin", "hướng", "khối lượng", "giá khớp", "SL tín hiệu ↔ trigger", "TP tín hiệu ↔ trigger", "trạng thái", "tới 72 giờ"], rows, "Không có vị thế nào đang mở.");
}

// exit_reason do trader/reconcile.py + trader/store.py ghi. Lý do lạ → hiện
// nguyên chữ, không đoán nghĩa.
const EXIT_LABEL = { tp: "chốt lời (TP)", sl: "cắt lỗ (SL)", het_han: "hết hạn 72 giờ", khan_cap_sl_loi: "đóng khẩn cấp (SL lỗi)" };
const exitLabel = (r) => EXIT_LABEL[r] || r;

// Lãi/lỗ THEO GIÁ của một lệnh đã đóng: (ra − vào) × khối lượng, đổi dấu với
// short; % trên giá vào, chưa nhân đòn bẩy. CHƯA trừ phí + funding: trader chưa
// thu /fapi/v1/income (trader/stats.py, Pan chọn 4/12 làm sau).
// Thiếu giá/khối lượng → null, KHÔNG coi là 0: exit_avg_price NULL khi sàn không
// trả giá khớp (reconcile.py, đóng khẩn cấp ở store.py). Người gọi đếm riêng.
function tradeResult(t) {
  if (t.status !== "closed") return null;
  if (t.qty == null || t.entry_avg_price == null || t.exit_avg_price == null) return null;
  const q = Number(t.qty), a = Number(t.entry_avg_price), b = Number(t.exit_avg_price);
  const sign = t.direction === "long" ? 1 : t.direction === "short" ? -1 : null;
  if (sign === null || !(q > 0) || !(a > 0) || !(b > 0)) return null;
  return { usdt: sign * (b - a) * q, pct: sign * (b / a - 1) * 100 };
}

function signed(x, dp) {
  const s = Math.abs(x).toFixed(dp);
  if (Number(s) === 0) return s; // làm tròn ra 0 thì không gắn dấu
  return (x > 0 ? "+" : "−") + s;
}
const tone = (x) => (x > 0 ? "ok" : x < 0 ? "bad" : "");

function action(t) {
  if (t.decision === "skip") return `bỏ qua (${t.skip_reason})`;
  if (t.status === "closed") {
    const r = tradeResult(t);
    return `đã đóng: ${exitLabel(t.exit_reason)} · ` + (r ? `${signed(r.usdt, 2)} USDT` : "thiếu giá ra");
  }
  if (t.status === "aborted") return "vào lệnh không khớp, đã bỏ";
  return t.status;
}

function detailRow(t) {
  const checks = t.ticket.checks.map((c) => el("tr", {}, el("td", {}, c.code), el("td", {}, mark(c.ok)), el("td", {}, c.detail)));
  const evs = t.events.map((e) => {
    const extra = Object.entries(e).filter(([k]) => k !== "ts" && k !== "kind").map(([k, v]) => `${k}=${v}`).join(" ");
    return el("tr", {}, el("td", {}, vn(e.ts)), el("td", {}, el("code", {}, e.kind)), el("td", {}, el("code", {}, extra)));
  });
  return el("tr", { class: "detail" }, el("td", { colspan: "8" },
    el("b", {}, "Phiếu kiểm"), table(["kiểm", "", "chi tiết"], checks, "—"),
    el("b", {}, "Sự kiện"), table(["giờ VN", "sự kiện", "dữ liệu"], evs, "—")));
}

function timelineTable(st) {
  const rows = [];
  for (const t of st.timeline) {
    const by = Object.fromEntries(t.ticket.checks.map((c) => [c.code, c.ok]));
    const toggle = () => { open.has(t.signal_id) ? open.delete(t.signal_id) : open.add(t.signal_id); render(last); };
    rows.push(el("tr", { class: "row" + (fresh.has(t.signal_id) ? " fresh" : ""), onclick: toggle },
      el("td", {}, vn(t.as_of)), el("td", {}, String(t.signal_id)), el("td", {}, t.coin), el("td", {}, t.direction),
      el("td", { class: "num" }, `${t.entry_price} / SL ${t.stop_loss} / TP ${t.take_profit}`),
      el("td", {}, action(t)),
      el("td", {}, mark(t.ticket.passed)),
      el("td", { class: "codes" }, CODES.slice(1).map((c) => mark(by[c] ?? null, c)))));
    if (open.has(t.signal_id)) rows.push(detailRow(t));
  }
  return table(["as_of (VN)", "signal_id", "coin", "hướng", "giá tín hiệu", "hành động", "phiếu", "C2…C9"], rows, "Chưa có tín hiệu nào trong khoảng hiển thị.");
}

// Tổng chỉ trong khoảng publisher gửi (timeline = tín hiệu as_of trong
// history_days, mặc định 7 ngày) — KHÔNG phải từ khi bật ví. Ghi chú lấy mốc
// từ chính dữ liệu, không ghi cứng "7 ngày".
function results(st) {
  const closed = st.timeline.filter((t) => t.status === "closed")
    .sort((x, y) => String(y.closed_at).localeCompare(String(x.closed_at)));
  const rows = closed.map((t) => [t, tradeResult(t)]);
  const ok = rows.filter(([, r]) => r).map(([, r]) => r);
  const missing = rows.length - ok.length;
  const total = ok.reduce((s, r) => s + r.usdt, 0);
  const win = ok.filter((r) => r.usdt > 0).length;
  const loss = ok.filter((r) => r.usdt < 0).length;
  const avg = ok.length ? ok.reduce((s, r) => s + r.pct, 0) / ok.length : null;
  const oldest = st.timeline.reduce((m, t) => (m === null || t.as_of < m ? t.as_of : m), null);
  const note = oldest ? `(tín hiệu từ ${vn(oldest).slice(0, 5)} tới nay, trước phí, tiền ảo)` : "";

  const tile = (k, v, d, cls) => el("div", { class: "tile" }, el("div", { class: "k" }, k), el("div", { class: "v " + (cls || "") }, v), el("div", { class: "d" }, d));
  const tiles = [
    tile("Lệnh đã đóng", String(ok.length),
      missing ? `${missing} lệnh đóng thiếu giá → không tính` : `${st.open_positions.length} lệnh đang mở chưa tính`, missing ? "bad" : ""),
    tile("Thắng / thua", `${win} / ${loss}`,
      ok.length ? `tỉ lệ thắng ${Math.round((win / ok.length) * 100)} %` + (ok.length - win - loss ? ` · hoà ${ok.length - win - loss}` : "") : "chưa có lệnh đóng"),
    tile("Tổng lãi/lỗ theo giá", ok.length ? `${signed(total, 2)} USDT` : "—", "chưa trừ phí và funding", tone(total)),
    tile("Trung bình mỗi lệnh", avg === null ? "—" : `${signed(avg, 2)} %`, "trên giá vào, chưa nhân đòn bẩy", avg === null ? "" : tone(avg)),
  ];
  const trs = rows.map(([t, r]) =>
    el("tr", {},
      el("td", {}, vn(t.closed_at)), el("td", {}, t.coin), el("td", {}, t.direction),
      el("td", { class: "num" }, t.qty ?? "—"),
      el("td", { class: "num" }, `${t.entry_avg_price ?? "—"} → ${t.exit_avg_price ?? "—"}`),
      el("td", {}, exitLabel(t.exit_reason)),
      el("td", { class: "num " + (r ? tone(r.usdt) : "na") }, r ? signed(r.usdt, 2) : "thiếu giá"),
      el("td", { class: "num " + (r ? tone(r.pct) : "na") }, r ? `${signed(r.pct, 2)} %` : "—")));
  const tbl = table(["đóng lúc (VN)", "coin", "hướng", "khối lượng", "giá vào → ra", "lý do", "lãi/lỗ (USDT)", "%"], trs,
    "Chưa có lệnh nào đóng trong khoảng này.");
  return { note, tiles, tbl };
}

function balanceTable(st) {
  const rows = st.balance.slice(-48).reverse().map((b) =>
    el("tr", {}, el("td", {}, vn(b.ts)), el("td", { class: "num" }, b.wallet), el("td", { class: "num" }, b.available), el("td", { class: "num" }, b.unrealized_pnl)));
  return table(["giờ VN", "số dư ví (USDT)", "khả dụng", "lãi/lỗ chưa chốt"], rows, "Chưa có ảnh chụp số dư.");
}

let last = null;

// Tìm dòng mới/đổi hành động so với lần tải trước. Lần tải đầu không tô gì.
function diff(st) {
  const first = seen.size === 0;
  fresh = new Set();
  for (const t of st.timeline) {
    const a = action(t);
    if (!first && seen.get(t.signal_id) !== a) fresh.add(t.signal_id);
    seen.set(t.signal_id, a);
  }
}

function hero(st, now) {
  const set = (id, text) => { document.getElementById(id).textContent = text; };
  const hb = st.heartbeat;
  const alive = hb.last_ok_at && (now - new Date(hb.last_ok_at).getTime()) / 1000 <= BEAT_STALE_S;
  const pill = document.getElementById("pill");
  pill.classList.toggle("err", !alive);
  set("pill-dot", alive ? "●" : "✗");
  set("pilltext", alive ? `Trader đang chạy · vòng ok ${ago(hb.last_ok_at, now)}` : `Trader KHÔNG chạy · vòng ok cuối ${ago(hb.last_ok_at, now)}`);
  const t = st.timeline[0];
  set("h-last", t ? `${t.coin} ${t.direction}` : "—");
  set("h-last-d", t ? `${action(t)} · as_of ${vn(t.as_of)} VN` : "chưa có tín hiệu trong khoảng hiển thị");
  set("h-open", String(st.open_positions.length));
  const c = st.compliance;
  set("h-c", `${c.fully_passed} / ${c.checked}`);
  set("h-upd", ago(st.generated_at, now));
}

function render(st) {
  const now = Date.now();
  const set = (id, ...kids) => document.getElementById(id).replaceChildren(...kids.flat());
  hero(st, now);
  set("statusbar", statusBar(st, now));
  const res = results(st);
  set("res-note", res.note);
  set("res-tiles", res.tiles);
  set("res-table", res.tbl);
  set("tiles", tiles(st));
  set("open", openTable(st, now));
  set("timeline", timelineTable(st));
  set("tl-note", `(${st.timeline.length} tín hiệu gần nhất)`);
  set("balance", balanceTable(st));
}

function showErr(text) {
  document.getElementById("err").textContent = text;
  if (!last) {
    document.getElementById("pill").classList.add("err");
    document.getElementById("pill-dot").textContent = "✗";
    document.getElementById("pilltext").textContent = "Không đọc được dữ liệu trader";
  }
}

let busy = false;

async function load() {
  if (busy) return; // lần trước chưa xong (mạng chậm) → không chồng request
  busy = true;
  try {
    const r = await fetch(STATUS_URL, { cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const st = await r.json();
    // Trang không đoán: schema khác → báo lỗi, không vẽ số sai.
    if (st.schema !== SCHEMA) throw new Error(`schema ${st.schema} ≠ ${SCHEMA}`);
    // timeline được publish xếp mới → cũ; hero lấy dòng đầu làm "quyết định mới nhất".
    diff(st);
    last = st;
    document.getElementById("err").textContent = "";
    render(st);
  } catch (e) {
    showErr(`Không đọc được ${STATUS_URL}: ${e.message}` + (last ? " (đang hiện bản trước)" : ""));
  } finally {
    busy = false;
  }
}

// Chỉ đọc khi tab đang hiện: tab ẩn không tốn request (mỗi request là 1 GET
// CloudFront). Quay lại tab → đọc ngay, không đợi hết nhịp.
let timer = null;
function schedule() {
  clearInterval(timer);
  timer = null;
  if (document.visibilityState === "visible") {
    load();
    timer = setInterval(load, REFRESH_MS);
  }
}

if (!STATUS_URL) {
  showErr('Trang thiếu <meta name="status-url">: không biết đọc status.json ở đâu.');
} else {
  document.addEventListener("visibilitychange", schedule);
  schedule();
}
