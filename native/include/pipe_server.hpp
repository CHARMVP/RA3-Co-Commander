#pragma once
#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace ra3cc {

constexpr uint32_t kIpcProtocolVersion = 1;
constexpr uint32_t kMaxFrameBytes = 1024 * 1024;  // 1 MiB safety cap

// Win32 Named Pipe server using 4-byte little-endian length-prefixed UTF-8 JSON frames.
class PipeServer {
public:
    using RequestHandler = std::function<std::string(const std::string& request_json)>;
    using TimeoutHandler = std::function<void()>;

    PipeServer(std::string pipe_name,
               RequestHandler on_request,
               TimeoutHandler on_disconnect_or_timeout,
               uint32_t heartbeat_timeout_ms = 1500);
    ~PipeServer();

    bool start();
    void stop();
    bool is_running() const { return running_.load(); }
    const std::string& pipe_name() const { return pipe_name_; }

    // Push an asynchronous event/snapshot frame to the currently connected client.
    bool push_frame(const std::string& json_payload);

private:
    void run_loop();
    void serve_client(void* pipe_handle);

    std::string pipe_name_;
    RequestHandler on_request_;
    TimeoutHandler on_disconnect_or_timeout_;
    uint32_t heartbeat_timeout_ms_;

    std::atomic<bool> running_{false};
    std::thread worker_;
    std::mutex write_mu_;
    void* active_pipe_ = nullptr;
};

// Lightweight JSON helpers for flat/simple IPC messages inside the x86 native bridge
// (zero external JSON library dependency).
namespace minijson {

std::string escape(const std::string& s);
bool get_string(const std::string& json, const std::string& key, std::string& out);
bool get_uint(const std::string& json, const std::string& key, uint32_t& out);
bool get_double(const std::string& json, const std::string& key, double& out);
bool get_bool(const std::string& json, const std::string& key, bool& out);
bool get_uint_array(const std::string& json, const std::string& key, std::vector<uint32_t>& out);

}  // namespace minijson

}  // namespace ra3cc
