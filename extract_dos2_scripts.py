#!/usr/bin/env python3
"""
Divinity: Original Sin 2 (Definitive Edition) Script & Dialogue Extractor
for English Study (Bilingual English + Korean).

Reads:
  1. A DOS2 .lsv save file (e.g., Story/Driftwood - 32h29m/Driftwood - 32h29m.lsv)
     - Recent DialogLogs (Journal -> Dialogue tab)
     - Unlocked/Completed Quest Journal entries in chronological order
     - Active playthrough flags (OsirisVariableHelper) to match actually experienced dialogs
  2. DOS2 game .pak archives (English.pak, Korean.pak, Origins.pak, Shared.pak)
     - Official English & Korean localization tables
     - Cutscene & Origin Intro subtitles
     - Interactive character dialogs & scenario scripts organized by Act / Area

Zero external dependencies (pure Python 3 standard library).
"""

import argparse
import html
import json
import os
import re
import struct
import sys
import xml.etree.ElementTree as ET
import zlib
from collections import defaultdict
from pathlib import Path


REPO_DIR = Path(__file__).resolve().parent
DEFAULT_DOS2_DATA = str(
    Path.home()
    / "Library/Application Support/Steam/steamapps/common/"
    "Divinity Original Sin 2/Divinity - Original Sin 2.app/Contents/Data"
)
DEFAULT_SAVE = str(REPO_DIR / "Story/Driftwood - 32h29m/Driftwood - 32h29m.lsv")
DEFAULT_OUT = str(REPO_DIR / "extracted")

ORIGINS_MOD = "DivinityOrigins_1301db3d-1f54-4e98-9be5-5094030916e4"


# ---------------------------------------------------------------------------
# Low-level decompression & Larian format readers (LSPK v13, LSF v3, LSB)
# ---------------------------------------------------------------------------

def lz4_block(src: bytes, out: bytearray | None = None) -> bytearray:
    if out is None:
        out = bytearray()
    i = 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1
        ll = token >> 4
        if ll == 15:
            while True:
                b = src[i]
                i += 1
                ll += b
                if b != 255:
                    break
        out.extend(src[i : i + ll])
        i += ll
        if i >= n:
            break
        off = struct.unpack_from("<H", src, i)[0]
        i += 2
        ml = (token & 0x0F) + 4
        if ml == 19:
            while True:
                b = src[i]
                i += 1
                ml += b
                if b != 255:
                    break
        s = len(out) - off
        for j in range(ml):
            out.append(out[s + j])
    return out


def lz4_frame(src: bytes) -> bytes:
    if src[:4] != b"\x04\x22\x4d\x18":
        return bytes(lz4_block(src))
    flg = src[4]
    pos = 6
    if flg & 0x08:
        pos += 8
    if flg & 0x01:
        pos += 4
    pos += 1  # header checksum
    block_checksum = bool(flg & 0x10)
    out = bytearray()
    while pos < len(src):
        bs = struct.unpack_from("<I", src, pos)[0]
        pos += 4
        if bs == 0:
            break
        uncomp = bool(bs & 0x80000000)
        bs &= 0x7FFFFFFF
        blk = src[pos : pos + bs]
        pos += bs
        if block_checksum:
            pos += 4
        if uncomp:
            out.extend(blk)
        else:
            lz4_block(blk, out)
    return bytes(out)


class PakReader:
    """Reader for Larian LSPK v13 .pak / .lsv archives."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.entries: dict[str, tuple[int, int, int, int]] = {}
        self._load_index()

    def _load_index(self):
        with open(self.path, "rb") as f:
            f.seek(-8, 2)
            header_size, magic = struct.unpack("<I4s", f.read(8))
            if magic != b"LSPK":
                raise ValueError(f"{self.path} is not an LSPK v13 archive (magic={magic!r})")
            f.seek(-header_size, 2)
            version, file_list_offset, file_list_size = struct.unpack("<III", f.read(12))
            f.seek(file_list_offset)
            num_files = struct.unpack("<I", f.read(4))[0]
            raw = bytes(lz4_block(f.read(file_list_size - 4)))
            entry_size = len(raw) // num_files
            for k in range(num_files):
                e = raw[k * entry_size : (k + 1) * entry_size]
                name = e[:256].split(b"\x00", 1)[0].decode("utf-8", "replace")
                off, size_disk, size_uncomp, part, flags, crc = struct.unpack("<IIIIII", e[256:280])
                self.entries[name] = (off, size_disk, size_uncomp, flags)

    def read(self, name: str) -> bytes:
        off, size_disk, size_uncomp, flags = self.entries[name]
        with open(self.path, "rb") as f:
            f.seek(off)
            raw = f.read(size_disk)
        comp = flags & 0x0F
        if comp == 0:
            return raw
        if comp == 1:
            return zlib.decompress(raw)
        if comp == 2:
            return bytes(lz4_block(raw))
        raise ValueError(f"Unsupported LSPK compression method {comp} in {name}")


def _decompress_lsf_section(data: bytes, comp_method: int, chunked: bool) -> bytes:
    if comp_method == 0:
        return data
    if comp_method == 1:
        return zlib.decompress(data)
    if comp_method == 2:
        if chunked:
            return lz4_frame(data)
        return bytes(lz4_block(data))
    raise ValueError(f"Unsupported LSF compression method {comp_method}")


def parse_lsf(data: bytes):
    """Parse Larian LSOF (LSF v3) binary resource into (nodes, children, node_attrs)."""
    magic, lsf_ver, eng_ver = struct.unpack_from("<4sII", data, 0)
    if magic != b"LSOF":
        raise ValueError(f"Not an LSOF file: {magic!r}")
    su, sc, nu, nc, au, ac, vu, vc = struct.unpack_from("<8I", data, 12)
    comp_flags = data[44]
    has_sibling_data = struct.unpack_from("<I", data, 48)[0]

    comp_method = comp_flags & 0x0F
    chunked = bool(comp_flags & 0x20)

    pos = 52
    if comp_method == 0:
        s_raw = data[pos : pos + su]; pos += su
        n_raw = data[pos : pos + nu]; pos += nu
        a_raw = data[pos : pos + au]; pos += au
        v_raw = data[pos : pos + vu]; pos += vu
    else:
        # Strings table is never chunked
        s_raw = _decompress_lsf_section(data[pos : pos + sc], comp_method, False); pos += sc
        n_raw = _decompress_lsf_section(data[pos : pos + nc], comp_method, chunked); pos += nc
        a_raw = _decompress_lsf_section(data[pos : pos + ac], comp_method, chunked); pos += ac
        v_raw = _decompress_lsf_section(data[pos : pos + vc], comp_method, chunked); pos += vc

    # String hash table
    num_buckets = struct.unpack_from("<I", s_raw, 0)[0]
    off = 4
    strings: list[list[str]] = []
    for _ in range(num_buckets):
        cnt = struct.unpack_from("<H", s_raw, off)[0]
        off += 2
        bucket = []
        for _ in range(cnt):
            sl = struct.unpack_from("<H", s_raw, off)[0]
            off += 2
            bucket.append(s_raw[off : off + sl].decode("utf-8", "replace"))
            off += sl
        strings.append(bucket)

    def get_str(ni: int) -> str:
        return strings[ni >> 16][ni & 0xFFFF]

    nodes: list[tuple[str, int, int]] = []  # (name, first_attr, parent)
    children: dict[int, list[int]] = defaultdict(list)
    node_attrs: dict[int, list[tuple[str, int, bytes]]] = defaultdict(list)

    if has_sibling_data == 0:
        # V2 layout: 12-byte nodes, 12-byte attributes
        num_nodes = len(n_raw) // 12
        for idx in range(num_nodes):
            ni, first_attr, parent = struct.unpack_from("<Iii", n_raw, idx * 12)
            nodes.append((get_str(ni), first_attr, parent))
            children[parent].append(idx)

        num_attrs = len(a_raw) // 12
        val_off = 0
        for aidx in range(num_attrs):
            ni, tal, node_idx = struct.unpack_from("<IIi", a_raw, aidx * 12)
            atype = tal & 0x3F
            alen = tal >> 6
            raw_val = v_raw[val_off : val_off + alen]
            val_off += alen
            node_attrs[node_idx].append((get_str(ni), atype, raw_val))
    else:
        # V3 layout: 16-byte nodes, 16-byte attributes
        num_nodes = len(n_raw) // 16
        for idx in range(num_nodes):
            ni, parent, next_sib, first_attr = struct.unpack_from("<Iiii", n_raw, idx * 16)
            nodes.append((get_str(ni), first_attr, parent))
            children[parent].append(idx)

        num_attrs = len(a_raw) // 16
        attrs_raw = []
        for aidx in range(num_attrs):
            ni, tal, next_attr, voff = struct.unpack_from("<IIiI", a_raw, aidx * 16)
            atype = tal & 0x3F
            alen = tal >> 6
            attrs_raw.append((get_str(ni), atype, next_attr, v_raw[voff : voff + alen]))

        for idx, (_, first_attr, _) in enumerate(nodes):
            cur = first_attr
            while cur != -1:
                aname, atype, next_attr, raw_val = attrs_raw[cur]
                node_attrs[idx].append((aname, atype, raw_val))
                cur = next_attr

    return nodes, children, node_attrs


def decode_lsf_attr(atype: int, b: bytes):
    if atype in (22, 23, 29, 30):  # String, Path, FixedString, LSString
        return b.rstrip(b"\x00").decode("utf-8", "replace")
    if atype == 28:  # TranslatedString
        if len(b) < 8:
            return {"value": "", "handle": ""}
        l1 = struct.unpack_from("<I", b, 0)[0]
        v = b[4 : 4 + l1].rstrip(b"\x00").decode("utf-8", "replace")
        l2 = struct.unpack_from("<I", b, 4 + l1)[0]
        h = b[8 + l1 : 8 + l1 + l2].rstrip(b"\x00").decode("utf-8", "replace")
        return {"value": v, "handle": h}
    if atype == 33:  # TranslatedFSString
        if len(b) < 8:
            return {"value": "", "handle": ""}
        l1 = struct.unpack_from("<I", b, 0)[0]
        v = b[4 : 4 + l1].rstrip(b"\x00").decode("utf-8", "replace")
        l2 = struct.unpack_from("<I", b, 4 + l1)[0]
        h = b[8 + l1 : 8 + l1 + l2].rstrip(b"\x00").decode("utf-8", "replace")
        return {"value": v, "handle": h}
    if atype == 1:
        return struct.unpack("<B", b)[0]
    if atype == 2:
        return struct.unpack("<h", b)[0]
    if atype == 3:
        return struct.unpack("<H", b)[0]
    if atype == 4:
        return struct.unpack("<i", b)[0]
    if atype == 5:
        return struct.unpack("<I", b)[0]
    if atype == 6:
        return struct.unpack("<f", b)[0]
    if atype == 7:
        return struct.unpack("<d", b)[0]
    if atype == 19:
        return bool(b[0])
    if atype == 27:
        if len(b) == 1:
            return b[0]
        if len(b) == 4:
            return struct.unpack("<i", b)[0]
        if len(b) == 8:
            return struct.unpack("<q", b)[0]
    if atype == 32:
        return struct.unpack("<q", b)[0]
    return b


def attrs_dict(node_attrs, idx: int) -> dict:
    return {k: decode_lsf_attr(t, v) for k, t, v in node_attrs.get(idx, [])}


# ---------------------------------------------------------------------------
# Text cleanup & localization helpers
# ---------------------------------------------------------------------------

TAG_RE = re.compile(r"</?(?:i|b|font|br)[^>]*>", re.IGNORECASE)


def clean_text(s: str) -> str:
    if not s:
        return ""
    s = html.unescape(s)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<i>(.*?)</i>", r"*\1*", s, flags=re.IGNORECASE | re.DOTALL)
    s = re.sub(r"<b>(.*?)</b>", r"**\1**", s, flags=re.IGNORECASE | re.DOTALL)
    s = TAG_RE.sub("", s)
    s = s.replace("\r\n", "\n").replace("\r", "\n").strip()
    return s


def load_localization(pak: PakReader, main_xml: str, female_xml: str | None = None) -> dict[str, str]:
    loc: dict[str, str] = {}
    if female_xml and female_xml in pak.entries:
        root = ET.fromstring(pak.read(female_xml))
        for elem in root.findall("content"):
            uid = elem.attrib.get("contentuid")
            if uid and elem.text:
                loc[uid] = clean_text(elem.text)
    root = ET.fromstring(pak.read(main_xml))
    for elem in root.findall("content"):
        uid = elem.attrib.get("contentuid")
        if uid and elem.text is not None:
            loc[uid] = clean_text(elem.text)
    return loc


# ---------------------------------------------------------------------------
# Speaker name resolution (SpeakerGroups.lsb + Characters/_merged.lsf)
# ---------------------------------------------------------------------------

PRETTY_GROUP_NAMES = {
    "GROUP_Players": "Player (플레이어)",
    "GROUP_Origin_Lohse": "Lohse (로세)",
    "GROUP_Origin_RedPrince": "The Red Prince (붉은 왕자)",
    "GROUP_Origin_Ifan": "Ifan ben-Mezd (이판)",
    "GROUP_Origin_Sebille": "Sebille (세빌)",
    "GROUP_Origin_Fane": "Fane (페인)",
    "GROUP_Origin_Beast": "Beast (비스트)",
    "GROUP_Narrator": "Narrator (내레이터)",
    "GROUP_Corpses": "Corpse (시체)",
    "GROUP_Spirit": "Spirit (영혼)",
}


def extract_speaker_groups_lsb(raw: bytes) -> dict[str, str]:
    """Extract UUID -> Name mappings from Larian SpeakerGroups.lsb."""
    mapping: dict[str, str] = {}
    # Pattern inside LSB: Name string followed closely by UUID string (or vice versa)
    # Specifically, let's scan null-terminated printable strings and pair UUIDs with preceding GROUP_/Name strings
    uuid_pat = re.compile(rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
    for m in uuid_pat.finditer(raw):
        uid = m.group(0).decode("ascii")
        # Look backward up to 80 bytes for a length-prefixed string (Name)
        window = raw[max(0, m.start() - 100) : m.start()]
        # Find null-terminated ASCII tokens
        tokens = re.findall(rb"[A-Za-z][A-Za-z0-9_ \-']{2,60}\x00", window)
        if tokens:
            name = tokens[-1][:-1].decode("utf-8", "replace").strip()
            if name in PRETTY_GROUP_NAMES:
                mapping[uid] = PRETTY_GROUP_NAMES[name]
            elif name.startswith("GROUP_"):
                mapping[uid] = name.replace("GROUP_", "").replace("_", " ")
            else:
                mapping[uid] = name
    return mapping


def load_character_names(
    origins_pak: PakReader,
    shared_pak: PakReader,
    en_loc: dict[str, str],
    ko_loc: dict[str, str],
) -> dict[str, str]:
    """Build UUID -> 'English Name (한국어 이름)' lookup from SpeakerGroups & Character _merged.lsf."""
    speakers: dict[str, str] = {}

    for pak, fn in [
        (shared_pak, "Public/Shared/Voice/SpeakerGroups.lsb"),
        (origins_pak, f"Public/{ORIGINS_MOD}/Voice/SpeakerGroups.lsb"),
    ]:
        if fn in pak.entries:
            speakers.update(extract_speaker_groups_lsb(pak.read(fn)))

    # Parse all Character _merged.lsf in Origins.pak
    char_files = [
        k for k in origins_pak.entries
        if k.endswith("/Characters/_merged.lsf") and k.startswith(f"Mods/{ORIGINS_MOD}/")
    ]
    for cf in char_files:
        try:
            nodes, children, node_attrs = parse_lsf(origins_pak.read(cf))
        except Exception:
            continue
        for idx, (nname, _, _) in enumerate(nodes):
            if nname != "GameObjects":
                continue
            ad = attrs_dict(node_attrs, idx)
            map_key = ad.get("MapKey")
            if not isinstance(map_key, str) or len(map_key) < 30:
                continue
            disp = ad.get("DisplayName")
            en_name = ""
            ko_name = ""
            if isinstance(disp, dict):
                h = disp.get("handle", "")
                en_name = en_loc.get(h, "") or clean_text(disp.get("value", ""))
                ko_name = ko_loc.get(h, "")
            internal_name = ad.get("Name", "")
            if not en_name and isinstance(internal_name, str):
                # Clean up technical prefix like S_FTJ_...
                en_name = re.sub(r"^(?:S_|TUT_|FTJ_|LV_|RC_|DW_|DF_|GY_|ARX_|CoS_)+", "", internal_name).replace("_", " ").strip()
            if en_name:
                label = f"{en_name} ({ko_name})" if ko_name and ko_name != en_name else en_name
                speakers[map_key] = label
                # Also map SpeakerGroup / TemplateName if useful
                sg = ad.get("SpeakerGroup")
                if isinstance(sg, str) and sg and sg not in speakers:
                    speakers[sg] = label

    # Well-known Origin UUIDs
    known_origins = {
        "bb932b13-8ebf-4ab4-aac0-83e6924e4295": "Lohse (로세)",
        "a26a1efb-cdc8-4cf3-a7b2-b2f9544add6f": "The Red Prince (붉은 왕자)",
        "ad9a3327-4456-42a7-9bf4-7ad60cc9e54f": "Ifan ben-Mezd (이판)",
        "c8d55eaf-e4eb-466a-8f0d-6a9447b5b24c": "Sebille (세빌)",
        "02a77f1f-872b-49ca-91ab-32098c443beb": "Fane (페인)",
        "f25ca124-a4d2-427b-af62-df66df41a978": "Beast (비스트)",
    }
    speakers.update(known_origins)
    return speakers


# ---------------------------------------------------------------------------
# Save file (.lsv) extraction: DialogLogs, Quests, Playthrough Flags
# ---------------------------------------------------------------------------

def parse_save_file(save_path: Path, en_loc: dict[str, str], ko_loc: dict[str, str]):
    pak = PakReader(save_path)
    nodes, children, node_attrs = parse_lsf(pak.read("globals.lsf"))

    top = {nodes[idx][0]: idx for idx in children[-1]}
    journal_idx = top["Journal"]
    j_attrs = attrs_dict(node_attrs, journal_idx)
    current_game_time = j_attrs.get("CurrentGameTime", 0)

    # 1. Recent DialogLogs
    dialog_logs = []
    for child_idx in children[journal_idx]:
        if nodes[child_idx][0] == "DialogLogs":
            for dl_idx in children[child_idx]:
                if nodes[dl_idx][0] != "DialogLog":
                    continue
                dl_a = attrs_dict(node_attrs, dl_idx)
                lvl = dl_a.get("DLOG_LevelName", {})
                lvl_en = en_loc.get(lvl.get("handle", ""), lvl.get("value", "")) if isinstance(lvl, dict) else str(lvl)
                lvl_ko = ko_loc.get(lvl.get("handle", ""), "") if isinstance(lvl, dict) else ""

                sp = dl_a.get("DLOG_SpeakerName", {})
                sp_en = en_loc.get(sp.get("handle", ""), sp.get("value", "")) if isinstance(sp, dict) else str(sp)
                sp_ko = ko_loc.get(sp.get("handle", ""), "") if isinstance(sp, dict) else ""

                lines = []
                for sub_idx in children[dl_idx]:
                    if nodes[sub_idx][0] == "DialogLogLines":
                        for line_idx in children[sub_idx]:
                            la = attrs_dict(node_attrs, line_idx)
                            lsp = la.get("DLogLine_SpeakerName", {})
                            lsp_en = en_loc.get(lsp.get("handle", ""), lsp.get("value", "")) if isinstance(lsp, dict) else str(lsp)
                            lsp_ko = ko_loc.get(lsp.get("handle", ""), "") if isinstance(lsp, dict) else ""
                            txt = la.get("DLogLine_Text", {})
                            h = txt.get("handle", "") if isinstance(txt, dict) else ""
                            txt_en = clean_text(en_loc.get(h, "") or (txt.get("value", "") if isinstance(txt, dict) else str(txt)))
                            txt_ko = clean_text(ko_loc.get(h, ""))
                            char_type = la.get("DLogLine_CharacterType", 0)
                            lines.append({
                                "speaker_en": clean_text(lsp_en),
                                "speaker_ko": clean_text(lsp_ko),
                                "is_player": char_type == 1,
                                "handle": h,
                                "en": txt_en,
                                "ko": txt_ko,
                            })
                dialog_logs.append({
                    "dialog_id": dl_a.get("DLOG_DialogID", 0),
                    "timestamp": dl_a.get("DLOG_Timestamp", 0),
                    "level_en": lvl_en,
                    "level_ko": lvl_ko,
                    "speaker_en": clean_text(sp_en),
                    "speaker_ko": clean_text(sp_ko),
                    "lines": lines,
                })
    dialog_logs.sort(key=lambda x: x["timestamp"])

    # 2. Quest categories & Unlocked quests (merged across all party members)
    quest_cat_overrides: dict[str, str] = {}
    quests_merged: dict[str, dict] = {}
    for child_idx in children[journal_idx]:
        cname = nodes[child_idx][0]
        if cname == "QuestCategories":
            for qc_idx in children[child_idx]:
                qa = attrs_dict(node_attrs, qc_idx)
                if "QuestID" in qa and "CategoryID" in qa:
                    quest_cat_overrides[qa["QuestID"]] = qa["CategoryID"]
        elif cname == "Quests":
            for char_q_idx in children[child_idx]:
                for aq_idx in children[char_q_idx]:
                    if nodes[aq_idx][0] != "AcceptedQuest":
                        continue
                    aq_a = attrs_dict(node_attrs, aq_idx)
                    qid = aq_a.get("MapKey", "")
                    if not qid:
                        continue
                    for mv_idx in children[aq_idx]:
                        for q_idx in children[mv_idx]:
                            if nodes[q_idx][0] != "Quest":
                                continue
                            qa = attrs_dict(node_attrs, q_idx)
                            entry = quests_merged.setdefault(qid, {
                                "quest_id": qid,
                                "closed": False,
                                "archived": False,
                                "states": {},  # status -> min_timestamp
                            })
                            entry["closed"] = entry["closed"] or bool(qa.get("QuestClosed", False))
                            entry["archived"] = entry["archived"] or bool(qa.get("Archived", False))
                            for st_idx in children[q_idx]:
                                if nodes[st_idx][0] == "ActivatedState":
                                    sa = attrs_dict(node_attrs, st_idx)
                                    st_name = sa.get("Status", "")
                                    ts = sa.get("TimeStamp", 0)
                                    if st_name:
                                        if st_name not in entry["states"] or ts < entry["states"][st_name]:
                                            entry["states"][st_name] = ts

    # 3. Playthrough flags from OsirisVariableHelper -> IdentifierTable
    active_flags: set[str] = set()
    ovh_idx = top.get("OsirisVariableHelper")
    if ovh_idx is not None:
        for c in children[ovh_idx]:
            if nodes[c][0] == "IdentifierTable":
                ca = attrs_dict(node_attrs, c)
                mk = ca.get("MapKey", "")
                if isinstance(mk, str) and mk and "." not in mk:
                    active_flags.add(mk)

    # 4. Visited levels from .lsv levelcache
    visited_levels = sorted(
        k.replace("levelcache/", "").replace(".lsf", "")
        for k in pak.entries
        if k.startswith("levelcache/") and k.endswith(".lsf")
    )

    return {
        "current_game_time": current_game_time,
        "visited_levels": visited_levels,
        "dialog_logs": dialog_logs,
        "quests": quests_merged,
        "quest_cat_overrides": quest_cat_overrides,
        "active_flags": active_flags,
    }


# ---------------------------------------------------------------------------
# Quest prototypes & Cutscene subtitles
# ---------------------------------------------------------------------------

def load_quest_prototypes(origins_pak: PakReader, en_loc: dict[str, str], ko_loc: dict[str, str]):
    # Categories
    cat_path = f"Mods/{ORIGINS_MOD}/Story/Journal/questcategory_prototypes.lsx"
    cat_root = ET.fromstring(origins_pak.read(cat_path))
    categories: dict[str, dict] = {}
    for cnode in cat_root.findall('.//node[@id="QuestCategory"]'):
        a = {x.attrib["id"]: (x.attrib.get("value", ""), x.attrib.get("handle", "")) for x in cnode.findall("attribute")}
        cid = a.get("CategoryID", ("", ""))[0]
        desc_v, desc_h = a.get("Description", ("", ""))
        prio = int(a.get("SortingPriority", ("0", ""))[0] or 0)
        categories[cid] = {
            "id": cid,
            "en": en_loc.get(desc_h, clean_text(desc_v)) or cid,
            "ko": ko_loc.get(desc_h, ""),
            "priority": prio,
        }

    # Quests
    qp_path = f"Mods/{ORIGINS_MOD}/Story/Journal/quest_prototypes.lsx"
    qp_root = ET.fromstring(origins_pak.read(qp_path))
    quests: dict[str, dict] = {}
    for qnode in qp_root.findall('.//node[@id="Quest"]'):
        a = {x.attrib["id"]: (x.attrib.get("value", ""), x.attrib.get("handle", "")) for x in qnode.findall("attribute")}
        qid = a.get("QuestID", ("", ""))[0]
        title_v, title_h = a.get("QuestTitle", ("", ""))
        cat_id = a.get("CategoryID", ("", ""))[0]
        states: dict[str, dict] = {}
        for st in qnode.findall('./children/node[@id="QuestState"]'):
            sa = {x.attrib["id"]: (x.attrib.get("value", ""), x.attrib.get("handle", "")) for x in st.findall("attribute")}
            st_name = sa.get("Status", ("", ""))[0]
            dv, dh = sa.get("Description", ("", ""))
            states[st_name] = {
                "status": st_name,
                "handle": dh,
                "en": en_loc.get(dh, clean_text(dv)),
                "ko": ko_loc.get(dh, ""),
            }
        quests[qid] = {
            "quest_id": qid,
            "category_id": cat_id,
            "title_en": en_loc.get(title_h, clean_text(title_v)) or qid,
            "title_ko": ko_loc.get(title_h, ""),
            "states": states,
        }
    return categories, quests


def extract_cutscenes(eng_pak: PakReader, en_loc: dict[str, str], ko_loc: dict[str, str]):
    """Extract cutscene & intro subtitles from English.pak, splitting Act 1-2 vs Act 3-4 spoilers."""
    up_to_act2_names = [
        ("CS_Intro.lsx", "Opening Intro (오프닝 인트로)"),
        ("Origin_Intro_Lohse.lsx", "Origin Intro: Lohse (오리진 인트로: 로세)"),
        ("Origin_Intro_RedPrince.lsx", "Origin Intro: The Red Prince (오리진 인트로: 붉은 왕자)"),
        ("Origin_Intro_Ifan.lsx", "Origin Intro: Ifan ben-Mezd (오리진 인트로: 이판)"),
        ("Origin_Intro_Sebille.lsx", "Origin Intro: Sebille (오리진 인트로: 세빌)"),
        ("Origin_Intro_Fane.lsx", "Origin Intro: Fane (오리진 인트로: 페인)"),
        ("Origin_Intro_Beast.lsx", "Origin Intro: Beast (오리진 인트로: 비스트)"),
        ("Windego_Cutscene_Line_19.lsx", "Prologue: Windego Cutscene (프롤로그: 웬데고 컷신)"),
        ("CS_Drowning.lsx", "Prologue: Drowning / Shipwreck (프롤로그: 난파)"),
        ("CS_FJtoLVmov.lsx", "Act 1 → Act 2: Fort Joy to Lady Vengeance (포트 조이 → 레이디 벤전스)"),
        ("CS_LV-Battle_to_HOE.lsx", "Lady Vengeance Battle → Hall of Echoes (레이디 벤전스 전투 → 메아리의 전당)"),
        ("CS_TeleportFlash.lsx", "Lady Vengeance Teleport (레이디 벤전스 이동)"),
        ("CS_LVtoRC_Dallis.lsx", "Act 2 Intro: Arrival at Reaper's Coast / Dallis (리퍼스 코스트 도착 / 댈리스)"),
        ("CS_BackToRC.lsx", "Act 2: Back to Reaper's Coast (리퍼스 코스트 귀환)"),
    ]

    def parse_sub(path: str):
        root = ET.fromstring(eng_pak.read(path))
        items = []
        for sub in root.findall('.//node[@id="Subtitle"]'):
            num = 0
            for attr in sub.findall("attribute"):
                if attr.attrib.get("id") == "Number":
                    num = int(attr.attrib.get("value", "0") or 0)
            for tnode in sub.findall('.//node[@id="Text"]/attribute[@id="Text"]'):
                val = clean_text(tnode.attrib.get("value", ""))
                h = tnode.attrib.get("handle", "")
                en = en_loc.get(h, val) or val
                ko = ko_loc.get(h, "")
                if en:
                    items.append((num, h, en, ko))
        items.sort(key=lambda x: x[0])
        return items

    results = []
    for fname, title in up_to_act2_names:
        full = f"Localization/English/Subtitles/{fname}"
        if full in eng_pak.entries:
            lines = parse_sub(full)
            if lines:
                results.append({"file": fname, "title": title, "lines": lines})
    return results


# ---------------------------------------------------------------------------
# Dialog (.lsj) parser & readable script renderer
# ---------------------------------------------------------------------------

def parse_dialog_lsj(
    raw_bytes: bytes,
    rel_path: str,
    speakers_map: dict[str, str],
    en_loc: dict[str, str],
    ko_loc: dict[str, str],
    active_flags: set[str],
):
    data = json.loads(raw_bytes)
    dlg = data["save"]["regions"]["dialog"]
    automated = bool(dlg.get("automated", {}).get("value", 0))

    # Build speaker index -> readable name
    sp_idx_map: dict[int, str] = {}
    for sp_list in dlg.get("speakerlist", []):
        for sp in sp_list.get("speaker", []):
            idx = int(sp["index"]["value"])
            uuids = [u.strip() for u in sp.get("list", {}).get("value", "").split(";") if u.strip()]
            names = []
            for u in uuids:
                if u in speakers_map:
                    names.append(speakers_map[u])
            # Deduplicate preserving order
            seen = set()
            uniq = []
            for nm in names:
                if nm not in seen:
                    seen.add(nm)
                    uniq.append(nm)
            if uniq:
                sp_idx_map[idx] = " / ".join(uniq[:2])
            else:
                sp_idx_map[idx] = f"Speaker {idx}"

    # Fallback speaker name from filename for Speaker 0 if unresolved
    stem = Path(rel_path).stem
    nice_stem = re.sub(
        r"^(?:TUT|FTJ|LV|RC|DW|DF|GY|OF|WH|WC|FM|ML|DN|BF|BI|SW|GLO|GEN|COM|ORI|AD)_+",
        "",
        stem,
    )
    nice_stem = re.sub(r"^(?:AD|DW|DF|GY|OF|WH|WC|SW|COM|PDD)_+", "", nice_stem).replace("_", " ").strip()

    nodes_container = dlg.get("nodes", [{}])[0]
    root_uuids = [r["RootNodes"]["value"] for r in nodes_container.get("RootNodes", []) if "RootNodes" in r]
    raw_nodes = nodes_container.get("node", [])

    node_by_uuid: dict[str, dict] = {}
    matched_flags: set[str] = set()
    all_set_flags: set[str] = set()

    for n in raw_nodes:
        u = n.get("UUID", {}).get("value")
        if u:
            node_by_uuid[u] = n
        for sf in n.get("setflags", []):
            for fg in sf.get("flaggroup", []):
                for fl in fg.get("flag", []):
                    fname = fl.get("name", {}).get("value", "")
                    if fname:
                        all_set_flags.add(fname)
                        if fname in active_flags:
                            matched_flags.add(fname)

    # Extract lines by traversing from RootNodes in natural conversation order
    entries = []
    visited: set[str] = set()

    def extract_node_texts(n: dict) -> list[tuple[str, str, str]]:
        out = []
        for tt_wrap in n.get("TaggedTexts", []):
            for tt in tt_wrap.get("TaggedText", []):
                for tag_wrap in tt.get("TagTexts", []):
                    for tag in tag_wrap.get("TagText", []):
                        tinfo = tag.get("TagText", {})
                        h = tinfo.get("handle", "")
                        val = clean_text(tinfo.get("value", ""))
                        en = en_loc.get(h, "") or val
                        ko = ko_loc.get(h, "")
                        if en:
                            out.append((h, en, ko))
        return out

    def get_children_uuids(n: dict) -> list[str]:
        res = []
        for ch_wrap in n.get("children", []):
            for ch in ch_wrap.get("child", []):
                u = ch.get("UUID", {}).get("value")
                if u:
                    res.append(u)
        return res

    def resolve_speaker(n: dict) -> tuple[str, bool]:
        ctor = n.get("constructor", {}).get("value", "")
        is_choice = ctor == "TagQuestion"
        sp_val = n.get("speaker", {}).get("value", -1)
        if sp_val == -666 or sp_val == -1:
            return ("Narrator (내레이터)", False)
        sp_name = sp_idx_map.get(sp_val, f"Speaker {sp_val}")
        if is_choice:
            return ("Player (선택지)", True)
        if sp_name == "Speaker 0" and nice_stem:
            return (nice_stem, False)
        return (sp_name, False)

    def walk(uuid: str, depth: int):
        if uuid in visited or uuid not in node_by_uuid:
            return
        visited.add(uuid)
        n = node_by_uuid[uuid]
        ctor = n.get("constructor", {}).get("value", "")

        # Handle Jump / Alias nodes
        jump_target = n.get("jumptarget", {}).get("value")
        source_node = n.get("SourceNode", {}).get("value")

        texts = extract_node_texts(n)
        sp_name, is_choice = resolve_speaker(n)

        # Check if this specific node sets a flag present in save
        node_hit_flags = []
        for sf in n.get("setflags", []):
            for fg in sf.get("flaggroup", []):
                for fl in fg.get("flag", []):
                    fname = fl.get("name", {}).get("value", "")
                    if fname and fname in active_flags:
                        node_hit_flags.append(fname)

        if texts:
            # Keep unique text variants (sometimes multiple tag variants exist)
            seen_en = set()
            for h, en, ko in texts:
                if en in seen_en:
                    continue
                seen_en.add(en)
                entries.append({
                    "depth": min(depth, 4),
                    "speaker": sp_name,
                    "is_choice": is_choice,
                    "constructor": ctor,
                    "handle": h,
                    "en": en,
                    "ko": ko,
                    "hit_flags": node_hit_flags,
                })

        ch_uuids = get_children_uuids(n)
        if jump_target and jump_target not in visited:
            ch_uuids.append(jump_target)
        if source_node and source_node not in visited and not texts:
            ch_uuids.append(source_node)

        next_depth = depth + 1 if (is_choice or len(ch_uuids) > 1) else depth
        for cu in ch_uuids:
            walk(cu, next_depth)

    for ru in root_uuids:
        walk(ru, 0)

    # Also capture any unvisited nodes with texts (just in case of disconnected subtrees)
    for n in raw_nodes:
        u = n.get("UUID", {}).get("value")
        if u and u not in visited:
            walk(u, 0)

    return {
        "file": rel_path,
        "stem": stem,
        "title": nice_stem or stem,
        "automated": automated or ("_AD_" in stem),
        "speakers": list(sp_idx_map.values()),
        "matched_flags": sorted(matched_flags),
        "entries": entries,
    }


def format_dialog_md(dlg: dict, include_flag_badge: bool = True) -> str:
    lines = []
    badge = ""
    if include_flag_badge and dlg["matched_flags"]:
        badge = f" `[플레이 기록 확인됨: {len(dlg['matched_flags'])}개 플래그]`"
    lines.append(f"### {dlg['title']} (`{dlg['stem']}`){badge}")
    if dlg["matched_flags"] and include_flag_badge:
        shown = ", ".join(dlg["matched_flags"][:6])
        if len(dlg["matched_flags"]) > 6:
            shown += f" 외 {len(dlg['matched_flags']) - 6}건"
        lines.append(f"- **세이브 매칭 플래그**: `{shown}`")
    lines.append("")

    for e in dlg["entries"]:
        indent = "  " * min(e["depth"], 3)
        en = e["en"].replace("\n", " ")
        ko = e["ko"].replace("\n", " ") if e["ko"] else ""
        hit = " ★" if (include_flag_badge and e["hit_flags"]) else ""
        if e["is_choice"]:
            lines.append(f"{indent}- **[선택지]** {en}{hit}")
            if ko:
                lines.append(f"{indent}  > {ko}")
        else:
            lines.append(f"{indent}- **{e['speaker']}**: {en}{hit}")
            if ko:
                lines.append(f"{indent}  > {ko}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------

AREA_GROUPS_UP_TO_ACT2 = [
    ("01_Tutorial", "Act 0: 프롤로그 — 메리웨더 호 (The Merryweather)", ["Tutorial"]),
    ("02_FortJoy", "Act 1: 포트 조이 & 공허의 습지 (Fort Joy & Hollow Marshes)", ["FortJoy"]),
    ("03_LadyVengeance", "Act 1→2: 레이디 벤전스 (Lady Vengeance)", ["LadyVengeance_Hub", "RC_LadyVengeance"]),
    ("04_Companions_and_General", "동료 대화 및 공통 대사 (Companions, Sir Lora, General)", ["Companions", "DLC_SquirrelWizard", "GEN_Comments", "Crimes"]),
    ("05_Act2_Driftwood_Town", "Act 2: 드리프트우드 마을 (Driftwood)", ["RC_Driftwood"]),
    ("06_Act2_Driftwood_Fields", "Act 2: 드리프트우드 들판 (Driftwood Fields)", ["RC_DriftwoodFields"]),
    ("07_Act2_Wrecker_Hills_and_Cave", "Act 2: 난파선 언덕 & 동굴 (Wrecker Hills & Cave)", ["RC_WreckerHills", "RC_WreckersCave"]),
    ("08_Act2_Stonegarden_Graveyard", "Act 2: 스톤가든 묘지 (Stonegarden Graveyard)", ["RC_Graveyard"]),
    ("09_Act2_Farmlands_and_Mill", "Act 2: 농장 & 제재소 (Farmlands & Sawmill)", ["RC_Farmlands", "RC_Mill"]),
    ("10_Act2_Blackpits_Oilfield", "Act 2: 블랙핏 유전 (Blackpits / Oilfield)", ["RC_OilField"]),
    ("11_Act2_Dunes_and_Bloodmoon", "Act 2: 사구 & 블러드문 섬 (Dunes, Blood Forest, Bloodmoon Island)", ["RC_Dunes", "RC_BloodForest", "RC_BloodIsland"]),
]

SPOILER_AREAS = [
    ("Act3_Nameless_Isle", "Act 3: 이름 없는 섬 (Nameless Isle / CoS)", ["CoS"]),
    ("Act4_Arx_Outskirts", "Act 4: 아크스 외곽 (Arx Outskirts)", ["ARX_Outskirts"]),
    ("Act4_Arx_City", "Act 4: 아크스 시내 (Arx City)", ["RC_Arx"]),
    ("Act4_EndGame", "Act 4: 엔드게임 (EndGame)", ["ARX_EndGame"]),
]


def fmt_gametime(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}h {m:02d}m {s:02d}s"


def main():
    parser = argparse.ArgumentParser(description="Extract DOS2 English+Korean scripts for English study.")
    parser.add_argument("--save", default=DEFAULT_SAVE, help="Path to DOS2 .lsv save file")
    parser.add_argument("--data", default=DEFAULT_DOS2_DATA, help="Path to DOS2 Contents/Data directory")
    parser.add_argument("--out", default=DEFAULT_OUT, help="Output directory")
    parser.add_argument("--include-spoilers", action="store_true", help="Also extract Act 3/4 (Nameless Isle, Arx)")
    args = parser.parse_args()

    data_dir = Path(args.data)
    save_path = Path(args.save)
    out_dir = Path(args.out)

    print("[1/6] Loading localization tables (English + Korean)...")
    eng_pak = PakReader(data_dir / "Localization" / "English.pak")
    kor_pak = PakReader(data_dir / "Localization" / "Korean" / "Korean.pak")
    origins_pak = PakReader(data_dir / "Origins.pak")
    shared_pak = PakReader(data_dir / "Shared.pak")

    en_loc = load_localization(eng_pak, "Localization/English/english.xml", "Localization/English/Gender/Female/english.xml")
    ko_loc = load_localization(kor_pak, "Localization/Korean/korean.xml", "Localization/Korean/Gender/Female/korean.xml")
    print(f"      Loaded {len(en_loc):,} English & {len(ko_loc):,} Korean strings.")

    print("[2/6] Loading speaker & character names...")
    speakers_map = load_character_names(origins_pak, shared_pak, en_loc, ko_loc)
    print(f"      Resolved {len(speakers_map):,} character/speaker UUIDs.")

    print(f"[3/6] Parsing save file: {save_path.name} ...")
    save_info = parse_save_file(save_path, en_loc, ko_loc)
    print(
        f"      Playtime={fmt_gametime(save_info['current_game_time'])}, "
        f"DialogLogs={len(save_info['dialog_logs'])}, "
        f"Quests={len(save_info['quests'])}, "
        f"ActiveFlags={len(save_info['active_flags'])}"
    )

    # Create output directories
    dir_save = out_dir / "01_My_Save_Progress"
    dir_cutscenes = out_dir / "02_Cutscenes_and_Scenario"
    dir_areas = out_dir / "03_Area_Dialogs_Up_To_Driftwood"
    dir_json = out_dir / "json"
    for d in (dir_save, dir_cutscenes, dir_areas, dir_json):
        d.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Output 1A: Recent DialogLogs from save file
    # ------------------------------------------------------------------
    md_logs = [
        f"# 최근 대화 내역 (Save: `{save_path.name}`)",
        "",
        f"- **플레이 타임**: {fmt_gametime(save_info['current_game_time'])}",
        f"- **기록된 최근 대화 수**: {len(save_info['dialog_logs'])}건 *(DOS2 게임 엔진은 저널에 최근 25개 대화를 보관합니다)*",
        "",
        "---",
        "",
    ]
    total_recent_lines = 0
    for idx, dl in enumerate(save_info["dialog_logs"], 1):
        lvl = f"{dl['level_en']} ({dl['level_ko']})" if dl["level_ko"] else dl["level_en"]
        sp = f"{dl['speaker_en']} ({dl['speaker_ko']})" if dl["speaker_ko"] and dl["speaker_ko"] != dl["speaker_en"] else dl["speaker_en"]
        md_logs.append(f"## {idx:02d}. {sp} — {lvl} `[{fmt_gametime(dl['timestamp'])}]`")
        md_logs.append("")
        for ln in dl["lines"]:
            total_recent_lines += 1
            lsp = f"{ln['speaker_en']} ({ln['speaker_ko']})" if ln["speaker_ko"] and ln["speaker_ko"] != ln["speaker_en"] else ln["speaker_en"]
            tag = " *(Player)*" if ln["is_player"] else ""
            md_logs.append(f"- **{lsp}**{tag}: {ln['en'].replace(chr(10), ' ')}")
            if ln["ko"]:
                md_logs.append(f"  > {ln['ko'].replace(chr(10), ' ')}")
        md_logs.append("")

    (dir_save / "01_recent_dialog_logs.md").write_text("\n".join(md_logs), encoding="utf-8")
    (dir_json / "recent_dialog_logs.json").write_text(
        json.dumps(save_info["dialog_logs"], ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ------------------------------------------------------------------
    # Output 1B: Unlocked/Completed Quest Journal from save file
    # ------------------------------------------------------------------
    print("[4/6] Matching save quest journal against quest_prototypes.lsx...")
    categories, quest_protos = load_quest_prototypes(origins_pak, en_loc, ko_loc)

    grouped_quests: dict[str, list[dict]] = defaultdict(list)
    export_quests = []
    total_quest_entries = 0

    for qid, qdata in save_info["quests"].items():
        proto = quest_protos.get(qid)
        if not proto:
            continue
        cat_id = save_info["quest_cat_overrides"].get(qid, proto["category_id"])
        cat_info = categories.get(cat_id, {"en": cat_id, "ko": "", "priority": 0})

        ordered_states = sorted(qdata["states"].items(), key=lambda kv: kv[1])
        resolved_states = []
        for st_name, ts in ordered_states:
            sp = proto["states"].get(st_name)
            if sp and sp["en"]:
                resolved_states.append({
                    "status": st_name,
                    "timestamp": ts,
                    "en": sp["en"],
                    "ko": sp["ko"],
                })
                total_quest_entries += 1
        if not resolved_states:
            continue
        first_ts = resolved_states[0]["timestamp"]
        item = {
            "quest_id": qid,
            "category_id": cat_id,
            "category_en": cat_info["en"],
            "category_ko": cat_info["ko"],
            "category_priority": cat_info["priority"],
            "title_en": proto["title_en"],
            "title_ko": proto["title_ko"],
            "closed": qdata["closed"],
            "first_timestamp": first_ts,
            "entries": resolved_states,
        }
        grouped_quests[cat_id].append(item)
        export_quests.append(item)

    export_quests.sort(key=lambda x: x["first_timestamp"])

    md_quests = [
        f"# 내 퀘스트 저널 기록 (Save: `{save_path.name}`)",
        "",
        f"- **플레이 타임**: {fmt_gametime(save_info['current_game_time'])}",
        f"- **진행/완료한 퀘스트 수**: {len(export_quests)}개 (총 {total_quest_entries}개 저널 업데이트 문단)",
        "- **정렬 기준**: 퀘스트 첫 시작 시각(시간순) — 프롤로그 → 포트 조이 → 레이디 벤전스 → 드리프트우드",
        "",
        "---",
        "",
    ]
    for q in export_quests:
        status_badge = "✅ 완료 (Closed)" if q["closed"] else "🔵 진행 중 (Active)"
        cat_lbl = f"{q['category_en']} / {q['category_ko']}" if q["category_ko"] else q["category_en"]
        title_lbl = f"{q['title_en']} ({q['title_ko']})" if q["title_ko"] and q["title_ko"] != q["title_en"] else q["title_en"]
        md_quests.append(f"## {title_lbl}")
        md_quests.append(f"- **상태**: {status_badge} | **분류**: {cat_lbl} | **ID**: `{q['quest_id']}`")
        md_quests.append("")
        for st in q["entries"]:
            md_quests.append(f"- `[{fmt_gametime(st['timestamp'])}]` {st['en'].replace(chr(10), ' ')}")
            if st["ko"]:
                md_quests.append(f"  > {st['ko'].replace(chr(10), ' ')}")
        md_quests.append("")

    (dir_save / "02_my_quest_journal.md").write_text("\n".join(md_quests), encoding="utf-8")
    (dir_json / "my_quest_journal.json").write_text(
        json.dumps(export_quests, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ------------------------------------------------------------------
    # Output 2: Cutscenes & Scenario Subtitles (up to Act 2)
    # ------------------------------------------------------------------
    print("[5/6] Extracting cutscene & origin intro subtitles...")
    cutscenes = extract_cutscenes(eng_pak, en_loc, ko_loc)
    md_cs = [
        "# 시나리오 컷신 & 오리진 인트로 자막 대본 (프롤로그 ~ Act 2)",
        "",
        "- 스포일러 방지를 위해 **Act 3 / Act 4 / 엔딩 자막은 제외**되었습니다.",
        "",
        "---",
        "",
    ]
    cs_line_count = 0
    for cs in cutscenes:
        md_cs.append(f"## {cs['title']}")
        md_cs.append("")
        for num, h, en, ko in cs["lines"]:
            cs_line_count += 1
            md_cs.append(f"{num}. {en.replace(chr(10), ' ')}")
            if ko:
                md_cs.append(f"   > {ko.replace(chr(10), ' ')}")
        md_cs.append("")
    (dir_cutscenes / "cutscenes_up_to_act2.md").write_text("\n".join(md_cs), encoding="utf-8")

    # ------------------------------------------------------------------
    # Output 3 & 1C: All Area Dialogs up to Driftwood + Playthrough-Matched Dialogs
    # ------------------------------------------------------------------
    print("[6/6] Parsing Origins.pak character dialogs & matching playthrough flags...")
    dlg_prefix = f"Mods/{ORIGINS_MOD}/Story/Dialogs/"
    active_flags = save_info["active_flags"]

    area_stats = []
    triggered_by_area: list[tuple[str, list[dict]]] = []
    total_triggered_dialogs = 0
    total_triggered_lines = 0

    groups_to_process = list(AREA_GROUPS_UP_TO_ACT2)
    if args.include_spoilers:
        spoiler_dir = out_dir / "04_Spoilers_Act3_Act4"
        spoiler_dir.mkdir(parents=True, exist_ok=True)
        groups_to_process.extend(SPOILER_AREAS)

    for folder_id, area_title, subdirs in groups_to_process:
        is_spoiler = folder_id.startswith("Act3_") or folder_id.startswith("Act4_")
        target_base = (out_dir / "04_Spoilers_Act3_Act4") if is_spoiler else dir_areas

        matching_files = sorted(
            k for k in origins_pak.entries
            if k.startswith(dlg_prefix)
            and k.endswith(".lsj")
            and k[len(dlg_prefix):].split("/")[0] in subdirs
        )

        main_dialogs = []
        ambient_dialogs = []
        hit_dialogs = []

        for fpath in matching_files:
            try:
                parsed = parse_dialog_lsj(
                    origins_pak.read(fpath), fpath, speakers_map, en_loc, ko_loc, active_flags
                )
            except Exception as ex:
                print(f"      [WARN] Skipped {fpath}: {ex}")
                continue
            if not parsed["entries"]:
                continue
            if parsed["matched_flags"] and not is_spoiler:
                hit_dialogs.append(parsed)
                total_triggered_dialogs += 1
                total_triggered_lines += len(parsed["entries"])
            if parsed["automated"]:
                ambient_dialogs.append(parsed)
            else:
                main_dialogs.append(parsed)

        if hit_dialogs:
            triggered_by_area.append((area_title, hit_dialogs))

        # Write Main / Interactive Story Dialogs Markdown
        main_lines = sum(len(d["entries"]) for d in main_dialogs)
        amb_lines = sum(len(d["entries"]) for d in ambient_dialogs)

        md_main = [
            f"# {area_title} — 주요 캐릭터/스토리 대사",
            "",
            f"- **대화 수**: {len(main_dialogs)}개 (총 {main_lines:,}줄)",
            f"- **세이브 매칭 대화**: {sum(1 for d in main_dialogs if d['matched_flags'])}개 (`★` 표시는 세이브 플래그가 기록된 분기)",
            "",
            "---",
            "",
        ]
        # Sort: matched playthrough dialogs first, then alphabetical
        main_dialogs_sorted = sorted(main_dialogs, key=lambda d: (0 if d["matched_flags"] else 1, d["stem"]))
        for d in main_dialogs_sorted:
            md_main.append(format_dialog_md(d, include_flag_badge=not is_spoiler))
        (target_base / f"{folder_id}_main_dialogs.md").write_text("\n".join(md_main), encoding="utf-8")

        # Write Ambient (_AD_) Dialogs Markdown separately so main dialogs stay clean
        if ambient_dialogs:
            md_amb = [
                f"# {area_title} — 배경/자동 대사 (Ambient / Overheard)",
                "",
                f"- **대화 수**: {len(ambient_dialogs)}개 (총 {amb_lines:,}줄)",
                "",
                "---",
                "",
            ]
            for d in ambient_dialogs:
                md_amb.append(format_dialog_md(d, include_flag_badge=not is_spoiler))
            (target_base / f"{folder_id}_ambient_dialogs.md").write_text("\n".join(md_amb), encoding="utf-8")

        area_stats.append((folder_id, area_title, len(main_dialogs), main_lines, len(ambient_dialogs), amb_lines, len(hit_dialogs)))
        print(f"      {folder_id:32s}: main={len(main_dialogs):4d} ({main_lines:6,d} lines), ambient={len(ambient_dialogs):4d}, save-matched={len(hit_dialogs):3d}")

    # ------------------------------------------------------------------
    # Output 1C: Playthrough-Matched Dialogs (across full 32h29m!)
    # ------------------------------------------------------------------
    md_trig_index = [
        f"# 내가 실제로 겪은 대화 대본 모음 (Save: `{save_path.name}`)",
        "",
        f"- **플레이 타임**: {fmt_gametime(save_info['current_game_time'])}",
        f"- **세이브 플래그로 확인된 대화 수**: {total_triggered_dialogs}개 (총 {total_triggered_lines:,}줄)",
        "- **설명**: DOS2 세이브의 저널(`DialogLogs`)은 최근 25개 대화만 보관하지만, 세이브 내부의 스토리 플래그(`OsirisVariableHelper`)를 게임 대화 파일의 `setflags`와 대조하여 **프롤로그부터 드리프트우드까지 실제로 진행한 대화들**을 추려냈습니다.",
        "- `★` 표시가 붙은 줄은 해당 세이브에서 실제로 트리거된 플래그가 걸린 대사/분기입니다.",
        "",
        "## 지역별 파일 목차",
        "",
    ]

    trig_dir = dir_save / "03_my_triggered_dialogs_by_area"
    trig_dir.mkdir(parents=True, exist_ok=True)
    trig_json_all = []

    for i, (area_title, dlgs) in enumerate(triggered_by_area, 1):
        safe_name = re.sub(r"[^A-Za-z0-9]+", "_", area_title.split(":")[0]).strip("_")
        # Use cleaner slug from AREA_GROUPS
        slug = f"{i:02d}_{safe_name}"
        for fid, atitle, _ in AREA_GROUPS_UP_TO_ACT2:
            if atitle == area_title:
                slug = fid
                break
        out_fn = f"{slug}_my_dialogs.md"
        dlgs_lines = sum(len(d["entries"]) for d in dlgs)
        md_trig_index.append(f"- [{area_title}](./03_my_triggered_dialogs_by_area/{out_fn}) — {len(dlgs)}개 대화 ({dlgs_lines:,}줄)")

        part_md = [
            f"# {area_title} — 내 플레이 기록 매칭 대화",
            "",
            f"- **매칭 대화 수**: {len(dlgs)}개 (총 {dlgs_lines:,}줄)",
            "",
            "---",
            "",
        ]
        for d in sorted(dlgs, key=lambda x: (1 if x["automated"] else 0, x["stem"])):
            part_md.append(format_dialog_md(d, include_flag_badge=True))
            trig_json_all.append({
                "area": area_title,
                "stem": d["stem"],
                "title": d["title"],
                "matched_flags": d["matched_flags"],
                "entries": d["entries"],
            })
        (trig_dir / out_fn).write_text("\n".join(part_md), encoding="utf-8")

    (dir_save / "03_my_triggered_dialogs_INDEX.md").write_text("\n".join(md_trig_index), encoding="utf-8")
    (dir_json / "my_triggered_dialogs.json").write_text(
        json.dumps(trig_json_all, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ------------------------------------------------------------------
    # README summary
    # ------------------------------------------------------------------
    readme = [
        "# DOS2 영어 공부용 영한 대조 스크립트 추출 결과",
        "",
        f"- **기준 세이브 파일**: `{save_path.name}` (플레이 타임 `{fmt_gametime(save_info['current_game_time'])}`)",
        f"- **방문한 맵(LevelCache)**: `{', '.join(save_info['visited_levels'])}`",
        "- **스포일러 보호**: 아직 진행하지 않은 Act 3 (이름 없는 섬) / Act 4 (아크스) / 엔딩 대사는 제외했습니다.",
        "",
        "## 폴더 구성 및 추천 공부 순서",
        "",
        "### 1. `01_My_Save_Progress/` — 내 실제 플레이 기록 기반 (가장 추천!)",
        f"- **`01_recent_dialog_logs.md`**: 인게임 저널에 저장된 **최근 대화 25건** ({total_recent_lines:,}줄) 영한 대조",
        f"- **`02_my_quest_journal.md`**: 프롤로그~드리프트우드까지 **실제 해금/완료한 퀘스트 {len(export_quests)}개** ({total_quest_entries:,}개 저널 기록) 시간순 영한 대조",
        f"- **`03_my_triggered_dialogs_INDEX.md`** 및 `03_my_triggered_dialogs_by_area/`: 세이브 플래그로 매칭한 **실제 겪은 대화 {total_triggered_dialogs}개** ({total_triggered_lines:,}줄) 지역별 대본",
        "",
        "### 2. `02_Cutscenes_and_Scenario/` — 시나리오 컷신 & 오리진 인트로",
        f"- **`cutscenes_up_to_act2.md`**: 오프닝, 오리진 6인 인트로, 액트 전환 컷신 자막 ({len(cutscenes)}개 컷신, {cs_line_count:,}줄)",
        "",
        "### 3. `03_Area_Dialogs_Up_To_Driftwood/` — 프롤로그 ~ 액트 2 전체 지역 대사",
        "- 주요 스토리/캐릭터 대화(`*_main_dialogs.md`)와 배경 잡담(`*_ambient_dialogs.md`)으로 분리되어 있습니다.",
        "",
        "| 지역 | 주요 대화 수 | 주요 대사 줄 수 | 배경 대화 수 | 세이브 매칭 대화 |",
        "|---|---:|---:|---:|---:|",
    ]
    for fid, atitle, mc, ml, ac, al, hc in area_stats:
        readme.append(f"| {atitle} (`{fid}`) | {mc:,} | {ml:,} | {ac:,} | {hc:,} |")

    readme.extend([
        "",
        "### 4. `json/` — 검색·단어장·Anki 제작용 JSON 데이터",
        "- `recent_dialog_logs.json`, `my_quest_journal.json`, `my_triggered_dialogs.json`",
        "",
        "## 나중에 게임을 더 진행한 뒤 다시 추출하는 방법",
        "```bash",
        f'python3 "{Path(__file__).resolve()}" --save "/경로/새_세이브파일.lsv"',
        "# Act 3~4 스포일러 대사까지 모두 추출하고 싶을 때:",
        f'python3 "{Path(__file__).resolve()}" --include-spoilers',
        "```",
        "",
    ])
    (out_dir / "README.md").write_text("\n".join(readme), encoding="utf-8")
    print(f"\nDONE! All files written to: {out_dir}")


if __name__ == "__main__":
    main()
