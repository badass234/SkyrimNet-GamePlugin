#!/usr/bin/env python3
"""TES5 / Skyrim Special Edition (Form Version 44) binary plugin writer, reader, and validator."""

from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path
from typing import Any


def pack_subrecord(sig: bytes, data: bytes) -> bytes:
    """Pack a TES5 subrecord, automatically emitting `XXXX` prefix if `len(data) > 0xFFFF`."""
    if len(sig) != 4:
        raise ValueError(f"Subrecord signature must be 4 bytes, got {sig!r}")
    n = len(data)
    if n <= 0xFFFF:
        return sig + struct.pack("<H", n) + data
    return (
        b"XXXX"
        + struct.pack("<HI", 4, n)
        + sig
        + struct.pack("<H", 0)
        + data
    )


def pack_record(
    sig: bytes,
    form_id: int,
    subrecords: list[tuple[bytes, bytes]],
    flags: int = 0,
    version: int = 44,
    vc_info: int = 0,
) -> bytes:
    """Pack a TES5 record with 24-byte header (Form Version 44 for SSE)."""
    if len(sig) != 4:
        raise ValueError(f"Record signature must be 4 bytes, got {sig!r}")
    body = b"".join(pack_subrecord(st, sd) for st, sd in subrecords)
    header = struct.pack(
        "<4sIIIIHH",
        sig,
        len(body),
        flags & 0xFFFFFFFF,
        form_id & 0xFFFFFFFF,
        vc_info & 0xFFFFFFFF,
        version & 0xFFFF,
        0,
    )
    return header + body


def pack_grup(
    label: bytes | int,
    group_type: int,
    payload: bytes,
    stamp: int = 0,
) -> bytes:
    """Pack a TES5 GRUP container (`size` includes the 24-byte GRUP header)."""
    if isinstance(label, int):
        label_bytes = struct.pack("<i", label) if label < 0 else struct.pack("<I", label & 0xFFFFFFFF)
    else:
        if len(label) != 4:
            raise ValueError(f"GRUP label must be 4 bytes or int, got {label!r}")
        label_bytes = label
    total_size = 24 + len(payload)
    header = struct.pack("<4sI4sIII", b"GRUP", total_size, label_bytes, group_type, stamp, 0)
    return header + payload


def interior_cell_block_subblock(cell_fid: int) -> tuple[int, int]:
    """Compute Skyrim interior CELL GRUP block and sub-block indices from local FormID."""
    local_id = cell_fid & 0x00FFFFFF
    block = local_id % 10
    sub_block = (local_id // 10) % 10
    return block, sub_block


def pack_interior_cell_grup(
    cell_fid: int,
    cell_record_bytes: bytes,
    persistent_children_bytes: bytes = b"",
    temporary_children_bytes: bytes = b"",
) -> bytes:
    """Wrap an interior CELL and its child REFR/ACHR records in canonical SSE block/sub-block GRUPs."""
    block, sub_block = interior_cell_block_subblock(cell_fid)
    cell_children_payload = b""
    if persistent_children_bytes:
        cell_children_payload += pack_grup(cell_fid, 8, persistent_children_bytes)
    if temporary_children_bytes:
        cell_children_payload += pack_grup(cell_fid, 9, temporary_children_bytes)

    cell_bundle = cell_record_bytes
    if cell_children_payload:
        cell_bundle += pack_grup(cell_fid, 6, cell_children_payload)

    sub_grup = pack_grup(sub_block, 3, cell_bundle)
    block_grup = pack_grup(block, 2, sub_grup)
    return pack_grup(b"CELL", 0, block_grup)


def count_records_and_grups(payload: bytes) -> tuple[int, int]:
    """Walk serialized GRUP/record payload after `TES4` and return `(records_count, grups_count)`."""
    records = 0
    grups = 0
    n = len(payload)

    def _walk(pos: int, end: int) -> None:
        nonlocal records, grups
        while pos + 24 <= end:
            sig = payload[pos : pos + 4]
            if sig == b"GRUP":
                gsize = struct.unpack_from("<I", payload, pos + 4)[0]
                if gsize < 24 or pos + gsize > end:
                    raise ValueError(f"Malformed GRUP size {gsize} at offset {pos}")
                grups += 1
                _walk(pos + 24, pos + gsize)
                pos += gsize
            else:
                rsize = struct.unpack_from("<I", payload, pos + 4)[0]
                if pos + 24 + rsize > end:
                    raise ValueError(f"Malformed record {sig!r} size {rsize} at offset {pos}")
                records += 1
                pos += 24 + rsize
        if pos != end:
            raise ValueError(f"GRUP/record walk ended at {pos}, expected {end}")

    _walk(0, n)
    return records, grups


def pack_tes4_header(
    author: str,
    description: str,
    masters: list[str],
    num_records: int,
    next_object_id: int,
    flags: int = 0,
    version: int = 44,
    hedr_version: float = 1.71,
) -> bytes:
    """Build SSE `TES4` file header record."""
    subs: list[tuple[bytes, bytes]] = [
        (b"HEDR", struct.pack("<fII", hedr_version, num_records, next_object_id)),
        (b"CNAM", author.encode("utf-8") + b"\x00"),
        (b"SNAM", description.encode("utf-8") + b"\x00"),
    ]
    for m in masters:
        subs.append((b"MAST", m.encode("latin1") + b"\x00"))
        subs.append((b"DATA", b"\x00" * 8))
    return pack_record(b"TES4", 0, subs, flags=flags, version=version)


def unpack_subrecords(body: bytes) -> list[tuple[bytes, bytes]]:
    """Decode TES5 record payload subrecords, supporting `XXXX` extended lengths."""
    subs: list[tuple[bytes, bytes]] = []
    sp = 0
    end = len(body)
    ext_len: int | None = None
    while sp + 6 <= end:
        st = body[sp : sp + 4]
        sl = struct.unpack_from("<H", body, sp + 4)[0]
        sp += 6
        if st == b"XXXX" and sl == 4 and sp + 4 <= end:
            ext_len = struct.unpack_from("<I", body, sp)[0]
            sp += 4
            continue
        if ext_len is not None:
            sl = ext_len
            ext_len = None
        if sp + sl > end:
            raise ValueError(f"Truncated subrecord {st!r} at {sp} (len={sl}, end={end})")
        subs.append((st, body[sp : sp + sl]))
        sp += sl
    if sp != end:
        raise ValueError(f"Unconsumed bytes after subrecords: {sp} != {end}")
    return subs


def scan_plugin_records(
    path: Path | str,
    record_types: set[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Read records from an `.esm`/`.esp`/`.esl` file grouped by 4-char signature."""
    data = Path(path).read_bytes()
    out: dict[str, list[dict[str, Any]]] = {}
    end_all = len(data)

    def _walk(pos: int, end: int) -> None:
        while pos + 24 <= end:
            sig = data[pos : pos + 4]
            if sig == b"GRUP":
                gsize = struct.unpack_from("<I", data, pos + 4)[0]
                if gsize < 24 or pos + gsize > end:
                    raise ValueError(f"Corrupt GRUP size {gsize} in {path} at {pos}")
                _walk(pos + 24, pos + gsize)
                pos += gsize
            else:
                rsize, flags, fid, vc_info, ver, _ = struct.unpack_from("<IIIIHH", data, pos + 4)
                if pos + 24 + rsize > end:
                    raise ValueError(f"Corrupt record {sig!r} size {rsize} in {path} at {pos}")
                sig_s = sig.decode("latin1")
                if record_types is None or sig_s in record_types:
                    body = data[pos + 24 : pos + 24 + rsize]
                    if flags & 0x00040000:
                        if len(body) < 4:
                            raise ValueError(f"Corrupt compressed record {sig_s} 0x{fid:08X}")
                        uncomp_sz = struct.unpack_from("<I", body, 0)[0]
                        body = zlib.decompress(body[4:], bufsize=uncomp_sz)
                    subs = unpack_subrecords(body)
                    edid = ""
                    for st, sd in subs:
                        if st == b"EDID":
                            edid = sd.rstrip(b"\x00").decode("utf-8", errors="replace")
                            break
                    out.setdefault(sig_s, []).append(
                        {
                            "fid": fid,
                            "flags": flags,
                            "vc_info": vc_info,
                            "version": ver,
                            "edid": edid,
                            "subs": subs,
                        }
                    )
                pos += 24 + rsize
        if pos != end:
            raise ValueError(f"Trailing bytes in {path}: {pos} != {end}")

    _walk(0, end_all)
    return out


def _parse_strings_table(blob: bytes, is_dlstrings: bool) -> dict[int, str]:
    """Decode `.strings` (null-terminated) or `.dlstrings` (`<I len` + null-terminated) table."""
    if len(blob) < 8:
        return {}
    cnt, _data_size = struct.unpack_from("<II", blob, 0)
    data_start = 8 + cnt * 8
    result: dict[int, str] = {}
    for i in range(cnt):
        sid, rel_off = struct.unpack_from("<II", blob, 8 + i * 8)
        p = data_start + rel_off
        if p >= len(blob):
            continue
        if is_dlstrings:
            if p + 4 > len(blob):
                continue
            slen = struct.unpack_from("<I", blob, p)[0]
            p += 4
            raw = blob[p : p + slen].rstrip(b"\x00")
        else:
            end = blob.find(b"\x00", p)
            raw = blob[p : end if end != -1 else p]
        try:
            result[sid] = raw.decode("utf-8")
        except UnicodeDecodeError:
            result[sid] = raw.decode("cp1251", errors="replace")
    return result


def load_skyrim_strings(
    data_dir: Path | str,
    plugin_stem: str = "Skyrim",
    language: str = "russian",
) -> tuple[dict[int, str], dict[int, str]]:
    """
    Load `(strings_map, dlstrings_map)` for `plugin_stem` (`russian`, fallback `english`)
    from loose `Data/Strings/` or `Data/Skyrim - Interface.bsa`.
    """
    dpath = Path(data_dir)
    stem_low = plugin_stem.lower()
    lang_low = language.lower()

    strings_tbl: dict[int, str] = {}
    dlstrings_tbl: dict[int, str] = {}

    # 1. Loose Data/Strings files take priority if present
    loose_dir = dpath / "Strings"
    if loose_dir.is_dir():
        for ext, is_dl in ((".strings", False), (".dlstrings", True)):
            for cand_lang in (lang_low, "english"):
                cand = loose_dir / f"{stem_low}_{cand_lang}{ext}"
                if cand.is_file():
                    tbl = _parse_strings_table(cand.read_bytes(), is_dlstrings=is_dl)
                    if is_dl and not dlstrings_tbl:
                        dlstrings_tbl = tbl
                    elif not is_dl and not strings_tbl:
                        strings_tbl = tbl

    if strings_tbl and dlstrings_tbl:
        return strings_tbl, dlstrings_tbl

    # 2. Read from Skyrim - Interface.bsa
    bsa_path = dpath / "Skyrim - Interface.bsa"
    if not bsa_path.is_file():
        return strings_tbl, dlstrings_tbl

    want_primary = {f"{stem_low}_{lang_low}.strings", f"{stem_low}_{lang_low}.dlstrings"}
    want_fallback = {f"{stem_low}_english.strings", f"{stem_low}_english.dlstrings"}
    want_all = want_primary | want_fallback

    fallback_str: dict[int, str] = {}
    fallback_dl: dict[int, str] = {}

    with open(bsa_path, "rb") as fh:
        hdr = fh.read(36)
        if len(hdr) < 36 or hdr[:4] != b"BSA\x00":
            return strings_tbl, dlstrings_tbl
        _, ver, offset, aflags, folder_cnt, _, _, tot_file_len, _ = struct.unpack("<4sIIIIIIII", hdr)
        if not (bool(aflags & 0x01) and bool(aflags & 0x02)):
            return strings_tbl, dlstrings_tbl
        default_comp = bool(aflags & 0x04)
        embedded = bool(aflags & 0x100)

        fh.seek(offset)
        folder_fmt = "<QIIQ" if ver >= 105 else "<QII"
        folder_sz = struct.calcsize(folder_fmt)
        folders = [struct.unpack(folder_fmt, fh.read(folder_sz))[1] for _ in range(folder_cnt)]
        entries: list[tuple[str, int, int]] = []
        for f_cnt in folders:
            dlen = fh.read(1)[0]
            dname = fh.read(dlen).rstrip(b"\x00").decode("latin1")
            for _ in range(f_cnt):
                _, rsize, roff = struct.unpack("<QII", fh.read(16))
                entries.append((dname, rsize, roff))
        names_raw = fh.read(tot_file_len).split(b"\x00")

        for idx, (dname, raw_size, raw_off) in enumerate(entries):
            if idx >= len(names_raw):
                break
            if "strings" not in dname.lower():
                continue
            fname = names_raw[idx].decode("latin1").lower()
            if fname not in want_all:
                continue
            fh.seek(raw_off)
            if embedded:
                skip = fh.read(1)[0]
                fh.read(skip)
                rlen = (raw_size & 0x3FFFFFFF) - skip - 1
            else:
                rlen = raw_size & 0x3FFFFFFF
            is_comp = default_comp ^ bool(raw_size & 0x40000000)
            payload = fh.read(max(0, rlen))
            if is_comp and len(payload) > 4:
                uncomp = struct.unpack_from("<I", payload, 0)[0]
                payload = zlib.decompress(payload[4:], bufsize=uncomp)
            is_dl = fname.endswith(".dlstrings")
            tbl = _parse_strings_table(payload, is_dlstrings=is_dl)
            if fname in want_primary:
                if is_dl:
                    dlstrings_tbl = tbl
                else:
                    strings_tbl = tbl
            else:
                if is_dl:
                    fallback_dl = tbl
                else:
                    fallback_str = tbl

    return strings_tbl or fallback_str, dlstrings_tbl or fallback_dl


def validate_plugin_binary(path: Path | str) -> dict[str, Any]:
    """
    Strictly validate a TES5/SSE plugin file (`TES4` header, `HEDR.numRecords`, exact EOF,
    zero duplicate FormIDs, interior `CELL` block/sub-block hierarchy, and subrecord integrity).
    """
    fpath = Path(path)
    data = fpath.read_bytes()
    n = len(data)
    if n < 24 or data[:4] != b"TES4":
        raise ValueError(f"{fpath} does not start with TES4 record")

    rsize, tes4_flags, tes4_fid, _, tes4_ver, _ = struct.unpack_from("<IIIIHH", data, 4)
    if tes4_fid != 0 or tes4_ver != 44:
        raise ValueError(f"Unexpected TES4 fid=0x{tes4_fid:08X} ver={tes4_ver}")

    tes4_subs = unpack_subrecords(data[24 : 24 + rsize])
    hedr = next((d for t, d in tes4_subs if t == b"HEDR"), b"")
    if len(hedr) != 12:
        raise ValueError("Missing/corrupt HEDR subrecord in TES4")
    hedr_ver, hedr_num_records, hedr_next_id = struct.unpack("<fII", hedr)
    masters = [d.rstrip(b"\x00").decode("latin1") for t, d in tes4_subs if t == b"MAST"]

    records_seen = 0
    grups_seen = 0
    seen_fids: dict[int, str] = {}
    records_by_type: dict[str, list[dict[str, Any]]] = {}

    def _walk(pos: int, end: int, parent_types: list[tuple[int, int]]) -> None:
        nonlocal records_seen, grups_seen
        while pos + 24 <= end:
            sig = data[pos : pos + 4]
            if sig == b"GRUP":
                gsize, label_raw, gtype = struct.unpack_from("<I4sI", data, pos + 4)
                if gsize < 24 or pos + gsize > end:
                    raise ValueError(f"Invalid GRUP size {gsize} at {pos}")
                grups_seen += 1
                lbl_int = struct.unpack("<I", label_raw)[0]
                _walk(pos + 24, pos + gsize, [*parent_types, (gtype, lbl_int)])
                pos += gsize
            else:
                rs, rflags, fid, vc_info, ver, _ = struct.unpack_from("<IIIIHH", data, pos + 4)
                if pos + 24 + rs > end:
                    raise ValueError(f"Invalid record {sig!r} size {rs} at {pos}")
                if ver != 44:
                    raise ValueError(f"Record {sig!r} 0x{fid:08X} has Form Version {ver} != 44")
                if fid in seen_fids:
                    raise ValueError(
                        f"Duplicate FormID 0x{fid:08X} ({sig!r} vs {seen_fids[fid]})"
                    )
                sig_s = sig.decode("latin1")
                seen_fids[fid] = sig_s
                records_seen += 1

                body = data[pos + 24 : pos + 24 + rs]
                if rflags & 0x00040000:
                    uncomp_sz = struct.unpack_from("<I", body, 0)[0]
                    body = zlib.decompress(body[4:], bufsize=uncomp_sz)
                subs = unpack_subrecords(body)

                if sig_s == "CELL" and parent_types and parent_types[0] == (0, 0x4C4C4543):
                    exp_blk, exp_sub = interior_cell_block_subblock(fid)
                    has_blk = any(gt == 2 and gl == exp_blk for gt, gl in parent_types)
                    has_sub = any(gt == 3 and gl == exp_sub for gt, gl in parent_types)
                    if not (has_blk and has_sub):
                        raise ValueError(
                            f"CELL 0x{fid:08X} not nested under expected Interior Block {exp_blk} / SubBlock {exp_sub}: {parent_types}"
                        )

                edid = ""
                for st, sd in subs:
                    if st == b"EDID":
                        edid = sd.rstrip(b"\x00").decode("utf-8", errors="replace")
                        break
                records_by_type.setdefault(sig_s, []).append(
                    {
                        "fid": fid,
                        "flags": rflags,
                        "vc_info": vc_info,
                        "version": ver,
                        "edid": edid,
                        "subs": subs,
                        "parent_grups": parent_types,
                    }
                )
                pos += 24 + rs
        if pos != end:
            raise ValueError(f"Record/GRUP walk stopped at {pos} != {end}")

    _walk(24 + rsize, n, [])
    if hedr_num_records != records_seen + grups_seen:
        raise ValueError(
            f"HEDR.numRecords mismatch: header={hedr_num_records}, actual={records_seen + grups_seen} (recs={records_seen}, grups={grups_seen})"
        )

    return {
        "file": str(fpath),
        "bytes": n,
        "tes4_flags": tes4_flags,
        "tes4_version": tes4_ver,
        "hedr_version": round(hedr_ver, 3),
        "hedr_num_records": hedr_num_records,
        "hedr_next_object_id": hedr_next_id,
        "masters": masters,
        "records_count": records_seen,
        "grups_count": grups_seen,
        "records_by_type": records_by_type,
    }
