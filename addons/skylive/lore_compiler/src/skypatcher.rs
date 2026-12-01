use crate::types::canonicalize_plugin;
use encoding_rs::WINDOWS_1251;
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use walkdir::WalkDir;

#[derive(Debug, Clone)]
pub struct SkyPatcherNameOverride {
    pub plugin: String,
    pub local_id: u32,
    pub new_name: String,
}

pub fn load_skypatcher_overrides(game_data: &Path) -> HashMap<(String, u32), String> {
    let mut map = HashMap::new();
    let root = game_data.join("SKSE/Plugins/SkyPatcher/npc");
    if !root.exists() {
        return map;
    }

    let mut files: Vec<_> = WalkDir::new(&root)
        .into_iter()
        .filter_map(|e| e.ok())
        .filter(|e| {
            e.file_type().is_file()
                && e.path()
                    .extension()
                    .and_then(|s| s.to_str())
                    .map(|s| s.eq_ignore_ascii_case("ini"))
                    .unwrap_or(false)
        })
        .map(|e| e.into_path())
        .collect();

    // Load SkyrimNet_RuNames first, then SkyLive (so SkyLive migrant slot names win!)
    files.sort_by_key(|p| {
        let s = p.to_string_lossy().to_ascii_lowercase();
        let rank = if s.contains("skylive") { 1u8 } else { 0u8 };
        (rank, s)
    });

    for p in files {
        if let Ok(bytes) = fs::read(&p) {
            let text = match String::from_utf8(bytes) {
                Ok(t) => t,
                Err(e) => {
                    let (cow, _, _) = WINDOWS_1251.decode(e.as_bytes());
                    cow.into_owned()
                }
            };
            for ov in parse_skypatcher_ini_text(&text) {
                map.insert((ov.plugin, ov.local_id), ov.new_name);
            }
        }
    }
    map
}

pub fn parse_skypatcher_ini_text(text: &str) -> Vec<SkyPatcherNameOverride> {
    let mut out = Vec::new();
    for raw_line in text.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with(';') || line.starts_with('#') {
            continue;
        }
        let Some(npc_spec) = extract_between_markers(line, "filterByNpcs=", ":") else {
            continue;
        };
        let Some((plugin, local_id)) = extract_plugin_and_hex(line, "filterByNpcs=") else {
            continue;
        };
        let _ = npc_spec;
        let Some(name_start) = line.find("fullName=~") else {
            continue;
        };
        let rest = &line[name_start + "fullName=~".len()..];
        let Some(name_end) = rest.find('~') else {
            continue;
        };
        let new_name = rest[..name_end].trim();
        if !new_name.is_empty() {
            out.push(SkyPatcherNameOverride {
                plugin,
                local_id,
                new_name: new_name.to_string(),
            });
        }
    }
    out
}

fn extract_between_markers<'a>(line: &'a str, key: &str, end_char: &str) -> Option<&'a str> {
    let idx = line.find(key)?;
    let rest = &line[idx + key.len()..];
    let end = rest.find(end_char).unwrap_or(rest.len());
    Some(&rest[..end])
}

fn extract_plugin_and_hex(line: &str, key: &str) -> Option<(String, u32)> {
    let idx = line.find(key)?;
    let rest = &line[idx + key.len()..];
    let spec = rest.split(':').next()?;
    let (plugin_part, fid_part) = spec.split_once('|')?;
    let hex_str = fid_part
        .trim()
        .strip_prefix("0x")
        .or_else(|| fid_part.trim().strip_prefix("0X"))
        .unwrap_or(fid_part.trim());
    let local_id = u32::from_str_radix(hex_str, 16).ok()? & 0x00FF_FFFF;
    Some((canonicalize_plugin(plugin_part), local_id))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_skypatcher_filter_line() {
        let line = "filterByNpcs=SkyLiveSandbox.esp|000801:fullName=~Эйрик Железнорукий~";
        let ovs = parse_skypatcher_ini_text(line);
        assert_eq!(ovs.len(), 1);
        assert_eq!(ovs[0].plugin, "skylivesandbox.esp");
        assert_eq!(ovs[0].local_id, 0x000801);
        assert_eq!(ovs[0].new_name, "Эйрик Железнорукий");
    }
}
