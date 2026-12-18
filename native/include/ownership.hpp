#pragma once
#include <algorithm>
#include <cstdint>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace ra3cc {

enum class DelegationMode {
    Selected = 0,  // Default owner is PLAYER; explicitly delegated items belong to NATIVE_AI
    Full     = 1,  // Default owner is NATIVE_AI; explicitly reclaimed items belong to PLAYER
};

enum class ControlOwner {
    Player     = 0,
    NativeAI   = 1,
    AgentLease = 2,
};

enum class MacroGate {
    Advance = 0,
    Hold    = 1,
};

inline const char* owner_name(ControlOwner o) {
    switch (o) {
        case ControlOwner::Player: return "PLAYER";
        case ControlOwner::NativeAI: return "NATIVE_AI";
        case ControlOwner::AgentLease: return "AGENT_LEASE";
    }
    return "UNKNOWN";
}

struct SquadLease {
    std::string lease_id;
    std::string task_id;
    std::vector<uint32_t> unit_ids;
    uint32_t acquired_frame = 0;
    uint32_t expires_frame = 0;
};

struct LeaseAcquireResult {
    bool ok = false;
    std::string reason;
    std::vector<uint32_t> leased_units;
    std::vector<uint32_t> rejected_units;
};

struct ReclaimNotice {
    uint32_t unit_id = 0;
    std::string from_lease_id;
};

// Enforces strict three-way control priority:
//   PLAYER > AGENT_LEASE > NATIVE_AI
class OwnershipManager {
public:
    explicit OwnershipManager(DelegationMode mode = DelegationMode::Full)
        : mode_(mode) {}

    DelegationMode mode() const { return mode_; }
    void set_mode(DelegationMode mode) {
        mode_ = mode;
        ai_units_.clear();
        player_units_.clear();
        ai_buildings_.clear();
        player_buildings_.clear();
        leases_.clear();
        unit_to_lease_.clear();
    }

    bool ai_paused() const { return ai_paused_; }
    void set_ai_paused(bool paused) { ai_paused_ = paused; }

    MacroGate macro_gate() const { return macro_gate_; }
    void set_macro_gate(MacroGate gate) { macro_gate_ = gate; }

    // --- Unit delegation & reclaim ---
    void delegate_unit_to_ai(uint32_t unit_id) {
        if (!unit_id) return;
        remove_from_any_lease(unit_id);
        if (mode_ == DelegationMode::Selected) {
            ai_units_.insert(unit_id);
        } else {
            player_units_.erase(unit_id);
        }
    }

    ReclaimNotice reclaim_unit_to_player(uint32_t unit_id) {
        ReclaimNotice notice{unit_id, ""};
        if (!unit_id) return notice;
        notice.from_lease_id = remove_from_any_lease(unit_id);
        if (mode_ == DelegationMode::Selected) {
            ai_units_.erase(unit_id);
        } else {
            player_units_.insert(unit_id);
        }
        return notice;
    }

    // --- Building delegation & reclaim ---
    void delegate_building_to_ai(uint32_t building_id) {
        if (!building_id) return;
        if (mode_ == DelegationMode::Selected) {
            ai_buildings_.insert(building_id);
        } else {
            player_buildings_.erase(building_id);
        }
    }

    void reclaim_building_to_player(uint32_t building_id) {
        if (!building_id) return;
        if (mode_ == DelegationMode::Selected) {
            ai_buildings_.erase(building_id);
        } else {
            player_buildings_.insert(building_id);
        }
    }

    // Production ownership inheritance evaluated at unit birth time.
    ControlOwner on_unit_born(uint32_t unit_id, uint32_t producer_building_id) {
        const ControlOwner producer_owner = owner_of_building(producer_building_id);
        if (producer_owner == ControlOwner::NativeAI) {
            delegate_unit_to_ai(unit_id);
            return ControlOwner::NativeAI;
        }
        reclaim_unit_to_player(unit_id);
        return ControlOwner::Player;
    }

    void on_unit_destroyed(uint32_t unit_id) {
        remove_from_any_lease(unit_id);
        ai_units_.erase(unit_id);
        player_units_.erase(unit_id);
    }

    // --- Multi-squad lease management ---
    LeaseAcquireResult acquire_lease(const std::string& lease_id,
                                     const std::string& task_id,
                                     const std::vector<uint32_t>& requested_units,
                                     uint32_t current_frame,
                                     uint32_t ttl_frames) {
        LeaseAcquireResult res;
        if (lease_id.empty()) {
            res.reason = "empty_lease_id";
            return res;
        }
        if (ttl_frames == 0) {
            res.reason = "zero_ttl";
            return res;
        }
        if (leases_.find(lease_id) != leases_.end()) {
            res.reason = "duplicate_lease_id";
            return res;
        }

        std::unordered_set<uint32_t> seen;
        for (uint32_t uid : requested_units) {
            if (!uid || !seen.insert(uid).second) continue;
            if (owner_of_unit(uid) == ControlOwner::NativeAI) {
                res.leased_units.push_back(uid);
            } else {
                res.rejected_units.push_back(uid);
            }
        }
        if (res.leased_units.empty()) {
            res.reason = "no_eligible_native_ai_units";
            return res;
        }

        SquadLease lease;
        lease.lease_id = lease_id;
        lease.task_id = task_id;
        lease.unit_ids = res.leased_units;
        lease.acquired_frame = current_frame;
        lease.expires_frame = current_frame + ttl_frames;
        for (uint32_t uid : lease.unit_ids) {
            unit_to_lease_[uid] = lease_id;
        }
        leases_[lease_id] = std::move(lease);
        res.ok = true;
        res.reason = "ok";
        return res;
    }

    bool renew_lease(const std::string& lease_id, uint32_t current_frame, uint32_t ttl_frames) {
        auto it = leases_.find(lease_id);
        if (it == leases_.end() || ttl_frames == 0) return false;
        it->second.expires_frame = current_frame + ttl_frames;
        return true;
    }

    bool release_lease(const std::string& lease_id) {
        auto it = leases_.find(lease_id);
        if (it == leases_.end()) return false;
        for (uint32_t uid : it->second.unit_ids) {
            unit_to_lease_.erase(uid);
        }
        leases_.erase(it);
        return true;
    }

    std::vector<std::string> expire_leases(uint32_t current_frame) {
        std::vector<std::string> expired;
        for (const auto& kv : leases_) {
            if (current_frame >= kv.second.expires_frame) {
                expired.push_back(kv.first);
            }
        }
        for (const auto& id : expired) {
            release_lease(id);
        }
        return expired;
    }

    size_t release_all_leases() {
        const size_t n = leases_.size();
        leases_.clear();
        unit_to_lease_.clear();
        return n;
    }

    size_t estop(bool pause_native_ai) {
        const size_t released = release_all_leases();
        if (pause_native_ai) {
            ai_paused_ = true;
        }
        return released;
    }

    // --- Queries & order filters ---
    ControlOwner owner_of_unit(uint32_t unit_id) const {
        if (is_base_player_unit(unit_id)) return ControlOwner::Player;
        if (unit_to_lease_.find(unit_id) != unit_to_lease_.end()) return ControlOwner::AgentLease;
        return ControlOwner::NativeAI;
    }

    std::string lease_of_unit(uint32_t unit_id) const {
        auto it = unit_to_lease_.find(unit_id);
        return it != unit_to_lease_.end() ? it->second : "";
    }

    ControlOwner owner_of_building(uint32_t building_id) const {
        if (mode_ == DelegationMode::Selected) {
            return ai_buildings_.count(building_id) ? ControlOwner::NativeAI : ControlOwner::Player;
        }
        return player_buildings_.count(building_id) ? ControlOwner::Player : ControlOwner::NativeAI;
    }

    bool allow_native_ai_unit_order(uint32_t unit_id) const {
        if (ai_paused_) return false;
        return owner_of_unit(unit_id) == ControlOwner::NativeAI;
    }

    bool allow_native_ai_production_order(uint32_t building_id) const {
        if (ai_paused_ || macro_gate_ == MacroGate::Hold) return false;
        return owner_of_building(building_id) == ControlOwner::NativeAI;
    }

    bool allow_agent_unit_order(const std::string& lease_id, uint32_t unit_id) const {
        if (is_base_player_unit(unit_id)) return false;
        auto it = unit_to_lease_.find(unit_id);
        return it != unit_to_lease_.end() && it->second == lease_id;
    }

    size_t active_lease_count() const { return leases_.size(); }

private:
    bool is_base_player_unit(uint32_t unit_id) const {
        if (mode_ == DelegationMode::Selected) {
            return ai_units_.count(unit_id) == 0;
        }
        return player_units_.count(unit_id) != 0;
    }

    std::string remove_from_any_lease(uint32_t unit_id) {
        auto it = unit_to_lease_.find(unit_id);
        if (it == unit_to_lease_.end()) return "";
        const std::string lid = it->second;
        unit_to_lease_.erase(it);
        auto lit = leases_.find(lid);
        if (lit != leases_.end()) {
            auto& vec = lit->second.unit_ids;
            vec.erase(std::remove(vec.begin(), vec.end(), unit_id), vec.end());
            if (vec.empty()) leases_.erase(lit);
        }
        return lid;
    }

    DelegationMode mode_;
    bool ai_paused_ = false;
    MacroGate macro_gate_ = MacroGate::Advance;
    std::unordered_set<uint32_t> ai_units_;
    std::unordered_set<uint32_t> player_units_;
    std::unordered_set<uint32_t> ai_buildings_;
    std::unordered_set<uint32_t> player_buildings_;
    std::unordered_map<std::string, SquadLease> leases_;
    std::unordered_map<uint32_t, std::string> unit_to_lease_;
};

}  // namespace ra3cc
