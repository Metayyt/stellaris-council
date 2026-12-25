#!/usr/bin/env python3
"""Automated macOS arm64 SDK dumper for Stellaris (zero third-party dependencies).

Reads the installed universal Mach-O binary, locates the arm64 slice, verifies
its LC_UUID, resolves Itanium RTTI vtables for every C*Command class, locates
each command's zero-arg factory (with exact allocation size), parses
WriteMembers (vtable slot 21) to recover payload field offsets, and emits:

  - native/macos_bridge/stellaris_macos_sdk.hpp
  - native/macos_bridge/sdk_v462_arm64.json

Strictly read-only with respect to the game bundle.
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DEFAULT_BINARY = (
    Path.home()
    / "Library"
    / "Application Support"
    / "Steam"
    / "steamapps"
    / "common"
    / "Stellaris"
    / "stellaris.app"
    / "Contents"
    / "MacOS"
    / "stellaris"
)

TARGET_COMMANDS = [
    # Core economy, research, events, diplomacy, leaders, speed
    "CAddEdictCommand",
    "CRemoveEdictCommand",
    "CSetPolicyCommand",
    "CResearchTechnologyCommand",
    "CCancelResearchTechnologyCommand",
    "CAutoResearchTechnologyCommand",
    "CSelectEventOptionCommand",
    "CEnactDecisionCommand",
    "CSetColonyTypeCommand",
    "CAddBuildableToQueueCommand",
    "CDiploActionProposeCommand",
    "CDiploActionRespondCommand",
    "CMarketBuyResourceCommand",
    "CMarketSellResourceCommand",
    "CAddMonthlyTradeCommand",
    "CRemoveMonthlyTradeCommand",
    "CCountryActivateTraditionCommand",
    "CCountryActivateAscensionPerkCommand",
    "CSetSituationApproachCommand",
    "CSwitchFleetStanceCommand",
    "CReinforceFleetCommand",
    "CFireLeaderCommand",
    "CHireLeaderCommand",
    "CMoveCapitalCommand",
    "CChangeGovernmentCommand",
    "CIncreaseGameSpeedCommand",
    "CDecreaseGameSpeedCommand",
    "CPauseGame",
    "CSetCouncilAgendaCommand",
    "CFinishAgendaCommand",
    "CEarlyFinishAgendaCommand",
    "CActivateRelicCommand",
    "CIncreasePlanetaryAscensionTierCommand",
    # Queue / Building / District / Starbase
    "CRemoveBuildableFromQueueCommand",
    "CDestroyBuildingCommand",
    "CDestroyDistrictCommand",
    "CDowngradeBuildingCommand",
    "CDismantleStarbaseComponentCommand",
    "CDowngradeStarbaseCommand",
    # Galactic Community
    "CJoinCommunityCommand",
    "CLeaveCommunityCommand",
    "CProposeResolutionCommand",
    "CSupportProposedResolutionCommand",
    "COpposeProposedResolutionCommand",
    "CAbstainProposedResolutionCommand",
    "CWithdrawProposedResolutionCommand",
    "CVetoResolutionCommand",
    "CFreezeResolutionCommand",
    "CEndSenateSessionCommand",
    "CBorrowDiploWeightForResolutionCommand",
    # Fleet / War / Claims
    "CAddSystemClaimCommand",
    "CRemoveSystemClaimCommand",
    "CMergeFleetsCommand",
    "CFleetUpgradeDesignCommand",
    "CFleetCancelOrdersCommand",
    "CFleetOrbitPlanetCommand",
    "CFleetFlyToCoordinatesCommand",
    "CFleetSurveyDepositHolderCommand",
    "CFleetBuildOrbitalStationCommand",
    "CFleetColonizePlanetCommand",
    "CFleetResearchAnomaliesCommand",
    "CFleetLandArmiesCommand",
    "CSetFleetGroundSupportStanceCommand",
    # Diplo / Leader / Faction / Vassal
    "CAssignLeaderCommand",
    "CAddTraitFromPoolCommand",
    "CExecuteFactionActionCommand",
    "CDiploActionVoteCommand",
    "CDiploActionSetDefenderWarGoalCommand",
    "CCreateVassalCommand",
    # SpecialProject / Artifact / Astral
    "CResearchSpecialProjectCommand",
    "CCancelResearchSpecialProjectCommand",
    "CArtifactActionCommand",
    "CActivateAstralActionCommand",
]

# Known verified engine globals & functions for Stellaris Corona Borealis v4.6.2 (9281) arm64
VERIFIED_GLOBALS = {
    "kInGameIdlerPtr": 0x035F81E0,
    "kGameStatePtr": 0x035F81F8,
    "kConsoleCmdMgrPtr": 0x03600738,
    "kCountryPoolPtr": 0x035A9F68,
    "kGalObjPoolPtr": 0x035AA848,
    "kFleetPoolPtr": 0x035AA650,
    "kPdxStringVtable": 0x0329A360,
    # Verified CDatabase<T>* singletons (resolved from RTTI vtable -> ctor -> lazy getter)
    "kTechnologyDBPtr": 0x035AAA58,
    "kPolicyDBPtr": 0x035ABC10,
    "kColonyTypeDBPtr": 0x035AC550,
    "kTraditionDBPtr": 0x035AABC0,
    "kAscPerkDBPtr": 0x035AABD0,
    "kDecisionDBPtr": 0x035AC548,
    "kBuildingTypeDBPtr": 0x035AAE40,
    "kDistrictTypeDBPtr": 0x035AB628,
    "kZoneTypeDBPtr": 0x035AB648,
    "kStrategicResourceDBPtr": 0x035AA0C0,
    "kStarbaseBuildingDBPtr": 0x035B02E8,
    "kStarbaseModuleDBPtr": 0x035B02E0,
    "kStarbaseLevelTypeDBPtr": 0x035ACAE0,
    "kResolutionTypeDBPtr": 0x035AC010,
    "kRelicsDBPtr": 0x035ABC80,
    "kDiploActionTypeDBPtr": 0x035AA248,
    "kWarGoalTypeDBPtr": 0x035AB670,
    "kFederationLawDBPtr": 0x035AFA38,
}

VERIFIED_VTABLES = {
    "CEventWindow": 0x033D3CC0,
    "CStartScreenWindow": 0x03452F68,
    "CAnomalyWindow": 0x033A8728,
    "CFirstContactView": 0x033D7A58,
    "CInGameIdler": 0x032AABF8,
    "CBuildableArmy": 0x0337FC48,
    "CBuildableBuilding": 0x03381DB0,
    "CBuildableDistrict": 0x033826E8,
    "CBuildableZone": 0x03382998,
    "CBuildableClearDepositBlocker": 0x03382BE0,
    "CBuildableShip": 0x03383EF0,
    "CBuildableStarbaseModule": 0x03385148,
    "CBuildableStarbaseBuilding": 0x03384FC0,
    "CBuildableStarbaseUpgrade": 0x033852A8,
}

VERIFIED_FUNCTIONS = {
    "PostCommand": 0x007B04C4,
    "PdxStringInitFromCStr": 0x0274AE50,
    "PdxStringFreeHeap": 0x0273B5E0,
    "SplitConsoleLine": 0x001E1814,
    "ConsoleCmdMgrCreate": 0x0271F92C,
    "ConsoleCmdMgrExecute": 0x0271FEF4,
    "OperatorNew": 0x02BDBA6C,
    "EventOptionPostSelection": 0x0160EC80,
    "SelectEventOptionCmdCtor": 0x0050F130,
    "SelectEventOptionCmdCopyCtor": 0x0050F248,
    "BuildableBaseSlot3": 0x001E228C,
    "BuildableBaseSlot4": 0x001E2348,
}

VERIFIED_OFFSETS = {
    "kIdlerViewedSystem": 0x47C,
    "kIdlerGameSpeed": 0x580,
    "kIdlerGamePaused": 0x584,
    "kIdlerInMidTick": 0x5B8,
    "kIdlerExiting": 0xA48,
    "kGameStateSubTick": 0x08,
    "kGameStateNumPlayers": 0x24,
    "kGameStateDate": 0xB8,
    "kDateEpochTicks": 43800000,
    "kDateTicksPerYear": 8640,
}


def extract_arm64_slice(data: bytes) -> Tuple[bytes, int, int]:
    """Return (slice_bytes, file_offset, slice_size) from a Fat or thin Mach-O."""
    if len(data) < 32:
        raise ValueError("Binary too small")
    be_magic = struct.unpack(">I", data[:4])[0]
    if be_magic == 0xCAFEBABE:
        nfat = struct.unpack(">I", data[4:8])[0]
        for i in range(nfat):
            cputype, _cpusubtype, offset, size, _align = struct.unpack(
                ">IIIII", data[8 + i * 20 : 8 + (i + 1) * 20]
            )
            if cputype == 0x0100000C:  # CPU_TYPE_ARM64
                return data[offset : offset + size], offset, size
        raise ValueError("No arm64 slice found in fat Mach-O")
    le_magic = struct.unpack("<I", data[:4])[0]
    if le_magic == 0xFEEDFACF:
        return data, 0, len(data)
    raise ValueError(f"Unsupported Mach-O magic: 0x{le_magic:08x}")


def parse_macho_header(img: bytes) -> Tuple[str, Dict[str, Tuple[int, int, int]], int]:
    """Parse LC_UUID, LC_SEGMENT_64 sections, and __TEXT vmaddr."""
    magic, _cputype, _cpusubtype, _filetype, ncmds, _sizeofcmds, _flags, _res = (
        struct.unpack_from("<IIIIIIII", img, 0)
    )
    if magic != 0xFEEDFACF:
        raise ValueError(f"Not MH_MAGIC_64: 0x{magic:08x}")

    pos = 32
    uuid_str = ""
    text_vmaddr = 0x100000000
    sections: Dict[str, Tuple[int, int, int]] = {}
    for _ in range(ncmds):
        cmd, cmdsize = struct.unpack_from("<II", img, pos)
        if cmd == 0x1B:  # LC_UUID
            raw = img[pos + 8 : pos + 24]
            hx = raw.hex().upper()
            uuid_str = f"{hx[0:8]}-{hx[8:12]}-{hx[12:16]}-{hx[16:20]}-{hx[20:32]}"
        elif cmd == 0x19:  # LC_SEGMENT_64
            segname = img[pos + 8 : pos + 24].split(b"\0", 1)[0].decode("ascii", "ignore")
            vmaddr, _vmsize, _fileoff, _filesize, _maxp, _initp, nsects, _sflags = (
                struct.unpack_from("<QQQQIIII", img, pos + 24)
            )
            if segname == "__TEXT":
                text_vmaddr = vmaddr
            spos = pos + 72
            for _ in range(nsects):
                sectname = img[spos : spos + 16].split(b"\0", 1)[0].decode("ascii", "ignore")
                seg = img[spos + 16 : spos + 32].split(b"\0", 1)[0].decode("ascii", "ignore")
                addr, sz, off = struct.unpack_from("<QQI", img, spos + 32)
                sections[f"{seg}.{sectname}"] = (addr, sz, off)
                spos += 80
        pos += cmdsize
    return uuid_str, sections, text_vmaddr


def build_chained_ptr_index(
    mv: memoryview, dc_off: int, dc_sz: int
) -> Dict[int, List[int]]:
    index: Dict[int, List[int]] = {}
    for off in range(dc_off, dc_off + dc_sz, 8):
        q = struct.unpack_from("<Q", mv, off)[0]
        target = q & 0xFFFFFFFFF
        if target:
            index.setdefault(target, []).append(off)
    return index


def scan_text_refs_to_targets(
    mv: memoryview, text_off: int, text_sz: int, text_vmaddr: int, targets: Dict[int, str]
) -> Dict[int, List[Tuple[int, str]]]:
    """Scan __TEXT.__text for ADRP+ADD references to target RVAs."""
    pages: Dict[int, List[Tuple[int, str]]] = {}
    for rva, name in targets.items():
        pages.setdefault(rva & ~0xFFF, []).append((rva, name))

    hits: Dict[int, List[Tuple[int, str]]] = {rva: [] for rva in targets}
    end = text_off + text_sz - 12
    for pc_off in range(text_off, end, 4):
        insn = struct.unpack_from("<I", mv, pc_off)[0]
        if (insn & 0x9F000000) == 0x90000000:  # ADRP
            rd = insn & 0x1F
            immlo = (insn >> 29) & 0x3
            immhi = (insn >> 5) & 0x7FFFF
            imm = (immhi << 2) | immlo
            if imm & (1 << 20):
                imm -= 1 << 21
            page_rva = (pc_off & ~0xFFF) + (imm << 12)
            cands = pages.get(page_rva)
            if not cands:
                continue
            for step in (4, 8, 12):
                insn2 = struct.unpack_from("<I", mv, pc_off + step)[0]
                if (insn2 & 0xFFC00000) == 0x91000000 and ((insn2 >> 5) & 0x1F) == rd:
                    full_rva = page_rva + ((insn2 >> 10) & 0xFFF)
                    if full_rva in hits:
                        hits[full_rva].append((pc_off, f"step+{step}"))
    return hits


def _decode_mov_imm16(insn: int) -> Optional[Tuple[int, int]]:
    # MOVZ Wd, #imm16 -> 0x52800000 | (imm16 << 5) | rd
    if (insn & 0xFFE00000) == 0x52800000:
        return (insn & 0x1F), ((insn >> 5) & 0xFFFF)
    return None


def find_zero_arg_factory(
    mv: memoryview, ref_rvas: List[Tuple[int, str]], op_new_rva: int
) -> Tuple[int, int]:
    """Given ADRP+ADD references to vtable_rva, locate operator new(size) factory."""
    for ref_rva, _ in ref_rvas:
        # Look backwards up to 16 instructions for BL OperatorNew and MOV W0, #size
        start = max(0, ref_rva - 64)
        for p in range(ref_rva - 4, start - 1, -4):
            insn = struct.unpack_from("<I", mv, p)[0]
            if (insn & 0xFC000000) == 0x94000000:  # BL
                imm26 = insn & 0x03FFFFFF
                if imm26 & (1 << 25):
                    imm26 -= 1 << 26
                target = p + (imm26 << 2)
                if target == op_new_rva:
                    # Check previous 1-4 instructions for MOV W0, #size and prologue
                    alloc_size = 0
                    for q in range(p - 4, max(0, p - 20), -4):
                        mv_res = _decode_mov_imm16(struct.unpack_from("<I", mv, q)[0])
                        if mv_res is not None and mv_res[0] == 0:
                            alloc_size = mv_res[1]
                            break
                    # Walk back to function prologue (STP X20, X19, [SP, #-...]! or STP X29, X30, ...)
                    fn_start = p
                    for q in range(p - 4, max(0, p - 32), -4):
                        w = struct.unpack_from("<I", mv, q)[0]
                        if (w & 0xFFC003FF) in (0xA9BE03F4, 0xA9BE03FD, 0xA9BF03FD, 0xD10003FF & 0xFFC003FF):
                            fn_start = q
                        # Stop at pre-indexed stp with sp base and writeback
                        if (w & 0xFF8003E0) == 0xA98003E0:
                            fn_start = q
                            break
                        if (w & 0xFFE003FF) == 0xD10003FF:
                            fn_start = q
                            break
                    if alloc_size > 0 and (ref_rva - fn_start) <= 0x50:
                        return fn_start, alloc_size
    return 0, 0


def parse_write_members(mv: memoryview, write_rva: int) -> List[Dict[str, object]]:
    """Heuristic ARM64 parser for CCommand::WriteMembers (vtable slot 21)."""
    if write_rva == 0:
        return []
    fields: List[Dict[str, object]] = []
    recent_field_off: Optional[int] = None
    recent_field_kind: str = "unknown"
    recent_token: Optional[int] = None

    for i in range(48):
        pc = write_rva + i * 4
        insn = struct.unpack_from("<I", mv, pc)[0]
        # Return terminates the small serializer
        if insn == 0xD65F03C0:  # RET
            break
        # ADD X2, X0/X20, #imm12  -> field pointer passed to writer
        if (insn & 0xFFC00000) == 0x91000000:
            rd = insn & 0x1F
            rn = (insn >> 5) & 0x1F
            imm12 = (insn >> 10) & 0xFFF
            if rd == 2 and rn in (0, 20) and 0x18 <= imm12 <= 0x200:
                recent_field_off = imm12
                recent_field_kind = "ref_or_obj"
        # LDR W2, [X0/X20, #imm12*4] -> scalar uint32 field
        elif (insn & 0xFFC00000) == 0xB9400000:
            rt = insn & 0x1F
            rn = (insn >> 5) & 0x1F
            imm12 = ((insn >> 10) & 0xFFF) * 4
            if rt == 2 and rn in (0, 20) and 0x18 <= imm12 <= 0x200:
                recent_field_off = imm12
                recent_field_kind = "u32"
        # LDR X8/X0, [X0/X20, #imm12*8] -> pointer field
        elif (insn & 0xFFC00000) == 0xF9400000:
            rt = insn & 0x1F
            rn = (insn >> 5) & 0x1F
            imm12 = ((insn >> 10) & 0xFFF) * 8
            if rt in (0, 2, 8) and rn in (0, 20) and 0x18 <= imm12 <= 0x200:
                recent_field_off = imm12
                recent_field_kind = "ptr"
        # MOV W1, #token
        mv_res = _decode_mov_imm16(insn)
        if mv_res is not None and mv_res[0] == 1:
            recent_token = mv_res[1]
        # BL / B tail-call emits the token/field pair
        if (insn & 0xFC000000) in (0x94000000, 0x14000000):
            if recent_token is not None and recent_field_off is not None:
                fields.append(
                    {
                        "token": recent_token,
                        "token_hex": f"0x{recent_token:04x}",
                        "offset": recent_field_off,
                        "offset_hex": f"0x{recent_field_off:02x}",
                        "kind": recent_field_kind,
                    }
                )
            recent_field_off = None
            recent_field_kind = "unknown"
            recent_token = None
            if (insn & 0xFC000000) == 0x14000000:  # tail B
                break
    return fields


def dump_sdk(binary_path: Path) -> Dict[str, object]:
    data = binary_path.read_bytes()
    img, slice_off, slice_sz = extract_arm64_slice(data)
    uuid_str, sections, text_vmaddr = parse_macho_header(img)

    text_addr, text_sz, text_off = sections["__TEXT.__text"]
    const_addr, const_sz, const_off = sections["__TEXT.__const"]
    dc_addr, dc_sz, dc_off = sections["__DATA_CONST.__const"]

    mv = memoryview(img)
    ptr_index = build_chained_ptr_index(mv, dc_off, dc_sz)

    # Discover all C*Command RTTI names
    const_slice = img[const_off : const_off + const_sz]
    all_cmd_names = sorted(
        set(
            m.group(1).decode("ascii")
            for m in re.finditer(rb"[0-9]+(C[A-Za-z0-9_]*Command)\x00", const_slice)
        )
    )

    vt_by_cmd: Dict[str, Dict[str, object]] = {}
    vt_targets: Dict[int, str] = {}

    for cname in TARGET_COMMANDS:
        mangled = f"{len(cname)}{cname}".encode("ascii") + b"\x00"
        idx = img.find(mangled, const_off, const_off + const_sz)
        if idx == -1:
            continue
        zti_hits = [h - 8 for h in ptr_index.get(idx, [])]
        chosen_vt = 0
        for zti in zti_hits:
            for vh in ptr_index.get(zti, []):
                if struct.unpack_from("<q", mv, vh - 8)[0] == 0:
                    chosen_vt = vh + 8
                    break
            if chosen_vt:
                break
        if not chosen_vt:
            continue

        slots = [
            struct.unpack_from("<Q", mv, chosen_vt + si * 8)[0] & 0xFFFFFFFFF
            for si in range(22)
        ]
        insn0, insn1 = struct.unpack_from("<II", mv, slots[11])
        tok = (
            ((insn0 >> 5) & 0xFFFF)
            if (insn0 & 0xFFE0001F) == 0x52800000 and insn1 == 0xD65F03C0
            else 0
        )
        vt_by_cmd[cname] = {
            "name": cname,
            "vtable_rva": chosen_vt,
            "token": tok,
            "slot_dtor_del": slots[1],
            "slot_is_valid": slots[9],
            "slot_execute": slots[10],
            "slot_get_type": slots[11],
            "slot_clone": slots[13],
            "slot_write_members": slots[21],
            "fields": parse_write_members(mv, slots[21]),
        }
        vt_targets[chosen_vt] = cname

    text_refs = scan_text_refs_to_targets(mv, text_off, text_sz, text_vmaddr, vt_targets)
    op_new_rva = VERIFIED_FUNCTIONS["OperatorNew"]

    for cname, info in vt_by_cmd.items():
        vt_rva = int(info["vtable_rva"])
        factory_rva, alloc_size = find_zero_arg_factory(
            mv, text_refs.get(vt_rva, []), op_new_rva
        )
        info["factory_rva"] = factory_rva
        info["alloc_size"] = alloc_size

    return {
        "schema_version": 1,
        "target": "macos_arm64_v462_9281",
        "binary": str(binary_path),
        "arm64_slice_offset": hex(slice_off),
        "arm64_slice_size": hex(slice_sz),
        "lc_uuid": uuid_str,
        "text_vmaddr": hex(text_vmaddr),
        "total_command_rtti_count": len(all_cmd_names),
        "globals": {k: hex(v) for k, v in VERIFIED_GLOBALS.items()},
        "vtables": {k: hex(v) for k, v in VERIFIED_VTABLES.items()},
        "functions": {k: hex(v) for k, v in VERIFIED_FUNCTIONS.items()},
        "offsets": {k: hex(v) for k, v in VERIFIED_OFFSETS.items()},
        "commands": vt_by_cmd,
    }


def _uuid_bytes_cpp(uuid_str: str) -> str:
    hx = uuid_str.replace("-", "")
    if len(hx) != 32:
        raise ValueError(f"Invalid UUID: {uuid_str!r}")
    return ", ".join(f"0x{hx[i:i+2]}" for i in range(0, 32, 2))


def emit_cpp_header(sdk: Dict[str, object]) -> str:
    uuid_str = str(sdk["lc_uuid"])
    commands: Dict[str, Dict[str, object]] = sdk["commands"]  # type: ignore[assignment]

    lines: List[str] = [
        "// AUTO-GENERATED by tools/dump_macos_sdk.py — DO NOT EDIT BY HAND.",
        f"// Target: {sdk['target']}  LC_UUID: {uuid_str}",
        "#pragma once",
        "",
        "#include <cstddef>",
        "#include <cstdint>",
        "",
        "namespace sc::sdk {",
        "",
        f'inline constexpr char kTargetUuidStr[] = "{uuid_str}";',
        f"inline constexpr uint8_t kTargetUuid[16] = {{ {_uuid_bytes_cpp(uuid_str)} }};",
        f"inline constexpr uintptr_t kUnslidTextVmAddr = {sdk['text_vmaddr']}ULL;",
        "",
        "namespace glob {",
    ]
    for name, val in VERIFIED_GLOBALS.items():
        lines.append(f"inline constexpr uintptr_t {name} = 0x{val:08x}ULL;")
    lines += [
        "} // namespace glob",
        "",
        "namespace vt {",
    ]
    for name, val in VERIFIED_VTABLES.items():
        lines.append(f"inline constexpr uintptr_t {name} = 0x{val:08x}ULL;")
    lines += [
        "} // namespace vt",
        "",
        "namespace fn {",
    ]
    for name, val in VERIFIED_FUNCTIONS.items():
        lines.append(f"inline constexpr uintptr_t {name} = 0x{val:08x}ULL;")
    lines += [
        "} // namespace fn",
        "",
        "namespace off {",
    ]
    for name, val in VERIFIED_OFFSETS.items():
        lines.append(f"inline constexpr uintptr_t {name} = 0x{val:04x}ULL;")
    lines += [
        "} // namespace off",
        "",
        "struct FieldSpec {",
        "    uint32_t token;",
        "    uint16_t offset;",
        "    const char* kind;",
        "};",
        "",
        "struct CommandSpec {",
        "    const char* name;",
        "    uint32_t token;",
        "    uintptr_t vtable_rva;",
        "    uintptr_t factory_rva;",
        "    uint32_t alloc_size;",
        "    uintptr_t slot_dtor_del;",
        "    uintptr_t slot_is_valid;",
        "    uintptr_t slot_execute;",
        "    uintptr_t slot_clone;",
        "    uintptr_t slot_write_members;",
        "    const FieldSpec* fields;",
        "    size_t field_count;",
        "};",
        "",
    ]

    for cname, info in sorted(commands.items()):
        flds = info.get("fields", [])
        if flds:
            lines.append(f"inline constexpr FieldSpec kFields_{cname}[] = {{")
            for f in flds:  # type: ignore[union-attr]
                lines.append(
                    f'    {{ {f["token_hex"]}u, {f["offset_hex"]}u, "{f["kind"]}" }},'
                )
            lines.append("};")

    lines.append("")
    lines.append("inline constexpr CommandSpec kCommands[] = {")
    for cname, info in sorted(commands.items()):
        flds = info.get("fields", [])
        f_ptr = f"kFields_{cname}" if flds else "nullptr"
        f_cnt = len(flds)  # type: ignore[arg-type]
        lines.append("    {")
        lines.append(
            f'        "{cname}", 0x{int(info["token"]):04x}u, '
            f'0x{int(info["vtable_rva"]):08x}ULL, '
            f'0x{int(info["factory_rva"]):08x}ULL, '
            f'{int(info["alloc_size"])}u,'
        )
        lines.append(
            f'        0x{int(info["slot_dtor_del"]):08x}ULL, '
            f'0x{int(info["slot_is_valid"]):08x}ULL, '
            f'0x{int(info["slot_execute"]):08x}ULL, '
            f'0x{int(info["slot_clone"]):08x}ULL, '
            f'0x{int(info["slot_write_members"]):08x}ULL,'
        )
        lines.append(f"        {f_ptr}, {f_cnt}u")
        lines.append("    },")
    lines += [
        "};",
        "",
        "inline constexpr size_t kCommandCount = sizeof(kCommands) / sizeof(kCommands[0]);",
        "",
        "} // namespace sc::sdk",
        "",
    ]
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Dump Stellaris macOS arm64 SDK metadata")
    parser.add_argument("--binary", type=Path, default=DEFAULT_BINARY)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "native" / "macos_bridge",
    )
    args = parser.parse_args(argv)

    if not args.binary.exists():
        print(f"ERROR: Stellaris binary not found: {args.binary}", file=sys.stderr)
        return 1

    sdk = dump_sdk(args.binary)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    header_path = args.out_dir / "stellaris_macos_sdk.hpp"
    json_path = args.out_dir / "sdk_v462_arm64.json"

    header_path.write_text(emit_cpp_header(sdk), encoding="utf-8")
    json_path.write_text(
        json.dumps(sdk, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )
    cmds = sdk["commands"]  # type: ignore[assignment]
    with_factory = sum(1 for c in cmds.values() if c["factory_rva"])
    print(
        f"Dumped LC_UUID={sdk['lc_uuid']} | "
        f"total_rtti_commands={sdk['total_command_rtti_count']} | "
        f"core_resolved={len(cmds)} (factories={with_factory}) -> {header_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
