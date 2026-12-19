#pragma once
#include <cstdint>

namespace ra3cc {

constexpr uint32_t kRetailStamp = 0x4A53BB67u;
constexpr uint32_t kSteamStamp  = 0x50185C01u;
constexpr uint32_t kExpectedImageBase = 0x00400000u;
constexpr uint16_t kMachineI386 = 0x014Cu;

constexpr uint32_t kBornContextU32 = 0xCD8B5256u;
constexpr uint32_t kBornHead0U32   = 0x0424448Bu;
constexpr uint32_t kBornHead1U32   = 0x0380808Bu;

constexpr uint8_t kAobMoney[5]    = { 0x03, 0x78, 0x04, 0x8B, 0x11 };
constexpr uint8_t kAobPlayerId[6] = { 0x8B, 0x50, 0x28, 0x8B, 0x42, 0x20 };

struct BuildProfile {
    const char* tag;
    const char* label;
    uint32_t stamp;
    uint32_t object_vt;
    uint32_t object_vt_first;
    uint32_t team_vt;           // 0 if unverified for profile
    uint32_t born_call;
    uint32_t born_target;
    uint32_t release;
    uint32_t release_head;
    uint32_t entry_external_call;
    uint32_t entry_target;
    uint32_t create_ai;
    uint32_t dispatch;
    uint32_t make_ai_order;
    uint32_t fog_func;
    uint32_t rva_money;         // 0 if unverified for profile
    uint32_t rva_player_id;     // 0 if unverified for profile
    uint32_t player_list_ptr;   // global ThePlayerList** VA (0 if unverified)
    uint32_t game_logic_ptr;    // global TheGameLogic** VA (0 if unverified)
    uint32_t thing_factory_ptr; // global TheThingFactory** VA (0 if unverified)
    uint32_t message_stream_ptr;// global TheMessageStream** VA (0 if unverified)
    uint32_t ai_attack_object;  // AIUpdate::privateAttackObject (0 if unverified)
    uint32_t ai_move_to_pos;    // AIUpdate::privateMoveToPosition (0 if unverified)
    uint32_t msg_append_obj_id; // GameMessage::appendObjectIDArgument (0 if unverified)
    uint32_t msg_append_int;    // GameMessage::appendIntegerArgument (0 if unverified)
    uint32_t msg_append_real;   // GameMessage::appendRealArgument (0 if unverified)
    uint32_t msg_append_loc;    // GameMessage::appendLocationArgument (0 if unverified)
};

inline constexpr BuildProfile kRetailProfile = {
    "retail-2009",
    "Retail 1.12",
    kRetailStamp,
    0x00C4DB60u,
    0x006FC130u,
    0x00C5BCE0u,
    0x007BB3ABu,
    0x00771F40u,
    0x00416830u,
    0xCD7598A1u,
    0x00583AA1u,
    0x00838820u,
    0x00844850u,
    0x004F23E0u,
    0x00880E90u,
    0x00542DF0u,
    0x006CFDFEu,
    0x000FF95Bu,
    0x00CE8C9Cu,
    0x00CD8CE4u,
    0x00CE6C58u,
    0x00CE2FC0u,
    0x0076E690u,
    0x006EFF70u,
    0x006002C0u,
    0x00600240u,
    0x00600260u,
    0x00603060u,
};

inline constexpr BuildProfile kSteamProfile = {
    "steam-2012",
    "Steam 1.12",
    kSteamStamp,
    0x00C54BB0u,
    0x0073A540u,
    0u,
    0x007F96FBu,
    0x007B0420u,
    0x00416A00u,
    0xCD7518A1u,
    0x005C51C1u,
    0x008769C0u,
    0x008828C0u,
    0x00533CF0u,
    0x008BE470u,
    0x00584410u,
    0u,
    0u,
    0u,
    0u,
    0u,
    0u,
    0u,
    0u,
    0u,
    0u,
    0u,
    0u,
};

inline const BuildProfile* find_profile_by_stamp(uint32_t stamp) {
    if (stamp == kRetailStamp) return &kRetailProfile;
    if (stamp == kSteamStamp) return &kSteamProfile;
    return nullptr;
}

}  // namespace ra3cc
