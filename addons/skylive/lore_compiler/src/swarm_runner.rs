use crate::graph_export::export_world_graph;
use crate::mcp_server::McpDispatcher;
use crate::validator::{validate_workspace, LayerSelect};
use anyhow::{bail, Result};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::fs;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone)]
pub struct SwarmConfig {
    pub model: String,
    pub api_url: String,
    pub api_key: Option<String>,
    pub workers: usize,
    pub max_rounds: usize,
    pub layer: LayerSelect,
}

#[derive(Debug, Default)]
pub struct SwarmReport {
    pub total_initial_failing: usize,
    pub repaired_cards: usize,
    pub quarantined_cards: Vec<Value>,
}

pub fn load_openrouter_api_key(game_data: &Path) -> Option<String> {
    if let Ok(v) = std::env::var("OPENROUTER_API_KEY") {
        let t = v.trim().to_string();
        if !t.is_empty() {
            return Some(t);
        }
    }

    for rel in [
        "SKSE/Plugins/SkyrimNet/config/OpenRouter.yaml",
        "SKSE/Plugins/SkyrimNet/config/Providers.yaml",
    ] {
        let p = game_data.join(rel);
        if let Ok(txt) = fs::read_to_string(p) {
            let mut in_openrouter_section = false;
            for line in txt.lines() {
                let trimmed = line.trim();
                if trimmed == "openrouter:" || trimmed == "id: openrouter" {
                    in_openrouter_section = true;
                    continue;
                }
                if trimmed.starts_with("- id:") && trimmed != "- id: openrouter" {
                    in_openrouter_section = false;
                }
                if in_openrouter_section {
                    if let Some(raw) = trimmed.strip_prefix("api_key:") {
                        let clean = raw
                            .trim()
                            .trim_matches('"')
                            .trim_matches('\'')
                            .to_string();
                        if !clean.is_empty() && clean != "~" && clean != "null" {
                            return Some(clean);
                        }
                    }
                }
            }
        }
    }
    None
}

pub fn run_swarm(mcp: &McpDispatcher, cfg: SwarmConfig) -> Result<SwarmReport> {
    let api_key = match cfg.api_key.clone() {
        Some(k) if !k.trim().is_empty() => k,
        _ => load_openrouter_api_key(&mcp.workspace.read().unwrap().game_data)
            .ok_or_else(|| anyhow::anyhow!("OpenRouter API key not found (set OPENROUTER_API_KEY or configure Providers.yaml)"))?,
    };

    let failing_resp = mcp.call_tool_json(
        "lore_list_failing_cards",
        &json!({ "layer": match cfg.layer {
            LayerSelect::Overlay => "overlay",
            LayerSelect::Worldgen => "worldgen",
            LayerSelect::All => "all",
        }, "limit": 500 }),
    )?;

    let card_files: Vec<String> = failing_resp
        .get("cards")
        .and_then(|x| x.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|c| c.get("file").and_then(|f| f.as_str()).map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    let mut report = SwarmReport {
        total_initial_failing: card_files.len(),
        ..Default::default()
    };
    if card_files.is_empty() {
        return Ok(report);
    }

    let queue = Arc::new(Mutex::new(VecDeque::from(card_files)));
    let repaired_cnt = Arc::new(Mutex::new(0usize));
    let quarantined = Arc::new(Mutex::new(Vec::<Value>::new()));
    let worker_count = cfg.workers.max(1).min(32);

    let tools_openai: Vec<Value> = McpDispatcher::tools_schema()
        .into_iter()
        .filter(|t| t["name"].as_str() != Some("lore_list_failing_cards"))
        .map(|t| {
            json!({
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                }
            })
        })
        .collect();

    let game_data_root = mcp.workspace.read().unwrap().game_data.clone();
    if let Ok(ws) = mcp.workspace.read() {
        let _ = export_world_graph(&game_data_root, &ws.index, None);
    }

    let mut handles = Vec::new();
    for _ in 0..worker_count {
        let q = Arc::clone(&queue);
        let rep_c = Arc::clone(&repaired_cnt);
        let quar = Arc::clone(&quarantined);
        let disp = mcp.clone();
        let tools = tools_openai.clone();
        let api_url = cfg.api_url.clone();
        let model = cfg.model.clone();
        let key = api_key.clone();
        let max_rounds = cfg.max_rounds.max(1);

        handles.push(thread::spawn(move || {
            let agent = ureq::Agent::config_builder()
                .timeout_global(Some(Duration::from_secs(60)))
                .build()
                .new_agent();

            loop {
                let file = {
                    let mut lock = q.lock().unwrap();
                    lock.pop_front()
                };
                let Some(card_file) = file else { break };

                match repair_single_card_via_mcp(
                    &agent,
                    &api_url,
                    &key,
                    &model,
                    &disp,
                    &tools,
                    &card_file,
                    max_rounds,
                ) {
                    Ok(true) => {
                        *rep_c.lock().unwrap() += 1;
                    }
                    Ok(false) => {
                        let snapshot = disp
                            .call_tool_json("lore_get_card", &json!({ "file": card_file }))
                            .unwrap_or_else(|_| json!({ "file": card_file }));
                        quar.lock().unwrap().push(json!({
                            "file": card_file,
                            "reason": "still_failing_after_max_rounds",
                            "diagnostics": snapshot["diagnostics"],
                        }));
                    }
                    Err(e) => {
                        quar.lock().unwrap().push(json!({
                            "file": card_file,
                            "reason": format!("swarm_error: {e}"),
                        }));
                    }
                }
            }
        }));
    }

    for h in handles {
        let _ = h.join();
    }

    report.repaired_cards = *repaired_cnt.lock().unwrap();
    report.quarantined_cards = quarantined.lock().unwrap().clone();

    // Refresh world shards after parallel patches, then validate workspace
    let game_data = mcp.workspace.read().unwrap().game_data.clone();
    let ws = mcp.workspace.read().unwrap();
    let _ = export_world_graph(&game_data, &ws.index, None);
    let final_diags = validate_workspace(&ws.game_data, &ws.index, &ws.scanner, cfg.layer, None);
    drop(ws);
    if !final_diags.is_empty() || !report.quarantined_cards.is_empty() {
        let qpath = game_data.join("SKSE/Plugins/SkyLive/data/lore_quarantine_report.json");
        if let Some(p) = qpath.parent() {
            let _ = fs::create_dir_all(p);
        }
        let body = json!({
            "model": cfg.model,
            "initial_failing_cards": report.total_initial_failing,
            "repaired_cards": report.repaired_cards,
            "quarantined": report.quarantined_cards,
        });
        let _ = fs::write(qpath, serde_json::to_string_pretty(&body).unwrap_or_default());
    }

    Ok(report)
}

#[allow(clippy::too_many_arguments)]
fn repair_single_card_via_mcp(
    agent: &ureq::Agent,
    api_url: &str,
    api_key: &str,
    model: &str,
    mcp: &McpDispatcher,
    tools_openai: &[Value],
    card_file: &str,
    max_rounds: usize,
) -> Result<bool> {
    let sys_prompt = concat!(
        "You are a deterministic SkyrimNet/SkyLive v3 strict object-to-object lore repair worker connected to MCP compiler tools.\n",
        "Rules:\n",
        "1. NEVER invent FormIDs or entity names from memory.\n",
        "2. Always inspect the `.prompt` card with `lore_get_card`, resolve 4E 211 hold courts via `lore_get_hold_court`, ",
        "find real NPCs/locations/factions/quests/items via `lore_search_entities`.\n",
        "3. Replace EVERY bare entity/location/faction/quest/item mention in prose with an exact Inja object call: ",
        "`{{ render_template(\"obj\\\\ref\", {\"id\": \"<kind>:<plugin>:0x<HEX>\", \"case\": \"nom|gen|dat|acc|ins|pre|poss\", \"part\": \"first\", \"lang\": \"en\", \"tense\": \"past\"}) }}` ",
        "(omit default \"case\":\"nom\" and \"lang\":\"ru\"; include \"lang\":\"en\" on English overlay cards; add \"tense\":\"past\" for deceased or 4E 201 replaced NPCs).\n",
        "4. Express relationships cleanly using `{{ render_template(\"obj\\\\rel\", {\"to\": \"npc:...\", \"relation\": \"...\", \"tense\": \"past\"}) }}` ",
        "and dynamic contracts using `{{ render_template(\"obj\\\\quest\", {\"id\": \"dyn:quest:...\"}) }}`.\n",
        "5. NEVER write legacy `{# npc:... #}`, `{# loc:... #}`, `{# fact:... #}`, `{# quest:... #}`, `{# item:... #}`, or `{# dyn:... #}` comments. Preserve original card language and `{% block ... %}...{% endblock %}` structure.\n",
        "6. Commit changes ONLY via `lore_apply_card_patch` until it returns `committed: true, error_count: 0`."
    );

    for _round in 0..max_rounds {
        let card_state = mcp.call_tool_json("lore_get_card", &json!({ "file": card_file }))?;
        if card_state["error_count"].as_u64() == Some(0) {
            return Ok(true);
        }

        let mut messages = vec![
            json!({ "role": "system", "content": sys_prompt }),
            json!({
                "role": "user",
                "content": format!(
                    "Fix all compiler errors in card `{}` and commit with `lore_apply_card_patch` until error_count == 0.\nCurrent card & diagnostics:\n{}",
                    card_file,
                    serde_json::to_string_pretty(&card_state).unwrap_or_default()
                )
            }),
        ];

        for _step in 0..10 {
            let payload = json!({
                "model": model,
                "temperature": 0.1,
                "max_tokens": 4096,
                "messages": messages,
                "tools": tools_openai,
                "tool_choice": "auto",
            });

            let body_bytes = serde_json::to_vec(&payload)?;
            let mut resp = agent
                .post(api_url)
                .header("Authorization", &format!("Bearer {api_key}"))
                .header("Content-Type", "application/json")
                .send(&body_bytes[..])
                .map_err(|e| anyhow::anyhow!("HTTP request failed: {e}"))?;

            let resp_text = resp
                .body_mut()
                .read_to_string()
                .map_err(|e| anyhow::anyhow!("Failed reading LLM response body: {e}"))?;
            let resp_json: Value = serde_json::from_str(&resp_text)
                .map_err(|e| anyhow::anyhow!("Invalid JSON response from LLM: {e}"))?;

            if let Some(err) = resp_json.get("error") {
                bail!("OpenRouter API returned error: {err}");
            }

            let Some(msg) = resp_json
                .get("choices")
                .and_then(|c| c.get(0))
                .and_then(|c| c.get("message"))
            else {
                bail!("Missing choices[0].message in response");
            };

            messages.push(msg.clone());

            let Some(tool_calls) = msg.get("tool_calls").and_then(|x| x.as_array()) else {
                // Model responded without tool call; check if card was already fixed
                let recheck = mcp.call_tool_json("lore_get_card", &json!({ "file": card_file }))?;
                if recheck["error_count"].as_u64() == Some(0) {
                    return Ok(true);
                }
                break;
            };
            if tool_calls.is_empty() {
                break;
            }

            let mut committed_ok = false;
            for tc in tool_calls {
                let tc_id = tc.get("id").and_then(|x| x.as_str()).unwrap_or("tc_0");
                let fname = tc
                    .get("function")
                    .and_then(|f| f.get("name"))
                    .and_then(|x| x.as_str())
                    .unwrap_or("");
                let raw_args = tc
                    .get("function")
                    .and_then(|f| f.get("arguments"))
                    .and_then(|x| x.as_str())
                    .unwrap_or("{}");
                let args_val: Value = serde_json::from_str(raw_args).unwrap_or_else(|_| json!({}));

                let tool_out = match mcp.call_tool_json(fname, &args_val) {
                    Ok(v) => {
                        if fname == "lore_apply_card_patch"
                            && v.get("committed").and_then(|b| b.as_bool()) == Some(true)
                        {
                            committed_ok = true;
                        }
                        v
                    }
                    Err(e) => json!({ "error": e.to_string() }),
                };

                messages.push(json!({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": serde_json::to_string(&tool_out).unwrap_or_default(),
                }));
            }

            if committed_ok {
                return Ok(true);
            }
        }
    }

    let final_state = mcp.call_tool_json("lore_get_card", &json!({ "file": card_file }))?;
    Ok(final_state["error_count"].as_u64() == Some(0))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mcp_server::LoreWorkspace;
    use crate::morphology_ru::MorphologyScanner;
    use crate::world_index::WorldIndex;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpListener;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::RwLock;

    #[test]
    fn swarm_runner_tool_calls_mock_flash_to_zero_errors() {
        let tmp = std::env::temp_dir().join("skylive_lorec_swarm_test");
        let _ = fs::remove_dir_all(&tmp);
        let chars_dir = tmp.join("SKSE/Plugins/SkyrimNet/overlay/prompts/characters");
        fs::create_dir_all(&chars_dir).unwrap();
        let bad_card = chars_dir.join("swarm_test.prompt");
        fs::write(
            &bad_card,
            "{#- SkyLive LoreObject Owner=npc:skylivesandbox.esp:0x00114A -#}\n{% block summary %}Направлен к несуществующему ярлу Выдуманному ({{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skyrim.esm:0x013BBD\"}) }}) в Вайтран.{% endblock %}\n",
        )
        .unwrap();

        let real_data = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let mut idx = WorldIndex::load_or_build(&real_data, false).unwrap();
        idx.game_data = tmp.clone();
        export_world_graph(&tmp, &idx, None).unwrap();
        let scanner = MorphologyScanner::build(&idx);
        let ws = Arc::new(RwLock::new(LoreWorkspace {
            game_data: tmp.clone(),
            index: idx,
            scanner,
        }));
        let mcp = McpDispatcher::new(ws);

        // Local mock OpenRouter server simulating deepseek-v4.1-flash calling MCP tools in sequence
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let turn_counter = Arc::new(AtomicUsize::new(0));
        let tc = Arc::clone(&turn_counter);

        let srv = thread::spawn(move || {
            for stream in listener.incoming().take(3) {
                let mut stream = stream.unwrap();
                let mut rdr = BufReader::new(stream.try_clone().unwrap());
                let mut content_len = 0usize;
                loop {
                    let mut l = String::new();
                    if rdr.read_line(&mut l).unwrap() == 0 || l == "\r\n" {
                        break;
                    }
                    if let Some((k, v)) = l.split_once(':') {
                        if k.trim().eq_ignore_ascii_case("content-length") {
                            content_len = v.trim().parse().unwrap_or(0);
                        }
                    }
                }
                let mut body = vec![0u8; content_len];
                rdr.read_exact(&mut body).unwrap();

                let step = tc.fetch_add(1, Ordering::SeqCst);
                let msg = match step {
                    0 => json!({
                        "role": "assistant",
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "lore_get_hold_court",
                                "arguments": r#"{"hold":"Вайтран"}"#
                            }
                        }]
                    }),
                    1 => json!({
                        "role": "assistant",
                        "tool_calls": [{
                            "id": "call_2",
                            "type": "function",
                            "function": {
                                "name": "lore_check_block",
                                "arguments": json!({
                                    "owner_id": "npc:skylivesandbox.esp:0x00114A",
                                    "block_name": "summary",
                                    "text": "Направлен к {{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skylivesandbox.esp:0x00114D\", \"case\": \"dat\"}) }} в {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A56\", \"case\": \"acc\"}) }}."
                                }).to_string()
                            }
                        }]
                    }),
                    _ => json!({
                        "role": "assistant",
                        "tool_calls": [{
                            "id": "call_3",
                            "type": "function",
                            "function": {
                                "name": "lore_apply_card_patch",
                                "arguments": json!({
                                    "file": "SKSE/Plugins/SkyrimNet/overlay/prompts/characters/swarm_test.prompt",
                                    "patched_blocks": {
                                        "summary": "Направлен к {{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skylivesandbox.esp:0x00114D\", \"case\": \"dat\"}) }} в {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A56\", \"case\": \"acc\"}) }}."
                                    }
                                }).to_string()
                            }
                        }]
                    }),
                };
                let resp_str = json!({ "choices": [{ "message": msg }] }).to_string();
                let http_resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    resp_str.len(),
                    resp_str
                );
                stream.write_all(http_resp.as_bytes()).unwrap();
            }
        });

        let report = run_swarm(
            &mcp,
            SwarmConfig {
                model: "deepseek/deepseek-v4.1-flash".to_string(),
                api_url: format!("http://{addr}/v1/chat/completions"),
                api_key: Some("mock-key".to_string()),
                workers: 1,
                max_rounds: 1,
                layer: LayerSelect::Overlay,
            },
        )
        .unwrap();

        let _ = srv.join();
        assert_eq!(report.total_initial_failing, 1);
        assert_eq!(report.repaired_cards, 1);
        assert!(report.quarantined_cards.is_empty());

        let after = mcp
            .call_tool_json(
                "lore_get_card",
                &json!({"file": "SKSE/Plugins/SkyrimNet/overlay/prompts/characters/swarm_test.prompt"}),
            )
            .unwrap();
        assert_eq!(after["error_count"].as_u64(), Some(0));

        let _ = fs::remove_dir_all(&tmp);
    }
}
