#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "ownership.hpp"
#include "pe_verify.hpp"
#include "pipe_server.hpp"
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
std::unique_ptr<ra3cc::PipeServer> g_server;
std::atomic<bool> g_shutdown{false};
HANDLE g_init_thread = nullptr;

void write_log(const std::string& line) {
    char temp_dir[MAX_PATH]{};
    DWORD n = GetTempPathA(MAX_PATH, temp_dir);
    std::string log_path = (n > 0 ? std::string(temp_dir) : std::string(".\\")) + "ra3_co_commander_dll.log";
    std::ofstream f(log_path, std::ios::app);
    if (f) f << line << "\n";
}

std::string handle_ipc_request(const std::string& req) {
    std::string type;
    if (!ra3cc::minijson::get_string(req, "type", type)) {
        return "{\"type\":\"cmd_ack\",\"accepted\":false,\"reason\":\"missing_type\"}";
    }
    std::lock_guard<std::mutex> lk(g_state_mu);
    const DWORD pid = GetCurrentProcessId();

    if (type == "hello") {
        std::ostringstream os;
        os << "{\"type\":\"hello_ack\",\"protocol_version\":" << ra3cc::kIpcProtocolVersion
           << ",\"pid\":" << pid
           << ",\"build_tag\":\"" << ra3cc::minijson::escape(g_verify.build_tag) << "\""
           << ",\"verified\":" << (g_verify.passed ? "true" : "false")
           << ",\"mode\":\"diagnostic_bridge\""
           << ",\"active_leases\":" << g_ownership.active_lease_count() << "}";
        return os.str();
    }
    if (type == "heartbeat") {
        return "{\"type\":\"heartbeat_ack\",\"ok\":true}";
    }
    if (type == "lease_acquire") {
        std::string lease_id, task_id;
        std::vector<uint32_t> units;
        uint32_t ttl = 450, frame = 0;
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
           << "\",\"applied_unit_count\":" << res.leased_units.size() << "}";
        return os.str();
    }
    if (type == "lease_release") {
        std::string lease_id;
        ra3cc::minijson::get_string(req, "lease_id", lease_id);
        const bool ok = g_ownership.release_lease(lease_id);
        return std::string("{\"type\":\"cmd_ack\",\"op\":\"lease_release\",\"accepted\":") +
               (ok ? "true" : "false") + "}";
    }
    if (type == "estop") {
        bool pause_ai = false;
        ra3cc::minijson::get_bool(req, "pause_native_ai", pause_ai);
        const size_t released = g_ownership.estop(pause_ai);
        std::ostringstream os;
        os << "{\"type\":\"cmd_ack\",\"op\":\"estop\",\"accepted\":true,\"released_leases\":"
           << released << "}";
        return os.str();
    }
    return "{\"type\":\"cmd_ack\",\"accepted\":false,\"reason\":\"unsupported_in_diagnostic_mode\"}";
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

    std::string pipe_name = "\\\\.\\pipe\\RA3CoCommander." + std::to_string(GetCurrentProcessId());
    g_server = std::make_unique<ra3cc::PipeServer>(
        pipe_name,
        handle_ipc_request,
        []() {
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
        if (g_server) {
            g_server->stop();
            g_server.reset();
        }
        if (g_init_thread) {
            WaitForSingleObject(g_init_thread, 1000);
            CloseHandle(g_init_thread);
            g_init_thread = nullptr;
        }
    }
    return TRUE;
}
