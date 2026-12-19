#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "ownership.hpp"
#include "pipe_server.hpp"
#include <atomic>
#include <cmath>
#include <csignal>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace {

struct SimOreNode {
    uint32_t id = 0;
    std::string zone_name;
    bool is_water = false;
    bool occupied = false;
    double x = 0.0, y = 0.0, z = 0.0, angle = 0.0;
};

struct SimUnit {
    uint32_t id = 0;
    std::string unit_type;
    bool is_friendly = true;
    bool visible = true;  // fog-of-war flag for enemies
    double x = 0.0, y = 0.0;
    double hp = 100.0, hp_max = 100.0;
    double speed = 18.0;  // units per tick (10Hz)
    bool has_move_target = false;
    double tx = 0.0, ty = 0.0;
    uint32_t attack_target_id = 0;
    std::string last_order = "idle";
};

std::atomic<bool> g_quit{false};

void on_sigint(int) { g_quit.store(true); }

class SkirmishSim {
public:
    SkirmishSim() : ownership_(ra3cc::DelegationMode::Full) {
        // Friendly Soviet squad (managed by NATIVE_AI by default; unit 109 owned by PLAYER)
        units_ = {
            {101, "soviet_hammer_tank", true, true, 900, 1400, 400, 400, 22, false, 0, 0, 0, "idle"},
            {102, "soviet_hammer_tank", true, true, 930, 1410, 100, 400, 22, false, 0, 0, 0, "idle"}, // low HP (25%)
            {103, "soviet_hammer_tank", true, true, 950, 1430, 380, 400, 22, false, 0, 0, 0, "idle"},
            {104, "soviet_bullfrog",    true, true, 910, 1460, 300, 300, 24, false, 0, 0, 0, "idle"},
            {105, "soviet_bullfrog",    true, true, 960, 1470, 290, 300, 24, false, 0, 0, 0, "idle"},
            {109, "soviet_apocalypse_tank", true, true, 720, 680, 800, 800, 16, false, 0, 0, 0, "idle"},
            // Visible Allied raiders near north_ore
            {201, "allied_guardian_tank", false, true, 1050, 1490, 320, 360, 20, false, 0, 0, 0, "idle"},
            {202, "allied_vindicator",    false, true, 1010, 1510, 180, 250, 30, false, 0, 0, 0, "idle"},
            // Fog-of-war hidden enemy near enemy_base (MUST NOT leak in snapshots!)
            {299, "allied_cryocopter",    false, false, 2550, 2150, 300, 300, 26, false, 0, 0, 0, "idle"},
        };
        ownership_.reclaim_unit_to_player(109);
        ownership_.reclaim_building_to_player(802); // player-owned war factory
        ore_nodes_ = {
            {9001, "main_base", false, true,  420.0,  380.0, 0.0, 0.0},
            {9002, "north_ore", false, false, 950.0, 1450.0, 0.0, 1.57},
            {9003, "south_ore", true,  false, 1350.0, 550.0, 0.0, 3.14},
        };
    }

    void tick() {
        std::lock_guard<std::mutex> lk(mu_);
        ++frame_;
        auto expired = ownership_.expire_leases(frame_);
        for (const auto& lid : expired) {
            pending_events_.push_back(
                "{\"type\":\"game_event\",\"event\":\"lease_expired\",\"frame\":" +
                std::to_string(frame_) + ",\"lease_id\":\"" + ra3cc::minijson::escape(lid) + "\"}");
        }
        for (auto& u : units_) {
            if (u.hp <= 0.0) continue;
            if (u.has_move_target) {
                double dx = u.tx - u.x;
                double dy = u.ty - u.y;
                double dist = std::sqrt(dx * dx + dy * dy);
                if (dist <= u.speed) {
                    u.x = u.tx;
                    u.y = u.ty;
                    u.has_move_target = false;
                } else {
                    u.x += (dx / dist) * u.speed;
                    u.y += (dy / dist) * u.speed;
                }
            }
            if (u.attack_target_id != 0) {
                for (auto& victim : units_) {
                    if (victim.id == u.attack_target_id && victim.hp > 0.0) {
                        victim.hp = (victim.hp > 15.0) ? (victim.hp - 15.0) : 0.0;
                        if (victim.hp <= 0.0) {
                            u.attack_target_id = 0;
                            pending_events_.push_back(
                                "{\"type\":\"game_event\",\"event\":\"unit_lost\",\"frame\":" +
                                std::to_string(frame_) + ",\"unit_id\":" + std::to_string(victim.id) + "}");
                        }
                        break;
                    }
                }
            }
        }
    }

    std::string build_snapshot_json() {
        std::lock_guard<std::mutex> lk(mu_);
        return build_snapshot_locked();
    }

    std::vector<std::string> drain_events() {
        std::lock_guard<std::mutex> lk(mu_);
        auto out = std::move(pending_events_);
        pending_events_.clear();
        return out;
    }

    bool push_enabled() const { return push_enabled_.load(); }
    void set_push_enabled(bool v) { push_enabled_.store(v); }

    void on_watchdog_timeout() {
        std::lock_guard<std::mutex> lk(mu_);
        const size_t n = ownership_.release_all_leases();
        if (n > 0) {
            ++watchdog_releases_;
        }
    }

    std::string handle_request(const std::string& req) {
        std::string type;
        if (!ra3cc::minijson::get_string(req, "type", type)) {
            return "{\"type\":\"cmd_ack\",\"accepted\":false,\"reason\":\"missing_type\"}";
        }
        std::lock_guard<std::mutex> lk(mu_);

        if (type == "hello") {
            std::ostringstream os;
            os << "{\"type\":\"hello_ack\",\"protocol_version\":" << ra3cc::kIpcProtocolVersion
               << ",\"pid\":" << GetCurrentProcessId()
               << ",\"build_tag\":\"retail-2009\",\"verified\":true,\"mode\":\"bridge_sim\"}";
            return os.str();
        }
        if (type == "heartbeat") {
            return "{\"type\":\"heartbeat_ack\",\"ok\":true,\"frame\":" + std::to_string(frame_) +
                   ",\"active_leases\":" + std::to_string(ownership_.active_lease_count()) +
                   ",\"watchdog_releases\":" + std::to_string(watchdog_releases_) + "}";
        }
        if (type == "subscribe_push") {
            bool enabled = true;
            ra3cc::minijson::get_bool(req, "enabled", enabled);
            push_enabled_.store(enabled);
            return "{\"type\":\"cmd_ack\",\"op\":\"subscribe_push\",\"accepted\":true}";
        }
        if (type == "get_snapshot") {
            return build_snapshot_locked();
        }
        if (type == "lease_acquire") {
            std::string lease_id, task_id;
            std::vector<uint32_t> units;
            uint32_t ttl = 450;
            ra3cc::minijson::get_string(req, "lease_id", lease_id);
            ra3cc::minijson::get_string(req, "task_id", task_id);
            ra3cc::minijson::get_uint_array(req, "unit_ids", units);
            ra3cc::minijson::get_uint(req, "ttl_frames", ttl);
            auto res = ownership_.acquire_lease(lease_id, task_id, units, frame_, ttl);
            std::ostringstream os;
            os << "{\"type\":\"cmd_ack\",\"op\":\"lease_acquire\",\"accepted\":"
               << (res.ok ? "true" : "false")
               << ",\"reason\":\"" << ra3cc::minijson::escape(res.reason)
               << "\",\"applied_unit_count\":" << res.leased_units.size()
               << ",\"leased_units\":[";
            for (size_t i = 0; i < res.leased_units.size(); ++i) {
                if (i) os << ",";
                os << res.leased_units[i];
            }
            os << "],\"rejected_units\":[";
            for (size_t i = 0; i < res.rejected_units.size(); ++i) {
                if (i) os << ",";
                os << res.rejected_units[i];
            }
            os << "]}";
            return os.str();
        }
        if (type == "lease_renew") {
            std::string lease_id;
            uint32_t ttl = 450;
            ra3cc::minijson::get_string(req, "lease_id", lease_id);
            ra3cc::minijson::get_uint(req, "ttl_frames", ttl);
            bool ok = ownership_.renew_lease(lease_id, frame_, ttl);
            return std::string("{\"type\":\"cmd_ack\",\"op\":\"lease_renew\",\"accepted\":") +
                   (ok ? "true" : "false") + "}";
        }
        if (type == "lease_release") {
            std::string lease_id;
            ra3cc::minijson::get_string(req, "lease_id", lease_id);
            bool ok = ownership_.release_lease(lease_id);
            return std::string("{\"type\":\"cmd_ack\",\"op\":\"lease_release\",\"accepted\":") +
                   (ok ? "true" : "false") + "}";
        }
        if (type == "squad_order") {
            std::string lease_id, action;
            std::vector<uint32_t> unit_ids;
            double x = 0.0, y = 0.0;
            uint32_t target_id = 0;
            ra3cc::minijson::get_string(req, "lease_id", lease_id);
            ra3cc::minijson::get_string(req, "action", action);
            ra3cc::minijson::get_uint_array(req, "unit_ids", unit_ids);
            ra3cc::minijson::get_double(req, "x", x);
            ra3cc::minijson::get_double(req, "y", y);
            ra3cc::minijson::get_uint(req, "target_id", target_id);

            size_t applied = 0;
            for (uint32_t uid : unit_ids) {
                if (!ownership_.allow_agent_unit_order(lease_id, uid)) continue;
                for (auto& u : units_) {
                    if (u.id == uid && u.is_friendly && u.hp > 0.0) {
                        u.last_order = action;
                        if (action == "move" || action == "attack_move" || action == "guard") {
                            u.has_move_target = true;
                            u.tx = x;
                            u.ty = y;
                            u.attack_target_id = 0;
                        } else if (action == "attack") {
                            u.attack_target_id = target_id;
                            u.has_move_target = false;
                        } else if (action == "stop") {
                            u.has_move_target = false;
                            u.attack_target_id = 0;
                        } else if (action == "ability") {
                            u.last_order = "ability";
                            if (target_id != 0) u.attack_target_id = target_id;
                        } else if (action == "stance_hold_position" || action == "stance_guard" || action == "stance_aggressive") {
                            u.last_order = action;
                        }
                        ++applied;
                        break;
                    }
                }
            }
            std::ostringstream os;
            os << "{\"type\":\"cmd_ack\",\"op\":\"squad_order\",\"accepted\":"
               << (applied > 0 ? "true" : "false")
               << ",\"reason\":\"" << (applied > 0 ? "ok" : "no_authorized_units")
               << "\",\"applied_unit_count\":" << applied << "}";
            return os.str();
        }
        if (type == "delegation_update") {
            bool pause_ai = ownership_.ai_paused();
            std::string gate;
            if (ra3cc::minijson::get_bool(req, "ai_paused", pause_ai)) {
                ownership_.set_ai_paused(pause_ai);
            }
            if (ra3cc::minijson::get_string(req, "macro_gate", gate)) {
                ownership_.set_macro_gate(gate == "hold" ? ra3cc::MacroGate::Hold : ra3cc::MacroGate::Advance);
            }
            return "{\"type\":\"cmd_ack\",\"op\":\"delegation_update\",\"accepted\":true}";
        }
        if (type == "attach_native_ai") {
            ownership_.set_ai_paused(false);
            ownership_.set_macro_gate(ra3cc::MacroGate::Advance);
            return "{\"type\":\"cmd_ack\",\"op\":\"attach_native_ai\",\"accepted\":true}";
        }
        if (type == "build_order") {
            std::string op, structure;
            double x = 0.0, y = 0.0;
            ra3cc::minijson::get_string(req, "op", op);
            ra3cc::minijson::get_string(req, "structure", structure);
            const bool has_xy = ra3cc::minijson::get_double(req, "x", x) && ra3cc::minijson::get_double(req, "y", y);
            if (op == "build_refinery_at_ore" || (op == "place_structure" && structure == "refinery")) {
                SimOreNode* chosen = nullptr;
                double best_d = 1e18;
                for (auto& node : ore_nodes_) {
                    if (node.occupied) continue;
                    double d = has_xy ? std::hypot(node.x - x, node.y - y) : 0.0;
                    if (!chosen || d < best_d) {
                        best_d = d;
                        chosen = &node;
                    }
                }
                if (!chosen) {
                    return "{\"type\":\"cmd_ack\",\"op\":\"build_order\",\"accepted\":false,\"reason\":\"no_free_ore_node\"}";
                }
                if (credits_ < 2000) {
                    return "{\"type\":\"cmd_ack\",\"op\":\"build_order\",\"accepted\":false,\"reason\":\"insufficient_credits\"}";
                }
                credits_ -= 2000;
                chosen->occupied = true;
                const uint32_t new_id = next_building_id_++;
                units_.push_back({new_id, "soviet_refinery", true, true, chosen->x, chosen->y, 1500, 1500, 0, false, 0, 0, 0, "built"});
                pending_events_.push_back(
                    "{\"type\":\"game_event\",\"event\":\"structure_placed\",\"frame\":" +
                    std::to_string(frame_) + ",\"unit_id\":" + std::to_string(new_id) +
                    ",\"x\":" + std::to_string(chosen->x) + ",\"y\":" + std::to_string(chosen->y) + "}");
                std::ostringstream os;
                os << "{\"type\":\"cmd_ack\",\"op\":\"build_order\",\"accepted\":true,\"reason\":\"refinery_placed_on_"
                   << chosen->zone_name << "\",\"applied_unit_count\":1}";
                return os.str();
            }
            if (op == "queue_structure" || op == "cancel_structure" || op == "place_structure" ||
                op == "sell_structure" || op == "queue_unit") {
                return "{\"type\":\"cmd_ack\",\"op\":\"build_order\",\"accepted\":true,\"reason\":\"ok\",\"applied_unit_count\":1}";
            }
            return "{\"type\":\"cmd_ack\",\"op\":\"build_order\",\"accepted\":false,\"reason\":\"unsupported_build_op\"}";
        }
        if (type == "sim_player_reclaim") {
            uint32_t uid = 0;
            ra3cc::minijson::get_uint(req, "unit_id", uid);
            auto notice = ownership_.reclaim_unit_to_player(uid);
            pending_events_.push_back(
                "{\"type\":\"game_event\",\"event\":\"unit_reclaimed\",\"frame\":" +
                std::to_string(frame_) + ",\"unit_id\":" + std::to_string(notice.unit_id) +
                ",\"lease_id\":\"" + ra3cc::minijson::escape(notice.from_lease_id) + "\"}");
            std::ostringstream os;
            os << "{\"type\":\"cmd_ack\",\"op\":\"sim_player_reclaim\",\"accepted\":true"
               << ",\"unit_id\":" << notice.unit_id
               << ",\"from_lease_id\":\"" << ra3cc::minijson::escape(notice.from_lease_id) << "\"}";
            return os.str();
        }
        if (type == "sim_base_attacked") {
            double bx = 400.0, by = 400.0;
            ra3cc::minijson::get_double(req, "x", bx);
            ra3cc::minijson::get_double(req, "y", by);
            std::ostringstream ev;
            ev << "{\"type\":\"game_event\",\"event\":\"base_attacked\",\"frame\":" << frame_
               << ",\"x\":" << bx << ",\"y\":" << by << "}";
            pending_events_.push_back(ev.str());
            return "{\"type\":\"cmd_ack\",\"op\":\"sim_base_attacked\",\"accepted\":true}";
        }
        if (type == "sim_unit_born") {
            uint32_t uid = 0, producer = 0;
            ra3cc::minijson::get_uint(req, "unit_id", uid);
            ra3cc::minijson::get_uint(req, "producer_id", producer);
            auto owner = ownership_.on_unit_born(uid, producer);
            units_.push_back({uid, "soviet_hammer_tank", true, true, 450, 450, 400, 400, 22, false, 0, 0, 0, "idle"});
            pending_events_.push_back(
                "{\"type\":\"game_event\",\"event\":\"unit_born\",\"frame\":" +
                std::to_string(frame_) + ",\"unit_id\":" + std::to_string(uid) +
                ",\"producer_id\":" + std::to_string(producer) +
                ",\"owner\":\"" + std::string(ra3cc::owner_name(owner)) + "\"}");
            std::ostringstream os;
            os << "{\"type\":\"cmd_ack\",\"op\":\"sim_unit_born\",\"accepted\":true,\"owner\":\""
               << ra3cc::owner_name(owner) << "\"}";
            return os.str();
        }
        if (type == "estop") {
            bool pause_ai = false;
            ra3cc::minijson::get_bool(req, "pause_native_ai", pause_ai);
            const size_t released = ownership_.estop(pause_ai);
            std::ostringstream os;
            os << "{\"type\":\"cmd_ack\",\"op\":\"estop\",\"accepted\":true,\"released_leases\":"
               << released << ",\"ai_paused\":" << (ownership_.ai_paused() ? "true" : "false") << "}";
            return os.str();
        }
        return "{\"type\":\"cmd_ack\",\"accepted\":false,\"reason\":\"unknown_type\"}";
    }

private:
    std::string build_snapshot_locked() const {
        std::ostringstream os;
        os << std::fixed << std::setprecision(1);
        os << "{\"type\":\"state_snapshot\",\"frame\":" << frame_
           << ",\"seq\":" << (++seq_)
           << ",\"match_state\":\"skirmish\""
           << ",\"credits\":" << credits_ << ",\"power_produced\":150,\"power_consumed\":100"
           << ",\"ai_paused\":" << (ownership_.ai_paused() ? "true" : "false")
           << ",\"macro_gate\":\"" << (ownership_.macro_gate() == ra3cc::MacroGate::Hold ? "hold" : "advance") << "\""
           << ",\"friendly_units\":[";
        bool first = true;
        for (const auto& u : units_) {
            if (!u.is_friendly || u.hp <= 0.0) continue;
            if (!first) os << ",";
            first = false;
            auto owner = ownership_.owner_of_unit(u.id);
            os << "{\"id\":" << u.id
               << ",\"unit_type\":\"" << u.unit_type
               << "\",\"x\":" << u.x << ",\"y\":" << u.y
               << ",\"hp\":" << u.hp << ",\"hp_max\":" << u.hp_max
               << ",\"owner\":\"" << ra3cc::owner_name(owner)
               << "\",\"lease_id\":\"" << ra3cc::minijson::escape(ownership_.lease_of_unit(u.id))
               << "\",\"last_order\":\"" << u.last_order << "\"}";
        }
        os << "],\"visible_enemies\":[";
        first = true;
        for (const auto& u : units_) {
            // Fog-of-war enforcement: hidden enemies MUST NOT be emitted.
            if (u.is_friendly || !u.visible || u.hp <= 0.0) continue;
            if (!first) os << ",";
            first = false;
            os << "{\"id\":" << u.id
               << ",\"unit_type\":\"" << u.unit_type
               << "\",\"x\":" << u.x << ",\"y\":" << u.y
               << ",\"hp\":" << u.hp << ",\"hp_max\":" << u.hp_max << "}";
        }
        os << "],\"ore_nodes\":[";
        first = true;
        for (const auto& n : ore_nodes_) {
            if (!first) os << ",";
            first = false;
            os << "{\"id\":" << n.id
               << ",\"zone_name\":\"" << n.zone_name
               << "\",\"is_water\":" << (n.is_water ? "true" : "false")
               << ",\"occupied\":" << (n.occupied ? "true" : "false")
               << ",\"x\":" << n.x << ",\"y\":" << n.y << ",\"z\":" << n.z
               << ",\"angle\":" << n.angle << "}";
        }
        os << "],\"producers\":[801,802]}";
        return os.str();
    }

    std::mutex mu_;
    ra3cc::OwnershipManager ownership_;
    std::vector<SimUnit> units_;
    std::vector<SimOreNode> ore_nodes_;
    std::vector<std::string> pending_events_;
    int32_t credits_ = 3200;
    uint32_t next_building_id_ = 850;
    uint32_t frame_ = 1;
    mutable uint32_t seq_ = 0;
    uint32_t watchdog_releases_ = 0;
    std::atomic<bool> push_enabled_{false};
};

}  // namespace

int main(int argc, char** argv) {
    std::signal(SIGINT, on_sigint);
    std::string pipe_name = "\\\\.\\pipe\\RA3CoCommander.sim";
    uint32_t heartbeat_ms = 1500;
    bool push_on_start = false;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--pipe" && i + 1 < argc) pipe_name = argv[++i];
        else if (a == "--heartbeat-ms" && i + 1 < argc) heartbeat_ms = static_cast<uint32_t>(std::stoul(argv[++i]));
        else if (a == "--push") push_on_start = true;
    }

    SkirmishSim sim;
    sim.set_push_enabled(push_on_start);
    ra3cc::PipeServer server(
        pipe_name,
        [&](const std::string& req) { return sim.handle_request(req); },
        [&]() {
            sim.set_push_enabled(push_on_start);
            sim.on_watchdog_timeout();
        },
        heartbeat_ms);

    if (!server.start()) {
        std::cerr << "Failed to start PipeServer on " << pipe_name << "\n";
        return 1;
    }
    std::cout << "READY pipe=" << pipe_name << std::endl;

    while (!g_quit.load()) {
        Sleep(100);  // 10 Hz logic ticks
        sim.tick();
        if (sim.push_enabled()) {
            for (const auto& ev : sim.drain_events()) {
                server.push_frame(ev);
            }
            server.push_frame(sim.build_snapshot_json());
        }
    }
    server.stop();
    return 0;
}
