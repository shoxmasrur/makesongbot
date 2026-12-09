"""Telegram xabarni qayta yuborsa (webhook javobi kechiksa), qo'shiqni ikki marta yozmaslik.

Upstash Redis (bepul) sozlangan bo'lsa ishlatiladi: UPSTASH_REDIS_REST_URL va
UPSTASH_REDIS_REST_TOKEN. Aks holda faqat xotiradagi (bitta nusxa uchun) tekshiruv.
"""

import os

import httpx

_seen_local: set[int] = set()


async def first_time(update_id: int) -> bool:
    """update_id ni birinchi marta ko'rayotgan bo'lsak True qaytaradi."""
    url = os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL")
    token = os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")
    if url and token:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                r = await client.post(
                    url.rstrip("/"),
                    headers={"Authorization": f"Bearer {token}"},
                    json=["SET", f"makesong:upd:{update_id}", "1", "NX", "EX", "86400"],
                )
            return r.json().get("result") == "OK"
        except (httpx.HTTPError, ValueError):
            pass  # Redis ishlamasa, xotiradagi tekshiruvga o'tamiz
    if update_id in _seen_local:
        return False
    _seen_local.add(update_id)
    if len(_seen_local) > 5000:
        _seen_local.clear()
    return True
