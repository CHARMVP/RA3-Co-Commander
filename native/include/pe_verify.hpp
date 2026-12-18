#pragma once
#include "build_profile.hpp"
#include <cstdint>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

namespace ra3cc {

struct PeSection {
    char name[9];
    uint32_t vaddr;
    uint32_t vsize;
    uint32_t raw_ptr;
    uint32_t raw_size;
};

struct VerifyCheck {
    std::string name;
    bool passed;
};

struct VerifyResult {
    bool passed = false;
    std::string build_tag = "unknown";
    std::string error;
    uint32_t timestamp = 0;
    uint32_t image_base = 0;
    bool laa = false;
    bool aslr = false;
    std::vector<VerifyCheck> checks;
};

namespace detail {

inline uint16_t rd_u16(const uint8_t* p) {
    uint16_t v = 0;
    std::memcpy(&v, p, sizeof(v));
    return v;
}

inline uint32_t rd_u32(const uint8_t* p) {
    uint32_t v = 0;
    std::memcpy(&v, p, sizeof(v));
    return v;
}

inline int32_t rd_i32(const uint8_t* p) {
    int32_t v = 0;
    std::memcpy(&v, p, sizeof(v));
    return v;
}

struct ImageView {
    const uint8_t* base = nullptr;
    size_t size = 0;
    bool is_mapped = false;  // true = loaded module in memory, false = raw file buffer
    uint32_t image_base = 0;
    std::vector<PeSection> sections;

    const uint8_t* ptr_at_va(uint32_t va, size_t len) const {
        if (!base || va < image_base) return nullptr;
        const uint32_t rva = va - image_base;
        for (const auto& sec : sections) {
            const uint32_t span = is_mapped
                ? sec.vsize
                : (sec.vsize < sec.raw_size ? sec.vsize : sec.raw_size);
            if (rva >= sec.vaddr && rva + len <= sec.vaddr + span) {
                const size_t off = is_mapped
                    ? static_cast<size_t>(rva)
                    : static_cast<size_t>(sec.raw_ptr + (rva - sec.vaddr));
                if (off + len <= size) return base + off;
                return nullptr;
            }
        }
        return nullptr;
    }

    bool in_text(uint32_t va) const {
        if (va < image_base) return false;
        const uint32_t rva = va - image_base;
        for (const auto& sec : sections) {
            if (std::strcmp(sec.name, ".text") == 0 &&
                rva >= sec.vaddr && rva < sec.vaddr + sec.vsize) {
                return true;
            }
        }
        return false;
    }

    bool read_u32(uint32_t va, uint32_t& out) const {
        const uint8_t* p = ptr_at_va(va, 4);
        if (!p) return false;
        out = rd_u32(p);
        return true;
    }

    bool decode_rel32_call(uint32_t call_va, uint32_t& target_out) const {
        const uint8_t* p = ptr_at_va(call_va, 5);
        if (!p || p[0] != 0xE8) return false;
        const int32_t rel = rd_i32(p + 1);
        target_out = static_cast<uint32_t>(call_va + 5u + static_cast<uint32_t>(rel));
        return true;
    }
};

inline VerifyResult verify_image(const uint8_t* base, size_t size, bool is_mapped) {
    VerifyResult r;
    if (!base || size < 0x100 || base[0] != 'M' || base[1] != 'Z') {
        r.error = "Invalid MZ header";
        return r;
    }
    const uint32_t lfanew = rd_u32(base + 0x3C);
    if (lfanew + 24 > size || std::memcmp(base + lfanew, "PE\0\0", 4) != 0) {
        r.error = "Missing PE signature";
        return r;
    }
    const uint16_t machine   = rd_u16(base + lfanew + 4);
    const uint16_t num_sec   = rd_u16(base + lfanew + 6);
    const uint32_t timestamp = rd_u32(base + lfanew + 8);
    const uint16_t opt_size  = rd_u16(base + lfanew + 20);
    const uint16_t chars     = rd_u16(base + lfanew + 22);

    const size_t opt_off = static_cast<size_t>(lfanew) + 24;
    if (opt_off + opt_size > size || opt_size < 96) {
        r.error = "Truncated PE optional header";
        return r;
    }
    const uint16_t opt_magic = rd_u16(base + opt_off);
    if (opt_magic != 0x010Bu) {
        r.error = "Not a PE32 executable";
        return r;
    }
    const uint32_t image_base = rd_u32(base + opt_off + 28);
    const uint32_t size_of_image = rd_u32(base + opt_off + 56);
    const uint16_t dll_chars  = rd_u16(base + opt_off + 70);

    r.timestamp = timestamp;
    r.image_base = image_base;
    r.laa = (chars & 0x0020u) != 0;
    r.aslr = (dll_chars & 0x0040u) != 0;

    const size_t sec_off = opt_off + opt_size;
    if (sec_off + static_cast<size_t>(num_sec) * 40 > size) {
        r.error = "Truncated PE section table";
        return r;
    }

    ImageView view;
    view.base = base;
    view.size = is_mapped ? static_cast<size_t>(size_of_image) : size;
    view.is_mapped = is_mapped;
    view.image_base = image_base;
    view.sections.reserve(num_sec);
    for (uint16_t i = 0; i < num_sec; ++i) {
        const uint8_t* sp = base + sec_off + static_cast<size_t>(i) * 40;
        PeSection s{};
        std::memcpy(s.name, sp, 8);
        s.name[8] = '\0';
        s.vsize    = rd_u32(sp + 8);
        s.vaddr    = rd_u32(sp + 12);
        s.raw_size = rd_u32(sp + 16);
        s.raw_ptr  = rd_u32(sp + 20);
        view.sections.push_back(s);
    }

    auto add = [&](const char* name, bool ok) {
        r.checks.push_back({name, ok});
    };

    add("pe_x86_i386", machine == kMachineI386);
    add("pe_image_base", image_base == kExpectedImageBase);

    const BuildProfile* prof = find_profile_by_stamp(timestamp);
    if (!prof) {
        r.build_tag = "unsupported";
        r.error = "Unsupported PE TimeDateStamp";
        return r;
    }
    r.build_tag = prof->tag;

    uint32_t v = 0, v2 = 0;
    add("object_vtable_0", view.read_u32(prof->object_vt, v) && v == prof->object_vt_first);
    add("born_call_context", view.read_u32(prof->born_call - 4, v) && v == kBornContextU32);
    add("born_call_target", view.decode_rel32_call(prof->born_call, v) && v == prof->born_target);
    add("born_target_head",
        view.read_u32(prof->born_target, v) && v == kBornHead0U32 &&
        view.read_u32(prof->born_target + 4, v2) && v2 == kBornHead1U32);
    add("release_head", view.read_u32(prof->release, v) && v == prof->release_head);
    add("team_transfer_call",
        view.decode_rel32_call(prof->entry_external_call, v) && v == prof->entry_target);

    add("create_ai_entry", view.in_text(prof->create_ai) && view.ptr_at_va(prof->create_ai, 8) != nullptr);
    add("dispatch_entry", view.in_text(prof->dispatch) && view.ptr_at_va(prof->dispatch, 8) != nullptr);
    add("make_ai_order_entry", view.in_text(prof->make_ai_order) && view.ptr_at_va(prof->make_ai_order, 8) != nullptr);
    add("fog_func_entry", view.in_text(prof->fog_func) && view.ptr_at_va(prof->fog_func, 8) != nullptr);

    if (prof->team_vt != 0) {
        add("team_vtable_0_in_text", view.read_u32(prof->team_vt, v) && view.in_text(v));
    }
    if (prof->rva_money != 0) {
        const uint8_t* p = view.ptr_at_va(image_base + prof->rva_money, sizeof(kAobMoney));
        add("aob_money", p != nullptr && std::memcmp(p, kAobMoney, sizeof(kAobMoney)) == 0);
    }
    if (prof->rva_player_id != 0) {
        const uint8_t* p = view.ptr_at_va(image_base + prof->rva_player_id, sizeof(kAobPlayerId));
        add("aob_player_id", p != nullptr && std::memcmp(p, kAobPlayerId, sizeof(kAobPlayerId)) == 0);
    }

    r.passed = true;
    for (const auto& c : r.checks) {
        if (!c.passed) {
            r.passed = false;
            r.error = "Anchor check failed: " + c.name;
            break;
        }
    }
    return r;
}

}  // namespace detail

inline VerifyResult verify_file(const std::string& path) {
    std::ifstream f(path, std::ios::binary | std::ios::ate);
    if (!f) {
        VerifyResult r;
        r.error = "Unable to open file: " + path;
        return r;
    }
    const auto sz = f.tellg();
    if (sz <= 0) {
        VerifyResult r;
        r.error = "Empty file: " + path;
        return r;
    }
    std::vector<uint8_t> buf(static_cast<size_t>(sz));
    f.seekg(0, std::ios::beg);
    f.read(reinterpret_cast<char*>(buf.data()), sz);
    return detail::verify_image(buf.data(), buf.size(), false);
}

inline VerifyResult verify_in_process(const void* module_base) {
    if (!module_base) {
        VerifyResult r;
        r.error = "Null module base";
        return r;
    }
    const auto* base = static_cast<const uint8_t*>(module_base);
    if (base[0] != 'M' || base[1] != 'Z') {
        VerifyResult r;
        r.error = "Invalid in-process MZ header";
        return r;
    }
    const uint32_t lfanew = detail::rd_u32(base + 0x3C);
    const uint32_t size_of_image = detail::rd_u32(base + lfanew + 24 + 56);
    return detail::verify_image(base, static_cast<size_t>(size_of_image), true);
}

}  // namespace ra3cc
