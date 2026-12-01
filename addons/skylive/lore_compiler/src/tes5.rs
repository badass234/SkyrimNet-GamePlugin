use crate::bsa::{decode_text, BsaStringTables};
use crate::types::{canonicalize_plugin, EntityKind};
use anyhow::Result;
use flate2::read::ZlibDecoder;
use rayon::prelude::*;
use std::collections::HashSet;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct RawPluginRecord {
    pub kind: EntityKind,
    pub record_type: String,
    pub target_plugin: String,
    pub target_local_id: u32,
    pub editor_id: String,
    pub name_ru: String,
    pub name_en: String,
    pub is_unique: bool,
    pub acbs_flags: u32,
    pub location_ref: Option<(String, u32)>,
    pub faction_refs: Vec<(String, u32)>,
}

#[derive(Debug, Clone)]
pub struct AchrPlacement {
    pub achr_plugin: String,
    pub achr_local_id: u32,
    pub base_plugin: String,
    pub base_local_id: u32,
}

#[derive(Debug, Clone)]
pub struct RelaLink {
    pub parent_npc: (String, u32),
    pub child_npc: (String, u32),
    pub rank: u16,
}

#[derive(Debug, Default)]
pub struct ParsedPlugin {
    pub plugin_name: String,
    pub records: Vec<RawPluginRecord>,
    pub achrs: Vec<AchrPlacement>,
    pub relas: Vec<RelaLink>,
}

pub fn discover_plugins(game_data: &Path) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    let mut seen_lower = HashSet::new();
    if let Ok(rd) = fs::read_dir(game_data) {
        for entry in rd.flatten() {
            let p = entry.path();
            let ext = p
                .extension()
                .and_then(|s| s.to_str())
                .map(|s| s.to_ascii_lowercase())
                .unwrap_or_default();
            if matches!(ext.as_str(), "esm" | "esp" | "esl") {
                if let Some(fname) = p.file_name().and_then(|s| s.to_str()) {
                    seen_lower.insert(canonicalize_plugin(fname));
                    paths.push(p);
                }
            }
        }
    }

    if !seen_lower.contains("skylivesandbox.esp") {
        let fallback = game_data
            .parent()
            .map(|root| root.join("src/skylive/output/stage3/SkyLiveSandbox.esp"));
        if let Some(fb) = fallback {
            if fb.exists() {
                paths.push(fb);
            }
        }
    }

    paths.sort_by_key(|p| {
        let fname = p
            .file_name()
            .and_then(|s| s.to_str())
            .map(canonicalize_plugin)
            .unwrap_or_default();
        let rank = match fname.as_str() {
            "skyrim.esm" => 0u8,
            "update.esm" => 1,
            "dawnguard.esm" => 2,
            "hearthfires.esm" => 3,
            "dragonborn.esm" => 4,
            s if s.ends_with(".esm") => 5,
            s if s.ends_with(".esl") => 6,
            "3dnpc.esp" => 7,
            "skylivesandbox.esp" => 240,
            "skyrimnet.esp" => 250,
            _ => 50,
        };
        (rank, fname)
    });
    paths
}

pub fn parse_all_plugins(game_data: &Path, strings: &BsaStringTables) -> Vec<ParsedPlugin> {
    let paths = discover_plugins(game_data);
    paths
        .par_iter()
        .filter_map(|p| parse_single_plugin(p, strings).ok())
        .collect()
}

fn parse_single_plugin(path: &Path, strings: &BsaStringTables) -> Result<ParsedPlugin> {
    let plugin_raw = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or_default()
        .to_string();
    let plugin_canon = canonicalize_plugin(&plugin_raw);
    let data = fs::read(path)?;

    let mut out = ParsedPlugin {
        plugin_name: plugin_canon.clone(),
        ..Default::default()
    };

    if data.len() < 24 || &data[0..4] != b"TES4" {
        return Ok(out);
    }
    let tes4_size = u32::from_le_bytes(data[4..8].try_into()?) as usize;
    let tes4_flags = u32::from_le_bytes(data[8..12].try_into()?);
    let localized = (tes4_flags & 0x0080) != 0;
    let tes4_end = (24 + tes4_size).min(data.len());
    let masters = parse_tes4_masters(&data[24..tes4_end]);

    scan_stream(
        &data[tes4_end..],
        &plugin_canon,
        &masters,
        localized,
        strings,
        &mut out,
    );
    Ok(out)
}

fn parse_tes4_masters(buf: &[u8]) -> Vec<String> {
    let mut masters = Vec::new();
    let mut pos = 0usize;
    while pos + 6 <= buf.len() {
        let sub = &buf[pos..pos + 4];
        let sz = u16::from_le_bytes([buf[pos + 4], buf[pos + 5]]) as usize;
        pos += 6;
        if pos + sz > buf.len() {
            break;
        }
        if sub == b"MAST" {
            let name = decode_text(&buf[pos..pos + sz]);
            if !name.is_empty() {
                masters.push(canonicalize_plugin(&name));
            }
        }
        pos += sz;
    }
    masters
}

fn resolve_raw_form_id(raw_id: u32, masters: &[String], current_plugin: &str) -> (String, u32) {
    let mod_idx = (raw_id >> 24) as usize;
    let local = raw_id & 0x00FF_FFFF;
    if mod_idx < masters.len() {
        (masters[mod_idx].clone(), local)
    } else {
        (current_plugin.to_string(), local)
    }
}

fn scan_stream(
    mut buf: &[u8],
    plugin_canon: &str,
    masters: &[String],
    localized: bool,
    strings: &BsaStringTables,
    out: &mut ParsedPlugin,
) {
    while buf.len() >= 24 {
        let rec_type = &buf[0..4];
        let size_or_group = u32::from_le_bytes([buf[4], buf[5], buf[6], buf[7]]) as usize;
        if rec_type == b"GRUP" {
            if size_or_group < 24 || size_or_group > buf.len() {
                break;
            }
            let inner = &buf[24..size_or_group];
            scan_stream(inner, plugin_canon, masters, localized, strings, out);
            buf = &buf[size_or_group..];
            continue;
        }

        let flags = u32::from_le_bytes([buf[8], buf[9], buf[10], buf[11]]);
        let raw_form_id = u32::from_le_bytes([buf[12], buf[13], buf[14], buf[15]]);
        if 24 + size_or_group > buf.len() {
            break;
        }
        let payload = &buf[24..24 + size_or_group];
        buf = &buf[24 + size_or_group..];

        // Skip deleted/ignored records
        if (flags & 0x0020) != 0 {
            continue;
        }

        let tag = std::str::from_utf8(rec_type).unwrap_or("");
        let interested = matches!(
            tag,
            "NPC_"
                | "ACHR"
                | "QUST"
                | "RELA"
                | "LCTN"
                | "CELL"
                | "WRLD"
                | "FACT"
                | "WEAP"
                | "ARMO"
                | "MISC"
                | "BOOK"
                | "KEYM"
                | "ALCH"
                | "SLGM"
        );
        if !interested {
            continue;
        }

        let owned_buf: Vec<u8>;
        let rec_bytes: &[u8] = if (flags & 0x0004_0000) != 0 {
            if payload.len() < 4 {
                continue;
            }
            let decomp_size = u32::from_le_bytes([payload[0], payload[1], payload[2], payload[3]]) as usize;
            let mut dec = ZlibDecoder::new(&payload[4..]);
            let mut decompressed = Vec::with_capacity(decomp_size.min(8 * 1024 * 1024));
            if dec.read_to_end(&mut decompressed).is_err() {
                continue;
            }
            owned_buf = decompressed;
            &owned_buf
        } else {
            payload
        };

        handle_record(
            tag,
            flags,
            raw_form_id,
            rec_bytes,
            plugin_canon,
            masters,
            localized,
            strings,
            out,
        );
    }
}

#[allow(clippy::too_many_arguments)]
fn handle_record(
    tag: &str,
    _flags: u32,
    raw_form_id: u32,
    rec_bytes: &[u8],
    plugin_canon: &str,
    masters: &[String],
    localized: bool,
    strings: &BsaStringTables,
    out: &mut ParsedPlugin,
) {
    let (target_plugin, target_local_id) = resolve_raw_form_id(raw_form_id, masters, plugin_canon);

    let mut edid = String::new();
    let mut full_raw: Option<&[u8]> = None;
    let mut acbs_flags = 0u32;
    let mut achr_name_raw: Option<u32> = None;
    let mut loc_raw: Option<u32> = None;
    let mut snam_raws: Vec<u32> = Vec::new();
    let mut rela_data: Option<&[u8]> = None;
    let mut book_flags = 0u8;

    let mut pos = 0usize;
    let mut next_xxxx_size: Option<usize> = None;

    while pos + 6 <= rec_bytes.len() {
        let sub = &rec_bytes[pos..pos + 4];
        let raw_sz = u16::from_le_bytes([rec_bytes[pos + 4], rec_bytes[pos + 5]]) as usize;
        pos += 6;
        let sz = next_xxxx_size.take().unwrap_or(raw_sz);
        if pos + sz > rec_bytes.len() {
            break;
        }
        let sdata = &rec_bytes[pos..pos + sz];
        pos += sz;

        if sub == b"XXXX" && sz == 4 {
            next_xxxx_size = Some(u32::from_le_bytes([sdata[0], sdata[1], sdata[2], sdata[3]]) as usize);
            continue;
        }

        match sub {
            b"EDID" => edid = decode_text(sdata),
            b"FULL" => full_raw = Some(sdata),
            b"ACBS" if sz >= 4 => {
                acbs_flags = u32::from_le_bytes([sdata[0], sdata[1], sdata[2], sdata[3]]);
            }
            b"NAME" if sz >= 4 && tag == "ACHR" => {
                achr_name_raw = Some(u32::from_le_bytes([sdata[0], sdata[1], sdata[2], sdata[3]]));
            }
            b"XLCN" | b"PNAM" if sz >= 4 => {
                loc_raw = Some(u32::from_le_bytes([sdata[0], sdata[1], sdata[2], sdata[3]]));
            }
            b"SNAM" if sz >= 4 && tag == "NPC_" => {
                snam_raws.push(u32::from_le_bytes([sdata[0], sdata[1], sdata[2], sdata[3]]));
            }
            b"DATA" if tag == "RELA" && sz >= 10 => {
                rela_data = Some(sdata);
            }
            b"DATA" if tag == "BOOK" && !sdata.is_empty() => {
                book_flags = sdata[0];
            }
            _ => {}
        }
    }

    if tag == "ACHR" {
        if let Some(base_raw) = achr_name_raw {
            let (bp, bl) = resolve_raw_form_id(base_raw, masters, plugin_canon);
            out.achrs.push(AchrPlacement {
                achr_plugin: target_plugin,
                achr_local_id: target_local_id,
                base_plugin: bp,
                base_local_id: bl,
            });
        }
        return;
    }

    if tag == "RELA" {
        if let Some(d) = rela_data {
            let p_raw = u32::from_le_bytes([d[0], d[1], d[2], d[3]]);
            let c_raw = u32::from_le_bytes([d[4], d[5], d[6], d[7]]);
            let rank = u16::from_le_bytes([d[8], d[9]]);
            if p_raw != 0 && c_raw != 0 {
                out.relas.push(RelaLink {
                    parent_npc: resolve_raw_form_id(p_raw, masters, plugin_canon),
                    child_npc: resolve_raw_form_id(c_raw, masters, plugin_canon),
                    rank,
                });
            }
        }
        return;
    }

    let (name_ru, name_en) = resolve_full_name(full_raw, localized, plugin_canon, &target_plugin, strings);

    let kind = match tag {
        "NPC_" => EntityKind::Npc,
        "LCTN" | "CELL" | "WRLD" => EntityKind::Loc,
        "FACT" => EntityKind::Fact,
        "QUST" => EntityKind::Quest,
        _ => EntityKind::Item,
    };

    // Cells without a display FULL name are mostly wilderness coordinates; skip them to keep Loc noise low
    if tag == "CELL" && name_ru.is_empty() && name_en.is_empty() {
        return;
    }
    if kind == EntityKind::Item && name_ru.is_empty() && name_en.is_empty() && edid.is_empty() {
        return;
    }

    let is_unique = match kind {
        EntityKind::Npc => (acbs_flags & 0x0020) != 0,
        EntityKind::Loc => !name_ru.is_empty() || !name_en.is_empty(),
        EntityKind::Fact | EntityKind::Quest => !name_ru.is_empty() || !name_en.is_empty(),
        EntityKind::Item => is_unique_item(tag, &edid, &name_ru, &name_en, book_flags),
        _ => true,
    };

    let location_ref = loc_raw
        .filter(|&x| x != 0)
        .map(|x| resolve_raw_form_id(x, masters, plugin_canon));
    let faction_refs = snam_raws
        .into_iter()
        .filter(|&x| x != 0)
        .map(|x| resolve_raw_form_id(x, masters, plugin_canon))
        .collect();

    out.records.push(RawPluginRecord {
        kind,
        record_type: tag.to_string(),
        target_plugin,
        target_local_id,
        editor_id: edid,
        name_ru,
        name_en,
        is_unique,
        acbs_flags,
        location_ref,
        faction_refs,
    });
}

fn resolve_full_name(
    full_raw: Option<&[u8]>,
    localized: bool,
    plugin_canon: &str,
    target_plugin: &str,
    strings: &BsaStringTables,
) -> (String, String) {
    let Some(bytes) = full_raw else {
        return (String::new(), String::new());
    };
    if localized && bytes.len() == 4 {
        let str_id = u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
        if str_id == 0 {
            return (String::new(), String::new());
        }
        let (ru1, en1) = strings.get_ru_en(plugin_canon, str_id);
        let (ru2, en2) = if ru1.is_none() && en1.is_none() && target_plugin != plugin_canon {
            strings.get_ru_en(target_plugin, str_id)
        } else {
            (None, None)
        };
        return (
            ru1.or(ru2).unwrap_or("").to_string(),
            en1.or(en2).unwrap_or("").to_string(),
        );
    }

    let text = decode_text(bytes);
    if text.is_empty() {
        return (String::new(), String::new());
    }
    if has_cyrillic(&text) {
        (text, String::new())
    } else {
        (String::new(), text)
    }
}

pub fn has_cyrillic(s: &str) -> bool {
    s.chars().any(|c| ('\u{0400}'..='\u{04FF}').contains(&c))
}

fn is_unique_item(tag: &str, edid: &str, name_ru: &str, name_en: &str, book_flags: u8) -> bool {
    let ed = edid.to_ascii_lowercase();
    if ed.contains("daedric") || ed.contains("artifact") || ed.contains("unique") || ed.contains("elder")
    {
        return true;
    }
    match tag {
        "BOOK" => {
            // Skip spell tomes when tagging E201; keep lore journals/letters/named books if prefixed or named
            let is_spell = (book_flags & 0x04) != 0;
            !is_spell && (ed.contains("journal") || ed.contains("letter") || ed.contains("note") || ed.contains("oghma") || ed.contains("blackbook"))
        }
        "WEAP" | "ARMO" | "MISC" => {
            let n = if !name_ru.is_empty() { name_ru } else { name_en };
            n.contains("Маски") || ed.contains("dragonpriest") || ed.contains("crown") || ed.contains("amuletofkings")
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::bsa::load_all_bsa_strings;

    #[test]
    fn parses_real_plugins_and_finds_key_npcs() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let strings = load_all_bsa_strings(&data_dir);
        let plugins = parse_all_plugins(&data_dir, &strings);
        assert!(plugins.len() >= 10, "expected >=10 plugins, got {}", plugins.len());

        let mut found_balgruuf = false;
        let mut found_3dnpc = false;
        let mut found_sandbox = false;
        for p in &plugins {
            if p.plugin_name == "skyrim.esm" {
                for r in &p.records {
                    if r.kind == EntityKind::Npc && r.target_local_id == 0x013BBD {
                        found_balgruuf = true;
                        assert!(!r.name_ru.is_empty(), "expected localized RU name for Balgruuf");
                    }
                }
            }
            if p.plugin_name == "3dnpc.esp" && !p.records.is_empty() {
                found_3dnpc = true;
            }
            if p.plugin_name == "skylivesandbox.esp" && !p.records.is_empty() {
                found_sandbox = true;
            }
        }
        assert!(found_balgruuf, "missing Balgruuf 0x013BBD from Skyrim.esm");
        assert!(found_3dnpc, "missing 3DNPC.esp records");
        assert!(found_sandbox, "missing SkyLiveSandbox.esp records");
    }
}
