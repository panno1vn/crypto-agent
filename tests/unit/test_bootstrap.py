"""
tests/unit/test_bootstrap.py

deploy/bootstrap.py (2026-11-21): dựng stack prod đúng thứ tự, dừng ở bước sai
đầu tiên, chạy lại thì bỏ qua bước đã xong. Docker/Airflow là biên ngoài →
runner GIẢ mô phỏng output ĐÃ ĐO trên container Airflow 2.8 local:
- `-o json` in dòng log INFO ra stdout TRƯỚC JSON;
- `dags list` có khóa `paused` dạng chuỗi "True"/"False";
- `dags trigger` trả `dag_run_id`, `dags list-runs` trả `run_id`;
- dữ liệu rỗng in `[]` (print_as_json không có nhánh "No data found").
"""

import json
import subprocess

import pytest

from deploy import bootstrap
from deploy.bootstrap import Bootstrap, StepError, last_json_line

LOG = "[2026-11-21T03:30:19.039+0000] {__init__.py:42} INFO - Loaded API auth backend"
COINS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"]
TFS = ["15m", "1h", "4h", "1d"]


def _ok(stdout="", code=0):
    return subprocess.CompletedProcess([], code, stdout, "")


class FakeStack:
    """Trạng thái stack giả + ghi lại mọi lệnh."""

    def __init__(self, fresh=True):
        self.calls = []
        self.candles = 0 if fresh else 249
        self.paused = {d: fresh for d, _ in bootstrap.TRIGGER_ORDER}
        self.paused.update({d: fresh for d in bootstrap.UNPAUSE_ONLY})
        self.runs = {d: [] for d in self.paused}
        if not fresh:
            for d in self.runs:
                self.runs[d] = [{"run_id": "scheduled__x", "state": "success"}]
        self.pool_slots = None
        self.reconcile = {"mismatch": 0, "unclosed": 0, "not_on_binance": 0}
        self.channel_state = (19, 19)
        self.bad_channels = ""
        self.fail_dag = None
        self.n_channels = 19
        self.unwritable = set()

    def _json(self, data):
        return _ok(f"{LOG}\n{json.dumps(data)}\n")

    def __call__(self, cmd, timeout):
        cmd = tuple(cmd)
        self.calls.append(cmd)
        if cmd[:2] == ("docker", "exec") and "psql" in cmd[-1]:
            sql = next(c for c in cmd if c.startswith("Q="))
            if "FROM ohlcv" in sql:
                if not self.candles:
                    return _ok("")
                return _ok(
                    "".join(f"{c},{tf},{self.candles}\n" for c in COINS for tf in TFS)
                )
            if "count(*) FILTER" in sql:
                return _ok("%d,%d\n" % self.channel_state)
            if "WHERE NOT ok" in sql:
                return _ok(self.bad_channels)
        args = cmd[3:] if cmd[:2] == ("docker", "exec") else cmd
        if args[:2] == ("test", "-w"):
            return _ok(code=1 if args[2] in self.unwritable else 0)
        if args[:3] == ("airflow", "jobs", "check"):
            return _ok("Found one alive job.")
        if args[:1] == ("python",):
            code = args[-1]
            if "backfill_all" in code:
                self.candles = 249
                return _ok("")
            if "reconcile" in code:
                return _ok(f"log\nRECONCILE {json.dumps(self.reconcile)}\n")
            if "active_usernames" in code:
                return _ok(f"{self.n_channels}\n")
            if "preflight_env" in args:
                return _ok("preflight_env: OK (7 nhóm env)\n")
            return _ok("2.1.2\n")
        if args[:2] == ("airflow", "pools"):
            if args[2] == "set":
                self.pool_slots = args[4]
                return _ok("")
            return self._json([{"pool": "ml_models", "slots": self.pool_slots}])
        if args[:2] == ("airflow", "dags"):
            sub = args[2]
            if sub == "list-import-errors":
                return self._json([])
            if sub == "unpause":
                self.paused[args[3]] = False
                return _ok("")
            if sub == "list":
                return self._json(
                    [{"dag_id": d, "paused": str(p)} for d, p in self.paused.items()]
                )
            if sub == "list-runs":
                return self._json(self.runs[args[4]])
            if sub == "trigger":
                dag = args[3]
                run_id = f"manual__{dag}"
                state = "failed" if dag == self.fail_dag else "success"
                self.runs[dag].append({"run_id": run_id, "state": state})
                return self._json([{"dag_run_id": run_id, "state": "queued"}])
        raise AssertionError(f"lệnh chưa mô phỏng: {cmd}")

    def triggered(self):
        return [c[6] for c in self.calls if c[3:6] == ("airflow", "dags", "trigger")]

    def did(self, needle):
        return any(needle in " ".join(c) for c in self.calls)


def _boot(stack, tmp_path, lines=None):
    return Bootstrap(
        tmp_path,
        tmp_path / ".env",
        run=stack,
        sleep=lambda s: None,
        out=(lines.append if lines is not None else lambda s: None),
    )


def test_last_json_line_bo_dong_log_truoc_json():
    assert last_json_line(f"{LOG}\n[]\n") == []
    assert last_json_line(f'{LOG}\n[{{"a": 1}}]') == [{"a": 1}]
    with pytest.raises(StepError, match="không thấy JSON"):
        last_json_line(LOG)


def test_server_moi_chay_du_dung_thu_tu(tmp_path):
    stack, lines = FakeStack(fresh=True), []
    assert _boot(stack, tmp_path, lines).run_all(skip_up=True) == 0
    # backfill vì DB rỗng; trigger đúng thứ tự dữ liệu chảy
    assert stack.did("backfill_all")
    assert stack.triggered() == [d for d, _ in bootstrap.TRIGGER_ORDER]
    assert stack.pool_slots == "1"
    assert not any(stack.paused.values())
    # DAG chạy theo lịch chỉ unpause, không trigger (advisory tay = as_of lệch giờ)
    assert not set(stack.triggered()) & set(bootstrap.UNPAUSE_ONLY)
    # unpause nhóm lịch SAU khi embed xong (monitor cần collection Chroma)
    unpause = [c[6] for c in stack.calls if c[3:6] == ("airflow", "dags", "unpause")]
    assert unpause.index("dag_monitor") > unpause.index("dag_embed_messages")
    assert lines[-1].startswith("XONG")


def test_chay_lai_bo_qua_buoc_da_xong(tmp_path):
    stack = FakeStack(fresh=False)
    assert _boot(stack, tmp_path).run_all(skip_up=True) == 0
    assert not stack.did("backfill_all")
    assert stack.triggered() == []


def test_dung_o_buoc_sai_dau_tien(tmp_path):
    stack, lines = FakeStack(), []
    stack.reconcile = {"mismatch": 1, "unclosed": 0, "not_on_binance": 0}
    assert _boot(stack, tmp_path, lines).run_all(skip_up=True) == 1
    assert any("reconcile_ohlcv.py repair" in ln for ln in lines)
    assert stack.triggered() == []  # không bật DAG khi nến lệch


def test_kenh_loi_thi_dung_va_neu_ten(tmp_path):
    stack, lines = FakeStack(), []
    stack.channel_state = (19, 18)
    stack.bad_channels = "panewsen,ChannelPrivateError: x\n"
    assert _boot(stack, tmp_path, lines).run_all(skip_up=True) == 1
    assert any("panewsen" in ln for ln in lines)
    assert stack.triggered() == ["binance_ohlcv_hourly_sync", "telegram_realtime_sync"]


def test_dag_failed_thi_dung(tmp_path):
    stack, lines = FakeStack(), []
    stack.fail_dag = "dag_sentiment_pipeline"
    assert _boot(stack, tmp_path, lines).run_all(skip_up=True) == 1
    assert any("dag_sentiment_pipeline" in ln and "failed" in ln for ln in lines)
    assert "dag_embed_messages" not in stack.triggered()


def test_cho_qua_han_thi_bao(tmp_path):
    stack = FakeStack()
    t = iter(range(0, 10_000, 100))
    boot = Bootstrap(
        tmp_path,
        tmp_path / ".env",
        run=stack,
        sleep=lambda s: None,
        clock=lambda: next(t),
        out=lambda s: None,
    )
    with pytest.raises(StepError, match="quá 30 giây"):
        boot.wait("x", lambda: False, timeout=30)


def test_thieu_file_truoc_up_neu_du_ten(tmp_path):
    (tmp_path / "crypto_session_dag_catchup.session").mkdir()  # Docker tạo thư mục
    with pytest.raises(StepError) as e:
        _boot(FakeStack(), tmp_path).files()
    msg = str(e.value)
    for need in (
        ".env",
        "crypto_session_dag_catchup.session",
        "model.safetensors",
        "secrets/ledger",
    ):
        assert need in msg


def test_mac_dinh_in_ngay_khong_dem(tmp_path, capsys, monkeypatch):
    # EC2 2026-11-21: chạy qua `| tee` không thấy dòng [n/9] nào — print mặc định
    # bị đệm khi stdout là pipe. out mặc định phải flush.
    import builtins

    seen = []
    real = builtins.print
    monkeypatch.setattr(
        builtins, "print", lambda *a, **k: (seen.append(k.get("flush")), real(*a, **k))
    )
    Bootstrap(tmp_path, tmp_path / ".env", run=FakeStack()).out("x")
    assert seen == [True]


def test_thu_muc_airflow_ghi_phai_thuoc_uid_50000(tmp_path, monkeypatch):
    # EC2 2026-11-21: logs/airflow do Docker tự tạo (chủ root) → Airflow crash
    # PermissionError, restart mãi; bootstrap chờ scheduler 600 giây rồi mới báo.
    for d in ("logs/airflow", "ledger"):
        (tmp_path / d).mkdir(parents=True)
    monkeypatch.setattr(
        bootstrap, "AIRFLOW_UID", -1
    )  # thư mục test thuộc user hiện tại
    with pytest.raises(StepError, match="logs/airflow ledger phải là thư mục chủ uid"):
        _boot(FakeStack(), tmp_path).files()


def test_cache_model_khong_ghi_duoc_thi_dung_truoc_khi_chay_dag(tmp_path):
    # EC2 2026-11-21: volume huggingface_cache tạo mới chủ root → FinBERT
    # PermissionError, dag_sentiment_pipeline failed giữa bước bật DAG.
    stack, lines = FakeStack(), []
    stack.unwritable = {"/home/airflow/.cache/huggingface"}
    assert _boot(stack, tmp_path, lines).run_all(skip_up=True) == 1
    msg = next(ln for ln in lines if "LỖI" in ln)
    assert "docker exec -u 0 crypto_airflow chown -R 50000:0" in msg
    assert "/home/airflow/.cache/huggingface" in msg
    assert stack.triggered() == []


def test_dockerfile_tao_san_thu_muc_cache_model():
    # Volume rỗng mới nhận chủ/quyền của thư mục CÓ SẴN trong image.
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / "Dockerfile.airflow").read_text(encoding="utf-8")
    prod = (root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "huggingface_cache:/home/airflow/.cache/huggingface" in prod
    assert "RUN mkdir -p /home/airflow/.cache/huggingface" in dockerfile
