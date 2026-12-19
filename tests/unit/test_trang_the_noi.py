"""
tests/unit/test_trang_the_noi.py — 3 thẻ nổi ở hero của 2 trang công khai không che chữ của nhau.

Bug 19/12: thẻ dùng position:absolute + bề rộng cố định trong cột ~484px → thẻ
"main" che số của thẻ "back" (live: "Vị thế đang mở", "Qua đủ C2–C9"; kết quả:
"Buy & hold") ở MỌI bề rộng desktop. CSS không tự báo lỗi, nên kiểm bằng bố cục
thật: mở trang trong Chrome headless, đo khung từng dòng chữ của mỗi thẻ và khung
các thẻ có z-index cao hơn; giao nhau = fail.

Mỗi bề rộng là một iframe cùng origin (Chrome headless không cho cửa sổ hẹp hơn
~504px, iframe thì được), nên đo cả mobile.

Không có Chrome: local skip, CI fail (tests/unit/chrome_trang.py).
"""

import json

import pytest

from tests.unit.chrome_trang import dump_dom, texts
from tests.unit.test_trang_live_ket_qua import status_mau

PAGES = ("index.html", "results.html")
# Hai phía mốc @media (max-width: 860px) + desktop rộng/hẹp + mobile.
WIDTHS = (1400, 1100, 900, 870, 861, 860, 600, 375)

CHECK_HTML = """<!DOCTYPE html><html><body><pre id="out">pending</pre><script>
const PAGES = %(pages)s, WIDTHS = %(widths)s;
function check(doc, label) {
  const cards = [...doc.querySelectorAll('.stack .float')];
  const z = c => Number(doc.defaultView.getComputedStyle(c).zIndex) || 0;
  const rects = cards.map(c => c.getBoundingClientRect());
  const vw = doc.documentElement.clientWidth;
  const bad = []; let texts = 0;
  cards.forEach((c, i) => {
    const R = rects[i];
    if (R.left < -0.5 || R.right > vw + 0.5)
      bad.push(`${label}: thẻ ${c.className} ra ngoài khung (${R.left}..${R.right} / ${vw})`);
    const w = doc.createTreeWalker(c, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = w.nextNode())) {
      if (!n.textContent.trim()) continue;
      texts++;
      const rg = doc.createRange(); rg.selectNodeContents(n);
      for (const t of rg.getClientRects()) {
        cards.forEach((o, j) => {
          if (j === i || z(o) <= z(c)) return;
          const O = rects[j];
          if (t.left < O.right && t.right > O.left && t.top < O.bottom && t.bottom > O.top)
            bad.push(`${label}: chữ "${n.textContent.trim()}" của thẻ ${c.className} bị thẻ ${o.className} che`);
        });
      }
    }
  });
  return {label, cards: cards.length, texts, bad};
}
const frames = [];
for (const p of PAGES) for (const w of WIDTHS) {
  const f = document.createElement('iframe');
  f.style.cssText = `width:${w}px;height:1200px;border:0;display:block`;
  f.src = `/${p}`; f.dataset.label = `${p}@${w}`;
  document.body.appendChild(f);
  frames.push(new Promise(ok => f.addEventListener('load', () => ok(f))));
}
Promise.all(frames).then(fs => setTimeout(() => {
  document.getElementById('out').textContent =
    JSON.stringify(fs.map(f => check(f.contentDocument, f.dataset.label)));
}, 1500));
</script></body></html>"""


@pytest.fixture(scope="module")
def ket_qua_do():
    check = CHECK_HTML % {"pages": json.dumps(PAGES), "widths": json.dumps(WIDTHS)}
    # status.json dựng bằng publish.build_status: thẻ có số thật, local và CI như nhau.
    dom = dump_dom(
        "/__check.html", {"/__check.html": check.encode(), "/status.json": status_mau()}
    )
    raw = " ".join(texts(dom, "out"))
    assert raw != "pending", "đo chưa xong trong virtual-time-budget"
    return {r["label"]: r for r in json.loads(raw)}


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("width", WIDTHS)
def test_the_noi_khong_che_chu(ket_qua_do, page, width):
    r = ket_qua_do[f"{page}@{width}"]
    # Chặn pass rỗng: markup đổi mà không còn 3 thẻ / không có chữ thì test phải đỏ.
    assert r["cards"] == 3, r
    assert r["texts"] >= 3, r
    assert r["bad"] == [], "\n".join(r["bad"])
