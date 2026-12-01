use crate::morphology_ru::{mask_inja_markup, GramCase};
use crate::types::{normalize_canonical_id, Diagnostic, EntityKind, Severity};
use std::collections::BTreeMap;
use std::fmt::Write as _;
use std::fs;
use std::path::Path;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TenseMode {
    Auto,
    Past,
    Current,
}

impl TenseMode {
    pub fn parse(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "auto" => Some(Self::Auto),
            "past" => Some(Self::Past),
            "current" => Some(Self::Current),
            _ => None,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Auto => "auto",
            Self::Past => "past",
            Self::Current => "current",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ResolveTarget {
    SelfEntity,
    Successor,
}

impl ResolveTarget {
    pub fn parse(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "self" => Some(Self::SelfEntity),
            "successor" => Some(Self::Successor),
            _ => None,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::SelfEntity => "self",
            Self::Successor => "successor",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ShowField {
    Name,
    Role,
    Loc,
    Faction,
    Full,
}

impl ShowField {
    pub fn parse(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "name" => Some(Self::Name),
            "role" => Some(Self::Role),
            "loc" => Some(Self::Loc),
            "faction" => Some(Self::Faction),
            "full" => Some(Self::Full),
            _ => None,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Name => "name",
            Self::Role => "role",
            Self::Loc => "loc",
            Self::Faction => "faction",
            Self::Full => "full",
        }
    }
}

#[derive(Debug, Clone)]
pub struct LoreRefToken {
    pub target_id: String,
    pub raw_target: String,
    pub expected_kind: Option<EntityKind>,
    pub case: GramCase,
    pub part_first: bool,
    pub lang_override: Option<String>,
    pub tense: TenseMode,
    pub resolve: ResolveTarget,
    pub show: ShowField,
    pub span_start: usize,
    pub span_end: usize,
    pub line: usize,
    pub raw_token: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SelfField {
    Name,
    Role,
    Loc,
    Faction,
    Status,
    Successor,
}

impl SelfField {
    pub fn parse(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "name" => Some(Self::Name),
            "role" => Some(Self::Role),
            "loc" => Some(Self::Loc),
            "faction" => Some(Self::Faction),
            "status" => Some(Self::Status),
            "successor" => Some(Self::Successor),
            _ => None,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Name => "name",
            Self::Role => "role",
            Self::Loc => "loc",
            Self::Faction => "faction",
            Self::Status => "status",
            Self::Successor => "successor",
        }
    }
}

#[derive(Debug, Clone)]
pub enum LoreInlineToken {
    Ref(LoreRefToken),
    SelfAttr {
        field: SelfField,
        case: GramCase,
        part_first: bool,
        lang_override: Option<String>,
        span_start: usize,
        span_end: usize,
        line: usize,
        raw_token: String,
    },
    Court {
        hold_faction: Option<String>,
        span_start: usize,
        span_end: usize,
        line: usize,
        raw_token: String,
    },
    Quest {
        quest_id: String,
        raw_id: String,
        show: String,
        span_start: usize,
        span_end: usize,
        line: usize,
        raw_token: String,
    },
}

impl LoreInlineToken {
    pub fn span(&self) -> (usize, usize) {
        match self {
            Self::Ref(t) => (t.span_start, t.span_end),
            Self::SelfAttr { span_start, span_end, .. }
            | Self::Court { span_start, span_end, .. }
            | Self::Quest { span_start, span_end, .. } => (*span_start, *span_end),
        }
    }
}

#[derive(Debug, Clone)]
pub enum LoreRelItem {
    Rel {
        target_id: String,
        raw_target: String,
        expected_kind: Option<EntityKind>,
        relation: String,
        tense: TenseMode,
        note: Option<String>,
        line: usize,
        raw_line: String,
    },
    Note {
        text: String,
        line: usize,
        raw_line: String,
    },
}

#[derive(Debug, Clone)]
pub enum LoreSection {
    Block {
        name: String,
        body: String,
        start_line: usize,
    },
    Relationships {
        items: Vec<LoreRelItem>,
        start_line: usize,
    },
}

#[derive(Debug, Clone)]
pub struct LoreHeader {
    pub is_submodule: bool,
    pub owner_id: Option<String>,
    pub raw_owner: Option<String>,
    pub layer: String,
    pub lang: String,
    pub migrant_slot: Option<u32>,
    pub migrant_gen: Option<u32>,
    pub preserve_header: Option<String>,
}

impl Default for LoreHeader {
    fn default() -> Self {
        Self {
            is_submodule: false,
            owner_id: None,
            raw_owner: None,
            layer: "worldgen".to_string(),
            lang: "ru".to_string(),
            migrant_slot: None,
            migrant_gen: None,
            preserve_header: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct LoreDoc {
    pub path: String,
    pub rel_path: String,
    pub layer: String,
    pub raw_text: String,
    pub header: LoreHeader,
    pub sections: Vec<LoreSection>,
}

pub fn parse_lore_file(path: &Path, layer: &str, rel_path: &str) -> anyhow::Result<(LoreDoc, Vec<Diagnostic>)> {
    let raw_text = fs::read_to_string(path)?;
    Ok(parse_lore_doc(&path.to_string_lossy(), rel_path, layer, &raw_text))
}

pub fn parse_lore_doc(
    path: &str,
    rel_path: &str,
    default_layer: &str,
    raw_text: &str,
) -> (LoreDoc, Vec<Diagnostic>) {
    let mut header = LoreHeader {
        layer: default_layer.to_string(),
        ..Default::default()
    };
    let mut sections: Vec<LoreSection> = Vec::new();
    let mut diags: Vec<Diagnostic> = Vec::new();

    #[derive(Debug, Clone, PartialEq, Eq)]
    enum State {
        Top,
        Header { is_sub: bool },
        Relationships { start_line: usize },
        Block { name: String, start_line: usize },
    }

    let mut state = State::Top;
    let mut seen_header = false;
    let mut cur_rel_items: Vec<LoreRelItem> = Vec::new();
    let mut cur_block_lines: Vec<String> = Vec::new();

    for (idx, line) in raw_text.split('\n').enumerate() {
        let line_no = idx + 1;
        let line_clean = line.strip_suffix('\r').unwrap_or(line);
        let trimmed = line_clean.trim();

        match &state {
            State::Top => {
                if trimmed.is_empty() || trimmed.starts_with("//") || trimmed.starts_with('#') {
                    continue;
                }
                if trimmed == "@card" {
                    if seen_header {
                        diags.push(syntax_err(rel_path, "__header__", line_no, trimmed, "Повторный заголовок `@card`"));
                    }
                    header.is_submodule = false;
                    seen_header = true;
                    state = State::Header { is_sub: false };
                } else if trimmed == "@submodule" {
                    if seen_header {
                        diags.push(syntax_err(rel_path, "__header__", line_no, trimmed, "Повторный заголовок `@submodule`"));
                    }
                    header.is_submodule = true;
                    seen_header = true;
                    state = State::Header { is_sub: true };
                } else if trimmed == "@relationships" {
                    cur_rel_items.clear();
                    state = State::Relationships { start_line: line_no };
                } else if let Some(bname) = trimmed.strip_prefix("@block ") {
                    let b = bname.trim();
                    if b.is_empty() {
                        diags.push(syntax_err(rel_path, "__file__", line_no, trimmed, "Директива `@block` без имени блока"));
                    } else {
                        cur_block_lines.clear();
                        state = State::Block {
                            name: b.to_string(),
                            start_line: line_no,
                        };
                    }
                } else {
                    diags.push(syntax_err(
                        rel_path,
                        "__file__",
                        line_no,
                        trimmed,
                        format!("Неожиданная строка вне блока `.lore`: `{trimmed}`"),
                    ));
                }
            }
            State::Header { .. } => {
                if trimmed == "@end" {
                    state = State::Top;
                    continue;
                }
                if trimmed.is_empty() || trimmed.starts_with("//") || trimmed.starts_with('#') {
                    continue;
                }
                let Some((k, v_raw)) = trimmed.split_once('=') else {
                    diags.push(syntax_err(
                        rel_path,
                        "__header__",
                        line_no,
                        trimmed,
                        format!("Ожидалось `ключ = значение` в заголовке: `{trimmed}`"),
                    ));
                    continue;
                };
                let key = k.trim().to_ascii_lowercase();
                let val = unquote_or_trim(v_raw.trim());
                match key.as_str() {
                    "owner" => {
                        header.raw_owner = Some(val.clone());
                        if let Some((_, canon)) = normalize_canonical_id(&val) {
                            header.owner_id = Some(canon);
                        } else {
                            header.owner_id = Some(val);
                        }
                    }
                    "layer" => header.layer = val.to_ascii_lowercase(),
                    "lang" => header.lang = val.to_ascii_lowercase(),
                    "migrant_slot" => match val.parse::<u32>() {
                        Ok(n) => header.migrant_slot = Some(n),
                        Err(_) => diags.push(syntax_err(rel_path, "__header__", line_no, trimmed, "Некорректный `migrant_slot`")),
                    },
                    "migrant_gen" => match val.parse::<u32>() {
                        Ok(n) => header.migrant_gen = Some(n),
                        Err(_) => diags.push(syntax_err(rel_path, "__header__", line_no, trimmed, "Некорректный `migrant_gen`")),
                    },
                    "preserve_header" => header.preserve_header = Some(val),
                    _ => {
                        diags.push(syntax_err(
                            rel_path,
                            "__header__",
                            line_no,
                            trimmed,
                            format!("Неизвестный ключ заголовка `{key}`"),
                        ));
                    }
                }
            }
            State::Relationships { start_line } => {
                if trimmed == "@end" {
                    sections.push(LoreSection::Relationships {
                        items: std::mem::take(&mut cur_rel_items),
                        start_line: *start_line,
                    });
                    state = State::Top;
                    continue;
                }
                if trimmed.is_empty() || trimmed.starts_with("//") {
                    continue;
                }
                match parse_rel_line(trimmed, line_no) {
                    Ok(item) => cur_rel_items.push(item),
                    Err(msg) => diags.push(syntax_err(rel_path, "relationships", line_no, trimmed, msg)),
                }
            }
            State::Block { name, start_line } => {
                if trimmed == "@end" {
                    let body = cur_block_lines.join("\n");
                    let (_, mut tok_diags) = parse_inline_tokens_with_file(&body, rel_path, name, start_line + 1);
                    diags.append(&mut tok_diags);
                    sections.push(LoreSection::Block {
                        name: name.clone(),
                        body,
                        start_line: *start_line,
                    });
                    cur_block_lines.clear();
                    state = State::Top;
                    continue;
                }
                cur_block_lines.push(line_clean.to_string());
            }
        }
    }

    match state {
        State::Top => {}
        State::Header { .. } => diags.push(syntax_err(rel_path, "__header__", 1, "", "Незакрытый блок `@card`/`@submodule` (нет `@end`)")),
        State::Relationships { start_line } => {
            diags.push(syntax_err(rel_path, "relationships", start_line, "", "Незакрытый блок `@relationships` (нет `@end`)"));
            sections.push(LoreSection::Relationships {
                items: cur_rel_items,
                start_line,
            });
        }
        State::Block { name, start_line } => {
            diags.push(syntax_err(rel_path, &name, start_line, "", format!("Незакрытый `@block {name}` (нет `@end`)")));
            sections.push(LoreSection::Block {
                name,
                body: cur_block_lines.join("\n"),
                start_line,
            });
        }
    }

    if !seen_header {
        diags.push(syntax_err(rel_path, "__header__", 1, "", "Файл `.lore` не содержит заголовок `@card` или `@submodule`"));
    }

    let doc = LoreDoc {
        path: path.to_string(),
        rel_path: rel_path.to_string(),
        layer: header.layer.clone(),
        raw_text: raw_text.to_string(),
        header,
        sections,
    };
    (doc, diags)
}

fn syntax_err(
    rel_path: &str,
    block: &str,
    line: usize,
    span_text: &str,
    msg: impl Into<String>,
) -> Diagnostic {
    Diagnostic {
        code: "E501_LORE_SYNTAX_ERROR".to_string(),
        severity: Severity::Error,
        file: rel_path.to_string(),
        block: block.to_string(),
        line,
        span_text: span_text.to_string(),
        message: msg.into(),
        candidates: vec![],
    }
}

fn parse_rel_line(line: &str, line_no: usize) -> Result<LoreRelItem, String> {
    if let Some(after) = line.strip_prefix("@rel") {
        let trimmed = after.trim_start();
        if !trimmed.starts_with('(') {
            return Err("Ожидалась `(` после `@rel`".to_string());
        }
        let open_byte = line.len() - trimmed.len();
        let close_byte = find_matching_paren(line, open_byte)
            .ok_or_else(|| "Незакрытая `)` в директиве `@rel(...)`".to_string())?;
        if !line[close_byte + 1..].trim().is_empty() {
            return Err(format!("Лишние символы после `@rel(...)`: `{}`", &line[close_byte + 1..]));
        }
        let inner = &line[open_byte + 1..close_byte];
        let args = split_kv_args(inner)?;
        let raw_target = args
            .get("target")
            .or_else(|| args.get("_0"))
            .ok_or_else(|| "В `@rel(...)` отсутствует обязательный `target=`".to_string())?
            .clone();
        let (expected_kind, target_id) = match normalize_canonical_id(&raw_target) {
            Some((k, cid)) => (Some(k), cid),
            None => (None, raw_target.clone()),
        };
        let relation = args.get("relation").cloned().unwrap_or_else(|| "связь".to_string());
        let tense = match args.get("tense") {
            Some(t) => TenseMode::parse(t).ok_or_else(|| format!("Некорректный `tense={t}`"))?,
            None => TenseMode::Auto,
        };
        let note = args.get("note").cloned().filter(|s| !s.is_empty());
        return Ok(LoreRelItem::Rel {
            target_id,
            raw_target,
            expected_kind,
            relation,
            tense,
            note,
            line: line_no,
            raw_line: line.to_string(),
        });
    }

    if let Some(after) = line.strip_prefix("@note") {
        let trimmed = after.trim_start();
        if !trimmed.starts_with('(') {
            return Err("Ожидалась `(` после `@note`".to_string());
        }
        let open_byte = line.len() - trimmed.len();
        let close_byte = find_matching_paren(line, open_byte)
            .ok_or_else(|| "Незакрытая `)` в директиве `@note(...)`".to_string())?;
        let inner = &line[open_byte + 1..close_byte];
        let text = unquote_or_trim(inner.trim());
        return Ok(LoreRelItem::Note {
            text,
            line: line_no,
            raw_line: line.to_string(),
        });
    }

    Err(format!(
        "В `@relationships` допустимы только `@rel(...)` или `@note(...)`: `{line}`"
    ))
}

pub fn parse_inline_tokens(text: &str, start_line: usize) -> (Vec<LoreInlineToken>, Vec<Diagnostic>) {
    parse_inline_tokens_with_file(text, "", "__block__", start_line)
}

pub fn parse_inline_tokens_with_file(
    text: &str,
    rel_path: &str,
    block_name: &str,
    start_line: usize,
) -> (Vec<LoreInlineToken>, Vec<Diagnostic>) {
    let mut tokens = Vec::new();
    let mut diags = Vec::new();
    let mut pos = 0usize;

    while let Some(rel) = text[pos..].find('@') {
        let at = pos + rel;
        // Require non-alphanumeric before `@` (so emails/words don't match, though none exist)
        let prev_ok = text[..at]
            .chars()
            .next_back()
            .map(|c| !c.is_alphanumeric() && c != '_')
            .unwrap_or(true);
        if !prev_ok {
            pos = at + 1;
            continue;
        }
        let rest = &text[at..];
        let line = start_line + text[..at].bytes().filter(|&b| b == b'\n').count();

        if rest.starts_with("@ref(") {
            let open = at + 4;
            let Some(close) = find_matching_paren(text, open) else {
                diags.push(syntax_err(rel_path, block_name, line, rest.lines().next().unwrap_or(""), "Незакрытый `@ref(...)`"));
                pos = at + 5;
                continue;
            };
            let inner = &text[open + 1..close];
            let raw_token = text[at..close + 1].to_string();
            match split_kv_args(inner) {
                Ok(args) => {
                    let raw_target = args
                        .get("id")
                        .or_else(|| args.get("target"))
                        .or_else(|| args.get("_0"))
                        .cloned()
                        .unwrap_or_default();
                    if raw_target.is_empty() {
                        diags.push(syntax_err(rel_path, block_name, line, &raw_token, "Пустой target в `@ref(...)`"));
                    } else {
                        let (expected_kind, target_id) = match normalize_canonical_id(&raw_target) {
                            Some((k, cid)) => (Some(k), cid),
                            None => (None, raw_target.clone()),
                        };
                        let case = args
                            .get("case")
                            .and_then(|c| GramCase::parse_case(c))
                            .unwrap_or(GramCase::Nom);
                        if let Some(bad_c) = args.get("case") {
                            if GramCase::parse_case(bad_c).is_none() {
                                diags.push(syntax_err(rel_path, block_name, line, &raw_token, format!("Неизвестный падеж `{bad_c}`")));
                            }
                        }
                        let part_first = args
                            .get("part")
                            .map(|p| p.eq_ignore_ascii_case("first"))
                            .unwrap_or(false);
                        let lang_override = args.get("lang").map(|s| s.to_ascii_lowercase());
                        let tense = args
                            .get("tense")
                            .and_then(|s| TenseMode::parse(s))
                            .unwrap_or(TenseMode::Auto);
                        let resolve = args
                            .get("resolve")
                            .and_then(|s| ResolveTarget::parse(s))
                            .unwrap_or(ResolveTarget::SelfEntity);
                        let show = args
                            .get("show")
                            .and_then(|s| ShowField::parse(s))
                            .unwrap_or(ShowField::Name);
                        tokens.push(LoreInlineToken::Ref(LoreRefToken {
                            target_id,
                            raw_target,
                            expected_kind,
                            case,
                            part_first,
                            lang_override,
                            tense,
                            resolve,
                            show,
                            span_start: at,
                            span_end: close + 1,
                            line,
                            raw_token,
                        }));
                    }
                }
                Err(msg) => diags.push(syntax_err(rel_path, block_name, line, &raw_token, msg)),
            }
            pos = close + 1;
            continue;
        }

        if let Some(after_self) = rest.strip_prefix("@self.") {
            let ident_len = after_self
                .find(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                .unwrap_or(after_self.len());
            let field_str = &after_self[..ident_len];
            let after_ident = at + "@self.".len() + ident_len;
            let (end_pos, inner_opt) = if text[after_ident..].starts_with('(') {
                match find_matching_paren(text, after_ident) {
                    Some(close) => (close + 1, Some(&text[after_ident + 1..close])),
                    None => {
                        diags.push(syntax_err(rel_path, block_name, line, &text[at..after_ident], "Незакрытая `(` у `@self.*`"));
                        pos = after_ident + 1;
                        continue;
                    }
                }
            } else {
                (after_ident, None)
            };
            let raw_token = text[at..end_pos].to_string();
            if let Some(field) = SelfField::parse(field_str) {
                let mut case = GramCase::Nom;
                let mut part_first = false;
                let mut lang_override = None;
                if let Some(inner) = inner_opt {
                    if let Ok(args) = split_kv_args(inner) {
                        if let Some(c) = args.get("case") {
                            if let Some(gc) = GramCase::parse_case(c) {
                                case = gc;
                            } else {
                                diags.push(syntax_err(rel_path, block_name, line, &raw_token, format!("Неизвестный падеж `{c}`")));
                            }
                        }
                        if let Some(p) = args.get("part") {
                            part_first = p.eq_ignore_ascii_case("first");
                        }
                        if let Some(l) = args.get("lang") {
                            lang_override = Some(l.to_ascii_lowercase());
                        }
                    }
                }
                tokens.push(LoreInlineToken::SelfAttr {
                    field,
                    case,
                    part_first,
                    lang_override,
                    span_start: at,
                    span_end: end_pos,
                    line,
                    raw_token,
                });
            } else {
                diags.push(syntax_err(
                    rel_path,
                    block_name,
                    line,
                    &raw_token,
                    format!("Неизвестное поле `@self.{field_str}`"),
                ));
            }
            pos = end_pos;
            continue;
        }

        if rest.starts_with("@court(") {
            let open = at + "@court".len();
            let Some(close) = find_matching_paren(text, open) else {
                diags.push(syntax_err(rel_path, block_name, line, "@court(", "Незакрытый `@court(...)`"));
                pos = open + 1;
                continue;
            };
            let inner = text[open + 1..close].trim();
            let raw_token = text[at..close + 1].to_string();
            let hold_faction = if inner.eq_ignore_ascii_case("all") {
                None
            } else if let Ok(args) = split_kv_args(inner) {
                args.get("hold").or_else(|| args.get("_0")).cloned()
            } else {
                None
            };
            tokens.push(LoreInlineToken::Court {
                hold_faction,
                span_start: at,
                span_end: close + 1,
                line,
                raw_token,
            });
            pos = close + 1;
            continue;
        }

        if rest.starts_with("@quest(") {
            let open = at + "@quest".len();
            let Some(close) = find_matching_paren(text, open) else {
                diags.push(syntax_err(rel_path, block_name, line, "@quest(", "Незакрытый `@quest(...)`"));
                pos = open + 1;
                continue;
            };
            let inner = &text[open + 1..close];
            let raw_token = text[at..close + 1].to_string();
            if let Ok(args) = split_kv_args(inner) {
                let raw_id = args
                    .get("id")
                    .or_else(|| args.get("_0"))
                    .cloned()
                    .unwrap_or_default();
                let quest_id = normalize_canonical_id(&raw_id)
                    .map(|(_, c)| c)
                    .unwrap_or_else(|| raw_id.clone());
                let show = args.get("show").cloned().unwrap_or_else(|| "title".to_string());
                tokens.push(LoreInlineToken::Quest {
                    quest_id,
                    raw_id,
                    show,
                    span_start: at,
                    span_end: close + 1,
                    line,
                    raw_token,
                });
            }
            pos = close + 1;
            continue;
        }

        pos = at + 1;
    }

    (tokens, diags)
}

pub fn mask_lore_tokens(text: &str) -> Vec<bool> {
    let mut mask = mask_inja_markup(text);
    let (toks, _) = parse_inline_tokens(text, 1);
    for t in toks {
        let (s, e) = t.span();
        for b in &mut mask[s.min(text.len())..e.min(text.len())] {
            *b = true;
        }
    }
    mask
}

pub fn format_lore_doc(doc: &LoreDoc) -> String {
    let mut out = String::new();
    if doc.header.is_submodule {
        out.push_str("@submodule\n");
    } else {
        out.push_str("@card\n");
        if let Some(ref oid) = doc.header.owner_id {
            let _ = writeln!(out, "  owner = {oid}");
        }
    }
    let _ = writeln!(out, "  layer = {}", doc.header.layer);
    let _ = writeln!(out, "  lang = {}", doc.header.lang);
    if let Some(slot) = doc.header.migrant_slot {
        let _ = writeln!(out, "  migrant_slot = {slot}");
    }
    if let Some(gen) = doc.header.migrant_gen {
        let _ = writeln!(out, "  migrant_gen = {gen}");
    }
    if let Some(ref ph) = doc.header.preserve_header {
        let _ = writeln!(out, "  preserve_header = \"{}\"", escape_lore_str(ph));
    }
    out.push_str("@end\n");

    for sec in &doc.sections {
        out.push('\n');
        match sec {
            LoreSection::Block { name, body, .. } => {
                let _ = writeln!(out, "@block {name}");
                let trimmed_body = body.trim_matches('\n');
                if !trimmed_body.is_empty() {
                    out.push_str(trimmed_body);
                    out.push('\n');
                }
                out.push_str("@end\n");
            }
            LoreSection::Relationships { items, .. } => {
                out.push_str("@relationships\n");
                for item in items {
                    match item {
                        LoreRelItem::Rel {
                            target_id,
                            relation,
                            tense,
                            note,
                            ..
                        } => {
                            let mut parts = vec![format!("target={target_id}")];
                            parts.push(format!("relation=\"{}\"", escape_lore_str(relation)));
                            if *tense != TenseMode::Auto {
                                parts.push(format!("tense={}", tense.as_str()));
                            }
                            if let Some(n) = note {
                                parts.push(format!("note=\"{}\"", escape_lore_str(n)));
                            }
                            let _ = writeln!(out, "@rel({})", parts.join(", "));
                        }
                        LoreRelItem::Note { text, .. } => {
                            let _ = writeln!(out, "@note(\"{}\")", escape_lore_str(text));
                        }
                    }
                }
                out.push_str("@end\n");
            }
        }
    }
    out
}

pub fn replace_lore_section(raw_doc: &str, section_name: &str, new_section_body: &str) -> anyhow::Result<String> {
    let (mut doc, _) = parse_lore_doc("mem", "mem", "overlay", raw_doc);
    let clean = strip_optional_lore_wrapper(new_section_body, section_name);
    let mut found = false;
    for sec in &mut doc.sections {
        match sec {
            LoreSection::Relationships { items, .. } if section_name == "relationships" => {
                let mut new_items = Vec::new();
                for (idx, line) in clean.lines().enumerate() {
                    let t = line.trim();
                    if t.is_empty() || t.starts_with("//") {
                        continue;
                    }
                    match parse_rel_line(t, idx + 1) {
                        Ok(it) => new_items.push(it),
                        Err(e) => anyhow::bail!("Ошибка синтаксиса в `@relationships`: {e}"),
                    }
                }
                *items = new_items;
                found = true;
                break;
            }
            LoreSection::Block { name, body, .. } if name == section_name => {
                *body = clean.to_string();
                found = true;
                break;
            }
            _ => {}
        }
    }
    if !found {
        anyhow::bail!("Секция `{section_name}` не найдена в `.lore` документе");
    }
    Ok(format_lore_doc(&doc))
}

pub fn set_or_update_lore_owner(raw_doc: &str, new_owner_id: &str) -> String {
    let (mut doc, _) = parse_lore_doc("mem", "mem", "overlay", raw_doc);
    doc.header.owner_id = normalize_canonical_id(new_owner_id)
        .map(|(_, c)| c)
        .or_else(|| Some(new_owner_id.to_string()));
    format_lore_doc(&doc)
}

pub fn strip_optional_lore_wrapper<'a>(raw: &'a str, section_name: &str) -> &'a str {
    let mut s = raw.trim();
    if section_name == "relationships" {
        if let Some(rest) = s.strip_prefix("@relationships") {
            s = rest.trim_start_matches([' ', '\t', '\r', '\n']);
        }
    } else {
        let prefix = format!("@block {section_name}");
        if let Some(rest) = s.strip_prefix(&prefix) {
            if rest.is_empty() || rest.starts_with('\n') || rest.starts_with("\r\n") {
                s = rest.trim_start_matches(['\r', '\n']);
            }
        }
    }
    if let Some(before) = s.strip_suffix("@end") {
        s = before.trim_end_matches([' ', '\t', '\r', '\n']);
    }
    s
}

pub fn format_ref_token(
    target_id: &str,
    case: GramCase,
    part_first: bool,
    tense: &TenseMode,
    resolve: &ResolveTarget,
) -> String {
    let mut parts = vec![target_id.to_string()];
    if case != GramCase::Nom {
        parts.push(format!("case={}", case.as_str()));
    }
    if part_first {
        parts.push("part=first".to_string());
    }
    if *tense != TenseMode::Auto {
        parts.push(format!("tense={}", tense.as_str()));
    }
    if *resolve != ResolveTarget::SelfEntity {
        parts.push(format!("resolve={}", resolve.as_str()));
    }
    format!("@ref({})", parts.join(", "))
}

pub fn escape_lore_str(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            '\n' => out.push_str("\\n"),
            '\r' => {}
            other => out.push(other),
        }
    }
    out
}

pub fn unescape_lore_str(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars();
    while let Some(c) = chars.next() {
        if c == '\\' {
            match chars.next() {
                Some('"') => out.push('"'),
                Some('\\') => out.push('\\'),
                Some('n') => out.push('\n'),
                Some('t') => out.push('\t'),
                Some(other) => {
                    out.push('\\');
                    out.push(other);
                }
                None => out.push('\\'),
            }
        } else {
            out.push(c);
        }
    }
    out
}

fn unquote_or_trim(raw: &str) -> String {
    let t = raw.trim();
    if t.len() >= 2 && t.starts_with('"') && t.ends_with('"') {
        unescape_lore_str(&t[1..t.len() - 1])
    } else {
        t.to_string()
    }
}

pub fn find_matching_paren(s: &str, open_paren_byte: usize) -> Option<usize> {
    let bytes = s.as_bytes();
    if *bytes.get(open_paren_byte)? != b'(' {
        return None;
    }
    let mut depth = 0i32;
    let mut in_quotes = false;
    let mut escape = false;
    for (rel_i, ch) in s[open_paren_byte..].char_indices() {
        if in_quotes {
            if escape {
                escape = false;
            } else if ch == '\\' {
                escape = true;
            } else if ch == '"' {
                in_quotes = false;
            }
            continue;
        }
        match ch {
            '"' => in_quotes = true,
            '(' => depth += 1,
            ')' => {
                depth -= 1;
                if depth == 0 {
                    return Some(open_paren_byte + rel_i);
                }
            }
            _ => {}
        }
    }
    None
}

fn split_kv_args(inner: &str) -> Result<BTreeMap<String, String>, String> {
    let mut args = BTreeMap::new();
    let mut parts = Vec::new();
    let mut start = 0usize;
    let mut in_quotes = false;
    let mut escape = false;
    let mut depth = 0i32;

    for (i, ch) in inner.char_indices() {
        if in_quotes {
            if escape {
                escape = false;
            } else if ch == '\\' {
                escape = true;
            } else if ch == '"' {
                in_quotes = false;
            }
            continue;
        }
        match ch {
            '"' => in_quotes = true,
            '(' => depth += 1,
            ')' => depth = (depth - 1).max(0),
            ',' if depth == 0 => {
                parts.push(&inner[start..i]);
                start = i + 1;
            }
            _ => {}
        }
    }
    if in_quotes {
        return Err("Незакрытая кавычка `\"` в аргументах директивы".to_string());
    }
    parts.push(&inner[start..]);

    let mut pos_idx = 0usize;
    for p in parts {
        let pt = p.trim();
        if pt.is_empty() {
            continue;
        }
        // Only treat `key=val` at top level before quotes or `(`
        let eq_pos = find_top_level_eq(pt);
        if let Some(eq) = eq_pos {
            let k = pt[..eq].trim().to_ascii_lowercase();
            let v = unquote_or_trim(&pt[eq + 1..]);
            args.insert(k, v);
        } else {
            args.insert(format!("_{pos_idx}"), unquote_or_trim(pt));
            pos_idx += 1;
        }
    }
    Ok(args)
}

fn find_top_level_eq(s: &str) -> Option<usize> {
    let mut in_quotes = false;
    let mut depth = 0i32;
    for (i, ch) in s.char_indices() {
        match ch {
            '"' => in_quotes = !in_quotes,
            '(' if !in_quotes => depth += 1,
            ')' if !in_quotes => depth = (depth - 1).max(0),
            '=' if !in_quotes && depth == 0 => return Some(i),
            _ => {}
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_formats_and_masks_lore_ir_cleanly() {
        let src = r#"@card
  owner = npc:skyrim.esm:0x013264
  layer = worldgen
  lang = ru
@end

@block summary
@self.name служил в @ref(loc:skyrim.esm:0x018A5A, case=pre) и говорил о @ref(npc:skyrim.esm:0x01326A, case=pre, tense=past).
@end

@relationships
@rel(target=npc:skyrim.esm:0x013299, relation="близкий друг", note="виделись в @ref(loc:skyrim.esm:0x018A5A, case=pre) (весной)")
@note("Простые горожане")
@end
"#;
        let (doc, diags) = parse_lore_doc("a.lore", "worldgen/characters/a.lore", "worldgen", src);
        assert!(diags.is_empty(), "unexpected syntax errors: {:?}", diags);
        assert_eq!(doc.header.owner_id.as_deref(), Some("npc:skyrim.esm:0x013264"));
        assert_eq!(doc.sections.len(), 2);

        let rt = format_lore_doc(&doc);
        let (doc2, diags2) = parse_lore_doc("a.lore", "worldgen/characters/a.lore", "worldgen", &rt);
        assert!(diags2.is_empty());
        assert_eq!(doc2.sections.len(), 2);

        let body = "служил в @ref(loc:skyrim.esm:0x018A5A, case=pre) без тега Вайтран";
        let masked = mask_lore_tokens(body);
        let ref_pos = body.find("@ref(").unwrap();
        assert!(masked[ref_pos]);
        let wt_pos = body.find("Вайтран").unwrap();
        assert!(!masked[wt_pos]);
    }
}
