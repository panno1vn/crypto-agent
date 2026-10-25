"""
scripts/manual/retag_coins.py

Nợ #16 (2026-10-24): gắn lại coins_mentioned cho toàn bộ telegram_messages
bằng extract_coins() mới (ranh giới từ + bí danh), rồi đồng bộ Chroma.

Vì sao Chroma phải EMBED LẠI chứ không chỉ sửa metadata: coin nằm trong cả
metadata `coins` lẫn chính text đem embed ("[Coins: BTC, ETH] ...",
rag/enricher.py). Và không dùng upsert đè lên: upsert MERGE metadata — tin
đổi từ "có coin" sang "không coin" thiếu key `coins` (Chroma từ chối mảng
rỗng) nên tag sai cũ ở lại (rag/ingestion.py, test_upsert_khong_xoa_key_cu_
khi_metadata_moi_thieu_key). Cách làm: XÓA id lệch khỏi Chroma, rồi
run_embed_missing() embed lại đúng những tin đó.

Chạy lại an toàn: bước Chroma không dựa vào "tin vừa sửa ở Postgres" mà so
trực tiếp metadata Chroma với Postgres. Script chết giữa chừng thì chạy lại
cùng lệnh.

Trước khi chạy thật: pause telegram_realtime_sync và dag_embed_messages,
backup bảng telegram_messages.

Chạy (từ gốc repo):
    PYTHONPATH=. python scripts/manual/retag_coins.py --dry-run
    PYTHONPATH=. python scripts/manual/retag_coins.py
"""

import argparse
import asyncio
from collections import Counter

import asyncpg
from dotenv import load_dotenv

load_dotenv()

from data_pipeline.logger import get_logger  # noqa: E402
from data_pipeline.telegram.historical_scraper import (  # noqa: E402
    CRYPTO_ENTITIES,
    extract_coins,
)
from rag.config import get_db_dsn  # noqa: E402
from rag.ingestion import chroma_id, run_embed_missing  # noqa: E402
from rag.vector_store import get_collection  # noqa: E402

logger = get_logger(__name__)

_SELECT_SQL = (
    "SELECT channel_name, id, message_text, coins_mentioned FROM telegram_messages"
)
_UPDATE_SQL = (
    "UPDATE telegram_messages SET coins_mentioned = $3 "
    "WHERE channel_name = $1 AND id = $2"
)
_CHROMA_PAGE = 5000


async def retag_postgres(dsn: str, dry_run: bool) -> dict[tuple[str, int], list[str]]:
    """Gắn lại tag ở Postgres. Trả về {(kênh, id): coins mới} của tin có text."""
    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(_SELECT_SQL)
        changes, new_tags = [], {}
        added, removed = Counter(), Counter()
        for r in rows:
            old = list(r["coins_mentioned"] or [])
            new = extract_coins(r["message_text"] or "")
            if r["message_text"] is not None:
                new_tags[(r["channel_name"], r["id"])] = new
            if new != old:
                changes.append((r["channel_name"], r["id"], new))
                added.update(set(new) - set(old))
                removed.update(set(old) - set(new))
        logger.info(f"[RETAG] Postgres: {len(changes)}/{len(rows)} tin đổi tag")
        for coin in CRYPTO_ENTITIES:
            if added[coin] or removed[coin]:
                logger.info(f"[RETAG]   {coin}: +{added[coin]} -{removed[coin]}")
        if changes and not dry_run:
            async with conn.transaction():
                await conn.executemany(_UPDATE_SQL, changes)
            logger.info(f"[RETAG] Postgres: đã UPDATE {len(changes)} tin")
        return new_tags
    finally:
        await conn.close()


def stale_chroma_ids(collection, pg_tags: dict[tuple[str, int], list[str]]):
    """Id Chroma có metadata `coins` khác tag Postgres."""
    expected = {chroma_id(ch, i): coins for (ch, i), coins in pg_tags.items()}
    stale, unknown, offset = [], 0, 0
    while True:
        page = collection.get(include=["metadatas"], limit=_CHROMA_PAGE, offset=offset)
        if not page["ids"]:
            break
        for cid, meta in zip(page["ids"], page["metadatas"]):
            if cid not in expected:
                unknown += 1  # có trong Chroma, không có trong PG: không đụng
            elif list(meta.get("coins") or []) != expected[cid]:
                stale.append(cid)
        offset += len(page["ids"])
    if unknown:
        logger.warning(f"[RETAG] Chroma có {unknown} id không có trong Postgres")
    return stale


async def main(dry_run: bool) -> None:
    dsn = get_db_dsn()
    pg_tags = await retag_postgres(dsn, dry_run)

    collection = get_collection(create=False)
    stale = stale_chroma_ids(collection, pg_tags)
    # Thiếu = có ở PG mà không có ở Chroma. Lần chạy trước chết sau khi XÓA id
    # lệch nhưng trước khi embed lại xong thì các id đó không còn "lệch" mà là
    # "thiếu" — không đếm cái này thì chạy lại sẽ thoát sớm, bỏ quên chúng.
    missing = len(pg_tags) - (collection.count() - len(stale))
    logger.info(
        f"[RETAG] Chroma: {len(stale)}/{collection.count()} id lệch tag so với "
        f"{'tag MỚI (dry-run)' if dry_run else 'Postgres'}; Chroma thiếu "
        f"~{len(pg_tags) - collection.count()} tin so với Postgres"
    )
    if dry_run or (not stale and missing == 0):
        return

    for start in range(0, len(stale), _CHROMA_PAGE):
        collection.delete(ids=stale[start : start + _CHROMA_PAGE])
    logger.info(f"[RETAG] Chroma: đã xóa {len(stale)} id lệch, embed lại {missing}...")
    stats = await run_embed_missing(dsn)

    left = stale_chroma_ids(collection, pg_tags)
    if left or collection.count() != len(pg_tags):
        raise RuntimeError(
            f"Sau khi embed lại: còn {len(left)} id lệch, Chroma "
            f"{collection.count()} != Postgres {len(pg_tags)} — chạy lại script"
        )
    logger.info(f"[RETAG] Xong: {stats}; Chroma = Postgres = {len(pg_tags)}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--dry-run", action="store_true", help="chỉ đếm, không ghi")
    asyncio.run(main(p.parse_args().dry_run))
