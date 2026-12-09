"""Qo'shiq matnini ElevenLabs Music orqali vokal bilan audio qo'shiqqa aylantirish."""

import os
import re

import httpx

from songwriter import Song

MUSIC_URL = "https://api.elevenlabs.io/v1/music"
MUSIC_MODEL = os.getenv("ELEVENLABS_MUSIC_MODEL", "music_v2_5")
MAX_TOTAL_MS = 180_000  # qo'shiq uzunligi chegarasi (narxni nazorat qilish uchun)


class SingError(Exception):
    """Foydalanuvchiga ko'rsatiladigan xato."""


def is_enabled() -> bool:
    return bool(os.getenv("ELEVENLABS_API_KEY"))


def _bpm(song: Song) -> int:
    for text in [*song.music_styles, song.meta]:
        m = re.search(r"(\d{2,3})\s*bpm", text, re.IGNORECASE)
        if m and 50 <= int(m.group(1)) <= 200:
            return int(m.group(1))
    return 100


def _section_ms(lines: int, bpm: int, bars_per_line: float) -> int:
    if lines <= 1:  # intro/outro, asosan cholg'u
        ms = 8_000
    else:
        ms = int(lines * bars_per_line * 4 * 60_000 / bpm)
    return max(3_000, min(120_000, ms))


def build_composition_plan(song: Song, genre: str) -> dict:
    bpm = _bpm(song)
    # Rapda bitta satr = bitta takt; boshqa janrlarda satr odatda 2 takt kuylanadi.
    bars_per_line = 1.0 if genre == "rap" else 2.0
    if bpm >= 130 and genre == "rap":  # trap half-time
        bars_per_line = 0.5

    durations = [_section_ms(len(s["lines"]), bpm, bars_per_line) for s in song.sections]
    total = sum(durations)
    if total > MAX_TOTAL_MS:
        k = MAX_TOTAL_MS / total
        durations = [max(3_000, int(d * k)) for d in durations]

    styles = song.music_styles[:8]
    negative = song.negative_styles[:6]
    chunks = []
    for sec, ms in zip(song.sections, durations):
        lines = [line[:200] for line in sec["lines"][:30]]
        chunks.append(
            {
                "text": f"[{sec['name'][:90]}]\n" + "\n".join(lines),
                "duration_ms": ms,
                "positive_styles": styles,
                "negative_styles": negative,
            }
        )
    return {"chunks": chunks[:30]}


async def sing(song: Song, genre: str) -> bytes:
    key = os.getenv("ELEVENLABS_API_KEY")
    if not key:
        raise SingError("ELEVENLABS_API_KEY sozlanmagan.")

    plan = build_composition_plan(song, genre)
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=20.0)) as client:
        for attempt in range(2):
            try:
                resp = await client.post(
                    MUSIC_URL,
                    params={"output_format": "mp3_44100_128"},
                    headers={"xi-api-key": key},
                    json={"composition_plan": plan, "model_id": MUSIC_MODEL},
                )
            except httpx.TimeoutException as e:
                raise SingError("Musiqa yaratish juda uzoq davom etdi, qayta urinib ko'ring.") from e
            except httpx.HTTPError as e:
                raise SingError("ElevenLabs bilan aloqa yo'q.") from e

            if resp.status_code == 200:
                return resp.content

            detail = _detail(resp)
            suggestion = (detail.get("data") or {}).get("composition_plan_suggestion")
            if detail.get("status") == "bad_composition_plan" and suggestion and attempt == 0:
                plan = suggestion  # ElevenLabs taklif qilgan xavfsiz variant bilan qayta urinamiz
                continue
            raise SingError(_human_error(resp.status_code, detail))
    raise SingError("Audio yaratib bo'lmadi.")


def _detail(resp: httpx.Response) -> dict:
    try:
        detail = resp.json().get("detail")
    except ValueError:
        return {}
    return detail if isinstance(detail, dict) else {"message": str(detail)}


def _human_error(status: int, detail: dict) -> str:
    if detail.get("status") == "missing_permissions":
        return (
            "ElevenLabs kalitida Music ruxsati (music_generation) yoqilmagan. "
            "elevenlabs.io/app/api/api-keys sahifasida kalitni tahrirlab, Music ni yoqing."
        )
    if status == 401:
        return "ElevenLabs API kaliti noto'g'ri."
    if status in (402, 403):
        return "ElevenLabs: Music API uchun pullik tarif yoki yetarli kredit kerak."
    if status == 429:
        return "ElevenLabs: so'rovlar ko'p, birozdan keyin urinib ko'ring."
    if detail.get("status") in ("bad_prompt", "bad_composition_plan"):
        return "ElevenLabs bu matnni qabul qilmadi. 🔁 Boshqa variant bilan urinib ko'ring."
    msg = detail.get("message") or detail.get("status") or ""
    return f"ElevenLabs xatosi ({status}) {msg}".strip()
