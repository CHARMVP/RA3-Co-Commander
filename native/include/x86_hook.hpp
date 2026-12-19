#pragma once
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace ra3cc {

// Decodes the length (in bytes) of a single x86-32 instruction at `code`.
// Returns 0 on unsupported/truncated instructions (fail-closed).
size_t decode_x86_insn_len(const uint8_t* code, size_t max_bytes);

// Self-contained x86-32 inline trampoline hook with fail-closed prologue validation
// and clean uninstall.
class InlineHook {
public:
    InlineHook() = default;
    ~InlineHook();

    InlineHook(const InlineHook&) = delete;
    InlineHook& operator=(const InlineHook&) = delete;
    InlineHook(InlineHook&& other) noexcept;
    InlineHook& operator=(InlineHook&& other) noexcept;

    bool install(void* target, void* detour, std::string* err_out = nullptr);
    bool uninstall();

    bool active() const { return active_; }
    void* trampoline() const { return trampoline_; }

    template <typename Fn>
    Fn original() const {
        return reinterpret_cast<Fn>(trampoline_);
    }

private:
    void* target_ = nullptr;
    void* trampoline_ = nullptr;
    std::vector<uint8_t> orig_bytes_;
    bool active_ = false;
};

}  // namespace ra3cc
