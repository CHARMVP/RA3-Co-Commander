#define WIN32_LEAN_AND_MEAN
#include "x86_hook.hpp"
#include <windows.h>
#include <cstring>

namespace ra3cc {

namespace {

bool is_prefix(uint8_t b) {
    switch (b) {
        case 0x26: case 0x2E: case 0x36: case 0x3E:
        case 0x64: case 0x65: case 0x66: case 0x67:
        case 0xF0: case 0xF2: case 0xF3:
            return true;
        default:
            return false;
    }
}

// Decodes ModRM + optional SIB + displacement length in 32-bit addressing mode.
bool decode_modrm(const uint8_t* p, size_t avail, size_t& consumed, bool addr16) {
    if (avail < 1) return false;
    const uint8_t modrm = p[0];
    const uint8_t mod = (modrm >> 6) & 3;
    const uint8_t rm  = modrm & 7;
    size_t len = 1;

    if (addr16) {
        if (mod == 0 && rm == 6) len += 2;
        else if (mod == 1) len += 1;
        else if (mod == 2) len += 2;
    } else {
        if (mod != 3 && rm == 4) {
            if (avail < 2) return false;
            const uint8_t sib = p[1];
            const uint8_t base = sib & 7;
            len += 1;
            if (mod == 0 && base == 5) len += 4;
            else if (mod == 1) len += 1;
            else if (mod == 2) len += 4;
        } else {
            if (mod == 0 && rm == 5) len += 4;
            else if (mod == 1) len += 1;
            else if (mod == 2) len += 4;
        }
    }
    if (len > avail) return false;
    consumed = len;
    return true;
}

}  // namespace

size_t decode_x86_insn_len(const uint8_t* code, size_t max_bytes) {
    if (!code || max_bytes == 0) return 0;
    size_t pos = 0;
    bool op16 = false;
    bool addr16 = false;

    while (pos < max_bytes && is_prefix(code[pos])) {
        if (code[pos] == 0x66) op16 = true;
        if (code[pos] == 0x67) addr16 = true;
        ++pos;
    }
    if (pos >= max_bytes) return 0;

    const uint8_t op = code[pos++];
    const size_t imm_word = op16 ? 2 : 4;

    if (op == 0x0F) {
        if (pos >= max_bytes) return 0;
        const uint8_t op2 = code[pos++];
        // Jcc rel32 (0x80..0x8F)
        if (op2 >= 0x80 && op2 <= 0x8F) {
            return (pos + imm_word <= max_bytes) ? (pos + imm_word) : 0;
        }
        // Common 0F ModRM instructions: CMOVcc(40..4F), SETcc(90..9F), IMUL(AF), MOVZX/MOVSX(B6,B7,BE,BF), BT/BTS/BTR/BTC(A3,AB,B3,BB), XADD(C0,C1)
        if ((op2 >= 0x40 && op2 <= 0x4F) || (op2 >= 0x90 && op2 <= 0x9F) ||
            op2 == 0xAF || op2 == 0xB6 || op2 == 0xB7 || op2 == 0xBE || op2 == 0xBF ||
            op2 == 0xA3 || op2 == 0xAB || op2 == 0xB3 || op2 == 0xBB || op2 == 0x1F ||
            op2 == 0x28 || op2 == 0x29 || op2 == 0x10 || op2 == 0x11 || op2 == 0xC0 || op2 == 0xC1) {
            size_t m = 0;
            if (!decode_modrm(code + pos, max_bytes - pos, m, addr16)) return 0;
            return pos + m;
        }
        if (op2 == 0xBA || op2 == 0xA4 || op2 == 0xAC) {
            size_t m = 0;
            if (!decode_modrm(code + pos, max_bytes - pos, m, addr16)) return 0;
            return (pos + m + 1 <= max_bytes) ? (pos + m + 1) : 0;
        }
        return 0;
    }

    // 1-byte register/control ops without operands
    if ((op >= 0x40 && op <= 0x5F) || op == 0x90 || op == 0x98 || op == 0x99 ||
        op == 0x9C || op == 0x9D || op == 0xC3 || op == 0xC9 || op == 0xCC ||
        op == 0xF5 || op == 0xF8 || op == 0xF9 || op == 0xFC || op == 0xFD) {
        return pos;
    }

    // 1-byte + imm8
    if (op == 0x04 || op == 0x0C || op == 0x14 || op == 0x1C ||
        op == 0x24 || op == 0x2C || op == 0x34 || op == 0x3C ||
        op == 0x6A || op == 0xA8 || op == 0xCD ||
        (op >= 0x70 && op <= 0x7F) || (op >= 0xB0 && op <= 0xB7) ||
        op == 0xEB || op == 0xE0 || op == 0xE1 || op == 0xE2 || op == 0xE3) {
        return (pos + 1 <= max_bytes) ? (pos + 1) : 0;
    }

    // 1-byte + imm16 (ret imm16)
    if (op == 0xC2 || op == 0xCA) {
        return (pos + 2 <= max_bytes) ? (pos + 2) : 0;
    }

    // 1-byte + imm32/16 (or rel32)
    if (op == 0x05 || op == 0x0D || op == 0x15 || op == 0x1D ||
        op == 0x25 || op == 0x2D || op == 0x35 || op == 0x3D ||
        op == 0x68 || op == 0xA9 || (op >= 0xB8 && op <= 0xBF) ||
        op == 0xE8 || op == 0xE9) {
        return (pos + imm_word <= max_bytes) ? (pos + imm_word) : 0;
    }

    // MOV AL/EAX, moffs (A0..A3)
    if (op >= 0xA0 && op <= 0xA3) {
        const size_t disp = addr16 ? 2 : 4;
        return (pos + disp <= max_bytes) ? (pos + disp) : 0;
    }

    // Standard ALU / MOV / LEA / XCHG / TEST / POP r/m / X87 FLD/FST with ModRM only
    if ((op <= 0x3B && (op & 7) <= 3) ||
        (op >= 0x84 && op <= 0x8F) ||
        op == 0x62 || op == 0x63 ||
        op == 0xD0 || op == 0xD1 || op == 0xD2 || op == 0xD3 ||
        op == 0xD8 || op == 0xD9 || op == 0xDA || op == 0xDB ||
        op == 0xDC || op == 0xDD || op == 0xDE || op == 0xDF ||
        op == 0xFE || op == 0xFF) {
        size_t m = 0;
        if (!decode_modrm(code + pos, max_bytes - pos, m, addr16)) return 0;
        return pos + m;
    }

    // ModRM + imm8
    if (op == 0x6B || op == 0x80 || op == 0x82 || op == 0x83 ||
        op == 0xC0 || op == 0xC1 || op == 0xC6) {
        size_t m = 0;
        if (!decode_modrm(code + pos, max_bytes - pos, m, addr16)) return 0;
        return (pos + m + 1 <= max_bytes) ? (pos + m + 1) : 0;
    }

    // ModRM + imm32/16
    if (op == 0x69 || op == 0x81 || op == 0xC7) {
        size_t m = 0;
        if (!decode_modrm(code + pos, max_bytes - pos, m, addr16)) return 0;
        return (pos + m + imm_word <= max_bytes) ? (pos + m + imm_word) : 0;
    }

    // Group 3 (F6 / F7): TEST r/m, imm has immediate; others have ModRM only
    if (op == 0xF6 || op == 0xF7) {
        size_t m = 0;
        if (!decode_modrm(code + pos, max_bytes - pos, m, addr16)) return 0;
        const uint8_t reg = (code[pos] >> 3) & 7;
        size_t extra = 0;
        if (reg == 0 || reg == 1) {
            extra = (op == 0xF6) ? 1 : imm_word;
        }
        return (pos + m + extra <= max_bytes) ? (pos + m + extra) : 0;
    }

    return 0;
}

InlineHook::~InlineHook() {
    uninstall();
}

InlineHook::InlineHook(InlineHook&& other) noexcept
    : target_(other.target_),
      trampoline_(other.trampoline_),
      orig_bytes_(std::move(other.orig_bytes_)),
      active_(other.active_) {
    other.target_ = nullptr;
    other.trampoline_ = nullptr;
    other.active_ = false;
}

InlineHook& InlineHook::operator=(InlineHook&& other) noexcept {
    if (this != &other) {
        uninstall();
        target_ = other.target_;
        trampoline_ = other.trampoline_;
        orig_bytes_ = std::move(other.orig_bytes_);
        active_ = other.active_;
        other.target_ = nullptr;
        other.trampoline_ = nullptr;
        other.active_ = false;
    }
    return *this;
}

bool InlineHook::install(void* target, void* detour, std::string* err_out) {
    if (active_) {
        if (err_out) *err_out = "hook_already_active";
        return false;
    }
    if (!target || !detour) {
        if (err_out) *err_out = "null_target_or_detour";
        return false;
    }

    const auto* src = static_cast<const uint8_t*>(target);
    size_t stolen = 0;
    std::vector<size_t> insn_offsets;
    std::vector<size_t> insn_lens;

    while (stolen < 5) {
        const size_t len = decode_x86_insn_len(src + stolen, 32 - stolen);
        if (len == 0) {
            if (err_out) *err_out = "unsupported_prologue_instruction";
            return false;
        }
        // Fail-closed on short relative branches inside stolen prologue
        const uint8_t first = src[stolen];
        if ((first >= 0x70 && first <= 0x7F) || first == 0xEB ||
            (first >= 0xE0 && first <= 0xE3) ||
            (first == 0x0F && len >= 2 && src[stolen + 1] >= 0x80 && src[stolen + 1] <= 0x8F)) {
            if (err_out) *err_out = "relative_branch_in_prologue";
            return false;
        }
        insn_offsets.push_back(stolen);
        insn_lens.push_back(len);
        stolen += len;
    }

    const size_t tramp_size = stolen + 5;
    void* tramp = VirtualAlloc(nullptr, tramp_size, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (!tramp) {
        if (err_out) *err_out = "trampoline_alloc_failed";
        return false;
    }

    auto* dst = static_cast<uint8_t*>(tramp);
    std::memcpy(dst, src, stolen);

    // Relocate E8 (CALL rel32) or E9 (JMP rel32) inside copied prologue
    const uintptr_t src_base = reinterpret_cast<uintptr_t>(src);
    const uintptr_t dst_base = reinterpret_cast<uintptr_t>(dst);
    for (size_t i = 0; i < insn_offsets.size(); ++i) {
        const size_t off = insn_offsets[i];
        const size_t len = insn_lens[i];
        if (len == 5 && (dst[off] == 0xE8 || dst[off] == 0xE9)) {
            int32_t old_rel = 0;
            std::memcpy(&old_rel, dst + off + 1, sizeof(old_rel));
            const uintptr_t abs_target = src_base + off + 5 + static_cast<uintptr_t>(static_cast<intptr_t>(old_rel));
            const int32_t new_rel = static_cast<int32_t>(abs_target - (dst_base + off + 5));
            std::memcpy(dst + off + 1, &new_rel, sizeof(new_rel));
        }
    }

    // Jump back to target + stolen
    dst[stolen] = 0xE9;
    const uintptr_t return_va = src_base + stolen;
    const int32_t back_rel = static_cast<int32_t>(return_va - (dst_base + stolen + 5));
    std::memcpy(dst + stolen + 1, &back_rel, sizeof(back_rel));
    FlushInstructionCache(GetCurrentProcess(), tramp, tramp_size);

    DWORD old_prot = 0;
    if (!VirtualProtect(target, stolen, PAGE_EXECUTE_READWRITE, &old_prot)) {
        VirtualFree(tramp, 0, MEM_RELEASE);
        if (err_out) *err_out = "virtual_protect_failed";
        return false;
    }

    orig_bytes_.assign(src, src + stolen);
    auto* patch = static_cast<uint8_t*>(target);
    patch[0] = 0xE9;
    const int32_t jmp_rel = static_cast<int32_t>(
        reinterpret_cast<uintptr_t>(detour) - (src_base + 5));
    std::memcpy(patch + 1, &jmp_rel, sizeof(jmp_rel));
    for (size_t i = 5; i < stolen; ++i) {
        patch[i] = 0x90;  // NOP
    }
    DWORD dummy = 0;
    VirtualProtect(target, stolen, old_prot, &dummy);
    FlushInstructionCache(GetCurrentProcess(), target, stolen);

    target_ = target;
    trampoline_ = tramp;
    active_ = true;
    return true;
}

bool InlineHook::uninstall() {
    if (!active_ || !target_ || orig_bytes_.empty()) return false;
    DWORD old_prot = 0;
    if (VirtualProtect(target_, orig_bytes_.size(), PAGE_EXECUTE_READWRITE, &old_prot)) {
        std::memcpy(target_, orig_bytes_.data(), orig_bytes_.size());
        DWORD dummy = 0;
        VirtualProtect(target_, orig_bytes_.size(), old_prot, &dummy);
        FlushInstructionCache(GetCurrentProcess(), target_, orig_bytes_.size());
    }
    if (trampoline_) {
        VirtualFree(trampoline_, 0, MEM_RELEASE);
        trampoline_ = nullptr;
    }
    orig_bytes_.clear();
    target_ = nullptr;
    active_ = false;
    return true;
}

}  // namespace ra3cc
