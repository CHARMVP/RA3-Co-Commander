#define WIN32_LEAN_AND_MEAN
#include "pipe_server.hpp"
#include <windows.h>
#include <cctype>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <unordered_map>

namespace ra3cc {

namespace {

bool write_all_overlapped(HANDLE hPipe, const void* buf, DWORD len) {
    const auto* p = static_cast<const uint8_t*>(buf);
    DWORD written_total = 0;
    HANDLE ev = CreateEventA(nullptr, TRUE, FALSE, nullptr);
    if (!ev) return false;
    while (written_total < len) {
        ResetEvent(ev);
        OVERLAPPED ov{};
        ov.hEvent = ev;
        DWORD n = 0;
        BOOL ok = WriteFile(hPipe, p + written_total, len - written_total, &n, &ov);
        if (!ok) {
            DWORD err = GetLastError();
            if (err != ERROR_IO_PENDING) {
                CloseHandle(ev);
                return false;
            }
            DWORD w = WaitForSingleObject(ev, 2000);
            if (w != WAIT_OBJECT_0 || !GetOverlappedResult(hPipe, &ov, &n, FALSE)) {
                CancelIo(hPipe);
                CloseHandle(ev);
                return false;
            }
        }
        if (n == 0) {
            CloseHandle(ev);
            return false;
        }
        written_total += n;
    }
    CloseHandle(ev);
    return true;
}

enum class ReadStatus { Ok, Timeout, Closed, Stopped };

ReadStatus read_exact_overlapped(HANDLE hPipe, void* buf, DWORD len, HANDLE stop_ev, DWORD timeout_ms) {
    auto* p = static_cast<uint8_t*>(buf);
    DWORD read_total = 0;
    HANDLE ev = CreateEventA(nullptr, TRUE, FALSE, nullptr);
    if (!ev) return ReadStatus::Closed;

    while (read_total < len) {
        ResetEvent(ev);
        OVERLAPPED ov{};
        ov.hEvent = ev;
        DWORD n = 0;
        BOOL ok = ReadFile(hPipe, p + read_total, len - read_total, &n, &ov);
        if (!ok) {
            DWORD err = GetLastError();
            if (err != ERROR_IO_PENDING) {
                CloseHandle(ev);
                return ReadStatus::Closed;
            }
            HANDLE waits[2] = { ev, stop_ev };
            DWORD w = WaitForMultipleObjects(2, waits, FALSE, timeout_ms);
            if (w == WAIT_OBJECT_0 + 1) {
                CancelIo(hPipe);
                CloseHandle(ev);
                return ReadStatus::Stopped;
            }
            if (w == WAIT_TIMEOUT) {
                CancelIo(hPipe);
                DWORD dummy = 0;
                GetOverlappedResult(hPipe, &ov, &dummy, TRUE);
                CloseHandle(ev);
                return read_total == 0 ? ReadStatus::Timeout : ReadStatus::Closed;
            }
            if (w != WAIT_OBJECT_0 || !GetOverlappedResult(hPipe, &ov, &n, FALSE)) {
                CancelIo(hPipe);
                CloseHandle(ev);
                return ReadStatus::Closed;
            }
        }
        if (n == 0) {
            CloseHandle(ev);
            return ReadStatus::Closed;
        }
        read_total += n;
    }
    CloseHandle(ev);
    return ReadStatus::Ok;
}

bool send_frame_locked(HANDLE hPipe, const std::string& payload) {
    if (!hPipe || payload.size() > kMaxFrameBytes) return false;
    const uint32_t len = static_cast<uint32_t>(payload.size());
    if (!write_all_overlapped(hPipe, &len, sizeof(len))) return false;
    if (len > 0 && !write_all_overlapped(hPipe, payload.data(), len)) return false;
    return true;
}

}  // namespace

struct PipeStopHandle {
    HANDLE ev = nullptr;
};

static std::mutex g_stop_mu;
static std::unordered_map<const PipeServer*, HANDLE> g_stop_events;

PipeServer::PipeServer(std::string pipe_name,
                       RequestHandler on_request,
                       TimeoutHandler on_disconnect_or_timeout,
                       uint32_t heartbeat_timeout_ms)
    : pipe_name_(std::move(pipe_name)),
      on_request_(std::move(on_request)),
      on_disconnect_or_timeout_(std::move(on_disconnect_or_timeout)),
      heartbeat_timeout_ms_(heartbeat_timeout_ms) {}

PipeServer::~PipeServer() {
    stop();
}

bool PipeServer::start() {
    if (running_.exchange(true)) return false;
    HANDLE stop_ev = CreateEventA(nullptr, TRUE, FALSE, nullptr);
    if (!stop_ev) {
        running_.store(false);
        return false;
    }
    {
        std::lock_guard<std::mutex> lk(g_stop_mu);
        g_stop_events[this] = stop_ev;
    }
    worker_ = std::thread(&PipeServer::run_loop, this);
    return true;
}

void PipeServer::stop() {
    if (!running_.exchange(false)) return;
    HANDLE stop_ev = nullptr;
    {
        std::lock_guard<std::mutex> lk(g_stop_mu);
        auto it = g_stop_events.find(this);
        if (it != g_stop_events.end()) stop_ev = it->second;
    }
    if (stop_ev) SetEvent(stop_ev);
    if (worker_.joinable()) worker_.join();
    {
        std::lock_guard<std::mutex> lk(g_stop_mu);
        auto it = g_stop_events.find(this);
        if (it != g_stop_events.end()) {
            CloseHandle(it->second);
            g_stop_events.erase(it);
        }
    }
}

bool PipeServer::push_frame(const std::string& json_payload) {
    std::lock_guard<std::mutex> lk(write_mu_);
    if (!active_pipe_) return false;
    return send_frame_locked(static_cast<HANDLE>(active_pipe_), json_payload);
}

void PipeServer::run_loop() {
    HANDLE stop_ev = nullptr;
    {
        std::lock_guard<std::mutex> lk(g_stop_mu);
        stop_ev = g_stop_events[this];
    }

    while (running_.load()) {
        HANDLE hPipe = CreateNamedPipeA(
            pipe_name_.c_str(),
            PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
            1,
            65536,
            65536,
            0,
            nullptr);
        if (hPipe == INVALID_HANDLE_VALUE) {
            Sleep(50);
            continue;
        }

        HANDLE conn_ev = CreateEventA(nullptr, TRUE, FALSE, nullptr);
        OVERLAPPED ov{};
        ov.hEvent = conn_ev;
        BOOL connected = ConnectNamedPipe(hPipe, &ov);
        if (!connected) {
            DWORD err = GetLastError();
            if (err == ERROR_PIPE_CONNECTED) {
                connected = TRUE;
            } else if (err == ERROR_IO_PENDING) {
                HANDLE waits[2] = { conn_ev, stop_ev };
                DWORD w = WaitForMultipleObjects(2, waits, FALSE, INFINITE);
                if (w == WAIT_OBJECT_0) {
                    DWORD dummy = 0;
                    connected = GetOverlappedResult(hPipe, &ov, &dummy, FALSE);
                } else {
                    CancelIo(hPipe);
                    connected = FALSE;
                }
            }
        }
        CloseHandle(conn_ev);

        if (connected && running_.load()) {
            serve_client(hPipe);
        }

        FlushFileBuffers(hPipe);
        DisconnectNamedPipe(hPipe);
        CloseHandle(hPipe);
    }
}

void PipeServer::serve_client(void* pipe_handle) {
    HANDLE hPipe = static_cast<HANDLE>(pipe_handle);
    HANDLE stop_ev = nullptr;
    {
        std::lock_guard<std::mutex> lk(g_stop_mu);
        stop_ev = g_stop_events[this];
    }
    {
        std::lock_guard<std::mutex> lk(write_mu_);
        active_pipe_ = hPipe;
    }

    while (running_.load()) {
        uint32_t frame_len = 0;
        ReadStatus st = read_exact_overlapped(hPipe, &frame_len, sizeof(frame_len), stop_ev, heartbeat_timeout_ms_);
        if (st == ReadStatus::Timeout) {
            if (on_disconnect_or_timeout_) on_disconnect_or_timeout_();
            continue;
        }
        if (st != ReadStatus::Ok) {
            break;
        }
        if (frame_len == 0 || frame_len > kMaxFrameBytes) {
            break;
        }
        std::string req(frame_len, '\0');
        st = read_exact_overlapped(hPipe, req.data(), frame_len, stop_ev, 2000);
        if (st != ReadStatus::Ok) {
            break;
        }
        std::string resp = on_request_ ? on_request_(req) : std::string("{\"type\":\"cmd_ack\",\"accepted\":false}");
        if (!resp.empty()) {
            std::lock_guard<std::mutex> lk(write_mu_);
            if (!send_frame_locked(hPipe, resp)) break;
        }
    }

    {
        std::lock_guard<std::mutex> lk(write_mu_);
        active_pipe_ = nullptr;
    }
    if (on_disconnect_or_timeout_) {
        on_disconnect_or_timeout_();
    }
}

// --- Lightweight JSON helpers ---
namespace minijson {

std::string escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (char c : s) {
        switch (c) {
            case '"':  out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:   out.push_back(c); break;
        }
    }
    return out;
}

static size_t find_value_pos(const std::string& json, const std::string& key) {
    const std::string needle = "\"" + key + "\"";
    size_t pos = 0;
    while ((pos = json.find(needle, pos)) != std::string::npos) {
        size_t p = pos + needle.size();
        while (p < json.size() && std::isspace(static_cast<unsigned char>(json[p]))) ++p;
        if (p < json.size() && json[p] == ':') {
            ++p;
            while (p < json.size() && std::isspace(static_cast<unsigned char>(json[p]))) ++p;
            return p;
        }
        pos = p;
    }
    return std::string::npos;
}

bool get_string(const std::string& json, const std::string& key, std::string& out) {
    size_t p = find_value_pos(json, key);
    if (p == std::string::npos || p >= json.size() || json[p] != '"') return false;
    ++p;
    out.clear();
    while (p < json.size()) {
        char c = json[p++];
        if (c == '\\' && p < json.size()) {
            char next = json[p++];
            if (next == 'n') out.push_back('\n');
            else if (next == 'r') out.push_back('\r');
            else if (next == 't') out.push_back('\t');
            else out.push_back(next);
        } else if (c == '"') {
            return true;
        } else {
            out.push_back(c);
        }
    }
    return false;
}

bool get_uint(const std::string& json, const std::string& key, uint32_t& out) {
    size_t p = find_value_pos(json, key);
    if (p == std::string::npos || p >= json.size() || !std::isdigit(static_cast<unsigned char>(json[p]))) {
        return false;
    }
    char* end = nullptr;
    unsigned long v = std::strtoul(json.c_str() + p, &end, 10);
    if (end == json.c_str() + p) return false;
    out = static_cast<uint32_t>(v);
    return true;
}

bool get_double(const std::string& json, const std::string& key, double& out) {
    size_t p = find_value_pos(json, key);
    if (p == std::string::npos || p >= json.size()) return false;
    char* end = nullptr;
    double v = std::strtod(json.c_str() + p, &end);
    if (end == json.c_str() + p) return false;
    out = v;
    return true;
}

bool get_bool(const std::string& json, const std::string& key, bool& out) {
    size_t p = find_value_pos(json, key);
    if (p == std::string::npos) return false;
    if (json.compare(p, 4, "true") == 0) { out = true; return true; }
    if (json.compare(p, 5, "false") == 0) { out = false; return true; }
    return false;
}

bool get_uint_array(const std::string& json, const std::string& key, std::vector<uint32_t>& out) {
    size_t p = find_value_pos(json, key);
    if (p == std::string::npos || p >= json.size() || json[p] != '[') return false;
    ++p;
    out.clear();
    while (p < json.size()) {
        while (p < json.size() && (std::isspace(static_cast<unsigned char>(json[p])) || json[p] == ',')) ++p;
        if (p >= json.size()) return false;
        if (json[p] == ']') return true;
        if (!std::isdigit(static_cast<unsigned char>(json[p]))) return false;
        char* end = nullptr;
        unsigned long v = std::strtoul(json.c_str() + p, &end, 10);
        if (end == json.c_str() + p) return false;
        out.push_back(static_cast<uint32_t>(v));
        p = static_cast<size_t>(end - json.c_str());
    }
    return false;
}

}  // namespace minijson

}  // namespace ra3cc
