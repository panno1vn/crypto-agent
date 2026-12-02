"""B8 (2026-12-02): dữ liệu tin Telegram không bao giờ được track lại.

Lịch sử git đã được viết lại để gỡ các thư mục này (nội dung kênh bên thứ ba,
email/SĐT nằm trong tin). `.gitignore` KHÔNG chặn được file đã track hoặc
`git add -f`, nên kiểm bằng `git ls-files`: track lại là CI đỏ trước khi push.
"""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

CAM_TRACK = (
    "data/raw/",
    "data/phobert_dataset",  # gồm cả data/phobert_dataset_v1_backup/
    "data_pipeline/labeling/exports/",
    "models/phobert-crypto/misclassified.json",
    "data/eval_ask/",  # kết quả bộ đánh giá /ask chứa tin Telegram (kết quả tool)
)


def _tracked() -> list[str]:
    res = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    )
    files = res.stdout.splitlines()
    if not files:
        raise AssertionError("git ls-files rỗng: không phải repo git? (không bỏ qua)")
    return files


def test_khong_file_du_lieu_telegram_nao_duoc_track():
    bad = [f for f in _tracked() if f.startswith(CAM_TRACK)]
    assert bad == [], f"file dữ liệu bị track (B8): {bad[:10]}"


def test_gitignore_chan_cac_duong_du_lieu():
    # check-ignore trả 0 khi đường dẫn bị ignore; dòng ! ở trên phải bị dòng B8 thắng
    for p in (
        "data/raw/x.json",
        "data/phobert_dataset/train.json",
        "data/phobert_dataset_v1_backup/train.json",
        "data_pipeline/labeling/exports/b.json",
        "models/phobert-crypto/misclassified.json",
    ):
        res = subprocess.run(
            ["git", "-C", str(ROOT), "check-ignore", "-q", "--no-index", p]
        )
        assert res.returncode == 0, f"{p} KHÔNG bị .gitignore chặn"
