#!/usr/bin/env python3
"""Prompt-gated OmniSight manager with per-NPC 10m spatial cache and tag deduplication."""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

LOG = logging.getLogger("entity_guardrail_proxy")

_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_GATE_PROMPT_PATH = os.path.join(_DIR, "omnisight_gate.prompt")
DEFAULT_VISION_PROMPT_PATH = os.path.join(_DIR, "omnisight_npc_vision.prompt")
DEFAULT_CACHE_PATH = os.path.join(_DIR, "omnisight_npc_cache.json")
DEFAULT_VISION_MODEL = "deepseek/deepseek-v4.1-flash"
SKYRIM_UNITS_PER_METER = 70.0

_GENERIC_FOCUS_STEMS = frozenset({
    "общ",
    "обстан",
    "окруж",
    "вокруг",
    "рядом",
    "сцен",
    "мест",
    "вс",
    "тут",
    "здесь",
    "кадр",
    "вид",
})

_NON_DIALOGUE_MARKERS = (
    "ACTION: NONE",
    '{"ACTION": "NONE"}',
    "КАТЕГОРИИ VS ДЕЙСТВИЯ",
    "ВЫБИРАЕШЬ ОДНО НАИБОЛЕЕ ПОДХОДЯЩЕЕ ДЕЙСТВИЕ",
    "ВЫБИРАЕШЬ ЕДИНСТВЕННОЕ НАИБОЛЕЕ ПОДХОДЯЩЕЕ ИГРОВОЕ ДЕЙСТВИЕ",
    "ВЫБЕРИТЕ СЛЕДУЮЩЕГО ГОВОРЯЩЕГО",
    "SELECT THE NEXT SPEAKER",
    "MEMORY_RECALL_GATE",
    "DYNAMIC_BIO_UPDATE",
    "DIARY_ENTRY",
    "EVALUATE_MOOD",
    "GAMEMASTER",
    "IMPORTANCE_SCORE",
    "СФОРМИРУЙ ВОСПОМИНАНИЕ",
    "НАПИШИ ДНЕВНИКОВУЮ ЗАПИСЬ",
    "UNIVERSAL_TRANSLATOR",
    "ПЕРЕВЕДИ ТЕКСТ",
    "MEMORY_GENERATION",
    "CHARACTER_PROFILE",
)


def _strip_ru_ending(word: str) -> str:
    if len(word) < 4:
        return word
    for suf in (
        "иями", "ями", "ами", "иям", "иях", "ого", "его", "ому", "ему",
        "ыми", "ими", "ах", "ях", "ам", "ям", "ов", "ев", "ей",
        "ом", "ем", "ой", "ий", "ый", "их", "ых", "ым", "им",
    ):
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            word = word[: -len(suf)]
            break
    trimmed = re.sub(r"[аеёиоуыэюяь]+$", "", word)
    return trimmed if len(trimmed) >= 3 else word


def normalize_tag(tag: str) -> str:
    """Normalize a Russian/English visual object tag for inflection-tolerant set comparison."""
    cleaned = re.sub(r"[^\w\s-]+", " ", (tag or "").lower()).strip()
    tokens = [_strip_ru_ending(tok) for tok in cleaned.split() if len(tok) >= 2]
    return " ".join(tokens)


def _focus_tokens(focus: str) -> set[str]:
    norm = normalize_tag(focus)
    if not norm:
        return set()
    return {tok for tok in norm.split() if tok not in _GENERIC_FOCUS_STEMS}


def _flatten_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def extract_first_image_url(messages: list[dict[str, Any]]) -> str | None:
    """Return first image_url found in OpenAI chat messages, or None."""
    for m in messages:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "image_url":
                img_obj = item.get("image_url")
                if isinstance(img_obj, dict) and isinstance(img_obj.get("url"), str):
                    return img_obj["url"]
                if isinstance(img_obj, str):
                    return img_obj
    return None


def compute_frame_thumb(data_url: str, ffmpeg_bin: str = "/usr/bin/ffmpeg") -> bytes | None:
    """Decode base64 JPEG/PNG frame to 16x9 grayscale (144 bytes) via ffmpeg (~15ms)."""
    if not data_url or "," not in data_url:
        return None
    try:
        _, b64_part = data_url.split(",", 1)
        raw_img = base64.b64decode(b64_part, validate=False)
        if not raw_img:
            return None
    except Exception:
        return None
    if not os.path.exists(ffmpeg_bin):
        return None
    try:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-loglevel", "error",
                "-i", "pipe:0",
                "-vf", "scale=16:9,format=gray",
                "-f", "rawvideo",
                "pipe:1",
            ],
            input=raw_img,
            capture_output=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and len(proc.stdout) >= 144:
            return proc.stdout[:144]
    except Exception as exc:
        LOG.debug("compute_frame_thumb failed: %s", exc)
    return None


def frame_mae(t1: bytes | None, t2: bytes | None) -> float:
    """Mean absolute pixel difference (0..255); returns 999.0 if either thumbnail missing."""
    if not t1 or not t2 or len(t1) != len(t2):
        return 999.0
    return sum(abs(a - b) for a, b in zip(t1, t2)) / float(len(t1))


def is_omnisight_scene_request(messages: list[dict[str, Any]]) -> bool:
    """Return True ONLY for live OmniSight scene description requests (not actor/item/location captures)."""
    if not messages or not extract_first_image_url(messages):
        return False
    combined = "\n".join(
        _flatten_content_text(m.get("content"))
        for m in messages
        if isinstance(m, dict)
    )
    up = combined.upper()
    return ("## ВИДИМЫЕ ЛЮДИ" in up) or ("**ЦЕНТР ВНИМАНИЯ:**" in up) or ("## VISIBLE PEOPLE" in up)


def extract_pending_scene_metadata(messages: list[dict[str, Any]]) -> tuple[str, str, tuple[str, ...], str]:
    """Parse (cell_or_subject, visible_npcs_text, visible_npcs_sig, live_sight) from OmniSight scene prompt."""
    combined = "\n".join(
        _flatten_content_text(m.get("content"))
        for m in messages
        if isinstance(m, dict)
    )
    cell = ""
    m_cell = re.search(r"^\s*-\s*Место\s*:\s*([^\r\n]+)", combined, flags=re.MULTILINE)
    if m_cell:
        cell = m_cell.group(1).strip()

    visible_npcs_text = "(не обнаружены)"
    vis_lines: list[str] = []
    m_vis = re.search(
        r"##\s*Видимые люди[^\r\n]*\r?\n(.*?)(?:\r?\n\s*##|\Z)",
        combined,
        flags=re.DOTALL,
    )
    if m_vis:
        block = m_vis.group(1).strip()
        if block:
            raw_lines = [ln.strip() for ln in block.splitlines() if ln.strip().startswith("- ")]
            if raw_lines:
                visible_npcs_text = "\n".join(raw_lines)
                for ln in raw_lines:
                    # Include actor name + combat/weapon/mount flags in signature, ignore fluctuating exact meters
                    m_actor = re.match(r"-\s*([^\(\r\n]+)", ln)
                    aname = m_actor.group(1).strip().lower() if m_actor else ln.lower()
                    flags = re.findall(r"\[([^\]]+)\]", ln)
                    vis_lines.append(f"{aname}:{'|'.join(sorted(flags))}")

    live_sight = ""
    m_live = re.search(
        r"##\s*Животные,\s*существа и цель под прицелом[^\r\n]*\r?\n(.*?)(?:\r?\n\s*(?:Если среди|Опиши скриншот)|\Z)",
        combined,
        flags=re.DOTALL,
    )
    if m_live:
        live_sight = m_live.group(1).strip()

    return cell, visible_npcs_text, tuple(sorted(vis_lines)), live_sight


def is_omnisight_explicit_request(messages: list[dict[str, Any]]) -> bool:
    """Return True when the prompt explicitly triggers Comment-on-this or Point-at-entity inspection."""
    if not messages or extract_first_image_url(messages):
        return False
    combined = "\n".join(
        _flatten_content_text(m.get("content"))
        for m in messages
        if isinstance(m, dict)
    ).lower()
    return (
        "wheel_scene_comment" in combined
        or "point_at_entity" in combined
        or "comment in detail on what is directly in the crosshair" in combined
        or "игрок указывает на:" in combined
        or "указывает собеседнику на видимый объект:" in combined
    )


def _extract_explicit_focus(messages: list[dict[str, Any]]) -> str:
    combined = "\n".join(
        _flatten_content_text(m.get("content"))
        for m in messages
        if isinstance(m, dict)
    )
    m_pt = re.search(r"Игрок указывает (?:собеседнику на видимый объект|на)\s*:\s*([^\r\n.]+)", combined)
    if m_pt:
        return m_pt.group(1).strip()
    m_look = re.search(r"looking directly at\s+([^\r\n.]+)|examining in detail\s+([^\r\n.]+)", combined)
    if m_look:
        return (m_look.group(1) or m_look.group(2) or "").strip()
    return "объект прямо в фокусе и окружение рядом"


def is_dialogue_response_request(messages: list[dict[str, Any]]) -> bool:
    """Detect dialogue_response and explicit scene-comment completions, excluding meta evaluators."""
    if not messages or extract_first_image_url(messages):
        return False
    if not isinstance(messages[-1], dict) or str(messages[-1].get("role", "")).lower() != "user":
        return False
    combined = "\n".join(
        _flatten_content_text(m.get("content"))
        for m in messages
        if isinstance(m, dict)
    )
    up = combined.upper()
    if any(tok in up for tok in _NON_DIALOGUE_MARKERS):
        return False
    if is_omnisight_explicit_request(messages):
        return True
    if "ТЫ —" in up or "ЖИВАЯ РЕЧЬ" in up or "ОТВЕТЬ В ХАРАКТЕРЕ" in up or "ОТВЕТЬ СЕЙЧАС В ОБРАЗЕ" in up:
        return True
    return "[OMNISIGHT_COORDS:" in combined


def _parse_coords_string(raw_val: str) -> tuple[tuple[float, float, float] | None, str]:
    raw_val = (raw_val or "").strip()
    if not raw_val:
        return None, ""
    if "|" in raw_val:
        xyz_str, cell = raw_val.split("|", 1)
    else:
        xyz_str, cell = raw_val, ""
    parts = [p.strip() for p in xyz_str.split(",")]
    if len(parts) != 3:
        return None, cell.strip()
    try:
        return (float(parts[0]), float(parts[1]), float(parts[2])), cell.strip()
    except ValueError:
        return None, cell.strip()


def extract_speaker_and_dialogue_meta(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Extract speaker name, coordinates, cell, camera position, nearby distances, and latest player line."""
    combined = "\n".join(
        _flatten_content_text(m.get("content"))
        for m in messages
        if isinstance(m, dict)
    )
    user_text = _flatten_content_text(messages[-1].get("content")) if messages and isinstance(messages[-1], dict) else ""

    speaker_name = ""
    m_spk = re.search(r"Ты\s*[—-]?\s*([^\(\r\n,]+?)(?:\s*\(|\s+в Скайриме)", combined)
    if m_spk:
        speaker_name = m_spk.group(1).strip()

    player_name = ""
    m_pl = re.search(
        r"(?:^|\n)\s*-\s*([^\n(]+?)\s*\([^)]*\)\s*(?:—|--|-)\s*(?:ПЕРСОНАЖ ИГРОКА|PLAYER CHARACTER)",
        combined,
        flags=re.IGNORECASE,
    )
    if m_pl:
        player_name = m_pl.group(1).strip()

    coords: tuple[float, float, float] | None = None
    cell = ""
    m_coords = re.search(r"\[OMNISIGHT_COORDS:\s*([^\]]+)\]", combined)
    if m_coords:
        coords, cell = _parse_coords_string(m_coords.group(1))

    if not cell:
        m_loc = re.search(r"Сцена происходит в\s*\*\*([^\*\r\n]+)\*\*", combined)
        if m_loc:
            cell = m_loc.group(1).strip()

    cam_pos = "неизвестно"
    m_cam = re.search(r"\[OMNISIGHT_CAM:\s*([^\]]+)\]", combined)
    if m_cam:
        cam_pos = m_cam.group(1).strip()

    nearby_npc_distances_m: dict[str, float] = {}
    for m_near in re.finditer(
        r"^\s*\d+\.\s*(?:\[[^\]]+\]\s*)*([^\(:\r\n]+?)(?:\s*\([^\)]*\))?\s*:[^\r\n]*?на расстоянии\s+([0-9]+(?:\.[0-9]+)?)\s*м",
        combined,
        flags=re.MULTILINE,
    ):
        raw_n = m_near.group(1).strip()
        raw_n = re.sub(r"^(?:Мёртвое тело|Бессознательное[^\s]*\s+тело)\s+", "", raw_n).strip()
        try:
            nearby_npc_distances_m[raw_n.lower()] = float(m_near.group(2))
        except ValueError:
            pass

    live_sight = ""
    m_sight = re.search(
        r"##\s*Что ты реально видишь рядом со своего места\s*\r?\n(.*?)(?:\r?\n\s*##|\r?\n\s*\*\(|\Z)",
        user_text,
        flags=re.DOTALL,
    )
    if m_sight:
        live_sight = m_sight.group(1).strip()

    latest_player_utterance = ""
    recent_dialogue_lines: list[str] = []
    m_recent = re.search(
        r"(?:Сказано и сделано с тех пор|Сказано и сделано с момента|Только что)[^\r\n]*:\s*\r?\n(.*?)(?:\r?\n\s*(?:Отвечай на|Ничто из|Последняя запись|Доступные|Действия,|Ответь|Ты тяжело|Ты в бою|Твоя реплика)|\Z)",
        user_text,
        flags=re.DOTALL,
    )
    if m_recent:
        blk_lines = [ln.strip() for ln in m_recent.group(1).splitlines() if ln.strip().startswith("- ")]
        recent_dialogue_lines = blk_lines[-5:]
        pl_low = player_name.lower() if player_name else ""
        spk_low = speaker_name.lower() if speaker_name else ""
        for ln in reversed(blk_lines):
            if ln.startswith("- (что произошло)"):
                m_act = re.match(r"-\s*\(что произошло\)\s*(.+)$", ln)
                if m_act and ("указывает" in m_act.group(1).lower() or "looking directly" in m_act.group(1).lower()):
                    latest_player_utterance = m_act.group(1).strip()
                    break
                continue
            m_say = re.match(r"-\s*([^:\(\r\n]+?)(?:\s*\([^\)]*\))?\s*:\s*(.+)$", ln)
            if m_say:
                orig = m_say.group(1).strip()
                txt = m_say.group(2).strip()
                orig_l = orig.lower()
                if orig_l in ("ты сказал(а)", "you said"):
                    continue
                if pl_low:
                    if orig_l == pl_low or orig_l in ("игрок", "player"):
                        latest_player_utterance = txt
                        break
                elif (not spk_low or orig_l != spk_low) and orig_l not in nearby_npc_distances_m:
                    latest_player_utterance = txt
                    break
    if not latest_player_utterance:
        m_trig = re.search(r"Ты реагируешь на:\s*([^\r\n]+)", user_text)
        if m_trig:
            latest_player_utterance = m_trig.group(1).strip()

    return {
        "speaker_name": speaker_name,
        "coords": coords,
        "cell": cell,
        "cam_pos": cam_pos,
        "nearby_npc_distances_m": nearby_npc_distances_m,
        "live_sight": live_sight,
        "latest_player_utterance": latest_player_utterance,
        "recent_context": "\n".join(recent_dialogue_lines),
    }


def strip_omnisight_meta_tags(messages: list[dict[str, Any]]) -> bool:
    """Remove internal [OMNISIGHT_COORDS:...] / [OMNISIGHT_CAM:...] lines before forwarding to LLM."""
    changed = False
    pattern = re.compile(r"\[OMNISIGHT_(?:COORDS|CAM):[^\]]*\]\s*\r?\n?")
    for m in messages:
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if isinstance(c, str) and "[OMNISIGHT_" in c:
            cleaned = pattern.sub("", c)
            if cleaned != c:
                m["content"] = cleaned
                changed = True
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and isinstance(part.get("text"), str) and "[OMNISIGHT_" in part["text"]:
                    cleaned = pattern.sub("", part["text"])
                    if cleaned != part["text"]:
                        part["text"] = cleaned
                        changed = True
    return changed


def _strip_buffer_sentinel(messages: list[dict[str, Any]]) -> bool:
    """Remove placeholder '(сцена зафиксирована в буфере)' lines from chat messages."""
    changed = False
    sentinel_re = re.compile(r"[^\r\n]*сцена зафиксирована в буфере[^\r\n]*\r?\n?")
    for m in messages:
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if isinstance(c, str) and "сцена зафиксирована в буфере" in c:
            cleaned = sentinel_re.sub("", c)
            if cleaned != c:
                m["content"] = cleaned
                changed = True
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and isinstance(part.get("text"), str) and "сцена зафиксирована в буфере" in part["text"]:
                    cleaned = sentinel_re.sub("", part["text"])
                    if cleaned != part["text"]:
                        part["text"] = cleaned
                        changed = True
    return changed


def inject_scene_into_messages(
    messages: list[dict[str, Any]],
    description: str,
    speaker_name: str = "",
) -> bool:
    """Replace or insert fresh OmniSight description into the final user message only."""
    if not messages or not description.strip():
        return False
    target = messages[-1]
    if not isinstance(target, dict) or str(target.get("role", "")).lower() != "user":
        return False

    header = "## Что ты сейчас видишь вокруг себя (актуальный осмотр)"
    note = (
        f"*(Актуальное зрение для {speaker_name} по свежему кадру: опирайся на эти детали и не выдумывай отсутствующие объекты.)*"
        if speaker_name
        else "*(Актуальное зрение по свежему кадру: опирайся на эти детали и не выдумывай отсутствующие объекты.)*"
    )
    new_section = f"{header}\n{description.strip()}\n\n{note}"

    def _patch_text(txt: str) -> str:
        old_scene_re = re.compile(
            r"##\s*Что ты сейчас видишь вокруг себя(?:\s*\([^\)]*\))?\s*\r?\n.*?(?=\r?\n\s*(?:##|Сказано и сделано|Ответь|Доступные|Действия,|Режим ответа:)|\Z)",
            flags=re.DOTALL,
        )
        if old_scene_re.search(txt):
            return old_scene_re.sub(new_section + "\n", txt, count=1)
        anchor_re = re.compile(
            r"(?=(?:\[OMNISIGHT_|##\s*Что ты реально видишь рядом|Сказано и сделано|Доступные тебе сейчас действия|Действия, которые ты можешь|Ответь в характере|Ответь сейчас в образе|\[ end user \]))"
        )
        m_anc = anchor_re.search(txt)
        if m_anc:
            idx = m_anc.start()
            return txt[:idx] + new_section + "\n\n" + txt[idx:]
        return new_section + "\n\n" + txt

    c = target.get("content")
    if isinstance(c, str):
        target["content"] = _patch_text(c)
        return True
    if isinstance(c, list):
        for part in reversed(c):
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                part["text"] = _patch_text(part["text"])
                return True
        c.append({"type": "text", "text": new_section})
        return True
    return False


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


@dataclass
class PendingFrame:
    data_url: str
    cell: str
    visible_npcs_text: str
    visible_npcs_sig: tuple[str, ...]
    live_sight: str
    timestamp: float
    frame_thumb: bytes | None = None


@dataclass
class CachedSightEntry:
    npc_key: str
    npc_name: str
    cell: str
    coords: tuple[float, float, float] | None
    timestamp: float
    description: str
    tags: list[str]
    norm_tags: set[str]
    focus: str
    visible_npcs_sig: tuple[str, ...]
    frame_thumb: bytes | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "npc_key": self.npc_key,
            "npc_name": self.npc_name,
            "cell": self.cell,
            "coords": list(self.coords) if self.coords else None,
            "timestamp": self.timestamp,
            "description": self.description,
            "tags": list(self.tags),
            "norm_tags": sorted(self.norm_tags),
            "focus": self.focus,
            "visible_npcs_sig": list(self.visible_npcs_sig),
            "frame_thumb_b64": base64.b64encode(self.frame_thumb).decode("ascii") if self.frame_thumb else "",
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CachedSightEntry:
        raw_c = data.get("coords")
        coords = (float(raw_c[0]), float(raw_c[1]), float(raw_c[2])) if isinstance(raw_c, list) and len(raw_c) == 3 else None
        b64 = str(data.get("frame_thumb_b64") or "")
        thumb = base64.b64decode(b64) if b64 else None
        tags = [str(t) for t in (data.get("tags") or [])]
        norm_tags = {normalize_tag(t) for t in tags if normalize_tag(t)}
        if data.get("norm_tags"):
            norm_tags |= {str(t) for t in data["norm_tags"] if t}
        return cls(
            npc_key=str(data.get("npc_key") or "").lower(),
            npc_name=str(data.get("npc_name") or ""),
            cell=str(data.get("cell") or ""),
            coords=coords,
            timestamp=float(data.get("timestamp") or 0.0),
            description=str(data.get("description") or ""),
            tags=tags,
            norm_tags=norm_tags,
            focus=str(data.get("focus") or ""),
            visible_npcs_sig=tuple(str(x) for x in (data.get("visible_npcs_sig") or [])),
            frame_thumb=thumb,
        )


class OmniSightManagerProxy:
    """Coordinates buffered JPEG screenshots, LLM visual-need gate, and 10m tag-deduped NPC cache."""

    def __init__(
        self,
        *,
        openrouter_url: str = "https://openrouter.ai/api/v1/chat/completions",
        api_key: str = "",
        vision_model: str = DEFAULT_VISION_MODEL,
        gate_prompt_path: str = DEFAULT_GATE_PROMPT_PATH,
        vision_prompt_path: str = DEFAULT_VISION_PROMPT_PATH,
        cache_path: str | None = DEFAULT_CACHE_PATH,
        ttl_seconds: float = 45.0,
        radius_meters: float = 10.0,
        max_per_npc: int = 8,
        mae_threshold: float = 20.0,
        pending_max_age: float = 30.0,
    ) -> None:
        self.openrouter_url = openrouter_url
        self.api_key = api_key
        self.vision_model = vision_model
        self.gate_prompt_path = gate_prompt_path
        self.vision_prompt_path = vision_prompt_path
        self.cache_path = cache_path
        self.ttl_seconds = ttl_seconds
        self.radius_meters = radius_meters
        self.max_per_npc = max_per_npc
        self.mae_threshold = mae_threshold
        self.pending_max_age = pending_max_age

        self._lock = threading.Lock()
        self._frame_cond = threading.Condition(self._lock)
        self.pending_frame: PendingFrame | None = None
        self.entries: dict[str, list[CachedSightEntry]] = {}
        self._prompt_cache: dict[str, tuple[float, str]] = {}
        self.counters: dict[str, int] = {
            "frames_buffered": 0,
            "gate_calls": 0,
            "gate_yes": 0,
            "gate_no": 0,
            "gate_errors": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "vision_calls": 0,
            "vision_errors": 0,
            "saves_stored": 0,
            "saves_skipped_no_new_tags": 0,
        }
        self._load_cache()

    def _load_prompt(self, path: str) -> str:
        try:
            mt = os.path.getmtime(path)
        except OSError:
            return ""
        cached = self._prompt_cache.get(path)
        if cached and cached[0] == mt:
            return cached[1]
        with open(path, "r", encoding="utf-8") as fh:
            txt = fh.read()
        self._prompt_cache[path] = (mt, txt)
        return txt

    def _load_cache(self) -> None:
        if not self.cache_path or not os.path.isfile(self.cache_path):
            return
        try:
            with open(self.cache_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            for k, lst in (raw.get("entries") or {}).items():
                self.entries[str(k).lower()] = [CachedSightEntry.from_dict(x) for x in lst if isinstance(x, dict)]
        except Exception as exc:
            LOG.warning("Failed to load OmniSight NPC cache %s: %s", self.cache_path, exc)

    def _save_cache_locked(self) -> None:
        if not self.cache_path:
            return
        try:
            payload = {"entries": {k: [e.to_dict() for e in lst] for k, lst in self.entries.items()}}
            tmp = f"{self.cache_path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, self.cache_path)
        except Exception as exc:
            LOG.warning("Failed to persist OmniSight NPC cache: %s", exc)

    def buffer_pending_frame(
        self,
        *,
        data_url: str,
        cell: str = "",
        visible_npcs_text: str = "",
        visible_npcs_sig: tuple[str, ...] = (),
        live_sight: str = "",
        timestamp: float | None = None,
        frame_thumb: bytes | None = None,
    ) -> PendingFrame:
        thumb = frame_thumb if frame_thumb is not None else compute_frame_thumb(data_url)
        pf = PendingFrame(
            data_url=data_url,
            cell=cell,
            visible_npcs_text=visible_npcs_text,
            visible_npcs_sig=visible_npcs_sig,
            live_sight=live_sight,
            timestamp=timestamp if timestamp is not None else time.time(),
            frame_thumb=thumb,
        )
        with self._lock:
            self.pending_frame = pf
            self.counters["frames_buffered"] += 1
            self._frame_cond.notify_all()
        return pf

    def _is_within_radius(
        self,
        *,
        target_npc_key: str,
        target_cell: str,
        target_coords: tuple[float, float, float] | None,
        nearby_npc_distances_m: dict[str, float],
        entry: CachedSightEntry,
    ) -> bool:
        if target_cell and entry.cell and target_cell.strip().lower() != entry.cell.strip().lower():
            return False
        if target_coords is not None and entry.coords is not None:
            dx = target_coords[0] - entry.coords[0]
            dy = target_coords[1] - entry.coords[1]
            dz = target_coords[2] - entry.coords[2]
            dist_m = math.sqrt(dx * dx + dy * dy + dz * dz) / SKYRIM_UNITS_PER_METER
            return dist_m <= self.radius_meters
        if entry.npc_key == target_npc_key:
            return True
        near_d = nearby_npc_distances_m.get(entry.npc_key)
        return near_d is not None and near_d <= self.radius_meters

    @staticmethod
    def _focus_matches(focus: str, entry: CachedSightEntry) -> bool:
        ftoks = _focus_tokens(focus)
        if not ftoks:
            return True
        etoks = _focus_tokens(entry.focus)
        for nt in entry.norm_tags:
            etoks.update(nt.split())
        if ftoks & etoks:
            return True
        norm_f = normalize_tag(focus)
        return any(norm_f in nt or nt in norm_f for nt in entry.norm_tags if nt)

    def find_fresh_match(
        self,
        *,
        npc_name: str,
        cell: str,
        coords: tuple[float, float, float] | None,
        nearby_npc_distances_m: dict[str, float],
        focus: str,
        pending_frame: PendingFrame | None,
        now: float | None = None,
    ) -> CachedSightEntry | None:
        now_ts = now if now is not None else time.time()
        if pending_frame is None or (now_ts - pending_frame.timestamp) > self.pending_max_age:
            with self._lock:
                self.counters["cache_misses"] += 1
            return None
        target_key = (npc_name or "").strip().lower()
        best: CachedSightEntry | None = None
        best_score = -1.0
        with self._lock:
            for e_list in self.entries.values():
                for entry in e_list:
                    age = now_ts - entry.timestamp
                    if age < 0 or age > self.ttl_seconds:
                        continue
                    if not self._is_within_radius(
                        target_npc_key=target_key,
                        target_cell=cell,
                        target_coords=coords,
                        nearby_npc_distances_m=nearby_npc_distances_m,
                        entry=entry,
                    ):
                        continue
                    if entry.visible_npcs_sig != pending_frame.visible_npcs_sig:
                        continue
                    if frame_mae(entry.frame_thumb, pending_frame.frame_thumb) > self.mae_threshold:
                        continue
                    if not self._focus_matches(focus, entry):
                        continue
                    score = entry.timestamp + (10.0 if entry.npc_key == target_key else 0.0)
                    if score > best_score:
                        best_score = score
                        best = entry
            if best is not None:
                self.counters["cache_hits"] += 1
            else:
                self.counters["cache_misses"] += 1
        return best

    def maybe_store_entry(
        self,
        entry: CachedSightEntry,
        nearby_npc_distances_m: dict[str, float],
    ) -> tuple[bool, list[str]]:
        """Store entry ONLY if it introduces at least one new object tag vs nearby <=10m cached entries."""
        with self._lock:
            existing_tags: set[str] = set()
            has_existing_nearby = False
            for e_list in self.entries.values():
                for prev in e_list:
                    if self._is_within_radius(
                        target_npc_key=entry.npc_key,
                        target_cell=entry.cell,
                        target_coords=entry.coords,
                        nearby_npc_distances_m=nearby_npc_distances_m,
                        entry=prev,
                    ):
                        has_existing_nearby = True
                        existing_tags.update(prev.norm_tags)

            novel_tags = entry.norm_tags - existing_tags
            if has_existing_nearby and not novel_tags:
                self.counters["saves_skipped_no_new_tags"] += 1
                LOG.info(
                    "OmniSight cache skip-save (no new objects) for npc=%r tags=%s",
                    entry.npc_name,
                    entry.tags,
                )
                return False, []

            bucket = self.entries.setdefault(entry.npc_key, [])
            bucket.append(entry)
            if len(bucket) > self.max_per_npc:
                bucket.sort(key=lambda x: x.timestamp, reverse=True)
                del bucket[self.max_per_npc :]
            self.counters["saves_stored"] += 1
            self._save_cache_locked()
            return True, sorted(novel_tags)

    def _call_openrouter(
        self,
        payload: dict[str, Any],
        *,
        timeout_s: float,
        auth_header: str = "",
    ) -> str:
        key = (f"Bearer {self.api_key}" if self.api_key else "") or auth_header.strip()
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = key
        req = urllib.request.Request(
            self.openrouter_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        ca_bundle = "/etc/ssl/certs/ca-certificates.crt"
        ssl_ctx = ssl.create_default_context(cafile=ca_bundle) if os.path.isfile(ca_bundle) else ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout_s, context=ssl_ctx) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        choices = body.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        return str(msg.get("content") or "").strip()

    def run_vision_gate(
        self,
        *,
        speaker_name: str,
        location: str,
        recent_context: str,
        player_utterance: str,
        auth_header: str = "",
        timeout_s: float = 2.5,
    ) -> tuple[bool, str]:
        """Ask lightweight non-thinking DeepSeek prompt whether NPC needs visual inspection right now."""
        with self._lock:
            self.counters["gate_calls"] += 1
        sys_prompt = self._load_prompt(self.gate_prompt_path)
        if not sys_prompt:
            return False, ""
        user_msg = (
            f"NPC: {speaker_name or 'NPC'}\n"
            f"Локация: {location or 'неизвестно'}\n"
            f"Недавний разговор:\n{recent_context or '(нет)'}\n\n"
            f"Последняя реплика собеседника: {player_utterance}"
        )
        payload = {
            "model": self.vision_model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.0,
            "max_tokens": 80,
            "reasoning": {"effort": "none"},
        }
        try:
            raw = self._call_openrouter(payload, timeout_s=timeout_s, auth_header=auth_header)
            obj = _extract_json_object(raw) or {}
            need = bool(obj.get("need", False))
            focus = str(obj.get("focus") or "").strip() if need else ""
            with self._lock:
                self.counters["gate_yes" if need else "gate_no"] += 1
            return need, focus
        except Exception as exc:
            with self._lock:
                self.counters["gate_errors"] += 1
            LOG.warning("OmniSight gate error (failing open): %s", exc)
            return False, ""

    def run_npc_vision(
        self,
        *,
        speaker_name: str,
        speaker_cam_pos: str,
        location: str,
        focus: str,
        player_utterance: str,
        pending_frame: PendingFrame,
        live_sight_extra: str = "",
        auth_header: str = "",
        timeout_s: float = 4.5,
    ) -> tuple[str, list[str]]:
        """Run DeepSeek non-thinking vision prompt tailored to the speaking NPC."""
        with self._lock:
            self.counters["vision_calls"] += 1
        tmpl = self._load_prompt(self.vision_prompt_path)
        if not tmpl:
            return "", []
        sight_parts: list[str] = []
        if live_sight_extra and live_sight_extra.strip():
            sight_parts.append(f"[С позиции {speaker_name or 'NPC'}]:\n{live_sight_extra.strip()}")
        if pending_frame.live_sight and pending_frame.live_sight.strip():
            sight_parts.append(f"[Со стороны камеры игрока / на кадре]:\n{pending_frame.live_sight.strip()}")
        merged_sight = "\n\n".join(sight_parts) if sight_parts else "(нет данных)"
        rendered = tmpl.format(
            speaker_name=speaker_name or "NPC",
            speaker_cam_pos=speaker_cam_pos or "рядом",
            location=pending_frame.cell or location or "неизвестно",
            focus=focus or "общая обстановка перед взглядом",
            visible_npcs=pending_frame.visible_npcs_text or "(не обнаружены)",
            live_sight=merged_sight,
            player_utterance=player_utterance or "",
        )
        payload = {
            "model": self.vision_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": rendered},
                        {"type": "image_url", "image_url": {"url": pending_frame.data_url}},
                    ],
                }
            ],
            "temperature": 0.3,
            "max_tokens": 550,
            "reasoning": {"effort": "none"},
        }
        try:
            raw = self._call_openrouter(payload, timeout_s=timeout_s, auth_header=auth_header)
            obj = _extract_json_object(raw)
            if obj and isinstance(obj.get("description"), str):
                desc = obj["description"].strip()
                raw_tags = obj.get("tags") or []
                tags = [str(t).strip().lower() for t in raw_tags if isinstance(t, (str, int, float)) and str(t).strip()]
                return desc, tags[:12]
            raw_stripped = raw.strip()
            if raw_stripped.startswith(("{", "```")):
                m_desc = re.search(r'"description"\s*:\s*"((?:[^"\\]|\\.)*)"', raw_stripped)
                if m_desc:
                    try:
                        return json.loads(f'"{m_desc.group(1)}"').strip(), []
                    except Exception:
                        return m_desc.group(1).strip(), []
                return "", []
            return raw_stripped, []
        except Exception as exc:
            with self._lock:
                self.counters["vision_errors"] += 1
            LOG.warning("OmniSight vision call failed: %s", exc)
            return "", []

    def process_dialogue_request(
        self,
        req_json: dict[str, Any],
        *,
        auth_header: str = "",
        budget_s: float = 5.5,
    ) -> tuple[bool, dict[str, Any]]:
        """Optionally inspect cached/fresh vision within strict time budget so streaming never drops on TTL."""
        messages = req_json.get("messages") or []
        if not is_dialogue_response_request(messages):
            return False, {}

        meta = extract_speaker_and_dialogue_meta(messages)
        stripped = strip_omnisight_meta_tags(messages)
        stripped = _strip_buffer_sentinel(messages) or stripped
        t_start = time.time()
        deadline_total = time.monotonic() + max(1.0, float(budget_s))

        explicit = is_omnisight_explicit_request(messages)
        if explicit:
            need = True
            focus = _extract_explicit_focus(messages)
        else:
            if not meta["latest_player_utterance"]:
                return stripped, {"stripped": stripped, "gated": False}
            gate_rem = max(0.8, min(2.5, deadline_total - time.monotonic()))
            need, focus = self.run_vision_gate(
                speaker_name=meta["speaker_name"],
                location=meta["cell"],
                recent_context=meta["recent_context"],
                player_utterance=meta["latest_player_utterance"],
                auth_header=auth_header,
                timeout_s=gate_rem,
            )
            if not need:
                return stripped, {"stripped": stripped, "gated": True, "need": False}

        # Re-read buffered frame AFTER gate; allow short wait for capture
        wait_deadline = min(time.time() + 0.35, t_start + max(0.2, deadline_total - time.monotonic()))
        with self._lock:
            pf = self.pending_frame
            while (pf is None or pf.timestamp < (t_start - 15.0)) and time.time() < wait_deadline:
                if pf is not None and pf.timestamp >= (t_start - 15.0):
                    break
                rem_w = wait_deadline - time.time()
                if rem_w <= 0:
                    break
                self._frame_cond.wait(timeout=min(rem_w, 0.25))
                pf = self.pending_frame

        now_ts = time.time()
        if pf is None or (now_ts - pf.timestamp) > self.pending_max_age:
            return stripped, {"stripped": stripped, "gated": not explicit, "need": True, "no_frame": True}

        hit = self.find_fresh_match(
            npc_name=meta["speaker_name"],
            cell=meta["cell"] or pf.cell,
            coords=meta["coords"],
            nearby_npc_distances_m=meta["nearby_npc_distances_m"],
            focus=focus,
            pending_frame=pf,
            now=now_ts,
        )
        if hit is not None:
            injected = inject_scene_into_messages(messages, hit.description, meta["speaker_name"])
            return (stripped or injected), {
                "gated": not explicit,
                "explicit": explicit,
                "need": True,
                "focus": focus,
                "cache_hit": True,
                "cache_owner": hit.npc_name,
                "tags": hit.tags,
            }

        rem_budget = deadline_total - time.monotonic()
        if rem_budget >= 1.8:
            desc, tags = self.run_npc_vision(
                speaker_name=meta["speaker_name"],
                speaker_cam_pos=meta["cam_pos"],
                location=meta["cell"] or pf.cell,
                focus=focus,
                player_utterance=meta["latest_player_utterance"],
                pending_frame=pf,
                live_sight_extra=meta["live_sight"],
                auth_header=auth_header,
                timeout_s=min(4.0, rem_budget),
            )
            if desc:
                norm_tags = {normalize_tag(t) for t in tags if normalize_tag(t)}
                new_entry = CachedSightEntry(
                    npc_key=(meta["speaker_name"] or "npc").strip().lower(),
                    npc_name=meta["speaker_name"] or "NPC",
                    cell=meta["cell"] or pf.cell,
                    coords=meta["coords"],
                    timestamp=now_ts,
                    description=desc,
                    tags=tags,
                    norm_tags=norm_tags,
                    focus=focus,
                    visible_npcs_sig=pf.visible_npcs_sig,
                    frame_thumb=pf.frame_thumb,
                )
                saved, novel = self.maybe_store_entry(new_entry, meta["nearby_npc_distances_m"])
                injected = inject_scene_into_messages(messages, desc, meta["speaker_name"])
                return (stripped or injected), {
                    "gated": not explicit,
                    "explicit": explicit,
                    "need": True,
                    "focus": focus,
                    "cache_hit": False,
                    "saved": saved,
                    "novel_tags": novel,
                    "tags": tags,
                }

        # Populate OmniSight cache asynchronously so the current streaming turn never exceeds SSE TTL
        def _warm_cache_async() -> None:
            try:
                w_desc, w_tags = self.run_npc_vision(
                    speaker_name=meta["speaker_name"],
                    speaker_cam_pos=meta["cam_pos"],
                    location=meta["cell"] or pf.cell,
                    focus=focus,
                    player_utterance=meta["latest_player_utterance"],
                    pending_frame=pf,
                    live_sight_extra=meta["live_sight"],
                    auth_header=auth_header,
                    timeout_s=8.0,
                )
                if w_desc:
                    w_norm = {normalize_tag(t) for t in w_tags if normalize_tag(t)}
                    self.maybe_store_entry(
                        CachedSightEntry(
                            npc_key=(meta["speaker_name"] or "npc").strip().lower(),
                            npc_name=meta["speaker_name"] or "NPC",
                            cell=meta["cell"] or pf.cell,
                            coords=meta["coords"],
                            timestamp=time.time(),
                            description=w_desc,
                            tags=w_tags,
                            norm_tags=w_norm,
                            focus=focus,
                            visible_npcs_sig=pf.visible_npcs_sig,
                            frame_thumb=pf.frame_thumb,
                        ),
                        meta["nearby_npc_distances_m"],
                    )
            except Exception:
                pass

        threading.Thread(target=_warm_cache_async, name="omnisight-warm", daemon=True).start()
        return stripped, {"stripped": stripped, "gated": not explicit, "explicit": explicit, "need": True, "async_warm": True}

    def stats(self) -> dict[str, Any]:
        now_ts = time.time()
        with self._lock:
            pf = self.pending_frame
            return {
                "has_pending_frame": pf is not None,
                "pending_frame_age_s": round(now_ts - pf.timestamp, 2) if pf else None,
                "pending_cell": pf.cell if pf else "",
                "cached_npcs": len(self.entries),
                "total_cached_entries": sum(len(v) for v in self.entries.values()),
                **dict(self.counters),
            }
