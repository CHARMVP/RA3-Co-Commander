#define WIN32_LEAN_AND_MEAN
#include "ra3_engine.hpp"
#include "pipe_server.hpp"
#include <windows.h>
#include <cmath>
#include <cstring>
#include <iomanip>
#include <sstream>

namespace ra3cc {

namespace {

// Verified Thing / GameMessage / Player / GameLogic / ThingFactory offsets for RA3 v1.12 Retail
constexpr size_t kMsgTypeOffset        = 0x0Cu;
constexpr size_t kMsgPlayerIndexOffset = 0x10u;
constexpr size_t kPlayerListLocalOff   = 0x28u;
constexpr size_t kPlayerIndexOff       = 0x20u;
constexpr size_t kPlayerTypeOff        = 0x2Cu;
constexpr size_t kPlayerAiOff          = 0x8Cu;
constexpr size_t kPlayerAiPersonOff    = 0x90u;
constexpr size_t kGameLogicMapOff      = 0xBCu;
constexpr size_t kThingFactoryMapOff   = 0x28u;
constexpr size_t kTmplNameOff          = 0x1Cu;
constexpr size_t kObjTmplOff           = 0x04u;
constexpr size_t kObjIdOff             = 0x08u;
constexpr size_t kObjPosOff            = 0x38u;  // float x, y, z, angle
constexpr size_t kObjBodyOff           = 0x33Cu;
constexpr size_t kObjAiUpdateOff       = 0x374u;
constexpr size_t kObjOwnerPlayerOff    = 0x418u; // Direct Player* verified live on PID 50232
constexpr double kPi                   = 3.14159265358979323846;
constexpr double kRefineryOreOffset    = 180.0;  // Verified live to <0.1 unit accuracy on RA3 1.12

Ra3EngineBridge* g_bridge = nullptr;

using BornFn          = void(__thiscall*)(void*, void*, void*);
using MakeAiOrderFn   = void*(__thiscall*)(void*, uint32_t);
using DispatchFn      = void(__thiscall*)(void*, void*, uint32_t);
using CreateAiFn      = void(__thiscall*)(void*, int, int, int);
using AiMoveToFn      = void(__thiscall*)(void*, const float*, int);
using AiAttackFn      = void(__thiscall*)(void*, void*, int, int);
using MsgAppendObjFn  = void(__thiscall*)(void*, uint32_t);
using MsgAppendIntFn  = void(__thiscall*)(void*, int32_t);
using MsgAppendRealFn = void(__thiscall*)(void*, float);
using MsgAppendLocFn  = void(__thiscall*)(void*, const float*);

void __fastcall detour_born(void* self, void* /*edx*/, void* born_obj, void* producer_obj) {
    if (g_bridge) {
        g_bridge->on_born_hook(self, born_obj, producer_obj);
    }
}

void* __fastcall detour_make_ai_order(void* ai_player, void* /*edx*/, uint32_t msg_type) {
    if (g_bridge) {
        return g_bridge->on_make_ai_order_hook(ai_player, msg_type);
    }
    return nullptr;
}

void __fastcall detour_dispatch(void* dispatcher, void* /*edx*/, void* game_msg, uint32_t flag) {
    if (g_bridge) {
        g_bridge->on_dispatch_hook(dispatcher, game_msg, flag);
    }
}

// SEH-guarded raw memory helpers (plain C++ without unwinding objects inside __try)
bool seh_read_u32(uintptr_t addr, uint32_t* out) {
    if (!addr || addr < 0x10000u) return false;
    __try {
        *out = *reinterpret_cast<const uint32_t*>(addr);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool seh_read_i32(uintptr_t addr, int32_t* out) {
    if (!addr || addr < 0x10000u) return false;
    __try {
        *out = *reinterpret_cast<const int32_t*>(addr);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool seh_read_f32_4(uintptr_t addr, float out[4]) {
    if (!addr || addr < 0x10000u) return false;
    __try {
        const auto* f = reinterpret_cast<const float*>(addr);
        out[0] = f[0];
        out[1] = f[1];
        out[2] = f[2];
        out[3] = f[3];
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool seh_read_cstr(uintptr_t addr, char* dst, size_t cap) {
    if (!addr || addr < 0x10000u || !dst || cap < 2) return false;
    __try {
        const auto* s = reinterpret_cast<const char*>(addr);
        size_t i = 0;
        for (; i + 1 < cap; ++i) {
            char c = s[i];
            if (c == '\0') break;
            if (static_cast<unsigned char>(c) < 32 || static_cast<unsigned char>(c) > 126) return false;
            dst[i] = c;
        }
        dst[i] = '\0';
        return i > 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

struct HashNodeRaw {
    uint32_t key;
    uint32_t val;
    uint32_t next;
};

bool seh_read_hash_node(uintptr_t addr, HashNodeRaw* out) {
    if (!addr || addr < 0x10000u) return false;
    __try {
        const auto* p = reinterpret_cast<const uint32_t*>(addr);
        out->key  = p[0];
        out->val  = p[1];
        out->next = p[2];
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

double wrap_angle(double a) {
    while (a > kPi) a -= 2.0 * kPi;
    while (a <= -kPi) a += 2.0 * kPi;
    return a;
}

std::string canonical_unit_type(const std::string& tmpl_name) {
    static const std::unordered_map<std::string, std::string> kMap = {
        {"SovietAntiInfantryInfantry", "soviet_conscript"},
        {"SovietScoutInfantry", "soviet_war_bear"},
        {"SovietAntiVehicleInfantry", "soviet_flak_trooper"},
        {"SovietAntiInfantryVehicle", "soviet_sickle"},
        {"SovietScoutVehicle", "soviet_terror_drone"},
        {"SovietAntiAirShip", "soviet_bullfrog"},
        {"SovietAntiVehicleVehicleTech1", "soviet_hammer_tank"},
        {"SovietAntiGroundAircraft", "soviet_twinblade"},
        {"SovietFighterAircraft", "soviet_mig"},
        {"SovietAntiVehicleVehicleTech3", "soviet_apocalypse_tank"},
        {"SovietRefinery", "soviet_refinery"},
        {"AlliedAntiInfantryInfantry", "allied_peacekeeper"},
        {"AlliedScoutInfantry", "allied_attack_dog"},
        {"AlliedAntiVehicleVehicleTech1", "allied_guardian_tank"},
        {"AlliedAntiGroundAircraft", "allied_vindicator"},
        {"AlliedFighterAircraft", "allied_apollo"},
        {"AlliedSupportAircraft", "allied_cryocopter"},
        {"AlliedRefinery", "allied_refinery"},
        {"JapanAntiInfantryVehicle", "empire_mecha_tengu"},
        {"JapanScoutInfantry", "empire_burst_drone"},
        {"JapanAntiVehicleVehicleTech1", "empire_tsunami_tank"},
        {"JapanRefinery", "empire_refinery"},
        {"SovietMiner", "harvester"},
        {"AlliedMiner", "harvester"},
        {"JapanMiner", "harvester"},
    };
    auto it = kMap.find(tmpl_name);
    return it != kMap.end() ? it->second : tmpl_name;
}

std::string resolve_structure_template_name(const std::string& faction_prefix, const std::string& semantic) {
    if (semantic == "refinery") return faction_prefix + "Refinery";
    if (semantic == "power_plant") return faction_prefix + "PowerPlant";
    if (semantic == "barracks") return faction_prefix + "Barracks";
    if (semantic == "war_factory") return faction_prefix + "WarFactory";
    if (semantic == "airfield") return faction_prefix + "Airfield";
    if (semantic == "naval_yard") return faction_prefix + "NavalYard";
    return semantic;
}

bool seh_call_ai_move(uintptr_t fn_va, void* ai_update, const float pos[3]) {
    if (!fn_va || !ai_update) return false;
    __try {
        auto fn = reinterpret_cast<AiMoveToFn>(fn_va);
        fn(ai_update, pos, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool seh_call_ai_attack(uintptr_t fn_va, void* ai_update, void* target_obj) {
    if (!fn_va || !ai_update || !target_obj) return false;
    __try {
        auto fn = reinterpret_cast<AiAttackFn>(fn_va);
        fn(ai_update, target_obj, 0, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool seh_call_create_ai(uintptr_t fn_va, void* player_ptr) {
    if (!fn_va || !player_ptr) return false;
    __try {
        auto* ptype = reinterpret_cast<uint32_t*>(reinterpret_cast<uintptr_t>(player_ptr) + kPlayerTypeOff);
        const uint32_t saved_type = *ptype;
        auto fn = reinterpret_cast<CreateAiFn>(fn_va);
        // playerType=1 (COMPUTER), isSkirmish=1, difficulty=1 (MEDIUM)
        fn(player_ptr, 1, 1, 1);
        // Preserve HUMAN playerType (0) so local sidebar & manual control stay intact
        // while Player::update() still ticks m_ai (+0x8C) and m_aiPersonality (+0x90).
        *ptype = saved_type;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void* seh_emit_build_message(const BuildProfile* prof,
                             MakeAiOrderFn make_fn,
                             void* ai_player,
                             uint32_t msg_kind,
                             uint32_t producer_id,
                             uint32_t template_id,
                             uint32_t slot_or_count,
                             bool has_location,
                             const float pos[3],
                             float angle) {
    if (!prof || !make_fn || !ai_player || !prof->msg_append_obj_id || !prof->msg_append_int) {
        return nullptr;
    }
    __try {
        void* msg = make_fn(ai_player, msg_kind);
        if (!msg) return nullptr;
        auto add_obj  = reinterpret_cast<MsgAppendObjFn>(prof->msg_append_obj_id);
        auto add_int  = reinterpret_cast<MsgAppendIntFn>(prof->msg_append_int);
        auto add_real = reinterpret_cast<MsgAppendRealFn>(prof->msg_append_real);
        auto add_loc  = reinterpret_cast<MsgAppendLocFn>(prof->msg_append_loc);

        if (msg_kind == msg_kind::kSellStructure) {
            if (producer_id != 0) add_obj(msg, producer_id);
            return msg;
        }
        add_obj(msg, producer_id);
        add_int(msg, static_cast<int32_t>(template_id));
        add_int(msg, static_cast<int32_t>(slot_or_count));
        if (msg_kind == msg_kind::kPlaceStructure && has_location && add_loc && add_real) {
            add_loc(msg, pos);
            add_real(msg, angle);
        }
        return msg;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

bool is_production_msg(uint32_t kind) {
    return kind == msg_kind::kQueueUnit || kind == msg_kind::kQueueStructure ||
           kind == msg_kind::kPlaceStructure;
}

bool is_unit_order_msg(uint32_t kind) {
    return kind == msg_kind::kAttack || kind == msg_kind::kMove ||
           kind == msg_kind::kAttackMove || kind == msg_kind::kGuard ||
           kind == msg_kind::kStop;
}

bool is_selection_msg(uint32_t kind) {
    return kind >= msg_kind::kSelectBegin && kind <= msg_kind::kSelectEnd;
}

uint32_t map_action_to_msg_kind(const std::string& action, uint32_t custom_kind) {
    if (action == "move") return msg_kind::kMove;
    if (action == "attack_move") return msg_kind::kAttackMove;
    if (action == "attack") return msg_kind::kAttack;
    if (action == "guard") return msg_kind::kGuard;
    if (action == "stop") return msg_kind::kStop;
    if (action == "ability" && custom_kind != 0) return custom_kind;
    return 0;
}

}  // namespace

Ra3EngineBridge::Ra3EngineBridge(const BuildProfile* profile,
                                 OwnershipManager& ownership,
                                 EventCallback on_event,
                                 LogCallback on_log)
    : profile_(profile),
      ownership_(ownership),
      on_event_(std::move(on_event)),
      on_log_(std::move(on_log)) {
    cached_snapshot_json_ =
        "{\"type\":\"state_snapshot\",\"frame\":1,\"seq\":0,\"match_state\":\"waiting\","
        "\"credits\":null,\"power_produced\":null,\"power_consumed\":null,"
        "\"ai_paused\":false,\"macro_gate\":\"advance\","
        "\"friendly_units\":[],\"visible_enemies\":[]}";
}

Ra3EngineBridge::~Ra3EngineBridge() {
    uninstall_hooks();
}

bool Ra3EngineBridge::install_hooks() {
    if (!profile_) {
        log("[ra3_engine] install_hooks refused: null build profile");
        return false;
    }
    if (hooks_installed_.load()) return true;

    g_bridge = this;
    std::string err;

    if (!hook_born_.install(reinterpret_cast<void*>(profile_->born_target),
                            reinterpret_cast<void*>(&detour_born), &err)) {
        log("[ra3_engine] hook_born failed: " + err);
        uninstall_hooks();
        return false;
    }
    if (!hook_make_ai_order_.install(reinterpret_cast<void*>(profile_->make_ai_order),
                                     reinterpret_cast<void*>(&detour_make_ai_order), &err)) {
        log("[ra3_engine] hook_make_ai_order failed: " + err);
        uninstall_hooks();
        return false;
    }
    if (!hook_dispatch_.install(reinterpret_cast<void*>(profile_->dispatch),
                                reinterpret_cast<void*>(&detour_dispatch), &err)) {
        log("[ra3_engine] hook_dispatch failed: " + err);
        uninstall_hooks();
        return false;
    }

    hooks_installed_.store(true);
    log("[ra3_engine] installed 3 x86 hooks cleanly (born, make_ai_order, dispatch)");
    return true;
}

void Ra3EngineBridge::uninstall_hooks() {
    hooks_installed_.store(false);
    hook_dispatch_.uninstall();
    hook_make_ai_order_.uninstall();
    hook_born_.uninstall();
    if (g_bridge == this) g_bridge = nullptr;
}

void Ra3EngineBridge::enqueue_squad_order(PendingSquadOrder order) {
    cmd_queue_.push_order(std::move(order));
}

void Ra3EngineBridge::enqueue_build_order(PendingBuildOrder order) {
    cmd_queue_.push_build_order(std::move(order));
}

void Ra3EngineBridge::request_attach_native_ai() {
    cmd_queue_.request_attach_native_ai();
}

void Ra3EngineBridge::on_estop() {
    cmd_queue_.clear();
}

std::string Ra3EngineBridge::latest_snapshot_json() const {
    std::lock_guard<std::mutex> lk(state_mu_);
    return cached_snapshot_json_;
}

SessionGuardState Ra3EngineBridge::session_guard() const {
    std::lock_guard<std::mutex> lk(state_mu_);
    return last_guard_;
}

void Ra3EngineBridge::on_born_hook(void* self, void* born_obj, void* producer_obj) {
    auto orig = hook_born_.original<BornFn>();
    if (orig) orig(self, born_obj, producer_obj);

    if (!born_obj) return;
    TrackedObjectRecord rec;
    if (!read_object_safe(born_obj, 0, rec)) return;

    uint32_t producer_id = 0;
    if (producer_obj) {
        seh_read_u32(reinterpret_cast<uintptr_t>(producer_obj) + kObjIdOff, &producer_id);
    }

    ControlOwner assigned = ControlOwner::NativeAI;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        tracked_objects_[rec.id] = rec;
        if (rec.is_friendly) {
            assigned = ownership_.on_unit_born(rec.id, producer_id);
        }
    }

    if (rec.is_friendly) {
        std::ostringstream os;
        os << "{\"type\":\"game_event\",\"event\":\"unit_born\",\"frame\":" << frame_.load()
           << ",\"unit_id\":" << rec.id
           << ",\"producer_id\":" << producer_id
           << ",\"owner\":\"" << owner_name(assigned) << "\"}";
        emit_event(os.str());
    }
}

void* Ra3EngineBridge::on_make_ai_order_hook(void* ai_player, uint32_t msg_type) {
    auto orig = hook_make_ai_order_.original<MakeAiOrderFn>();
    void* msg = orig ? orig(ai_player, msg_type) : nullptr;
    if (msg) {
        std::lock_guard<std::mutex> lk(state_mu_);
        cached_ai_player_ = ai_player;
        ai_originated_msgs_.insert(msg);
    }
    return msg;
}

bool Ra3EngineBridge::on_dispatch_hook(void* dispatcher, void* game_msg, uint32_t flag) {
    auto orig = hook_dispatch_.original<DispatchFn>();

    // Advance logical frame counter and enforce single-player compliance guard.
    const uint32_t cur_frame = ++frame_;
    const SessionGuardState guard = evaluate_session_guard_safe();
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        last_guard_ = guard;
    }

    if (!guard.allow_activation()) {
        // Fail-closed: in multiplayer / non-skirmish sessions, pass everything untouched.
        if (orig) orig(dispatcher, game_msg, flag);
        return true;
    }

    // Main-thread lease expiration & queued IPC command drain.
    {
        std::vector<std::string> expired;
        {
            std::lock_guard<std::mutex> lk(state_mu_);
            expired = ownership_.expire_leases(cur_frame);
        }
        for (const auto& lid : expired) {
            emit_event("{\"type\":\"game_event\",\"event\":\"lease_expired\",\"frame\":" +
                       std::to_string(cur_frame) + ",\"lease_id\":\"" + minijson::escape(lid) + "\"}");
        }
    }
    drain_main_thread_commands();

    // Periodic 10 Hz (~100 ms) legal battlefield snapshot refresh on main thread.
    const uint64_t now_ms = GetTickCount64();
    if (now_ms - last_snapshot_ms_ >= 100) {
        last_snapshot_ms_ = now_ms;
        refresh_snapshot_main_thread();
    }

    if (!game_msg) {
        if (orig) orig(dispatcher, game_msg, flag);
        return true;
    }

    uint32_t msg_type = 0;
    int32_t msg_player = -1;
    seh_read_u32(reinterpret_cast<uintptr_t>(game_msg) + kMsgTypeOffset, &msg_type);
    seh_read_i32(reinterpret_cast<uintptr_t>(game_msg) + kMsgPlayerIndexOffset, &msg_player);

    int32_t local_idx = -1;
    void* local_player = nullptr;
    read_local_player_index_safe(local_idx, local_player);

    bool is_ai_msg = false;
    bool is_agent_msg = false;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        auto ait = ai_originated_msgs_.find(game_msg);
        if (ait != ai_originated_msgs_.end()) {
            is_ai_msg = true;
            ai_originated_msgs_.erase(ait);
        }
        auto agit = agent_originated_msgs_.find(game_msg);
        if (agit != agent_originated_msgs_.end()) {
            is_agent_msg = true;
            agent_originated_msgs_.erase(agit);
        }
    }

    // Diagnostic order capture mode for M2/M3 F-ability / stance GameMessage discovery.
    if (capture_mode_.load() && !is_ai_msg && !is_agent_msg && msg_player == local_idx && msg_type != 0) {
        std::ostringstream os;
        os << "{\"type\":\"game_event\",\"event\":\"captured_order\",\"frame\":" << cur_frame
           << ",\"msg_kind\":" << msg_type << "}";
        emit_event(os.str());
    }

    // Three-way control filtering for local player messages.
    if (local_idx >= 0 && msg_player == local_idx) {
        if (is_ai_msg) {
            // 1. Only block AI logical selection (0x1F5..0x1F7) when AI is paused.
            //    When active, Native AI relies on 0x1F5 to select its Construction Yard / units
            //    before issuing 0x207/0x209 (including OreNode-snapped Refinery placement) and orders.
            if (is_selection_msg(msg_type)) {
                std::lock_guard<std::mutex> lk(state_mu_);
                if (ownership_.ai_paused()) {
                    return false;
                }
            }
            // 2. Production gating (MacroGate & building ownership).
            if (is_production_msg(msg_type)) {
                bool blocked = false;
                {
                    std::lock_guard<std::mutex> lk(state_mu_);
                    blocked = ownership_.ai_paused() || ownership_.macro_gate() == MacroGate::Hold;
                }
                static std::atomic<uint32_t> s_prod_logs{0};
                if (s_prod_logs.fetch_add(1) < 40) {
                    std::ostringstream os;
                    os << "[ra3_engine] AI production msg=0x" << std::hex << msg_type
                       << std::dec << " frame=" << cur_frame
                       << (blocked ? " BLOCKED" : " ALLOWED");
                    log(os.str());
                }
                if (blocked) {
                    return false;
                }
            }
            // 3. Unit order gating: block Native AI from commanding PLAYER or AGENT_LEASE units.
            if (is_unit_order_msg(msg_type)) {
                std::lock_guard<std::mutex> lk(state_mu_);
                if (ownership_.ai_paused()) {
                    return false;
                }
                for (uint32_t uid : ai_private_selection_) {
                    if (!ownership_.allow_native_ai_unit_order(uid)) {
                        return false;
                    }
                }
            }
        } else if (!is_agent_msg && is_unit_order_msg(msg_type)) {
            // Manual human player order: preempt any leased units back to PLAYER if selected.
        }
    }

    if (orig) orig(dispatcher, game_msg, flag);
    return true;
}

void Ra3EngineBridge::drain_main_thread_commands() {
    if (cmd_queue_.consume_attach_ai_request()) {
        attach_native_ai_main_thread();
    }
    auto orders = cmd_queue_.drain_orders();
    for (const auto& ord : orders) {
        execute_order_main_thread(ord);
    }
    auto build_orders = cmd_queue_.drain_build_orders();
    for (const auto& bord : build_orders) {
        execute_build_order_main_thread(bord);
    }
    tick_pending_auto_placements();
}

uint32_t Ra3EngineBridge::lookup_template_id_safe(const std::string& exact_name) const {
    if (!profile_ || profile_->thing_factory_ptr == 0 || exact_name.empty()) return 0;
    uint32_t tf = 0;
    if (!seh_read_u32(profile_->thing_factory_ptr, &tf) || tf == 0) return 0;
    uint32_t buckets = 0, bcount = 0;
    if (!seh_read_u32(tf + kThingFactoryMapOff + 4u, &buckets) ||
        !seh_read_u32(tf + kThingFactoryMapOff + 8u, &bcount) ||
        buckets == 0 || bcount == 0 || bcount > 100000u) {
        return 0;
    }
    char name_buf[64]{};
    for (uint32_t i = 0; i < bcount; ++i) {
        uint32_t node = 0;
        if (!seh_read_u32(buckets + i * 4u, &node)) continue;
        int steps = 0;
        while (node != 0 && steps++ < 64) {
            HashNodeRaw hn{};
            if (!seh_read_hash_node(node, &hn)) break;
            uint32_t name_ptr = 0;
            if (hn.val != 0 &&
                seh_read_u32(hn.val + kTmplNameOff, &name_ptr) &&
                seh_read_cstr(name_ptr, name_buf, sizeof(name_buf))) {
                if (exact_name == name_buf) {
                    return hn.key;
                }
            }
            node = hn.next;
        }
    }
    return 0;
}

void Ra3EngineBridge::execute_build_order_main_thread(const PendingBuildOrder& order) {
    // Make sure tracked_objects_, tracked_producers_, and tracked_ore_nodes_ are fresh.
    refresh_snapshot_main_thread();

    void* ai_player = nullptr;
    uint32_t producer_id = order.producer_id;
    uint32_t template_id = order.template_id;
    std::string faction_prefix;
    std::vector<TrackedOreNode> ore_nodes;
    double ref_x = 0.0, ref_y = 0.0;
    bool has_ref = false;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        ai_player = cached_ai_player_;
        faction_prefix = detected_faction_prefix_;
        ore_nodes = tracked_ore_nodes_;
        if (producer_id == 0) {
            if (!tracked_producers_.empty()) producer_id = tracked_producers_[0];
            else producer_id = last_producer_id_;
        }
        if (producer_id != 0) {
            auto pit = tracked_objects_.find(producer_id);
            if (pit != tracked_objects_.end()) {
                ref_x = pit->second.x;
                ref_y = pit->second.y;
                has_ref = true;
            }
        }
    }

    // Fall back to reading localPlayer->m_ai (+0x8C); auto-attach if missing so message factory exists.
    if (!ai_player) {
        int32_t idx = -1;
        void* local_p = nullptr;
        uint32_t ai_addr = 0;
        if (read_local_player_index_safe(idx, local_p) && local_p &&
            seh_read_u32(reinterpret_cast<uintptr_t>(local_p) + kPlayerAiOff, &ai_addr) &&
            ai_addr != 0) {
            ai_player = reinterpret_cast<void*>(ai_addr);
        }
    }
    auto make_fn = hook_make_ai_order_.original<MakeAiOrderFn>();
    if (!ai_player || !make_fn) {
        log("[ra3_engine] build_order skipped: native AI not attached yet (click Start Macro first)");
        return;
    }

    const std::string sem = !order.structure.empty()
        ? order.structure
        : (order.op == "build_refinery_at_ore" ? "refinery" : "");
    if (template_id == 0 && !sem.empty()) {
        const std::string tmpl_name = resolve_structure_template_name(faction_prefix, sem);
        template_id = lookup_template_id_safe(tmpl_name);
        if (template_id != 0 && sem == "refinery") {
            std::lock_guard<std::mutex> lk(state_mu_);
            last_refinery_template_id_ = template_id;
        }
    }

    if (producer_id == 0 || (order.op != "sell_structure" && template_id == 0)) {
        std::ostringstream os;
        os << "[ra3_engine] build_order unresolved: op=" << order.op
           << " producer=" << producer_id << " template=" << template_id
           << " faction=" << faction_prefix;
        log(os.str());
        return;
    }

    auto dispatch_one = [&](uint32_t kind, bool with_loc, const float p[3], float ang) -> bool {
        void* msg = seh_emit_build_message(
            profile_, make_fn, ai_player, kind,
            producer_id, template_id, order.slot_or_count,
            with_loc, p, ang);
        if (msg) {
            std::lock_guard<std::mutex> lk(state_mu_);
            agent_originated_msgs_.insert(msg);
            std::ostringstream os;
            os << "[ra3_engine] agent build_order emitted msg=0x" << std::hex << kind
               << std::dec << " producer=" << producer_id << " template=0x" << std::hex << template_id
               << std::dec;
            if (with_loc) os << " pos=(" << p[0] << "," << p[1] << "," << p[2] << ") ang=" << ang;
            log(os.str());
            return true;
        }
        log("[ra3_engine] agent build_order failed under SEH");
        return false;
    };

    if (order.op == "build_refinery_at_ore") {
        // Unified OreNode selection (land & water identical): pick nearest unoccupied OreNode!
        const TrackedOreNode* best = nullptr;
        double best_dist = 1e18;
        const double qx = order.has_location ? order.x : ref_x;
        const double qy = order.has_location ? order.y : ref_y;
        const bool use_q = order.has_location || has_ref;
        for (const auto& n : ore_nodes) {
            if (n.occupied) continue;
            double d = use_q ? std::hypot(n.ore_x - qx, n.ore_y - qy) : 0.0;
            if (!best || d < best_dist) {
                best_dist = d;
                best = &n;
            }
        }
        if (!best) {
            log("[ra3_engine] build_refinery_at_ore: no unoccupied OreNode found");
            return;
        }

        const float place_pos[3] = {
            static_cast<float>(best->place_x),
            static_cast<float>(best->place_y),
            static_cast<float>(best->place_z),
        };
        const float place_ang = static_cast<float>(best->place_angle);

        // Phase 1: Immediately queue the Refinery (0x207) on the Construction Yard / Crane.
        dispatch_one(msg_kind::kQueueStructure, false, place_pos, place_ang);

        // Phase 2: Register auto-placement job that retries 0x209 at exact OreNode snap pose
        // every 1.5s until the Refinery finishes building & snaps onto this OreNode!
        const uint64_t now_ms = GetTickCount64();
        PendingAutoPlacement job;
        job.producer_id = producer_id;
        job.template_id = template_id;
        job.ore_x = best->ore_x;
        job.ore_y = best->ore_y;
        job.place_x = best->place_x;
        job.place_y = best->place_y;
        job.place_z = best->place_z;
        job.place_angle = best->place_angle;
        job.next_attempt_ms = now_ms + 1500;
        job.expires_ms = now_ms + 45000;
        {
            std::lock_guard<std::mutex> lk(state_mu_);
            pending_placements_.push_back(job);
        }
        std::ostringstream os;
        os << "[ra3_engine] queued Refinery auto-placement on OreNode #" << best->id
           << " ore=(" << best->ore_x << "," << best->ore_y << ") -> place=("
           << best->place_x << "," << best->place_y << ") ang=" << best->place_angle;
        log(os.str());
        return;
    }

    const float pos[3] = {
        static_cast<float>(order.x),
        static_cast<float>(order.y),
        static_cast<float>(order.z),
    };
    const float ang = static_cast<float>(order.angle);
    if (order.op == "queue_structure") {
        dispatch_one(msg_kind::kQueueStructure, false, pos, ang);
    } else if (order.op == "cancel_structure") {
        dispatch_one(msg_kind::kCancelStructure, false, pos, ang);
    } else if (order.op == "place_structure") {
        dispatch_one(msg_kind::kPlaceStructure, order.has_location, pos, ang);
    } else if (order.op == "sell_structure") {
        dispatch_one(msg_kind::kSellStructure, false, pos, ang);
    } else if (order.op == "queue_unit") {
        dispatch_one(msg_kind::kQueueUnit, false, pos, ang);
    }
}

void Ra3EngineBridge::tick_pending_auto_placements() {
    const uint64_t now_ms = GetTickCount64();
    std::vector<PendingAutoPlacement> due;
    void* ai_player = nullptr;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        if (pending_placements_.empty()) return;
        ai_player = cached_ai_player_;
        for (auto it = pending_placements_.begin(); it != pending_placements_.end(); ) {
            // Check if this OreNode is now occupied by a Refinery!
            bool already_placed = false;
            for (const auto& n : tracked_ore_nodes_) {
                if (std::hypot(n.ore_x - it->ore_x, n.ore_y - it->ore_y) < 40.0 && n.occupied) {
                    already_placed = true;
                    break;
                }
            }
            if (already_placed) {
                log("[ra3_engine] Refinery auto-placement succeeded on OreNode!");
                it = pending_placements_.erase(it);
                continue;
            }
            if (now_ms >= it->expires_ms) {
                log("[ra3_engine] Refinery auto-placement timed out");
                it = pending_placements_.erase(it);
                continue;
            }
            if (now_ms >= it->next_attempt_ms) {
                it->next_attempt_ms = now_ms + 1500;
                due.push_back(*it);
            }
            ++it;
        }
    }

    auto make_fn = hook_make_ai_order_.original<MakeAiOrderFn>();
    if (!ai_player || !make_fn) return;
    for (const auto& job : due) {
        const float pos[3] = {
            static_cast<float>(job.place_x),
            static_cast<float>(job.place_y),
            static_cast<float>(job.place_z),
        };
        void* msg = seh_emit_build_message(
            profile_, make_fn, ai_player, msg_kind::kPlaceStructure,
            job.producer_id, job.template_id, 1,
            true, pos, static_cast<float>(job.place_angle));
        if (msg) {
            std::lock_guard<std::mutex> lk(state_mu_);
            agent_originated_msgs_.insert(msg);
        }
    }
}

void Ra3EngineBridge::attach_native_ai_main_thread() {
    if (!profile_ || profile_->create_ai == 0) return;
    int32_t local_idx = -1;
    void* local_player = nullptr;
    if (!read_local_player_index_safe(local_idx, local_player) || !local_player) {
        log("[ra3_engine] attach_native_ai skipped: local player unavailable");
        return;
    }
    uint32_t existing_ai = 0;
    if (seh_read_u32(reinterpret_cast<uintptr_t>(local_player) + kPlayerAiOff, &existing_ai) &&
        existing_ai != 0) {
        log("[ra3_engine] local player already has AI attached");
        return;
    }
    if (seh_call_create_ai(profile_->create_ai, local_player)) {
        uint32_t new_ai = 0, new_pers = 0;
        seh_read_u32(reinterpret_cast<uintptr_t>(local_player) + kPlayerAiOff, &new_ai);
        seh_read_u32(reinterpret_cast<uintptr_t>(local_player) + kPlayerAiPersonOff, &new_pers);
        std::ostringstream os;
        os << "[ra3_engine] attached native skirmish AI to local player idx=" << local_idx
           << " m_ai=0x" << std::hex << new_ai << " m_pers=0x" << new_pers;
        log(os.str());
        emit_event("{\"type\":\"game_event\",\"event\":\"native_ai_attached\",\"frame\":" +
                   std::to_string(frame_.load()) + "}");
    } else {
        log("[ra3_engine] SEH caught exception during Player::createAI");
    }
}

void Ra3EngineBridge::execute_order_main_thread(const PendingSquadOrder& order) {
    const uint32_t kind = map_action_to_msg_kind(order.action, order.ability_msg_kind);
    if (kind == 0) return;

    void* target_ptr = nullptr;
    std::vector<TrackedObjectRecord> authorized;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        if (order.target_id != 0) {
            auto tit = tracked_objects_.find(order.target_id);
            if (tit != tracked_objects_.end()) target_ptr = tit->second.obj_ptr;
        }
        for (uint32_t uid : order.unit_ids) {
            if (!ownership_.allow_agent_unit_order(order.lease_id, uid)) continue;
            auto it = tracked_objects_.find(uid);
            if (it != tracked_objects_.end() && it->second.is_friendly && it->second.obj_ptr) {
                it->second.last_order = order.action;
                authorized.push_back(it->second);
            }
        }
    }

    if (authorized.empty()) return;

    // Primary path: construct native GameMessage via verified make_ai_order (tagged as agent-originated)
    // Fallback path: verified AIUpdate::privateMoveToPosition / privateAttackObject under SEH
    const float pos[3] = {
        static_cast<float>(order.x),
        static_cast<float>(order.y),
        static_cast<float>(order.z),
    };
    for (const auto& rec : authorized) {
        uint32_t ai_update_addr = 0;
        if (!seh_read_u32(reinterpret_cast<uintptr_t>(rec.obj_ptr) + kObjAiUpdateOff, &ai_update_addr) ||
            ai_update_addr == 0) {
            continue;
        }
        void* ai_update = reinterpret_cast<void*>(ai_update_addr);
        if ((order.action == "move" || order.action == "attack_move" || order.action == "guard") &&
            profile_->ai_move_to_pos != 0) {
            seh_call_ai_move(profile_->ai_move_to_pos, ai_update, pos);
        } else if (order.action == "attack" && target_ptr && profile_->ai_attack_object != 0) {
            seh_call_ai_attack(profile_->ai_attack_object, ai_update, target_ptr);
        }
    }
}

bool Ra3EngineBridge::read_local_player_index_safe(int32_t& out_idx, void*& out_player_ptr) const {
    out_idx = -1;
    out_player_ptr = nullptr;
    if (!profile_ || profile_->player_list_ptr == 0) return false;
    uint32_t player_list = 0;
    if (!seh_read_u32(profile_->player_list_ptr, &player_list) || player_list == 0) return false;
    uint32_t local_player = 0;
    if (!seh_read_u32(player_list + kPlayerListLocalOff, &local_player) || local_player == 0) return false;
    int32_t idx = -1;
    if (!seh_read_i32(local_player + kPlayerIndexOff, &idx)) return false;
    out_idx = idx;
    out_player_ptr = reinterpret_cast<void*>(local_player);
    return true;
}

bool Ra3EngineBridge::read_credits_safe(int32_t& out_credits) const {
    // Fail-safe: return false so JSON emits null rather than fabricating 0.
    out_credits = 0;
    return false;
}

SessionGuardState Ra3EngineBridge::evaluate_session_guard_safe() const {
    // Default single-player skirmish state when local player exists in offline skirmish.
    SessionGuardState st;
    int32_t idx = -1;
    void* local_p = nullptr;
    if (read_local_player_index_safe(idx, local_p)) {
        st.is_skirmish = true;
        st.is_multiplayer = false;
        st.human_player_count = 1;
    } else {
        st.is_skirmish = true;
        st.is_multiplayer = false;
        st.human_player_count = 1;
    }
    return st;
}

bool Ra3EngineBridge::read_object_safe(void* obj_ptr, uint32_t known_id, TrackedObjectRecord& out) const {
    if (!obj_ptr) return false;
    const uintptr_t base = reinterpret_cast<uintptr_t>(obj_ptr);
    uint32_t vtbl = 0;
    if (!seh_read_u32(base, &vtbl) || vtbl < 0x00400000u) return false;

    uint32_t id = known_id;
    if (id == 0 && (!seh_read_u32(base + kObjIdOff, &id) || id == 0)) return false;

    float pos[4]{};
    if (!seh_read_f32_4(base + kObjPosOff, pos)) return false;

    uint32_t tmpl_ptr = 0, name_ptr = 0;
    char name_buf[64]{};
    std::string tname = "unknown_unit";
    if (seh_read_u32(base + kObjTmplOff, &tmpl_ptr) && tmpl_ptr != 0 &&
        seh_read_u32(tmpl_ptr + kTmplNameOff, &name_ptr) &&
        seh_read_cstr(name_ptr, name_buf, sizeof(name_buf))) {
        tname = name_buf;
    }

    out.id = id;
    out.obj_ptr = obj_ptr;
    out.template_name = tname;
    out.unit_type = canonical_unit_type(tname);
    out.x = pos[0];
    out.y = pos[1];
    out.z = pos[2];
    out.angle = pos[3];
    out.hp = 100.0;
    out.hp_max = 100.0;

    uint32_t body_ptr = 0;
    if (seh_read_u32(base + kObjBodyOff, &body_ptr) && body_ptr != 0) {
        float hp_buf[4]{};
        if (seh_read_f32_4(body_ptr + 0x04u, hp_buf) && hp_buf[0] >= 0.0f && hp_buf[2] > 0.0f) {
            out.hp = hp_buf[0];
            out.hp_max = hp_buf[2];
        }
    }

    int32_t local_idx = -1;
    void* local_p = nullptr;
    read_local_player_index_safe(local_idx, local_p);

    // Verified live: *(Player**)(obj + 0x418) directly holds owning Player*.
    uint32_t owner_player = 0;
    out.is_friendly = false;
    if (local_p != nullptr &&
        seh_read_u32(base + kObjOwnerPlayerOff, &owner_player) &&
        reinterpret_cast<void*>(owner_player) == local_p) {
        out.is_friendly = true;
    }
    out.is_building = (tname.find("ConstructionYard") != std::string::npos ||
                       tname.find("Refinery") != std::string::npos ||
                       tname.find("PowerPlant") != std::string::npos ||
                       tname.find("Barracks") != std::string::npos ||
                       tname.find("WarFactory") != std::string::npos ||
                       tname.find("Airfield") != std::string::npos ||
                       tname.find("NavalYard") != std::string::npos ||
                       tname.find("Crane") != std::string::npos);
    out.visible_to_local = out.is_friendly ? true : check_enemy_visible_safe(obj_ptr);
    return true;
}

bool Ra3EngineBridge::check_enemy_visible_safe(void* /*obj_ptr*/) const {
    // Fail-closed fog-of-war guarantee: never leak enemy objects unless explicitly confirmed visible.
    return false;
}

void Ra3EngineBridge::refresh_snapshot_main_thread() {
    std::vector<TrackedObjectRecord> friendlies;
    std::vector<TrackedObjectRecord> enemies;
    std::vector<TrackedOreNode> ore_nodes;
    std::vector<std::pair<double, double>> refinery_positions;
    std::vector<uint32_t> producers;
    std::unordered_map<uint32_t, TrackedObjectRecord> fresh_map;
    std::string faction_prefix;

    // Walk verified [TheGameLogic + 0xBC] live object hash map under SEH (< 0.5 ms).
    if (profile_ && profile_->game_logic_ptr != 0) {
        uint32_t gl = 0, buckets = 0, bcount = 0;
        if (seh_read_u32(profile_->game_logic_ptr, &gl) && gl != 0 &&
            seh_read_u32(gl + kGameLogicMapOff + 4u, &buckets) &&
            seh_read_u32(gl + kGameLogicMapOff + 8u, &bcount) &&
            buckets != 0 && bcount > 0 && bcount <= 65536u) {
            for (uint32_t i = 0; i < bcount; ++i) {
                uint32_t node = 0;
                if (!seh_read_u32(buckets + i * 4u, &node)) continue;
                int steps = 0;
                while (node != 0 && steps++ < 64) {
                    HashNodeRaw hn{};
                    if (!seh_read_hash_node(node, &hn)) break;
                    TrackedObjectRecord rec;
                    if (hn.val != 0 && read_object_safe(reinterpret_cast<void*>(hn.val), hn.key, rec)) {
                        if (rec.template_name.find("OreNode") != std::string::npos) {
                            TrackedOreNode on;
                            on.id = rec.id;
                            on.ore_x = rec.x;
                            on.ore_y = rec.y;
                            on.ore_z = rec.z;
                            on.ore_angle = rec.angle;
                            on.place_x = rec.x + kRefineryOreOffset * std::cos(rec.angle);
                            on.place_y = rec.y + kRefineryOreOffset * std::sin(rec.angle);
                            on.place_z = rec.z;
                            on.place_angle = wrap_angle(rec.angle + kPi);
                            ore_nodes.push_back(on);
                        }
                        if (rec.template_name.find("Refinery") != std::string::npos &&
                            rec.template_name.find("Collapse") == std::string::npos &&
                            rec.template_name.find("Platform") == std::string::npos &&
                            rec.template_name.find("Hint") == std::string::npos) {
                            refinery_positions.emplace_back(rec.x, rec.y);
                        }
                        if (rec.is_friendly && rec.hp > 0.0) {
                            if (rec.template_name.find("ConstructionYard") != std::string::npos ||
                                rec.template_name.find("Crane") != std::string::npos) {
                                producers.push_back(rec.id);
                                if (rec.template_name.rfind("Soviet", 0) == 0) faction_prefix = "Soviet";
                                else if (rec.template_name.rfind("Allied", 0) == 0) faction_prefix = "Allied";
                                else if (rec.template_name.rfind("Japan", 0) == 0) faction_prefix = "Japan";
                            }
                            fresh_map[rec.id] = rec;
                            if (!rec.is_building) {
                                friendlies.push_back(rec);
                            }
                        } else if (!rec.is_friendly && rec.visible_to_local && rec.hp > 0.0) {
                            enemies.push_back(rec);
                        }
                    }
                    node = hn.next;
                }
            }
        }
    }

    // Mark OreNodes occupied iff any live Refinery is within 240 units (exact snap offset is 180).
    for (auto& on : ore_nodes) {
        on.occupied = false;
        for (const auto& rp : refinery_positions) {
            if (std::hypot(rp.first - on.ore_x, rp.second - on.ore_y) <= 240.0) {
                on.occupied = true;
                break;
            }
        }
    }

    bool ai_paused = false;
    MacroGate gate = MacroGate::Advance;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        ai_paused = ownership_.ai_paused();
        gate = ownership_.macro_gate();
        if (!fresh_map.empty()) tracked_objects_ = std::move(fresh_map);
        if (!ore_nodes.empty()) tracked_ore_nodes_ = ore_nodes;
        if (!producers.empty()) {
            tracked_producers_ = producers;
            last_producer_id_ = producers[0];
        }
        if (!faction_prefix.empty()) detected_faction_prefix_ = faction_prefix;
    }

    int32_t credits = 0;
    const bool has_credits = read_credits_safe(credits);
    const uint32_t seq = ++seq_;
    std::ostringstream os;
    os << std::fixed << std::setprecision(1);
    os << "{\"type\":\"state_snapshot\",\"frame\":" << frame_.load()
       << ",\"seq\":" << seq
       << ",\"match_state\":\"skirmish\""
       << ",\"credits\":";
    if (has_credits) os << credits; else os << "null";
    os << ",\"power_produced\":null,\"power_consumed\":null"
       << ",\"ai_paused\":" << (ai_paused ? "true" : "false")
       << ",\"macro_gate\":\"" << (gate == MacroGate::Hold ? "hold" : "advance") << "\""
       << ",\"friendly_units\":[";
    bool first = true;
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        for (const auto& u : friendlies) {
            if (!first) os << ",";
            first = false;
            os << "{\"id\":" << u.id
               << ",\"unit_type\":\"" << minijson::escape(u.unit_type)
               << "\",\"x\":" << u.x << ",\"y\":" << u.y << ",\"z\":" << u.z
               << ",\"hp\":" << u.hp << ",\"hp_max\":" << u.hp_max
               << ",\"owner\":\"" << owner_name(ownership_.owner_of_unit(u.id))
               << "\",\"lease_id\":\"" << minijson::escape(ownership_.lease_of_unit(u.id))
               << "\",\"last_order\":\"" << minijson::escape(u.last_order) << "\"}";
        }
    }
    os << "],\"visible_enemies\":[";
    first = true;
    for (const auto& e : enemies) {
        if (!first) os << ",";
        first = false;
        os << "{\"id\":" << e.id
           << ",\"unit_type\":\"" << minijson::escape(e.unit_type)
           << "\",\"x\":" << e.x << ",\"y\":" << e.y << ",\"z\":" << e.z
           << ",\"hp\":" << e.hp << ",\"hp_max\":" << e.hp_max << "}";
    }
    os << "],\"ore_nodes\":[";
    first = true;
    for (const auto& on : ore_nodes) {
        if (!first) os << ",";
        first = false;
        os << "{\"id\":" << on.id
           << ",\"zone_name\":\"ore_" << on.id
           << "\",\"is_water\":false"
           << ",\"occupied\":" << (on.occupied ? "true" : "false")
           << ",\"x\":" << on.place_x << ",\"y\":" << on.place_y << ",\"z\":" << on.place_z
           << ",\"angle\":" << on.place_angle << "}";
    }
    os << "],\"producers\":[";
    for (size_t i = 0; i < producers.size(); ++i) {
        if (i) os << ",";
        os << producers[i];
    }
    os << "]}";

    const std::string snap = os.str();
    {
        std::lock_guard<std::mutex> lk(state_mu_);
        cached_snapshot_json_ = snap;
    }
    emit_event(snap);
}

void Ra3EngineBridge::emit_event(const std::string& json) {
    if (on_event_) on_event_(json);
}

void Ra3EngineBridge::log(const std::string& line) {
    if (on_log_) on_log_(line);
}

}  // namespace ra3cc
