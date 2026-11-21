"""
deploy/ssm_env.py — ghi file .env của stack prod từ SSM Parameter Store.

Vì sao: secret của server sinh MỚI (D-2026-10-29c) và nằm ở MỘT chỗ có phân
quyền + nhật ký truy cập (SSM, CloudTrail), không chép tay qua laptop hay chat.
Docker Compose chỉ đọc env từ file/shell → script này là cầu nối, chạy TRƯỚC
`docker compose up`, và chạy lại sau mỗi lần đổi secret.

Quy ước SSM: mỗi biến là MỘT tham số SecureString tên `{SSM_PATH}/<TÊN_BIẾN>`.
Tập biến phải KHỚP ĐÚNG: mọi `${X:?}` của docker-compose.prod.yml + OPS_VARS.
Thiếu → dừng (compose cũng sẽ dừng, nhưng ở đây nêu đủ tên một lần); thừa →
dừng (gõ sai tên thì biến đúng vẫn thiếu, thà báo sớm).

Ghi `KEY='value'`: compose KHÔNG nội suy giá trị trong nháy đơn (giá trị có `$`
giữ nguyên). Vì vậy giá trị không được chứa `'` hay xuống dòng → dừng.
File ghi nguyên tử (file tạm cùng thư mục, quyền 600, rồi os.replace).

Không bao giờ in giá trị — chỉ tên biến.

Chạy (thư mục repo trên EC2):
    python3 -m deploy.ssm_env .env
Cần: aws CLI v2; IAM role có ssm:GetParametersByPath trên SSM_PATH
(deploy/iam-ops-policy.json). Khóa KMS mặc định aws/ssm không cần quyền kms riêng.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Set

SSM_PATH = "/crypto-agent/prod"
REGION = "ap-southeast-1"  # = AWS_REGION của docker-compose.prod.yml (D-2026-10-30a)
# Không nằm trong compose nhưng script vận hành trên host cần (deploy/backup_db.sh).
OPS_VARS = ("BACKUP_S3_URI", "BACKUP_HEARTBEAT_URL")
# Token BotFather: "<id bot>:<35 ký tự [A-Za-z0-9_-]>" (Bot API docs).
BOT_TOKEN_VARS = ("TELEGRAM_BOT_TOKEN", "ALERT_BOT_TOKEN")
_BOT_TOKEN_RE = re.compile(r"[0-9]{6,}:[A-Za-z0-9_-]{35}")

COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.prod.yml"

_REQUIRED_RE = re.compile(r"\$\{([A-Z0-9_]+):\?")
_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]*")
_BAD_VALUE_CHARS = ("'", "\n", "\r")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def required_vars(compose_text: str) -> Set[str]:
    code = "\n".join(
        ln for ln in compose_text.splitlines() if not ln.lstrip().startswith("#")
    )
    return set(_REQUIRED_RE.findall(code)) | set(OPS_VARS)


def fetch(path: str = SSM_PATH, runner: Runner = subprocess.run) -> List[dict]:
    """Toàn bộ tham số dưới `path` (aws CLI v2 tự phân trang)."""
    cmd = [
        "aws", "ssm", "get-parameters-by-path",
        "--path", path, "--recursive", "--with-decryption",
        "--region", REGION, "--output", "json",
    ]  # fmt: skip
    try:
        proc = runner(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError("không có lệnh `aws` trên host (cài aws CLI v2)")
    if proc.returncode != 0:
        # stderr của aws chỉ có mã lỗi/ARN (AccessDenied...), không có giá trị.
        raise RuntimeError(
            f"aws ssm lỗi (exit {proc.returncode}): {proc.stderr.strip()[:400]}"
        )
    return json.loads(proc.stdout)["Parameters"]


def to_env(
    params: List[dict], required: Set[str], path: str = SSM_PATH
) -> Dict[str, str]:
    """Kiểm tên/kiểu/giá trị; gom HẾT lỗi rồi raise một lần."""
    errors: List[str] = []
    values: Dict[str, str] = {}
    prefix = path.rstrip("/") + "/"
    for p in params:
        name = p["Name"]
        key = name[len(prefix) :] if name.startswith(prefix) else name
        if not _NAME_RE.fullmatch(key):
            errors.append(f"tên tham số không hợp lệ: {name}")
            continue
        if p.get("Type") != "SecureString":
            errors.append(f"{key}: kiểu {p.get('Type')}, cần SecureString")
        value = p.get("Value", "")
        if not value:
            errors.append(f"{key}: rỗng")
        elif any(c in value for c in _BAD_VALUE_CHARS):
            errors.append(f"{key}: giá trị chứa nháy đơn hoặc xuống dòng")
        elif key in BOT_TOKEN_VARS and not _BOT_TOKEN_RE.fullmatch(value):
            # Chỉ độ dài, không in giá trị. EC2 2026-11-21: TELEGRAM_BOT_TOKEN dài
            # 88 (2 chuỗi dán dính) → bot InvalidToken, restart mãi.
            errors.append(
                f"{key}: không đúng dạng token bot '<số>:<35 ký tự>' "
                f"(dài {len(value)}, token chuẩn ~46) — dán thừa/thiếu?"
            )
        values[key] = value
    missing = sorted(required - set(values))
    extra = sorted(set(values) - required)
    if missing:
        errors.append(f"thiếu trong SSM {path}: {', '.join(missing)}")
    if extra:
        errors.append(f"thừa (không biến nào dùng): {', '.join(extra)}")
    if errors:
        raise RuntimeError("; ".join(errors))
    return values


def render(values: Dict[str, str]) -> str:
    head = f"# Sinh bởi deploy/ssm_env.py từ SSM {SSM_PATH} — KHÔNG sửa tay, KHÔNG commit\n"
    return head + "".join(f"{k}='{values[k]}'\n" for k in sorted(values))


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise


def main(argv: List[str], runner: Runner = subprocess.run) -> int:
    if len(argv) != 1:
        print("Dùng: python3 -m deploy.ssm_env <file .env>")
        return 2
    out = Path(argv[0])
    try:
        values = to_env(fetch(runner=runner), required_vars(COMPOSE.read_text()))
        write_atomic(out, render(values))
    except RuntimeError as e:
        print(f"LỖI  {e}")
        return 1
    print(
        f"ssm_env: ghi {out} ({len(values)} biến, quyền 600): {', '.join(sorted(values))}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
