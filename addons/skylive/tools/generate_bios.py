#!/usr/bin/env python3
"""SkyLive Stage 2: 10-year World-Gen Russian SkyrimNet .prompt biography generator."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from skylive_bio_common import (  # noqa: E402
    OVERLAY_PRESERVABLE_BLOCKS,
    PROMPT_BLOCKS,
    build_deterministic_blocks,
    build_hold_court_lines,
    build_npc_fact_sheet,
    build_snapshot_indexes,
    compute_facts_hash,
    form_hex_suffix,
    format_canonical_entity_id,
    format_canonical_npc_id,
    has_cyrillic,
    normalize_name_key,
    obj_ref,
    parse_prompt_blocks,
    render_prompt_card,
    role_ru,
    transliterate_to_latin_slug,
    validate_prompt_blocks,
)

_FILENAME_STEM_RE = re.compile(r"^(.+)_([0-9A-Fa-f]{3})$")


@dataclass
class IndexedCard:
    filename: str
    slug_key: str
    source_layer: str
    blocks: dict[str, str]
    preserved_overlay: dict[str, str]


def discover_character_prompt_dirs(skyrimnet_root: Path) -> list[tuple[str, Path]]:
    """Return existing SkyrimNet character prompt directories ordered lowest -> highest priority."""
    lib_dir = skyrimnet_root / "library"
    ordered: list[tuple[str, Path]] = []

    base_dir = lib_dir / "skyrimnet.base" / "prompts" / "characters"
    if base_dir.is_dir():
        ordered.append(("base", base_dir))

    if lib_dir.is_dir():
        for bundle_dir in sorted(lib_dir.iterdir()):
            if not bundle_dir.is_dir() or bundle_dir.name == "skyrimnet.base":
                continue
            cand = bundle_dir / "prompts" / "characters"
            if cand.is_dir():
                ordered.append((bundle_dir.name, cand))

    ext_dir = skyrimnet_root / "external"
    if ext_dir.is_dir():
        for bundle_dir in sorted(ext_dir.iterdir()):
            cand = bundle_dir / "prompts" / "characters"
            if bundle_dir.is_dir() and cand.is_dir():
                ordered.append((f"external:{bundle_dir.name}", cand))

    overlay_dir = skyrimnet_root / "overlay" / "prompts" / "characters"
    if overlay_dir.is_dir():
        ordered.append(("overlay", overlay_dir))

    return ordered


def index_existing_skyrimnet_cards(skyrimnet_root: Path) -> dict[str, IndexedCard]:
    """Index character `.prompt` files by normalized character slug."""
    index: dict[str, IndexedCard] = {}
    for layer_name, char_dir in discover_character_prompt_dirs(skyrimnet_root):
        for pfile in sorted(char_dir.glob("*.prompt")):
            if not pfile.name.isascii():
                continue
            stem = pfile.stem
            m = _FILENAME_STEM_RE.match(stem)
            slug_part = m.group(1) if m else stem
            key = normalize_name_key(slug_part.replace("_", " "))
            if not key:
                continue
            try:
                raw_text = pfile.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            blocks = parse_prompt_blocks(raw_text)
            prev = index.get(key)
            # Keep Cyrillic blocks curated in overlay (or any Cyrillic layer)
            preserved: dict[str, str] = dict(prev.preserved_overlay) if prev else {}
            if layer_name == "overlay" or any(has_cyrillic(blocks.get(b, "")) for b in OVERLAY_PRESERVABLE_BLOCKS):
                for b in OVERLAY_PRESERVABLE_BLOCKS:
                    val = blocks.get(b, "").strip()
                    if val and has_cyrillic(val):
                        preserved[b] = val
            index[key] = IndexedCard(
                filename=pfile.name,
                slug_key=key,
                source_layer=layer_name,
                blocks=blocks,
                preserved_overlay=preserved,
            )
    return index


def match_indexed_card(npc: dict[str, Any], card_index: dict[str, IndexedCard]) -> IndexedCard | None:
    """Resolve an existing SkyrimNet `.prompt` card for a baseline NPC by English name or EditorID."""
    for candidate in (npc.get("name_en", ""),):
        key = normalize_name_key(candidate)
        if key and key in card_index:
            return card_index[key]
    edid = npc.get("editor_id", "")
    if edid:
        spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", edid)
        key = normalize_name_key(spaced)
        if key and key in card_index:
            return card_index[key]
    return None


def resolve_prompt_filename(
    npc: dict[str, Any],
    matched: IndexedCard | None,
    used_filenames: set[str],
) -> str:
    """Resolve guaranteed-ASCII collision-free character `.prompt` filename."""
    form_key = npc.get("form_key", "")
    hx3 = form_hex_suffix(form_key, 3)
    hx6 = form_hex_suffix(form_key, 6)

    if matched is not None:
        cand = matched.filename
        if cand.lower() not in used_filenames and cand.isascii():
            used_filenames.add(cand.lower())
            return cand
        stem_base = cand[:-7] if cand.endswith(".prompt") else cand
        fallback = f"{stem_base}_{hx6}.prompt"
        used_filenames.add(fallback.lower())
        return fallback

    base_name = (npc.get("name_en") or "").strip() or (npc.get("name_ru") or "").strip() or (npc.get("editor_id") or "npc")
    slug = transliterate_to_latin_slug(base_name, fallback="npc")
    cand = f"{slug}_{hx3}.prompt"
    if cand.lower() in used_filenames:
        cand = f"{slug}_{hx6}.prompt"
    while cand.lower() in used_filenames:
        cand = f"{slug}_{hx6}_{len(used_filenames)}.prompt"
    used_filenames.add(cand.lower())
    return cand


def init_bio_cache(cache_db: Path) -> sqlite3.Connection:
    cache_db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(cache_db), timeout=30.0)
    con.execute("PRAGMA journal_mode=WAL;")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS bio_cache (
            cache_key TEXT PRIMARY KEY,
            form_key TEXT NOT NULL,
            facts_hash TEXT NOT NULL,
            mode TEXT NOT NULL,
            model TEXT NOT NULL,
            blocks_json TEXT NOT NULL,
            prompt_file TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    con.commit()
    return con


def build_llm_messages(facts: dict[str, Any], preserved: dict[str, str]) -> list[dict[str, str]]:
    """Construct strict JSON-output prompt grounded in 10-year World-Gen facts."""
    locked_blocks = [b for b in OVERLAY_PRESERVABLE_BLOCKS if has_cyrillic(preserved.get(b, ""))]
    system_msg = (
        "Ты составляешь биографическую карточку NPC для SkyrimNet на чистом русском языке.\n"
        "Отвечай СТРОГО одним JSON-объектом с ключами: "
        + ", ".join(PROMPT_BLOCKS)
        + ".\n"
        "Опирайся ТОЛЬКО на приведённые факты 10-летней симуляции SkyLive. "
        "Не выдумывай даэдрических артефактов, битв или титулов, которых нет во входных фактах. "
        "Запрещены маркеры TODO, TBD и любые англоязычные вставки в тексте блоков.\n"
        "Блок speech_style — конкретная манера речи из происхождения, ремесла и достатка, "
        "без общих слов вроде «говорит ясно и естественно»; добавь 1–2 примера реплик в характере — "
        "прямых, грубоватых, без современного слога и канцелярита."
    )
    user_payload = {
        "facts": facts,
        "locked_overlay_blocks": locked_blocks,
        "instructions": "Если блок указан в locked_overlay_blocks, можешь повторить его кратко или оставить под замену.",
    }
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]


def _call_chat_completions_sync(
    api_base: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    timeout_s: float = 45.0,
) -> dict[str, str]:
    endpoint = api_base.rstrip("/") + "/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": 0.35,
            "response_format": {"type": "json_object"},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8")
    parsed = json.loads(raw)
    content = parsed["choices"][0]["message"]["content"]
    # Strip optional markdown code fences
    content_clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.DOTALL)
    obj = json.loads(content_clean)
    return {k: str(obj.get(k, "")).strip() for k in PROMPT_BLOCKS}


def render_world_context_submodule(snapshot: dict[str, Any], idx: dict[str, Any]) -> str:
    """Build 0135_skylive_world_context.prompt macro-history context for SkyrimNet."""
    stats = snapshot.get("stats") or {}
    fnames = idx["faction_names_ru"]
    terrains = snapshot.get("smart_terrains") or []

    dragon_raids = int(stats.get("dragon_raids", 0))
    battles = int(stats.get("battles_fought", 0))
    contracts = int(stats.get("completed_tasks", 0))
    expeditions = int(stats.get("expeditions_completed", 0))
    migrants = int(stats.get("total_migrants_arrived", 0))
    base_deaths = int(stats.get("baseline_deaths", 0))
    living_now = int(stats.get("final_living_named", 0))
    date_ru = idx["date_ru"]

    # Top famed living residents across Skyrim
    living_npcs = [n for n in snapshot.get("npcs", []) if n.get("alive")]
    heroes = sorted(
        living_npcs,
        key=lambda n: (-int(n.get("fame", 0)), -int(n.get("completed_contracts", 0)), int(n.get("uid", 0))),
    )[:6]
    hero_lines = []
    for h in heroes:
        ht_id = str(h.get("home_terrain") or "")
        home_t = idx["terrains_by_id"].get(ht_id, {})
        home_ru = home_t.get("name_ru", ht_id)
        ht_canon = format_canonical_entity_id("loc", str(home_t.get("form_key") or ""), fallback_id=ht_id) if ht_id else ""
        h_canon = format_canonical_npc_id(str(h.get("form_key") or "")) if h.get("form_key") else ""
        hero_lines.append(
            f"- {obj_ref(h_canon, fallback_text=str(h.get('name_ru') or ''))} "
            f"({role_ru(h.get('role', 'citizen'))}, ур. {h.get('level')}, известность {h.get('fame')}, "
            f"база: {obj_ref(ht_canon, fallback_text=str(home_ru))})"
        )

    # Richest settled holds/hubs
    settled = [
        t for t in terrains
        if t.get("type") in ("City", "Town") and int(t.get("treasury_gold", 0)) > 0
    ]
    top_hubs = sorted(settled, key=lambda t: -int(t.get("treasury_gold", 0)))[:5]
    hub_lines = [
        f"- {obj_ref(format_canonical_entity_id('loc', str(t.get('form_key') or ''), fallback_id=str(t.get('id') or '')), fallback_text=str(t.get('name_ru') or ''))}: "
        f"казна {t.get('treasury_gold')} зол., процветание {t.get('prosperity')}%, "
        f"владелец — {obj_ref('fact:skylive:' + str(t.get('owner_faction_id')) if t.get('owner_faction_id') else '', fallback_text=str(fnames.get(t.get('owner_faction_id', ''), t.get('owner_faction_id', ''))))}"
        for t in top_hubs
    ]

    # Sample province rumors
    seen_rumors: list[str] = []
    for tr in snapshot.get("terrain_rumors", []):
        for r in tr.get("rumors") or []:
            if r not in seen_rumors:
                seen_rumors.append(r)
            if len(seen_rumors) >= 6:
                break
        if len(seen_rumors) >= 6:
            break

    lines = [
        "{% if render_mode == \"full\" or render_mode == \"action\" %}",
        "## Хроника живого мира SkyLive (10 лет симуляции до прихода игрока)",
        f"Текущая дата в мире: {date_ru}. За десять лет без «Избранного» Скайрим прожил самостоятельную историю:",
        f"- Именных жителей в провинции: {living_now} (из прежних именных погибло {base_deaths}, прибыло переселенцев: {migrants}).",
        f"- Произошло {battles} крупных стычек на дорогах и в руинах, {dragon_raids} драконьих налётов, {expeditions} автономных экспедиций и выполнено {contracts} мировых контрактов.",
        "",
        "### Прославленные авантюристы и заметные фигуры десятилетия:",
        *hero_lines,
        "",
        "### Крупнейшие оплоты экономики:",
        *hub_lines,
        "",
        "### Правящие дворы и управители владений (4Э 211):",
        *build_hold_court_lines(None, detailed=True),
        "",
        "### Последние слухи, дошедшие до таверн:",
        *[f"- {r}" for r in seen_rumors],
        "{% endif %}",
    ]
    return "\n".join(lines) + "\n"


async def process_npc_async(
    npc: dict[str, Any],
    idx: dict[str, Any],
    matched: IndexedCard | None,
    prompt_file: str,
    mode: str,
    dry_run_llm: bool,
    model: str,
    api_base: str,
    api_key: str,
    cache_con: sqlite3.Connection,
    cache_lock: asyncio.Lock,
    sem: asyncio.Semaphore,
    force_regen: bool,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Generate/cache 10 blocks for one NPC."""
    facts = build_npc_fact_sheet(npc, idx)
    facts_hash = compute_facts_hash(facts)
    preserved = matched.preserved_overlay if matched else {}
    effective_mode = "dry_run_llm" if dry_run_llm else mode
    cache_key = f"{facts['form_key']}|{facts_hash}|{effective_mode}|{model}"

    if not force_regen:
        async with cache_lock:
            row = cache_con.execute(
                "SELECT blocks_json FROM bio_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row:
            cached_blocks = json.loads(row[0])
            ok, _ = validate_prompt_blocks(cached_blocks)
            if ok:
                meta = {
                    "uid": facts["uid"],
                    "form_key": facts["form_key"],
                    "editor_id": facts["editor_id"],
                    "name_ru": facts["name_ru"],
                    "name_en": facts["name_en"],
                    "alive": facts["alive"],
                    "is_migrant": facts["is_migrant"],
                    "prompt_file": prompt_file,
                    "prompt_source": (
                        "preserved_overlay_blocks"
                        if preserved
                        else ("existing_filename_regenerated" if matched else "new_skylive_card")
                    ),
                    "generation_mode": f"{effective_mode}_cached",
                    "facts_hash": facts_hash,
                }
                return cached_blocks, meta

    gen_mode = effective_mode
    blocks: dict[str, str] | None = None

    if dry_run_llm:
        async with sem:
            _msgs = build_llm_messages(facts, preserved)
            await asyncio.sleep(0)
            sim_obj = build_deterministic_blocks(facts, preserved_overlay=preserved)
            raw_json = json.dumps(sim_obj, ensure_ascii=False)
            parsed = json.loads(raw_json)
            blocks = {k: str(parsed[k]).strip() for k in PROMPT_BLOCKS if k in parsed}
            # Enforce exact preserved overlay blocks
            for b, val in preserved.items():
                if has_cyrillic(val):
                    blocks[b] = val.strip()
            ok, _errs = validate_prompt_blocks(blocks)
            if not ok:
                blocks = build_deterministic_blocks(facts, preserved_overlay=preserved)
                gen_mode = "llm_fallback"
    elif mode == "llm":
        async with sem:
            try:
                if not api_key:
                    raise RuntimeError("No LLM API key provided")
                messages = build_llm_messages(facts, preserved)
                candidate = await asyncio.to_thread(
                    _call_chat_completions_sync, api_base, api_key, model, messages
                )
                for b, val in preserved.items():
                    if has_cyrillic(val):
                        candidate[b] = val.strip()
                ok, _errs = validate_prompt_blocks(candidate)
                if not ok:
                    raise ValueError(f"LLM block validation failed: {_errs}")
                blocks = candidate
            except Exception:
                blocks = build_deterministic_blocks(facts, preserved_overlay=preserved)
                gen_mode = "llm_fallback"
    else:
        blocks = build_deterministic_blocks(facts, preserved_overlay=preserved)

    assert blocks is not None
    now_iso = datetime.now(timezone.utc).isoformat()
    async with cache_lock:
        cache_con.execute(
            """
            INSERT INTO bio_cache(cache_key, form_key, facts_hash, mode, model, blocks_json, prompt_file, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                blocks_json = excluded.blocks_json,
                prompt_file = excluded.prompt_file,
                created_at = excluded.created_at
            """,
            (
                cache_key,
                facts["form_key"],
                facts_hash,
                gen_mode,
                model,
                json.dumps(blocks, ensure_ascii=False),
                prompt_file,
                now_iso,
            ),
        )
        cache_con.commit()

    meta = {
        "uid": facts["uid"],
        "form_key": facts["form_key"],
        "editor_id": facts["editor_id"],
        "name_ru": facts["name_ru"],
        "name_en": facts["name_en"],
        "alive": facts["alive"],
        "is_migrant": facts["is_migrant"],
        "prompt_file": prompt_file,
        "prompt_source": (
            "preserved_overlay_blocks"
            if preserved
            else ("existing_filename_regenerated" if matched else "new_skylive_card")
        ),
        "generation_mode": gen_mode,
        "facts_hash": facts_hash,
    }
    return blocks, meta


async def run_generation_async(args: argparse.Namespace) -> dict[str, Any]:
    snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
    idx = build_snapshot_indexes(snapshot)
    card_index = index_existing_skyrimnet_cards(Path(args.skyrimnet_root))

    target_npcs: list[dict[str, Any]] = [
        n for n in snapshot.get("npcs", [])
        if args.include_migrants or not n.get("is_migrant", False)
    ]
    if args.limit and args.limit > 0:
        target_npcs = target_npcs[: args.limit]

    used_filenames: set[str] = set()
    plan_items: list[tuple[dict[str, Any], IndexedCard | None, str]] = []
    for npc in target_npcs:
        matched = match_indexed_card(npc, card_index)
        pfile = resolve_prompt_filename(npc, matched, used_filenames)
        plan_items.append((npc, matched, pfile))

    out_dir = Path(args.out_dir)
    bundle_dir = out_dir / "skylive_skyrimnet_bundle"
    char_out_dir = bundle_dir / "prompts" / "characters"
    sub_out_dir = bundle_dir / "prompts" / "submodules" / "character_bio"
    char_out_dir.mkdir(parents=True, exist_ok=True)
    sub_out_dir.mkdir(parents=True, exist_ok=True)

    api_key = os.environ.get(args.api_key_env) or os.environ.get("OPENAI_API_KEY") or ""
    cache_con = init_bio_cache(Path(args.cache_db))
    cache_lock = asyncio.Lock()
    sem = asyncio.Semaphore(max(1, args.concurrency))

    try:
        tasks = [
            process_npc_async(
                npc=npc,
                idx=idx,
                matched=matched,
                prompt_file=pfile,
                mode=args.mode,
                dry_run_llm=args.dry_run_llm,
                model=args.model,
                api_base=args.api_base,
                api_key=api_key,
                cache_con=cache_con,
                cache_lock=cache_lock,
                sem=sem,
                force_regen=args.force_regen,
            )
            for npc, matched, pfile in plan_items
        ]
        results = await asyncio.gather(*tasks)
    finally:
        cache_con.close()

    entries: list[dict[str, Any]] = []
    source_counts: dict[str, int] = {}
    mode_counts: dict[str, int] = {}
    for (npc, _matched, pfile), (blocks, meta) in zip(plan_items, results):
        header = (
            f"SkyLive Character Form={meta['form_key']} NameRU={meta['name_ru']} "
            f"Alive={meta['alive']} Source={meta['prompt_source']}"
        )
        rendered = render_prompt_card(
            blocks,
            header_comment=header,
            lore_owner=format_canonical_npc_id(str(meta["form_key"])),
        )
        (char_out_dir / pfile).write_text(rendered, encoding="utf-8", newline="\n")
        entries.append(meta)
        source_counts[meta["prompt_source"]] = source_counts.get(meta["prompt_source"], 0) + 1
        mode_counts[meta["generation_mode"]] = mode_counts.get(meta["generation_mode"], 0) + 1

    # Write bundle manifest.json
    bundle_manifest = {
        "id": "skylive.worldgen",
        "type": "bundle",
        "title": "SkyLive 10-Year World-Gen Bios",
        "tagline": "Живые русскоязычные биографии и мигранты по итогам 10-летней симуляции SkyLive.",
        "author": "skylive",
        "version": "1.0.0",
        "min_skyrimnet_version": "0.30.0",
    }
    (bundle_dir / "manifest.json").write_text(
        json.dumps(bundle_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Write 0135_skylive_world_context.prompt
    world_ctx = render_world_context_submodule(snapshot, idx)
    (sub_out_dir / "0135_skylive_world_context.prompt").write_text(
        world_ctx, encoding="utf-8", newline="\n"
    )

    bio_manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "world_date_ru": idx["date_ru"],
        "total_cards": len(entries),
        "indexed_skyrimnet_cards": len(card_index),
        "source_counts": source_counts,
        "mode_counts": mode_counts,
        "bundle_dir": str(bundle_dir),
        "entries": entries,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "bio_manifest.json").write_text(
        json.dumps(bio_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return bio_manifest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Generate SkyrimNet .prompt bios from SkyLive World-Gen snapshot")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--skyrimnet-root", default="Data/SKSE/Plugins/SkyrimNet")
    p.add_argument("--out-dir", default="src/skylive/output/stage2")
    p.add_argument("--mode", choices=["deterministic", "llm"], default="deterministic")
    p.add_argument("--dry-run-llm", action="store_true")
    p.add_argument("--cache-db", default="")
    p.add_argument("--model", default="google/gemini-2.5-flash")
    p.add_argument("--api-base", default=os.environ.get("SKYLIVE_LLM_API_BASE", "https://openrouter.ai/api/v1"))
    p.add_argument("--api-key-env", default="OPENROUTER_API_KEY")
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--include-migrants", action="store_true")
    p.add_argument("--force-regen", action="store_true")
    ns = p.parse_args(argv)
    if not ns.cache_db:
        ns.cache_db = str(Path(ns.out_dir) / "bio_cache.sqlite")
    return ns


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = asyncio.run(run_generation_async(args))
    print(
        f"SkyLive bios generated: total={summary['total_cards']} | "
        f"indexed_skyrimnet={summary['indexed_skyrimnet_cards']} | "
        f"sources={summary['source_counts']} | modes={summary['mode_counts']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
