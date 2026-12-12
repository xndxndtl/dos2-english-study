#!/usr/bin/env python3
"""
Fast incremental updater for `extracted/01_My_Save_Progress/`.

Automatically finds the most recently modified DOS2 `.lsv` save file in the
savegame folder and updates ONLY section #1 (`01_My_Save_Progress/` + its
corresponding `json/` files), plus generates `00_latest_changes.md` showing
newly added dialogues and quest journal entries since the previous sync.

First run builds a lightweight local cache (`extracted/.cache/game_index.pkl`)
so subsequent updates finish in ~1-2 seconds.

Usage examples:
  # Update from the most recent save in DOS2's Story savegame directory
  python3 update_save_progress.py

  # Force re-generation even if the latest save hasn't changed
  python3 update_save_progress.py --force

  # Point to a custom save folder (e.g., workspace Story/ folder)
  python3 update_save_progress.py --saves-dir "./Story"

  # Watch the save folder while playing and auto-update every 30 seconds
  python3 update_save_progress.py --watch 30
"""

from __future__ import annotations

import argparse
import datetime
import json
import pickle
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

from build_web_data import DEFAULT_DOCS, build_web_data

from extract_dos2_scripts import (
    AREA_GROUPS_UP_TO_ACT2,
    DEFAULT_DOS2_DATA,
    DEFAULT_OUT,
    ORIGINS_MOD,
    PakReader,
    fmt_gametime,
    format_dialog_md,
    load_character_names,
    load_localization,
    load_quest_prototypes,
    parse_dialog_lsj,
    parse_save_file,
)


DEFAULT_SAVES_DIR = str(
    Path.home()
    / "Documents/Larian Studios/Divinity Original Sin 2 Definitive Edition/"
    "PlayerProfiles/Tiger/Savegames/Story"
)
FALLBACK_SAVES_DIR = str(Path(__file__).resolve().parent / "Story")

ACT3_AREA_GROUPS = [
    ("12_Act3_Nameless_Isle", "Act 3: 이름 없는 섬 (Nameless Isle / CoS)", ["CoS"]),
]
ACT4_AREA_GROUPS = [
    ("13_Act4_Arx_Outskirts", "Act 4: 아크스 외곽 (Arx Outskirts)", ["ARX_Outskirts"]),
    ("14_Act4_Arx_City", "Act 4: 아크스 시내 (Arx City)", ["RC_Arx"]),
    ("15_Act4_EndGame", "Act 4: 엔드게임 (EndGame)", ["ARX_EndGame"]),
]

CACHE_VERSION = 1


def find_latest_save(
    saves_dir: Path,
    exclude_quicksave: bool = False,
    exclude_autosave: bool = False,
) -> Path:
    if not saves_dir.exists():
        raise FileNotFoundError(f"Save directory not found: {saves_dir}")

    candidates: list[tuple[int, int, Path]] = []
    for p in saves_dir.rglob("*.lsv"):
        name_low = p.name.lower()
        if exclude_quicksave and name_low.startswith("quicksave"):
            continue
        if exclude_autosave and name_low.startswith("autosave"):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        candidates.append((st.st_mtime_ns, st.st_size, p))

    if not candidates:
        raise FileNotFoundError(f"No .lsv save files found under: {saves_dir}")

    candidates.sort(key=lambda x: (x[0], x[1], str(x[2])), reverse=True)
    return candidates[0][2]


def pak_fingerprint(data_dir: Path) -> dict[str, tuple[int, int]]:
    rels = [
        "Localization/English.pak",
        "Localization/Korean/Korean.pak",
        "Origins.pak",
        "Shared.pak",
    ]
    fp = {}
    for rel in rels:
        st = (data_dir / rel).stat()
        fp[rel] = (st.st_mtime_ns, st.st_size)
    return fp


def load_or_build_game_cache(data_dir: Path, cache_path: Path, rebuild: bool = False) -> dict:
    fp = pak_fingerprint(data_dir)
    if not rebuild and cache_path.exists():
        try:
            with open(cache_path, "rb") as f:
                cached = pickle.load(f)
            if cached.get("version") == CACHE_VERSION and cached.get("fingerprint") == fp:
                return cached
        except Exception:
            pass

    t0 = time.time()
    print("[Cache] Building local DOS2 game metadata cache (one-time ~12s)...")
    eng_pak = PakReader(data_dir / "Localization" / "English.pak")
    kor_pak = PakReader(data_dir / "Localization" / "Korean" / "Korean.pak")
    origins_pak = PakReader(data_dir / "Origins.pak")
    shared_pak = PakReader(data_dir / "Shared.pak")

    en_loc = load_localization(
        eng_pak,
        "Localization/English/english.xml",
        "Localization/English/Gender/Female/english.xml",
    )
    ko_loc = load_localization(
        kor_pak,
        "Localization/Korean/korean.xml",
        "Localization/Korean/Gender/Female/korean.xml",
    )
    speakers_map = load_character_names(origins_pak, shared_pak, en_loc, ko_loc)
    categories, quest_protos = load_quest_prototypes(origins_pak, en_loc, ko_loc)

    # Index dialog file -> setflags across all acts so updates only parse matched .lsj files!
    dlg_prefix = f"Mods/{ORIGINS_MOD}/Story/Dialogs/"
    all_groups = AREA_GROUPS_UP_TO_ACT2 + ACT3_AREA_GROUPS + ACT4_AREA_GROUPS
    subdir_to_group: dict[str, tuple[str, str]] = {}
    for fid, atitle, subdirs in all_groups:
        for sd in subdirs:
            subdir_to_group[sd] = (fid, atitle)

    # flag_name -> list of (area_id, area_title, rel_path)
    flag_to_dialogs: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    indexed_count = 0
    for rel_path in sorted(origins_pak.entries):
        if not (rel_path.startswith(dlg_prefix) and rel_path.endswith(".lsj")):
            continue
        subdir = rel_path[len(dlg_prefix) :].split("/")[0]
        if subdir not in subdir_to_group:
            continue
        area_id, area_title = subdir_to_group[subdir]
        try:
            raw = origins_pak.read(rel_path)
            data = json.loads(raw)
            nodes = data["save"]["regions"]["dialog"]["nodes"][0].get("node", [])
        except Exception:
            continue
        set_flags: set[str] = set()
        for n in nodes:
            for sf in n.get("setflags", []):
                for fg in sf.get("flaggroup", []):
                    for fl in fg.get("flag", []):
                        fname = fl.get("name", {}).get("value", "")
                        if fname:
                            set_flags.add(fname)
        for fname in set_flags:
            flag_to_dialogs[fname].append((area_id, area_title, rel_path))
        indexed_count += 1

    cache_obj = {
        "version": CACHE_VERSION,
        "fingerprint": fp,
        "en_loc": en_loc,
        "ko_loc": ko_loc,
        "speakers_map": speakers_map,
        "categories": categories,
        "quest_protos": quest_protos,
        "flag_to_dialogs": dict(flag_to_dialogs),
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cache_path, "wb") as f:
        pickle.dump(cache_obj, f, protocol=pickle.HIGHEST_PROTOCOL)
    print(f"[Cache] Built & saved ({indexed_count:,} dialogs indexed) in {time.time() - t0:.1f}s.")
    return cache_obj


def allowed_area_ids(visited_levels: list[str], include_spoilers: bool) -> set[str]:
    allowed = {fid for fid, _, _ in AREA_GROUPS_UP_TO_ACT2}
    if include_spoilers or any(lv.startswith("cos_") for lv in visited_levels):
        allowed.update(fid for fid, _, _ in ACT3_AREA_GROUPS)
    if include_spoilers or any(lv.startswith("arx_") for lv in visited_levels):
        allowed.update(fid for fid, _, _ in ACT4_AREA_GROUPS)
    return allowed


def sync_latest_save(
    save_path: Path,
    data_dir: Path,
    out_dir: Path,
    cache: dict,
    include_spoilers: bool = False,
    force: bool = False,
) -> bool:
    """Update `01_My_Save_Progress/` and corresponding JSON from `save_path`. Returns True if updated."""
    state_path = out_dir / ".cache" / "sync_state.json"
    prev_state: dict = {}
    if state_path.exists():
        try:
            prev_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            prev_state = {}

    st = save_path.stat()
    save_mtime_ns = st.st_mtime_ns
    save_mtime_str = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")

    if (
        not force
        and prev_state.get("save_path") == str(save_path)
        and prev_state.get("save_mtime_ns") == save_mtime_ns
    ):
        print(f"[Skip] 이미 최신 세이브로 동기화되어 있습니다: {save_path.name} ({save_mtime_str})")
        return False

    t0 = time.time()
    print(f"[Sync] 최신 세이브 파싱 중: {save_path.name} (수정 시각: {save_mtime_str})")

    en_loc = cache["en_loc"]
    ko_loc = cache["ko_loc"]
    speakers_map = cache["speakers_map"]
    categories = cache["categories"]
    quest_protos = cache["quest_protos"]
    flag_to_dialogs = cache["flag_to_dialogs"]

    save_info = parse_save_file(save_path, en_loc, ko_loc)
    visited_levels = save_info["visited_levels"]
    allowed_areas = allowed_area_ids(visited_levels, include_spoilers)

    dir_save = out_dir / "01_My_Save_Progress"
    trig_dir = dir_save / "03_my_triggered_dialogs_by_area"
    dir_json = out_dir / "json"
    for d in (dir_save, trig_dir, dir_json):
        d.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 1A. Recent DialogLogs
    # ------------------------------------------------------------------
    md_logs = [
        f"# 최근 대화 내역 (Save: `{save_path.name}`)",
        "",
        f"- **세이브 경로**: `{save_path}`",
        f"- **세이브 수정 시각**: `{save_mtime_str}`",
        f"- **플레이 타임**: {fmt_gametime(save_info['current_game_time'])}",
        f"- **기록된 최근 대화 수**: {len(save_info['dialog_logs'])}건 *(DOS2 게임 엔진은 저널에 최근 25개 대화를 보관합니다)*",
        "",
        "---",
        "",
    ]
    total_recent_lines = 0
    for idx, dl in enumerate(save_info["dialog_logs"], 1):
        lvl = f"{dl['level_en']} ({dl['level_ko']})" if dl["level_ko"] else dl["level_en"]
        sp = (
            f"{dl['speaker_en']} ({dl['speaker_ko']})"
            if dl["speaker_ko"] and dl["speaker_ko"] != dl["speaker_en"]
            else dl["speaker_en"]
        )
        md_logs.append(f"## {idx:02d}. {sp} — {lvl} `[{fmt_gametime(dl['timestamp'])}]`")
        md_logs.append("")
        for ln in dl["lines"]:
            total_recent_lines += 1
            lsp = (
                f"{ln['speaker_en']} ({ln['speaker_ko']})"
                if ln["speaker_ko"] and ln["speaker_ko"] != ln["speaker_en"]
                else ln["speaker_en"]
            )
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
    # 1B. Quest Journal
    # ------------------------------------------------------------------
    export_quests = []
    total_quest_entries = 0
    current_quest_state_keys: set[str] = set()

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
                current_quest_state_keys.add(f"{qid}::{st_name}")
                total_quest_entries += 1
        if not resolved_states:
            continue

        export_quests.append({
            "quest_id": qid,
            "category_id": cat_id,
            "category_en": cat_info["en"],
            "category_ko": cat_info["ko"],
            "category_priority": cat_info["priority"],
            "title_en": proto["title_en"],
            "title_ko": proto["title_ko"],
            "closed": qdata["closed"],
            "first_timestamp": resolved_states[0]["timestamp"],
            "entries": resolved_states,
        })

    export_quests.sort(key=lambda x: x["first_timestamp"])

    md_quests = [
        f"# 내 퀘스트 저널 기록 (Save: `{save_path.name}`)",
        "",
        f"- **세이브 수정 시각**: `{save_mtime_str}` | **플레이 타임**: {fmt_gametime(save_info['current_game_time'])}",
        f"- **진행/완료한 퀘스트 수**: {len(export_quests)}개 (총 {total_quest_entries}개 저널 업데이트 문단)",
        "- **정렬 기준**: 퀘스트 첫 시작 시각(시간순)",
        "",
        "---",
        "",
    ]
    for q in export_quests:
        status_badge = "✅ 완료 (Closed)" if q["closed"] else "🔵 진행 중 (Active)"
        cat_lbl = f"{q['category_en']} / {q['category_ko']}" if q["category_ko"] else q["category_en"]
        title_lbl = (
            f"{q['title_en']} ({q['title_ko']})"
            if q["title_ko"] and q["title_ko"] != q["title_en"]
            else q["title_en"]
        )
        md_quests.append(f"## {title_lbl}")
        md_quests.append(f"- **상태**: {status_badge} | **분류**: {cat_lbl} | **ID**: `{q['quest_id']}`")
        md_quests.append("")
        for st_item in q["entries"]:
            md_quests.append(f"- `[{fmt_gametime(st_item['timestamp'])}]` {st_item['en'].replace(chr(10), ' ')}")
            if st_item["ko"]:
                md_quests.append(f"  > {st_item['ko'].replace(chr(10), ' ')}")
        md_quests.append("")

    (dir_save / "02_my_quest_journal.md").write_text("\n".join(md_quests), encoding="utf-8")
    (dir_json / "my_quest_journal.json").write_text(
        json.dumps(export_quests, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ------------------------------------------------------------------
    # 1C. Playthrough-Matched Dialogs (using cached flag index — SUPER FAST!)
    # ------------------------------------------------------------------
    active_flags = save_info["active_flags"]
    matched_files_by_area: dict[tuple[str, str], set[str]] = defaultdict(set)
    for flag in active_flags:
        for area_id, area_title, rel_path in flag_to_dialogs.get(flag, ()):
            if area_id in allowed_areas:
                matched_files_by_area[(area_id, area_title)].add(rel_path)

    origins_pak = PakReader(data_dir / "Origins.pak")

    # Clean old area files before writing fresh ones
    for old_f in trig_dir.glob("*_my_dialogs.md"):
        old_f.unlink()

    all_area_order = {
        fid: idx
        for idx, (fid, _, _) in enumerate(AREA_GROUPS_UP_TO_ACT2 + ACT3_AREA_GROUPS + ACT4_AREA_GROUPS)
    }

    sorted_areas = sorted(matched_files_by_area.items(), key=lambda kv: all_area_order.get(kv[0][0], 999))
    trig_json_all = []
    parsed_by_stem: dict[str, dict] = {}
    total_triggered_dialogs = 0
    total_triggered_lines = 0
    index_links = []

    for (area_id, area_title), rel_paths in sorted_areas:
        dlgs = []
        for rel_path in sorted(rel_paths):
            try:
                parsed = parse_dialog_lsj(
                    origins_pak.read(rel_path), rel_path, speakers_map, en_loc, ko_loc, active_flags
                )
            except Exception:
                continue
            if not parsed["entries"]:
                continue
            dlgs.append(parsed)
            parsed_by_stem[parsed["stem"]] = parsed

        if not dlgs:
            continue

        dlgs.sort(key=lambda x: (1 if x["automated"] else 0, x["stem"]))
        dlgs_lines = sum(len(d["entries"]) for d in dlgs)
        total_triggered_dialogs += len(dlgs)
        total_triggered_lines += dlgs_lines

        out_fn = f"{area_id}_my_dialogs.md"
        index_links.append(
            f"- [{area_title}](./03_my_triggered_dialogs_by_area/{out_fn}) — {len(dlgs)}개 대화 ({dlgs_lines:,}줄)"
        )

        part_md = [
            f"# {area_title} — 내 플레이 기록 매칭 대화",
            "",
            f"- **기준 세이브**: `{save_path.name}` ({save_mtime_str})",
            f"- **매칭 대화 수**: {len(dlgs)}개 (총 {dlgs_lines:,}줄)",
            "",
            "---",
            "",
        ]
        for d in dlgs:
            part_md.append(format_dialog_md(d, include_flag_badge=True))
            trig_json_all.append({
                "area": area_title,
                "stem": d["stem"],
                "title": d["title"],
                "matched_flags": d["matched_flags"],
                "entries": d["entries"],
            })
        (trig_dir / out_fn).write_text("\n".join(part_md), encoding="utf-8")

    md_trig_index = [
        f"# 내가 실제로 겪은 대화 대본 모음 (Save: `{save_path.name}`)",
        "",
        f"- **세이브 수정 시각**: `{save_mtime_str}` | **플레이 타임**: {fmt_gametime(save_info['current_game_time'])}",
        f"- **방문한 맵**: `{', '.join(visited_levels)}`",
        f"- **세이브 플래그로 확인된 대화 수**: {total_triggered_dialogs}개 (총 {total_triggered_lines:,}줄)",
        "- `★` 표시가 붙은 줄은 해당 세이브에서 실제로 트리거된 플래그가 걸린 대사/분기입니다.",
        "",
        "## 지역별 파일 목차",
        "",
        *index_links,
        "",
    ]
    (dir_save / "03_my_triggered_dialogs_INDEX.md").write_text("\n".join(md_trig_index), encoding="utf-8")
    (dir_json / "my_triggered_dialogs.json").write_text(
        json.dumps(trig_json_all, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ------------------------------------------------------------------
    # 1D. Diff / Newly Added Content Since Previous Sync (`00_latest_changes.md`)
    # ------------------------------------------------------------------
    prev_dialog_keys = set(prev_state.get("dialog_log_keys", []))
    prev_quest_keys = set(prev_state.get("quest_state_keys", []))
    prev_stems = set(prev_state.get("triggered_stems", []))

    curr_dialog_keys = [f"{dl['dialog_id']}::{dl['timestamp']}" for dl in save_info["dialog_logs"]]
    new_dialog_logs = [
        dl for dl in save_info["dialog_logs"]
        if f"{dl['dialog_id']}::{dl['timestamp']}" not in prev_dialog_keys
    ] if prev_state else []

    new_quest_entries = []
    if prev_state:
        for q in export_quests:
            added = [st_item for st_item in q["entries"] if f"{q['quest_id']}::{st_item['status']}" not in prev_quest_keys]
            if added:
                new_quest_entries.append((q, added))

    new_triggered_stems = sorted(set(parsed_by_stem.keys()) - prev_stems) if prev_state else []

    md_diff = [
        f"# 최근 업데이트 변경 내역 (오늘 새로 본 영어 공부용)",
        "",
        f"- **현재 기준 세이브**: `{save_path.name}` (`{save_mtime_str}`, 플레이 타임 `{fmt_gametime(save_info['current_game_time'])}`)",
    ]
    if prev_state:
        md_diff.append(
            f"- **직전 기준 세이브**: `{Path(prev_state['save_path']).name}` "
            f"(`{prev_state.get('save_mtime_str', '')}`, 플레이 타임 `{fmt_gametime(prev_state.get('playtime', 0))}`)"
        )
        md_diff.append(
            f"- **새로 추가된 항목**: 최근 대화 로그 `{len(new_dialog_logs)}건` | "
            f"퀘스트 저널 업데이트 `{sum(len(a) for _, a in new_quest_entries)}건` | "
            f"신규 매칭 대화 `{len(new_triggered_stems)}개`"
        )
    else:
        md_diff.append("- **상태**: 최초 동기화 기준점이 저장되었습니다. 다음에 게임을 더 진행하고 업데이트하면 직전 세이브 대비 **새로 추가된 대화·퀘스트만** 이곳에 자동으로 정리됩니다.")

    md_diff.extend(["", "---", ""])

    if prev_state:
        md_diff.append("## 1. 새로 추가된 최근 대화 로그")
        md_diff.append("")
        if not new_dialog_logs:
            md_diff.append("*(새로 추가된 최근 대화 로그가 없습니다)*\n")
        else:
            for dl in new_dialog_logs:
                sp = (
                    f"{dl['speaker_en']} ({dl['speaker_ko']})"
                    if dl["speaker_ko"] and dl["speaker_ko"] != dl["speaker_en"]
                    else dl["speaker_en"]
                )
                md_diff.append(f"### {sp} `[{fmt_gametime(dl['timestamp'])}]`")
                for ln in dl["lines"]:
                    lsp = (
                        f"{ln['speaker_en']} ({ln['speaker_ko']})"
                        if ln["speaker_ko"] and ln["speaker_ko"] != ln["speaker_en"]
                        else ln["speaker_en"]
                    )
                    md_diff.append(f"- **{lsp}**: {ln['en'].replace(chr(10), ' ')}")
                    if ln["ko"]:
                        md_diff.append(f"  > {ln['ko'].replace(chr(10), ' ')}")
                md_diff.append("")

        md_diff.append("## 2. 새로 추가된 퀘스트 저널 기록")
        md_diff.append("")
        if not new_quest_entries:
            md_diff.append("*(새로 추가된 퀘스트 저널 기록이 없습니다)*\n")
        else:
            for q, added in new_quest_entries:
                title_lbl = (
                    f"{q['title_en']} ({q['title_ko']})"
                    if q["title_ko"] and q["title_ko"] != q["title_en"]
                    else q["title_en"]
                )
                md_diff.append(f"### {title_lbl}")
                for st_item in added:
                    md_diff.append(f"- `[{fmt_gametime(st_item['timestamp'])}]` {st_item['en'].replace(chr(10), ' ')}")
                    if st_item["ko"]:
                        md_diff.append(f"  > {st_item['ko'].replace(chr(10), ' ')}")
                md_diff.append("")

        md_diff.append("## 3. 새로 해금된 대화 대본")
        md_diff.append("")
        if not new_triggered_stems:
            md_diff.append("*(새로 해금된 대화 대본이 없습니다)*\n")
        else:
            for stem in new_triggered_stems:
                md_diff.append(format_dialog_md(parsed_by_stem[stem], include_flag_badge=True))

    (dir_save / "00_latest_changes.md").write_text("\n".join(md_diff), encoding="utf-8")

    # Structured changes JSON for the mobile web reader
    changes_json = {
        "save_name": save_path.name,
        "save_mtime": save_mtime_str,
        "prev_save_name": Path(prev_state["save_path"]).name if prev_state else "",
        "prev_save_mtime": prev_state.get("save_mtime_str", "") if prev_state else "",
        "recent_dialogs": list(reversed(new_dialog_logs)),
        "quest_updates": [
            {
                "quest_id": q["quest_id"],
                "title_en": q["title_en"],
                "title_ko": q["title_ko"],
                "added": added,
            }
            for q, added in new_quest_entries
        ],
        "triggered_dialogs": [
            {
                "stem": parsed_by_stem[stem]["stem"],
                "title": parsed_by_stem[stem]["title"],
                "flags": parsed_by_stem[stem]["matched_flags"],
                "entries": [
                    {
                        "d": e["depth"],
                        "s": e["speaker"],
                        "c": 1 if e.get("is_choice") else 0,
                        "en": e["en"],
                        "ko": e.get("ko", ""),
                        "h": 1 if e.get("hit_flags") else 0,
                    }
                    for e in parsed_by_stem[stem]["entries"]
                ],
            }
            for stem in new_triggered_stems
        ],
    }
    (dir_json / "latest_changes.json").write_text(
        json.dumps(changes_json, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Save sync state
    new_state = {
        "save_path": str(save_path),
        "save_mtime_ns": save_mtime_ns,
        "save_mtime_str": save_mtime_str,
        "playtime": save_info["current_game_time"],
        "visited_levels": visited_levels,
        "dialog_log_keys": curr_dialog_keys,
        "quest_state_keys": sorted(current_quest_state_keys),
        "triggered_stems": sorted(parsed_by_stem.keys()),
        "synced_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(new_state, ensure_ascii=False, indent=2), encoding="utf-8")

    # Rebuild mobile web reader data bundles (`docs/data/`)
    docs_dir = Path(DEFAULT_DOCS)
    if docs_dir.exists():
        build_web_data(extracted_dir=out_dir, docs_dir=docs_dir, data_dir=data_dir)
        print(f"       모바일 웹 데이터(docs/data/) 업데이트 완료!")

    elapsed = time.time() - t0
    print(
        f"[Done] {elapsed:.2f}s 만에 01_My_Save_Progress 업데이트 완료!\n"
        f"       세이브: {save_path.name} (플레이 타임 {fmt_gametime(save_info['current_game_time'])})\n"
        f"       최근 대화: {len(save_info['dialog_logs'])}건 ({total_recent_lines:,}줄) | "
        f"퀘스트: {len(export_quests)}개 ({total_quest_entries}개 기록) | "
        f"매칭 대화: {total_triggered_dialogs}개 ({total_triggered_lines:,}줄)"
    )
    if prev_state:
        print(
            f"       신규 변경점: 최근 대화 +{len(new_dialog_logs)}건, "
            f"퀘스트 기록 +{sum(len(a) for _, a in new_quest_entries)}건, "
            f"신규 매칭 대화 +{len(new_triggered_stems)}개 → 00_latest_changes.md"
        )
    return True


def main():
    default_saves = DEFAULT_SAVES_DIR if Path(DEFAULT_SAVES_DIR).exists() else FALLBACK_SAVES_DIR

    parser = argparse.ArgumentParser(
        description="Find the most recent DOS2 .lsv save and incrementally update 01_My_Save_Progress/."
    )
    parser.add_argument("--saves-dir", default=default_saves, help="Directory containing DOS2 .lsv saves")
    parser.add_argument("--save", default=None, help="Explicit .lsv path (overrides auto-latest detection)")
    parser.add_argument("--data", default=DEFAULT_DOS2_DATA, help="Path to DOS2 Contents/Data directory")
    parser.add_argument("--out", default=DEFAULT_OUT, help="Output directory (default: extracted/)")
    parser.add_argument("--exclude-quicksave", action="store_true", help="Ignore QuickSave_*.lsv")
    parser.add_argument("--exclude-autosave", action="store_true", help="Ignore AutoSave_*.lsv")
    parser.add_argument("--include-spoilers", action="store_true", help="Include Act 3/4 even before visiting")
    parser.add_argument("--force", action="store_true", help="Force update even if latest save is unchanged")
    parser.add_argument("--rebuild-cache", action="store_true", help="Force rebuild of local game metadata cache")
    parser.add_argument("--dry-run", action="store_true", help="Only print which save file would be selected")
    parser.add_argument("--watch", type=int, default=0, metavar="SECONDS", help="Poll every N seconds for new saves")
    parser.add_argument("--deploy", action="store_true", help="After updating, deploy web reader (git push or firebase)")
    parser.add_argument("--deploy-target", choices=["github", "firebase"], default="github", help="Deploy target when --deploy is used")
    args = parser.parse_args()

    def run_deploy(save_name: str):
        repo_root = Path(__file__).resolve().parent
        if args.deploy_target == "github":
            print("[Deploy] GitHub Pages(docs/) 커밋 & 푸시 중...")
            subprocess.run(["git", "add", "docs/"], cwd=repo_root, check=True)
            diff_check = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo_root)
            if diff_check.returncode == 0:
                print("[Deploy] 변경된 웹 파일이 없어 푸시를 건너뜁니다.")
                return
            msg = f"Update DOS2 study scripts ({save_name})"
            subprocess.run(["git", "commit", "-m", msg], cwd=repo_root, check=True)
            subprocess.run(["git", "push"], cwd=repo_root, check=True)
            print("[Deploy] GitHub 푸시 완료! (약 30~60초 후 웹페이지에 반영됩니다)")
        else:
            print("[Deploy] Firebase Hosting 배포 중...")
            subprocess.run(["firebase", "deploy", "--only", "hosting", "--non-interactive"], cwd=repo_root, check=True)
            print("[Deploy] Firebase Hosting 배포 완료!")

    saves_dir = Path(args.saves_dir)
    data_dir = Path(args.data)
    out_dir = Path(args.out)

    def resolve_save() -> Path:
        if args.save:
            return Path(args.save)
        return find_latest_save(
            saves_dir,
            exclude_quicksave=args.exclude_quicksave,
            exclude_autosave=args.exclude_autosave,
        )

    if args.dry_run:
        latest = resolve_save()
        st = latest.stat()
        mtime_str = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        print(f"[Dry-Run] 선택된 최신 세이브: {latest}")
        print(f"          수정 시각: {mtime_str} | 크기: {st.st_size:,} bytes")
        return

    cache_path = out_dir / ".cache" / "game_index.pkl"
    cache = load_or_build_game_cache(data_dir, cache_path, rebuild=args.rebuild_cache)

    if args.watch > 0:
        print(f"[Watch] {saves_dir} 감시 시작 ({args.watch}초 주기, 종료: Ctrl+C)...")
        first = True
        try:
            while True:
                try:
                    latest = resolve_save()
                    updated = sync_latest_save(
                        latest,
                        data_dir,
                        out_dir,
                        cache,
                        include_spoilers=args.include_spoilers,
                        force=(args.force and first),
                    )
                    if updated and args.deploy:
                        run_deploy(latest.name)
                    first = False
                except Exception as ex:
                    print(f"[Warn] 동기화 중 오류: {ex}", file=sys.stderr)
                time.sleep(args.watch)
        except KeyboardInterrupt:
            print("\n[Watch] 감시를 종료합니다.")
    else:
        latest = resolve_save()
        updated = sync_latest_save(
            latest,
            data_dir,
            out_dir,
            cache,
            include_spoilers=args.include_spoilers,
            force=args.force,
        )
        if args.deploy and (updated or args.force):
            run_deploy(latest.name)


if __name__ == "__main__":
    main()
