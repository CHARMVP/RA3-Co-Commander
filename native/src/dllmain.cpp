#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "ownership.hpp"
#include "pe_verify.hpp"
#include "pipe_server.hpp"
#include "ra3_engine.hpp"
#include <atomic>
#include <fstream>
#include <memory>
#include <mutex>
#include <sstream>
#include <string>

namespace {

std::mutex g_state_mu;
ra3cc::OwnershipManager g_ownership(ra3cc::DelegationMode::Full);
ra3cc::VerifyResult g_verify{};
std::unique_ptr<ra3cc::Ra3EngineBridge> g_engine;
std::unique_ptr<ra3cc::PipeServer> g_server;
std::atomic<bool> g_shutdown{false};
std::atomic<bool> g_push_enabled{false};
HANDLE g_init_thread = nullptr;

void write_log(const std::string& line) {
    char temp_dir[MAX_PATH]{};
    DWORD n = GetTempPathA(MAX_PATH, temp_dir);
    std::string log_path = (n > 0 ? std::string(temp_dir) : std::string(".\\")) + "ra3_co_commander_dll.log";
    std::ofstream f(log_path, std::ios::app);
    if (f) f << line << "\n";
}

void on_engine_event(const std::string& json_frame) {
    if (!g_push_enabled.load()) return;
    if (g_server) {
        g_server->push_frame(json_frame);
    }
}

std::string handle_ipc_request(const std::string& req) {
    std::string type;
    if (!ra3cc::minijson::get_string(req, "type", type)) {
        return "{\"type\":\"cmd_ack\",\"accepted\":false,\"reason\":\"missing_type\"}";
    }
    const DWORD pid = GetCurrentProcessId();

    if (type == "hello") {
        std::lock_guard<std::mutex> lk(g_state_mu);
        const bool hooked = g_engine && g_engine->hooks_installed();
        const bool sp_ok = g_engine ? g_engine->session_guard().allow_activation() : false;
        std::ostringstream os;
        os << "{\"type\":\"hello_ack\",\"protocol_version\":" << ra3cc::kIpcProtocolVersion
           << ",\"pid\":" << pid
           << ",\"build_tag\":\"" << ra3cc::minijson::escape(g_verify.build_tag) << "\""
           << ",\"verified\":" << (g_verify.passed ? "true" : "false")
           << ",\"mode\":\"" << (hooked ? "live_bridge" : "diagnostic_bridge") << "\""
           << ",\"singleplayer_allowed\":" << (sp_ok ? "true" : "false")
           << ",\"active_leases\":" << g_ownership.active_lease_count() << "}";
        return os.str();
    }
    if (type == "heartbeat") {
        std::lock_guard<std::mutex> lk(g_state_mu);
        std::ostringstream os;
        os << "{\"type\":\"heartbeat_ack\",\"ok\":true,\"frame\":"
           << (g_engine ? g_engine->current_frame() : 0u)
           << ",\"active_leases\":" << g_ownership.active_lease_count() << "}";
        return os.str();
    }
    if (type == "subscribe_push") {
        bool enabled = true;
        ra3cc::minijson::get_bool(req, "enabled", enabled);
        g_push_enabled.store(enabled);
        return std::string("{\"type\":\"cmd_ack\",\"op\":\"subscribe_push\",\"accepted\":true}");
    }
    if (type == "get_snapshot") {
        if (g_engine) return g_engine->latest_snapshot_json();
        return "{\"type\":\"state_snapshot\",\"frame\":0,\"seq\":0,\"friendly_units\":[],\"visible_enemies\":[]}";
    }

    // Fail-closed single-player skirmish guard for all mutating commands.
    if (g_engine && !g_engine->session_guard().allow_activation()) {
        return "{\"type\":\"cmd_ack\",\"accepted\":false,\"reason\":\"multiplayer_blocked\"}";
    }

    if (type == "lease_acquire") {
        std::lock_guard<std::mutex> lk(g_state_mu);
        std::string lease_id, task_id;
        std::vector<uint32_t> units;
        uint32_t ttl = 450;
        uint32_t frame = g_engine ? g_engine->current_frame() : 0u;
        ra3cc::minijson::get_string(req, "lease_id", lease_id);
        ra3cc::minijson::get_string(req, "task_id", task_id);
        ra3cc::minijson::get_uint_array(req, "unit_ids", units);
        ra3cc::minijson::get_uint(req, "ttl_frames", ttl);
        ra3cc::minijson::get_uint(req, "frame", frame);
        auto res = g_ownership.acquire_lease(lease_id, task_id, units, frame, ttl);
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
        std::lock_guard<std::mutex> lk(g_state_mu);
        std::string lease_id;
        uint32_t ttl = 450;
        ra3cc::minijson::get_string(req, "lease_id", lease_id);
        ra3cc::minijson::get_uint(req, "ttl_frames", ttl);
        const uint32_t frame = g_engine ? g_engine->current_frame() : 0u;
        const bool ok = g_ownership.renew_lease(lease_id, frame, ttl);
        return std::string("{\"type\":\"cmd_ack\",\"op\":\"lease_renew\",\"accepted\":") +
               (ok ? "true" : "false") + "}";
    }
    if (type == "lease_release") {
        std::lock_guard<std::mutex> lk(g_state_mu);
        std::string lease_id;
        ra3cc::minijson::get_string(req, "lease_id", lease_id);
        const bool ok = g_ownership.release_lease(lease_id);
        return std::string("{\"type\":\"cmd_ack\",\"op\":\"lease_release\",\"accepted\":") +
               (ok ? "true" : "false") + "}";
    }
    if (type == "squad_order") {
        ra3cc::PendingSquadOrder ord;
        ra3cc::minijson::get_string(req, "lease_id", ord.lease_id);
        ra3cc::minijson::get_string(req, "action", ord.action);
        ra3cc::minijson::get_uint_array(req, "unit_ids", ord.unit_ids);
        ra3cc::minijson::get_double(req, "x", ord.x);
        ra3cc::minijson::get_double(req, "y", ord.y);
        ra3cc::minijson::get_double(req, "z", ord.z);
        ra3cc::minijson::get_uint(req, "target_id", ord.target_id);
        ra3cc::minijson::get_uint(req, "ability_msg_kind", ord.ability_msg_kind);

        size_t authorized_count = 0;
        {
            std::lock_guard<std::mutex> lk(g_state_mu);
            for (uint32_t uid : ord.unit_ids) {
                if (g_ownership.allow_agent_unit_order(ord.lease_id, uid)) {
                    ++authorized_count;
                }
            }
        }
        if (authorized_count == 0) {
            return "{\"type\":\"cmd_ack\",\"op\":\"squad_order\",\"accepted\":false,\"reason\":\"no_authorized_units\",\"applied_unit_count\":0}";
        }
        if (g_engine) {
            g_engine->enqueue_squad_order(std::move(ord));
        }
        std::ostringstream os;
        os << "{\"type\":\"cmd_ack\",\"op\":\"squad_order\",\"accepted\":true,\"reason\":\"queued\",\"applied_unit_count\":"
           << authorized_count << "}";
        return os.str();
    }
    if (type == "build_order") {
        ra3cc::PendingBuildOrder bord;
        ra3cc::minijson::get_string(req, "op", bord.op);
        ra3cc::minijson::get_string(req, "structure", bord.structure);
        ra3cc::minijson::get_uint(req, "producer_id", bord.producer_id);
        ra3cc::minijson::get_uint(req, "template_id", bord.template_id);
        ra3cc::minijson::get_uint(req, "slot_or_count", bord.slot_or_count);
        const bool has_x = ra3cc::minijson::get_double(req, "x", bord.x);
        const bool has_y = ra3cc::minijson::get_double(req, "y", bord.y);
        ra3cc::minijson::get_double(req, "z", bord.z);
        ra3cc::minijson::get_double(req, "angle", bord.angle);
        bord.has_location = has_x && has_y;
        if (bord.op.empty()) {
            return "{\"type\":\"cmd_ack\",\"op\":\"build_order\",\"accepted\":false,\"reason\":\"missing_op\"}";
        }
        if (g_engine) {
            g_engine->enqueue_build_order(std::move(bord));
        }
        return "{\"type\":\"cmd_ack\",\"op\":\"build_order\",\"accepted\":true,\"reason\":\"queued\"}";
    }
    if (type == "delegation_update") {
        std::lock_guard<std::mutex> lk(g_state_mu);
        bool pause_ai = g_ownership.ai_paused();
        std::string gate;
        if (ra3cc::minijson::get_bool(req, "ai_paused", pause_ai)) {
            g_ownership.set_ai_paused(pause_ai);
        }
        if (ra3cc::minijson::get_string(req, "macro_gate", gate)) {
            g_ownership.set_macro_gate(gate == "hold" ? ra3cc::MacroGate::Hold : ra3cc::MacroGate::Advance);
        }
        return "{\"type\":\"cmd_ack\",\"op\":\"delegation_update\",\"accepted\":true}";
    }
    if (type == "attach_native_ai") {
        if (g_engine) g_engine->request_attach_native_ai();
        return "{\"type\":\"cmd_ack\",\"op\":\"attach_native_ai\",\"accepted\":true}";
    }
    if (type == "set_capture_mode") {
        bool enabled = false;
        ra3cc::minijson::get_bool(req, "enabled", enabled);
        if (g_engine) g_engine->set_capture_mode(enabled);
        return "{\"type\":\"cmd_ack\",\"op\":\"set_capture_mode\",\"accepted\":true}";
    }
    if (type == "estop") {
        bool pause_ai = false;
        ra3cc::minijson::get_bool(req, "pause_native_ai", pause_ai);
        if (g_engine) g_engine->on_estop();
        size_t released = 0;
        bool ai_paused = false;
        {
            std::lock_guard<std::mutex> lk(g_state_mu);
            released = g_ownership.estop(pause_ai);
            ai_paused = g_ownership.ai_paused();
        }
        std::ostringstream os;
        os << "{\"type\":\"cmd_ack\",\"op\":\"estop\",\"accepted\":true,\"released_leases\":"
           << released << ",\"ai_paused\":" << (ai_paused ? "true" : "false") << "}";
        return os.str();
    }
    return "{\"type\":\"cmd_ack\",\"accepted\":false,\"reason\":\"unknown_type\"}";
}

DWORD WINAPI InitThread(LPVOID) {
    HMODULE main_mod = GetModuleHandleA(nullptr);
    g_verify = ra3cc::verify_in_process(main_mod);
    std::ostringstream log;
    log << "[ra3_co_commander.dll] pid=" << GetCurrentProcessId()
        << " verified=" << (g_verify.passed ? "PASS" : "FAIL")
        << " build=" << g_verify.build_tag
        << " checks=" << g_verify.checks.size();
    if (!g_verify.error.empty()) log << " error=" << g_verify.error;
    write_log(log.str());

    // Fail-closed: refuse to open bridge or install any hooks if PE/AOB fails.
    if (!g_verify.passed || g_shutdown.load()) {
        return 0;
    }

    const ra3cc::BuildProfile* prof = ra3cc::find_profile_by_stamp(g_verify.timestamp);
    g_engine = std::make_unique<ra3cc::Ra3EngineBridge>(
        prof, g_ownership, on_engine_event, write_log);
    if (!g_engine->install_hooks()) {
        write_log("[ra3_co_commander.dll] hook installation failed; staying in fail-closed diagnostic mode");
    }

    std::string pipe_name = "\\\\.\\pipe\\RA3CoCommander." + std::to_string(GetCurrentProcessId());
    g_server = std::make_unique<ra3cc::PipeServer>(
        pipe_name,
        handle_ipc_request,
        []() {
            g_push_enabled.store(false);
            if (g_engine) g_engine->on_estop();
            std::lock_guard<std::mutex> lk(g_state_mu);
            const size_t n = g_ownership.release_all_leases();
            if (n > 0) write_log("[ra3_co_commander.dll] watchdog released " + std::to_string(n) + " leases");
        },
        1500);
    if (g_server->start()) {
        write_log("[ra3_co_commander.dll] listening on " + pipe_name);
    } else {
        write_log("[ra3_co_commander.dll] failed to start PipeServer");
    }
    return 0;
}

}  // namespace

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(hModule);
        g_init_thread = CreateThread(nullptr, 0, InitThread, nullptr, 0, nullptr);
    } else if (reason == DLL_PROCESS_DETACH) {
        g_shutdown.store(true);
        g_push_enabled.store(false);
        if (g_server) {
            g_server->stop();
            g_server.reset();
        }
        if (g_engine) {
            g_engine->uninstall_hooks();
            g_engine.reset();
        }
        if (g_init_thread) {
            WaitForSingleObject(g_init_thread, 1000);
            CloseHandle(g_init_thread);
            g_init_thread = nullptr;
        }
    }
    return TRUE;
}
