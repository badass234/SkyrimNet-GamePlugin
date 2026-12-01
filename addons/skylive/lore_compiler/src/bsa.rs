use anyhow::Result;
use encoding_rs::WINDOWS_1251;
use flate2::read::ZlibDecoder;
use rayon::prelude::*;
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

/// Localized string map: `plugin_lower` -> `(ru_map, en_map)` where each maps `string_id -> text`.
#[derive(Debug, Default)]
pub struct BsaStringTables {
    pub tables: HashMap<String, PluginStringLangs>,
    pub bsas_scanned: usize,
    pub entries_loaded: usize,
}

#[derive(Debug, Default)]
pub struct PluginStringLangs {
    pub ru: HashMap<u32, String>,
    pub en: HashMap<u32, String>,
}

impl BsaStringTables {
    pub fn get_ru_en(&self, plugin_lower: &str, str_id: u32) -> (Option<&str>, Option<&str>) {
        if str_id == 0 {
            return (None, None);
        }
        let stem = plugin_stem(plugin_lower);
        let Some(langs) = self.tables.get(&stem) else {
            return (None, None);
        };
        (
            langs.ru.get(&str_id).map(|s| s.as_str()),
            langs.en.get(&str_id).map(|s| s.as_str()),
        )
    }
}

fn plugin_stem(plugin_lower: &str) -> String {
    plugin_lower
        .trim()
        .to_ascii_lowercase()
        .trim_end_matches(".esm")
        .trim_end_matches(".esp")
        .trim_end_matches(".esl")
        .to_string()
}

pub fn load_all_bsa_strings(game_data: &Path) -> BsaStringTables {
    let mut bsa_paths: Vec<PathBuf> = Vec::new();
    if let Ok(rd) = fs::read_dir(game_data) {
        for entry in rd.flatten() {
            let p = entry.path();
            if p.extension()
                .and_then(|s| s.to_str())
                .map(|s| s.eq_ignore_ascii_case("bsa"))
                .unwrap_or(false)
            {
                bsa_paths.push(p);
            }
        }
    }
    bsa_paths.sort();

    let per_bsa: Vec<Vec<(String, String, HashMap<u32, String>)>> = bsa_paths
        .par_iter()
        .filter_map(|p| extract_strings_from_bsa(p).ok())
        .collect();

    let mut out = BsaStringTables {
        tables: HashMap::new(),
        bsas_scanned: bsa_paths.len(),
        entries_loaded: 0,
    };

    for list in per_bsa {
        for (stem, lang, map) in list {
            out.entries_loaded += map.len();
            let entry = out.tables.entry(stem).or_default();
            if lang == "russian" {
                for (k, v) in map {
                    entry.ru.insert(k, v);
                }
            } else {
                // Keep english (and fallback languages like english if russian also exists)
                for (k, v) in map {
                    entry.en.entry(k).or_insert(v);
                }
            }
        }
    }
    out
}

fn extract_strings_from_bsa(path: &Path) -> Result<Vec<(String, String, HashMap<u32, String>)>> {
    let mut f = File::open(path)?;
    let mut hdr = [0u8; 36];
    if f.read_exact(&mut hdr).is_err() {
        return Ok(Vec::new());
    }
    if &hdr[0..4] != b"BSA\0" {
        return Ok(Vec::new());
    }
    let version = u32::from_le_bytes(hdr[4..8].try_into()?);
    if version != 104 && version != 105 {
        return Ok(Vec::new());
    }
    let offset = u32::from_le_bytes(hdr[8..12].try_into()?) as usize;
    let archive_flags = u32::from_le_bytes(hdr[12..16].try_into()?);
    let folder_count = u32::from_le_bytes(hdr[16..20].try_into()?) as usize;
    let file_count = u32::from_le_bytes(hdr[20..24].try_into()?) as usize;
    let total_folder_name_len = u32::from_le_bytes(hdr[24..28].try_into()?) as usize;
    let total_file_name_len = u32::from_le_bytes(hdr[28..32].try_into()?) as usize;

    let has_dir_names = (archive_flags & 0x0001) != 0;
    let has_file_names = (archive_flags & 0x0002) != 0;
    if !has_dir_names || !has_file_names || folder_count == 0 || file_count == 0 {
        return Ok(Vec::new());
    }

    let folder_rec_size = if version == 105 { 24 } else { 16 };
    let dir_table_bytes = folder_count * folder_rec_size;
    let files_block_bytes =
        folder_count + total_folder_name_len + file_count * 16 + total_file_name_len;

    f.seek(SeekFrom::Start(offset as u64))?;
    let mut index_buf = vec![0u8; dir_table_bytes + files_block_bytes];
    if f.read_exact(&mut index_buf).is_err() {
        return Ok(Vec::new());
    }

    let mut counts = Vec::with_capacity(folder_count);
    for i in 0..folder_count {
        let base = i * folder_rec_size;
        let cnt = u32::from_le_bytes(index_buf[base + 8..base + 12].try_into()?) as usize;
        counts.push(cnt);
    }

    let mut pos = dir_table_bytes;
    #[derive(Clone)]
    struct FileRec {
        is_strings_folder: bool,
        size: u32,
        offset: u32,
        name: String,
    }
    let mut records: Vec<FileRec> = Vec::with_capacity(file_count);
    let mut has_any_strings_folder = false;

    for cnt in counts {
        if pos >= index_buf.len() {
            return Ok(Vec::new());
        }
        let nlen = index_buf[pos] as usize;
        pos += 1;
        if pos + nlen > index_buf.len() {
            return Ok(Vec::new());
        }
        let folder_raw = &index_buf[pos..pos + nlen];
        pos += nlen;
        let folder_str = decode_bsa_name(folder_raw);
        let lower_folder = folder_str.replace('/', "\\").to_ascii_lowercase();
        let is_strings = lower_folder == "strings" || lower_folder.ends_with("\\strings");
        if is_strings {
            has_any_strings_folder = true;
        }
        for _ in 0..cnt {
            if pos + 16 > index_buf.len() {
                return Ok(Vec::new());
            }
            let size = u32::from_le_bytes(index_buf[pos + 8..pos + 12].try_into()?);
            let off = u32::from_le_bytes(index_buf[pos + 12..pos + 16].try_into()?);
            pos += 16;
            records.push(FileRec {
                is_strings_folder: is_strings,
                size,
                offset: off,
                name: String::new(),
            });
        }
    }

    if !has_any_strings_folder {
        return Ok(Vec::new());
    }

    let name_block = &index_buf[pos..];
    let mut npos = 0usize;
    for rec in &mut records {
        if npos >= name_block.len() {
            break;
        }
        let end = name_block[npos..]
            .iter()
            .position(|&b| b == 0)
            .map(|rel| npos + rel)
            .unwrap_or(name_block.len());
        rec.name = decode_bsa_name(&name_block[npos..end]);
        npos = (end + 1).min(name_block.len());
    }

    let default_compressed = (archive_flags & 0x0004) != 0;
    let embed_filenames = version == 105 && (archive_flags & 0x0100) != 0;
    let mut extracted = Vec::new();

    for rec in records {
        if !rec.is_strings_folder {
            continue;
        }
        let Some((stem, lang, kind)) = parse_strings_filename(&rec.name) else {
            continue;
        };

        let raw_size = rec.size & 0x3FFF_FFFF;
        let toggle_comp = (rec.size & 0x4000_0000) != 0;
        let is_compressed = default_compressed ^ toggle_comp;
        if raw_size == 0 {
            continue;
        }

        f.seek(SeekFrom::Start(rec.offset as u64))?;
        let mut raw = vec![0u8; raw_size as usize];
        if f.read_exact(&mut raw).is_err() {
            continue;
        }

        let mut slice: &[u8] = &raw;
        if embed_filenames && !slice.is_empty() {
            let fn_len = slice[0] as usize;
            if 1 + fn_len <= slice.len() {
                slice = &slice[1 + fn_len..];
            }
        }

        let data: Vec<u8> = if is_compressed {
            if slice.len() < 4 {
                continue;
            }
            let expected_len = u32::from_le_bytes(slice[0..4].try_into()?) as usize;
            let comp_payload = &slice[4..];
            let mut dec = ZlibDecoder::new(comp_payload);
            let mut out = Vec::with_capacity(expected_len.min(32 * 1024 * 1024));
            if dec.read_to_end(&mut out).is_err() {
                continue;
            }
            out
        } else {
            slice.to_vec()
        };

        let parsed = parse_string_table_bytes(&data, kind);
        extracted.push((stem, lang, parsed));
    }

    Ok(extracted)
}

#[derive(Clone, Copy)]
enum StringsKind {
    Strings,
    LengthPrefixed, // .dlstrings, .ilstrings
}

fn parse_strings_filename(filename: &str) -> Option<(String, String, StringsKind)> {
    let base = filename
        .rsplit(&['/', '\\'][..])
        .next()
        .unwrap_or(filename)
        .to_ascii_lowercase();

    let (rest, kind) = if let Some(r) = base.strip_suffix(".strings") {
        (r, StringsKind::Strings)
    } else if let Some(r) = base.strip_suffix(".dlstrings") {
        (r, StringsKind::LengthPrefixed)
    } else if let Some(r) = base.strip_suffix(".ilstrings") {
        (r, StringsKind::LengthPrefixed)
    } else {
        return None;
    };

    let (stem, lang) = rest.rsplit_once('_')?;
    if stem.is_empty() || lang.is_empty() {
        return None;
    }
    Some((stem.to_string(), lang.to_string(), kind))
}

fn parse_string_table_bytes(data: &[u8], kind: StringsKind) -> HashMap<u32, String> {
    let mut map = HashMap::new();
    if data.len() < 8 {
        return map;
    }
    let count = u32::from_le_bytes(data[0..4].try_into().unwrap_or([0; 4])) as usize;
    let dir_bytes = count.saturating_mul(8);
    if 8 + dir_bytes > data.len() {
        return map;
    }
    let data_start = 8 + dir_bytes;

    for i in 0..count {
        let entry_off = 8 + i * 8;
        let str_id = u32::from_le_bytes(data[entry_off..entry_off + 4].try_into().unwrap());
        let rel_off = u32::from_le_bytes(data[entry_off + 4..entry_off + 8].try_into().unwrap()) as usize;
        let pos = data_start + rel_off;
        if pos >= data.len() {
            continue;
        }
        let raw_bytes: &[u8] = match kind {
            StringsKind::Strings => {
                let end = data[pos..]
                    .iter()
                    .position(|&b| b == 0)
                    .map(|p| pos + p)
                    .unwrap_or(data.len());
                &data[pos..end]
            }
            StringsKind::LengthPrefixed => {
                if pos + 4 > data.len() {
                    continue;
                }
                let slen = u32::from_le_bytes(data[pos..pos + 4].try_into().unwrap()) as usize;
                let s_start = pos + 4;
                let s_end = (s_start + slen).min(data.len());
                let slice = &data[s_start..s_end];
                slice.strip_suffix(&[0]).unwrap_or(slice)
            }
        };
        let text = decode_text(raw_bytes);
        if !text.is_empty() {
            map.insert(str_id, text);
        }
    }
    map
}

pub fn decode_text(bytes: &[u8]) -> String {
    let clean = bytes.split(|&b| b == 0).next().unwrap_or(bytes);
    if clean.is_empty() {
        return String::new();
    }
    if let Ok(s) = std::str::from_utf8(clean) {
        return s.trim().to_string();
    }
    let (cow, _, _) = WINDOWS_1251.decode(clean);
    cow.trim().to_string()
}

fn decode_bsa_name(bytes: &[u8]) -> String {
    let clean = bytes.split(|&b| b == 0).next().unwrap_or(bytes);
    String::from_utf8_lossy(clean).to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    #[test]
    fn loads_real_skyrim_bsa_strings() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let tables = load_all_bsa_strings(&data_dir);
        assert!(tables.bsas_scanned >= 5, "expected multiple BSAs");
        assert!(tables.entries_loaded > 50_000, "expected >50k BSA strings, got {}", tables.entries_loaded);
        assert!(tables.tables.contains_key("skyrim"), "expected skyrim strings table");
    }
}
