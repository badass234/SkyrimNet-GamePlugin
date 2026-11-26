#include "skylive/simulation.hpp"

#include <chrono>
#include <filesystem>
#include <format>
#include <iostream>
#include <string>
#include <string_view>

namespace {

void print_usage() {
    std::cout << "SkyLive CLI\n"
              << "Usage:\n"
              << "  skylive_cli worldgen --data-dir <dir> --config-dir <dir> [--years 2] [--seed 2026] --out-dir <dir>\n"
              << "  skylive_cli inspect --state <file.sklv> [--terrain <id>] [--npc <edid_or_name>] [--tasks]\n";
}

std::string get_arg(int argc, char** argv, std::string_view flag, std::string_view fallback = "") {
    for (int i = 2; i + 1 < argc; ++i) {
        if (argv[i] == flag) return argv[i + 1];
    }
    return std::string(fallback);
}

bool has_flag(int argc, char** argv, std::string_view flag) {
    for (int i = 2; i < argc; ++i) {
        if (argv[i] == flag) return true;
    }
    return false;
}

int cmd_worldgen(int argc, char** argv) {
    std::string data_dir = get_arg(argc, argv, "--data-dir", "src/skylive/data");
    std::string config_dir = get_arg(argc, argv, "--config-dir", "src/skylive/configs");
    std::string out_dir = get_arg(argc, argv, "--out-dir", "src/skylive/output");
    uint32_t years = static_cast<uint32_t>(std::stoul(get_arg(argc, argv, "--years", "2")));
    uint64_t seed = std::stoull(get_arg(argc, argv, "--seed", "2026"));

    std::filesystem::create_directories(out_dir);

    auto t0 = std::chrono::steady_clock::now();
    skylive::SkyLiveWorld world;
    world.load_from_files(data_dir, config_dir, seed);
    auto t1 = std::chrono::steady_clock::now();
    world.run_worldgen(years, seed);
    auto t2 = std::chrono::steady_clock::now();

    const double load_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
    const double sim_ms = std::chrono::duration<double, std::milli>(t2 - t1).count();
    const double tps = sim_ms > 0.0 ? (static_cast<double>(world.current_tick()) / (sim_ms / 1000.0)) : 0.0;

    auto st = world.compute_stats();
    const auto out_path = std::filesystem::path(out_dir);
    world.export_chronicle_markdown((out_path / "chronicle_ru.md").string());
    world.export_snapshot_json((out_path / "worldgen_snapshot.json").string());
    world.save_binary((out_path / "worldgen_state.sklv").string());

    std::cout << std::format("SkyLive World-Gen complete ({} years / {} ticks)\n", years, world.current_tick());
    std::cout << std::format("  Date reached        : {}\n", world.current_date().format_ru());
    std::cout << std::format("  Load / Sim time     : {:.1f} ms / {:.1f} ms ({:.0f} ticks/s)\n", load_ms, sim_ms, tps);
    std::cout << std::format("  Named NPCs          : initial={}, final={}, baseline_deaths={} ({:.1f}%)\n",
                             st.initial_living_named, st.final_living_named, st.baseline_deaths,
                             st.initial_living_named ? 100.0 * st.baseline_deaths / st.initial_living_named : 0.0);
    std::cout << std::format("  Migrants arrived    : {} (migrant_deaths={})\n", st.total_migrants_arrived, st.migrant_deaths);
    std::cout << std::format("  Battles / DragonRaid: {} / {}\n", st.battles_fought, st.dragon_raids);
    std::cout << std::format("  Contracts done/fail : {} / {}\n", st.completed_tasks, st.failed_tasks);
    std::cout << std::format("  Successions/Captures: {} / {}\n", st.role_successions, st.terrain_captures);
    std::cout << std::format("  Debts/Feuds/Rumors  : {} / {} / {}\n", st.active_debts, st.active_blood_feuds, st.active_rumors);
    std::cout << "  Outputs written to  : " << out_dir << "\n";
    return 0;
}

int cmd_inspect(int argc, char** argv) {
    std::string state_path = get_arg(argc, argv, "--state");
    if (state_path.empty()) {
        std::cerr << "Error: --state <file.sklv> is required\n";
        return 2;
    }

    skylive::SkyLiveWorld world;
    world.load_binary(state_path);
    auto st = world.compute_stats();
    std::cout << std::format("SkyLive State: {} | tick={} | living={} | tasks_done={}\n",
                             world.current_date().format_ru(), world.current_tick(),
                             st.final_living_named, st.completed_tasks);

    std::string terr_q = get_arg(argc, argv, "--terrain");
    if (!terr_q.empty()) {
        int32_t idx = world.find_terrain_index(terr_q);
        if (idx < 0) {
            std::cerr << "Terrain not found: " << terr_q << "\n";
            return 1;
        }
        const auto& t = world.terrains()[static_cast<size_t>(idx)];
        std::cout << std::format("\n[Terrain] {} ({}) | type={} | owner={} | prosperity={} | food={} | goods={} | gold={} | vacancies={}\n",
                                 t.name_ru, t.id, skylive::to_string(t.type),
                                 world.factions().get(t.owner_faction_idx).name_ru,
                                 t.prosperity, t.food_stock, t.goods_stock, t.treasury_gold, t.total_vacancies());
        for (const auto& rs : t.role_slots) {
            std::cout << std::format("  slot {:14s}: {}/{}\n", skylive::to_string(rs.role), rs.holder_uids.size(), rs.capacity);
        }
        std::cout << "  Tavern rumors (" << t.local_rumors.size() << "):\n";
        for (const auto& r : t.local_rumors) {
            std::cout << "    - " << r.summary_ru << "\n";
        }
    }

    std::string npc_q = get_arg(argc, argv, "--npc");
    if (!npc_q.empty()) {
        const auto* n = world.find_npc_by_edid_or_name(npc_q);
        if (!n) {
            std::cerr << "NPC not found: " << npc_q << "\n";
            return 1;
        }
        std::cout << std::format("\n[NPC #{}] {} ({} / {}) | {} | alive={} | lvl={} (xp={}) | gear=T{} | gold={} | debt={} | fame={} | kills={}\n",
                                 n->uid, n->name_ru, n->editor_id, n->form_key,
                                 skylive::to_ru_string(n->role), n->alive, n->level, n->xp, n->gear_tier,
                                 n->gold, n->debt_gold, n->fame, n->kills);
        if (n->current_terrain_idx < world.terrains().size()) {
            std::cout << "  Location: " << world.terrains()[n->current_terrain_idx].name_ru << "\n";
        }
        if (!n->alive) {
            std::cout << "  Death: " << n->death_info.killer_desc_ru << "\n";
        }
        for (const auto& le : n->life_events) {
            std::cout << "  * " << le.text_ru << "\n";
        }
    }

    if (has_flag(argc, argv, "--tasks")) {
        auto open = world.task_board().list_open_tasks(-1);
        std::cout << std::format("\n[WorldTasks] Open={} | TotalCompleted={} | TotalFailed={}\n",
                                 open.size(), world.task_board().total_completed(), world.task_board().total_failed());
        for (size_t i = 0; i < std::min<size_t>(15, open.size()); ++i) {
            const auto* t = open[i];
            std::cout << std::format("  #{} [{}] {} — награда {} зол. ({} -> {})\n",
                                     t->id, skylive::to_string(t->type), t->title_ru, t->reward_gold,
                                     world.terrains()[t->issuer_terrain_idx].name_ru,
                                     world.terrains()[t->target_terrain_idx].name_ru);
        }
    }
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        print_usage();
        return 1;
    }
    try {
        std::string_view cmd = argv[1];
        if (cmd == "worldgen") return cmd_worldgen(argc, argv);
        if (cmd == "inspect") return cmd_inspect(argc, argv);
        print_usage();
        return 1;
    } catch (const std::exception& ex) {
        std::cerr << "Error: " << ex.what() << "\n";
        return 1;
    }
}
