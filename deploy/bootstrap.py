"""
deploy/bootstrap.py — dựng stack prod theo ĐÚNG thứ tự, kiểm từng bước bằng số
liệu thật, dừng ở bước sai ĐẦU TIÊN (docs/context/14_deploy_checklist.md).

Vì sao có script: ngày dựng EC2 có ~10 bước nằm rải ở 4 mục checklist, sai thứ
tự là hỏng im lặng — vd thiếu pool `ml_models` thì task sentiment/embed/advisory
KHÔNG BAO GIỜ chạy (không lỗi); bật DAG nến trước khi backfill thì `sync_recent`
raise; bật monitor trước khi embed tạo collection Chroma thì monitor đỏ. Lịch sử
repo: "DAG success" nhiều lần không có nghĩa là làm đúng việc.

Chạy lại bao nhiêu lần cũng được: bước đã xong thì bỏ qua (pool `set` ghi đè
cùng giá trị; backfill chỉ khi thiếu nến; DAG đã có lượt success thì không
trigger lại; unpause DAG đang chạy không đổi gì).

    python3 -m deploy.bootstrap --env-file .env            # EC2, thư mục repo
    python3 -m deploy.bootstrap --env-file .env --skip-up  # stack đã chạy
                                                           # (diễn tập trên dev)

Chỉ dùng thư viện chuẩn (host EC2 không có venv của repo), Python >= 3.9.
Không in giá trị secret: chỉ đọc file .env qua `docker compose --env-file`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence

COMPOSE_FILE = "docker-compose.prod.yml"
AIRFLOW_UID = 50000  # user của image apache/airflow
# Thư mục host mà container airflow GHI (docker-compose.prod.yml): log task và
# file hash ngày của dag_ledger_daily. Mã nguồn mount rw nhưng chỉ đọc.
AIRFLOW_WRITE_DIRS = ("logs/airflow", "ledger")
# Đường dẫn TRONG container airflow phải ghi được (bind mount + named volume
# cache model). Volume tạo sai chủ thì Dockerfile mới không sửa được → kiểm ở đây.
CONTAINER_WRITE_PATHS = (
    "/opt/airflow/logs",
    "/opt/airflow/ledger",
    "/home/airflow/.cache/huggingface",
)


@dataclass(frozen=True)
class Names:
    airflow: str = "crypto_airflow"
    postgres: str = "crypto_postgres"
    migrate: str = "crypto_migrate"


# MVP_DESIGN §3.1: 3 task nạp model PyTorch không chạy chồng trên máy 8 GB.
# Pool lưu trong DB metadata Airflow, không trong code → task gán pool không tồn
# tại nằm "scheduled" mãi, không lỗi.
POOL = (
    "ml_models",
    "1",
    "Task nạp model PyTorch (sentiment, embed, advisory) — chạy lần lượt trên "
    "máy 8 GB, MVP_DESIGN 3.1",
)

# (dag_id, giây chờ tối đa) — trigger + chờ success, theo thứ tự dữ liệu chảy:
# nến → tin → sentiment → embed (embed tạo collection Chroma mà monitor đọc
# bằng get_collection(create=False)).
TRIGGER_ORDER = (
    ("binance_ohlcv_hourly_sync", 900),
    ("telegram_realtime_sync", 900),
    ("dag_sentiment_pipeline", 1800),
    ("dag_embed_messages", 1800),
)
# Chạy theo lịch (advisory :35, evaluator :50, monitor */15, ledger 00:30) —
# trigger tay advisory tạo mốc as_of lệch giờ → chỉ unpause.
UNPAUSE_ONLY = ("dag_advisory", "dag_evaluator", "dag_monitor", "dag_ledger_daily")

# analyze_confluence đọc 200 nến mỗi khung (BACKFILL_DAYS_DEFAULT = 250, diễn
# tập 2026-11-21) → mọi cặp phải có >= 200 nến, kể cả 1d.
MIN_CANDLES = 200
N_PAIRS = 20  # 5 coin x 4 khung (data_pipeline/binance/ohlcv_pipeline.py)

# Đối chiếu Binance TRONG container airflow: prod không mount scripts/, nên gọi
# thẳng module (chỉ SELECT ohlcv + klines public).
RECONCILE_PY = """
import asyncio, json
from binance import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from rag.config import get_db_dsn
from data_pipeline.binance.ohlcv_pipeline import COINS, TIMEFRAMES
from data_pipeline.binance.reconcile import scan, summarize
async def main():
    e = create_async_engine(get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1))
    c = await AsyncClient.create()
    try:
        r = await scan(e, c, COINS, TIMEFRAMES)
    finally:
        await c.close_connection()
        await e.dispose()
    print("RECONCILE " + json.dumps(summarize(r)))
asyncio.run(main())
"""
BACKFILL_PY = (
    "import asyncio; from data_pipeline.binance.ohlcv_pipeline import backfill_all; "
    "asyncio.run(backfill_all())"
)
N_CHANNELS_PY = (
    "from data_pipeline.telegram.channels import active_usernames; "
    "print(len(active_usernames()))"
)
# CHƯA VERIFY trên EC2: crypto_app không có UPDATE/DELETE trên ohlcv → sửa bằng
# service migrate (superuser), mount thêm scripts/ và thư mục lưu bản hoàn tác.
REPAIR_CMD = (
    "docker compose -f docker-compose.prod.yml run --rm "
    "-v ./scripts:/opt/airflow/scripts:ro "
    "-v ./logs/ohlcv_repair:/opt/airflow/logs/ohlcv_repair "
    "migrate python scripts/manual/reconcile_ohlcv.py repair"
)


class StepError(RuntimeError):
    """Bước sai: dừng, nêu đủ để sửa rồi chạy lại."""


Runner = Callable[[Sequence[str], int], subprocess.CompletedProcess]


def run_cmd(cmd: Sequence[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd), capture_output=True, text=True, timeout=timeout, check=False
    )


def last_json_line(stdout: str):
    """
    Airflow CLI in dòng log INFO ra stdout TRƯỚC JSON → lấy dòng JSON cuối.
    Dòng log CŨNG bắt đầu bằng '[' ("[2026-11-21T03:30:19…] INFO …") → không
    chọn theo ký tự đầu mà thử parse, dòng nào không phải JSON thì bỏ.
    """
    for line in reversed(stdout.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, (list, dict)):
            return data
    raise StepError(f"không thấy JSON trong output: {stdout[-300:]!r}")


class Bootstrap:
    def __init__(
        self,
        root: Path,
        env_file: Path,
        run: Runner = run_cmd,
        names: Names = Names(),
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        out: Callable[[str], None] = None,
    ):
        self.root, self.env_file, self.run = root, env_file, run
        # flush: chạy qua `| tee` thì stdout là pipe → Python đệm theo khối, không
        # thấy tiến độ suốt hàng chục phút (EC2 2026-11-21).
        self.n, self.sleep, self.clock = names, sleep, clock
        self.out = out or (lambda s: print(s, flush=True))

    # ---------------------------------------------------------------- tiện ích
    def sh(self, *cmd: str, timeout: int = 120, what: str = "") -> str:
        r = self.run(cmd, timeout)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout or "").strip()[-600:]
            raise StepError(
                f"{what or ' '.join(cmd[:4])} lỗi (exit {r.returncode}): {tail}"
            )
        return r.stdout

    def compose(self, *args: str, timeout: int = 120) -> str:
        return self.sh(
            "docker",
            "compose",
            "-f",
            COMPOSE_FILE,
            "--env-file",
            str(self.env_file),
            *args,
            timeout=timeout,
            what=f"docker compose {' '.join(args[:2])}",
        )

    def af(self, *args: str, timeout: int = 120) -> str:
        return self.sh("docker", "exec", self.n.airflow, *args, timeout=timeout)

    def airflow_json(self, *args: str, timeout: int = 120):
        return last_json_line(self.af("airflow", *args, "-o", "json", timeout=timeout))

    def psql(self, sql: str) -> List[List[str]]:
        out = self.sh(
            "docker",
            "exec",
            "-e",
            f"Q={sql}",
            self.n.postgres,
            "sh",
            "-c",
            'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" '
            '-tA -F, -c "$Q"',
            what="psql",
        )
        return [line.split(",") for line in out.strip().splitlines() if line]

    def wait(self, what: str, check: Callable[[], bool], timeout: int, every: int = 10):
        deadline = self.clock() + timeout
        while True:
            if check():
                return
            if self.clock() >= deadline:
                raise StepError(f"quá {timeout} giây chờ {what}")
            self.sleep(every)

    # ------------------------------------------------------------------ bước
    def files(self) -> str:
        """File phải có TRƯỚC `up`: bind mount nguồn thiếu → Docker tạo THƯ MỤC rỗng."""
        problems = []
        if not self.env_file.is_file():
            problems.append(f"{self.env_file} (chạy python3 -m deploy.ssm_env .env)")
        session = self.root / "crypto_session_dag_catchup.session"
        if not session.is_file() or session.stat().st_size == 0:
            problems.append(
                f"{session.name} phải là FILE khác rỗng (tài khoản Telegram server)"
            )
        model = self.root / "models/phobert-crypto/best_model/model.safetensors"
        if not model.is_file():
            problems.append(
                f"{model.relative_to(self.root)} (không có trong git — chép tay, so sha256)"
            )
        if not (self.root / "secrets/ledger").is_dir():
            problems.append(
                "thư mục secrets/ledger/ (rỗng được khi LEDGER_PUBLISH=none)"
            )
        # Bind mount airflow GHI vào: thiếu thì Docker tạo thư mục chủ root → uid
        # 50000 trong container không ghi được log → crash lúc khởi động, restart
        # mãi (EC2 2026-11-21: PermissionError '/opt/airflow/logs/scheduler').
        bad_owner = [
            d
            for d in AIRFLOW_WRITE_DIRS
            if not (self.root / d).is_dir()
            or (self.root / d).stat().st_uid != AIRFLOW_UID
        ]
        if bad_owner:
            dirs = " ".join(bad_owner)
            problems.append(
                f"{dirs} phải là thư mục chủ uid {AIRFLOW_UID} (user Airflow trong "
                f"container): sudo install -d -o {AIRFLOW_UID} -g 0 {dirs} && "
                f"sudo chown -R {AIRFLOW_UID}:0 {dirs}"
            )
        if problems:
            raise StepError("thiếu: " + "; ".join(problems))
        self.compose("config", "-q")
        return "đủ file + compose config hợp lệ"

    def up(self) -> str:
        self.compose("up", "-d", "--build", timeout=3600)
        code = self.sh("docker", "wait", self.n.migrate, timeout=900).strip()
        logs = self.sh("docker", "logs", self.n.migrate, timeout=60)
        if code != "0" or "db_roles: check OK" not in logs:
            raise StepError(
                f"migrate exit {code}, thiếu 'db_roles: check OK' — "
                f"xem: docker logs {self.n.migrate}"
            )
        return "migrate exit 0 + db_roles check OK"

    def airflow_ready(self) -> str:
        def ok() -> bool:
            r = self.run(
                (
                    "docker",
                    "exec",
                    self.n.airflow,
                    "airflow",
                    "jobs",
                    "check",
                    "--job-type",
                    "SchedulerJob",
                ),
                60,
            )
            return r.returncode == 0

        self.wait("scheduler Airflow", ok, timeout=600)
        return "scheduler sống"

    def writable(self) -> str:
        """uid 50000 ghi được mọi chỗ cần ghi (EC2 21/11: log + cache model chủ root)."""
        bad = []
        for path in CONTAINER_WRITE_PATHS:
            r = self.run(("docker", "exec", self.n.airflow, "test", "-w", path), 30)
            if r.returncode != 0:
                bad.append(path)
        if bad:
            raise StepError(
                f"container {self.n.airflow} không ghi được {bad} → "
                f"docker exec -u 0 {self.n.airflow} chown -R {AIRFLOW_UID}:0 "
                + " ".join(bad)
            )
        return f"ghi được {len(CONTAINER_WRITE_PATHS)} thư mục"

    def preflight(self) -> str:
        out = self.af("python", "-m", "agent.preflight_env", timeout=180)
        return out.strip().splitlines()[-1] if out.strip() else "OK"

    def import_errors(self) -> str:
        errs = self.airflow_json("dags", "list-import-errors")
        if errs:
            raise StepError(f"DAG import lỗi: {errs}")
        return "không có lỗi import DAG"

    def torch(self) -> str:
        # Image arm64 build dưới QEMU, CHƯA chạy torch trên ARM thật (checklist §0).
        out = self.af(
            "python",
            "-c",
            "import torch, sentence_transformers; print(torch.__version__)",
            timeout=300,
        )
        return f"torch {out.strip()}"

    def pool(self) -> str:
        name, slots, desc = POOL
        self.af("airflow", "pools", "set", name, slots, desc)
        pools = {p["pool"]: p for p in self.airflow_json("pools", "list")}
        if name not in pools or str(pools[name]["slots"]) != slots:
            raise StepError(f"pool {name} không có / sai slots: {pools.get(name)}")
        return f"pool {name} = {slots} slot"

    def candles(self) -> dict:
        rows = self.psql("SELECT coin, timeframe, count(*) FROM ohlcv GROUP BY 1, 2")
        return {(c, tf): int(n) for c, tf, n in rows}

    def ohlcv(self) -> str:
        counts = self.candles()
        short = len(counts) < N_PAIRS or min(counts.values()) < MIN_CANDLES
        note = "đã đủ nến, không backfill"
        if short:
            self.af("python", "-c", BACKFILL_PY, timeout=1800)
            counts = self.candles()
            note = "backfill xong"
        if len(counts) < N_PAIRS or min(counts.values()) < MIN_CANDLES:
            raise StepError(
                f"sau backfill vẫn thiếu nến: {len(counts)} cặp, ít nhất {min(counts.values(), default=0)}"
            )
        out = self.af("python", "-c", RECONCILE_PY, timeout=1800)
        line = next(
            (ln for ln in out.splitlines() if ln.startswith("RECONCILE ")), None
        )
        if line is None:
            raise StepError(f"không đọc được kết quả đối chiếu: {out[-300:]!r}")
        summary = json.loads(line[len("RECONCILE ") :])
        if any(summary.values()):
            raise StepError(
                f"nến lệch Binance {summary} → sửa: {REPAIR_CMD} (CHƯA VERIFY lệnh này "
                "trên EC2), rồi chạy lại bootstrap"
            )
        return f"{note}; {len(counts)} cặp, ít nhất {min(counts.values())} nến; khớp Binance"

    def unpause(self, dag_id: str) -> None:
        self.af("airflow", "dags", "unpause", dag_id)
        dags = {d["dag_id"]: d for d in self.airflow_json("dags", "list")}
        if dag_id not in dags:
            raise StepError(f"không có DAG {dag_id}")
        if str(dags[dag_id]["paused"]).lower() != "false":
            raise StepError(f"{dag_id} vẫn paused sau unpause")

    def runs(self, dag_id: str) -> list:
        return self.airflow_json("dags", "list-runs", "-d", dag_id)

    def trigger_and_wait(self, dag_id: str, timeout: int) -> str:
        self.unpause(dag_id)
        if any(r["state"] == "success" for r in self.runs(dag_id)):
            return f"{dag_id}: đã có lượt success, không trigger lại"
        run_id = self.airflow_json("dags", "trigger", dag_id)[0]["dag_run_id"]
        state = {"v": "queued"}

        def done() -> bool:
            for r in self.runs(dag_id):
                if r["run_id"] == run_id:
                    state["v"] = r["state"]
            if state["v"] == "failed":
                raise StepError(
                    f"{dag_id} {run_id} failed — xem log task trong Airflow UI"
                )
            return state["v"] == "success"

        self.wait(f"{dag_id} {run_id}", done, timeout=timeout, every=15)
        return f"{dag_id}: {run_id} success"

    def channels(self) -> str:
        expected = int(self.af("python", "-c", N_CHANNELS_PY).strip().splitlines()[-1])
        ((total, ok),) = [
            (int(t), int(o))
            for t, o in self.psql(
                "SELECT count(*), count(*) FILTER (WHERE ok) FROM telegram_channel_state"
            )
        ]
        if total != expected or ok != expected:
            bad = self.psql(
                "SELECT channel_name, left(detail, 120) FROM telegram_channel_state "
                "WHERE NOT ok ORDER BY 1"
            )
            raise StepError(
                f"telegram_channel_state: {total} dòng, {ok} ok, cần {expected}; "
                f"kênh lỗi: {bad} (tài khoản server đọc được kênh chưa? sai username?)"
            )
        return f"{expected}/{expected} kênh ok"

    def dags(self) -> str:
        done = []
        for dag_id, timeout in TRIGGER_ORDER:
            self.out(f"      {self.trigger_and_wait(dag_id, timeout)}")
            if dag_id == "telegram_realtime_sync":
                self.out(f"      {self.channels()}")
            done.append(dag_id)
        for dag_id in UNPAUSE_ONLY:
            self.unpause(dag_id)
        return f"{len(done)} DAG có lượt success, {len(UNPAUSE_ONLY)} DAG bật theo lịch"

    # ------------------------------------------------------------------ chạy
    def steps(self, skip_up: bool):
        # --skip-up: stack đã chạy (vd diễn tập trên stack dev, không có .env prod)
        # → bỏ kiểm file/compose prod và bước up.
        steps = (
            []
            if skip_up
            else [("File + cấu hình", self.files), ("up + migrate", self.up)]
        )
        steps += [
            ("Airflow sẵn sàng", self.airflow_ready),
            ("Quyền ghi trong container", self.writable),
            ("preflight_env", self.preflight),
            ("Import DAG", self.import_errors),
            ("torch trong image", self.torch),
            ("Pool ml_models", self.pool),
            ("Nến: backfill + đối chiếu Binance", self.ohlcv),
            ("Bật DAG theo thứ tự", self.dags),
        ]
        return steps

    def run_all(self, skip_up: bool = False) -> int:
        steps = self.steps(skip_up)
        for i, (name, fn) in enumerate(steps, 1):
            self.out(f"[{i}/{len(steps)}] {name} ...")
            try:
                self.out(f"      OK  {fn()}")
            except StepError as e:
                self.out(f"      LỖI {e}")
                self.out("Dừng. Sửa rồi chạy lại (bước đã xong sẽ được bỏ qua).")
                return 1
        self.out(
            "XONG. Kiểm tiếp bằng mắt (checklist 14 §6): lượt dag_advisory HH:35 đầu "
            "tiên, dag_monitor xanh, 00:30 UTC hôm sau có ledger."
        )
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--env-file", required=True, type=Path)
    p.add_argument(
        "--skip-up", action="store_true", help="stack đã chạy (diễn tập trên dev)"
    )
    p.add_argument("--root", type=Path, default=Path.cwd())
    a = p.parse_args(argv)
    return Bootstrap(a.root.resolve(), a.env_file).run_all(skip_up=a.skip_up)


if __name__ == "__main__":
    sys.exit(main())
