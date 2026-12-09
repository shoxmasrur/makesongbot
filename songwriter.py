"""Claude orqali qo'shiq matnini yaratish (tuzilgan JSON ko'rinishida)."""

import json
import logging
import os
import re
from dataclasses import dataclass

import anthropic

from song_skills import build_system_prompt

MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
EFFORT = os.getenv("CLAUDE_EFFORT", "high")

SONG_SCHEMA = {
    "type": "object",
    "properties": {
        "person_name": {"type": "string"},
        "title": {"type": "string"},
        "meta": {"type": "string"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "lines": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "lines"],
                "additionalProperties": False,
            },
        },
        "tip": {"type": "string"},
        "music_styles": {"type": "array", "items": {"type": "string"}},
        "negative_styles": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "person_name", "title", "meta", "sections", "tip", "music_styles", "negative_styles",
    ],
    "additionalProperties": False,
}

_STAGE_DIRECTION = re.compile(
    r"\s*[\(\[]\s*(flow switch|beat drop|drop|solo)[^\)\]]*[\)\]]\s*", re.IGNORECASE
)

_client = anthropic.AsyncAnthropic()


class SongError(Exception):
    """Foydalanuvchiga ko'rsatiladigan xato."""


@dataclass
class Song:
    person_name: str
    title: str
    meta: str
    sections: list[dict]
    tip: str
    music_styles: list[str]
    negative_styles: list[str]

    def to_text(self) -> str:
        parts = [f"🎵 {self.title}\n🎧 {self.meta}"]
        for sec in self.sections:
            parts.append(f"[{sec['name']}]\n" + "\n".join(sec["lines"]))
        parts.append(f"💡 {self.tip}")
        parts.append(
            f"🎼 Uslub: {', '.join(self.music_styles)} | Kerak emas: {', '.join(self.negative_styles)}"
        )
        return "\n\n".join(parts)

    @classmethod
    def from_text(cls, text: str) -> "Song | None":
        """Telegram xabaridagi matndan qo'shiqni tiklaydi (bot holatsiz ishlashi uchun)."""
        title = meta = tip = ""
        styles: list[str] = []
        negative: list[str] = []
        sections: list[dict] = []
        for block in text.strip().split("\n\n"):
            lines = block.split("\n")
            head = lines[0]
            if head.startswith("🎵 "):
                title = head[2:].strip()
                meta = next((ln[2:].strip() for ln in lines if ln.startswith("🎧 ")), "")
            elif head.startswith("💡 "):
                tip = head[2:].strip()
            elif head.startswith("🎼 "):
                m = re.match(r"🎼 Uslub: (.*?) \| Kerak emas: (.*)", head)
                if m:
                    styles = [x.strip() for x in m.group(1).split(",") if x.strip()]
                    negative = [x.strip() for x in m.group(2).split(",") if x.strip()]
            elif head.startswith("[") and head.endswith("]"):
                sections.append({"name": head[1:-1], "lines": [ln for ln in lines[1:] if ln.strip()]})
        if not sections or not styles:
            return None
        return cls("", title, meta, sections, tip, styles, negative)


def _norm(s: str) -> str:
    return re.sub(r"[ʻʼ’‘`´]", "'", s).lower()


def reveal_problems(song: Song) -> list[str]:
    """Ism faqat kulminatsiyada (yakuniy naqarot va outro) aytilishini tekshiradi."""
    name = _norm(song.person_name).strip()
    if len(name) < 2:
        return []
    names = [_norm(s["name"]) for s in song.sections]
    final_idx = max((i for i, n in enumerate(names) if "naqarot" in n), default=len(names) - 2)
    final_idx = max(final_idx, 1)
    problems = []
    if name in _norm(song.title):
        problems.append(f"title contains the name: {song.title}")
    for sec in song.sections[:final_idx]:
        for ln in [sec["name"], *sec["lines"]]:
            if name in _norm(ln):
                problems.append(f"[{sec['name']}] {ln}")
    tail = " ".join(ln for sec in song.sections[final_idx:] for ln in sec["lines"])
    if name not in _norm(tail):
        problems.append("the name never appears in the final chorus / outro")
    return problems


async def _generate(messages: list[dict], genre: str) -> tuple[Song, str]:
    try:
        response = await _client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=build_system_prompt(genre),
            output_config={
                "effort": EFFORT,
                "format": {"type": "json_schema", "schema": SONG_SCHEMA},
            },
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=messages,
        )
    except anthropic.RateLimitError as e:
        raise SongError("Hozir so'rovlar ko'p, birozdan keyin qayta urinib ko'ring.") from e
    except anthropic.AuthenticationError as e:
        raise SongError("Claude API kaliti noto'g'ri yoki yo'q (ANTHROPIC_API_KEY).") from e
    except anthropic.APIStatusError as e:
        if "credit balance" in str(e.message).lower():
            raise SongError("Anthropic hisobida kredit tugagan. Console → Plans & Billing'da to'ldiring.") from e
        raise SongError(f"Claude API xatosi ({e.status_code}).") from e
    except anthropic.APIConnectionError as e:
        raise SongError("Claude API bilan aloqa yo'q. Internetni tekshiring.") from e

    if response.stop_reason == "refusal":
        raise SongError("Bu ma'lumot asosida qo'shiq yozib bo'lmadi. Boshqacha ta'riflab ko'ring.")
    if response.stop_reason == "max_tokens":
        raise SongError("Javob juda uzun chiqdi, qayta urinib ko'ring.")

    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        song = Song(**json.loads(text))
    except (json.JSONDecodeError, TypeError) as e:
        raise SongError("Javobni o'qib bo'lmadi, qayta urinib ko'ring.") from e

    # Sahna izohlari ("(flow switch)" kabi) kuylanib ketmasligi uchun olib tashlanadi
    for sec in song.sections:
        sec["lines"] = [ln for ln in sec["lines"] if not _STAGE_DIRECTION.fullmatch(ln)]
    song.sections = [s for s in song.sections if s["lines"]]
    if not song.sections:
        raise SongError("Bo'sh javob keldi, qayta urinib ko'ring.")
    return song, text


async def write_song(*, info: str, genre: str, previous: str | None = None) -> Song:
    prompt = (
        "Write the song in Uzbek (Latin script).\n"
        "The driver's single message about the passenger. It contains the passenger's name "
        "and the facts learned during the ride: take the name from it, and use any mention "
        "of where they are going or what they are doing right now:\n" + info
    )
    if previous:
        prompt += (
            "\n\nYou already wrote the version below. Write a NEW, clearly different take "
            "(new title, new hook, new images), same genre:\n\n" + previous
        )
    messages = [{"role": "user", "content": prompt}]

    song, raw = await _generate(messages, genre)
    problems = reveal_problems(song)
    if problems:  # ism kulminatsiyadan oldin aytilgan bo'lsa, bir marta tuzatamiz
        logging.warning("Ism qoidasi buzildi, qayta yozilmoqda: %s", problems[:3])
        messages += [
            {"role": "assistant", "content": raw},
            {
                "role": "user",
                "content": (
                    "Rule violation. The person's name may appear ONLY in the final chorus "
                    "(Yakuniy naqarot) and the outro, never before, and never in the title. "
                    "Problems found:\n- " + "\n- ".join(problems[:6])
                    + "\n\nRewrite the whole song fixing these, keeping everything else "
                    "at the same quality."
                ),
            },
        ]
        song, _ = await _generate(messages, genre)
        if reveal_problems(song):
            logging.warning("Ism qoidasi ikkinchi urinishda ham buzildi")
    return song
