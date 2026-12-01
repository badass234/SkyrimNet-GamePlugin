use clap::{Parser, Subcommand};
use serde_json::json;
use skylive_lorec::compiler::{build_workspace, validate_lore_workspace};
use skylive_lorec::dyn_registry::DynamicRegistry;
use skylive_lorec::graph_export::{export_dynamic_shard, export_world_graph};
use skylive_lorec::lifter::{lift_single_to_lore_path, lift_workspace};
use skylive_lorec::mcp_server::{serve_http, serve_stdio, LoreWorkspace, McpDispatcher};
use skylive_lorec::migrator::{migrate_layer, migrate_single_file};
use skylive_lorec::morphology_ru::MorphologyScanner;
use skylive_lorec::swarm_runner::{run_swarm, SwarmConfig};
use skylive_lorec::validator::{validate_workspace, LayerSelect};
use skylive_lorec::world_index::WorldIndex;
use std::collections::BTreeMap;
use std::io::Write;
use std::path::PathBuf;
use std::sync::{Arc, RwLock};
use std::time::Instant;

#[derive(Parser, Debug)]
#[command(
    name = "skylive-lorec",
    version,
    about = "SkyLive + SkyrimNet Deterministic Rust Lore Compiler, Migrator, MCP Server & Flash Swarm"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand, Debug)]
enum Commands {
    /// Build or refresh Data/SKSE/Plugins/SkyLive/data/lore_index.cache.json
    Index {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long)]
        force: bool,
    },
    /// Synchronize active contracts/rumors into dynamic_entities.json
    SyncDyn {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
    },
    /// Register a dynamic quest or item (dyn:quest:* / dyn:item:*)
    RegisterDyn {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long, value_parser = ["quest", "item"])]
        kind: String,
        #[arg(long)]
        id: String,
        #[arg(long)]
        name: String,
        #[arg(long, default_value = "Contract")]
        quest_type: String,
        #[arg(long, default_value = "Open")]
        status: String,
        #[arg(long)]
        giver_npc: Option<String>,
        #[arg(long)]
        target_npc: Option<String>,
        #[arg(long)]
        target_loc: Option<String>,
        #[arg(long)]
        prototype_item: Option<String>,
        #[arg(long)]
        owner_npc: Option<String>,
        #[arg(long)]
        source_quest: Option<String>,
        #[arg(long, default_value_t = 0)]
        reward_gold: u32,
        #[arg(long, default_value = "")]
        note: String,
    },
    /// Validate .prompt cards, world graph shards & dynamic entities (exits 0 iff 0 errors)
    Check {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long, default_value = "all")]
        layer: String,
        #[arg(long)]
        file: Option<PathBuf>,
        #[arg(long, default_value = "auto")]
        mode: String,
        #[arg(long, default_value = "text")]
        format: String,
    },
    /// Export deterministic object graph shards (npcs, locs, factions, quests, items, dynamic, manifest)
    BuildGraph {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
    },
    /// Lift existing .prompt cards into structured object-oriented .lore sources
    Lift {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long, default_value = "all")]
        layer: String,
        #[arg(long)]
        file: Option<PathBuf>,
        #[arg(long)]
        target_lore: Option<PathBuf>,
    },
    /// Export v3 world object graph and validate all .prompt targets
    Build {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long, default_value = "all")]
        layer: String,
        #[arg(long)]
        file: Option<PathBuf>,
    },
    /// Deterministically bind Owner headers, upgrade 4E 211 court/dead refs, and convert cards to v3 obj\* .prompt calls
    Migrate {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long, default_value = "all")]
        layer: String,
        #[arg(long)]
        file: Option<PathBuf>,
    },
    /// Launch MCP JSON-RPC 2.0 server (--stdio or --http 127.0.0.1:18890)
    Mcp {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long)]
        stdio: bool,
        #[arg(long)]
        http: Option<String>,
    },
    /// Run parallel LLM repair swarm using MCP tools against failing cards
    Swarm {
        #[arg(long, default_value = "Data")]
        game_data: PathBuf,
        #[arg(long, default_value = "all")]
        layer: String,
        #[arg(long, default_value = "deepseek/deepseek-v4.1-flash")]
        model: String,
        #[arg(long, default_value_t = 16)]
        workers: usize,
        #[arg(long, default_value_t = 3)]
        max_rounds: usize,
        #[arg(long, default_value = "https://openrouter.ai/api/v1/chat/completions")]
        api_url: String,
    },
}

fn main() -> anyhow::Result<()> {
    let cli = Cli::parse();
    match cli.command {
        Commands::Index { game_data, force } => {
            let t0 = Instant::now();
            let idx = WorldIndex::load_or_build(&game_data, force)?;
            let dt = t0.elapsed().as_secs_f64();
            println!(
                "{}",
                serde_json::to_string_pretty(&json!({
                    "cache_hit": idx.cache_hit,
                    "entities": idx.entities.len(),
                    "hold_courts": idx.hold_courts.len(),
                    "replacements": idx.stock_to_replacement.len(),
                    "dyn_quests": idx.dyn_registry.quests.len(),
                    "dyn_items": idx.dyn_registry.items.len(),
                    "elapsed_sec": (dt * 1000.0).round() / 1000.0,
                }))?
            );
        }
        Commands::SyncDyn { game_data } => {
            let mut idx = WorldIndex::load_or_build(&game_data, false)?;
            let mut reg = DynamicRegistry::load(&game_data)?;
            let synced = reg.sync_from_skylive(&game_data, &idx.terrain_to_loc)?;
            let path = reg.save_atomic(&game_data)?;
            idx.dyn_registry = reg.clone();
            let dyn_exported = export_dynamic_shard(&game_data, &idx)?;
            println!(
                "{}",
                json!({
                    "synced": synced,
                    "quests": reg.quests.len(),
                    "items": reg.items.len(),
                    "dynamic_shard_entries": dyn_exported,
                    "path": path.to_string_lossy(),
                })
            );
        }
        Commands::RegisterDyn {
            game_data,
            kind,
            id,
            name,
            quest_type,
            status,
            giver_npc,
            target_npc,
            target_loc,
            prototype_item,
            owner_npc,
            source_quest,
            reward_gold,
            note,
        } => {
            let mut idx = WorldIndex::load_or_build(&game_data, false)?;
            let mut reg = DynamicRegistry::load(&game_data)?;
            let out = if kind == "quest" {
                reg.register_dynamic_quest(
                    &id,
                    &name,
                    &quest_type,
                    &status,
                    giver_npc.as_deref(),
                    target_npc.as_deref(),
                    target_loc.as_deref(),
                    reward_gold,
                    &idx.entities,
                )?
                .to_json()
            } else {
                reg.register_dynamic_item(
                    &id,
                    &name,
                    prototype_item.as_deref(),
                    owner_npc.as_deref(),
                    target_loc.as_deref(),
                    source_quest.as_deref(),
                    &note,
                    &idx.entities,
                )?
                .to_json()
            };
            reg.save_atomic(&game_data)?;
            idx.dyn_registry = reg;
            let _ = export_dynamic_shard(&game_data, &idx);
            println!("{}", serde_json::to_string_pretty(&out)?);
        }
        Commands::BuildGraph { game_data } => {
            let t0 = Instant::now();
            let idx = WorldIndex::load_or_build(&game_data, false)?;
            let rep = export_world_graph(&game_data, &idx, None)?;
            let dt = t0.elapsed().as_secs_f64();
            println!(
                "{}",
                serde_json::to_string_pretty(&json!({
                    "npcs": rep.npcs,
                    "locs": rep.locs,
                    "factions": rep.factions,
                    "quests": rep.quests,
                    "items": rep.items,
                    "dynamic": rep.dynamic,
                    "edges_checked": rep.edges_checked,
                    "dangling_edges": rep.dangling_edges,
                    "missing_referenced_ids": rep.missing_referenced_ids,
                    "world_dir": rep.world_dir.to_string_lossy(),
                    "elapsed_sec": (dt * 1000.0).round() / 1000.0,
                }))?
            );
            if rep.dangling_edges > 0 {
                std::process::exit(1);
            }
        }
        Commands::Check {
            game_data,
            layer,
            file,
            mode,
            format,
        } => {
            let t0 = Instant::now();
            let idx = WorldIndex::load_or_build(&game_data, false)?;
            let scanner = MorphologyScanner::build(&idx);
            let sel = LayerSelect::from_str(&layer);
            let use_lore = mode.trim().eq_ignore_ascii_case("lore");
            let diags = if use_lore {
                let verify_compiled = !mode.eq_ignore_ascii_case("lore");
                validate_lore_workspace(
                    &game_data,
                    &idx,
                    &scanner,
                    sel,
                    file.as_deref(),
                    verify_compiled,
                )
            } else {
                validate_workspace(&game_data, &idx, &scanner, sel, file.as_deref())
            };
            let dt = t0.elapsed().as_secs_f64();

            let mut by_code: BTreeMap<String, usize> = BTreeMap::new();
            let mut failing_files: BTreeMap<String, usize> = BTreeMap::new();
            for d in &diags {
                *by_code.entry(d.code.clone()).or_insert(0) += 1;
                *failing_files.entry(d.file.clone()).or_insert(0) += 1;
            }

            if format.eq_ignore_ascii_case("json") {
                let sample: Vec<_> = diags.iter().take(200).map(|d| d.to_json()).collect();
                let payload = serde_json::to_string_pretty(&json!({
                    "mode": if use_lore { "lore" } else { "prompt" },
                    "error_count": diags.len(),
                    "failing_file_count": failing_files.len(),
                    "by_code": by_code,
                    "elapsed_sec": (dt * 1000.0).round() / 1000.0,
                    "diagnostics": sample,
                }))?;
                let _ = writeln!(std::io::stdout(), "{payload}");
            } else {
                let _ = writeln!(
                    std::io::stdout(),
                    "skylive-lorec check ({}): {} errors across {} files ({:.3}s)",
                    if use_lore { "lore" } else { "prompt" },
                    diags.len(),
                    failing_files.len(),
                    dt
                );
                for (c, n) in &by_code {
                    let _ = writeln!(std::io::stdout(), "  {c}: {n}");
                }
                for d in diags.iter().take(30) {
                    let _ = writeln!(
                        std::io::stdout(),
                        "  [{}] {}:{} ({}) - {}",
                        d.code,
                        d.file,
                        d.line,
                        d.block,
                        d.message
                    );
                }
            }
            if !diags.is_empty() {
                std::process::exit(1);
            }
        }
        Commands::Lift {
            game_data,
            layer,
            file,
            target_lore,
        } => {
            let t0 = Instant::now();
            let idx = WorldIndex::load_or_build(&game_data, false)?;
            let scanner = MorphologyScanner::build(&idx);
            if let (Some(sf), Some(tl)) = (file.as_ref(), target_lore.as_ref()) {
                let lyr = if sf.to_string_lossy().contains("overlay") {
                    "overlay"
                } else {
                    "worldgen"
                };
                let errs = lift_single_to_lore_path(&game_data, sf, tl, lyr, &idx, &scanner)?;
                let dt = t0.elapsed().as_secs_f64();
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "files_scanned": 1,
                        "files_written": 1,
                        "remaining_errors": errs,
                        "elapsed_sec": (dt * 1000.0).round() / 1000.0,
                    }))?
                );
            } else {
                let rep = lift_workspace(
                    &game_data,
                    &idx,
                    &scanner,
                    LayerSelect::from_str(&layer),
                    file.as_deref(),
                )?;
                let dt = t0.elapsed().as_secs_f64();
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "files_scanned": rep.files_scanned,
                        "files_written": rep.files_written,
                        "unchanged": rep.unchanged,
                        "remaining_errors": rep.remaining_errors,
                        "elapsed_sec": (dt * 1000.0).round() / 1000.0,
                    }))?
                );
            }
        }
        Commands::Build {
            game_data,
            layer,
            file,
        } => {
            let t0 = Instant::now();
            let idx = WorldIndex::load_or_build(&game_data, false)?;
            let scanner = MorphologyScanner::build(&idx);
            let rep = build_workspace(
                &game_data,
                &idx,
                &scanner,
                LayerSelect::from_str(&layer),
                file.as_deref(),
            )?;
            let dt = t0.elapsed().as_secs_f64();
            println!(
                "{}",
                serde_json::to_string_pretty(&json!({
                    "files_scanned": rep.files_scanned,
                    "files_written": rep.files_written,
                    "unchanged": rep.unchanged,
                    "failing_files": rep.failing_files,
                    "error_count": rep.error_count,
                    "elapsed_sec": (dt * 1000.0).round() / 1000.0,
                }))?
            );
            if rep.error_count > 0 {
                std::process::exit(1);
            }
        }
        Commands::Migrate {
            game_data,
            layer,
            file,
        } => {
            let t0 = Instant::now();
            let idx = WorldIndex::load_or_build(&game_data, false)?;
            let scanner = MorphologyScanner::build(&idx);
            let rep = if let Some(sf) = file {
                migrate_single_file(&game_data, &idx, &scanner, &sf)?
            } else {
                migrate_layer(&game_data, &idx, &scanner, LayerSelect::from_str(&layer))?
            };
            let dt = t0.elapsed().as_secs_f64();
            println!(
                "{}",
                serde_json::to_string_pretty(&json!({
                    "files_scanned": rep.files_scanned,
                    "files_modified": rep.files_modified,
                    "headers_bound": rep.headers_bound,
                    "tags_inserted": rep.tags_inserted,
                    "dead_or_retired_fixed": rep.dead_or_retired_fixed,
                    "remaining_errors": rep.remaining_errors,
                    "elapsed_sec": (dt * 1000.0).round() / 1000.0,
                }))?
            );
        }
        Commands::Mcp {
            game_data,
            stdio,
            http,
        } => {
            let ws = Arc::new(RwLock::new(LoreWorkspace::load(&game_data, false)?));
            let dispatcher = McpDispatcher::new(ws);
            if let Some(addr) = http {
                serve_http(dispatcher, &addr)?;
            } else if stdio {
                serve_stdio(&dispatcher)?;
            } else {
                serve_stdio(&dispatcher)?;
            }
        }
        Commands::Swarm {
            game_data,
            layer,
            model,
            workers,
            max_rounds,
            api_url,
        } => {
            let ws = Arc::new(RwLock::new(LoreWorkspace::load(&game_data, false)?));
            let dispatcher = McpDispatcher::new(ws);
            let rep = run_swarm(
                &dispatcher,
                SwarmConfig {
                    model,
                    api_url,
                    api_key: None,
                    workers,
                    max_rounds,
                    layer: LayerSelect::from_str(&layer),
                },
            )?;
            println!(
                "{}",
                serde_json::to_string_pretty(&json!({
                    "total_initial_failing": rep.total_initial_failing,
                    "repaired_cards": rep.repaired_cards,
                    "quarantined_count": rep.quarantined_cards.len(),
                }))?
            );
            if !rep.quarantined_cards.is_empty() {
                std::process::exit(1);
            }
        }
    }
    Ok(())
}
