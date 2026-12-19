#include "ownership.hpp"
#include "pe_verify.hpp"
#include "pipe_server.hpp"
#include "ra3_engine.hpp"
#include "x86_hook.hpp"
#include <cassert>
#include <iostream>
#include <string>
#include <vector>

namespace {

int g_passed = 0;

void check(bool cond, const char* msg) {
    if (!cond) {
        std::cerr << "[FAIL] " << msg << "\n";
        std::exit(1);
    }
    ++g_passed;
    std::cout << "[PASS] " << msg << "\n";
}

void test_ownership_three_way_and_leases() {
    using namespace ra3cc;
    OwnershipManager mgr(DelegationMode::Full);

    // Full mode: default owner is NATIVE_AI; unit 109 reclaimed by PLAYER.
    mgr.reclaim_unit_to_player(109);
    check(mgr.owner_of_unit(101) == ControlOwner::NativeAI, "full mode default unit -> NATIVE_AI");
    check(mgr.owner_of_unit(109) == ControlOwner::Player, "reclaimed unit -> PLAYER");
    check(mgr.allow_native_ai_unit_order(101), "native AI allowed on NATIVE_AI unit");
    check(!mgr.allow_native_ai_unit_order(109), "native AI blocked on PLAYER unit");

    // Lease acquisition refuses PLAYER unit 109 and accepts NATIVE_AI units 101, 102.
    auto r1 = mgr.acquire_lease("L1", "defend_north", {101, 102, 109}, 100, 300);
    check(r1.ok && r1.leased_units.size() == 2 && r1.rejected_units.size() == 1 && r1.rejected_units[0] == 109,
          "lease acquires only NATIVE_AI units and rejects PLAYER unit");
    check(mgr.owner_of_unit(101) == ControlOwner::AgentLease, "leased unit -> AGENT_LEASE");
    check(!mgr.allow_native_ai_unit_order(101), "native AI blocked while unit is leased");
    check(mgr.allow_agent_unit_order("L1", 101), "agent lease L1 authorized on unit 101");
    check(!mgr.allow_agent_unit_order("L2", 101), "other lease L2 rejected on unit 101");

    // Second concurrent lease L2 on disjoint squad (103, 104) while trying to grab 101.
    auto r2 = mgr.acquire_lease("L2", "flank_south", {101, 103, 104}, 110, 200);
    check(r2.ok && r2.leased_units.size() == 2 && r2.rejected_units.size() == 1 && r2.rejected_units[0] == 101,
          "multi-squad concurrent leases remain disjoint");
    check(mgr.active_lease_count() == 2, "two active concurrent leases");

    // Player reclaim preempts active AGENT_LEASE immediately.
    auto notice = mgr.reclaim_unit_to_player(101);
    check(notice.from_lease_id == "L1", "player reclaim reports preempted lease L1");
    check(mgr.owner_of_unit(101) == ControlOwner::Player, "reclaimed unit owned by PLAYER");
    check(!mgr.allow_agent_unit_order("L1", 101), "agent lease L1 immediately blocked after player reclaim");

    // Lease TTL expiration returns remaining units to NATIVE_AI.
    auto exp1 = mgr.expire_leases(310);  // L2 expires at 110+200=310, L1 expires at 400
    check(exp1.size() == 1 && exp1[0] == "L2", "L2 expires at frame 310");
    check(mgr.owner_of_unit(103) == ControlOwner::NativeAI, "expired L2 unit returns to NATIVE_AI");
    check(mgr.owner_of_unit(102) == ControlOwner::AgentLease, "L1 unit still leased before frame 400");

    // E-Stop clears all remaining leases and optionally pauses native AI.
    size_t released = mgr.estop(true);
    check(released == 1 && mgr.active_lease_count() == 0, "estop releases remaining leases");
    check(mgr.ai_paused() && !mgr.allow_native_ai_unit_order(102), "estop with pause blocks native AI");
    mgr.set_ai_paused(false);
    check(mgr.allow_native_ai_unit_order(102), "resuming native AI restores order allowance");
}

void test_production_inheritance_and_macro_gate() {
    using namespace ra3cc;
    // Full mode: building 801 is NATIVE_AI, building 802 reclaimed by PLAYER.
    OwnershipManager full(DelegationMode::Full);
    full.reclaim_building_to_player(802);
    check(full.on_unit_born(501, 801) == ControlOwner::NativeAI, "full mode: AI building births AI unit");
    check(full.on_unit_born(502, 802) == ControlOwner::Player, "full mode: PLAYER building births PLAYER unit");
    check(full.allow_native_ai_production_order(801), "macro gate Advance allows AI production");
    full.set_macro_gate(MacroGate::Hold);
    check(!full.allow_native_ai_production_order(801), "macro gate Hold blocks AI production");

    // Selected mode: only explicitly delegated building 901 belongs to NATIVE_AI.
    OwnershipManager sel(DelegationMode::Selected);
    sel.delegate_building_to_ai(901);
    check(sel.on_unit_born(601, 901) == ControlOwner::NativeAI, "selected mode: delegated building births AI unit");
    check(sel.on_unit_born(602, 902) == ControlOwner::Player, "selected mode: undelegated building births PLAYER unit");
}

void test_minijson_roundtrip() {
    using namespace ra3cc::minijson;
    std::string j = "{\"type\":\"squad_order\",\"lease_id\":\"L1\",\"unit_ids\":[101, 102, 103],\"x\":-12.5,\"y\":950.0,\"pause\":true}";
    std::string type, lid;
    std::vector<uint32_t> ids;
    double x = 0, y = 0;
    bool pause = false;
    check(get_string(j, "type", type) && type == "squad_order", "minijson string parse");
    check(get_string(j, "lease_id", lid) && lid == "L1", "minijson lease_id parse");
    check(get_uint_array(j, "unit_ids", ids) && ids.size() == 3 && ids[2] == 103, "minijson uint array parse");
    check(get_double(j, "x", x) && x < -12.0 && get_double(j, "y", y) && y > 949.0, "minijson double parse");
    check(get_bool(j, "pause", pause) && pause, "minijson bool parse");
}

__declspec(noinline) int __cdecl sample_hook_target(int a, int b) {
    volatile int sum = a * 3 + b * 5 + 7;
    return sum;
}

ra3cc::InlineHook g_sample_hook;
int g_hook_hits = 0;

int __cdecl sample_hook_detour(int a, int b) {
    ++g_hook_hits;
    using Fn = int(__cdecl*)(int, int);
    return g_sample_hook.original<Fn>()(a, b) + 1000;
}

void test_x86_hook_and_lde() {
    using namespace ra3cc;
    // Verify LDE on real RA3 v1.12 Retail function prologues:
    const uint8_t dispatch_pro[] = { 0x81, 0xEC, 0x98, 0x02, 0x00, 0x00, 0x53, 0x55 };
    check(decode_x86_insn_len(dispatch_pro, sizeof(dispatch_pro)) == 6, "LDE decodes dispatch sub esp,0x298 (6B)");

    const uint8_t born_pro[] = { 0x8B, 0x44, 0x24, 0x04, 0x8B, 0x80, 0x80, 0x03, 0x00, 0x00 };
    check(decode_x86_insn_len(born_pro, sizeof(born_pro)) == 4, "LDE decodes born_target mov eax,[esp+4] (4B)");
    check(decode_x86_insn_len(born_pro + 4, sizeof(born_pro) - 4) == 6, "LDE decodes born_target mov eax,[eax+0x380] (6B)");

    const uint8_t release_pro[] = { 0xA1, 0x98, 0x75, 0xCD, 0x00, 0x56 };
    check(decode_x86_insn_len(release_pro, sizeof(release_pro)) == 5, "LDE decodes release mov eax,[moffs] (5B)");

    // Real in-process x86 trampoline hook install, detour, original call, and clean uninstall:
    const int before = sample_hook_target(4, 2);
    check(before == 29, "sample target baseline before hook");

    std::string err;
    check(g_sample_hook.install(reinterpret_cast<void*>(&sample_hook_target),
                                reinterpret_cast<void*>(&sample_hook_detour), &err),
          "InlineHook installs trampoline on real x86 function");
    const int hooked = sample_hook_target(4, 2);
    check(hooked == 1029 && g_hook_hits == 1, "InlineHook routes to detour and invokes original trampoline");

    check(g_sample_hook.uninstall(), "InlineHook uninstalls cleanly");
    const int after = sample_hook_target(4, 2);
    check(after == 29 && g_hook_hits == 1, "sample target restored identically after uninstall");
}

void test_session_guard_and_command_queue() {
    using namespace ra3cc;
    SessionGuardState sp{true, false, 1};
    SessionGuardState mp{true, true, 2};
    SessionGuardState lobby{false, false, 1};
    check(msg_kind::kSelectBegin == 0x1F5u && msg_kind::kSelectEnd == 0x1F7u,
          "selection message range strictly bounded to 0x1F5..0x1F7");
    check(sp.allow_activation(), "SessionGuard allows single-player skirmish");
    check(!mp.allow_activation(), "SessionGuard blocks multiplayer session");
    check(!lobby.allow_activation(), "SessionGuard blocks non-skirmish state");

    MainThreadCommandQueue q;
    q.push_order({"L1", "move", {101, 102}, 900.0, 1400.0, 0.0, 0, 0});
    q.request_attach_native_ai();
    check(q.pending_count() == 1, "MainThreadCommandQueue enqueues order");
    check(q.consume_attach_ai_request(), "MainThreadCommandQueue consumes attach AI request once");
    check(!q.consume_attach_ai_request(), "attach AI request cleared after consume");
    auto drained = q.drain_orders();
    check(drained.size() == 1 && drained[0].action == "move" && q.pending_count() == 0,
          "MainThreadCommandQueue drains cleanly");

    q.push_build_order({"build_refinery_at_ore", "refinery", 801, 0x1234, 1, 950.0, 1450.0, 0.0, 1.57, true});
    check(q.pending_count() == 1, "MainThreadCommandQueue enqueues build order");
    auto bdrained = q.drain_build_orders();
    check(bdrained.size() == 1 && bdrained[0].op == "build_refinery_at_ore" && bdrained[0].has_location,
          "MainThreadCommandQueue drains build orders cleanly");
}

void test_pe_verify_negative_and_real(const std::string& game_path) {
    // Negative test: invalid buffer must fail closed.
    std::vector<uint8_t> bogus(512, 0x90);
    auto neg = ra3cc::detail::verify_image(bogus.data(), bogus.size(), false);
    check(!neg.passed, "pe_verify rejects non-PE buffer (fail-closed)");

    if (!game_path.empty()) {
        auto vr = ra3cc::verify_file(game_path);
        std::cout << "  [INFO] real binary check: build=" << vr.build_tag
                  << " checks=" << vr.checks.size()
                  << " LAA=" << vr.laa << " ASLR=" << vr.aslr << "\n";
        check(vr.passed && vr.checks.size() == 15, "pe_verify passes 15/15 on real local ra3_1.12.game");
    }
}

}  // namespace

int main(int argc, char** argv) {
    std::string game_path;
    for (int i = 1; i + 1 < argc; ++i) {
        if (std::string(argv[i]) == "--game") game_path = argv[i + 1];
    }
    test_ownership_three_way_and_leases();
    test_production_inheritance_and_macro_gate();
    test_minijson_roundtrip();
    test_x86_hook_and_lde();
    test_session_guard_and_command_queue();
    test_pe_verify_negative_and_real(game_path);
    std::cout << "ALL NATIVE TESTS PASSED (" << g_passed << " assertions)\n";
    return 0;
}
