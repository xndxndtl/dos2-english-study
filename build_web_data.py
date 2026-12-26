#!/usr/bin/env python3
"""
Builds lightweight, lazy-loaded JSON bundles in `docs/data/` from
`extracted/` so the mobile English study web reader loads instantaneously
on phones.

Called automatically by `update_save_progress.py` whenever save data updates,
or can be run standalone:
  python3 build_web_data.py
"""

from __future__ import annotations

import datetime
import json
import re
from collections import defaultdict
from pathlib import Path

from extract_dos2_scripts import (
    DEFAULT_DOS2_DATA,
    DEFAULT_OUT,
    PakReader,
    extract_cutscenes,
    fmt_gametime,
    load_localization,
)

DEFAULT_DOCS = str(Path(__file__).resolve().parent / "docs")


RECENT_LIMIT = 60  # the game save itself only keeps the latest 25


def merge_recent(new: list[dict], old: list[dict], limit: int = RECENT_LIMIT) -> list[dict]:
    """Add the save's dialogs to those already published; newest first, `limit` at most."""
    merged = {(d["dialog_id"], d["timestamp"]): d for d in [*old, *new]}
    return sorted(merged.values(), key=lambda d: d["timestamp"], reverse=True)[:limit]


def _slugify_area(title: str) -> str:
    m = re.search(r"\(([A-Za-z0-9_]+)\)", title)
    if m:
        return m.group(1)
    s = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")
    return s or "area"


def build_web_data(
    extracted_dir: Path = Path(DEFAULT_OUT),
    docs_dir: Path = Path(DEFAULT_DOCS),
    data_dir: Path = Path(DEFAULT_DOS2_DATA),
) -> dict:
    data_out = docs_dir / "data"
    areas_out = data_out / "areas"
    areas_out.mkdir(parents=True, exist_ok=True)

    json_dir = extracted_dir / "json"
    state_path = extracted_dir / ".cache" / "sync_state.json"

    sync_state = {}
    if state_path.exists():
        sync_state = json.loads(state_path.read_text(encoding="utf-8"))

    # 1. Recent dialog logs
    recent = []
    if (json_dir / "recent_dialog_logs.json").exists():
        recent = json.loads((json_dir / "recent_dialog_logs.json").read_text(encoding="utf-8"))
    # Reverse chronological for mobile reading (newest conversation first!)
    # The save drops older dialogs, so keep them from the previously published file.
    recent_path = data_out / "recent.json"
    published = json.loads(recent_path.read_text(encoding="utf-8")) if recent_path.exists() else []
    recent_newest_first = merge_recent(recent, published)
    recent_path.write_text(
        json.dumps(recent_newest_first, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    # 2. Quest journal
    quests = []
    if (json_dir / "my_quest_journal.json").exists():
        quests = json.loads((json_dir / "my_quest_journal.json").read_text(encoding="utf-8"))
    (data_out / "quests.json").write_text(
        json.dumps(quests, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    # 3. Triggered dialogs split per area
    triggered = []
    if (json_dir / "my_triggered_dialogs.json").exists():
        triggered = json.loads((json_dir / "my_triggered_dialogs.json").read_text(encoding="utf-8"))

    by_area: dict[str, list[dict]] = defaultdict(list)
    area_order: list[str] = []
    for dlg in triggered:
        atitle = dlg.get("area", "Other")
        if atitle not in by_area:
            area_order.append(atitle)
        # Compact each entry to keep mobile payloads lean
        compact_entries = [
            {
                "d": e["depth"],
                "s": e["speaker"],
                "c": 1 if e.get("is_choice") else 0,
                "en": e["en"],
                "ko": e.get("ko", ""),
                "h": 1 if e.get("hit_flags") else 0,
            }
            for e in dlg.get("entries", [])
        ]
        by_area[atitle].append({
            "stem": dlg["stem"],
            "title": dlg["title"],
            "flags": dlg.get("matched_flags", []),
            "entries": compact_entries,
        })

    # Clean stale area JSON files
    for old_f in areas_out.glob("*.json"):
        old_f.unlink()

    areas_manifest = []
    for idx, atitle in enumerate(area_order, 1):
        dlgs = by_area[atitle]
        area_id = f"{idx:02d}_{_slugify_area(atitle)}"
        line_count = sum(len(d["entries"]) for d in dlgs)
        hit_line_count = sum(sum(1 for e in d["entries"] if e["h"]) for d in dlgs)
        areas_manifest.append({
            "id": area_id,
            "title": atitle,
            "dialogs": len(dlgs),
            "lines": line_count,
            "hit_lines": hit_line_count,
            "file": f"data/areas/{area_id}.json",
        })
        (areas_out / f"{area_id}.json").write_text(
            json.dumps({"id": area_id, "title": atitle, "dialogs": dlgs}, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

    # 4. Latest changes (parse structured changes if saved by update_save_progress, else fallback)
    changes_json_src = json_dir / "latest_changes.json"
    if changes_json_src.exists():
        changes_data = json.loads(changes_json_src.read_text(encoding="utf-8"))
    else:
        changes_data = {
            "save_name": Path(sync_state.get("save_path", "")).name if sync_state.get("save_path") else "",
            "save_mtime": sync_state.get("save_mtime_str", ""),
            "prev_save_name": "",
            "recent_dialogs": [],
            "quest_updates": [],
            "triggered_dialogs": [],
        }
    (data_out / "changes.json").write_text(
        json.dumps(changes_data, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

    # 5. Cutscenes (build once or reuse if already present)
    cutscenes_out = data_out / "cutscenes.json"
    if not cutscenes_out.exists():
        cs_md = extracted_dir / "02_Cutscenes_and_Scenario" / "cutscenes_up_to_act2.md"
        cutscenes_list = []
        if cs_md.exists():
            # Parse directly from cutscenes_up_to_act2.md (zero pak overhead!)
            cur = None
            for raw_line in cs_md.read_text(encoding="utf-8").splitlines():
                if raw_line.startswith("## "):
                    cur = {"title": raw_line[3:].strip(), "lines": []}
                    cutscenes_list.append(cur)
                elif cur is not None:
                    m = re.match(r"^(\d+)\.\s+(.*)$", raw_line)
                    if m:
                        cur["lines"].append({"num": int(m.group(1)), "en": m.group(2).strip(), "ko": ""})
                    elif raw_line.strip().startswith("> ") and cur["lines"]:
                        cur["lines"][-1]["ko"] = raw_line.strip()[2:].strip()
        elif data_dir.exists():
            eng_pak = PakReader(data_dir / "Localization" / "English.pak")
            kor_pak = PakReader(data_dir / "Localization" / "Korean" / "Korean.pak")
            en_loc = load_localization(eng_pak, "Localization/English/english.xml")
            ko_loc = load_localization(kor_pak, "Localization/Korean/korean.xml")
            for cs in extract_cutscenes(eng_pak, en_loc, ko_loc):
                cutscenes_list.append({
                    "title": cs["title"],
                    "lines": [{"num": n, "en": en, "ko": ko} for n, _, en, ko in cs["lines"]],
                })
        cutscenes_out.write_text(
            json.dumps(cutscenes_list, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

    # 6. Meta manifest
    playtime_sec = sync_state.get("playtime", 0)
    meta = {
        "save_name": Path(sync_state.get("save_path", "")).name if sync_state.get("save_path") else "Driftwood - 32h29m.lsv",
        "save_mtime": sync_state.get("save_mtime_str", ""),
        "synced_at": sync_state.get("synced_at", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        "playtime_str": fmt_gametime(playtime_sec) if playtime_sec else "",
        "visited_levels": sync_state.get("visited_levels", []),
        "counts": {
            "recent_dialogs": len(recent_newest_first),
            "quests": len(quests),
            "triggered_dialogs": len(triggered),
            "triggered_lines": sum(a["lines"] for a in areas_manifest),
            "new_recent": len(changes_data.get("recent_dialogs", [])),
            "new_quests": sum(len(q.get("added", [])) for q in changes_data.get("quest_updates", [])),
            "new_dialogs": len(changes_data.get("triggered_dialogs", [])),
        },
        "areas": areas_manifest,
    }
    (data_out / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 7. Natural voice clips for new lines (optional; the reader falls back to browser TTS)
    try:
        from generate_audio import generate_audio

        generate_audio(docs_dir)
    except Exception as exc:
        print(f"[Audio] 음성 생성을 건너뜁니다: {exc}")
    return meta


if __name__ == "__main__":
    m = build_web_data()
    print(f"[WebData] Built docs/data/ for {m['save_name']} ({m['counts']['triggered_dialogs']} dialogs across {len(m['areas'])} areas)")
