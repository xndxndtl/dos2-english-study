#!/usr/bin/env python3
"""
Generates natural English voice clips (docs/audio/*.mp3) for the web reader with
Kokoro, a free neural TTS model that runs locally (no API key).

Covers recent dialogs, newly synced dialogs, cutscenes and the quest journal. Lines without a clip fall
back to the browser voice. Existing clips are reused, so only new lines are generated.

Setup (once):  pip3 install kokoro-onnx soundfile
Run:           python3 generate_audio.py
`build_web_data.py` also runs it automatically when the packages are installed.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import urllib.request
from pathlib import Path

DOCS = Path(__file__).resolve().parent / "docs"
MODEL_DIR = Path.home() / ".cache" / "kokoro-onnx"
MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
MODEL_FILE = "kokoro-v1.0.onnx"
VOICES_FILE = "voices-v1.0.bin"

# Character -> Kokoro voice. bf_/af_ = British/American female, bm_/am_ = male.
# After changing a voice, run with --force to regenerate the clips.
VOICES = {
    "Narrator": "bf_emma",
    "Ifan ben-Mezd": "bm_lewis",
    "The Red Prince": "bm_george",
    "Fane": "bm_daniel",
    "Beast": "am_fenrir",
    "Lohse": "bf_isabella",
    "Sebille": "af_bella",
    "Sir Lora": "bm_fable",
    "Betty": "bf_lily",
    "Bridgekeeper Mari Pruitt": "bf_alice",
    "Rory": "am_puck",
    "Trader Bree": "bf_isabella",
    "Magister Bela": "af_kore",
    "Zanisima the Scientist": "bf_alice",
    "Mary-Laine": "bf_lily",
    "Alva Vinter": "bf_alice",
    "Cutscene": "bm_george",
}
FALLBACK_VOICES = ["bm_fable", "bm_daniel", "bm_lewis", "am_michael"]


def line_key(en: str) -> str:
    """Must match lineKey() in docs/app.js (FNV-1a over UTF-16 code units)."""
    raw = en.encode("utf-16-le", "surrogatepass")
    h = 2166136261
    for i in range(0, len(raw), 2):
        h = ((h ^ (raw[i] | raw[i + 1] << 8)) * 16777619) & 0xFFFFFFFF
    digits, out = "0123456789abcdefghijklmnopqrstuvwxyz", ""
    while True:
        h, r = divmod(h, 36)
        out = digits[r] + out
        if not h:
            return "L" + out


def clean(en: str) -> str:
    text = re.sub(r"\[[^\]]+\]", "", en.replace("*", ""))
    # Drawn-out or glued words are misread, so normalise: "dreeeam" -> "dream", "NeedFood" -> "Need Food"
    # ("ee"/"oo" stay double: "feeeet" -> "feet", "smoooth" -> "smooth")
    text = re.sub(r"([A-Za-z])\1{2,}(?=([a-z]?))",
                  lambda m: m[1] * (2 if m[1] in "oO" or (m[1] in "eE" and m[2] not in tuple("aiou")) else 1), text)
    text = re.sub(r"\b(s|l)oo(ve)?\b", r"\1o\2", text)  # "soo" -> "so", "loove" -> "love"
    text = re.sub(r"\brr(?=[a-z])", "r", text)
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def voice_for(speaker: str) -> str:
    if speaker in VOICES:
        return VOICES[speaker]
    return FALLBACK_VOICES[sum(map(ord, speaker)) % len(FALLBACK_VOICES)]


def collect_lines(docs: Path) -> dict[str, tuple[str, str]]:
    def load(name, default):
        p = docs / "data" / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default

    jobs: dict[str, tuple[str, str]] = {}

    def add(en: str, speaker: str):
        text = clean(en or "")
        if re.search(r"[A-Za-z]", text) and not re.match(r"Attitude\s*\[", en):
            jobs.setdefault(line_key(en), (text, voice_for(speaker)))

    for dl in load("recent.json", []) + load("changes.json", {}).get("recent_dialogs", []):
        for ln in dl.get("lines", []):
            add(ln["en"], ln["speaker_en"])
    for cs in load("cutscenes.json", []):
        for ln in cs.get("lines", []):
            add(ln["en"], "Cutscene")
    for q in load("quests.json", []):
        for e in q.get("entries", []):
            add(e["en"], "Narrator")
    return jobs


def fetch_model(name: str) -> Path:
    path = MODEL_DIR / name
    if not path.exists():
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        print(f"[Audio] 음성 모델 다운로드 중 (최초 1회): {name}")
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(MODEL_URL + name, tmp)
        tmp.replace(path)
    return path


def generate_audio(docs: Path = DOCS, force: bool = False) -> None:
    out = docs / "audio"
    jobs = collect_lines(docs)
    have = {p.stem for p in out.glob("*.mp3")} if out.exists() else set()
    todo = [k for k in jobs if force or k not in have]
    if todo and not all(importlib.util.find_spec(m) for m in ("kokoro_onnx", "soundfile")):
        print(f"[Audio] 새 대사 {len(todo)}줄은 브라우저 음성으로 재생됩니다. "
              "AI 음성을 만들려면: pip3 install kokoro-onnx soundfile")
        todo = []
    out.mkdir(parents=True, exist_ok=True)
    if todo:
        import soundfile as sf
        from kokoro_onnx import Kokoro

        kokoro = Kokoro(str(fetch_model(MODEL_FILE)), str(fetch_model(VOICES_FILE)))
        for i, key in enumerate(todo, 1):
            text, voice = jobs[key]
            samples, rate = kokoro.create(text, voice=voice, lang="en-gb" if voice[0] == "b" else "en-us")
            tmp = out / f"{key}.part"
            sf.write(str(tmp), samples, rate, format="MP3", subtype="MPEG_LAYER_III", compression_level=0.6)
            tmp.replace(out / f"{key}.mp3")
            print(f"[Audio] {i}/{len(todo)} {voice}: {text[:50]}", flush=True)
    for p in out.glob("*.mp3"):  # drop clips of dialogs no longer shown
        if p.stem not in jobs:
            p.unlink()
    keys = sorted(p.stem for p in out.glob("*.mp3"))
    (docs / "data" / "audio.json").write_text(json.dumps(keys, separators=(",", ":")), encoding="utf-8")
    print(f"[Audio] 음성 {len(keys)}/{len(jobs)}줄 준비 완료")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="Regenerate every clip")
    generate_audio(force=ap.parse_args().force)
