#pragma once
#include "build_profile.hpp"
#include "ownership.hpp"
#include "x86_hook.hpp"
#include <atomic>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace ra3cc {

// Verified RA3 v1.12 GameMessage kinds (matching config/controls/native_orders_1.12.yaml)
namespace msg_kind {
constexpr uint32_t kQueueUnit        = 0x205u;
constexpr uint32_t kCancelUnit       = 0x206u;
constexpr uint32_t kQueueStructure   = 0x207u;
constexpr uint32_t kCancelStructure  = 0x208u;
constexpr uint32_t kPlaceStructure   = 0x209u;
constexpr uint32_t kSellStructure    = 0x20Au;
constexpr uint32_t kAttack           = 0x20Du;
constexpr uint32_t kMove             = 0x214u;
constexpr uint32_t kAttackMove       = 0x215u;
constexpr uint32_t kGuard            = 0x218u;
constexpr uint32_t kStop             = 0x21Au;
constexpr uint32_t kSelectBegin      = 0x1F5u;
constexpr uint32_t kSelectEnd        = 0x1F7u;  // Verified from dispatch @ 0x004F24B0: only 0x1F5..0x1F7 are selection msgs
}  // namespace msg_kind

// Single-player skirmish compliance guard (fail-closed against multiplayer/online sessions).
struct SessionGuardState {
    bool is_skirmish = false;
    bool is_multiplayer = false;
    uint32_t human_player_count = 0;

    bool allow_activation() const {
        return is_skirmish && !is_multiplayer && human_player_count <= 1;
    }
};

struct PendingSquadOrder {
    std::string lease_id;
    std::string action;  // move | attack_move | attack | guard | stop | ability
    std::vector<uint32_t> unit_ids;
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
    uint32_t target_id = 0;
    uint32_t ability_msg_kind = 0;  // optional explicit GameMessage kind for F-ability
};

// Low-level Agent primitive for direct building/production control (e.g. Refinery on OreNode).
struct PendingBuildOrder {
    std::string op;         // queue_structure | cancel_structure | place_structure | sell_structure | queue_unit | build_refinery_at_ore
    std::string structure;  // semantic name: refinery | power_plant | barracks | war_factory | airfield | naval_yard
    uint32_t producer_id = 0;  // 0 = auto-select tracked local Construction Yard / Crane
    uint32_t template_id = 0;  // 0 = auto-select observed/configured template ID
    uint32_t slot_or_count = 1;
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
    double angle = 0.0;
    bool has_location = false;
};

struct TrackedObjectRecord {
    uint32_t id = 0;
    void* obj_ptr = nullptr;
    std::string unit_type = "unknown_unit";
    std::string template_name;
    bool is_friendly = false;
    bool is_building = false;
    bool visible_to_local = false;
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
    double angle = 0.0;
    double hp = 0.0;
    double hp_max = 1.0;
    std::string last_order = "idle";
};

struct TrackedOreNode {
    uint32_t id = 0;
    double ore_x = 0.0;
    double ore_y = 0.0;
    double ore_z = 0.0;
    double ore_angle = 0.0;
    // Exact RA3 Refinery snap pose: ore + 180*(cos,sin), ore_angle + pi
    double place_x = 0.0;
    double place_y = 0.0;
    double place_z = 0.0;
    double place_angle = 0.0;
    bool occupied = false;
};

struct PendingAutoPlacement {
    uint32_t producer_id = 0;
    uint32_t template_id = 0;
    double ore_x = 0.0;
    double ore_y = 0.0;
    double place_x = 0.0;
    double place_y = 0.0;
    double place_z = 0.0;
    double place_angle = 0.0;
    uint64_t next_attempt_ms = 0;
    uint64_t expires_ms = 0;
};

// Thread-safe queue ensuring IPC worker threads NEVER invoke game engine routines directly.
class MainThreadCommandQueue {
public:
    void push_order(PendingSquadOrder order) {
        std::lock_guard<std::mutex> lk(mu_);
        orders_.push_back(std::move(order));
    }

    void push_build_order(PendingBuildOrder order) {
        std::lock_guard<std::mutex> lk(mu_);
        build_orders_.push_back(std::move(order));
    }

    void request_attach_native_ai() {
        std::lock_guard<std::mutex> lk(mu_);
        attach_ai_requested_ = true;
    }

    void clear() {
        std::lock_guard<std::mutex> lk(mu_);
        orders_.clear();
        build_orders_.clear();
        attach_ai_requested_ = false;
    }

    std::vector<PendingSquadOrder> drain_orders() {
        std::lock_guard<std::mutex> lk(mu_);
        std::vector<PendingSquadOrder> out(orders_.begin(), orders_.end());
        orders_.clear();
        return out;
    }

    std::vector<PendingBuildOrder> drain_build_orders() {
        std::lock_guard<std::mutex> lk(mu_);
        std::vector<PendingBuildOrder> out(build_orders_.begin(), build_orders_.end());
        build_orders_.clear();
        return out;
    }

    bool consume_attach_ai_request() {
        std::lock_guard<std::mutex> lk(mu_);
        bool v = attach_ai_requested_;
        attach_ai_requested_ = false;
        return v;
    }

    size_t pending_count() const {
        std::lock_guard<std::mutex> lk(mu_);
        return orders_.size() + build_orders_.size();
    }

private:
    mutable std::mutex mu_;
    std::deque<PendingSquadOrder> orders_;
    std::deque<PendingBuildOrder> build_orders_;
    bool attach_ai_requested_ = false;
};

// Full L1 in-process RA3 v1.12 bridge:
// - Hooks born_target, make_ai_order, and dispatch via InlineHook
// - Isolates Native AI private selection from player UI selection
// - Enforces PLAYER > AGENT_LEASE > NATIVE_AI + MacroGate
// - Dispatches Agent orders strictly on the game main thread under SEH protection
// - Collects fog-of-war compliant battlefield snapshots & discrete events
class Ra3EngineBridge {
public:
    using EventCallback = std::function<void(const std::string& json_frame)>;
    using LogCallback = std::function<void(const std::string& line)>;

    Ra3EngineBridge(const BuildProfile* profile,
                    OwnershipManager& ownership,
                    EventCallback on_event,
                    LogCallback on_log);
    ~Ra3EngineBridge();

    bool install_hooks();
    void uninstall_hooks();
    bool hooks_installed() const { return hooks_installed_.load(); }

    // Safe to call from IPC thread:
    void enqueue_squad_order(PendingSquadOrder order);
    void enqueue_build_order(PendingBuildOrder order);
    void request_attach_native_ai();
    void on_estop();
    void set_capture_mode(bool enabled) { capture_mode_.store(enabled); }
    bool capture_mode() const { return capture_mode_.load(); }
    std::string latest_snapshot_json() const;
    uint32_t current_frame() const { return frame_.load(); }
    SessionGuardState session_guard() const;

    // Hook entry points (invoked on RA3 game main thread):
    void on_born_hook(void* self, void* born_obj, void* producer_obj);
    void* on_make_ai_order_hook(void* ai_player, uint32_t msg_type);
    bool on_dispatch_hook(void* dispatcher, void* game_msg, uint32_t flag);

private:
    void drain_main_thread_commands();
    void execute_order_main_thread(const PendingSquadOrder& order);
    void execute_build_order_main_thread(const PendingBuildOrder& order);
    void tick_pending_auto_placements();
    void attach_native_ai_main_thread();
    void refresh_snapshot_main_thread();
    uint32_t lookup_template_id_safe(const std::string& exact_name) const;
    bool read_object_safe(void* obj_ptr, uint32_t known_id, TrackedObjectRecord& out) const;
    bool check_enemy_visible_safe(void* obj_ptr) const;
    bool read_local_player_index_safe(int32_t& out_idx, void*& out_player_ptr) const;
    bool read_credits_safe(int32_t& out_credits) const;
    SessionGuardState evaluate_session_guard_safe() const;
    void emit_event(const std::string& json);
    void log(const std::string& line);

    const BuildProfile* profile_ = nullptr;
    OwnershipManager& ownership_;
    EventCallback on_event_;
    LogCallback on_log_;

    InlineHook hook_born_;
    InlineHook hook_make_ai_order_;
    InlineHook hook_dispatch_;
    std::atomic<bool> hooks_installed_{false};
    std::atomic<bool> capture_mode_{false};
    std::atomic<uint32_t> frame_{1};
    std::atomic<uint32_t> seq_{0};

    MainThreadCommandQueue cmd_queue_;

    mutable std::mutex state_mu_;
    std::unordered_map<uint32_t, TrackedObjectRecord> tracked_objects_;
    std::vector<TrackedOreNode> tracked_ore_nodes_;
    std::vector<uint32_t> tracked_producers_;
    std::vector<PendingAutoPlacement> pending_placements_;
    std::string detected_faction_prefix_ = "Soviet";
    std::unordered_set<void*> ai_originated_msgs_;
    std::unordered_set<void*> agent_originated_msgs_;
    std::vector<uint32_t> ai_private_selection_;
    void* cached_ai_player_ = nullptr;
    uint32_t last_producer_id_ = 0;
    uint32_t last_refinery_template_id_ = 0;
    std::string cached_snapshot_json_;
    SessionGuardState last_guard_{true, false, 1};
    uint64_t last_snapshot_ms_ = 0;
};

}  // namespace ra3cc
