"""
agent/db_roles.py

Lớp 2 của sổ append-only (lớp 1: trigger trong data_pipeline/models.py; lớp 3:
hash ngày công bố ngoài): mỗi tiến trình kết nối Postgres bằng role CHỈ có
quyền nó cần (2026-11-20, bộ deploy phần 2).

    role          dùng bởi                         được làm
    crypto_app    DAG Airflow (POSTGRES_USER)      5 bảng sổ: SELECT + INSERT;
                                                   bảng dữ liệu: theo MATRIX
    bot_rw        bot Telegram                     đọc 3 bảng sổ; ghi 5 bảng bot;
                                                   testnet_wallets THEO CỘT (không cột key)
    trader_rw     trader testnet B9 + CLI ví       đọc signal_log/advisories; ghi 4 bảng
                                                   testnet_* + nhịp; không đụng sổ
    airflow_meta  metadata Airflow (airflow_db)    owner airflow_db; KHÔNG vào DB nghiệp vụ

Superuser của image Postgres (POSTGRES_USER trong .env) chỉ còn ở container
postgres và service `migrate` (alembic + module này). Container airflow/bot
không có mật khẩu của nó → code app có lỗi hay bị chèn cũng không leo quyền.

Vì sao trigger thôi chưa đủ: owner bảng tắt được trigger (ALTER TABLE ...
DISABLE TRIGGER), superuser thì thêm SET session_replication_role = replica.
Role không phải owner bị chặn ở bước kiểm quyền, TRƯỚC khi trigger chạy — kể
cả `UPDATE ... WHERE false` (0 dòng, trigger FOR EACH ROW không bao giờ chạy).

MATRIX là nguồn duy nhất: apply() thu hồi hết rồi cấp ĐÚNG ma trận, rồi so lại
quyền THỰC TẾ (has_*_privilege — tính cả quyền thừa hưởng từ PUBLIC và từ role
khác) trước khi commit; lệch → rollback. Bảng có trong DB mà không có trong
MATRIX → raise: migration thêm bảng thì phải quyết quyền cho bảng đó.

Quyền THEO CỘT (COLUMN_MATRIX, 2026-12-05) chỉ dùng khi một role cần một phần
bảng: bot đọc/bật tắt ví nhưng không được đọc cột key đã mã hoá. check() so
has_column_privilege trên MỌI cột của MỌI bảng cho mọi role → quyền cột cấp tay
ở đâu cũng bị bắt. Hai tính chất Postgres mà thiết kế dựa vào được kiểm trên DB
thật (tests/integration/test_db_roles.py), không suy từ tài liệu:
has_table_privilege SAI khi role chỉ có quyền cột; REVOKE ALL ON ALL TABLES thu
hồi cả quyền cột.

Mật khẩu gửi lên server dạng SCRAM-SHA-256 đã băm (như \\password của psql),
không ở dạng rõ trong câu lệnh → log Postgres / pg_stat_activity không lộ.

Chạy (prod: service `migrate` của docker-compose.prod.yml, ngay sau alembic):
    python -m agent.db_roles apply   # cần APP_DB_PASSWORD, BOT_DB_PASSWORD,
                                     # TRADER_DB_PASSWORD, AIRFLOW_DB_PASSWORD
    python -m agent.db_roles check   # chỉ đọc
Kết nối bằng POSTGRES_* (phải là superuser) qua rag.config.get_db_dsn().
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import re
import sys
from dataclasses import dataclass, fields
from typing import Mapping

import asyncpg

from rag.config import get_db_dsn

# Tên cố định trong docker-compose.prod.yml (SQL_ALCHEMY_CONN, POSTGRES_MULTIPLE_DATABASES)
# và scripts/init-multi-db.sh tạo lúc volume rỗng; tests/unit/test_compose_prod.py kiểm khớp.
AIRFLOW_DB = "airflow_db"


@dataclass(frozen=True)
class RoleNames:
    app: str
    bot: str
    trader: str
    airflow: str

    def items(self) -> list[tuple[str, str]]:
        return [(f.name, getattr(self, f.name)) for f in fields(self)]

    def data_roles(self) -> list[str]:
        """Role vào DB nghiệp vụ, theo thứ tự cột của MATRIX."""
        return [getattr(self, k) for k in DATA_KINDS]


# Thứ tự = thứ tự 3 tập quyền trong mỗi dòng MATRIX. airflow_meta không vào DB nghiệp vụ.
DATA_KINDS = ("app", "bot", "trader")

PROD_ROLES = RoleNames(
    app="crypto_app", bot="bot_rw", trader="trader_rw", airflow="airflow_meta"
)

PASSWORD_ENV = {
    "app": "APP_DB_PASSWORD",
    "bot": "BOT_DB_PASSWORD",
    "trader": "TRADER_DB_PASSWORD",
    "airflow": "AIRFLOW_DB_PASSWORD",
}

NONE: frozenset[str] = frozenset()
R = frozenset({"SELECT"})
RI = frozenset({"SELECT", "INSERT"})
RIU = frozenset({"SELECT", "INSERT", "UPDATE"})

LEDGER_TABLES = (
    "signal_log",
    "advisories",
    "signal_outcomes",
    "signal_corrections",
    "ledger_days",
)

# bảng → (quyền crypto_app, quyền bot_rw, quyền trader_rw) theo DATA_KINDS.
# airflow_meta: không bảng nào ở đây.
# Kiểm kê 2026-11-20 từ code thật (grep INSERT/UPDATE/DELETE + gán thuộc tính ORM);
# cột trader 2026-12-05 từ trader/store.py + trader/vi.py, đo lại bằng chính code
# trader chạy dưới role trader (tests/integration/test_db_roles.py).
# Không ai cần DELETE/TRUNCATE; sửa tay (scripts/manual/reconcile_ohlcv.py) đi
# bằng superuser, có chủ đích.
MATRIX: dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]] = {
    # sổ — chỉ thêm. ledger_export đọc cả 5 bảng; bot /ketqua đọc 3 bảng.
    # trader: chỉ đọc tín hiệu đã gửi người dùng (store.undecided_signals).
    "signal_log": (RI, R, R),
    "advisories": (RI, R, R),
    "signal_outcomes": (RI, R, NONE),
    "signal_corrections": (RI, NONE, NONE),
    "ledger_days": (RI, NONE, NONE),
    # UPDATE: nlp/sentiment_pipeline ghi nhãn vào tin đã có
    "telegram_messages": (RIU, NONE, NONE),
    # nlp/engagement_weighting đọc credibility; không code nào ghi
    "telegram_channels": (R, NONE, NONE),
    # evaluator chấm kết quả từ nến → app không được sửa nến (chỉ ON CONFLICT DO NOTHING)
    "ohlcv": (RI, NONE, NONE),
    # indicator_pipeline: ON CONFLICT DO UPDATE
    "technical_indicators": (RIU, NONE, NONE),
    "monitor_state": (RIU, NONE, NONE),
    # dag telegram_realtime_sync: mốc kênh mới + trạng thái lỗi (ON CONFLICT DO UPDATE)
    "telegram_channel_state": (RIU, NONE, NONE),
    # bot_users là dữ liệu cá nhân: phía Airflow không đọc
    "bot_users": (NONE, RIU, NONE),
    "bot_push_cursor": (NONE, RIU, NONE),
    # /gopy (2026-11-21): UPDATE để ghi forwarded_at; chứa nội dung người dùng
    # viết → Airflow không đọc
    "bot_feedback": (NONE, RIU, NONE),
    # đếm lượt lệnh: chỉ thêm; báo cáo tuần đọc bằng superuser cho tới khi có job riêng
    "bot_command_log": (NONE, RI, NONE),
    # dag_monitor đọc nhịp bot + trader; trader ghi dòng của nó (store.record_heartbeat).
    # Quyền theo BẢNG: trader về kỹ thuật sửa được dòng `push` của bot (Postgres
    # không chặn theo dòng nếu không bật RLS) — chấp nhận, code trader chỉ ghi
    # dòng BOT_HEARTBEAT_TRADER (D-2026-12-05a, file 19).
    "bot_heartbeat": (R, RIU, RIU),
    # trader testnet B9. testnet_wallets chứa key ĐÃ MÃ HOÁ: trader đọc để ký lệnh,
    # `trader.vi them` thêm ví, bat/tat đổi autotrade. bot_rw: THEO CỘT
    # (COLUMN_MATRIX). Airflow chưa đọc (niêm phong ngày: cấp SELECT khi có code).
    "testnet_wallets": (NONE, NONE, RIU),
    # trạng thái lệnh đổi qua các bước (opening → open → closed): cần UPDATE
    "testnet_trades": (NONE, R, RIU),
    # nhật ký từng bước: CHỈ thêm. bot ghi event bật/tắt từ /autotrade.
    "testnet_events": (NONE, RI, RI),
    "testnet_balance_snapshots": (NONE, R, RI),
}

# (kind, bảng) → {quyền: các cột}. Chỉ khi role cần MỘT PHẦN bảng; quyền đã có
# ở mức bảng trong MATRIX thì không ghi lại ở đây (unit test kiểm).
# bot_rw trên testnet_wallets: /vi_ds đọc tên + trạng thái, /autotrade bật/tắt.
# KHÔNG có api_key_enc / private_key_enc: bot không bao giờ giữ key ví.
COLUMN_MATRIX: dict[tuple[str, str], dict[str, frozenset[str]]] = {
    ("bot", "testnet_wallets"): {
        "SELECT": frozenset(
            {"id", "name", "key_tail", "is_public", "autotrade", "disabled_reason"}
        ),
        "UPDATE": frozenset({"autotrade", "disabled_reason"}),
    },
}

# Có khi dựng bằng alembic, không có khi create_all (DB test). Không role nào chạm.
OPTIONAL_TABLES = frozenset({"alembic_version"})

TABLE_PRIVS = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
)
# Postgres chỉ có 4 quyền cấp được theo cột (GRANT ... (cột) ON TABLE).
COL_PRIVS = ("SELECT", "INSERT", "UPDATE", "REFERENCES")
SEQ_PRIVS = ("USAGE", "SELECT", "UPDATE")
DB_PRIVS = ("CONNECT", "CREATE", "TEMPORARY")
ROLE_FLAGS = (
    "rolsuper",
    "rolcreatedb",
    "rolcreaterole",
    "rolreplication",
    "rolbypassrls",
)

# get_db_dsn() và AIRFLOW__DATABASE__SQL_ALCHEMY_CONN ghép mật khẩu vào URL KHÔNG
# mã hóa → @ : / # % làm hỏng DSN. `openssl rand -hex 32` cho 64 ký tự hợp lệ.
_PASSWORD_RE = re.compile(r"[A-Za-z0-9_-]{32,}")

_RELKIND_TABLE = "('r', 'p', 'v', 'm', 'f')"


# --------------------------------------------------------------------------
# Mật khẩu
# --------------------------------------------------------------------------


def validate_passwords(passwords: Mapping[str, str]) -> None:
    """Không bao giờ in giá trị — chỉ tên biến env."""
    bad = [
        var
        for kind, var in PASSWORD_ENV.items()
        if not _PASSWORD_RE.fullmatch(passwords.get(kind) or "")
    ]
    if bad:
        raise RuntimeError(
            "Mật khẩu role DB thiếu hoặc sai dạng (cần >= 32 ký tự [A-Za-z0-9_-], "
            f"vd `openssl rand -hex 32`): {', '.join(bad)}"
        )
    if len({passwords[k] for k in PASSWORD_ENV}) != len(PASSWORD_ENV):
        raise RuntimeError(
            f"{', '.join(PASSWORD_ENV.values())} phải là {len(PASSWORD_ENV)} "
            "mật khẩu KHÁC nhau"
        )


def passwords_from_env() -> dict[str, str]:
    values = {k: (os.environ.get(v) or "").strip() for k, v in PASSWORD_ENV.items()}
    validate_passwords(values)
    return values


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def scram_sha256(
    password: str, salt: bytes | None = None, iterations: int = 4096
) -> str:
    """
    Verifier SCRAM-SHA-256 đúng định dạng Postgres lưu trong pg_authid
    (RFC 5802/7677): SCRAM-SHA-256$<iter>:<salt>$<StoredKey>:<ServerKey>.
    Postgres nhận chuỗi đã băm này nguyên dạng trong ALTER ROLE ... PASSWORD.
    Mật khẩu chỉ gồm ASCII (validate_passwords) → không cần SASLprep.
    Bằng chứng đúng: apply() đăng nhập lại bằng mật khẩu rõ sau khi đặt.
    """
    salt = salt if salt is not None else os.urandom(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    return (
        f"SCRAM-SHA-256${iterations}:{_b64(salt)}"
        f"${_b64(stored_key)}:{_b64(server_key)}"
    )


def _ident(name: str) -> str:
    """Trích identifier Postgres (= quote_ident): tên role/bảng/DB trong DDL."""
    return '"' + name.replace('"', '""') + '"'


# --------------------------------------------------------------------------
# Đọc catalog
# --------------------------------------------------------------------------


async def _require_superuser(conn: asyncpg.Connection) -> None:
    row = await conn.fetchrow(
        "SELECT current_user AS u, rolsuper FROM pg_roles WHERE rolname = current_user"
    )
    if not row["rolsuper"]:
        raise RuntimeError(
            f"db_roles phải chạy bằng superuser (POSTGRES_USER của image), "
            f"đang là {row['u']!r}"
        )


async def _table_errors(conn: asyncpg.Connection) -> list[str]:
    rows = await conn.fetch(
        "SELECT c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE n.nspname = 'public' AND c.relkind IN {_RELKIND_TABLE}"
    )
    tables = {r["relname"] for r in rows}
    errors = []
    extra = sorted(tables - set(MATRIX) - OPTIONAL_TABLES)
    missing = sorted(set(MATRIX) - tables)
    if extra:
        errors.append(
            f"bảng chưa có trong agent.db_roles.MATRIX: {extra} "
            "(migration mới thêm bảng → quyết quyền cho nó trong MATRIX)"
        )
    if missing:
        errors.append(
            f"MATRIX có mà DB không có: {missing} (chưa alembic upgrade head?)"
        )
    return errors


async def _sequences(conn: asyncpg.Connection) -> dict[str, str | None]:
    """sequence → bảng sở hữu (cột serial 'a' / identity 'i'); None nếu đứng riêng."""
    rows = await conn.fetch(
        "SELECT s.relname AS seq, t.relname AS tbl "
        "FROM pg_class s JOIN pg_namespace n ON n.oid = s.relnamespace "
        "LEFT JOIN pg_depend d ON d.objid = s.oid "
        "  AND d.classid = 'pg_class'::regclass "
        "  AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') "
        "LEFT JOIN pg_class t ON t.oid = d.refobjid "
        "WHERE n.nspname = 'public' AND s.relkind = 'S'"
    )
    return {r["seq"]: r["tbl"] for r in rows}


def _want_table(names: RoleNames) -> dict[tuple[str, str], frozenset[str]]:
    want: dict[tuple[str, str], frozenset[str]] = {}
    for table, privs in MATRIX.items():
        for role, p in zip(names.data_roles(), privs, strict=True):
            want[(role, table)] = p
    return want


def _want_columns(
    names: RoleNames,
) -> dict[tuple[str, str], dict[str, frozenset[str]]]:
    """(role, bảng) → {quyền: cột} — chỉ phần cấp THEO CỘT."""
    return {
        (getattr(names, kind), table): cols
        for (kind, table), cols in COLUMN_MATRIX.items()
    }


def _col_expected(
    want: dict, want_cols: dict, role: str, table: str, col: str, priv: str
) -> bool:
    """has_column_privilege ĐÚNG khi có quyền mức bảng HOẶC quyền trên đúng cột."""
    if priv in want.get((role, table), NONE):
        return True
    return col in want_cols.get((role, table), {}).get(priv, NONE)


# --------------------------------------------------------------------------
# Kiểm (chỉ đọc)
# --------------------------------------------------------------------------


async def _check(
    conn: asyncpg.Connection, names: RoleNames, airflow_db: str
) -> list[str]:
    errors = await _table_errors(conn)
    roles = [r for _, r in names.items()]

    rows = await conn.fetch(
        f"SELECT rolname, rolcanlogin, {', '.join(ROLE_FLAGS)} FROM pg_roles "
        "WHERE rolname = ANY($1::text[])",
        roles,
    )
    found = {r["rolname"]: r for r in rows}
    for role in roles:
        r = found.get(role)
        if r is None:
            errors.append(f"thiếu role {role}")
            continue
        flags = [f for f in ROLE_FLAGS if r[f]]
        if flags or not r["rolcanlogin"]:
            errors.append(f"{role}: thuộc tính sai {flags}, login={r['rolcanlogin']}")
    if len(found) < len(roles):
        return errors  # has_*_privilege với role không tồn tại → lỗi SQL

    for r in await conn.fetch(
        "SELECT m.member::regrole::text AS member, m.roleid::regrole::text AS parent "
        "FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
        "WHERE r.rolname = ANY($1::text[])",
        roles,
    ):
        # vd pg_write_all_data, pg_execute_server_program: vượt mọi GRANT bảng
        errors.append(f"{r['member']} là thành viên role {r['parent']}")

    want = _want_table(names)
    for r in await conn.fetch(
        "SELECT r.rolname, c.relname, p.priv, "
        "       has_table_privilege(r.oid, c.oid, p.priv) AS has "
        "FROM pg_roles r CROSS JOIN pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN unnest($2::text[]) AS p(priv) "
        "WHERE r.rolname = ANY($1::text[]) AND n.nspname = 'public' "
        f"  AND c.relkind IN {_RELKIND_TABLE}",
        roles,
        list(TABLE_PRIVS),
    ):
        exp = r["priv"] in want.get((r["rolname"], r["relname"]), NONE)
        if r["has"] != exp:
            errors.append(
                f"{r['rolname']} {'CÓ' if r['has'] else 'THIẾU'} {r['priv']} "
                f"trên bảng {r['relname']}"
            )

    # Quyền THEO CỘT: mọi cột của mọi bảng, mọi role. has_column_privilege tính
    # cả quyền mức bảng → so với _col_expected (bảng HOẶC cột).
    want_cols = _want_columns(names)
    for r in await conn.fetch(
        "SELECT r.rolname, c.relname, a.attname, p.priv, "
        "       has_column_privilege(r.oid, c.oid, a.attnum, p.priv) AS has "
        "FROM pg_roles r CROSS JOIN pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid "
        "  AND a.attnum > 0 AND NOT a.attisdropped "
        "CROSS JOIN unnest($2::text[]) AS p(priv) "
        "WHERE r.rolname = ANY($1::text[]) AND n.nspname = 'public' "
        f"  AND c.relkind IN {_RELKIND_TABLE}",
        roles,
        list(COL_PRIVS),
    ):
        exp = _col_expected(
            want, want_cols, r["rolname"], r["relname"], r["attname"], r["priv"]
        )
        if r["has"] != exp:
            errors.append(
                f"{r['rolname']} {'CÓ' if r['has'] else 'THIẾU'} {r['priv']} "
                f"trên cột {r['relname']}.{r['attname']}"
            )

    seq_owner = await _sequences(conn)
    for r in await conn.fetch(
        "SELECT r.rolname, c.relname, p.priv, "
        "       has_sequence_privilege(r.oid, c.oid, p.priv) AS has "
        "FROM pg_roles r CROSS JOIN pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN unnest($2::text[]) AS p(priv) "
        "WHERE r.rolname = ANY($1::text[]) AND n.nspname = 'public' "
        "  AND c.relkind = 'S'",
        roles,
        list(SEQ_PRIVS),
    ):
        # USAGE (nextval) đúng khi role được INSERT vào bảng sở hữu sequence;
        # UPDATE (setval) không bao giờ — kéo lùi id là sửa lịch sử.
        table = seq_owner.get(r["relname"])
        exp = r["priv"] == "USAGE" and "INSERT" in want.get((r["rolname"], table), NONE)
        if r["has"] != exp:
            errors.append(
                f"{r['rolname']} {'CÓ' if r['has'] else 'THIẾU'} {r['priv']} "
                f"trên sequence {r['relname']}"
            )

    db = await conn.fetchval("SELECT current_database()")
    for r in await conn.fetch(
        "SELECT r.rolname, d.datname, p.priv, "
        "       has_database_privilege(r.oid, d.oid, p.priv) AS has "
        "FROM pg_roles r CROSS JOIN pg_database d "
        "CROSS JOIN unnest($3::text[]) AS p(priv) "
        "WHERE r.rolname = ANY($1::text[]) AND d.datname = ANY($2::text[])",
        roles,
        [db, airflow_db],
        list(DB_PRIVS),
    ):
        if r["datname"] == db:
            exp = r["priv"] == "CONNECT" and r["rolname"] in names.data_roles()
        else:
            exp = r["rolname"] == names.airflow  # owner: đủ cả 3
        if r["has"] != exp:
            errors.append(
                f"{r['rolname']} {'CÓ' if r['has'] else 'THIẾU'} {r['priv']} "
                f"trên database {r['datname']}"
            )

    for role in roles:
        if await conn.fetchval(
            "SELECT has_schema_privilege($1, 'public', 'CREATE')", role
        ):
            errors.append(f"{role} CÓ CREATE trên schema public của {db}")
    for role in names.data_roles():
        if not await conn.fetchval(
            "SELECT has_schema_privilege($1, 'public', 'USAGE')", role
        ):
            errors.append(f"{role} THIẾU USAGE trên schema public của {db}")

    owner = await conn.fetchval(
        "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = $1", airflow_db
    )
    if owner is None:
        errors.append(f"không có database {airflow_db}")
    elif owner != names.airflow:
        errors.append(f"owner của {airflow_db} là {owner}, cần {names.airflow}")
    return errors


async def _airflow_db_errors(
    dsn: str, airflow_role: str, airflow_db: str, *, check_create: bool = True
) -> list[str]:
    """
    Object trong airflow_db phải thuộc airflow_role: Airflow tự migrate metadata
    (ALTER TABLE cần owner). airflow_db dựng TRƯỚC khi tách role (dev local) có
    bảng của superuser → báo, không tự chuyển owner hàng loạt.
    """
    conn = await asyncpg.connect(dsn, database=airflow_db)
    try:
        rows = await conn.fetch(
            "SELECT c.relname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') "
            "  AND pg_get_userbyid(c.relowner) <> $1 ORDER BY 1",
            airflow_role,
        )
        can_create = check_create and await conn.fetchval(
            "SELECT has_schema_privilege($1, 'public', 'CREATE')", airflow_role
        )
    finally:
        await conn.close()
    errors = []
    if rows:
        sample = [r["relname"] for r in rows[:5]]
        errors.append(
            f"{airflow_db} có {len(rows)} object không thuộc {airflow_role} (vd {sample}): "
            "DB dựng trước khi tách role → chuyển owner hoặc dựng airflow_db mới"
        )
    if check_create and not can_create:
        errors.append(
            f"{airflow_role} THIẾU CREATE trên schema public của {airflow_db}"
        )
    return errors


async def check(
    dsn: str, *, names: RoleNames = PROD_ROLES, airflow_db: str = AIRFLOW_DB
) -> list[str]:
    """Danh sách lệch so với MATRIX (rỗng = đúng). Chỉ đọc."""
    conn = await asyncpg.connect(dsn)
    try:
        await _require_superuser(conn)
        errors = await _check(conn, names, airflow_db)
    finally:
        await conn.close()
    return errors + await _airflow_db_errors(dsn, names.airflow, airflow_db)


# --------------------------------------------------------------------------
# Cấp quyền
# --------------------------------------------------------------------------


async def _ensure_role(conn: asyncpg.Connection, role: str, password: str) -> None:
    if not await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
        await conn.execute(f"CREATE ROLE {_ident(role)}")
    # Đặt lại MỌI thuộc tính mỗi lần: role có sẵn mà ai đó đã nâng quyền → hạ về.
    await conn.execute(
        f"ALTER ROLE {_ident(role)} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
        f"NOREPLICATION NOBYPASSRLS INHERIT PASSWORD '{scram_sha256(password)}'"
    )
    for r in await conn.fetch(
        "SELECT m.roleid::regrole::text AS parent FROM pg_auth_members m "
        "WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = $1)",
        role,
    ):
        await conn.execute(f"REVOKE {r['parent']} FROM {_ident(role)}")


async def _grant(conn: asyncpg.Connection, names: RoleNames, airflow_db: str) -> None:
    db = await conn.fetchval("SELECT current_database()")
    af = _ident(names.airflow)
    data = ", ".join(_ident(r) for r in names.data_roles())
    everyone = f"PUBLIC, {data}, {af}"

    # DB nghiệp vụ: mặc định PUBLIC có CONNECT + TEMPORARY → chỉ app/bot/trader vào được.
    await conn.execute(f"REVOKE ALL ON DATABASE {_ident(db)} FROM {everyone}")
    await conn.execute(f"GRANT CONNECT ON DATABASE {_ident(db)} TO {data}")
    await conn.execute(f"REVOKE CREATE ON SCHEMA public FROM {everyone}")
    await conn.execute(f"GRANT USAGE ON SCHEMA public TO {data}")

    # Thu hồi hết rồi cấp đúng ma trận → chạy lại bao nhiêu lần cũng ra cùng trạng thái.
    # REVOKE ALL mức bảng thu hồi cả quyền theo cột (kiểm trên DB thật:
    # test_quyen_cot_cap_tay_bi_check_bat_va_apply_thu_hoi).
    await conn.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {everyone}")
    await conn.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {everyone}")
    want = _want_table(names)
    for (role, table), privs in want.items():
        if privs:
            await conn.execute(
                f"GRANT {', '.join(sorted(privs))} ON TABLE public.{_ident(table)} "
                f"TO {_ident(role)}"
            )
    for (role, table), by_priv in _want_columns(names).items():
        for priv, cols in sorted(by_priv.items()):
            await conn.execute(
                f"GRANT {priv} ({', '.join(_ident(c) for c in sorted(cols))}) "
                f"ON TABLE public.{_ident(table)} TO {_ident(role)}"
            )
    for seq, table in (await _sequences(conn)).items():
        for role in names.data_roles():
            if "INSERT" in want.get((role, table), NONE):
                await conn.execute(
                    f"GRANT USAGE ON SEQUENCE public.{_ident(seq)} TO {_ident(role)}"
                )

    # Metadata Airflow: airflow_meta là owner (PG15: schema public thuộc
    # pg_database_owner → owner DB được CREATE trong đó).
    await conn.execute(f"ALTER DATABASE {_ident(airflow_db)} OWNER TO {af}")
    await conn.execute(
        f"REVOKE ALL ON DATABASE {_ident(airflow_db)} FROM PUBLIC, {data}"
    )


async def _login_errors(
    dsn: str, names: RoleNames, passwords: Mapping[str, str], db: str, airflow_db: str
) -> list[str]:
    """Đăng nhập thật bằng mật khẩu rõ: chứng minh verifier SCRAM + pg_hba đúng."""
    errors = []
    for kind, role in names.items():
        database = airflow_db if kind == "airflow" else db
        try:
            c = await asyncpg.connect(
                dsn, user=role, password=passwords[kind], database=database
            )
        except (asyncpg.PostgresError, OSError) as e:
            errors.append(f"{role} không đăng nhập được {database}: {e}")
        else:
            await c.close()
    return errors


async def apply(
    dsn: str,
    passwords: Mapping[str, str],
    *,
    names: RoleNames = PROD_ROLES,
    airflow_db: str = AIRFLOW_DB,
) -> None:
    """
    Tạo/cập nhật 4 role và cấp đúng MATRIX + COLUMN_MATRIX trong MỘT transaction; kiểm lại
    quyền thực tế trước khi commit, lệch → rollback, không để nửa vời.
    """
    validate_passwords(passwords)
    conn = await asyncpg.connect(dsn)
    try:
        await _require_superuser(conn)
        db = await conn.fetchval("SELECT current_database()")
        if not await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", airflow_db
        ):
            raise RuntimeError(
                f"không có database {airflow_db} (scripts/init-multi-db.sh tạo lúc "
                "volume Postgres còn rỗng)"
            )
        # Kiểm TRƯỚC khi đổi gì: airflow_db có bảng của role khác → dừng sạch.
        # (role có thể chưa tồn tại → chưa kiểm CREATE ở bước này)
        errors = await _airflow_db_errors(
            dsn, names.airflow, airflow_db, check_create=False
        )
        errors += await _table_errors(conn)
        if errors:
            raise RuntimeError("; ".join(errors))
        async with conn.transaction():
            for kind, role in names.items():
                await _ensure_role(conn, role, passwords[kind])
            await _grant(conn, names, airflow_db)
            errors = await _check(conn, names, airflow_db)
            if errors:
                raise RuntimeError(
                    "cấp xong vẫn lệch MATRIX (đã rollback): " + "; ".join(errors)
                )
    finally:
        await conn.close()
    errors = await _airflow_db_errors(dsn, names.airflow, airflow_db)
    errors += await _login_errors(dsn, names, passwords, db, airflow_db)
    if errors:
        raise RuntimeError("; ".join(errors))


def main(argv: list[str]) -> int:
    if argv not in (["apply"], ["check"]):
        print("Dùng: python -m agent.db_roles apply|check")
        return 2
    dsn = get_db_dsn()
    if argv == ["apply"]:
        try:
            asyncio.run(apply(dsn, passwords_from_env()))
        except RuntimeError as e:
            print(f"LỖI  {e}")
            return 1
        print(f"db_roles: apply OK ({len(MATRIX)} bảng, {len(PASSWORD_ENV)} role)")
    errors = asyncio.run(check(dsn))
    for e in errors:
        print(f"LỖI  {e}")
    if errors:
        print(f"db_roles: {len(errors)} chỗ lệch MATRIX")
        return 1
    print(
        f"db_roles: check OK ({len(MATRIX)} bảng x {len(PASSWORD_ENV)} role khớp MATRIX)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
