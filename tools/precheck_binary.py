"""Fail-closed offline PE & binary anchor verifier for Red Alert 3 Vanilla v1.12.

Identifies the target build strictly by PE TimeDateStamp + section/byte-level
signatures rather than directory name or full-file SHA-256 (allowing common
4GB LAA patches while still rejecting incompatible or tampered executables).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

RETAIL_STAMP = 0x4A53BB67
STEAM_STAMP = 0x50185C01
IMAGE_FILE_MACHINE_I386 = 0x014C
IMAGE_FILE_LARGE_ADDRESS_AWARE = 0x0020
IMAGE_DLLCHARACTERISTICS_DYNAMIC_BASE = 0x0040


@dataclass(frozen=True)
class BuildProfile:
    tag: str
    label: str
    stamp: int
    object_vt: int
    object_vt_first: int
    team_vt: int | None
    born_call: int
    born_target: int
    release: int
    release_head: int
    entry_external_call: int
    entry_target: int
    create_ai: int
    dispatch: int
    make_ai_order: int
    fog_func: int
    rva_money: int | None
    rva_player_id: int | None


PROFILES: dict[int, BuildProfile] = {
    RETAIL_STAMP: BuildProfile(
        tag="retail-2009",
        label="Retail 1.12",
        stamp=RETAIL_STAMP,
        object_vt=0x00C4DB60,
        object_vt_first=0x006FC130,
        team_vt=0x00C5BCE0,
        born_call=0x007BB3AB,
        born_target=0x00771F40,
        release=0x00416830,
        release_head=0xCD7598A1,
        entry_external_call=0x00583AA1,
        entry_target=0x00838820,
        create_ai=0x00844850,
        dispatch=0x004F23E0,
        make_ai_order=0x00880E90,
        fog_func=0x00542DF0,
        rva_money=0x006CFDFE,
        rva_player_id=0x000FF95B,
    ),
    STEAM_STAMP: BuildProfile(
        tag="steam-2012",
        label="Steam 1.12",
        stamp=STEAM_STAMP,
        object_vt=0x00C54BB0,
        object_vt_first=0x0073A540,
        team_vt=None,
        born_call=0x007F96FB,
        born_target=0x007B0420,
        release=0x00416A00,
        release_head=0xCD7518A1,
        entry_external_call=0x005C51C1,
        entry_target=0x008769C0,
        create_ai=0x008828C0,
        dispatch=0x00533CF0,
        make_ai_order=0x008BE470,
        fog_func=0x00584410,
        rva_money=None,
        rva_player_id=None,
    ),
}

BORN_CONTEXT_U32 = 0xCD8B5256
BORN_HEAD0_U32 = 0x0424448B
BORN_HEAD1_U32 = 0x0380808B
AOB_MONEY = bytes([0x03, 0x78, 0x04, 0x8B, 0x11])
AOB_PLAYER_ID = bytes([0x8B, 0x50, 0x28, 0x8B, 0x42, 0x20])


@dataclass(frozen=True)
class Section:
    name: str
    vaddr: int
    vsize: int
    raw_ptr: int
    raw_size: int


@dataclass
class AnchorCheck:
    name: str
    passed: bool
    detail: str


@dataclass
class VerificationReport:
    path: str
    passed: bool
    build_tag: str
    build_label: str
    size: int
    sha256: str
    machine: int
    timestamp: int
    image_base: int
    large_address_aware: bool
    aslr_enabled: bool
    checks: list[AnchorCheck]
    error: str | None = None


def _parse_pe(data: bytes) -> tuple[int, int, int, int, int, list[Section]]:
    if len(data) < 0x100 or data[:2] != b"MZ":
        raise ValueError("Not a valid MZ/PE executable")
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if e_lfanew + 24 > len(data) or data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        raise ValueError("Missing PE signature")
    machine, num_sec, timestamp, _, _, opt_size, chars = struct.unpack_from(
        "<HHIIIHH", data, e_lfanew + 4
    )
    opt_off = e_lfanew + 24
    if opt_off + opt_size > len(data) or opt_size < 96:
        raise ValueError("Truncated PE optional header")
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic != 0x10B:
        raise ValueError(f"Expected PE32 (0x10B), got 0x{magic:04X}")
    image_base = struct.unpack_from("<I", data, opt_off + 28)[0]
    dll_chars = struct.unpack_from("<H", data, opt_off + 70)[0]
    sec_off = opt_off + opt_size
    if sec_off + num_sec * 40 > len(data):
        raise ValueError("Truncated PE section table")
    sections: list[Section] = []
    for i in range(num_sec):
        off = sec_off + i * 40
        name = data[off : off + 8].rstrip(b"\x00").decode("ascii", "replace")
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, off + 8)
        sections.append(Section(name, vaddr, vsize, raw_ptr, raw_size))
    return machine, timestamp, image_base, chars, dll_chars, sections


def _va_to_raw(va: int, image_base: int, sections: Iterable[Section]) -> int | None:
    if va < image_base:
        return None
    rva = va - image_base
    for sec in sections:
        span = min(sec.vsize, sec.raw_size)
        if sec.vaddr <= rva < sec.vaddr + span:
            return sec.raw_ptr + (rva - sec.vaddr)
    return None


def _in_text(va: int, image_base: int, sections: Iterable[Section]) -> bool:
    if va < image_base:
        return False
    rva = va - image_base
    for sec in sections:
        if sec.name == ".text" and sec.vaddr <= rva < sec.vaddr + sec.vsize:
            return True
    return False


def _read_bytes(data: bytes, image_base: int, sections: list[Section], va: int, size: int) -> bytes | None:
    raw = _va_to_raw(va, image_base, sections)
    if raw is None or raw + size > len(data):
        return None
    return data[raw : raw + size]


def _read_u32(data: bytes, image_base: int, sections: list[Section], va: int) -> int | None:
    raw_bytes = _read_bytes(data, image_base, sections, va, 4)
    if raw_bytes is None:
        return None
    return struct.unpack_from("<I", raw_bytes, 0)[0]


def _decode_rel32_call(data: bytes, image_base: int, sections: list[Section], call_va: int) -> int | None:
    insn = _read_bytes(data, image_base, sections, call_va, 5)
    if insn is None or insn[0] != 0xE8:
        return None
    rel = struct.unpack_from("<i", insn, 1)[0]
    return (call_va + 5 + rel) & 0xFFFFFFFF


def verify_binary(path: str | os.PathLike[str]) -> VerificationReport:
    exe_path = Path(path)
    if not exe_path.is_file():
        return VerificationReport(
            path=str(exe_path),
            passed=False,
            build_tag="missing",
            build_label="Missing",
            size=0,
            sha256="",
            machine=0,
            timestamp=0,
            image_base=0,
            large_address_aware=False,
            aslr_enabled=False,
            checks=[],
            error=f"File not found: {exe_path}",
        )

    data = exe_path.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest().upper()
    try:
        machine, timestamp, image_base, chars, dll_chars, sections = _parse_pe(data)
    except ValueError as exc:
        return VerificationReport(
            path=str(exe_path),
            passed=False,
            build_tag="invalid-pe",
            build_label="Invalid PE",
            size=len(data),
            sha256=sha256,
            machine=0,
            timestamp=0,
            image_base=0,
            large_address_aware=False,
            aslr_enabled=False,
            checks=[],
            error=str(exc),
        )

    laa = bool(chars & IMAGE_FILE_LARGE_ADDRESS_AWARE)
    aslr = bool(dll_chars & IMAGE_DLLCHARACTERISTICS_DYNAMIC_BASE)
    checks: list[AnchorCheck] = []

    checks.append(
        AnchorCheck(
            "pe_x86_i386",
            machine == IMAGE_FILE_MACHINE_I386,
            f"machine=0x{machine:04X}",
        )
    )
    checks.append(
        AnchorCheck(
            "pe_image_base",
            image_base == 0x00400000,
            f"image_base=0x{image_base:08X}",
        )
    )

    profile = PROFILES.get(timestamp)
    if profile is None:
        return VerificationReport(
            path=str(exe_path),
            passed=False,
            build_tag="unsupported",
            build_label="Unsupported Build",
            size=len(data),
            sha256=sha256,
            machine=machine,
            timestamp=timestamp,
            image_base=image_base,
            large_address_aware=laa,
            aslr_enabled=aslr,
            checks=checks,
            error=f"Unsupported TimeDateStamp: 0x{timestamp:08X} (expected 0x{RETAIL_STAMP:08X} or 0x{STEAM_STAMP:08X})",
        )

    v0 = _read_u32(data, image_base, sections, profile.object_vt)
    checks.append(
        AnchorCheck(
            "object_vtable_0",
            v0 == profile.object_vt_first,
            f"got=0x{v0:08X}" if v0 is not None else "unreadable",
        )
    )

    born_ctx = _read_u32(data, image_base, sections, profile.born_call - 4)
    checks.append(
        AnchorCheck(
            "born_call_context",
            born_ctx == BORN_CONTEXT_U32,
            f"got=0x{born_ctx:08X}" if born_ctx is not None else "unreadable",
        )
    )

    born_target = _decode_rel32_call(data, image_base, sections, profile.born_call)
    checks.append(
        AnchorCheck(
            "born_call_target",
            born_target == profile.born_target,
            f"got=0x{born_target:08X}" if born_target is not None else "not E8 call",
        )
    )

    bh0 = _read_u32(data, image_base, sections, profile.born_target)
    bh1 = _read_u32(data, image_base, sections, profile.born_target + 4)
    checks.append(
        AnchorCheck(
            "born_target_head",
            bh0 == BORN_HEAD0_U32 and bh1 == BORN_HEAD1_U32,
            f"got=({bh0:#010x}, {bh1:#010x})" if bh0 is not None and bh1 is not None else "unreadable",
        )
    )

    rel_head = _read_u32(data, image_base, sections, profile.release)
    checks.append(
        AnchorCheck(
            "release_head",
            rel_head == profile.release_head,
            f"got=0x{rel_head:08X}" if rel_head is not None else "unreadable",
        )
    )

    entry_target = _decode_rel32_call(data, image_base, sections, profile.entry_external_call)
    checks.append(
        AnchorCheck(
            "team_transfer_call",
            entry_target == profile.entry_target,
            f"got=0x{entry_target:08X}" if entry_target is not None else "not E8 call",
        )
    )

    for label, va in (
        ("create_ai_entry", profile.create_ai),
        ("dispatch_entry", profile.dispatch),
        ("make_ai_order_entry", profile.make_ai_order),
        ("fog_func_entry", profile.fog_func),
    ):
        prologue = _read_bytes(data, image_base, sections, va, 8)
        ok = prologue is not None and _in_text(va, image_base, sections)
        checks.append(
            AnchorCheck(
                label,
                ok,
                prologue.hex() if prologue is not None else "unreadable",
            )
        )

    if profile.team_vt is not None:
        tv0 = _read_u32(data, image_base, sections, profile.team_vt)
        checks.append(
            AnchorCheck(
                "team_vtable_0_in_text",
                tv0 is not None and _in_text(tv0, image_base, sections),
                f"got=0x{tv0:08X}" if tv0 is not None else "unreadable",
            )
        )

    if profile.rva_money is not None:
        got_money = _read_bytes(data, image_base, sections, image_base + profile.rva_money, len(AOB_MONEY))
        checks.append(
            AnchorCheck(
                "aob_money",
                got_money == AOB_MONEY,
                got_money.hex() if got_money is not None else "unreadable",
            )
        )

    if profile.rva_player_id is not None:
        got_pid = _read_bytes(
            data, image_base, sections, image_base + profile.rva_player_id, len(AOB_PLAYER_ID)
        )
        checks.append(
            AnchorCheck(
                "aob_player_id",
                got_pid == AOB_PLAYER_ID,
                got_pid.hex() if got_pid is not None else "unreadable",
            )
        )

    all_passed = all(c.passed for c in checks)
    return VerificationReport(
        path=str(exe_path),
        passed=all_passed,
        build_tag=profile.tag,
        build_label=profile.label,
        size=len(data),
        sha256=sha256,
        machine=machine,
        timestamp=timestamp,
        image_base=image_base,
        large_address_aware=laa,
        aslr_enabled=aslr,
        checks=checks,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed PE & anchor verifier for RA3 v1.12")
    parser.add_argument(
        "--game",
        default=os.environ.get("RA3_GAME_EXE", ""),
        help="Path to ra3_1.12.game (or set RA3_GAME_EXE)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    args = parser.parse_args(argv)
    if not args.game:
        parser.error("Provide --game <path-to-ra3_1.12.game> or set RA3_GAME_EXE")

    report = verify_binary(args.game)
    if args.json:
        print(json.dumps(asdict(report), indent=2, ensure_ascii=False))
    else:
        status = "PASS" if report.passed else "FAIL"
        print(
            f"[{status}] {report.path} | build={report.build_tag} ({report.build_label}) "
            f"stamp=0x{report.timestamp:08X} LAA={report.large_address_aware} ASLR={report.aslr_enabled}"
        )
        if report.error:
            print(f"  ERROR: {report.error}")
        passed_n = sum(1 for c in report.checks if c.passed)
        print(f"  Checks: {passed_n}/{len(report.checks)}")
        for chk in report.checks:
            print(f"    [{'PASS' if chk.passed else 'FAIL'}] {chk.name}: {chk.detail}")

    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
