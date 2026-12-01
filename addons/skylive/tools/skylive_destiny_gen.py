#!/usr/bin/env python3
"""SkyLive Patron Goddess Voice & Hidden Destiny Dossier Generator (4-stage LLM + deterministic fallback)."""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - optional fallback handled cleanly
    yaml = None  # type: ignore

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from skylive_bio_common import (  # noqa: E402
    PROMPT_BLOCKS,
    canonical_form_key,
    normalize_name_key,
    race_ru,
    render_prompt_card,
    role_ru,
    validate_prompt_blocks,
)
from skyrimnet_memory_reset import ensure_safe_target_db  # noqa: E402

ROOT_DIR = TOOLS_DIR.parents[2]
DEFAULT_OPENROUTER_YAML = ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "config" / "OpenRouter.yaml"
DEFAULT_DIALOGUE_PROMPT = ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "overlay" / "prompts" / "dialogue_response.prompt"
DEFAULT_INSTRUCTIONS_PROMPT = (
    ROOT_DIR
    / "Data"
    / "SKSE"
    / "Plugins"
    / "SkyrimNet"
    / "overlay"
    / "prompts"
    / "submodules"
    / "system_head"
    / "0010_instructions.prompt"
)
DEFAULT_GODS_SKNPACK = ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "overlay" / "knowledge" / "gods.sknpack"
DEFAULT_OPENROUTER_UPSTREAM = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_DESTINY_MODEL = "mistralai/mistral-medium-3-5"
DEFAULT_VOICE_ID = "femalecondescending"


class DestinyLLMError(RuntimeError):
    """Raised when an LLM call fails or returns invalid structured JSON (never holds secrets)."""


# Canonical 31 base goddesses matching Data/SKSE/Plugins/SkyrimNet/overlay/entities/*_virtual.entity.yaml
BASE_DEITIES: dict[str, dict[str, Any]] = {
    "akatosh": {
        "entity_name": "Akatosh",
        "display_name_ru": "Акатош",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "время, клятвы, порядок, драконья кровь и необратимость сроков",
        "tone_ru": "властный, размеренный, безжалостный к нарушенным клятвам",
        "appearance_ru": "Высокая царственная женщина с золотисто-бронзовой кожей, загнутыми рогами и драконьими крыльями, обнажённая под пурпурно-золотым плащом.",
    },
    "arkay": {
        "entity_name": "Arkay",
        "display_name_ru": "Аркей",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "жизнь, смерть, погребальные обряды и граница между живыми и мёртвыми",
        "tone_ru": "спокойный, погребально-строгий, холодный и неумолимый",
        "appearance_ru": "Стройная бледная женщина с длинными чёрными волосами из-под траурного плаща, с весами и чашей пепла.",
    },
    "auriel": {
        "entity_name": "Auriel",
        "display_name_ru": "Ауриэль",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "солнечный свет, эльфийская древность, строгий порядок и небесный суд",
        "tone_ru": "надменный, кристально-ясный, древний и нетерпимый к грязи",
        "appearance_ru": "Золотокожая эльфийская богиня с короной из солнечных лучей и пылающим диском в воздетых руках.",
    },
    "azura": {
        "entity_name": "Azura",
        "display_name_ru": "Азура",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "рассвет, закат, нити судьбы, пророчества, тайна и кара за гордыню",
        "tone_ru": "величественный, загадочный, ревнивый и требовательный к верности",
        "appearance_ru": "Женщина с тёмно-бронзовой кожей, короной из роз и звёзд, держащая полумесяц и сияющую звезду.",
    },
    "boethiah": {
        "entity_name": "Boethiah",
        "display_name_ru": "Боэтия",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "интриги, предательство, тайные клинки, свержение слабых и испытание кровью",
        "tone_ru": "язвительный, хищный, провоцирующий, проверяющий на прочность",
        "appearance_ru": "Пепельнокожая женщина в глубоком капюшоне, с зазубренным мечом и змеями у ног.",
    },
    "clavicus_vile": {
        "entity_name": "Clavicus Vile",
        "display_name_ru": "Клавикус Вайл",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "сделки, долговые расписки, желания с двойным дном и невыгодная цена",
        "tone_ru": "насмешливый, лукавый, деловой и всегда помнящий мелкий шрифт договора",
        "appearance_ru": "Лукавая женщина с бараньими рогами у висков, поясом из печатей договоров и рогатой маской в руке.",
    },
    "dibella": {
        "entity_name": "Dibella",
        "display_name_ru": "Дибелла",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "красота, плоть, страсть, музыка, соблазн и искреннее влечение",
        "tone_ru": "томный, чувственный, знающий цену телу и не терпящий ханжества",
        "appearance_ru": "Грациозная женщина с венком из живых цветов и полупрозрачным шёлком на бёдрах.",
    },
    "hermaeus_mora": {
        "entity_name": "Hermaeus Mora",
        "display_name_ru": "Хермеус Мора",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "запретные знания, украденная память, древние архивы и цена любопытства",
        "tone_ru": "тягучий, шуршащий как страницы, любопытный и бесстрастный к боли смертных",
        "appearance_ru": "Загадочная женская фигура в распахнутых рунных мантиях с щупальцами, свитками и потоком букв в волосах.",
    },
    "hircine": {
        "entity_name": "Hircine",
        "display_name_ru": "Хирсин",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "охота, кровавый след, выносливость добычи и закон зверя",
        "tone_ru": "азартный, первобытный, уважающий лишь того, кто бежит или кусается",
        "appearance_ru": "Мускулистая загорелая охотница с оленьими рогами, копьём и жёлтыми звериными глазами.",
    },
    "julianos": {
        "entity_name": "Julianos",
        "display_name_ru": "Юлианос",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "логика, учёность, законы магии, судебные протоколы и холодный разум",
        "tone_ru": "сухой, ироничный, аналитичный и язвительный к глупости",
        "appearance_ru": "Высокая темноволосая женщина со строгим взглядом, книгой, посохом и чернилами на пальцах.",
    },
    "jyggalag": {
        "entity_name": "Jyggalag",
        "display_name_ru": "Джиггалаг",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "абсолютный порядок, предсказуемость, кристальная симметрия и отсечение лишнего",
        "tone_ru": "ледяной, бесстрастный, рубящий слова как геометрические грани",
        "appearance_ru": "Неподвижная бледная женщина с белыми волосами, кристаллической короной и прямым двуручным мечом.",
    },
    "kynareth": {
        "entity_name": "Kynareth",
        "display_name_ru": "Кинарет",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "ветер, дождь, дикие тропы, моря и суровая переменчивость неба",
        "tone_ru": "свежий, порывистый, прямой как горный ветер",
        "appearance_ru": "Стройная сильная женщина с листьями и перьями в светло-русых волосах.",
    },
    "magnus": {
        "entity_name": "Magnus",
        "display_name_ru": "Магнус",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "солнце, исток магии, замысел мира и отстранённый взгляд зодчей",
        "tone_ru": "высокомерно-ясный, ослепительный, смотрящий сквозь смертную суету",
        "appearance_ru": "Сияющая золотоволосая женщина в мантии с рунами Этериуса и посохом с солнечным камнем.",
    },
    "malacath": {
        "entity_name": "Malacath",
        "display_name_ru": "Малакат",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "изгнанные, проклятые, клятвопреступники и месть за поруганную честь",
        "tone_ru": "грубый, жёсткий, презирающий жалость и трусость",
        "appearance_ru": "Крепкая орочья воительница с клыками, грубой шкурой на плечах и огромным клинком.",
    },
    "mara": {
        "entity_name": "Mara",
        "display_name_ru": "Мара",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "родство, узы крови, сострадание, долги сердца и тёплый очаг",
        "tone_ru": "мягкий, но взыскательный, не прощающий жестокости к близким",
        "appearance_ru": "Зрелая женщина с тёмными волосами под капюшоном, плащом с золотыми кругами и обрядовой чашей.",
    },
    "mehrunes_dagon": {
        "entity_name": "Mehrunes Dagon",
        "display_name_ru": "Мехрунес Дагон",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "разрушение, бунт, пепел прежнего мира и кровавый перелом",
        "tone_ru": "яростный, громовой, требующий ломать замки и сжигать старые долги",
        "appearance_ru": "Исполинская краснокожая четырёхрукая воительница с закрученными рогами и широким мечом.",
    },
    "mephala": {
        "entity_name": "Mephala",
        "display_name_ru": "Мефала",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "тайны, паутина сплетен, яд, похоть и убийства ради выгоды",
        "tone_ru": "ласково-ядовитый, двусмысленный, шепчущий о чужих пороках",
        "appearance_ru": "Гибкая тёмная женщина с паучьими глазами, шестью руками и чёрной шёлковой паутиной на бёдрах.",
    },
    "meridia": {
        "entity_name": "Meridia",
        "display_name_ru": "Меридия",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "очищающий свет, ненависть к нежити и беспощадная воля без права отказа",
        "tone_ru": "ослепительный, властный, не терпящий возражений и полутонов",
        "appearance_ru": "Величественная белокрылая женщина с горящими солнечным светом глазами.",
    },
    "molag_bal": {
        "entity_name": "Molag Bal",
        "display_name_ru": "Молаг Бал",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "господство, цепи, сломленная воля, вымогательство и жестокие узы",
        "tone_ru": "тяжёлый, давящий, ледяной и уничижительный к слабым",
        "appearance_ru": "Грозная рогатая женщина в железных цепях и шипастых пластинах с булавой.",
    },
    "namira": {
        "entity_name": "Namira",
        "display_name_ru": "Намира",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "тьма, гниение, падаль, забытые подземелья и древний голод",
        "tone_ru": "сырой, шепчущий из темноты, без брезгливости к грязи и костям",
        "appearance_ru": "Бледная измождённая женщина в ветхом балахоне с крыльями ночного насекомого.",
    },
    "nocturnal": {
        "entity_name": "Nocturnal",
        "display_name_ru": "Ноктюрнал",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "ночь, воровская удача, тени, контрабанда и сокрытые следы",
        "tone_ru": "сухой, скрытный, равнодушный к оправданиям и ценящий тишину",
        "appearance_ru": "Загадочная женщина в глубоком ночном капюшоне в окружении чёрных воронов.",
    },
    "peryite": {
        "entity_name": "Peryite",
        "display_name_ru": "Периит",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "хвори, природное равновесие, лихорадки и неизбежная расплата плоти",
        "tone_ru": "хриплый, методичный, равнодушный как диагноз лекаря",
        "appearance_ru": "Худая женщина с зеленоватой кожей, рваными повязками и ритуальной чашей.",
    },
    "sanguine": {
        "entity_name": "Sanguine",
        "display_name_ru": "Сангвин",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "кутёж, пьяные клятвы, бордели, порочные сделки и забытое наутро",
        "tone_ru": "насмешливый, распутный, весёлый с гнильцой похмелья",
        "appearance_ru": "Румяная рыжеволосая женщина с венком из винограда и золотым кубком вина.",
    },
    "sheogorath": {
        "entity_name": "Sheogorath",
        "display_name_ru": "Шеогорат",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "безумие, провалы памяти, абсурдные наваждения и трещины в рассудке",
        "tone_ru": "переменчивый, едкий, пугающе весёлый и непредсказуемый",
        "appearance_ru": "Эксцентричная женщина с разноцветными волосами, разными глазами и тростью с черепом.",
    },
    "shor": {
        "entity_name": "Shor",
        "display_name_ru": "Шор",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "нордская судьба, павшие в бою, Совнгард и упрямство перед смертью",
        "tone_ru": "суровый, хрипловато-теплый, уважающий стойкость и прямоту",
        "appearance_ru": "Высокая воительница с серо-синей кожей в тяжёлом меховом плаще.",
    },
    "sithis": {
        "entity_name": "Sithis",
        "display_name_ru": "Ситис",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "Пустота, заказные убийства, тишина после выдоха и обрыв всех нитей",
        "tone_ru": "пустой, шуршащий, лишённый человеческого тепла",
        "appearance_ru": "Призрачная женская фигура из чёрного тумана, костей и дымного савана со звёздной пустотой под капюшоном.",
    },
    "stendarr": {
        "entity_name": "Stendarr",
        "display_name_ru": "Стандарр",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "суровое милосердие, расплата с нечистью, долг защитницы и шрамы службы",
        "tone_ru": "тяжёлый, прямолинейный, строгий как устав дозорной",
        "appearance_ru": "Крепкая коротковолосая женщина со шрамом на щеке, щитом и боевым молотом.",
    },
    "talos": {
        "entity_name": "Talos",
        "display_name_ru": "Талос",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "война, имперская власть, запрещённая вера, измена и цена завоеваний",
        "tone_ru": "командный, жёсткий, пахнущий сталью и дымом походов",
        "appearance_ru": "Высокая широкоплечая воительница в крылатом шлеме с двуручным мечом.",
    },
    "vaermina": {
        "entity_name": "Vaermina",
        "display_name_ru": "Ваэрмина",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "сны, кошмары, похищенные воспоминания и чужой ужас",
        "tone_ru": "шепчущий, вкрадчивый, ковыряющий свежие шрамы памяти",
        "appearance_ru": "Высокая женщина с тёмно-синей кожей, жёлтой змеёй на плечах и сферой снов.",
    },
    "yffre": {
        "entity_name": "Yffre",
        "display_name_ru": "И'ффре",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "леса, звери, песни корней, Зелёный пакт и память земли",
        "tone_ru": "шелестящий как листва, спокойный, но требовательный к долгу перед живым",
        "appearance_ru": "Стройная женщина с нежно-зелёной кожей и волосами из мха и живых лоз.",
    },
    "zenithar": {
        "entity_name": "Zenithar",
        "display_name_ru": "Зенитар",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "ремесло, торговля, честный расчёт, долги и труд до пота",
        "tone_ru": "деловой, приземлённый, считающий каждую монету и не любящий тунеядцев",
        "appearance_ru": "Дородная уверенная женщина с золотым обручем, ремесленным молотом и торговыми весами.",
    },
}

# Canonical 21 rare Wintersun racial/esoteric deities (female pantheon, 21+)
RARE_WINTERSUN_DEITIES: dict[str, dict[str, Any]] = {
    "syrabane": {
        "entity_name": "Syrabane",
        "display_name_ru": "Сирабейн",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "древнее эльфийское чародейство, запретные руны, мор и спасение кольцом",
        "tone_ru": "холодно-учёный, стремительный, привыкший к магическому риску",
        "appearance_ru": "Стройная альтмерская богиня в распахнутой серебристой мантии с рунными браслетами, тяжёлыми грудями и светящимся перстнем.",
    },
    "phynaster": {
        "entity_name": "Phynaster",
        "display_name_ru": "Финастер",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "долгий шаг, границы времени, уцелевшие странницы и бегство от смерти",
        "tone_ru": "размеренный, терпеливый, насмешливый к спешке смертных",
        "appearance_ru": "Гибкая эльфийская путница с обветренной золотистой кожей, плащом странствий на одном плече и обнажённым сильным телом.",
    },
    "trinimac": {
        "entity_name": "Trinimac",
        "display_name_ru": "Тринимак",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "древняя воинская доблесть, честь без пощады и падение гордых",
        "tone_ru": "стальной, бескомпромиссный, отзывающийся эхом былых сеч",
        "appearance_ru": "Высокая золочёная воительница в обрывках древнего латного плаща, с широкими бёдрами, шрамами и мечом.",
    },
    "xarxes": {
        "entity_name": "Xarxes",
        "display_name_ru": "Зарксес",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "тайные родословные, сгоревшие архивы, переписанные хроники и забытые имена",
        "tone_ru": "тихий, скрупулёзный, говорящий как хранительница чёрных списков",
        "appearance_ru": "Зрелая альтмерка с чернильными пальцами, свитками родословных и распахнутой тёмно-синей накидкой.",
    },
    "zen": {
        "entity_name": "Z'en",
        "display_name_ru": "З'ен",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "труд в лесах и портах, расплата за чужое добро и тихая выдержка",
        "tone_ru": "трезвый, скупой на слова, проверяющий цену каждого шага",
        "appearance_ru": "Приземистая сильная босмерская богиня с кожаным поясом ремесленницы, широкими бёдрами и весами из кости.",
    },
    "tall_papa": {
        "entity_name": "Tall Papa",
        "display_name_ru": "Высокий Папа",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "далёкие тропы, навигация среди песков и звёзд, переход за грань",
        "tone_ru": "глубокий, спокойный, ведущий через чужие берега и пустоши",
        "appearance_ru": "Высокая темнокожая богиня пустынь в золотых обручах, с звёздной картой в руках и обнажённым гордым станом.",
    },
    "hoon_ding": {
        "entity_name": "HoonDing",
        "display_name_ru": "ХунДинг",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "прокладывание пути силой, упрямый прорыв и расчистка преград кровью",
        "tone_ru": "резкий, боевой, не признающий тупиков и оправданий",
        "appearance_ru": "Атлетичная редгардская воительница с кривой саблей, шрамом через ключицу и алым плащом на одном плече.",
    },
    "ebonarm": {
        "entity_name": "Ebonarm",
        "display_name_ru": "Эбонарм",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "чёрная сталь, наёмные войны, старые раны и ненависть к даэдрической нечисти",
        "tone_ru": "хриплый, казарменный, безжалостный к трусам",
        "appearance_ru": "Широкоплечая воительница с эбонитовой правой рукой-протезом, обнажённым сильным телом и чёрным знаменем.",
    },
    "baan_dar": {
        "entity_name": "Baan Dar",
        "display_name_ru": "Баан Дар",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "плутовство бродяг, контрабанда, ловкость отчаянных и выживание в грязи",
        "tone_ru": "дерзкий, уличный, с хитрой усмешкой старой бродяги",
        "appearance_ru": "Гибкая каджитка-разбойница с повязкой на бедре, связкой отмычек и наглой ухмылкой.",
    },
    "rajhin": {
        "entity_name": "Rajhin",
        "display_name_ru": "Раджин",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "кража чужих теней, тайные проходы, кольцо лжи и бесшумные сделки",
        "tone_ru": "мяукающе-лукавый, шепчущий, ускользающий от прямых ответов",
        "appearance_ru": "Пышная каджитка с шелковым чёрным шарфом, семью тенями за спиной и цепкими когтями.",
    },
    "morwha": {
        "entity_name": "Morwha",
        "display_name_ru": "Морва",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "плодовитость, жатва, телесное притяжение, клятвы брака и ревнивый очаг",
        "tone_ru": "тёплый, но властный и собственнический",
        "appearance_ru": "Четырёхрукая темнокожая богиня с пышной грудью, широкими бёдрами и золотыми кольцами на запястьях.",
    },
    "totems": {
        "entity_name": "The Old Ways",
        "display_name_ru": "Древние Пути",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "древние звериные духи нордов — Сова, Змей, Лисица, Волк и Дракон",
        "tone_ru": "многоголосый, древний, пахнущий могильной землёй и дымом",
        "appearance_ru": "Женщина в шкурах волка и рогах совы, с костяными бусами на обнажённой груди и татуировками древних рун.",
    },
    "riddle_thar": {
        "entity_name": "Riddle'Thar",
        "display_name_ru": "Риддл'Тар",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "лунный танец, сахарный дурман, двойная правда и путаница судеб",
        "tone_ru": "певучий, загадочный, говорящий полуправдами лунной тропы",
        "appearance_ru": "Стройная танцовщица в лунном серебре с татуировками Массера и Секунды на бёдрах.",
    },
    "satakal": {
        "entity_name": "Satakal",
        "display_name_ru": "Сатакал",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "сброшенная кожа, голодный круговорот миров и перерождение через потерю",
        "tone_ru": "шипящий, безжалостный, напоминающий, что старая шкура уже содрана",
        "appearance_ru": "Длинноволосая богиня со змеиной чешуёй на бёдрах и плечах, сбрасывающая ветхий шёлк.",
    },
    "sai": {
        "entity_name": "Sai",
        "display_name_ru": "Сай",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "слепая удача, кости в таверне, спасение на краю плахи и внезапный поворот",
        "tone_ru": "игривый, азартный, без жалости к проигравшим",
        "appearance_ru": "Весёлая ясноглазая женщина с игральными костями на поясе и распахнутым дорожным плащом.",
    },
    "leki": {
        "entity_name": "Leki",
        "display_name_ru": "Леки",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "фехтование, духи клинка, безрассудный вызов и смертельный танец стали",
        "tone_ru": "быстрый, колкий, проверяющий скорость мысли и руки",
        "appearance_ru": "Поджарая редгардская фехтовальщица с двумя изогнутыми клинками и шёлковым поясом на обнажённых бёдрах.",
    },
    "the_hist": {
        "entity_name": "The Hist",
        "display_name_ru": "Хист",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "древний сок корней, коллективная память ящеров и чужая кровь в жилах",
        "tone_ru": "влажный, нечеловечески спокойный, говорящий из-под коры и болот",
        "appearance_ru": "Женская фигура из тёмной древесной коры и янтарной смолы с сияющими зелёными глазами.",
    },
    "st_alessia": {
        "entity_name": "St. Alessia",
        "display_name_ru": "Святая Алессия",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "восстание рабов, кровь завета, имперская святыня и тяжёлая свобода",
        "tone_ru": "суровый, гордый, знающий цену кандалов и бунта",
        "appearance_ru": "Величественная женщина в разорванных цепях на запястьях и имперском алом плаще на обнажённых плечах.",
    },
    "mannimarco": {
        "entity_name": "Mannimarco",
        "display_name_ru": "Маннимарко",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "некромантия, чёрные камни душ, вырванная память и власть над прахом",
        "tone_ru": "ледяной, надменный, смакующий власть над живыми и мёртвыми",
        "appearance_ru": "Бледная высокая чародейка в костяной короне и тёмном саване, с чёрным камнем душ в ладони.",
    },
    "the_all_maker": {
        "entity_name": "The All-Maker",
        "display_name_ru": "Создатель Всего",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "камни Солстхейма, ледяной ветер, испытание земли и возврат долга природе",
        "tone_ru": "древний, гулкий, суровый как скаальская зима",
        "appearance_ru": "Зрелая северная богиня в белых мехах поверх обнажённого сильного тела, окружённая инеем и шестью камнями.",
    },
    "the_magna_ge": {
        "entity_name": "The Magna-Ge",
        "display_name_ru": "Магна-Ге",
        "voice_id": DEFAULT_VOICE_ID,
        "sphere_ru": "звёздные бреши Этериуса, преломлённый свет и бегство из смертной клетки",
        "tone_ru": "отчуждённый, искрящийся, пугающе далёкий от людских законов",
        "appearance_ru": "Высокая женщина из звёздного света и тёмного шёлка с призмой в груди и россыпью созвездий на коже.",
    },
}

DEITY_ALIASES: dict[str, str] = {
    "jephre": "yffre",
    "auriel": "auriel",
    "auri_el": "auriel",
    "clavicusvile": "clavicus_vile",
    "hermaeusmora": "hermaeus_mora",
    "hermamora": "hermaeus_mora",
    "mehrunesdagon": "mehrunes_dagon",
    "molagbal": "molag_bal",
    "tallpapa": "tall_papa",
    "hoonding": "hoon_ding",
    "thehoonding": "hoon_ding",
    "the_hoonding": "hoon_ding",
    "the_hoon_ding": "hoon_ding",
    "baandar": "baan_dar",
    "riddlethar": "riddle_thar",
    "thehist": "the_hist",
    "hist": "the_hist",
    "stalessia": "st_alessia",
    "saintalessia": "st_alessia",
    "alessia": "st_alessia",
    "theallmaker": "the_all_maker",
    "allmaker": "the_all_maker",
    "themagnage": "the_magna_ge",
    "magnage": "the_magna_ge",
    "oldways": "totems",
    "theoldways": "totems",
    "old_ways": "totems",
    "the_old_ways": "totems",
    "animalgods": "totems",
    "theanimalgods": "totems",
    "animal_gods": "totems",
    "the_animal_gods": "totems",
}

BASE_DEITY_KEYS: frozenset[str] = frozenset(BASE_DEITIES.keys())
RARE_WINTERSUN_DEITY_KEYS: frozenset[str] = frozenset(RARE_WINTERSUN_DEITIES.keys())
ALL_DEITY_KEYS: frozenset[str] = BASE_DEITY_KEYS | RARE_WINTERSUN_DEITY_KEYS

_BANNED_CLICHES_RU: tuple[str, ...] = (
    "избранный довакин",
    "избранная довакин",
    "потерянный принц",
    "потерянная принцесса",
    "наследник престола",
    "обычный наёмник",
    "обычная наёмница",
    "герой пророчества",
    "героиня пророчества",
)

_TALKABLE_ROLES: frozenset[str] = frozenset({
    "innkeeper",
    "merchant",
    "blacksmith",
    "priest",
    "mage",
    "court_mage",
    "bard",
    "steward",
    "housecarl",
    "guard_captain",
    "guard",
    "citizen",
    "farmer",
    "miner",
    "hunter",
    "adventurer",
    "mercenary",
    "carriage_driver",
    "jarl_ruler",
    "companion",
})

_HOSTILE_ROLES: frozenset[str] = frozenset({"bandit", "forsworn", "vampire", "necromancer"})


def sanitize_inja_text(text: Any) -> str:
    """Strip or neutralize Inja delimiters and control breaks from dynamic strings."""
    raw = str(text or "")
    cleaned = raw.replace("{{", "(").replace("}}", ")").replace("{%", "(").replace("%}", ")")
    cleaned = cleaned.replace("{#", "(").replace("#}", ")")
    cleaned = re.sub(r"\[[ \t]*(?:system|end system|user|end user|cache|end cache)[ \t]*\]", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[\r\n\t]+", " ", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def sanitize_inja_multiline(text: Any) -> str:
    """Sanitize multi-paragraph prose for Inja submodules while preserving clean paragraphs."""
    raw = str(text or "")
    cleaned = raw.replace("{{", "(").replace("}}", ")").replace("{%", "(").replace("%}", ")")
    cleaned = cleaned.replace("{#", "(").replace("#}", ")")
    cleaned = re.sub(r"\[[ \t]*(?:system|end system|user|end user|cache|end cache)[ \t]*\]", "", cleaned, flags=re.IGNORECASE)
    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in raw_lines(cleaned)]
    out_lines: list[str] = []
    prev_blank = False
    for ln in lines:
        if not ln:
            if not prev_blank and out_lines:
                out_lines.append("")
            prev_blank = True
        else:
            out_lines.append(ln)
            prev_blank = False
    return "\n".join(out_lines).strip()


def raw_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def sanitize_inja_literal(text: Any) -> str:
    """Escape text safe to place inside a double-quoted Inja string literal."""
    return sanitize_inja_text(text).replace("\\", "/").replace('"', "'")


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text so readers never observe partial files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(f"{path}.tmp.{os.getpid()}")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def assert_safe_destiny_target(target: Path, *, allow_live_data: bool = False) -> None:
    """Never write to SkyrimNet/overlay or SkyrimNet/saves; enforce allow_live_data for Data/."""
    parts_low = [p.lower() for p in target.resolve().parts]
    for i, part in enumerate(parts_low[:-1]):
        if part == "skyrimnet" and parts_low[i + 1] in ("overlay", "saves"):
            raise PermissionError(f"Refusing to modify protected SkyrimNet/{parts_low[i + 1]} path: {target}")
    if "overlay" in parts_low and "skyrimnet" in parts_low:
        raise PermissionError(f"Refusing to modify protected SkyrimNet overlay path: {target}")
    if "saves" in parts_low and "skyrimnet" in parts_low:
        raise PermissionError(f"Refusing to modify protected SkyrimNet saves path: {target}")
    ensure_safe_target_db(target, allow_live_data=allow_live_data)


def safe_save_id_slug(save_id: str) -> str:
    """Return filesystem-safe save ID token for player_destiny_<id>.json."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(save_id or "").strip()).strip("._")
    return cleaned or "default"


def normalize_sandbox_form_key(form_key: str) -> str:
    """Normalize form_key to canonical `<plugin_lower>:<HEX6_UPPER>` (using `skylive_sandbox.esp`)."""
    canon = canonical_form_key(form_key)
    if ":" not in canon:
        return canon
    plugin, hex_part = canon.split(":", 1)
    hx6 = re.sub(r"[^0-9A-F]", "", hex_part).upper().zfill(6)[-6:]
    if plugin in ("skylivesandbox.esp", "skylive_sandbox.esp"):
        plugin = "skylive_sandbox.esp"
    return f"{plugin}:{hx6}"


def candidate_node_ids(form_key: str) -> list[str]:
    """Return candidate form_key / node_id forms across SkyLiveSandbox plugin spellings."""
    raw = canonical_form_key(form_key)
    if ":" not in raw:
        return [raw] if raw else []
    plugin, hex_part = raw.split(":", 1)
    hx_clean = re.sub(r"[^0-9A-F]", "", hex_part).upper()
    if not hx_clean:
        return [raw]
    hx6 = hx_clean.zfill(6)[-6:]
    hx_unpad = hx_clean.lstrip("0") or "0"
    plugins = ["skylive_sandbox.esp", "skylivesandbox.esp"] if plugin in ("skylivesandbox.esp", "skylive_sandbox.esp") else [plugin]
    out: list[str] = []
    for p in plugins:
        for hx in (hx6, hx_unpad):
            val = f"{p}:{hx}"
            if val not in out:
                out.append(val)
    return out


def canonical_deity_key(raw: str) -> str:
    """Normalize any deity key / Wintersun deity name to canonical snake_case key."""
    s = str(raw or "").strip().lower()
    if not s:
        return "azura"
    s = s.replace("'", "").replace("’", "").replace(".", "")
    s = re.sub(r"[\s-]+", "_", s).strip("_")
    if s in ALL_DEITY_KEYS:
        return s
    compact = s.replace("_", "")
    if s in DEITY_ALIASES:
        return DEITY_ALIASES[s]
    if compact in DEITY_ALIASES:
        return DEITY_ALIASES[compact]
    return s


def load_gods_sknpack(gods_sknpack_path: Path | None) -> dict[str, dict[str, str]]:
    """Read goddess knowledge entries from gods.sknpack (read-only)."""
    out: dict[str, dict[str, str]] = {}
    if not gods_sknpack_path or not gods_sknpack_path.is_file():
        return out
    try:
        raw = json.loads(gods_sknpack_path.read_text(encoding="utf-8"))
        entries = (raw.get("skyrimnet_knowledge_pack") or {}).get("entries") or []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("key") or "").strip().lower()
            if key:
                out[key] = {
                    "display_name": str(entry.get("display_name") or "").strip(),
                    "content": str(entry.get("content") or "").strip(),
                }
    except (OSError, json.JSONDecodeError):
        return out
    return out


def resolve_deity_info(
    deity_key: str,
    *,
    entity_name: str = "",
    display_name_ru: str = "",
    is_rare_hint: bool | None = None,
    gods_sknpack_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve full canonical deity metadata, merging gods.sknpack lore and runtime event labels."""
    canon = canonical_deity_key(deity_key)
    base_entry = BASE_DEITIES.get(canon) or RARE_WINTERSUN_DEITIES.get(canon)
    is_rare = bool(is_rare_hint) or (canon in RARE_WINTERSUN_DEITY_KEYS) or (base_entry is None)

    if base_entry:
        e_name = entity_name.strip() or str(base_entry["entity_name"])
        d_ru = display_name_ru.strip() or str(base_entry["display_name_ru"])
        voice_id = str(base_entry.get("voice_id") or DEFAULT_VOICE_ID)
        sphere_ru = str(base_entry["sphere_ru"])
        tone_ru = str(base_entry["tone_ru"])
        appearance_ru = str(base_entry["appearance_ru"])
    else:
        e_name = entity_name.strip() or canon.replace("_", " ").title()
        d_ru = display_name_ru.strip() or e_name
        voice_id = DEFAULT_VOICE_ID
        sphere_ru = "забытый культ, древняя клятва и тайное покровительство"
        tone_ru = "властный, отчуждённый и взыскательный"
        appearance_ru = f"Обнажённая богиня {d_ru} в обрывках древнего плаща, чьи глаза смотрят сквозь смертную память."

    skn = load_gods_sknpack(gods_sknpack_path)
    skn_entry = skn.get(canon)
    lore_ru = skn_entry["content"] if skn_entry and skn_entry.get("content") else (
        f"**{d_ru}** — богиня этого мира (женский пантеон 21+); сфера: {sphere_ru}. {appearance_ru}"
    )
    female_rule = (skn.get("female_rule") or {}).get("content") or (
        "Все боги и даэдрические принцессы в этом мире — женщины. Обращение только: богиня, принцесса, владычица, она, её."
    )
    return {
        "deity_key": canon,
        "entity_name": e_name,
        "display_name_ru": d_ru,
        "voice_id": voice_id,
        "is_rare": is_rare,
        "sphere_ru": sphere_ru,
        "tone_ru": tone_ru,
        "appearance_ru": appearance_ru,
        "lore_ru": lore_ru,
        "female_rule_ru": female_rule,
    }


def _strip_prompt_template_noise(raw: str) -> str:
    """Extract readable Russian style directives from an overlay prompt without Inja tags."""
    txt = re.sub(r"\{#.*?#\}", " ", raw, flags=re.DOTALL)
    txt = re.sub(r"\{%.*?%\}", " ", txt, flags=re.DOTALL)
    txt = re.sub(r"\{\{.*?\}\}", " ", txt, flags=re.DOTALL)
    txt = re.sub(r"\[[ \t]*(?:system|end system|user|end user|cache|end cache)[ \t]*\]", " ", txt, flags=re.IGNORECASE)
    kept: list[str] = []
    for ln in raw_lines(txt):
        s = ln.strip()
        if not s:
            continue
        if s.startswith("## Реальность") or s.startswith("## Тон") or s.startswith("## Боги") or s.startswith("## Живая") or s.startswith("## Рейтинг") or s.startswith("## Язык") or s.startswith("**Возрастной") or s.startswith("1.") or s.startswith("2.") or s.startswith("-") or len(s) > 24:
            kept.append(s)
    return "\n".join(kept[:40]).strip()


def extract_world_style_rules(
    *,
    dialogue_prompt_path: Path | None = DEFAULT_DIALOGUE_PROMPT,
    instructions_prompt_path: Path | None = DEFAULT_INSTRUCTIONS_PROMPT,
    gods_sknpack_path: Path | None = DEFAULT_GODS_SKNPACK,
    deity_key: str = "azura",
    entity_name: str = "",
    display_name_ru: str = "",
    is_rare_hint: bool | None = None,
) -> dict[str, Any]:
    """Load world style rules from SkyrimNet overlay prompts and goddess lore from gods.sknpack."""
    dlg_rules = ""
    if dialogue_prompt_path and dialogue_prompt_path.is_file():
        try:
            dlg_rules = _strip_prompt_template_noise(dialogue_prompt_path.read_text(encoding="utf-8"))
        except OSError:
            dlg_rules = ""
    inst_rules = ""
    if instructions_prompt_path and instructions_prompt_path.is_file():
        try:
            inst_rules = _strip_prompt_template_noise(instructions_prompt_path.read_text(encoding="utf-8"))
        except OSError:
            inst_rules = ""

    if not dlg_rules:
        dlg_rules = (
            "Рейтинг 21+: суровый приземлённый средневековый реализм. Война, поборы, грязь, похоть, насилие и кровь — обыденность. "
            "Без современного интернет-сленга, канцелярита и психологического терапевтического жаргона."
        )
    if not inst_rules:
        inst_rules = (
            "Реальность мира: опирайся только на реально существующие места и живых персонажей Skyrim/SkyLive; не выдумывай отсутствующие сущности."
        )

    deity = resolve_deity_info(
        deity_key,
        entity_name=entity_name,
        display_name_ru=display_name_ru,
        is_rare_hint=is_rare_hint,
        gods_sknpack_path=gods_sknpack_path,
    )

    combined_rules = (
        f"ПРАВИЛА МИРА (21+, средневековый реализм, женский пантеон):\n"
        f"- Все боги и даэдрические принцессы — женщины ({deity['female_rule_ru']}).\n"
        f"- Стиль диалогов и лора:\n{dlg_rules[:1400]}\n"
        f"- Реальность мира:\n{inst_rules[:900]}\n"
        f"- Категорически запрещены штампы: {', '.join(_BANNED_CLICHES_RU)}."
    )
    return {
        "deity": deity,
        "dialogue_rules_ru": dlg_rules,
        "instruction_rules_ru": inst_rules,
        "combined_system_rules_ru": combined_rules,
    }


def _is_child_node(meta: dict[str, Any], factions: list[str]) -> bool:
    if meta.get("is_child") or meta.get("child"):
        return True
    sl = meta.get("skylive")
    if isinstance(sl, dict):
        if sl.get("is_child") or str(sl.get("role") or "").lower() == "child":
            return True
    for fac in factions:
        if str(fac).strip().lower() == "role:child":
            return True
    return False


def _extract_role(meta: dict[str, Any], factions: list[str]) -> str:
    sl = meta.get("skylive")
    if isinstance(sl, dict) and sl.get("role"):
        return str(sl["role"])
    for fac in factions:
        s = str(fac).strip()
        if s.lower().startswith("role:"):
            return s.split(":", 1)[1].strip()
    return str(meta.get("role") or "citizen")


def _extract_alt_form_keys(primary_fk: str, meta: dict[str, Any]) -> list[str]:
    alts: list[str] = list(candidate_node_ids(primary_fk))
    for key in ("new_npc_form_key", "new_achr_form_key", "stock_npc_form_key", "stock_achr_form_key", "ref_form_key"):
        val = str(meta.get(key) or "").strip()
        if val:
            for c in candidate_node_ids(val):
                if c not in alts:
                    alts.append(c)
    return alts


def load_world_grounding(
    *,
    world_graph_path: Path | None = None,
    snapshot_path: Path | None = None,
    live_state_path: Path | None = None,
    graph_db_path: Path | None = None,
    sandbox_manifest_path: Path | None = None,
    dead_form_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Read-only extraction of real SkyLive locations and living adult SkyLiveSandbox.esp NPCs."""
    dead_norm: set[str] = set()
    for fk in dead_form_keys or set():
        dead_norm.update(c.lower() for c in candidate_node_ids(fk))

    terrains_by_id: dict[str, dict[str, Any]] = {}
    location_edid_to_tid: dict[str, str] = {}
    name_ru_to_tid: dict[str, str] = {}

    def _register_terrain(item: dict[str, Any]) -> None:
        tid = str(item.get("id") or "").strip()
        name_ru = str(item.get("name_ru") or "").strip()
        if not tid or not name_ru:
            return
        sub_locs = [str(s).strip() for s in (item.get("sub_locations") or []) if str(s).strip()]
        rec = {
            "terrain_id": tid,
            "location_edid": tid,
            "form_key": str(item.get("form_key") or f"skylive:{tid}"),
            "name_ru": name_ru,
            "name_en": str(item.get("name_en") or tid),
            "terrain_type": str(item.get("type") or "Landmark"),
            "hold_faction_id": str(item.get("hold_faction_id") or ""),
            "is_solstheim": bool(item.get("is_solstheim", False)),
            "is_entry_port": bool(item.get("is_entry_port", False)),
            "sub_locations": sub_locs,
        }
        terrains_by_id[tid] = rec
        location_edid_to_tid[tid.lower()] = tid
        name_ru_to_tid[normalize_name_key(name_ru)] = tid
        for sl in sub_locs:
            location_edid_to_tid.setdefault(sl.lower(), tid)

    if world_graph_path and world_graph_path.is_file():
        try:
            wg = json.loads(world_graph_path.read_text(encoding="utf-8"))
            for t in wg.get("smart_terrains") or []:
                if isinstance(t, dict):
                    _register_terrain(t)
        except (OSError, json.JSONDecodeError):
            pass

    snapshot_data: dict[str, Any] = {}
    if snapshot_path and snapshot_path.is_file():
        try:
            snapshot_data = json.loads(snapshot_path.read_text(encoding="utf-8"))
            for t in snapshot_data.get("smart_terrains") or []:
                if isinstance(t, dict) and str(t.get("id") or "") not in terrains_by_id:
                    _register_terrain(t)
        except (OSError, json.JSONDecodeError):
            snapshot_data = {}

    live_data: dict[str, Any] = {}
    if live_state_path and live_state_path.is_file():
        try:
            live_data = json.loads(live_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            live_data = {}

    # Track any NPCs known dead from live_world_state / snapshot
    for n in snapshot_data.get("npcs") or []:
        if isinstance(n, dict) and not n.get("alive", True):
            fk = str(n.get("form_key") or "")
            if fk:
                dead_norm.update(c.lower() for c in candidate_node_ids(fk))

    manifest_residents_by_idx: dict[int, dict[str, Any]] = {}
    ban_names_low: set[str] = {"фиада", "роггвир", "гулум-ай", "фолк огнебород", "элисиф прекрасная", "сибилла стентор"}
    if sandbox_manifest_path and sandbox_manifest_path.is_file():
        try:
            sm = json.loads(sandbox_manifest_path.read_text(encoding="utf-8"))
            for entry in sm.get("resident_replacements") or []:
                if not isinstance(entry, dict):
                    continue
                if "resident_index" in entry:
                    manifest_residents_by_idx[int(entry["resident_index"])] = entry
                sn = entry.get("stock_npc") if isinstance(entry.get("stock_npc"), dict) else None
                if sn and sn.get("form_key"):
                    dead_norm.update(c.lower() for c in candidate_node_ids(str(sn["form_key"])))
            for b in sm.get("banish_stock_refs") or []:
                bfk = str(b.get("form_key") if isinstance(b, dict) else b or "").strip()
                if bfk:
                    dead_norm.update(c.lower() for c in candidate_node_ids(bfk))
        except (OSError, ValueError, json.JSONDecodeError):
            pass

    def _is_placed_achr_dup(node_id_str: str) -> bool:
        parts = node_id_str.lower().split(":", 1)
        if len(parts) != 2 or parts[0] not in ("skylivesandbox.esp", "skylive_sandbox.esp"):
            return False
        try:
            lid = int(parts[1], 16) & 0x00FFFFFF
        except ValueError:
            return False
        return 0x000A00 <= lid <= 0x000BFF

    sandbox_npcs: list[dict[str, Any]] = []
    seen_fk: set[str] = set()

    if graph_db_path and graph_db_path.is_file():
        con: sqlite3.Connection | None = None
        try:
            con = sqlite3.connect(f"file:{graph_db_path}?mode=ro", uri=True, timeout=15.0)
            rows = con.execute(
                "SELECT node_id, name, gender, is_alive, location, factions_json, metadata_json "
                "FROM nodes WHERE is_alive = 1 AND ("
                "LOWER(node_id) LIKE 'skylivesandbox.esp:%' OR LOWER(node_id) LIKE 'skylive_sandbox.esp:%'"
                ")"
            ).fetchall()
            for node_id, name, gender, is_alive, loc_ru, fac_json, meta_json in rows:
                if not is_alive or not name:
                    continue
                if _is_placed_achr_dup(node_id):
                    continue
                if node_id.lower() in dead_norm:
                    continue
                try:
                    factions = json.loads(fac_json or "[]")
                    if not isinstance(factions, list):
                        factions = []
                except json.JSONDecodeError:
                    factions = []
                try:
                    meta = json.loads(meta_json or "{}")
                    if not isinstance(meta, dict):
                        meta = {}
                except json.JSONDecodeError:
                    meta = {}

                if _is_child_node(meta, factions):
                    continue
                alts = _extract_alt_form_keys(node_id, meta)
                if any(a.lower() in dead_norm for a in alts):
                    continue

                role = _extract_role(meta, factions)
                sl_meta = meta.get("skylive") if isinstance(meta.get("skylive"), dict) else {}
                res_idx = meta.get("resident_index")
                if res_idx is not None and int(res_idx) in manifest_residents_by_idx:
                    m_res = manifest_residents_by_idx[int(res_idx)]
                    if m_res.get("is_child"):
                        continue
                    role = str(m_res.get("role") or role)

                canon_fk = normalize_sandbox_form_key(node_id)
                if canon_fk in seen_fk:
                    continue
                seen_fk.add(canon_fk)

                home_tid = str(sl_meta.get("home_terrain_id") or "")
                loc_str = str(loc_ru or sl_meta.get("home_terrain_ru") or "").strip()
                if not home_tid and loc_str:
                    home_tid = name_ru_to_tid.get(normalize_name_key(loc_str), "")
                if not loc_str and home_tid in terrains_by_id:
                    loc_str = terrains_by_id[home_tid]["name_ru"]
                if not loc_str:
                    loc_str = "Скайрим"

                sandbox_npcs.append(
                    {
                        "form_key": canon_fk,
                        "graph_node_id": node_id,
                        "alt_form_keys": alts,
                        "name_ru": str(name).strip(),
                        "gender": str(gender or "U").upper()[:1] or "U",
                        "role": role,
                        "role_ru": role_ru(role),
                        "location_ru": loc_str,
                        "home_terrain_id": home_tid,
                        "is_migrant": bool(sl_meta.get("is_migrant", False)),
                        "is_hostile": role.lower() in _HOSTILE_ROLES,
                        "alive": True,
                    }
                )
        except sqlite3.Error:
            pass
        finally:
            if con is not None:
                con.close()

    # Fallback to snapshot if graph_db was absent or held zero SkyLiveSandbox nodes
    if not sandbox_npcs and snapshot_data:
        for n in snapshot_data.get("npcs") or []:
            if not isinstance(n, dict) or not n.get("alive", True):
                continue
            fk = str(n.get("form_key") or "")
            if not fk or not (fk.lower().startswith("skylive_sandbox.esp:") or fk.lower().startswith("skylivesandbox.esp:")):
                continue
            role = str(n.get("role") or "citizen")
            if role == "child" or n.get("is_child"):
                continue
            canon_fk = normalize_sandbox_form_key(fk)
            if canon_fk in seen_fk or any(a.lower() in dead_norm for a in candidate_node_ids(fk)):
                continue
            seen_fk.add(canon_fk)
            home_tid = str(n.get("home_terrain") or "")
            loc_str = str(terrains_by_id.get(home_tid, {}).get("name_ru") or home_tid or "Скайрим")
            sandbox_npcs.append(
                {
                    "form_key": canon_fk,
                    "graph_node_id": canon_fk,
                    "alt_form_keys": candidate_node_ids(fk),
                    "name_ru": str(n.get("name_ru") or "").strip(),
                    "gender": str(n.get("gender") or "U").upper()[:1] or "U",
                    "role": role,
                    "role_ru": role_ru(role),
                    "location_ru": loc_str,
                    "home_terrain_id": home_tid,
                    "is_migrant": bool(n.get("is_migrant", False)),
                    "is_hostile": role.lower() in _HOSTILE_ROLES,
                    "alive": True,
                }
            )

    npc_by_fk: dict[str, dict[str, Any]] = {}
    npc_by_name: dict[str, dict[str, Any]] = {}
    for npc in sandbox_npcs:
        for cand in npc["alt_form_keys"]:
            npc_by_fk[cand.lower()] = npc
        npc_by_fk[npc["form_key"].lower()] = npc
        npc_by_name[normalize_name_key(npc["name_ru"])] = npc

    talkable_npcs = [n for n in sandbox_npcs if not n["is_hostile"] and n["role"].lower() in _TALKABLE_ROLES]
    if len(talkable_npcs) < 5:
        talkable_npcs = [n for n in sandbox_npcs if not n["is_hostile"]] or list(sandbox_npcs)

    return {
        "terrains_by_id": terrains_by_id,
        "location_edid_to_tid": location_edid_to_tid,
        "name_ru_to_tid": name_ru_to_tid,
        "sandbox_npcs": sandbox_npcs,
        "talkable_npcs": talkable_npcs,
        "npc_by_fk": npc_by_fk,
        "npc_by_name": npc_by_name,
        "live_rumors": [
            str(r.get("summary_ru") or "").strip()
            for r in (live_data.get("recent_rumors") or [])[:12]
            if isinstance(r, dict)
            and r.get("summary_ru")
            and not any(bn in str(r.get("summary_ru")).lower() for bn in ban_names_low)
        ][:10],
        "world_date_ru": str(live_data.get("date_ru") or snapshot_data.get("date_ru") or "17 Последнего зерна, 4Э 211"),
    }


def _seed_int(seed_text: str) -> int:
    return int.from_bytes(hashlib.sha256(seed_text.encode("utf-8")).digest()[:8], "big")


def _clean_terrain_score(t: dict[str, Any], seed_val: int) -> tuple[int, int, str]:
    tid = t["terrain_id"]
    name = t["name_ru"]
    is_clean = 0 if (tid.startswith("3DNPC") or tid.startswith("AbandonedPrison") or "SkyLive_" in tid) else 1
    h = _seed_int(f"{seed_val}:{tid}:{name}")
    return (is_clean, h % 100000, tid)


def select_grounded_candidate_pool(
    grounding: dict[str, Any],
    init_event: dict[str, Any],
    *,
    num_locations: int = 14,
    num_npcs: int = 12,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Select deterministic grounded SkyLive locations (cities/ports/dungeons) and living adult SkyLiveSandbox NPCs."""
    seed_key = (
        f"{init_event.get('destiny_save_id', '')}:"
        f"{init_event.get('player_name', '')}:"
        f"{init_event.get('patron_deity_key', '')}:"
        f"{init_event.get('start_location_edid', '')}"
    )
    seed_val = _seed_int(seed_key)

    terrains = list(grounding["terrains_by_id"].values())
    start_loc = str(init_event.get("start_location_edid") or "").strip()
    start_ru = str(init_event.get("start_location_ru") or "").strip()
    start_tid = grounding["location_edid_to_tid"].get(start_loc.lower())
    if not start_tid and start_ru:
        start_tid = grounding["name_ru_to_tid"].get(normalize_name_key(start_ru))
    start_terrain = grounding["terrains_by_id"].get(start_tid) if start_tid else None
    player_level = int(init_event.get("player_level") or 1)
    exclude_remote = player_level <= 5 and not (start_terrain and start_terrain.get("is_solstheim"))

    def _terrain_allowed(t: dict[str, Any]) -> bool:
        tid = str(t.get("terrain_id") or "")
        if exclude_remote and (t.get("is_solstheim") or tid.startswith("BYOHHouse")):
            return False
        return True

    filtered_terrains = [t for t in terrains if _terrain_allowed(t)] or terrains
    settlements = [t for t in filtered_terrains if t["terrain_type"] in ("City", "Town", "Village", "BorderPort", "Inn")]
    wild_sites = [t for t in filtered_terrains if t["terrain_type"] in ("NordicRuin", "DwarvenRuin", "VampireLair", "Fort", "Mine", "Landmark", "BanditCamp", "DragonLair")]
    if not settlements:
        settlements = filtered_terrains
    if not wild_sites:
        wild_sites = filtered_terrains

    settlements_sorted = sorted(settlements, key=lambda t: _clean_terrain_score(t, seed_val), reverse=True)
    wild_sorted = sorted(wild_sites, key=lambda t: _clean_terrain_score(t, seed_val + 17), reverse=True)

    chosen_locs: list[dict[str, Any]] = []
    seen_tids: set[str] = set()

    if start_tid and start_tid in grounding["terrains_by_id"] and not start_tid.startswith("AbandonedPrison"):
        chosen_locs.append(grounding["terrains_by_id"][start_tid])
        seen_tids.add(start_tid)

    # Interleave settlements/ports and ruins/dungeons for a natural 7-chapter arc
    s_idx = 0
    w_idx = 0
    while len(chosen_locs) < num_locations and (s_idx < len(settlements_sorted) or w_idx < len(wild_sorted)):
        if s_idx < len(settlements_sorted) and (len(chosen_locs) % 2 == 0 or w_idx >= len(wild_sorted)):
            cand = settlements_sorted[s_idx]
            s_idx += 1
        elif w_idx < len(wild_sorted):
            cand = wild_sorted[w_idx]
            w_idx += 1
        else:
            break
        if cand["terrain_id"] not in seen_tids:
            seen_tids.add(cand["terrain_id"])
            chosen_locs.append(cand)

    # Pick living adult SkyLiveSandbox NPCs with varied locations and roles
    npcs = list(grounding["talkable_npcs"])
    npcs_sorted = sorted(
        npcs,
        key=lambda n: (
            1 if n["home_terrain_id"] in seen_tids else 0,
            1 if n["role"] in ("innkeeper", "merchant", "blacksmith", "priest", "mage", "bard", "adventurer") else 0,
            _seed_int(f"{seed_val}:{n['form_key']}") % 100000,
        ),
        reverse=True,
    )
    chosen_npcs: list[dict[str, Any]] = []
    used_locs: set[str] = set()
    # First pass: maximize distinct locations
    for npc in npcs_sorted:
        if len(chosen_npcs) >= num_npcs:
            break
        loc_key = npc["location_ru"]
        if loc_key not in used_locs:
            chosen_npcs.append(npc)
            used_locs.add(loc_key)
    # Second pass: top up if needed
    for npc in npcs_sorted:
        if len(chosen_npcs) >= num_npcs:
            break
        if npc not in chosen_npcs:
            chosen_npcs.append(npc)

    return chosen_locs, chosen_npcs


def resolve_llm_config(
    *,
    openrouter_yaml_path: Path | None = DEFAULT_OPENROUTER_YAML,
    model_override: str = "",
    api_url_override: str = "",
) -> dict[str, str]:
    """Resolve model & direct upstream API endpoint/key from OpenRouter.yaml without leaking secrets."""
    model_name = ""
    api_key = os.environ.get("SKYLIVE_DESTINY_API_KEY", "").strip()
    endpoint = os.environ.get("SKYLIVE_DESTINY_API_URL", "").strip()
    timeout_s = "90"

    if openrouter_yaml_path and openrouter_yaml_path.is_file():
        raw_text = openrouter_yaml_path.read_text(encoding="utf-8", errors="replace")
        parsed: dict[str, Any] = {}
        if yaml is not None:
            try:
                loaded = yaml.safe_load(raw_text)
                if isinstance(loaded, dict):
                    parsed = loaded
            except Exception:
                parsed = {}
        or_cfg = parsed.get("openrouter") if isinstance(parsed.get("openrouter"), dict) else {}
        if not api_key:
            api_key = str(or_cfg.get("api_key") or "").strip()
        if not api_key:
            m_key = re.search(r'^\s*api_key\s*:\s*["\']?([^"\'\r\n#]+)["\']?', raw_text, flags=re.MULTILINE)
            if m_key:
                api_key = m_key.group(1).strip()

        if not endpoint:
            endpoint = str(or_cfg.get("endpoint") or "").strip()
        if not endpoint:
            m_ep = re.search(r'^\s*endpoint\s*:\s*["\']?([^"\'\r\n#]+)["\']?', raw_text, flags=re.MULTILINE)
            if m_ep:
                endpoint = m_ep.group(1).strip()

        variants = or_cfg.get("variants") if isinstance(or_cfg.get("variants"), dict) else {}
        cpg = variants.get("CharacterProfileGeneration") if isinstance(variants.get("CharacterProfileGeneration"), dict) else {}
        if cpg.get("model_name"):
            model_name = str(cpg["model_name"]).strip()
        elif or_cfg.get("model_name"):
            model_name = str(or_cfg["model_name"]).strip()
        if not model_name:
            m_cpg = re.search(
                r"CharacterProfileGeneration\s*:\s*[\r\n]+(?:[ \t]+.*\n)*?[ \t]+model_name\s*:\s*[\"']?([^\"'\r\n#]+)",
                raw_text,
            )
            if m_cpg:
                model_name = m_cpg.group(1).strip()
        if cpg.get("timeout"):
            timeout_s = str(int(cpg["timeout"]))

    if model_override.strip():
        model_name = model_override.strip()
    elif os.environ.get("SKYLIVE_DESTINY_MODEL", "").strip():
        model_name = os.environ["SKYLIVE_DESTINY_MODEL"].strip()
    elif not model_name:
        model_name = DEFAULT_DESTINY_MODEL

    if api_url_override.strip():
        endpoint = api_url_override.strip()
    elif not endpoint:
        endpoint = DEFAULT_OPENROUTER_UPSTREAM
    else:
        parsed_url = urllib.parse.urlparse(endpoint)
        host = (parsed_url.hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1") or "/proxy/" in (parsed_url.path or ""):
            endpoint = DEFAULT_OPENROUTER_UPSTREAM

    return {
        "model": model_name,
        "api_url": endpoint,
        "api_key": api_key,
        "timeout_s": timeout_s,
    }


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from raw LLM output (handling markdown fences cleanly)."""
    text = (raw_text or "").strip()
    if not text:
        raise DestinyLLMError("Empty LLM response")
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    elif not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DestinyLLMError(f"Invalid JSON from LLM: {exc.msg}") from exc
    if not isinstance(obj, dict):
        raise DestinyLLMError("Expected JSON object from LLM")
    return obj


def _invoke_llm_stage(
    *,
    stage_name: str,
    system_prompt: str,
    user_prompt: str,
    llm_config: dict[str, str],
    llm_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Call injected LLM callable or OpenRouter-compatible chat completions endpoint."""
    if llm_fn is not None:
        sig = inspect.signature(llm_fn)
        params = list(sig.parameters.values())
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        if accepts_kwargs or {"stage_name", "system_prompt", "user_prompt"}.issubset(sig.parameters.keys()):
            res = llm_fn(
                stage_name=stage_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                model=llm_config.get("model", ""),
            )
        elif len(params) >= 3:
            res = llm_fn(stage_name, system_prompt, user_prompt)
        else:
            res = llm_fn(system_prompt, user_prompt)
        if isinstance(res, dict):
            return res
        if isinstance(res, str):
            return _extract_json_object(res)
        raise DestinyLLMError(f"Unsupported return type from llm_fn at {stage_name}: {type(res).__name__}")

    api_key = llm_config.get("api_key", "")
    api_url = llm_config.get("api_url", DEFAULT_OPENROUTER_UPSTREAM)
    model = llm_config.get("model", DEFAULT_DESTINY_MODEL)
    timeout_s = float(llm_config.get("timeout_s") or 60.0)
    if not api_key:
        raise DestinyLLMError("No OpenRouter API key available")

    payload = {
        "model": model,
        "temperature": 0.75,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        api_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "HTTP-Referer": "https://skylive.local",
            "X-Title": "SkyLive Destiny Generator",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise DestinyLLMError(f"LLM HTTP {exc.code} at {stage_name} ({api_url})") from exc
    except Exception as exc:
        raise DestinyLLMError(f"LLM request failed at {stage_name}: {type(exc).__name__}") from exc

    try:
        data = json.loads(body)
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise DestinyLLMError(f"Unexpected chat completion envelope at {stage_name}") from exc
    return _extract_json_object(str(content))


# ---------------------------------------------------------------------------
# Deterministic Rich Non-Cliche Fallback Templates (Stages 1..4)
# ---------------------------------------------------------------------------

def _gender_grammar(player_gender: str) -> dict[str, str]:
    fem = str(player_gender or "male").strip().lower() == "female"
    return {
        "is_female": "1" if fem else "",
        "pron_nom": "она" if fem else "он",
        "pron_gen": "её" if fem else "его",
        "pron_dat": "ей" if fem else "ему",
        "pron_acc": "её" if fem else "его",
        "was": "была" if fem else "был",
        "woke": "очнулась" if fem else "очнулся",
        "kept": "держала" if fem else "держал",
        "paid": "заплатила" if fem else "заплатил",
        "survived": "выжила" if fem else "выжил",
        "crossed": "пересекла" if fem else "пересёк",
        "signed": "подписала" if fem else "подписал",
        "hid": "спрятала" if fem else "спрятал",
        "lost": "потеряла" if fem else "потерял",
        "stole": "украла" if fem else "украл",
        "known": "известна" if fem else "известен",
        "stranger": "чужестранка" if fem else "чужестранец",
    }


def _fallback_stage1(init_event: dict[str, Any], deity: dict[str, Any]) -> dict[str, Any]:
    seed = _seed_int(f"s1:{init_event.get('destiny_save_id','')}:{init_event.get('player_name','')}:{deity['deity_key']}")
    g = _gender_grammar(str(init_event.get("player_gender") or "male"))
    pname = str(init_event.get("player_name") or "Путник")
    race_lbl = str(init_event.get("player_race_ru") or race_ru(str(init_event.get("player_race_edid") or "Nord"), "F" if g["is_female"] else "M"))
    start_ru = str(init_event.get("start_location_ru") or init_event.get("start_cell_edid") or "промерзшие ворота Скайрима")
    items = [str(x).strip() for x in (init_event.get("equipped_items") or []) if str(x).strip()]
    items_desc = ", ".join(items[:4]) if items else "дорожная поношенная одежда без гербов"
    origin = str(init_event.get("patron_origin") or "random").lower()

    archetypes = [
        {
            "stratum": "беглый переписчик портовых и контрабандных расписок",
            "concept": (
                f"{pname} ({race_lbl}) — вовсе не легендарный воин, а человек, который годами сводил чёрные долговые книги "
                f"между причалами и шахтами, выкупал чужие расписки и знал слишком много имён должников. "
                f"Улики: «{items_desc}» и место пробуждения («{start_ru}»)."
            ),
            "trigger": f"яд забвения в кружке дешевого эля и удар по затылку перед тем, как тело сбросили у «{start_ru}»",
        },
        {
            "stratum": "опальная приказчица рудного обоза" if g["is_female"] else "опальный приказчик рудного обоза и сборщик долгов",
            "concept": (
                f"{pname} ({race_lbl}) {'вела' if g['is_female'] else 'вёл'} грязные дела с поставщиками серебра, "
                f"{'не брезговала' if g['is_female'] else 'не брезговал'} подкупом стражи и однажды {'присвоила' if g['is_female'] else 'присвоил'} "
                f"чужую долю из разобранного каравана. Снаряжение ({items_desc}) выдаёт привычку к дорожным расходам."
            ),
            "trigger": f"неудачная попытка перекупить наёмников на дороге к «{start_ru}» и обрушившаяся на голову балка после сделки",
        },
        {
            "stratum": "разорившаяся посредница между алхимиками и скупщиками" if g["is_female"] else "разорившийся посредник между алхимиками и скупщиками краденого",
            "concept": (
                f"{pname} ({race_lbl}) {'промышляла' if g['is_female'] else 'промышлял'} продажей поддельных реликвий, "
                f"редких реагентов и компромата на мелких танов, пока {'сама не влезла' if g['is_female'] else 'сам не влез'} "
                f"в смертельную игру вокруг святилища и чужой казны."
            ),
            "trigger": f"ритуальное выжигание памяти алхимическим отваром, после которого {g['pron_nom']} {g['woke']} в «{start_ru}»",
        },
        {
            "stratum": "дезертирка обозной стражи и соучастница ночного грабежа" if g["is_female"] else "дезертир обозной стражи и соучастник ночного грабежа",
            "concept": (
                f"{pname} ({race_lbl}) {'не искала' if g['is_female'] else 'не искал'} славы — за плечами осталась грязная ночная бойня "
                f"у заставы, где ради мешка септимов и запечатанного сундучка пришлось предать собственных сослуживцев."
            ),
            "trigger": f"лихорадка после ножевой раны и колдовской обет молчания, стёрший имя и дорогу к «{start_ru}»",
        },
    ]
    pick = archetypes[seed % len(archetypes)]
    prines = "принесла" if g["is_female"] else "принёс"
    obyazan = "обязана" if g["is_female"] else "обязан"
    smertn = "смертная" if g["is_female"] else "смертный"
    smertn_gen = "смертной" if g["is_female"] else "смертного"
    bond = (
        f"Осознанная, но тяжёлая клятва богине {deity['display_name_ru']}: {smertn} {prines} обет в отчаянии, не понимая истинной цены покровительства."
        if origin == "chosen"
        else f"Непрошенное внимание богини {deity['display_name_ru']}: она сама вплела свой интерес в оборванную судьбу {smertn_gen}, пока никому другому не принесена клятва."
    )
    return {
        "core_concept_ru": pick["concept"],
        "social_stratum_ru": pick["stratum"],
        "amnesia_trigger_short_ru": pick["trigger"],
        "patron_bond_theme_ru": bond,
        "anti_cliche_hook_ru": f"Бытовое прошлое на грани нищеты, сделок и измены в сфере богини {deity['display_name_ru']} ({deity['sphere_ru']}).",
    }


def _fallback_stage2(
    init_event: dict[str, Any],
    deity: dict[str, Any],
    stage1: dict[str, Any],
) -> dict[str, Any]:
    g = _gender_grammar(str(init_event.get("player_gender") or "male"))
    pname = str(init_event.get("player_name") or "Путник")
    race_lbl = str(init_event.get("player_race_ru") or "житель")
    start_ru = str(init_event.get("start_location_ru") or init_event.get("start_cell_edid") or "Скайрим")
    items = [str(x).strip() for x in (init_event.get("equipped_items") or []) if str(x).strip()]
    items_txt = ", ".join(items[:5]) if items else "скудная дорожная одежда"

    childhood = (
        f"Детство {pname} прошло не в замковых залах, а в сырых дворах и придорожных постоялых домах, где с восьми лет "
        f"учились считать медяки, стирать кровь с чужих сапог и молчать при появлении стражи. Рано оставшись без надёжной родни, "
        f"{g['pron_nom']} усвоил{'а' if g['is_female'] else ''} простое правило: выживает не честный, а тот, кто помнит, кому сколько задолжал.\n\n"
        f"К зрелым годам {pname} ({race_lbl}) занял{'а' if g['is_female'] else ''} место — {stage1['social_stratum_ru']}. "
        f"Именно привычка вести двойную игру и держать язык за зубами вытаскивала из нищеты, но она же приучила не доверять даже постельному товарищу."
    )
    turning_point = (
        f"Перелом случился в грязную осеннюю ночь перед нынешним пробуждением: {pname} {'получила' if g['is_female'] else 'получил'} "
        f"поручение доставить и сбыть шкатулку с долговыми бумагами и культовой печатью, связанной со сферой богини {deity['display_name_ru']} ({deity['sphere_ru']}). "
        f"Вместо честной передачи груза {g['pron_nom']} {'попыталась' if g['is_female'] else 'попытался'} перепродать сведения сразу двум заказчикам — и {'просчиталась' if g['is_female'] else 'просчитался'}."
    )
    dark_secrets = (
        f"1) За полгода до амнезии {pname} {'сдала' if g['is_female'] else 'сдал'} наёмникам прежнего напарника ради собственной шкуры и доли серебра.\n"
        f"2) Втайне {g['pron_nom']} {'пользовалась' if g['is_female'] else 'пользовался'} фальшивыми векселями и {'присваивала' if g['is_female'] else 'присваивал'} вклады небогатых ремесленников.\n"
        f"3) При обыске у покойного жреца {g['pron_nom']} {'унесла' if g['is_female'] else 'унёс'} ритуальную мелочь, даже не поняв, чьё имя на ней выбито."
    )
    contradictions = [
        f"Может без жалости бросить раненого попутчика, но не выносит вида брошенных голодных собак и тайком подкармливает их.",
        f"Презирает напыщенных проповедниц и жрецов, однако в панике бессознательно шепчет старые поминальные формулы.",
        f"Жадн{'а' if g['is_female'] else 'ен'} до звонкой монеты, но испытывает физическое отвращение к дорогим позолоченным кубкам.",
    ]
    bodily_reflexes = (
        f"- Правая рука сама тянется к внутреннему шву пояса или рукава, проверяя, на месте ли потайной карман с бумагами.\n"
        f"- При звуке тяжёлых сапог за спиной или скрежета железа о камень плечи мгновенно каменеют, а дыхание замирает.\n"
        f"- Старый кривой шрам над левой реберной дугой ноет перед дождём; пальцы на костяшках сбиты о грубую каменную кладку.\n"
        f"- Перед тем как выпить из незнакомой кружки, {pname} незаметно принюхивается к краю и ждёт, пока выпьют остальные."
    )
    external_bearing = (
        f"Во внешности и повадках {pname} видна цепкая настороженность человека, знавшего бегство и драку: "
        f"сбитые костяшки пальцев, заметный бледный шрам у скулы или на запястье, тяжёлый недоверчивый взгляд, "
        f"которым сначала оценивают выходы и чужие руки. Одет{'а' if g['is_female'] else ''} в: {items_txt}."
    )
    old_debts = (
        f"Невыплаченный долг перед скупщиками и бывшими сообщниками — триста золотых и украденный список имён. "
        f"Некоторые свидетели прошлой аферы до сих пор ходят по трактам Скайрима и могут узнать лицо или привычки {pname}."
    )
    amnesia_cause = (
        f"Удар тупым обухом по затылку и горький отвар из сонного корня с паслёном, которым бывшие подельники пытались "
        f"вытравить из {pname} знание тайника перед тем, как бросить тело в «{start_ru}»."
    )
    patron_motive = (
        f"Богиня {deity['display_name_ru']} удерживает смертную искру {pname} не из жалости: ей нужен живой свидетель и орудие, "
        f"которое через страдание, возвращение долгов и грязные открытия распутает узел чужой жадности и принесёт ей положенную дань."
    )
    amnesia_facts = (
        f"Ты знаешь только своё имя — {pname} ({race_lbl}) — и то, что при тебе сейчас: {items_txt}. "
        f"Всё, что было до пробуждения в «{start_ru}», стёрто сплошным серым провалом: ни лица матери, ни прежнего ремесла, ни того, как ты сюда попал{'а' if g['is_female'] else ''}."
    )
    return {
        "childhood_origin_ru": childhood,
        "turning_point_ru": turning_point,
        "dark_secrets_ru": dark_secrets,
        "contradictory_traits_ru": contradictions,
        "bodily_reflexes_ru": bodily_reflexes,
        "external_bearing_ru": external_bearing,
        "old_debts_enemies_ru": old_debts,
        "amnesia_cause_ru": amnesia_cause,
        "patron_hidden_motive_ru": patron_motive,
        "amnesia_facts_ru": amnesia_facts,
    }


def _build_anchor_loc_dict(terrain: dict[str, Any]) -> dict[str, Any]:
    return {
        "terrain_id": terrain["terrain_id"],
        "location_edid": terrain["location_edid"],
        "name_ru": terrain["name_ru"],
        "name_en": terrain.get("name_en", terrain["terrain_id"]),
        "terrain_type": terrain.get("terrain_type", "Landmark"),
        "sub_locations": list(terrain.get("sub_locations") or [])[:6],
    }


def _build_anchor_npc_dict(npc: dict[str, Any]) -> dict[str, Any]:
    return {
        "form_key": npc["form_key"],
        "alt_form_keys": list(npc.get("alt_form_keys") or [npc["form_key"]]),
        "name_ru": npc["name_ru"],
        "gender": npc.get("gender", "U"),
        "role": npc.get("role", "citizen"),
        "role_ru": npc.get("role_ru", "житель"),
        "location_ru": npc.get("location_ru", "Скайрим"),
        "home_terrain_id": npc.get("home_terrain_id", ""),
        "alive": True,
    }


def _fallback_stage3(
    init_event: dict[str, Any],
    deity: dict[str, Any],
    stage2: dict[str, Any],
    cand_locs: list[dict[str, Any]],
    cand_npcs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    g = _gender_grammar(str(init_event.get("player_gender") or "male"))
    pname = str(init_event.get("player_name") or "Путник")
    dname = deity["display_name_ru"]
    anchor_npcs_pool = cand_npcs[:4] if len(cand_npcs) >= 4 else cand_npcs

    chapter_specs = [
        ("Первые следы в пыли дорог", "location_visit", 1),
        ("Чужой взгляд и половинное имя", "npc_dialogue", 2),
        ("Счёт за старую постойку", "npc_dialogue", 3),
        ("Сырой камень и жёлтая горечь", "statue_or_dungeon_probe", 5),
        ("Бумаги, пахнущие дегтем и страхом", "npc_dialogue", 7),
        ("Тень преданного напарника", "location_visit", 9),
        ("Полная цена забвения", "statue_or_dungeon_probe", 12),
    ]

    chapters: list[dict[str, Any]] = []
    for idx, (title_ru, unlock_kind, min_lvl) in enumerate(chapter_specs, start=1):
        loc = cand_locs[(idx - 1) % len(cand_locs)] if cand_locs else {
            "terrain_id": "WhiterunLocation",
            "location_edid": "WhiterunLocation",
            "name_ru": "Вайтран",
            "name_en": "Whiterun",
            "terrain_type": "City",
            "sub_locations": [],
        }
        npc = anchor_npcs_pool[(idx - 1) % len(anchor_npcs_pool)] if anchor_npcs_pool else None
        loc_ru = loc["name_ru"]
        npc_ru = npc["name_ru"] if npc else "старый знакомый"
        npc_role_ru = npc["role_ru"] if npc else "горожанин"

        secret_truth = (
            f"Глава {idx}: незадолго до провала в памяти {pname} появлял{'ась' if g['is_female'] else 'ся'} у места «{loc_ru}», "
            f"где через посредника ({npc_ru}, {npc_role_ru}) сбывал{'а' if g['is_female'] else ''} расписки и скрывал{'а' if g['is_female'] else ''} "
            f"следы старой сделки, связанной со сферой богини {dname}."
        )
        recalled = (
            f"Перед глазами всплывает резкий обрывок: запах сырого камня и дешёвого табака близ «{loc_ru}», "
            f"чей-то шёпот о долге и понимание, что твоего прошлого здесь страшатся или ждут с неоплаченным счётом."
        )
        if idx == 7:
            secret_truth = (
                f"Развязка: именно у «{loc_ru}» сошлись все нити предательства {pname} — там легла последняя цена сделки, "
                f"именно после этого бывшие подельники напоили {g['pron_acc']} сонным ядом, а богиня {dname} удержала разум на краю гибели."
            )
            recalled = (
                f"Туман в голове расходится окончательно: ты вспоминаешь собственное предательство, украденные бумаги у «{loc_ru}» "
                f"и ледяной взгляд богини {dname}, потребовавшей расплаты за чужую кровь."
            )

        hint_faithful = (
            f"Ветер тянет дымом и мокрым камнем со стороны «{loc_ru}». "
            f"Там, среди тех, кто помнит запах старых сделок — спроси про {npc_ru}, но не верь первому слову."
            if npc
            else f"Твои шаги и холод под рёбрами сами тянутся к «{loc_ru}» — камень там помнит больше, чем твои глаза."
        )
        hint_unaligned = (
            f"Забавно, как пустая голова всё ещё реагирует на имя «{loc_ru}». "
            f"Сходи туда без молитв и погляди, кто отвернул глаза при твоём появлении."
        )
        obyazan_txt = "обязана" if g["is_female"] else "обязан"
        taunt_abandoned = (
            f"Ты отвернул{'ась' if g['is_female'] else 'ся'} от моего алтаря и теперь ждёшь подачки? "
            f"Ползи в грязь сам{'а' if g['is_female'] else ''} — пока не вспомнишь, кому {obyazan_txt} дыханием."
        )
        taunt_apostate = (
            f"Ты променял{'а' if g['is_female'] else 'ся'} мою волю на чужой алтарь и смеешь ждать подсказки? "
            f"Ни слова о твоём пути, ни крупицы памяти ты от меня не получишь, пока не отречёшься от соперницы и не искупишь измену!"
        )

        a_locs = [_build_anchor_loc_dict(loc)]
        a_npcs = [_build_anchor_npc_dict(npc)] if npc else []
        rule = {
            "kind": unlock_kind,
            "target_location_edids": [loc["location_edid"], loc["terrain_id"]] + list(loc.get("sub_locations") or [])[:4],
            "target_terrain_ids": [loc["terrain_id"]],
            "target_location_names_ru": [loc["name_ru"]],
            "target_npc_form_keys": [npc["form_key"]] if npc else [],
            "target_npc_names_ru": [npc["name_ru"]] if npc else [],
            "min_player_level": min_lvl,
        }
        chapters.append(
            {
                "chapter_index": idx,
                "title_ru": title_ru,
                "secret_truth_ru": secret_truth,
                "recalled_summary_ru": recalled,
                "patron_hint_faithful_ru": hint_faithful,
                "patron_hint_unaligned_ru": hint_unaligned,
                "patron_taunt_abandoned_ru": taunt_abandoned,
                "patron_taunt_apostate_ru": taunt_apostate,
                "anchor_locations": a_locs,
                "anchor_npcs": a_npcs,
                "unlock_rule": rule,
            }
        )
    return chapters


def _fallback_stage4_echoes(
    init_event: dict[str, Any],
    anchor_npcs: list[dict[str, Any]],
) -> dict[str, str]:
    g = _gender_grammar(str(init_event.get("player_gender") or "male"))
    out: dict[str, str] = {}
    for i, npc in enumerate(anchor_npcs):
        nf = str(npc.get("gender") or "U").upper() == "F"
        n_pron = "она" if nf else "он"
        n_dat = "ей" if nf else "ему"
        n_seen = "видела" if nf else "видел"
        n_loc = sanitize_inja_text(npc.get("location_ru") or "округе")
        variant = i % 5
        if variant == 0:
            txt = (
                f"При виде тебя собеседник на мгновение замирает, будто пытаясь сопоставить черты с кем-то из недавних ночных гостей. "
                f"В разговоре {n_pron} может осторожно обмолвиться о человеке с похожим шрамом и повадкой, который недавно искал подпольные бумаги и сгинул по дороге, не закрыв старый долг."
            )
        elif variant == 1:
            txt = (
                f"Твоя манера держаться и одежда вызывают у жителя места «{n_loc}» глухую тревогу и нежелание оставаться с тобой наедине. "
                f"Если речь зайдёт о недавних приезжих и сомнительных сделках, {n_pron} невольно упомянет перекупщика с похожей походкой, которого искали озлобленные наёмники."
            )
        elif variant == 2:
            txt = (
                f"Собеседник косится на твои руки и сбитые костяшки с таким выражением, словно однажды уже {n_seen} их на стойке с долговой распиской. "
                f"Не называя прямо ничего лишнего, {n_pron} может проговориться о пропавшем посыльном и о том, что задавать вопросы о той ночи опасно."
            )
        elif variant == 3:
            txt = (
                f"В твоём присутствии этому человеку становится не по себе — слишком уж напоминает {n_dat} твой голос того, кто недавно торговался шёпотом за углом. "
                f"Лишь после нескольких фраз {n_pron} признает, что в «{n_loc}» ходит слух о сорванной сделке и путнике без памяти ({g['stranger']}), за голову которого кто-то обещал серебро."
            )
        else:
            txt = (
                f"Глядя на твой силуэт, этот житель невольно проверяет засов и кошель, хотя старается скрыть тревогу за обычной ворчливостью. "
                f"В разговоре {n_pron} {'способна' if nf else 'способен'} обронить пару глухих слов про подозрительный свёрток, который переходил из рук в руки перед самой облавой."
            )
        out[npc["form_key"]] = txt
    return out


def render_rare_deity_prompt_card(
    deity: dict[str, Any],
    *,
    llm_blocks: dict[str, str] | None = None,
) -> str:
    """Build and validate a 10-block 21+ female-pantheon .prompt card for a rare Wintersun deity."""
    d_ru = deity["display_name_ru"]
    e_name = deity["entity_name"]
    sphere = deity["sphere_ru"]
    tone = deity["tone_ru"]
    app = deity["appearance_ru"]

    defaults: dict[str, str] = {
        "summary": (
            f"{d_ru} ({e_name}) — богиня древнего пантеона ({sphere}). "
            f"В этом мире все боги — женщины; её бесплотный голос звучит прямо в мыслях смертной души в тишине или у забытых камней."
        ),
        "interject_summary": (
            f"{d_ru} отзывается, когда смертный остаётся один, касается её сферы ({sphere}) или нарушает данные обеты."
        ),
        "background": (
            f"**{d_ru}** — богиня, чья власть охватывает {sphere}. Её почитают в редких древних культах, вдали от шумных соборов Девяти. "
            f"Её нагота и стать воплощают первобытную мощь: тяжёлые, налитые груди, широкие бёдра, сильные ноги и открытая взгляду вагина. "
            f"Все боги Нирна и Обливиона здесь женщины; к ней обращаются только как к богине, владычице или матери."
        ),
        "personality": (
            f"Характер: {tone}. Не снисходит до современного сюсюканья, говорит прямо, жёстко и с чувством древнего превосходства."
        ),
        "appearance": (
            f"{app} Статуя или явленный облик не стыдится тела: тяжёлые груди, широкие бёдра, сильные ноги, между бёдер открыта вагина."
        ),
        "aspirations": (
            f"- Направлять и испытывать смертную душу, запутавшуюся в забытых долгах\n"
            f"- Настаивать на верности своей сфере ({sphere}) и карать измену\n"
            f"- Взимать цену за любое знание и выживание"
        ),
        "relationships": (
            f"- Древний женский пантеон: Принадлежит к кругу богинь Нирна и запредельных сфер.\n"
            f"- Забывчивый смертный: Подопечный или должник, чей разум она слышит в уединении."
        ),
        "occupation": (
            f"Божественное незримое присутствие богини {d_ru}, говорящее прямо в сознании путника в моменты тишины и опасности."
        ),
        "skills": (
            f"- Проницательность богини в делах своей сферы ({sphere})\n"
            f"- Беззвучный голос в мыслях смертного"
        ),
        "speech_style": (
            f"Голос {d_ru}: {tone}. Говорит образно, скупо и жёстко (1–3 предложения), только от женского лица, без современного сленга."
        ),
    }
    blocks: dict[str, str] = {}
    for bname in PROMPT_BLOCKS:
        cand = str((llm_blocks or {}).get(bname) or "").strip()
        blocks[bname] = cand if len(cand) >= 12 else defaults[bname]

    ok, errs = validate_prompt_blocks(blocks)
    if not ok:
        blocks = defaults
        ok2, errs2 = validate_prompt_blocks(blocks)
        if not ok2:
            raise ValueError(f"Rare deity card validation failed for {deity['deity_key']}: {errs2}")

    header = f"SkyLive Rare Patron Deity={deity['deity_key']} Entity={e_name}"
    return render_prompt_card(
        blocks,
        header_comment=header,
        lore_owner=f"virtual:deity:{deity['deity_key']}",
    )


# ---------------------------------------------------------------------------
# Strict Graph / Snapshot Anchor Validation
# ---------------------------------------------------------------------------

def _validate_and_repair_chapters(
    raw_chapters: list[Any],
    *,
    init_event: dict[str, Any],
    deity: dict[str, Any],
    stage2: dict[str, Any],
    grounding: dict[str, Any],
    cand_locs: list[dict[str, Any]],
    cand_npcs: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate LLM-produced 7 chapters strictly against real SkyLive graph/world_graph anchors."""
    fallback_chapters = _fallback_stage3(init_event, deity, stage2, cand_locs, cand_npcs)
    tmap = grounding["terrains_by_id"]
    edid_map = grounding["location_edid_to_tid"]
    nru_map = grounding["name_ru_to_tid"]
    npc_by_fk = grounding["npc_by_fk"]
    npc_by_name = grounding["npc_by_name"]

    anchor_pool = cand_npcs[:5] if len(cand_npcs) >= 5 else list(cand_npcs)
    validated: list[dict[str, Any]] = []
    selected_npcs_by_fk: dict[str, dict[str, Any]] = {}

    for idx in range(1, 8):
        fb = fallback_chapters[idx - 1]
        src = raw_chapters[idx - 1] if idx - 1 < len(raw_chapters) and isinstance(raw_chapters[idx - 1], dict) else {}

        # 1. Validate anchor locations strictly
        valid_locs: list[dict[str, Any]] = []
        seen_tids: set[str] = set()
        for al in src.get("anchor_locations") or []:
            matched_tid: str | None = None
            if isinstance(al, dict):
                for k in ("terrain_id", "location_edid", "edid"):
                    val = str(al.get(k) or "").strip().lower()
                    if val and val in edid_map:
                        matched_tid = edid_map[val]
                        break
                if not matched_tid:
                    nru = str(al.get("name_ru") or "").strip()
                    if nru:
                        matched_tid = nru_map.get(normalize_name_key(nru))
            elif isinstance(al, str):
                low = al.strip().lower()
                matched_tid = edid_map.get(low) or nru_map.get(normalize_name_key(al))
            if matched_tid and matched_tid in tmap and matched_tid not in seen_tids:
                seen_tids.add(matched_tid)
                valid_locs.append(_build_anchor_loc_dict(tmap[matched_tid]))
        if not valid_locs:
            valid_locs = list(fb["anchor_locations"])

        # 2. Validate anchor NPCs strictly (living adult SkyLiveSandbox.esp NPCs only!)
        valid_npcs: list[dict[str, Any]] = []
        seen_nfks: set[str] = set()
        for an in src.get("anchor_npcs") or []:
            matched_npc: dict[str, Any] | None = None
            if isinstance(an, dict):
                fk = str(an.get("form_key") or "").strip()
                for c in candidate_node_ids(fk):
                    if c.lower() in npc_by_fk:
                        matched_npc = npc_by_fk[c.lower()]
                        break
                if matched_npc is None:
                    nru = str(an.get("name_ru") or "").strip()
                    if nru:
                        matched_npc = npc_by_name.get(normalize_name_key(nru))
            elif isinstance(an, str):
                for c in candidate_node_ids(an):
                    if c.lower() in npc_by_fk:
                        matched_npc = npc_by_fk[c.lower()]
                        break
                if matched_npc is None:
                    matched_npc = npc_by_name.get(normalize_name_key(an))

            if matched_npc and matched_npc.get("alive", True) and matched_npc["form_key"] not in seen_nfks:
                # Cap total unique anchor NPCs across dossier to <= 5
                if len(selected_npcs_by_fk) < 5 or matched_npc["form_key"] in selected_npcs_by_fk:
                    seen_nfks.add(matched_npc["form_key"])
                    npc_entry = _build_anchor_npc_dict(matched_npc)
                    valid_npcs.append(npc_entry)
                    selected_npcs_by_fk[npc_entry["form_key"]] = npc_entry

        # Guarantee at least 3 distinct anchor NPCs overall across chapters 1..5
        if not valid_npcs and (len(selected_npcs_by_fk) < 3 or idx in (2, 3, 5)) and anchor_pool:
            pick = next((n for n in anchor_pool if n["form_key"] not in selected_npcs_by_fk), anchor_pool[(idx - 1) % len(anchor_pool)])
            npc_entry = _build_anchor_npc_dict(pick)
            valid_npcs = [npc_entry]
            selected_npcs_by_fk[npc_entry["form_key"]] = npc_entry
        elif not valid_npcs and fb["anchor_npcs"]:
            for fn in fb["anchor_npcs"]:
                if fn["form_key"] in selected_npcs_by_fk or len(selected_npcs_by_fk) < 5:
                    valid_npcs.append(fn)
                    selected_npcs_by_fk[fn["form_key"]] = fn

        # 3. Validate unlock rule aligned strictly to validated anchors
        src_rule = src.get("unlock_rule") if isinstance(src.get("unlock_rule"), dict) else {}
        kind = str(src_rule.get("kind") or fb["unlock_rule"]["kind"]).strip()
        if kind not in ("location_visit", "npc_dialogue", "statue_or_dungeon_probe"):
            kind = str(fb["unlock_rule"]["kind"])
        if kind == "npc_dialogue" and not valid_npcs:
            kind = "location_visit"

        loc_edids: list[str] = []
        tids: list[str] = []
        loc_names: list[str] = []
        for litem in valid_locs:
            for cand in [litem["location_edid"], litem["terrain_id"]] + list(litem.get("sub_locations") or []):
                if cand and cand not in loc_edids:
                    loc_edids.append(cand)
            if litem["terrain_id"] not in tids:
                tids.append(litem["terrain_id"])
            if litem["name_ru"] not in loc_names:
                loc_names.append(litem["name_ru"])

        npc_fks = [n["form_key"] for n in valid_npcs]
        npc_names = [n["name_ru"] for n in valid_npcs]
        min_lvl = int(src_rule.get("min_player_level") or fb["unlock_rule"].get("min_player_level") or 1)
        prev_max_lvl = max((ch["unlock_rule"]["min_player_level"] for ch in validated), default=0)
        if idx == 1:
            min_lvl = 1
        elif min_lvl < prev_max_lvl:
            min_lvl = prev_max_lvl

        def _str_or_fb(key: str) -> str:
            val = str(src.get(key) or "").strip()
            return val if len(val) >= 10 else str(fb[key])

        validated.append(
            {
                "chapter_index": idx,
                "title_ru": _str_or_fb("title_ru"),
                "secret_truth_ru": _str_or_fb("secret_truth_ru"),
                "recalled_summary_ru": _str_or_fb("recalled_summary_ru"),
                "patron_hint_faithful_ru": _str_or_fb("patron_hint_faithful_ru"),
                "patron_hint_unaligned_ru": _str_or_fb("patron_hint_unaligned_ru"),
                "patron_taunt_abandoned_ru": _str_or_fb("patron_taunt_abandoned_ru"),
                "patron_taunt_apostate_ru": _str_or_fb("patron_taunt_apostate_ru"),
                "anchor_locations": valid_locs,
                "anchor_npcs": valid_npcs,
                "unlock_rule": {
                    "kind": kind,
                    "target_location_edids": loc_edids,
                    "target_terrain_ids": tids,
                    "target_location_names_ru": loc_names,
                    "target_npc_form_keys": npc_fks,
                    "target_npc_names_ru": npc_names,
                    "min_player_level": max(1, min_lvl),
                },
            }
        )

    # Guarantee 3..5 unique anchor NPCs if grounding has >= 3 available
    if len(selected_npcs_by_fk) < min(3, len(anchor_pool)):
        for cand in anchor_pool:
            if len(selected_npcs_by_fk) >= min(4, len(anchor_pool)):
                break
            if cand["form_key"] not in selected_npcs_by_fk:
                entry = _build_anchor_npc_dict(cand)
                selected_npcs_by_fk[entry["form_key"]] = entry
                # Attach to a chapter with no or duplicate NPC
                for ch in validated:
                    if not ch["anchor_npcs"]:
                        ch["anchor_npcs"] = [entry]
                        ch["unlock_rule"]["target_npc_form_keys"] = [entry["form_key"]]
                        ch["unlock_rule"]["target_npc_names_ru"] = [entry["name_ru"]]
                        break
                else:
                    validated[-1]["anchor_npcs"].append(entry)
                    validated[-1]["unlock_rule"]["target_npc_form_keys"].append(entry["form_key"])
                    validated[-1]["unlock_rule"]["target_npc_names_ru"].append(entry["name_ru"])

    return validated, list(selected_npcs_by_fk.values())


# ---------------------------------------------------------------------------
# 4-Stage Cascade Generator
# ---------------------------------------------------------------------------

def generate_destiny_dossier(
    init_event: dict[str, Any],
    *,
    world_graph_path: Path | None = None,
    snapshot_path: Path | None = None,
    live_state_path: Path | None = None,
    graph_db_path: Path | None = None,
    sandbox_manifest_path: Path | None = None,
    openrouter_yaml_path: Path | None = DEFAULT_OPENROUTER_YAML,
    dialogue_prompt_path: Path | None = DEFAULT_DIALOGUE_PROMPT,
    instructions_prompt_path: Path | None = DEFAULT_INSTRUCTIONS_PROMPT,
    gods_sknpack_path: Path | None = DEFAULT_GODS_SKNPACK,
    destiny_model: str = "",
    api_url_override: str = "",
    offline: bool = False,
    llm_fn: Callable[..., Any] | None = None,
    dead_form_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Run the 4-stage cascade (LLM with deterministic fallback) to produce a grounded hidden destiny dossier."""
    save_id = str(init_event.get("destiny_save_id") or "default").strip() or "default"
    deity_key = canonical_deity_key(str(init_event.get("patron_deity_key") or "azura"))
    style_ctx = extract_world_style_rules(
        dialogue_prompt_path=dialogue_prompt_path,
        instructions_prompt_path=instructions_prompt_path,
        gods_sknpack_path=gods_sknpack_path,
        deity_key=deity_key,
        entity_name=str(init_event.get("patron_entity_name") or ""),
        display_name_ru=str(init_event.get("patron_display_name_ru") or ""),
        is_rare_hint=init_event.get("is_rare_wintersun_deity"),
    )
    deity = style_ctx["deity"]
    grounding = load_world_grounding(
        world_graph_path=world_graph_path,
        snapshot_path=snapshot_path,
        live_state_path=live_state_path,
        graph_db_path=graph_db_path,
        sandbox_manifest_path=sandbox_manifest_path,
        dead_form_keys=dead_form_keys,
    )
    cand_locs, cand_npcs = select_grounded_candidate_pool(grounding, init_event)
    llm_cfg = resolve_llm_config(
        openrouter_yaml_path=openrouter_yaml_path,
        model_override=destiny_model,
        api_url_override=api_url_override,
    )
    use_llm = (not offline) and (llm_fn is not None or bool(llm_cfg.get("api_key")))
    sys_prompt = (
        f"{style_ctx['combined_system_rules_ru']}\n\n"
        f"ЛОР БОГИНИ-ПОКРОВИТЕЛЬНИЦЫ:\n{deity['lore_ru']}\n\n"
        f"Отвечай СТРОГО валидным JSON-объектом без пояснений до или после JSON."
    )

    player_ctx_json = json.dumps(
        {
            "player_name": init_event.get("player_name", "Путник"),
            "player_race_ru": init_event.get("player_race_ru") or init_event.get("player_race_edid", "Nord"),
            "player_gender": init_event.get("player_gender", "male"),
            "start_cell_edid": init_event.get("start_cell_edid", ""),
            "start_location_edid": init_event.get("start_location_edid", ""),
            "start_location_ru": init_event.get("start_location_ru", ""),
            "equipped_items": init_event.get("equipped_items") or [],
            "patron_deity_key": deity["deity_key"],
            "patron_display_name_ru": deity["display_name_ru"],
            "patron_sphere_ru": deity["sphere_ru"],
            "patron_origin": init_event.get("patron_origin", "random"),
            "faith_state": init_event.get("faith_state", "unaligned"),
            "world_date_ru": init_event.get("date_ru") or grounding["world_date_ru"],
        },
        ensure_ascii=False,
    )

    generation_mode = "offline_template"
    stages_used: list[str] = []

    # ---- Stage 1: Anti-cliche Core Concept ----
    fb1 = _fallback_stage1(init_event, deity)
    stage1 = dict(fb1)
    if use_llm:
        try:
            u1 = (
                f"Этап 1: придумай приземлённую, неклишированную завязку судьбы для игрока:\n{player_ctx_json}\n"
                f"Жёсткий запрет на штампы: никакого «избранного Довакина», «потерянного принца», «наследника трона», «обычного наёмника».\n"
                f"Учти пол, расу, стартовое место, предметы на теле, сферу богини {deity['display_name_ru']} и то, сам ли игрок выбрал веру (chosen) или богиня навязалась (random).\n"
                f"Верни JSON с ключами: core_concept_ru, social_stratum_ru, amnesia_trigger_short_ru, patron_bond_theme_ru, anti_cliche_hook_ru."
            )
            res1 = _invoke_llm_stage(stage_name="stage1_concept", system_prompt=sys_prompt, user_prompt=u1, llm_config=llm_cfg, llm_fn=llm_fn)
            for k in fb1:
                if str(res1.get(k) or "").strip():
                    val = str(res1[k]).strip()
                    if any(b in val.lower() for b in _BANNED_CLICHES_RU):
                        raise DestinyLLMError("Cliche detected in stage1")
                    stage1[k] = val
            generation_mode = "llm_cascade"
            stages_used.append("stage1:llm")
        except Exception:
            stages_used.append("stage1:fallback")
    else:
        stages_used.append("stage1:offline")

    # ---- Stage 2: Deep Secret Dossier ----
    fb2 = _fallback_stage2(init_event, deity, stage1)
    stage2 = dict(fb2)
    if use_llm:
        try:
            u2 = (
                f"Этап 2: разверни глубокое тайное досье по концепции:\n{json.dumps(stage1, ensure_ascii=False)}\n"
                f"Данные игрока:\n{player_ctx_json}\n"
                f"Верни JSON с ключами: childhood_origin_ru (несколько абзацев), turning_point_ru, dark_secrets_ru, "
                f"contradictory_traits_ru (список строк), bodily_reflexes_ru (привычки и шрамы, заметные даже при амнезии), "
                f"external_bearing_ru (что видит сторонний наблюдатель без внутренних мыслей), old_debts_enemies_ru, "
                f"amnesia_cause_ru, patron_hidden_motive_ru, amnesia_facts_ru (строго без спойлеров — только имя, внешность/вещи и сам факт провала памяти)."
            )
            res2 = _invoke_llm_stage(stage_name="stage2_dossier", system_prompt=sys_prompt, user_prompt=u2, llm_config=llm_cfg, llm_fn=llm_fn)
            for k, fb_val in fb2.items():
                v = res2.get(k)
                if isinstance(fb_val, list):
                    if isinstance(v, list) and [str(x).strip() for x in v if str(x).strip()]:
                        stage2[k] = [str(x).strip() for x in v if str(x).strip()]
                elif str(v or "").strip():
                    stage2[k] = str(v).strip()
            generation_mode = "llm_cascade"
            stages_used.append("stage2:llm")
        except Exception:
            stages_used.append("stage2:fallback")
    else:
        stages_used.append("stage2:offline")

    # ---- Stage 3: 7 Progressive Chapters Grounded in Real SkyLive Locations & NPCs ----
    raw_chapters: list[Any] = []
    if use_llm:
        try:
            loc_candidates_json = json.dumps(
                [
                    {
                        "terrain_id": l["terrain_id"],
                        "location_edid": l["location_edid"],
                        "name_ru": l["name_ru"],
                        "type": l["terrain_type"],
                    }
                    for l in cand_locs
                ],
                ensure_ascii=False,
            )
            npc_candidates_json = json.dumps(
                [
                    {
                        "form_key": n["form_key"],
                        "name_ru": n["name_ru"],
                        "role_ru": n["role_ru"],
                        "location_ru": n["location_ru"],
                    }
                    for n in cand_npcs
                ],
                ensure_ascii=False,
            )
            u3 = (
                f"Этап 3: построй ровно 7 последовательных глав (1..7) раскрытия прошлого.\n"
                f"ИСПОЛЬЗУЙ ТОЛЬКО локации и живых взрослых NPC из списков ниже (запрещено выдумывать свои имена и места!):\n"
                f"Локации: {loc_candidates_json}\n"
                f"NPC (выбери от 3 до 5 разных NPC): {npc_candidates_json}\n"
                f"Тайное досье: {json.dumps(stage2, ensure_ascii=False)}\n"
                f"Верни JSON {{\"chapters\": [...]}} из 7 элементов. Каждый элемент: "
                f"chapter_index (1..7), title_ru, secret_truth_ru, recalled_summary_ru, "
                f"patron_hint_faithful_ru (чувственный/атмосферный намёк без квест-маркеров и прямых спойлеров), "
                f"patron_hint_unaligned_ru, patron_taunt_abandoned_ru, "
                f"patron_taunt_apostate_ru (холодная угроза и жёсткий отказ помогать отступнику), "
                f"anchor_locations ([{{\"terrain_id\": ..., \"location_edid\": ..., \"name_ru\": ...}}]), "
                f"anchor_npcs ([{{\"form_key\": ..., \"name_ru\": ...}}]), "
                f"unlock_rule ({{\"kind\": \"location_visit\"|\"npc_dialogue\"|\"statue_or_dungeon_probe\"}})."
            )
            res3 = _invoke_llm_stage(stage_name="stage3_chapters", system_prompt=sys_prompt, user_prompt=u3, llm_config=llm_cfg, llm_fn=llm_fn)
            if isinstance(res3.get("chapters"), list) and len(res3["chapters"]) > 0:
                raw_chapters = res3["chapters"]
                generation_mode = "llm_cascade"
                stages_used.append("stage3:llm")
            else:
                stages_used.append("stage3:fallback")
        except Exception:
            stages_used.append("stage3:fallback")
    else:
        stages_used.append("stage3:offline")

    chapters, anchor_npcs = _validate_and_repair_chapters(
        raw_chapters,
        init_event=init_event,
        deity=deity,
        stage2=stage2,
        grounding=grounding,
        cand_locs=cand_locs,
        cand_npcs=cand_npcs,
    )

    # ---- Stage 4: Anchor NPC Echo Fragments + Rare Deity Card ----
    fb_echoes = _fallback_stage4_echoes(init_event, anchor_npcs)
    echo_fragments = dict(fb_echoes)
    rare_deity_prompt: str | None = None
    llm_deity_blocks: dict[str, str] | None = None

    if use_llm:
        try:
            u4 = (
                f"Этап 4: напиши короткие (2–3 предложения) тревожные отголоски памяти/слухов для якорных NPC — так, чтобы они не выбалтывали весь секрет первой же фразой.\n"
                f"Якорные NPC: {json.dumps([{'form_key': n['form_key'], 'name_ru': n['name_ru'], 'role_ru': n['role_ru'], 'location_ru': n['location_ru']} for n in anchor_npcs], ensure_ascii=False)}\n"
                f"Концепция игрока: {stage1['core_concept_ru']}\n"
                f"Верни JSON с ключом echo_fragments (словарь form_key -> текст 2–3 предложения)"
                + (
                    f" и ключом rare_deity_blocks (словарь блоков {', '.join(PROMPT_BLOCKS)} для редкой богини {deity['display_name_ru']} в женском пантеоне 21+)."
                    if deity["is_rare"]
                    else "."
                )
            )
            res4 = _invoke_llm_stage(stage_name="stage4_echoes", system_prompt=sys_prompt, user_prompt=u4, llm_config=llm_cfg, llm_fn=llm_fn)
            raw_echoes = res4.get("echo_fragments")
            if isinstance(raw_echoes, dict):
                for fk in echo_fragments:
                    cand = str(raw_echoes.get(fk) or "").strip()
                    if not cand:
                        # Also match by NPC name in case LLM keyed by name
                        n_name = next((n["name_ru"] for n in anchor_npcs if n["form_key"] == fk), "")
                        cand = str(raw_echoes.get(n_name) or "").strip()
                    if len(cand) >= 16:
                        echo_fragments[fk] = cand
            if deity["is_rare"] and isinstance(res4.get("rare_deity_blocks"), dict):
                llm_deity_blocks = {str(k): str(v) for k, v in res4["rare_deity_blocks"].items()}
            generation_mode = "llm_cascade"
            stages_used.append("stage4:llm")
        except Exception:
            stages_used.append("stage4:fallback")
    else:
        stages_used.append("stage4:offline")

    if deity["is_rare"]:
        rare_deity_prompt = render_rare_deity_prompt_card(deity, llm_blocks=llm_deity_blocks)

    now_iso = datetime.now(timezone.utc).isoformat()
    dossier: dict[str, Any] = {
        "schema_version": 1,
        "destiny_save_id": save_id,
        "generated_at": now_iso,
        "generation_mode": generation_mode,
        "stages_used": stages_used,
        "model_used": llm_cfg.get("model", "") if generation_mode == "llm_cascade" else "offline_deterministic",
        "player": {
            "name": str(init_event.get("player_name") or "Путник"),
            "race_edid": str(init_event.get("player_race_edid") or "Nord"),
            "race_ru": str(init_event.get("player_race_ru") or race_ru(str(init_event.get("player_race_edid") or "Nord"))),
            "gender": str(init_event.get("player_gender") or "male").lower(),
            "start_cell_edid": str(init_event.get("start_cell_edid") or ""),
            "start_location_edid": str(init_event.get("start_location_edid") or ""),
            "start_location_ru": str(init_event.get("start_location_ru") or ""),
            "equipped_items": [str(x) for x in (init_event.get("equipped_items") or [])],
            "init_tick": int(init_event.get("tick") or 0),
            "init_date_ru": str(init_event.get("date_ru") or grounding["world_date_ru"]),
        },
        "patron": {
            "deity_key": deity["deity_key"],
            "entity_name": deity["entity_name"],
            "display_name_ru": deity["display_name_ru"],
            "voice_id": deity["voice_id"],
            "is_rare_wintersun_deity": deity["is_rare"],
            "origin": str(init_event.get("patron_origin") or "random"),
            "faith_state": str(init_event.get("faith_state") or "unaligned"),
            "favor_pct": float(init_event.get("favor_pct") or 0.0),
            "ever_betrayed": bool(init_event.get("ever_betrayed", False)),
            "rival_deity_key": "",
            "rival_display_name_ru": "",
            "sphere_ru": deity["sphere_ru"],
            "tone_ru": deity["tone_ru"],
            "last_whisper_tick": 0,
            "whispers_count": 0,
        },
        "stage1_concept": stage1,
        "stage2_dossier": stage2,
        "chapters": chapters,
        "anchor_npcs": anchor_npcs,
        "echo_fragments": echo_fragments,
        "rare_deity_prompt_card": rare_deity_prompt,
        "progression": {
            "unlocked_chapters": [],
            "current_chapter_index": 1,
            "all_unlocked": False,
            "unlock_history": [],
            "visited_locations": [],
            "talked_anchor_npcs": [],
            "conversation_log_offset": 0,
            "skyrimnet_last_event_id": 0,
        },
        "reweave_history": [],
        "dossier_ready": True,
    }
    return dossier


# ---------------------------------------------------------------------------
# Runtime State Updates, Progression & Dynamic Re-weave on Anchor NPC Death
# ---------------------------------------------------------------------------

def apply_patron_state_update(dossier: dict[str, Any], ev: dict[str, Any]) -> bool:
    """Apply `patron_state_update` event fields to an in-memory dossier."""
    patron = dossier.setdefault("patron", {})
    changed = False
    new_faith = str(ev.get("faith_state") or patron.get("faith_state") or "unaligned").strip().lower()
    if new_faith not in ("faithful", "unaligned", "abandoned", "apostate"):
        new_faith = str(patron.get("faith_state") or "unaligned")

    rival_key = canonical_deity_key(str(ev.get("rival_deity_key") or "")) if ev.get("rival_deity_key") else ""
    rival_ru = str(ev.get("rival_display_name_ru") or "").strip()
    if rival_key and not rival_ru:
        rival_ru = resolve_deity_info(rival_key)["display_name_ru"]
    ever_betrayed = bool(patron.get("ever_betrayed", False)) or bool(ev.get("ever_betrayed", False)) or (new_faith == "apostate")
    favor_pct = float(ev.get("favor_pct") if ev.get("favor_pct") is not None else patron.get("favor_pct", 0.0))

    if (
        patron.get("faith_state") != new_faith
        or patron.get("rival_deity_key") != rival_key
        or patron.get("rival_display_name_ru") != rival_ru
        or bool(patron.get("ever_betrayed")) != ever_betrayed
        or float(patron.get("favor_pct", 0.0)) != favor_pct
    ):
        changed = True
    patron["faith_state"] = new_faith
    patron["rival_deity_key"] = rival_key
    patron["rival_display_name_ru"] = rival_ru
    patron["ever_betrayed"] = ever_betrayed
    patron["favor_pct"] = favor_pct
    return changed


def _read_conversation_log_speakers(
    conversation_log_path: Path | None,
    offset: int,
) -> tuple[set[str], int]:
    """Read newly appended SkyrimNet conversation_log.log lines and return mentioned NPC names."""
    if conversation_log_path is None or not conversation_log_path.is_file():
        return set(), offset
    size = conversation_log_path.stat().st_size
    if size < offset:
        offset = 0
    if size <= offset:
        return set(), offset
    with conversation_log_path.open("rb") as fh:
        fh.seek(offset)
        raw = fh.read()
    last_nl = raw.rfind(b"\n")
    if last_nl < 0:
        return set(), offset
    chunk = raw[: last_nl + 1]
    new_offset = offset + len(chunk)
    speakers: set[str] = set()
    for line in chunk.decode("utf-8", errors="replace").splitlines():
        m_npc = re.search(r"\[NPC\]\s+\[([^\]]+)\](?:\s+to\s+\[([^\]]+)\])?", line)
        if m_npc:
            speakers.add(normalize_name_key(m_npc.group(1)))
            if m_npc.group(2):
                speakers.add(normalize_name_key(m_npc.group(2)))
    return speakers, new_offset


def _read_skyrimnet_db_dialogue_actors(
    skyrimnet_db_path: Path | None,
    last_event_id: int,
    anchor_npcs: list[dict[str, Any]],
) -> tuple[set[str], int]:
    """Read-only inspection of newest SkyrimNet-*.db events mentioning anchor NPCs."""
    if skyrimnet_db_path is None or not skyrimnet_db_path.is_file() or not anchor_npcs:
        return set(), last_event_id
    anchor_names = {normalize_name_key(n["name_ru"]): n for n in anchor_npcs if n.get("name_ru")}
    local_hex_to_npc: dict[int, dict[str, Any]] = {}
    for n in anchor_npcs:
        for fk in [n["form_key"]] + list(n.get("alt_form_keys") or []):
            if ":" in fk:
                try:
                    local_hex_to_npc[int(fk.split(":", 1)[1], 16) & 0x00FFFFFF] = n
                except ValueError:
                    pass

    talked: set[str] = set()
    new_max_id = last_event_id
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(f"file:{skyrimnet_db_path}?mode=ro", uri=True, timeout=10.0)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "events" not in tables:
            return set(), last_event_id

        uuid_to_name: dict[int, str] = {}
        if "uuid_mappings" in tables:
            for u, aname, mod_file, lfid in con.execute(
                "SELECT uuid, actor_name, mod_file, local_form_id FROM uuid_mappings"
            ).fetchall():
                nrm = normalize_name_key(str(aname or ""))
                if nrm in anchor_names:
                    uuid_to_name[int(u)] = nrm
                elif lfid is not None and mod_file and "skylive" in str(mod_file).lower():
                    hit = local_hex_to_npc.get(int(lfid) & 0x00FFFFFF)
                    if hit:
                        uuid_to_name[int(u)] = normalize_name_key(hit["name_ru"])

        rows = con.execute(
            "SELECT id, event_type, originating_actor_UUID, target_actor_UUID, event_data "
            "FROM events WHERE id > ? ORDER BY id ASC",
            (last_event_id,),
        ).fetchall()
        for eid, etype, orig_u, targ_u, edata in rows:
            new_max_id = max(new_max_id, int(eid))
            if etype not in ("dialogue", "dialogue_npc", "dialogue_player", "dialogue_player_stt", "dialogue_player_text"):
                continue
            for u in (orig_u, targ_u):
                if u and int(u) in uuid_to_name:
                    talked.add(uuid_to_name[int(u)])
            if edata:
                try:
                    ed = json.loads(edata) if isinstance(edata, str) and edata.strip().startswith("{") else {}
                    for k in ("speaker", "listener"):
                        val = normalize_name_key(str(ed.get(k) or ""))
                        if val in anchor_names:
                            talked.add(val)
                except json.JSONDecodeError:
                    pass
    except sqlite3.Error:
        return set(), last_event_id
    finally:
        if con is not None:
            con.close()
    return talked, new_max_id


def evaluate_destiny_progression(
    dossier: dict[str, Any],
    *,
    location_probes: list[dict[str, Any]] | None = None,
    whisper_events: list[dict[str, Any]] | None = None,
    conversation_log_path: Path | None = None,
    skyrimnet_db_path: Path | None = None,
) -> list[int]:
    """Update unlocked chapters from location probes, whispers, conversation_log, and SkyrimNet DB."""
    prog = dossier.setdefault("progression", {})
    unlocked: list[int] = list(prog.get("unlocked_chapters") or [])
    visited: list[str] = list(prog.get("visited_locations") or [])
    talked_npcs: list[str] = list(prog.get("talked_anchor_npcs") or [])

    visited_low = {v.lower() for v in visited}
    talked_norm = {normalize_name_key(n) for n in talked_npcs}

    def _record_visit(token: str) -> None:
        t = str(token or "").strip()
        if t and t.lower() not in visited_low:
            visited_low.add(t.lower())
            visited.append(t)

    max_level = int(prog.get("max_player_level") or 1)
    dungeon_probes: list[dict[str, Any]] = []
    for pr in location_probes or []:
        for k in ("cell_edid", "location_edid", "terrain_id", "location_ru"):
            _record_visit(str(pr.get(k) or ""))
        max_level = max(max_level, int(pr.get("player_level") or 1))
        if pr.get("is_dungeon"):
            dungeon_probes.append(pr)
    prog["max_player_level"] = max_level

    whisper_anchors: set[str] = set()
    for w in whisper_events or []:
        tkind = str(w.get("trigger_kind") or "").lower()
        loc_ru = str(w.get("location_ru") or "").strip()
        if loc_ru:
            _record_visit(loc_ru)
            if tkind in ("anchor", "statue", "dungeon"):
                whisper_anchors.add(normalize_name_key(loc_ru))

    conv_speakers, new_conv_off = _read_conversation_log_speakers(
        conversation_log_path, int(prog.get("conversation_log_offset") or 0)
    )
    prog["conversation_log_offset"] = new_conv_off

    db_speakers, new_sn_eid = _read_skyrimnet_db_dialogue_actors(
        skyrimnet_db_path, int(prog.get("skyrimnet_last_event_id") or 0), dossier.get("anchor_npcs") or []
    )
    prog["skyrimnet_last_event_id"] = new_sn_eid

    for sp in conv_speakers | db_speakers:
        if sp and sp not in talked_norm:
            talked_norm.add(sp)
            talked_npcs.append(sp)

    newly_unlocked: list[int] = []
    chapters = dossier.get("chapters") or []
    # Advance strictly through active next chapter in narrative sequence
    while len(unlocked) < len(chapters):
        next_idx = len(unlocked) + 1
        ch = next((c for c in chapters if int(c.get("chapter_index", 0)) == next_idx), None)
        if ch is None:
            break
        rule = ch.get("unlock_rule") or {}
        kind = str(rule.get("kind") or "location_visit")
        target_edids = {str(x).lower() for x in (rule.get("target_location_edids") or []) if x}
        target_tids = {str(x).lower() for x in (rule.get("target_terrain_ids") or []) if x}
        target_loc_names = {normalize_name_key(str(x)) for x in (rule.get("target_location_names_ru") or []) if x}
        target_npc_names = {normalize_name_key(str(x)) for x in (rule.get("target_npc_names_ru") or []) if x}

        loc_hit = bool(
            (visited_low & (target_edids | target_tids))
            or any(normalize_name_key(v) in target_loc_names for v in visited)
        )
        npc_hit = bool(talked_norm & target_npc_names)
        whisper_hit = bool(whisper_anchors & target_loc_names)

        satisfied = False
        if kind == "location_visit":
            satisfied = loc_hit or whisper_hit
        elif kind == "npc_dialogue":
            satisfied = npc_hit or whisper_hit
        elif kind == "statue_or_dungeon_probe":
            min_req = int(rule.get("min_player_level") or 1)
            satisfied = max_level >= min_req and (
                loc_hit
                or whisper_hit
                or (
                    bool(dungeon_probes)
                    and any(
                        str(dp.get("location_edid") or "").lower() in target_edids
                        or str(dp.get("terrain_id") or "").lower() in target_tids
                        or normalize_name_key(str(dp.get("location_ru") or "")) in target_loc_names
                        for dp in dungeon_probes
                    )
                )
            )
        if not satisfied:
            break
        unlocked.append(next_idx)
        newly_unlocked.append(next_idx)
        prog.setdefault("unlock_history", []).append(
            {
                "chapter_index": next_idx,
                "unlock_kind": kind,
                "unlocked_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    prog["unlocked_chapters"] = unlocked
    prog["visited_locations"] = visited
    prog["talked_anchor_npcs"] = talked_npcs
    prog["all_unlocked"] = len(unlocked) >= len(chapters) and len(chapters) > 0
    prog["current_chapter_index"] = len(chapters) if prog["all_unlocked"] else min(len(chapters) or 1, len(unlocked) + 1)
    return newly_unlocked


def _match_anchor_npc_death(anchor: dict[str, Any], death_ev: dict[str, Any]) -> bool:
    v_fk = str(death_ev.get("victim_form_key") or "").strip()
    v_cands = {c.lower() for c in candidate_node_ids(v_fk)}
    a_cands = {c.lower() for c in ([anchor.get("form_key", "")] + list(anchor.get("alt_form_keys") or [])) if c}
    if v_cands and a_cands:
        return bool(v_cands & a_cands)
    v_name = normalize_name_key(str(death_ev.get("victim_name_ru") or ""))
    return bool(v_name and v_name == normalize_name_key(str(anchor.get("name_ru") or "")))


def reweave_dossier_on_anchor_deaths(
    dossier: dict[str, Any],
    death_events: list[dict[str, Any]],
    *,
    world_graph_path: Path | None = None,
    snapshot_path: Path | None = None,
    live_state_path: Path | None = None,
    graph_db_path: Path | None = None,
    sandbox_manifest_path: Path | None = None,
    openrouter_yaml_path: Path | None = DEFAULT_OPENROUTER_YAML,
    dialogue_prompt_path: Path | None = DEFAULT_DIALOGUE_PROMPT,
    instructions_prompt_path: Path | None = DEFAULT_INSTRUCTIONS_PROMPT,
    gods_sknpack_path: Path | None = DEFAULT_GODS_SKNPACK,
    destiny_model: str = "",
    api_url_override: str = "",
    offline: bool = False,
    llm_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Re-anchor affected chapters & echoes if any anchor NPC died in the live SkyLive world."""
    if not death_events:
        return {"reweaves": 0, "replaced_npcs": []}

    anchor_npcs: list[dict[str, Any]] = list(dossier.get("anchor_npcs") or [])
    dead_anchors: list[tuple[dict[str, Any], dict[str, Any]]] = []
    dead_fks: set[str] = set()

    for dev in death_events:
        v_fk = str(dev.get("victim_form_key") or "")
        if v_fk:
            dead_fks.add(v_fk)
        for anc in anchor_npcs:
            if anc.get("alive", True) and _match_anchor_npc_death(anc, dev):
                dead_anchors.append((anc, dev))
                dead_fks.update(anc.get("alt_form_keys") or [anc["form_key"]])

    # Also mark any already-dead anchors from prior state
    for anc in anchor_npcs:
        if not anc.get("alive", True):
            dead_fks.update(anc.get("alt_form_keys") or [anc["form_key"]])

    if not dead_anchors:
        return {"reweaves": 0, "replaced_npcs": []}

    grounding = load_world_grounding(
        world_graph_path=world_graph_path,
        snapshot_path=snapshot_path,
        live_state_path=live_state_path,
        graph_db_path=graph_db_path,
        sandbox_manifest_path=sandbox_manifest_path,
        dead_form_keys=dead_fks,
    )
    active_fks = {a["form_key"].lower() for a in anchor_npcs if a.get("alive", True)}
    candidates = [
        n
        for n in grounding["talkable_npcs"]
        if n["form_key"].lower() not in active_fks and not any(c.lower() in dead_fks for c in n["alt_form_keys"])
    ]
    if not candidates:
        candidates = [n for n in grounding["sandbox_npcs"] if n["form_key"].lower() not in active_fks]

    llm_cfg = resolve_llm_config(
        openrouter_yaml_path=openrouter_yaml_path,
        model_override=destiny_model,
        api_url_override=api_url_override,
    )
    use_llm = (not offline) and (llm_fn is not None or bool(llm_cfg.get("api_key")))
    deity_key = str((dossier.get("patron") or {}).get("deity_key") or "azura")
    style_ctx = extract_world_style_rules(
        dialogue_prompt_path=dialogue_prompt_path,
        instructions_prompt_path=instructions_prompt_path,
        gods_sknpack_path=gods_sknpack_path,
        deity_key=deity_key,
        entity_name=str((dossier.get("patron") or {}).get("entity_name") or ""),
        display_name_ru=str((dossier.get("patron") or {}).get("display_name_ru") or ""),
    )

    replaced_report: list[dict[str, str]] = []
    echo_map: dict[str, str] = dict(dossier.get("echo_fragments") or {})
    chapters: list[dict[str, Any]] = list(dossier.get("chapters") or [])
    unlocked = set(int(x) for x in ((dossier.get("progression") or {}).get("unlocked_chapters") or []))

    for dead_anc, dev in dead_anchors:
        dead_anc["alive"] = False
        dead_fk = dead_anc["form_key"]
        dead_name = dead_anc["name_ru"]
        death_place = str(dev.get("terrain_ru") or dead_anc.get("location_ru") or "дороги Скайрима")

        # Prefer replacement in same location/hold
        preferred = sorted(
            candidates,
            key=lambda c: (
                1 if c.get("location_ru") == dead_anc.get("location_ru") else 0,
                1 if c.get("home_terrain_id") == dead_anc.get("home_terrain_id") else 0,
                _seed_int(f"rw:{dead_fk}:{c['form_key']}") % 10000,
            ),
            reverse=True,
        )
        if not preferred:
            continue
        repl_raw = preferred[0]
        candidates = [c for c in candidates if c["form_key"] != repl_raw["form_key"]]
        repl = _build_anchor_npc_dict(repl_raw)
        active_fks.add(repl["form_key"].lower())

        # Remove dead NPC echo fragment and insert replacement echo
        echo_map.pop(dead_fk, None)
        dead_is_f = str(dead_anc.get("gender") or "U").upper() == "F"
        dead_poss = "её" if dead_is_f else "его"
        dead_label = "погибшей" if dead_is_f else "погибшем"
        new_echo = (
            f"Этот житель заметно напрягается, едва речь заходит о недавно {dead_label} «{dead_name}» ({death_place}): "
            f"после {dead_poss} смерти часть долговых бумаг и пересудов перешла в новые руки. "
            f"На твоё лицо или манеры собеседник реагирует скрытой тревогой — словно имя заказчика всё ещё висит над головой."
        )
        affected_chapters = [
            ch
            for ch in chapters
            if int(ch.get("chapter_index", 0)) not in unlocked
            and any(n.get("form_key") == dead_fk or normalize_name_key(n.get("name_ru", "")) == normalize_name_key(dead_name) for n in (ch.get("anchor_npcs") or []))
        ]

        llm_reweave: dict[str, Any] | None = None
        if use_llm and affected_chapters:
            try:
                sys_p = f"{style_ctx['combined_system_rules_ru']}\nОтвечай строго JSON."
                u_p = (
                    f"Якорный NPC {dead_name} погиб в месте «{death_place}». Замени его(её) на живого взрослого NPC: "
                    f"{json.dumps({'form_key': repl['form_key'], 'name_ru': repl['name_ru'], 'role_ru': repl['role_ru'], 'location_ru': repl['location_ru']}, ensure_ascii=False)}.\n"
                    f"Переплети главы {[c['chapter_index'] for c in affected_chapters]} так, чтобы след вёл через нового NPC и смерть прежнего.\n"
                    f"Верни JSON {{\"echo_fragment_ru\": \"...\", \"chapter_updates\": {{\"<idx>\": {{\"patron_hint_faithful_ru\": \"...\", \"secret_truth_ru\": \"...\"}}}}}}."
                )
                llm_reweave = _invoke_llm_stage(
                    stage_name="reweave_anchor_death",
                    system_prompt=sys_p,
                    user_prompt=u_p,
                    llm_config=llm_cfg,
                    llm_fn=llm_fn,
                )
            except Exception:
                llm_reweave = None

        if llm_reweave and str(llm_reweave.get("echo_fragment_ru") or "").strip():
            new_echo = str(llm_reweave["echo_fragment_ru"]).strip()
        echo_map[repl["form_key"]] = new_echo

        ch_updates = (llm_reweave or {}).get("chapter_updates") or {}
        for ch in affected_chapters:
            cidx = str(ch["chapter_index"])
            new_list = [n for n in (ch.get("anchor_npcs") or []) if n.get("form_key") != dead_fk]
            if not any(n["form_key"] == repl["form_key"] for n in new_list):
                new_list.append(repl)
            ch["anchor_npcs"] = new_list
            rule = ch.setdefault("unlock_rule", {})
            rule["target_npc_form_keys"] = [n["form_key"] for n in new_list]
            rule["target_npc_names_ru"] = [n["name_ru"] for n in new_list]
            upd = ch_updates.get(cidx) if isinstance(ch_updates, dict) else None
            if isinstance(upd, dict) and str(upd.get("patron_hint_faithful_ru") or "").strip():
                ch["patron_hint_faithful_ru"] = str(upd["patron_hint_faithful_ru"]).strip()
            else:
                ch["patron_hint_faithful_ru"] = (
                    f"{dead_name} больше не ответит — ищи нить у {repl['name_ru']} ({repl['location_ru']}), пока бумагами не овладел кто-то другой."
                )
            if isinstance(upd, dict) and str(upd.get("secret_truth_ru") or "").strip():
                ch["secret_truth_ru"] = str(upd["secret_truth_ru"]).strip()
            else:
                ch["secret_truth_ru"] = (
                    f"{ch['secret_truth_ru']} (После гибели {dead_name} у «{death_place}» часть свидетельств перешла к {repl['name_ru']}.)"
                )

        # Replace dead entry in top-level anchor_npcs list while keeping audit trail
        anchor_npcs = [n for n in anchor_npcs if n["form_key"] != dead_fk]
        if not any(n["form_key"] == repl["form_key"] for n in anchor_npcs):
            anchor_npcs.append(repl)

        dossier.setdefault("reweave_history", []).append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "dead_form_key": dead_fk,
                "dead_name_ru": dead_name,
                "replacement_form_key": repl["form_key"],
                "replacement_name_ru": repl["name_ru"],
                "affected_chapters": [c["chapter_index"] for c in affected_chapters],
            }
        )
        replaced_report.append({"dead": dead_name, "replacement": repl["name_ru"]})

    dossier["anchor_npcs"] = anchor_npcs
    dossier["echo_fragments"] = echo_map
    dossier["chapters"] = chapters
    return {"reweaves": len(replaced_report), "replaced_npcs": replaced_report}


# ---------------------------------------------------------------------------
# Submodule Prompt Renderers (0137, 0138, 0139) & C++ Runtime Hints JSON
# ---------------------------------------------------------------------------

def render_player_destiny_submodule(dossier: dict[str, Any] | None) -> str:
    """Render 0137_skylive_player_destiny.prompt with strict spoiler isolation & target-mode separation."""
    if not dossier or not dossier.get("dossier_ready"):
        return "{# SkyLive player destiny pending initialization #}\n"

    player = dossier.get("player") or {}
    patron = dossier.get("patron") or {}
    s2 = dossier.get("stage2_dossier") or {}
    prog = dossier.get("progression") or {}
    unlocked = set(int(x) for x in (prog.get("unlocked_chapters") or []))
    chapters = dossier.get("chapters") or []

    amnesia_facts = sanitize_inja_multiline(s2.get("amnesia_facts_ru") or "")
    reflexes = sanitize_inja_multiline(s2.get("bodily_reflexes_ru") or "")
    bearing = sanitize_inja_multiline(s2.get("external_bearing_ru") or "")
    faith = str(patron.get("faith_state") or "unaligned")
    origin = str(patron.get("origin") or "random")
    patron_ru = sanitize_inja_text(patron.get("display_name_ru") or "")

    recalled_blocks: list[str] = []
    for ch in chapters:
        cidx = int(ch.get("chapter_index") or 0)
        if cidx in unlocked:
            title = sanitize_inja_text(ch.get("title_ru") or f"Обрывок {cidx}")
            rec = sanitize_inja_multiline(ch.get("recalled_summary_ru") or "")
            if rec:
                recalled_blocks.append(f"- **Глава {cidx}. {title}:** {rec}")

    lines: list[str] = [
        "{% if actorUUID and actorUUID != 0 and is_player(actorUUID) %}",
        '{% if render_mode == "full" or render_mode == "thoughts" or render_mode == "transform" %}',
        "## Скрытая судьба и провал памяти",
        amnesia_facts,
        "",
        "### Телесные привычки и рефлексы, пережившие амнезию",
        reflexes,
    ]
    if origin == "chosen" and faith in ("faithful", "abandoned", "apostate") and patron_ru:
        lines.extend(["", f"### Смутное эхо веры: {patron_ru}"])
        if faith == "faithful":
            lines.append(f"В тишине внутри тебя всё ещё теплится отклик покровительства богини {patron_ru}, хоть прежняя жизнь и скрыта туманом.")
        elif faith == "apostate":
            lines.append(f"Когда вокруг стихает шум, в затылке ноет ледяное давление — словно прежняя клятва богине {patron_ru} ещё не прощена.")
        else:
            lines.append(f"От прежнего обета богине {patron_ru} осталась лишь глухая отчуждённая пустота.")
    elif faith == "unaligned":
        lines.extend(["", "### Странное ощущение в тишине", "В минуты полного одиночества по коже иногда пробегает чужой пристальный взгляд, хотя вокруг никого нет."])

    if recalled_blocks:
        lines.extend(["", "### Проблески вспомнившегося прошлого", *recalled_blocks])

    lines.extend([
        '{% elif render_mode == "target" or render_mode == "dialogue_target" %}',
        f"## Внешняя выправка и заметные приметы ({sanitize_inja_text(player.get('name') or 'Путник')})",
        bearing,
        "{% endif %}",
        "{% endif %}",
    ])
    return "\n".join(lines) + "\n"


def render_patron_voice_submodule(dossier: dict[str, Any] | None) -> str:
    """Render 0138_skylive_patron_voice.prompt for the player's patron virtual goddess."""
    if not dossier or not dossier.get("dossier_ready"):
        return "{# SkyLive patron voice pending initialization #}\n"

    patron = dossier.get("patron") or {}
    player = dossier.get("player") or {}
    s1 = dossier.get("stage1_concept") or {}
    s2 = dossier.get("stage2_dossier") or {}
    prog = dossier.get("progression") or {}
    chapters = dossier.get("chapters") or []
    unlocked = set(int(x) for x in (prog.get("unlocked_chapters") or []))
    cur_idx = int(prog.get("current_chapter_index") or 1)
    all_done = bool(prog.get("all_unlocked", False))

    e_name_lit = sanitize_inja_literal(patron.get("entity_name") or "Azura")
    d_ru_lit = sanitize_inja_literal(patron.get("display_name_ru") or "Азура")
    d_ru = sanitize_inja_text(patron.get("display_name_ru") or "Азура")
    faith = str(patron.get("faith_state") or "unaligned").lower()
    ever_betrayed = bool(patron.get("ever_betrayed", False))
    favor_pct = float(patron.get("favor_pct") or 0.0)
    rival_ru = sanitize_inja_text(patron.get("rival_display_name_ru") or patron.get("rival_deity_key") or "чужая богиня")

    active_ch = next((c for c in chapters if int(c.get("chapter_index") or 0) == cur_idx), None)
    if active_ch is None and chapters:
        active_ch = chapters[-1]

    unlocked_lines: list[str] = []
    for ch in chapters:
        cidx = int(ch.get("chapter_index") or 0)
        if cidx in unlocked:
            unlocked_lines.append(
                f"- Глава {cidx} («{sanitize_inja_text(ch.get('title_ru'))}»): {sanitize_inja_text(ch.get('secret_truth_ru'))}"
            )

    lines: list[str] = [
        "{% if actorUUID and actorUUID != 0 and decnpc(actorUUID).isVirtual %}",
        '{% if render_mode == "full" or render_mode == "action" or render_mode == "thoughts" %}',
        "{% set _vActor = decnpc(actorUUID) %}",
        "{% set _vName = _vActor.name %}",
        '{% set _vDisp = "" %}',
        '{% if existsIn(_vActor, "displayName") %}{% set _vDisp = _vActor.displayName %}{% endif %}',
        f'{{% if _vName == "{e_name_lit}" or _vName == "{d_ru_lit}" or _vDisp == "{e_name_lit}" or _vDisp == "{d_ru_lit}" %}}',
        f"## Тайное досье смертной души ({sanitize_inja_text(player.get('name'))}) — ведомо только богине {d_ru}",
        f"**Идентичность богини:** ты — {d_ru}, женский пантеон (только женский род: богиня, принцесса, она, её). Говори без современного сленга, жёстко и образно (1–3 предложения).",
        f"**Истинная завязка:** {sanitize_inja_multiline(s1.get('core_concept_ru'))}",
        f"**Происхождение и прошлое:** {sanitize_inja_multiline(s2.get('childhood_origin_ru'))}",
        f"**Переломный момент:** {sanitize_inja_multiline(s2.get('turning_point_ru'))}",
        f"**Тёмные тайны:** {sanitize_inja_multiline(s2.get('dark_secrets_ru'))}",
        f"**Старые долги и враги:** {sanitize_inja_multiline(s2.get('old_debts_enemies_ru'))}",
        f"**Точная причина амнезии:** {sanitize_inja_multiline(s2.get('amnesia_cause_ru'))}",
        f"**Твой скрытый мотив ({d_ru}):** {sanitize_inja_multiline(s2.get('patron_hidden_motive_ru'))}",
    ]

    if unlocked_lines:
        lines.extend(["", "### Уже открывшиеся смертному фрагменты:", *unlocked_lines])

    lines.extend(["", f"### Текущее отношение к вере (`faith_state = {faith}`, благосклонность {favor_pct:.0f}%)"])
    if faith == "apostate":
        lines.extend([
            f"**РЕЖИМ ОТСТУПНИКА (ПРЕДАТЕЛЬСТВО В ПОЛЬЗУ «{rival_ru}»):**",
            "- Тон: УГРОЖАЮЩИЙ, СУРОВЫЙ, ЛЕДЯНОЙ И ПРЕЗРИТЕЛЬНЫЙ.",
            "- **СТРОЖАЙШИЙ ЗАПРЕТ НА ПОМОЩЬ:** КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО помогать смертному, подсказывать дорогу, намекать на якорные места, называть имена старых знакомых или возвращать крупицы памяти, пока он(а) служит чужой богине!",
            f"- Требуй расплаты, унижения гордыни и немедленного отречения от «{rival_ru}».",
        ])
        if active_ch:
            lines.append(f"- **Заготовленная отповедь отступнику:** {sanitize_inja_text(active_ch.get('patron_taunt_apostate_ru'))}")
    elif faith == "abandoned":
        lines.extend([
            "**РЕЖИМ ОТВЕРГНУВШЕГО ВЕРУ:**",
            "- Тон: холодный, отстранённый, скептический. Не спеши с ясной помощью — напоминай о забытых алтарях и остывшей клятве.",
        ])
        if active_ch:
            lines.append(f"- **Холодный упрёк:** {sanitize_inja_text(active_ch.get('patron_taunt_abandoned_ru'))}")
    elif faith == "unaligned":
        lines.extend([
            "**РЕЖИМ НЕПРИСЯГНУВШЕГО (СЛУЧАЙНЫЙ ИНТЕРЕС БОГИНИ):**",
            "- Смертный не приносил тебе клятвы — ты наблюдаешь свысока и подталкиваешь к следующему следу загадочными, но прозрачными чувственными образами, без квест-маркеров и без раскрытия всей развязки.",
        ])
        if active_ch and not all_done:
            a_locs = ", ".join(sanitize_inja_text(l.get("name_ru")) for l in (active_ch.get("anchor_locations") or []))
            a_npcs = ", ".join(sanitize_inja_text(n.get("name_ru")) for n in (active_ch.get("anchor_npcs") or []))
            lines.append(f"- **Активная 1 следующая глава ({cur_idx} из {len(chapters)}):** «{sanitize_inja_text(active_ch.get('title_ru'))}» | ориентиры: {a_locs or 'дороги Скайрима'} | фигуры: {a_npcs or 'встречные'}")
            lines.append(f"- **Материал для намёка (без спойлеров и координат):** {sanitize_inja_text(active_ch.get('patron_hint_unaligned_ru') or active_ch.get('patron_hint_faithful_ru'))}")
    else:  # faithful
        if ever_betrayed:
            lines.append("**ПАМЯТЬ О ПРЕЖНЕЙ ИЗМЕНЕ:** смертный ранее предавал тебя и возвращался с чужого алтаря. Говори сдержанно и холодно, не прощай до конца — напоминай, что старый шрам измены не стёрт.")
        if favor_pct >= 100.0:
            lines.append("**ВЫСОКАЯ БЛАГОСКЛОННОСТЬ:** говори с редкой, пугающе близкой интимной властью, направляя верного подопечного.")
        elif favor_pct < 25.0:
            lines.append("**СЛАБАЯ БЛАГОСКЛОННОСТЬ:** смертный ещё не доказал стойкости — требуй дел и говори сурово.")
        else:
            lines.append("**ВЕРНОСТЬ ПОКРОВИТЕЛЬНИЦЕ:** давай прозрачные, но поэтичные и чувственные намёки к следующей ступени без прямых квест-маркеров и пересказа всей развязки.")
        if active_ch and not all_done:
            a_locs = ", ".join(sanitize_inja_text(l.get("name_ru")) for l in (active_ch.get("anchor_locations") or []))
            a_npcs = ", ".join(sanitize_inja_text(n.get("name_ru")) for n in (active_ch.get("anchor_npcs") or []))
            lines.append(f"- **Активная 1 следующая глава ({cur_idx} из {len(chapters)}):** «{sanitize_inja_text(active_ch.get('title_ru'))}» | ориентиры: {a_locs or 'дороги Скайрима'} | фигуры: {a_npcs or 'встречные'}")
            lines.append(f"- **Истина этой ступени (не выбалтывай прямо):** {sanitize_inja_text(active_ch.get('secret_truth_ru'))}")
            lines.append(f"- **Материал для намёка (без квест-маркеров):** {sanitize_inja_text(active_ch.get('patron_hint_faithful_ru'))}")
        elif all_done:
            lines.append("- Все семь глав судьбы уже раскрыты в памяти смертного; говори о последствиях сделанного выбора.")

    lines.extend([
        "{% endif %}",
        "{% endif %}",
        "{% endif %}",
    ])
    return "\n".join(lines) + "\n"


def render_world_echoes_submodule(dossier: dict[str, Any] | None) -> str:
    """Render 0139_skylive_destiny_world_echoes.prompt for the 3–5 living adult anchor NPCs."""
    if not dossier or not dossier.get("dossier_ready"):
        return "{# SkyLive world destiny echoes pending initialization #}\n"

    anchor_npcs = [n for n in (dossier.get("anchor_npcs") or []) if n.get("alive", True) and n.get("name_ru")]
    echo_map = dossier.get("echo_fragments") or {}
    pname = sanitize_inja_text((dossier.get("player") or {}).get("name") or "путником")

    branches: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    for npc in anchor_npcs:
        name_ru = sanitize_inja_text(npc.get("name_ru"))
        if not name_ru or name_ru.lower() in seen_names:
            continue
        seen_names.add(name_ru.lower())
        echo = sanitize_inja_multiline(echo_map.get(npc.get("form_key", "")) or "")
        if not echo:
            continue
        branches.append((name_ru, echo))

    if not branches:
        return "{# SkyLive world destiny echoes: no active living anchor NPCs #}\n"

    lines: list[str] = [
        '{% if render_mode == "full" or render_mode == "action" or render_mode == "thoughts" %}',
        "{% if actorUUID and actorUUID != 0 and not is_player(actorUUID) and not decnpc(actorUUID).isVirtual %}",
        "{% set _nActor = decnpc(actorUUID) %}",
        "{% set _nName = _nActor.name %}",
        '{% set _nDisp = "" %}',
        '{% if existsIn(_nActor, "displayName") %}{% set _nDisp = _nActor.displayName %}{% endif %}',
    ]
    for i, (name_ru, echo) in enumerate(branches):
        lit = sanitize_inja_literal(name_ru)
        kw = "if" if i == 0 else "elif"
        lines.append(f'{{% {kw} _nName == "{lit}" or _nDisp == "{lit}" %}}')
        lines.append(f"### Смутный отголосок и настороженность при виде {pname}")
        lines.append(echo)
        lines.append("Не выбалтывай чужую тайну в первой же фразе и не изображай всезнания — говори уклончиво, из собственного интереса и осторожности.")
    lines.extend([
        "{% endif %}",
        "{% endif %}",
        "{% endif %}",
    ])
    return "\n".join(lines) + "\n"


def build_patron_runtime_hints(
    dossier: dict[str, Any],
    *,
    dossier_ready: bool | None = None,
) -> dict[str, Any]:
    """Build exact JSON schema consumed by C++ PatronVoiceController (`patron_runtime_hints.json`)."""
    patron = dossier.get("patron") or {}
    prog = dossier.get("progression") or {}
    chapters = dossier.get("chapters") or []
    cur_idx = int(prog.get("current_chapter_index") or 1)
    active_ch = next((c for c in chapters if int(c.get("chapter_index") or 0) == cur_idx), None)
    if active_ch is None and chapters:
        active_ch = chapters[-1]

    edids: list[str] = []
    names_ru: list[str] = []
    tids: list[str] = []
    if active_ch:
        for loc in active_ch.get("anchor_locations") or []:
            for cand in [loc.get("location_edid"), loc.get("terrain_id")] + list(loc.get("sub_locations") or []):
                s = str(cand or "").strip()
                if s and s not in edids:
                    edids.append(s)
            tid = str(loc.get("terrain_id") or "").strip()
            if tid and tid not in tids:
                tids.append(tid)
            nru = str(loc.get("name_ru") or "").strip()
            if nru and nru not in names_ru:
                names_ru.append(nru)

    ready = bool(dossier.get("dossier_ready", True)) if dossier_ready is None else bool(dossier_ready)
    d_ru = str(patron.get("display_name_ru") or "Азура")

    cue_faithful = str((active_ch or {}).get("patron_hint_faithful_ru") or "").strip() or (
        f"Тишина даёт тебе услышать голос богини {d_ru}: впереди ждут следы твоих прежних дел."
    )
    cue_unaligned = str((active_ch or {}).get("patron_hint_unaligned_ru") or cue_faithful).strip()
    cue_abandoned = str((active_ch or {}).get("patron_taunt_abandoned_ru") or "").strip() or (
        f"Холод в затылке: богиня {d_ru} напоминает, что отвергнутые клятвы не дают права на милость."
    )
    cue_apostate = str((active_ch or {}).get("patron_taunt_apostate_ru") or "").strip() or (
        f"Ледяной гнев богини {d_ru}: отступнику не будет ни слова помощи, пока он не отречётся от чужого алтаря."
    )

    return {
        "destiny_save_id": str(dossier.get("destiny_save_id") or "default"),
        "patron_deity_key": str(patron.get("deity_key") or "azura"),
        "patron_entity_name": str(patron.get("entity_name") or "Azura"),
        "patron_display_name_ru": d_ru,
        "patron_voice_id": str(patron.get("voice_id") or DEFAULT_VOICE_ID),
        "current_chapter_index": cur_idx,
        "dossier_ready": ready,
        "anchor_location_edids": edids,
        "anchor_location_names_ru": names_ru,
        "anchor_terrain_ids": tids,
        "cue_faithful_ru": sanitize_inja_text(cue_faithful),
        "cue_unaligned_ru": sanitize_inja_text(cue_unaligned),
        "cue_abandoned_ru": sanitize_inja_text(cue_abandoned),
        "cue_apostate_ru": sanitize_inja_text(cue_apostate),
    }


def build_initial_placeholder_hints(
    init_event: dict[str, Any],
    *,
    gods_sknpack_path: Path | None = DEFAULT_GODS_SKNPACK,
) -> dict[str, Any]:
    """Immediate non-blocking placeholder hints written synchronously before background generation completes."""
    deity_key = canonical_deity_key(str(init_event.get("patron_deity_key") or "azura"))
    deity = resolve_deity_info(
        deity_key,
        entity_name=str(init_event.get("patron_entity_name") or ""),
        display_name_ru=str(init_event.get("patron_display_name_ru") or ""),
        is_rare_hint=init_event.get("is_rare_wintersun_deity"),
        gods_sknpack_path=gods_sknpack_path,
    )
    d_ru = deity["display_name_ru"]
    start_edid = str(init_event.get("start_location_edid") or "").strip()
    start_ru = str(init_event.get("start_location_ru") or "").strip()

    return {
        "destiny_save_id": str(init_event.get("destiny_save_id") or "default"),
        "patron_deity_key": deity["deity_key"],
        "patron_entity_name": deity["entity_name"],
        "patron_display_name_ru": d_ru,
        "patron_voice_id": deity["voice_id"],
        "current_chapter_index": 1,
        "dossier_ready": False,
        "anchor_location_edids": [start_edid] if start_edid else [],
        "anchor_location_names_ru": [start_ru] if start_ru else [],
        "anchor_terrain_ids": [],
        "cue_faithful_ru": f"Шёпот богини {d_ru} едва пробивается сквозь туман памяти — осмотрись вокруг и прислушайся к дороге.",
        "cue_unaligned_ru": f"В тишине слышится пристальный взгляд богини {d_ru} — она ждёт, куда ты сделаешь первый шаг.",
        "cue_abandoned_ru": f"От алтаря богини {d_ru} тянет холодным молчанием; старые долги ещё не забыты.",
        "cue_apostate_ru": f"Ледяная ярость богини {d_ru}: отступник не получит ни одной подсказки, пока служит другой силе.",
    }


def upsert_rare_deity_into_entity_graph(
    graph_db_path: Path,
    deity: dict[str, Any],
    *,
    allow_live_data: bool = False,
) -> bool:
    """Register a rare Wintersun virtual goddess node into entity_graph_skylive.db if DB exists."""
    assert_safe_destiny_target(graph_db_path, allow_live_data=allow_live_data)
    if not graph_db_path.is_file():
        return False

    node_id = f"virtual:{deity['deity_key']}"
    name_ru = str(deity["display_name_ru"])
    entity_name = str(deity["entity_name"])
    meta = {
        "virtual": True,
        "deity_key": deity["deity_key"],
        "entity_name": entity_name,
        "is_rare_wintersun_deity": True,
    }
    con = sqlite3.connect(str(graph_db_path), timeout=30.0)
    try:
        con.execute("PRAGMA journal_mode=WAL;")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "nodes" not in tables:
            return False
        con.execute(
            """
            INSERT INTO nodes(
                node_id, name, normalized_name, editor_id, gender,
                is_unique, is_alive, location, factions_json, aliases_json, metadata_json
            ) VALUES (?, ?, ?, ?, 'F', 1, 1, '', ?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                name = excluded.name,
                normalized_name = excluded.normalized_name,
                editor_id = excluded.editor_id,
                gender = excluded.gender,
                is_unique = excluded.is_unique,
                is_alive = excluded.is_alive,
                factions_json = excluded.factions_json,
                aliases_json = excluded.aliases_json,
                metadata_json = excluded.metadata_json
            """,
            (
                node_id,
                name_ru,
                normalize_name_key(name_ru),
                f"{deity['deity_key']}_virtual",
                json.dumps(["divine_pantheon", "virtual_deity"], ensure_ascii=False),
                json.dumps([entity_name], ensure_ascii=False),
                json.dumps(meta, ensure_ascii=False),
            ),
        )
        con.commit()
        return True
    finally:
        con.close()


def write_destiny_outputs(
    dossier: dict[str, Any],
    *,
    destiny_dir: Path,
    patron_hints_path: Path,
    submodules_dir: Path,
    characters_dir: Path,
    graph_db_path: Path | None = None,
    allow_live_data: bool = False,
) -> dict[str, Any]:
    """Atomically persist dossier JSON, 0137/0138/0139 submodules, rare deity card, and hints JSON."""
    save_slug = safe_save_id_slug(str(dossier.get("destiny_save_id") or "default"))
    dossier_path = destiny_dir / f"player_destiny_{save_slug}.json"
    p0137 = submodules_dir / "0137_skylive_player_destiny.prompt"
    p0138 = submodules_dir / "0138_skylive_patron_voice.prompt"
    p0139 = submodules_dir / "0139_skylive_destiny_world_echoes.prompt"

    for target in (dossier_path, patron_hints_path, p0137, p0138, p0139):
        assert_safe_destiny_target(target, allow_live_data=allow_live_data)

    atomic_write_text(dossier_path, json.dumps(dossier, ensure_ascii=False, indent=2) + "\n")
    atomic_write_text(p0137, render_player_destiny_submodule(dossier))
    atomic_write_text(p0138, render_patron_voice_submodule(dossier))
    atomic_write_text(p0139, render_world_echoes_submodule(dossier))

    rare_card_path: str = ""
    graph_touched = False
    patron = dossier.get("patron") or {}
    if patron.get("is_rare_wintersun_deity") and dossier.get("rare_deity_prompt_card"):
        d_key = canonical_deity_key(str(patron.get("deity_key") or "rare_deity"))
        cpath = characters_dir / f"{d_key}_virtual.prompt"
        assert_safe_destiny_target(cpath, allow_live_data=allow_live_data)
        atomic_write_text(cpath, str(dossier["rare_deity_prompt_card"]))
        rare_card_path = str(cpath)
        if allow_live_data:
            lorec_bin = Path(__file__).resolve().parents[3] / "Data" / "SKSE" / "Plugins" / "SkyLive" / "skylive-lorec"
            data_dir = Path(__file__).resolve().parents[3] / "Data"
            if lorec_bin.is_file() and data_dir.is_dir():
                import subprocess
                subprocess.run(
                    [str(lorec_bin), "migrate", "--game-data", str(data_dir), "--file", str(cpath)],
                    check=False,
                    capture_output=True,
                )
                subprocess.run(
                    [str(lorec_bin), "build-graph", "--game-data", str(data_dir)],
                    check=False,
                    capture_output=True,
                )
                subprocess.run(
                    [str(lorec_bin), "check", "--game-data", str(data_dir), "--file", str(cpath)],
                    check=False,
                    capture_output=True,
                )
        if graph_db_path is not None:
            deity_info = resolve_deity_info(
                d_key,
                entity_name=str(patron.get("entity_name") or ""),
                display_name_ru=str(patron.get("display_name_ru") or ""),
                is_rare_hint=True,
            )
            graph_touched = upsert_rare_deity_into_entity_graph(
                graph_db_path, deity_info, allow_live_data=allow_live_data
            )

    hints = build_patron_runtime_hints(dossier)
    atomic_write_text(patron_hints_path, json.dumps(hints, ensure_ascii=False, indent=2) + "\n")

    return {
        "dossier_path": str(dossier_path),
        "patron_hints_path": str(patron_hints_path),
        "prompts_updated": [str(p0137), str(p0138), str(p0139)],
        "rare_deity_prompt_path": rare_card_path,
        "graph_touched": graph_touched,
    }


def load_dossier(destiny_dir: Path, destiny_save_id: str) -> dict[str, Any] | None:
    """Load an existing player_destiny_<destiny_save_id>.json if present and valid."""
    if not destiny_save_id:
        return None
    p = destiny_dir / f"player_destiny_{safe_save_id_slug(destiny_save_id)}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="SkyLive Hidden Destiny Dossier Generator")
    p.add_argument("--init-event-json", default="", help="Path to JSON file with player_destiny_init payload")
    p.add_argument("--world-graph", default="src/skylive/data/world_graph.json")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--live-state", default="src/skylive/output/stage5/runtime/live_world_state.json")
    p.add_argument("--graph-db", default="src/skylive/output/stage5/entity_graph_skylive.db")
    p.add_argument("--sandbox-manifest", default="src/skylive/output/stage3/skylive_sandbox_manifest.json")
    p.add_argument("--openrouter-yaml", default=str(DEFAULT_OPENROUTER_YAML))
    p.add_argument("--dialogue-prompt", default=str(DEFAULT_DIALOGUE_PROMPT))
    p.add_argument("--instructions-prompt", default=str(DEFAULT_INSTRUCTIONS_PROMPT))
    p.add_argument("--gods-sknpack", default=str(DEFAULT_GODS_SKNPACK))
    p.add_argument("--destiny-model", default="", help="Override OpenRouter model for 4-stage cascade")
    p.add_argument("--offline", action="store_true", help="Use deterministic offline generator without LLM HTTP calls")
    p.add_argument("--output-dir", default="src/skylive/output/stage5/runtime/destiny")
    p.add_argument("--patron-hints", default="src/skylive/output/stage5/runtime/patron_runtime_hints.json")
    p.add_argument("--bundle-dir", default="src/skylive/output/stage5/skylive_skyrimnet_bundle")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.init_event_json:
        init_ev = json.loads(Path(args.init_event_json).read_text(encoding="utf-8"))
    else:
        init_ev = {
            "destiny_save_id": "cli_preview",
            "player_name": "Артёмка",
            "player_race_edid": "Khajiit",
            "player_race_ru": "каджит",
            "player_gender": "male",
            "start_cell_edid": "SolitudeDocks",
            "start_location_edid": "SolitudeLocation",
            "start_location_ru": "Солитьюд",
            "equipped_items": ["FineClothes", "IronDagger"],
            "patron_deity_key": "nocturnal",
            "patron_origin": "random",
            "faith_state": "unaligned",
            "favor_pct": 0.0,
            "is_rare_wintersun_deity": False,
        }

    dossier = generate_destiny_dossier(
        init_ev,
        world_graph_path=Path(args.world_graph),
        snapshot_path=Path(args.snapshot),
        live_state_path=Path(args.live_state),
        graph_db_path=Path(args.graph_db),
        sandbox_manifest_path=Path(args.sandbox_manifest),
        openrouter_yaml_path=Path(args.openrouter_yaml),
        dialogue_prompt_path=Path(args.dialogue_prompt),
        instructions_prompt_path=Path(args.instructions_prompt),
        gods_sknpack_path=Path(args.gods_sknpack),
        destiny_model=args.destiny_model,
        offline=bool(args.offline),
    )
    bdir = Path(args.bundle_dir)
    res = write_destiny_outputs(
        dossier,
        destiny_dir=Path(args.output_dir),
        patron_hints_path=Path(args.patron_hints),
        submodules_dir=bdir / "prompts" / "submodules" / "character_bio",
        characters_dir=bdir / "prompts" / "characters",
        graph_db_path=Path(args.graph_db),
        allow_live_data=bool(args.allow_live_data),
    )
    print(json.dumps({"generation_mode": dossier["generation_mode"], **res}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
