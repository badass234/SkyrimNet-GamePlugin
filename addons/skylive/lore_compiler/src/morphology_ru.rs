use crate::types::{EntityKind, EntityRecord};
use crate::world_index::{normalize_lookup, WorldIndex};
use aho_corasick::{AhoCorasick, AhoCorasickBuilder, MatchKind};
use std::collections::{HashMap, HashSet};

#[derive(Debug, Clone)]
pub struct SurfaceHit {
    pub canonical_id: String,
    pub kind: EntityKind,
    pub surface: String,
    pub priority: u8,
}

pub struct MorphologyScanner {
    ac: AhoCorasick,
    patterns: Vec<Vec<SurfaceHit>>,
}

impl MorphologyScanner {
    pub fn build(index: &WorldIndex) -> Self {
        let mut pat_map: HashMap<String, Vec<SurfaceHit>> = HashMap::new();
        let stop = build_stoplist();

        // Count first-word occurrences among unique NPCs to safely index unique mononyms (>=6 chars)
        // and count unique second-word surnames after rank/title words (e.g. "Генерал Туллий" -> "Туллий")
        let mut first_word_counts: HashMap<String, usize> = HashMap::new();
        let mut rank_surname_counts: HashMap<String, HashSet<String>> = HashMap::new();
        for ent in index.entities.values() {
            if ent.kind == EntityKind::Npc && ent.is_unique && !ent.editor_id.contains("zzzVoice") {
                for raw in [&ent.name_ru, &ent.name_en] {
                    let norm = normalize_lookup(raw);
                    let mut it = norm.split_whitespace();
                    if let Some(first) = it.next() {
                        if first.chars().count() >= 6 && !stop.contains(first) {
                            *first_word_counts.entry(first.to_string()).or_insert(0) += 1;
                        }
                        if is_rank_prefix(first) {
                            if let Some(second) = it.next() {
                                if it.next().is_none()
                                    && second.chars().count() >= 5
                                    && !stop.contains(second)
                                {
                                    rank_surname_counts
                                        .entry(second.to_string())
                                        .or_default()
                                        .insert(norm.clone());
                                }
                            }
                        }
                    }
                }
            }
        }

        for ent in index.entities.values() {
            if !should_index_for_unlinked(ent, index) {
                continue;
            }
            let is_core_plugin = matches!(
                ent.plugin.as_str(),
                "skyrim.esm"
                    | "update.esm"
                    | "dawnguard.esm"
                    | "hearthfires.esm"
                    | "dragonborn.esm"
                    | "skylivesandbox.esp"
                    | "skylive"
                    | "overlay"
            );
            let priority = match ent.kind {
                EntityKind::DynQuest | EntityKind::DynItem => 8,
                EntityKind::Virtual => 7,
                EntityKind::Npc => {
                    let base_p = if ent.alive == Some(true)
                        && !index.stock_to_replacement.contains_key(&ent.canonical_id)
                    {
                        5
                    } else {
                        4
                    };
                    if is_core_plugin { base_p + 1 } else { base_p }
                }
                EntityKind::Loc => {
                    if index.loc_to_terrain.contains_key(&ent.canonical_id) {
                        6
                    } else if ent.record_type == "LCTN" {
                        if is_core_plugin { 4 } else { 3 }
                    } else {
                        1
                    }
                }
                EntityKind::Fact => if is_core_plugin { 4 } else { 3 },
                EntityKind::Quest | EntityKind::Item => if is_core_plugin { 3 } else { 2 },
                EntityKind::Generic => 0,
            };

            let mut candidate_names: Vec<String> = Vec::new();
            if !ent.name_ru.is_empty() {
                candidate_names.push(ent.name_ru.clone());
                if ent.kind == EntityKind::Npc {
                    let norm_ru = normalize_lookup(&ent.name_ru);
                    let mut it = norm_ru.split_whitespace();
                    if let Some(first) = it.next() {
                        if first.chars().count() >= 6 && first_word_counts.get(first).copied() == Some(1) {
                            candidate_names.push(first.to_string());
                        }
                        if is_rank_prefix(first) {
                            if let Some(second) = it.next() {
                                if it.next().is_none()
                                    && is_core_plugin
                                    && rank_surname_counts
                                        .get(second)
                                        .map(|s| s.len() == 1)
                                        .unwrap_or(false)
                                {
                                    candidate_names.push(second.to_string());
                                }
                            }
                        }
                    }
                }
            }
            if !ent.name_en.is_empty() {
                candidate_names.push(ent.name_en.clone());
            }
            for a in &ent.aliases {
                candidate_names.push(a.clone());
            }

            for base in &candidate_names {
                let norm_base = normalize_lookup(base);
                if norm_base.chars().count() < 4 || stop.contains(norm_base.as_str()) {
                    continue;
                }
                if is_generic_phrase(&norm_base, ent.kind, &stop) {
                    continue;
                }
                for surface in generate_surface_forms(&norm_base, ent.kind) {
                    if surface.chars().count() < 4 || stop.contains(surface.as_str()) {
                        continue;
                    }
                    let hits = pat_map.entry(surface.clone()).or_default();
                    if !hits.iter().any(|h| h.canonical_id == ent.canonical_id) {
                        hits.push(SurfaceHit {
                            canonical_id: ent.canonical_id.clone(),
                            kind: ent.kind,
                            surface,
                            priority,
                        });
                    }
                }
            }
        }

        // Prefer clear top-priority entity when exterior cells/variants overlap
        pat_map.retain(|_, v| {
            v.sort_by(|a, b| {
                b.priority
                    .cmp(&a.priority)
                    .then_with(|| a.canonical_id.cmp(&b.canonical_id))
            });
            if v.len() > 4 {
                let top_p = v[0].priority;
                if v.iter().filter(|h| h.priority == top_p).count() <= 3 {
                    v.retain(|h| h.priority == top_p);
                }
            }
            v.len() <= 6
        });

        let mut keys: Vec<String> = Vec::with_capacity(pat_map.len());
        let mut patterns: Vec<Vec<SurfaceHit>> = Vec::with_capacity(pat_map.len());
        for (k, v) in pat_map {
            keys.push(k);
            patterns.push(v);
        }

        let ac = AhoCorasickBuilder::new()
            .match_kind(MatchKind::LeftmostLongest)
            .build(&keys)
            .unwrap_or_else(|_| AhoCorasick::new(&[] as &[&str]).unwrap());

        Self { ac, patterns }
    }

    /// Scan block text for unlinked unique entities using default Inja masking (v2 compat: skips owner).
    pub fn find_unlinked<'a>(
        &'a self,
        raw_text: &str,
        owner_id: Option<&str>,
        owner_names_norm: &HashSet<String>,
        generic_card: bool,
    ) -> Vec<UnlinkedMention<'a>> {
        let masked = mask_inja_markup(raw_text);
        self.find_unlinked_with_mask_opts(
            raw_text,
            &masked,
            owner_id,
            owner_names_norm,
            generic_card,
            true,
            true,
        )
    }

    /// Strict v3 scan: detects ALL bare entity mentions (including card owner outside `{{ ... }}`,
    /// without exempting `{# ... #}` legacy tags).
    pub fn find_unlinked_v3<'a>(
        &'a self,
        raw_text: &str,
        owner_id: Option<&str>,
        owner_names_norm: &HashSet<String>,
        generic_card: bool,
    ) -> Vec<UnlinkedMention<'a>> {
        let masked = mask_inja_markup(raw_text);
        let skip_owner = generic_card || owner_id.map(|o| o.starts_with("generic:")).unwrap_or(true);
        self.find_unlinked_with_mask_opts(
            raw_text,
            &masked,
            owner_id,
            owner_names_norm,
            generic_card,
            skip_owner,
            false,
        )
    }

    /// Scan block text for unlinked unique entities with an explicit byte mask.
    pub fn find_unlinked_with_mask<'a>(
        &'a self,
        raw_text: &str,
        masked: &[bool],
        owner_id: Option<&str>,
        owner_names_norm: &HashSet<String>,
        generic_card: bool,
    ) -> Vec<UnlinkedMention<'a>> {
        self.find_unlinked_with_mask_opts(
            raw_text,
            masked,
            owner_id,
            owner_names_norm,
            generic_card,
            true,
            true,
        )
    }

    pub fn find_unlinked_with_mask_opts<'a>(
        &'a self,
        raw_text: &str,
        masked: &[bool],
        owner_id: Option<&str>,
        owner_names_norm: &HashSet<String>,
        generic_card: bool,
        skip_owner: bool,
        allow_adjacent_lore_tag: bool,
    ) -> Vec<UnlinkedMention<'a>> {
        let (lower_str, map_to_orig) = normalize_with_byte_map(raw_text);
        let mut results = Vec::new();

        for m in self.ac.find_iter(&lower_str) {
            let ls = m.start();
            let le = m.end();
            let Some(&orig_s) = map_to_orig.get(ls) else {
                continue;
            };
            let orig_e = if le < map_to_orig.len() {
                map_to_orig[le]
            } else {
                raw_text.len()
            };

            if orig_s >= raw_text.len() || orig_e > raw_text.len() || orig_s >= orig_e {
                continue;
            }
            if masked[orig_s..orig_e].iter().any(|&b| b) {
                continue;
            }
            if !is_word_boundary(raw_text, orig_s, orig_e) {
                continue;
            }
            if allow_adjacent_lore_tag && has_adjacent_lore_tag(raw_text, orig_e) {
                continue;
            }

            let hits = &self.patterns[m.pattern().as_usize()];
            let span_orig = &raw_text[orig_s..orig_e];
            let span_norm = normalize_lookup(span_orig);

            if skip_owner {
                if let Some(oid) = owner_id {
                    if hits.iter().any(|h| h.canonical_id == oid) {
                        continue;
                    }
                }
                if owner_names_norm.contains(&span_norm) {
                    continue;
                }
            }

            let primary = &hits[0];
            if generic_card && matches!(primary.kind, EntityKind::Fact) {
                continue;
            }
            if !starts_with_uppercase(span_orig) && !is_multiword_titled(span_orig) {
                continue;
            }

            let line = raw_text[..orig_s].bytes().filter(|&b| b == b'\n').count() + 1;
            results.push(UnlinkedMention {
                span_start: orig_s,
                span_end: orig_e,
                line,
                span_text: span_orig.to_string(),
                hits,
            });
        }
        results
    }
}

#[derive(Debug)]
pub struct UnlinkedMention<'a> {
    pub span_start: usize,
    pub span_end: usize,
    pub line: usize,
    pub span_text: String,
    pub hits: &'a [SurfaceHit],
}

fn is_rank_prefix(w: &str) -> bool {
    matches!(
        w,
        "генерал"
            | "легат"
            | "капитан"
            | "командир"
            | "архимаг"
            | "ярл"
            | "хускарл"
            | "наместник"
            | "брат"
            | "сестра"
            | "жрец"
            | "жрица"
            | "general"
            | "legate"
            | "captain"
            | "commander"
            | "archmage"
            | "arch-mage"
            | "jarl"
            | "brother"
            | "sister"
    )
}

fn should_index_for_unlinked(ent: &crate::types::EntityRecord, index: &WorldIndex) -> bool {
    if ent.editor_id.contains("zzzVoice")
        || ent.editor_id.contains("_zzz")
        || ent.editor_id.starts_with("AudioTemplate")
    {
        return false;
    }
    match ent.kind {
        EntityKind::Generic => false,
        EntityKind::Npc => ent.is_unique && (!ent.name_ru.is_empty() || !ent.name_en.is_empty()),
        EntityKind::Virtual => {
            !matches!(
                ent.canonical_id.as_str(),
                "virtual:Player" | "virtual:Player Thoughts" | "virtual:Narrator" | "virtual:Game Master" | "virtual:System"
            )
        }
        EntityKind::Loc => {
            // Prioritize SkyLive smart_terrains + Skyrim LCTN/WRLD, avoiding duplicate exterior CELL spam
            ent.is_unique
                && (index.loc_to_terrain.contains_key(&ent.canonical_id)
                    || ent.record_type == "LCTN"
                    || ent.record_type == "WRLD"
                    || (ent.record_type == "CELL"
                        && (ent.name_ru.contains(' ')
                            || (ent.name_ru.is_empty() && ent.name_en.contains(' ')))))
        }
        EntityKind::Fact => {
            // Focus on named SkyLive holds/guilds/factions to avoid noisy vanilla sub-factions
            ent.faction_id.is_some()
                || ent.canonical_id.starts_with("fact:skylive:")
                || ent.editor_id.contains("Hold")
                || ent.editor_id.contains("Guild")
                || ent.editor_id.contains("Companions")
                || ent.editor_id.contains("DarkBrotherhood")
                || ent.editor_id.contains("CollegeWinterhold")
                || ent.editor_id.contains("Stormcloaks")
                || ent.editor_id.contains("Imperial")
        }
        EntityKind::DynQuest | EntityKind::DynItem => true,
        EntityKind::Quest | EntityKind::Item => false,
    }
}

fn build_stoplist() -> HashSet<&'static str> {
    [
        // Provinces / continents / planes
        "скайрим", "тамриэль", "тамриэля", "тамриэле", "нирн", "нирна", "обливион", "обливиона",
        "сиродил", "сиродила", "сиродиле", "морровинд", "морровинда", "морровинде",
        "хаммерфелл", "хай рок", "валенвуд", "эльсвейр", "саммерсет", "акавир", "совнгард",
        "skyrim", "tamriel", "nirn", "oblivion", "cyrodiil", "morrowind", "hammerfell",
        "high rock", "valenwood", "elsweyr", "summerset", "akavir", "sovngarde", "solstheim",
        "солстхейм", "солстхейма", "солстхейме",
        // Generic roles & words
        "житель", "жители", "вольные жители скайрима", "гражданин", "стражник", "стража",
        "разбойник", "разбойники", "бандит", "бандиты", "торговец", "кузнец", "трактирщик",
        "приключенец", "наемник", "охотник", "маг", "жрец", "изгой", "изгои", "дракон", "драконы",
        "вампир", "вампиры", "оборотень", "волк", "медведь", "лошадь", "собака", "скелет", "драугр",
        "ярл", "управитель", "стюард", "хускарл", "игрок", "система", "рассказчик",
        "неизвестный", "неизвестная", "тест", "dummy", "player", "narrator", "guard", "bandit",
        "citizen", "citizens", "merchant", "blacksmith", "innkeeper", "adventurer", "mercenary",
        "mage", "priest", "dragon", "vampire", "wolf", "bear", "horse", "skeleton", "draugr",
        "jarl", "steward", "housecarl", "forsworn", "afflicted", "cultist", "necromancer",
        // Races & common fantasy/title nouns that overlap with 3dnpc/mod actors
        "breton", "nord", "imperial", "redguard", "altmer", "bosmer", "dunmer", "orsimer", "orc",
        "khajiit", "argonian", "норд", "нордка", "бретон", "бретонец", "бретонка", "имперец", "имперка",
        "редгард", "редгардка", "альтмер", "альтмерка", "босмер", "данмер", "орк", "каджит", "аргонианин",
        "princess", "prince", "king", "queen", "lord", "lady", "knight", "soldier", "priestess",
        "hunting", "honor", "mercy", "daughter", "son", "father", "mother", "brother", "sister",
        "children", "child", "stranger", "traveler", "traveller", "hunter", "guardian", "follower",
        "leader", "master", "champion", "wanderer", "scholar", "beggar", "thief", "assassin",
        "warlock", "wizard", "witch", "outlaw", "sellsword", "companion", "охота", "честь",
        "the hunt", "the fallen", "transformation", "lady luck",
        // Generic places / items
        "лагерь", "пещера", "шахта", "ферма", "дом", "таверна", "храм", "башня", "форт", "руины",
        "порт", "пристань", "застава", "перевал", "город", "деревня", "владение", "дворец", "крепость",
        "camp", "cave", "mine", "farm", "house", "inn", "temple", "tower", "fort", "ruins", "hold",
        "городская стража", "враги", "союзники", "друзья", "семья", "призрак",
        "хлеб", "золото", "меч", "щит", "броня", "зелье", "ключ", "свиток", "книга", "письмо", "дневник",
        "bread", "gold", "sword", "shield", "armor", "potion", "key", "scroll", "book", "letter", "journal",
        "тень", "тьма", "огонь", "лед", "снег", "ветер", "луна", "солнце", "звезда", "голос",
    ]
    .into_iter()
    .collect()
}

fn is_generic_phrase(norm: &str, kind: EntityKind, stop: &HashSet<&'static str>) -> bool {
    if stop.contains(norm) {
        return true;
    }
    let words: Vec<&str> = norm.split_whitespace().collect();
    if words.len() == 1 {
        let w = words[0];
        if w.starts_with("bandit") || w.starts_with("enc") || w.starts_with("lvl") {
            return true;
        }
        // Single common Russian adjectives/nouns without surname when NPC can match lots of stuff
        if kind == EntityKind::Npc && w.chars().count() < 5 {
            return true;
        }
    }
    // Generic mob titles like "Бандит", "Воин драконьего культа"
    if kind == EntityKind::Npc && words.iter().any(|w| matches!(*w, "bandit" | "marauder" | "plunderer" | "reaver" | "бандит" | "мародер" | "разбойник" | "воин" | "лучник" | "маг" | "новобранец" | "стражник" | "некромант" | "вампир" | "драугр" | "волк")) && words.len() <= 2 {
        return true;
    }
    false
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum GramCase {
    Nom,
    Gen,
    Dat,
    Acc,
    Ins,
    Pre,
    Poss,
}

impl GramCase {
    pub fn parse_case(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "nom" => Some(Self::Nom),
            "gen" => Some(Self::Gen),
            "dat" => Some(Self::Dat),
            "acc" => Some(Self::Acc),
            "ins" => Some(Self::Ins),
            "pre" => Some(Self::Pre),
            "poss" => Some(Self::Poss),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Nom => "nom",
            Self::Gen => "gen",
            Self::Dat => "dat",
            Self::Acc => "acc",
            Self::Ins => "ins",
            Self::Pre => "pre",
            Self::Poss => "poss",
        }
    }
}

pub fn role_label_ru(role: &str) -> &'static str {
    match role.trim() {
        "jarl_ruler" => "правитель владения",
        "steward" => "управитель",
        "court_mage" => "придворный маг",
        "guard" => "стражник",
        "guard_captain" => "капитан стражи",
        "merchant" => "торговец",
        "blacksmith" => "кузнец",
        "innkeeper" => "трактирщик",
        "bard" => "бард",
        "priest" => "жрец",
        "farmer" => "фермер",
        "miner" => "шахтёр",
        "carriage_driver" => "извозчик",
        "adventurer" => "авантюрист",
        "mercenary" => "наёмник",
        "citizen" => "горожанин",
        "child" => "ребёнок",
        "bandit" => "бандит",
        "virtual_entity" => "божество или дух",
        _ => "житель",
    }
}

pub fn inflect_entity_name(
    ent: &EntityRecord,
    lang: &str,
    first_only: bool,
    case: GramCase,
) -> String {
    if lang.eq_ignore_ascii_case("en") {
        let base_en = if !ent.name_en.is_empty() {
            ent.name_en.as_str()
        } else {
            ent.display_name()
        };
        let picked = if first_only {
            base_en.split_whitespace().next().unwrap_or(base_en)
        } else {
            base_en
        };
        if case == GramCase::Poss {
            if picked.ends_with('s') || picked.ends_with('S') {
                return format!("{picked}'");
            }
            return format!("{picked}'s");
        }
        return picked.to_string();
    }

    let base_ru = ent.display_name();
    if case == GramCase::Nom && !first_only {
        return base_ru.to_string();
    }
    if first_only {
        let first = base_ru.split_whitespace().next().unwrap_or(base_ru);
        return inflect_ru_phrase(first, ent.kind, ent.gender.as_deref(), case);
    }
    inflect_ru_phrase(base_ru, ent.kind, ent.gender.as_deref(), case)
}

pub fn detect_case_and_part(surface: &str, ent: &EntityRecord, lang: &str) -> (GramCase, bool) {
    let norm_surface = normalize_lookup(surface);
    if norm_surface.is_empty() {
        return (GramCase::Nom, false);
    }

    let is_en = lang.eq_ignore_ascii_case("en");
    let cases = if is_en {
        vec![GramCase::Nom, GramCase::Poss]
    } else {
        vec![
            GramCase::Nom,
            GramCase::Gen,
            GramCase::Dat,
            GramCase::Acc,
            GramCase::Ins,
            GramCase::Pre,
        ]
    };

    for first_only in [false, true] {
        for &c in &cases {
            let cand = normalize_lookup(&inflect_entity_name(ent, lang, first_only, c));
            if cand == norm_surface {
                return (c, first_only);
            }
        }
    }

    // Fallback: check against base first word and full name word counts
    let base = if is_en && !ent.name_en.is_empty() {
        ent.name_en.as_str()
    } else {
        ent.display_name()
    };
    let base_words: Vec<&str> = base.split_whitespace().collect();
    let surf_words: Vec<&str> = surface.split_whitespace().collect();
    let guessed_first_only = if base_words.len() >= 2 && surf_words.len() == 1 {
        let bw0: String = normalize_lookup(base_words[0]).chars().take(3).collect();
        let sw0: String = normalize_lookup(surf_words[0]).chars().take(3).collect();
        !bw0.is_empty() && bw0 == sw0
    } else {
        false
    };

    if !is_en {
        if let Some(last) = surf_words.last() {
            let llow = last.to_lowercase();
            if llow.ends_with("ом") || llow.ends_with("ем") || llow.ends_with("ым") || llow.ends_with("им") || llow.ends_with("ой") || llow.ends_with("ей") || llow.ends_with("ью") {
                return (GramCase::Ins, guessed_first_only);
            }
            if llow.ends_with("ую") || llow.ends_with("юю") {
                return (GramCase::Acc, guessed_first_only);
            }
            if llow.ends_with("е") || llow.ends_with("и") {
                return (GramCase::Pre, guessed_first_only);
            }
            if llow.ends_with("у") || llow.ends_with("ю") || llow.ends_with("ому") || llow.ends_with("ему") {
                return (GramCase::Dat, guessed_first_only);
            }
            if llow.ends_with("ого") || llow.ends_with("его") || llow.ends_with("а") || llow.ends_with("я") || llow.ends_with("ы") {
                return (GramCase::Gen, guessed_first_only);
            }
        }
    } else if norm_surface.ends_with("'s") || norm_surface.ends_with('\'') {
        return (GramCase::Poss, guessed_first_only);
    }

    (GramCase::Nom, guessed_first_only)
}

fn inflect_ru_phrase(phrase: &str, kind: EntityKind, gender: Option<&str>, case: GramCase) -> String {
    if case == GramCase::Nom || !has_cyrillic_word(phrase) {
        return phrase.to_string();
    }

    if let Some(curated) = curated_inflect_phrase_ru(phrase, case) {
        return curated;
    }

    // Handle parentheticals like "Владение Хаафингар (Солитьюд)" by inflecting the outer prefix only
    if let Some(paren_idx) = phrase.find(" (") {
        let head = inflect_ru_phrase(&phrase[..paren_idx], kind, gender, case);
        return format!("{head}{}", &phrase[paren_idx..]);
    }

    // Preserve quotes if wrapped cleanly
    if phrase.starts_with('«') && phrase.ends_with('»') && phrase.chars().count() >= 3 {
        let inner: String = phrase.chars().skip(1).take(phrase.chars().count() - 2).collect();
        let inf = inflect_ru_phrase(&inner, kind, gender, case);
        return format!("«{inf}»");
    }

    let words: Vec<&str> = phrase.split_whitespace().collect();
    if words.is_empty() {
        return phrase.to_string();
    }
    let animate = matches!(kind, EntityKind::Npc | EntityKind::Virtual);

    if words.len() == 1 {
        return inflect_single_ru_word_cased(words[0], animate, gender, case, true);
    }

    // Female NPCs: consonant first names stay indeclinable; non-`-ая`/`-яя` epithets (e.g. "Мавен Чёрный Вереск", "Халльдис Ясеневый Лук") stay unchanged
    if animate && gender == Some("F") {
        let w0_inf = inflect_single_ru_word_cased(words[0], true, Some("F"), case, true);
        let mut out = vec![w0_inf];
        for w in &words[1..] {
            let low = w.to_lowercase();
            if low.ends_with("ая") || low.ends_with("яя") || low.ends_with("а") || low.ends_with("я") {
                out.push(inflect_single_ru_word_cased(w, true, Some("F"), case, false));
            } else {
                out.push((*w).to_string());
            }
        }
        return out.join(" ");
    }

    // Multi-word locations/factions/NPCs: detect whether words form adj+noun or noun+genitive-modifier
    let w0_low = words[0].to_lowercase();
    let w0_is_adj = is_ru_adj(&w0_low);
    let mut out = Vec::with_capacity(words.len());

    if w0_is_adj {
        let fem_adj = w0_low.ends_with("ая") || w0_low.ends_with("яя");
        let neut_adj = w0_low.ends_with("ое") || w0_low.ends_with("ее");
        let target_gender = if fem_adj {
            Some("F")
        } else if neut_adj {
            Some("N")
        } else {
            gender
        };
        for (i, w) in words.iter().enumerate() {
            if matches!(w.to_lowercase().as_str(), "из" | "от" | "у" | "при" | "в" | "на" | "к" | "под" | "над" | "и") {
                out.push((*w).to_string());
                for rest in &words[i + 1..] {
                    out.push((*rest).to_string());
                }
                break;
            }
            out.push(inflect_single_ru_word_cased(w, animate, target_gender, case, i == 0));
        }
        return out.join(" ");
    }

    // First word is a noun (e.g. "Камень Шора", "Деревня Скаалов", or NPC "Балгруф Старший" / "Торвальд Железнорукий")
    if animate {
        for (i, w) in words.iter().enumerate() {
            out.push(inflect_single_ru_word_cased(w, true, gender, case, i == 0));
        }
    } else {
        out.push(inflect_single_ru_word_cased(words[0], false, gender, case, true));
        for w in &words[1..] {
            out.push((*w).to_string());
        }
    }
    out.join(" ")
}

fn is_ru_adj(lower: &str) -> bool {
    lower.ends_with("ый")
        || lower.ends_with("ой")
        || lower.ends_with("ий") && !lower.ends_with("ний") && !is_latinized_masculine_iy(lower)
        || lower.ends_with("ая")
        || lower.ends_with("яя")
        || lower.ends_with("ое")
        || lower.ends_with("ее")
        || lower.ends_with("ний") && lower.chars().count() > 5
}

fn is_latinized_masculine_iy(lower: &str) -> bool {
    matches!(
        lower,
        "виний" | "максимий" | "пелагий" | "туллий" | "люций" | "кассий" | "юлий" | "валерий" | "арелий" | "сергий" | "корнелий"
    )
}

fn curated_inflect_phrase_ru(phrase: &str, case: GramCase) -> Option<String> {
    let key = phrase.to_lowercase().replace('ё', "е");
    let use_yo = phrase.contains('ё') || phrase.contains('Ё');
    let forms: Option<[&str; 6]> = match key.as_str() {
        "синий дворец" => Some(["Синий дворец", "Синего дворца", "Синему дворцу", "Синий дворец", "Синим дворцом", "Синем дворце"]),
        "драконий предел" => Some(["Драконий Предел", "Драконьего Предела", "Драконьему Пределу", "Драконий Предел", "Драконьим Пределом", "Драконьем Пределе"]),
        "смеющаяся крыса" => Some(["Смеющаяся крыса", "Смеющейся крысы", "Смеющейся крысе", "Смеющуюся крысу", "Смеющейся крысой", "Смеющейся крысе"]),
        "пьяный охотник" => Some(["Пьяный охотник", "Пьяного охотника", "Пьяному охотнику", "Пьяного охотника", "Пьяным охотником", "Пьяном охотнике"]),
        "холодная борозда" => Some(["Холодная Борозда", "Холодной Борозды", "Холодной Борозде", "Холодную Борозду", "Холодной Бороздой", "Холодной Борозде"]),
        "ферма холодная борозда" => Some(["Ферма Холодная Борозда", "Фермы Холодная Борозда", "Ферме Холодная Борозда", "Ферму Холодная Борозда", "Фермой Холодная Борозда", "Ферме Холодная Борозда"]),
        "воронья скала" => Some(["Воронья Скала", "Вороньей Скалы", "Вороньей Скале", "Воронью Скалу", "Вороньей Скалой", "Вороньей Скале"]),
        "камень шора" => Some(["Камень Шора", "Камня Шора", "Камню Шора", "Камень Шора", "Камнем Шора", "Камне Шора"]),
        "каменные холмы" => Some(["Каменные холмы", "Каменных холмов", "Каменным холмам", "Каменные холмы", "Каменными холмами", "Каменных холмах"]),
        "коллегия винтерхолда" => Some(["Коллегия Винтерхолда", "Коллегии Винтерхолда", "Коллегии Винтерхолда", "Коллегию Винтерхолда", "Коллегией Винтерхолда", "Коллегии Винтерхолда"]),
        "соратники" => Some(["Соратники", "Соратников", "Соратникам", "Соратников", "Соратниками", "Соратниках"]),
        "темное братство" => Some(if use_yo {
            ["Тёмное Братство", "Тёмного Братства", "Тёмному Братству", "Тёмное Братство", "Тёмным Братством", "Тёмном Братстве"]
        } else {
            ["Темное Братство", "Темного Братства", "Темному Братству", "Темное Братство", "Темным Братством", "Темном Братстве"]
        }),
        "гильдия воров" => Some(["Гильдия Воров", "Гильдии Воров", "Гильдии Воров", "Гильдию Воров", "Гильдией Воров", "Гильдии Воров"]),
        "белый берег" => Some(["Белый Берег", "Белого Берега", "Белому Берегу", "Белый Берег", "Белым Берегом", "Белом Берегу"]),
        "белый зал" => Some(["Белый зал", "Белого зала", "Белому залу", "Белый зал", "Белым залом", "Белом зале"]),
        "подкаменная крепость" => Some(["Подкаменная крепость", "Подкаменной крепости", "Подкаменной крепости", "Подкаменную крепость", "Подкаменной крепостью", "Подкаменной крепости"]),
        "крепость миствейл" => Some(["Крепость Миствейл", "Крепости Миствейл", "Крепости Миствейл", "Крепость Миствейл", "Крепостью Миствейл", "Крепости Миствейл"]),
        "длинный дом ярла" => Some(["Длинный дом ярла", "Длинного дома ярла", "Длинному дому ярла", "Длинный дом ярла", "Длинным домом ярла", "Длинном доме ярла"]),
        "зал высокой луны" => Some(["Зал Высокой Луны", "Зала Высокой Луны", "Залу Высокой Луны", "Зал Высокой Луны", "Залом Высокой Луны", "Зале Высокой Луны"]),
        "балгруф старший" => Some(["Балгруф Старший", "Балгруфа Старшего", "Балгруфу Старшему", "Балгруфа Старшего", "Балгруфом Старшим", "Балгруфе Старшем"]),
        "фолк огнебород" => Some(["Фолк Огнебород", "Фолка Огнеборода", "Фолку Огнебороду", "Фолка Огнеборода", "Фолком Огнебородом", "Фолке Огнебороде"]),
        "ингвар белый порог" => Some(["Ингвар Белый Порог", "Ингвара Белого Порога", "Ингвару Белому Порогу", "Ингвара Белого Порога", "Ингваром Белым Порогом", "Ингваре Белом Пороге"]),
        "кнуд сосновый бор" => Some(["Кнуд Сосновый Бор", "Кнуда Соснового Бора", "Кнуду Сосновому Бору", "Кнуда Соснового Бора", "Кнудом Сосновым Бором", "Кнуде Сосновом Боре"]),
        "скульвар черная рукоять" => Some(if use_yo {
            ["Скульвар Чёрная Рукоять", "Скульвара Чёрной Рукояти", "Скульвару Чёрной Рукояти", "Скульвара Чёрную Рукоять", "Скульваром Чёрной Рукоятью", "Скульваре Чёрной Рукояти"]
        } else {
            ["Скульвар Черная Рукоять", "Скульвара Черной Рукояти", "Скульвару Черной Рукояти", "Скульвара Черную Рукоять", "Скульваром Черной Рукоятью", "Скульваре Черной Рукояти"]
        }),
        "ночные ворота" => Some(["Ночные ворота", "Ночных ворот", "Ночным воротам", "Ночные ворота", "Ночными воротами", "Ночных воротах"]),
        "серая грива" => Some(["Серая Грива", "Серой Гривы", "Серой Гриве", "Серую Гриву", "Серой Гривой", "Серой Гриве"]),
        "черный вереск" => Some(if use_yo {
            ["Чёрный Вереск", "Чёрный Вереск", "Чёрный Вереск", "Чёрный Вереск", "Чёрный Вереск", "Чёрный Вереск"]
        } else {
            ["Черный Вереск", "Черный Вереск", "Черный Вереск", "Черный Вереск", "Черный Вереск", "Черный Вереск"]
        }),
        _ => None,
    };
    forms.map(|arr| {
        let idx = match case {
            GramCase::Nom | GramCase::Poss => 0,
            GramCase::Gen => 1,
            GramCase::Dat => 2,
            GramCase::Acc => 3,
            GramCase::Ins => 4,
            GramCase::Pre => 5,
        };
        arr[idx].to_string()
    })
}

fn inflect_single_ru_word_cased(
    w: &str,
    animate: bool,
    gender: Option<&str>,
    case: GramCase,
    is_first_word: bool,
) -> String {
    if case == GramCase::Nom || case == GramCase::Poss || !has_cyrillic_word(w) {
        return w.to_string();
    }
    if w.starts_with('-') || w.ends_with('-') {
        return w.to_string();
    }
    let chars: Vec<char> = w.chars().collect();
    let len = chars.len();
    if len < 3 {
        return w.to_string();
    }

    let low = w.to_lowercase();
    let last = chars[len - 1];
    // Indeclinable vowels -о, -е, -и, -у, -ю (except neuter adjectives `-ое`/`-ее` and neuter `-ие` handled below)
    if matches!(last, 'о' | 'и' | 'у' | 'ю' | 'э') {
        return w.to_string();
    }

    // Female consonant/soft-sign first names do not decline in Russian ("Мавен", "Халльдис", "Астрид", "Элисиф", "Лилит")
    if animate && gender == Some("F") && is_first_word && last != 'а' && last != 'я' {
        return w.to_string();
    }

    let suffix2: String = chars[len - 2..].iter().collect::<String>().to_lowercase();
    let stem2: String = chars[..len - 2].iter().collect();
    let stem1: String = chars[..len - 1].iter().collect();

    if low == "владение" {
        return match case {
            GramCase::Nom | GramCase::Poss => w.to_string(),
            GramCase::Gen => format!("{stem1}я"),
            GramCase::Dat => format!("{stem1}ю"),
            GramCase::Acc => w.to_string(),
            GramCase::Ins => format!("{stem1}ем"),
            GramCase::Pre => format!("{stem1}и"),
        };
    }

    match suffix2.as_str() {
        "ая" => {
            return match case {
                GramCase::Acc => format!("{stem2}ую"),
                GramCase::Gen | GramCase::Dat | GramCase::Ins | GramCase::Pre => format!("{stem2}ой"),
                _ => w.to_string(),
            };
        }
        "яя" => {
            return match case {
                GramCase::Acc => format!("{stem2}юю"),
                GramCase::Gen | GramCase::Dat | GramCase::Ins | GramCase::Pre => format!("{stem2}ей"),
                _ => w.to_string(),
            };
        }
        "ое" | "ее" => {
            let soft = suffix2 == "ее";
            return match case {
                GramCase::Gen => format!("{stem2}{}", if soft { "его" } else { "ого" }),
                GramCase::Dat => format!("{stem2}{}", if soft { "ему" } else { "ому" }),
                GramCase::Acc => w.to_string(),
                GramCase::Ins => format!("{stem2}{}", if soft { "им" } else { "ым" }),
                GramCase::Pre => format!("{stem2}{}", if soft { "ем" } else { "ом" }),
                _ => w.to_string(),
            };
        }
        "ый" | "ой" => {
            return match case {
                GramCase::Gen => format!("{stem2}ого"),
                GramCase::Dat => format!("{stem2}ому"),
                GramCase::Acc => if animate { format!("{stem2}ого") } else { w.to_string() },
                GramCase::Ins => format!("{stem2}ым"),
                GramCase::Pre => format!("{stem2}ом"),
                _ => w.to_string(),
            };
        }
        "ий" => {
            if is_latinized_masculine_iy(&low) || (is_first_word && animate) {
                // Masculine -ий nouns like Виний / Люций / Максимий
                return match case {
                    GramCase::Gen => format!("{stem1}я"),
                    GramCase::Dat => format!("{stem1}ю"),
                    GramCase::Acc => format!("{stem1}я"),
                    GramCase::Ins => format!("{stem1}ем"),
                    GramCase::Pre => format!("{stem1}и"),
                    _ => w.to_string(),
                };
            }
            return match case {
                GramCase::Gen => format!("{stem2}его"),
                GramCase::Dat => format!("{stem2}ему"),
                GramCase::Acc => if animate { format!("{stem2}его") } else { w.to_string() },
                GramCase::Ins => format!("{stem2}им"),
                GramCase::Pre => format!("{stem2}ем"),
                _ => w.to_string(),
            };
        }
        _ => {}
    }

    match last {
        'е' => w.to_string(),
        'а' => {
            let prev = chars[len - 2].to_lowercase().next().unwrap_or(' ');
            let sibilant_or_velar = matches!(prev, 'г' | 'к' | 'х' | 'ж' | 'ш' | 'ч' | 'щ');
            let sibilant_or_ts = matches!(prev, 'ж' | 'ш' | 'ч' | 'щ' | 'ц');
            match case {
                GramCase::Gen => format!("{stem1}{}", if sibilant_or_velar { "и" } else { "ы" }),
                GramCase::Dat | GramCase::Pre => format!("{stem1}е"),
                GramCase::Acc => format!("{stem1}у"),
                GramCase::Ins => format!("{stem1}{}", if sibilant_or_ts { "ей" } else { "ой" }),
                _ => w.to_string(),
            }
        }
        'я' => {
            let is_iya = suffix2 == "ия";
            match case {
                GramCase::Gen => format!("{stem1}и"),
                GramCase::Dat | GramCase::Pre => format!("{stem1}{}", if is_iya { "и" } else { "е" }),
                GramCase::Acc => format!("{stem1}ю"),
                GramCase::Ins => format!("{stem1}ей"),
                _ => w.to_string(),
            }
        }
        'й' => match case {
            GramCase::Gen => format!("{stem1}я"),
            GramCase::Dat => format!("{stem1}ю"),
            GramCase::Acc => if animate { format!("{stem1}я") } else { w.to_string() },
            GramCase::Ins => format!("{stem1}ем"),
            GramCase::Pre => format!("{stem1}е"),
            _ => w.to_string(),
        },
        'ь' => {
            if gender == Some("F") || low.ends_with("ость") || low.ends_with("сть") {
                match case {
                    GramCase::Gen | GramCase::Dat | GramCase::Pre => format!("{stem1}и"),
                    GramCase::Acc => w.to_string(),
                    GramCase::Ins => format!("{w}ю"),
                    _ => w.to_string(),
                }
            } else {
                match case {
                    GramCase::Gen => format!("{stem1}я"),
                    GramCase::Dat => format!("{stem1}ю"),
                    GramCase::Acc => if animate { format!("{stem1}я") } else { w.to_string() },
                    GramCase::Ins => format!("{stem1}ем"),
                    GramCase::Pre => format!("{stem1}е"),
                    _ => w.to_string(),
                }
            }
        }
        c if "бвгджзклмнпрстфхцчшщ".contains(c) => {
            let sibilant_or_ts = matches!(c, 'ж' | 'ш' | 'ч' | 'щ' | 'ц');
            match case {
                GramCase::Gen => format!("{w}а"),
                GramCase::Dat => format!("{w}у"),
                GramCase::Acc => if animate { format!("{w}а") } else { w.to_string() },
                GramCase::Ins => format!("{w}{}", if sibilant_or_ts { "ем" } else { "ом" }),
                GramCase::Pre => format!("{w}е"),
                _ => w.to_string(),
            }
        }
        _ => w.to_string(),
    }
}

pub fn generate_surface_forms(norm_name: &str, kind: EntityKind) -> Vec<String> {
    let mut forms = HashSet::new();
    forms.insert(norm_name.to_string());

    let words: Vec<&str> = norm_name.split_whitespace().collect();
    if !words.is_empty() && words.iter().all(|w| has_cyrillic_word(w)) {
        for c in [
            GramCase::Gen,
            GramCase::Dat,
            GramCase::Acc,
            GramCase::Ins,
            GramCase::Pre,
        ] {
            let inf = normalize_lookup(&inflect_ru_phrase(norm_name, kind, None, c));
            if !inf.is_empty() {
                forms.insert(inf);
            }
        }
        // Inflect each word cleanly and take Cartesian product capped to avoid explosion
        let word_forms: Vec<Vec<String>> = words
            .iter()
            .enumerate()
            .map(|(i, w)| {
                let mut v = inflect_ru_word(w);
                if i == 0 && words.len() > 2 && kind == EntityKind::Loc {
                    // Only inflect key noun words smoothly
                    v.truncate(5);
                }
                v
            })
            .collect();

        if word_forms.len() == 1 {
            for f in &word_forms[0] {
                forms.insert(f.clone());
            }
        } else if word_forms.len() == 2 {
            // Pairwise alignment (adjective+noun agree in case; or nom+gen stays invariant on word 2!)
            for w1 in &word_forms[0] {
                for w2 in &word_forms[1] {
                    forms.insert(format!("{w1} {w2}"));
                }
            }
        } else if word_forms.len() == 3 {
            // e.g. "Владение Хаафингар (Солитьюд)" or "Эгиль Тихий Фьорд": inflect index 0 individually + whole tuple
            for w0 in &word_forms[0] {
                forms.insert(format!("{} {} {}", w0, words[1], words[2]));
            }
            for w1 in &word_forms[1] {
                for w2 in &word_forms[2] {
                    forms.insert(format!("{} {w1} {w2}", words[0]));
                    if let Some(w0_1) = word_forms[0].get(1) {
                        forms.insert(format!("{w0_1} {w1} {w2}"));
                    }
                }
            }
        }
    } else if words.len() == 1 && !has_cyrillic_word(norm_name) {
        // English possessive
        forms.insert(format!("{norm_name}'s"));
    }

    forms.into_iter().collect()
}

fn has_cyrillic_word(w: &str) -> bool {
    w.chars().any(|c| ('\u{0400}'..='\u{04FF}').contains(&c))
}

pub fn inflect_ru_word(w: &str) -> Vec<String> {
    let mut res = vec![w.to_string()];
    let chars: Vec<char> = w.chars().collect();
    let len = chars.len();
    if len < 4 {
        return res;
    }

    let suffix2: String = chars[len - 2..].iter().collect();
    let stem2: String = chars[..len - 2].iter().collect();
    let last = chars[len - 1];
    let stem1: String = chars[..len - 1].iter().collect();

    match suffix2.as_str() {
        "ый" | "ой" => {
            for end in ["ого", "ому", "ым", "ом"] {
                res.push(format!("{stem2}{end}"));
            }
        }
        "ий" => {
            for end in ["ого", "его", "ому", "ему", "им", "ем", "ым", "ия", "ию", "ием", "ии"] {
                res.push(format!("{stem2}{end}"));
            }
        }
        "ая" => {
            for end in ["ой", "ую", "ою"] {
                res.push(format!("{stem2}{end}"));
            }
        }
        "яя" => {
            for end in ["ей", "юю", "ею"] {
                res.push(format!("{stem2}{end}"));
            }
        }
        "ое" | "ее" => {
            for end in ["ого", "его", "ому", "ему", "ым", "им", "ом", "ем"] {
                res.push(format!("{stem2}{end}"));
            }
        }
        "ые" | "ие" => {
            for end in ["ых", "их", "ым", "им", "ыми", "ими", "ия", "ию", "ием", "ии"] {
                res.push(format!("{stem2}{end}"));
            }
        }
        _ => match last {
            'ы' => {
                for end in ["ов", "ам", "ами", "ах"] {
                    res.push(format!("{stem1}{end}"));
                }
            }
            'а' => {
                for end in ["ы", "и", "е", "у", "ой", "ою", "ей"] {
                    res.push(format!("{stem1}{end}"));
                }
            }
            'я' => {
                for end in ["и", "е", "ю", "ей", "ею"] {
                    res.push(format!("{stem1}{end}"));
                }
            }
            'й' => {
                for end in ["я", "ю", "ем", "е", "и"] {
                    res.push(format!("{stem1}{end}"));
                }
            }
            'ь' => {
                for end in ["я", "ю", "ем", "е", "и", "ью"] {
                    res.push(format!("{stem1}{end}"));
                }
            }
            c if "бвгджзклмнпрстфхцчшщ".contains(c) => {
                for end in ["а", "у", "ом", "е", "ы", "и"] {
                    res.push(format!("{w}{end}"));
                }
            }
            _ => {}
        },
    }
    res
}

fn normalize_with_byte_map(s: &str) -> (String, Vec<usize>) {
    let mut out = String::with_capacity(s.len());
    let mut map = Vec::with_capacity(s.len());
    for (idx, ch) in s.char_indices() {
        let lower_iter = ch.to_lowercase();
        for mut lc in lower_iter {
            if lc == 'ё' {
                lc = 'е';
            }
            let mut buf = [0u8; 4];
            let enc = lc.encode_utf8(&mut buf);
            for _ in 0..enc.len() {
                map.push(idx);
            }
            out.push_str(enc);
        }
    }
    (out, map)
}

pub fn mask_inja_markup(text: &str) -> Vec<bool> {
    let mut mask = vec![false; text.len()];
    for (open, close) in [("{#", "#}"), ("{%", "%}"), ("{{", "}}")] {
        let mut pos = 0usize;
        while let Some(rel) = text[pos..].find(open) {
            let s = pos + rel;
            let e = text[s + 2..]
                .find(close)
                .map(|r| s + 2 + r + 2)
                .unwrap_or(text.len());
            for b in &mut mask[s..e] {
                *b = true;
            }
            pos = e;
        }
    }
    mask
}

fn is_word_boundary(text: &str, start: usize, end: usize) -> bool {
    let prev_ok = text[..start]
        .chars()
        .next_back()
        .map(|c| !c.is_alphanumeric() && c != '_')
        .unwrap_or(true);
    let next_ok = text[end..]
        .chars()
        .next()
        .map(|c| !c.is_alphanumeric() && c != '_')
        .unwrap_or(true);
    prev_ok && next_ok
}

fn has_adjacent_lore_tag(text: &str, span_end: usize) -> bool {
    let tail = &text[span_end..];
    // Allow close quote/paren/space then `{#` on same sentence
    let mut skipped = 0usize;
    for (i, ch) in tail.char_indices() {
        if tail[i..].starts_with("{#") {
            // Confirm it closes and looks like an entity tag
            if let Some(end_c) = tail[i + 2..].find("#}") {
                let inner = tail[i + 2..i + 2 + end_c].trim();
                if inner.contains(':') {
                    return true;
                }
            }
            return false;
        }
        if !matches!(ch, ' ' | '\t' | '»' | '"' | '\'' | ')' | ',' | ':') || skipped > 18 {
            return false;
        }
        skipped += 1;
    }
    false
}

fn starts_with_uppercase(s: &str) -> bool {
    s.chars().next().map(|c| c.is_uppercase()).unwrap_or(false)
}

fn is_multiword_titled(s: &str) -> bool {
    s.split_whitespace()
        .skip(1)
        .any(|w| w.chars().next().map(|c| c.is_uppercase()).unwrap_or(false))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::world_index::WorldIndex;
    use std::path::Path;

    #[test]
    fn inflects_russian_and_ignores_stoplist_and_tagged_mentions() {
        let forms = inflect_ru_word("Вайтран");
        assert!(forms.contains(&"вайтране".to_string()) || inflect_ru_word("вайтран").contains(&"вайтране".to_string()));
        let inf = inflect_ru_word("вайтран");
        assert!(inf.contains(&"вайтрана".to_string()));
        assert!(inf.contains(&"вайтране".to_string()));

        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&data_dir, false).unwrap();
        let scanner = MorphologyScanner::build(&idx);

        let text = "Он путешествовал по Скайриму, заглянул в Вайтране {# loc:skyrim.esm:0x018A56 #}, но забыл отметить Рифтен, а Балгруфа встретил лично.";
        let hits = scanner.find_unlinked(text, None, &HashSet::new(), false);
        let spans: Vec<&str> = hits.iter().map(|h| h.span_text.as_str()).collect();
        assert!(!spans.iter().any(|s| s.to_lowercase().contains("скайрим")), "province should not be flagged: {:?}", spans);
        assert!(!spans.iter().any(|s| s.to_lowercase().contains("вайтран")), "tagged loc should not be flagged: {:?}", spans);
        assert!(spans.iter().any(|s| s.to_lowercase().contains("рифтен")), "untagged Riften should be flagged: {:?}", spans);
        assert!(spans.iter().any(|s| s.to_lowercase().contains("балгруф")), "untagged Balgruuf declension should be flagged: {:?}", spans);
    }

    #[test]
    fn inflects_and_detects_cases_across_genders_and_cities() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&data_dir, false).unwrap();

        let whiterun = idx.entities.get("loc:skyrim.esm:0x018A56").unwrap();
        assert_eq!(inflect_entity_name(whiterun, "ru", false, GramCase::Pre), "Вайтране");
        assert_eq!(detect_case_and_part("Вайтраном", whiterun, "ru"), (GramCase::Ins, false));

        let solitude = idx.entities.get("loc:skyrim.esm:0x018A5A").unwrap();
        assert_eq!(inflect_entity_name(solitude, "ru", false, GramCase::Gen), "Солитьюда");
        assert_eq!(inflect_entity_name(solitude, "ru", false, GramCase::Pre), "Солитьюде");

        let halldis = idx.entities.get("npc:skylivesandbox.esp:0x00100D").unwrap();
        assert_eq!(halldis.gender.as_deref(), Some("F"));
        assert_eq!(inflect_entity_name(halldis, "ru", false, GramCase::Acc), "Халльдис Ясеневый Лук");
        assert_eq!(inflect_entity_name(halldis, "ru", true, GramCase::Dat), "Халльдис");

        let skulvar = idx.entities.get("npc:skyrim.esm:0x013BB7").unwrap();
        assert_eq!(inflect_entity_name(skulvar, "ru", true, GramCase::Acc), "Скульвара");
        assert_eq!(detect_case_and_part("Скульвара", skulvar, "ru"), (GramCase::Gen, true));

        let elisif = idx.entities.get("npc:skyrim.esm:0x01326A").unwrap();
        assert_eq!(inflect_entity_name(elisif, "ru", false, GramCase::Gen), "Элисиф Прекрасной");
    }

    #[test]
    fn v3_scanner_catches_tullius_stonehills_bryling_and_skips_stoplist_and_obj_calls() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&data_dir, false).unwrap();
        let scanner = MorphologyScanner::build(&idx);

        let text = concat!(
            "В Брайлинг говорит о Туллии и Каменных Холмов. ",
            "Но {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A5A\", \"case\": \"pre\"}) }} — город, ",
            "а Breton Princess went hunting in Холодная пещера."
        );
        let hits = scanner.find_unlinked_v3(text, Some("npc:skyrim.esm:0x013265"), &HashSet::new(), false);
        let spans: Vec<String> = hits.iter().map(|h| h.span_text.to_lowercase()).collect();
        assert!(spans.iter().any(|s| s == "брайлинг"), "owner bare name should be caught in v3: {spans:?}");
        assert!(spans.iter().any(|s| s.contains("тулли")), "Tullius surname inflected should be caught: {spans:?}");
        assert!(spans.iter().any(|s| s.contains("каменных холмов")), "Stonehills plural genitive should be caught: {spans:?}");
        assert!(!spans.iter().any(|s| s == "breton" || s == "princess" || s == "hunting" || s == "холодная"), "stoplist false words leaked: {spans:?}");
        assert!(!spans.iter().any(|s| s.contains("солитьюд") || s.contains("skyrim.esm")), "obj\\ref markup should be masked: {spans:?}");
    }
}
