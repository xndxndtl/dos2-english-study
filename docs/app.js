(() => {
  const LS_THEME = "dos2_theme";
  const LS_FONT = "dos2_font_px";
  const LS_HIDE_KO = "dos2_hide_ko";
  const LS_HIDE_EN = "dos2_hide_en";
  const LS_SPEED = "dos2_tts_speed";
  const LS_REPEAT = "dos2_play_repeat";
  const LS_GAP = "dos2_play_gap";
  const LS_MIN_LINES = "dos2_min_lines";
  const LS_SAVED = "dos2_saved_lines_v1";
  const LS_DONE = "dos2_done_cards_v1";

  const state = {
    meta: null,
    tab: "recent",
    search: "",
    hideKo: localStorage.getItem(LS_HIDE_KO) !== "false", // default true: tap to reveal KO!
    hideEn: localStorage.getItem(LS_HIDE_EN) === "true", // listening mode: tap to reveal EN
    minLines: parseInt(localStorage.getItem(LS_MIN_LINES) || "0", 10), // hide dialogs shorter than this
    playRepeat: parseInt(localStorage.getItem(LS_REPEAT) || "1", 10),
    playGap: localStorage.getItem(LS_GAP) === "true", // pause after each line for shadowing
    audioKeys: new Set(), // lineKey values that have a clip in docs/audio/
    theme: localStorage.getItem(LS_THEME) || "dark",
    fontSize: parseInt(localStorage.getItem(LS_FONT) || "16", 10),
    ttsSpeed: parseFloat(localStorage.getItem(LS_SPEED) || "1.0"),
    questFilter: "all", // all | active | closed
    selectedAreaId: null,
    onlyHitLines: false,
    areaLimit: 25,
    cache: {},
    savedLines: loadJson(LS_SAVED, {}), // key -> {id, speaker, en, ko, source, ts}
    doneCards: loadJson(LS_DONE, {}), // cardId -> true
  };

  const els = {
    main: document.getElementById("appMain"),
    saveBadge: document.getElementById("saveBadge"),
    searchInput: document.getElementById("searchInput"),
    btnClearSearch: document.getElementById("btnClearSearch"),
    subControls: document.getElementById("subControls"),
    btnKoToggle: document.getElementById("btnKoToggle"),
    btnEnToggle: document.getElementById("btnEnToggle"),
    player: document.getElementById("player"),
    playerInfo: document.getElementById("playerInfo"),
    btnPlayPrev: document.getElementById("btnPlayPrev"),
    btnPlayToggle: document.getElementById("btnPlayToggle"),
    btnPlayNext: document.getElementById("btnPlayNext"),
    btnPlayRepeat: document.getElementById("btnPlayRepeat"),
    btnPlayGap: document.getElementById("btnPlayGap"),
    btnPlayStop: document.getElementById("btnPlayStop"),
    btnSpeed: document.getElementById("btnSpeed"),
    btnFontDown: document.getElementById("btnFontDown"),
    btnFontUp: document.getElementById("btnFontUp"),
    btnTheme: document.getElementById("btnTheme"),
    toast: document.getElementById("toast"),
  };

  function loadJson(key, fallback) {
    try {
      return JSON.parse(localStorage.getItem(key) || "null") || fallback;
    } catch {
      return fallback;
    }
  }

  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => els.toast.classList.add("hidden"), 2000);
  }

  function esc(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatInline(str) {
    // Convert *italic* safely after escaping HTML
    return esc(str).replace(/\*([^*]+)\*/g, "<em>$1</em>");
  }

  function fmtTime(sec) {
    if (!sec) return "";
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    return `${String(h).padStart(2, "0")}h ${String(m).padStart(2, "0")}m ${String(s).padStart(2, "0")}s`;
  }

  function applyPrefs() {
    document.documentElement.setAttribute("data-theme", state.theme);
    document.documentElement.style.setProperty("--font-size", `${state.fontSize}px`);
    document.body.classList.toggle("hide-ko", state.hideKo);
    els.btnKoToggle.textContent = state.hideKo ? "한글 숨김" : "한글 표시";
    els.btnKoToggle.classList.toggle("active", state.hideKo);
    document.body.classList.toggle("hide-en", state.hideEn);
    els.btnEnToggle.textContent = state.hideEn ? "영어 숨김" : "영어 표시";
    els.btnEnToggle.classList.toggle("active", state.hideEn);
    els.btnPlayRepeat.textContent = `${state.playRepeat}회`;
    els.btnPlayRepeat.classList.toggle("active", state.playRepeat > 1);
    els.btnPlayGap.classList.toggle("active", state.playGap);
    els.btnTheme.textContent = state.theme === "dark" ? "☀️" : "🌙";
    els.btnSpeed.textContent = `${state.ttsSpeed.toFixed(1)}x`;
  }

  // ---------------- 영어 음성 (AI 음성 파일 우선, 없으면 브라우저 음성) ----------------
  const audio = new Audio(); // one shared element: iOS only unlocks the element that was tapped
  let speakToken = 0;

  function pickVoice() {
    const voices = window.speechSynthesis.getVoices().filter((v) => /^en[-_]/i.test(v.lang));
    const score = (v) =>
      (/natural|premium|enhanced|neural|siri/i.test(v.name) ? 4 : 0) +
      (/google/i.test(v.name) ? 2 : 0) +
      (/^en[-_]GB/i.test(v.lang) ? 1 : 0);
    return voices.sort((x, y) => score(y) - score(x))[0];
  }

  function stopSpeech() {
    speakToken++;
    audio.onended = audio.onerror = null;
    audio.pause();
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    document.querySelectorAll(".mini-btn.speaking").forEach((b) => b.classList.remove("speaking"));
  }

  function speakWithBrowser(text, finish) {
    if (!("speechSynthesis" in window)) {
      showToast("이 브라우저는 음성 읽기를 지원하지 않습니다.");
      return finish(false);
    }
    const clean = text.replace(/\*+/g, "").replace(/\[[^\]]+\]/g, "").trim();
    if (!clean) return finish(true);
    const utter = new SpeechSynthesisUtterance(clean);
    const voice = pickVoice();
    utter.lang = voice ? voice.lang : "en-GB";
    utter.rate = state.ttsSpeed;
    if (voice) utter.voice = voice;
    utter.onend = () => finish(true);
    utter.onerror = () => finish(false);
    speakWithBrowser._utter = utter; // keep a reference or Chrome may drop onend
    window.speechSynthesis.speak(utter);
  }

  // onDone(ok) is called once when the line ends, and never if another line interrupts it.
  function speakEnglish(text, btnEl, onDone) {
    stopSpeech();
    const token = speakToken;
    if (btnEl) btnEl.classList.add("speaking");
    const finish = (ok) => {
      if (token !== speakToken) return;
      speakToken++;
      if (btnEl) btnEl.classList.remove("speaking");
      if (onDone) onDone(ok);
    };
    const key = lineKey(text);
    if (!state.audioKeys.has(key)) return speakWithBrowser(text, finish);
    let fellBack = false;
    const fallback = () => {
      if (fellBack || token !== speakToken) return;
      fellBack = true;
      audio.onended = audio.onerror = null;
      speakWithBrowser(text, finish);
    };
    audio.onended = () => finish(true);
    audio.onerror = fallback;
    audio.src = `audio/${key}.mp3`;
    audio.defaultPlaybackRate = audio.playbackRate = state.ttsSpeed;
    audio.play().catch(fallback);
  }

  // ---------------- 대화 연속 재생 ----------------
  const player = { lines: [], idx: 0, rep: 0, playing: false, timer: null, title: "" };

  function startPlayer(cardEl) {
    const lines = [...cardEl.querySelectorAll(".line-item")].filter(
      (el) => !/^Attitude\s*\[/.test(el.querySelector(".btn-tts").dataset.en)
    );
    if (!lines.length) return;
    stopPlayer();
    cardEl.querySelector(".card-body").classList.remove("hidden");
    Object.assign(player, { lines, idx: 0, rep: 0, playing: true, title: cardEl.querySelector(".card-title").textContent });
    document.body.classList.add("player-open");
    els.player.classList.remove("hidden");
    playCurrent();
  }

  function stopPlayer() {
    clearTimeout(player.timer);
    if (player.lines.length) stopSpeech();
    player.lines.forEach((el) => el.classList.remove("is-playing"));
    Object.assign(player, { lines: [], idx: 0, rep: 0, playing: false });
    document.body.classList.remove("player-open");
    els.player.classList.add("hidden");
  }

  function renderPlayer(waiting) {
    els.btnPlayToggle.textContent = player.playing ? "⏸" : "▶";
    els.btnPlayToggle.setAttribute("aria-label", player.playing ? "일시정지" : "재생");
    const rep = state.playRepeat > 1 ? ` · ${player.rep + 1}/${state.playRepeat}회` : "";
    els.playerInfo.textContent = waiting
      ? "🎤 따라 말해보세요"
      : `${player.idx + 1}/${player.lines.length}${rep} · ${player.title}`;
  }

  function playCurrent() {
    clearTimeout(player.timer);
    const el = player.lines[player.idx];
    if (!el || !el.isConnected) return stopPlayer(); // list was re-rendered (filter, area change)
    player.lines.forEach((x) => x.classList.toggle("is-playing", x === el));
    if (player.rep === 0) el.scrollIntoView({ block: "center", behavior: "smooth" });
    renderPlayer(false);
    const btn = el.querySelector(".btn-tts");
    const started = Date.now();
    speakEnglish(btn.dataset.en, btn, (ok) => {
      if (!ok) {
        player.playing = false;
        showToast("재생이 멈췄습니다. ▶를 눌러 이어가세요.");
        return renderPlayer(false);
      }
      // Shadowing gap is a bit longer than the line itself.
      const wait = state.playGap ? (Date.now() - started) * 1.2 + 800 : 350;
      if (state.playGap) renderPlayer(true);
      player.timer = setTimeout(() => {
        player.rep++;
        if (player.rep >= state.playRepeat) {
          player.rep = 0;
          player.idx++;
        }
        if (player.idx >= player.lines.length) {
          stopPlayer();
          return showToast("대화 재생을 마쳤습니다.");
        }
        playCurrent();
      }, wait);
    });
  }

  function movePlayer(step) {
    if (!player.lines.length) return;
    player.idx = Math.min(player.lines.length - 1, Math.max(0, player.idx + step));
    player.rep = 0;
    player.playing = true;
    playCurrent();
  }

  function pausePlayer() {
    clearTimeout(player.timer);
    stopSpeech();
    player.playing = false;
    renderPlayer(false);
  }

  async function fetchJson(url) {
    if (state.cache[url]) return state.cache[url];
    const res = await fetch(`${url}?v=${Date.now()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.cache[url] = data;
    return data;
  }

  // ---------------- GPT 음성 공부용 복사 ----------------
  const GPT_PROMPT = `아래는 게임 Divinity: Original Sin 2의 대화 대본이야. 나와 영어 음성 공부를 하자.

규칙:
1. 영어 대사를 위에서부터 한 줄씩, 적힌 그대로 읽어. 바꾸거나 요약하거나 건너뛰지 마.
2. 화자 이름은 짧게 말하고, 화자에 맞는 말투로 읽어.
3. 한 줄 읽을 때마다 멈추고 기다려. 내가 따라 말하면 발음과 어색한 점을 한국어로 짧게 짚어줘.
4. "next"라고 하면 다음 줄, "again"이라고 하면 같은 줄을 천천히 다시 읽어.
5. "뜻"이라고 하면 의미와 핵심 표현을 한국어로 설명해줘.
6. (뜻: ...)은 참고용 번역이니 내가 물어볼 때만 말해.

준비되면 1번 줄부터 시작해.`;

  function cleanForGpt(str) {
    return String(str || "")
      .replace(/\*+/g, "")
      .replace(/\[[^\]]+\]/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function buildGptText(dl) {
    const lines = (dl.lines || [])
      .filter((ln) => !/^Attitude\s*\[/.test(ln.en || "")) // 우호도 시스템 메시지 제외
      .map((ln) => ({ speaker: ln.speaker_en, en: cleanForGpt(ln.en), ko: cleanForGpt(ln.ko) }))
      .filter((ln) => ln.en)
      .map((ln, i) => `${i + 1}. ${ln.speaker}: ${ln.en}${ln.ko ? `\n   (뜻: ${ln.ko})` : ""}`);
    return `${GPT_PROMPT}\n\n[대화: ${dl.speaker_en} / ${dl.level_en}]\n\n${lines.join("\n")}`;
  }

  async function copyForGpt(cardId) {
    const data = state.cache["data/recent.json"] || [];
    const dl = data.find((x) => `recent_${x.dialog_id}_${x.timestamp}` === cardId);
    if (!dl) return showToast("대화를 찾지 못했습니다.");
    try {
      await navigator.clipboard.writeText(buildGptText(dl));
      showToast("복사했습니다. ChatGPT에 붙여넣으세요.");
    } catch {
      showToast("복사에 실패했습니다.");
    }
  }

  function lineKey(en) {
    let h = 2166136261;
    for (let i = 0; i < en.length; i++) {
      h ^= en.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return `L${(h >>> 0).toString(36)}`;
  }

  function toggleStar(id, speaker, en, ko, source, btnEl) {
    if (state.savedLines[id]) {
      delete state.savedLines[id];
      btnEl.classList.remove("starred");
      btnEl.textContent = "☆";
      showToast("단어장에서 제거했습니다.");
    } else {
      state.savedLines[id] = { id, speaker, en, ko, source, ts: Date.now() };
      btnEl.classList.add("starred");
      btnEl.textContent = "★";
      showToast("⭐ 단어장에 저장했습니다.");
    }
    localStorage.setItem(LS_SAVED, JSON.stringify(state.savedLines));
    if (state.tab === "saved") renderCurrentTab();
  }

  function toggleDone(cardId, cardEl, btnEl) {
    if (state.doneCards[cardId]) {
      delete state.doneCards[cardId];
      cardEl.classList.remove("is-done");
      btnEl.classList.remove("active");
      btnEl.textContent = "읽음";
    } else {
      state.doneCards[cardId] = true;
      cardEl.classList.add("is-done");
      btnEl.classList.add("active");
      btnEl.textContent = "✓ 완료";
    }
    localStorage.setItem(LS_DONE, JSON.stringify(state.doneCards));
  }

  function renderLineHtml({ speaker, en, ko, isChoice = false, depth = 0, isHit = false, source = "" }) {
    const id = lineKey(en);
    const starred = !!state.savedLines[id];
    const indentCls = depth > 0 ? `indent-${Math.min(depth, 3)}` : "";
    const choiceCls = isChoice ? "is-choice" : "";
    const hitHtml = isHit ? `<span class="hit-badge" title="세이브에서 트리거된 분기">★</span>` : "";

    return `
      <div class="line-item ${choiceCls} ${indentCls}" data-line-id="${id}">
        <div class="line-top">
          <span class="speaker">${esc(speaker)}${hitHtml}</span>
          <div class="line-btns">
            <button class="mini-btn btn-tts" data-en="${esc(en)}" title="영어 발음 듣기">🔊</button>
            <button class="mini-btn btn-star ${starred ? "starred" : ""}"
              data-id="${id}" data-speaker="${esc(speaker)}" data-en="${esc(en)}"
              data-ko="${esc(ko)}" data-source="${esc(source)}" title="단어장 저장">${starred ? "★" : "☆"}</button>
          </div>
        </div>
        <div class="en-text">${formatInline(en)}</div>
        <div class="en-hint">터치하면 영어 보기</div>
        ${ko ? `<div class="ko-text">${formatInline(ko)}</div><div class="ko-hint">터치하면 한글 번역 보기</div>` : ""}
      </div>
    `;
  }

  // ---------------- 대화 길이 필터 ----------------
  const MIN_LINE_STEPS = [0, 5, 10, 15];

  // Length of the whole dialog, without "Attitude [1]" system messages.
  function dialogLength(lines) {
    return (lines || []).filter((ln) => !/^Attitude\s*\[/.test(ln.en || "")).length;
  }

  function lengthChipsHtml(lengths) {
    return MIN_LINE_STEPS.map((min) => {
      const n = lengths.filter((len) => len >= min).length;
      const on = state.minLines === min;
      return `<button class="chip ${on ? "active" : ""}" data-min-lines="${min}" aria-pressed="${on}">${min ? `${min}줄+` : "전체"} ${n}</button>`;
    }).join("");
  }

  function bindLengthChips(rerender) {
    els.subControls.querySelectorAll("[data-min-lines]").forEach((btn) => {
      btn.onclick = () => {
        state.minLines = parseInt(btn.dataset.minLines, 10);
        localStorage.setItem(LS_MIN_LINES, String(state.minLines));
        state.areaLimit = 25;
        stopPlayer();
        rerender();
        window.scrollTo({ top: 0, behavior: "instant" });
      };
    });
  }

  function renderCard({ cardId, title, meta, bodyHtml, openByDefault = false, gptCopy = false }) {
    const done = !!state.doneCards[cardId];
    return `
      <section class="card ${done ? "is-done" : ""}" data-card-id="${esc(cardId)}">
        <div class="card-header">
          <div class="card-title-wrap">
            <h2 class="card-title">${esc(title)}</h2>
            ${meta ? `<div class="card-meta">${esc(meta)}</div>` : ""}
          </div>
          <div class="card-tools">
            <button class="done-btn play-all-btn" title="대화 전체 이어서 듣기">▶ 연속</button>
            ${gptCopy ? `<button class="done-btn gpt-copy-btn" data-gpt-id="${esc(cardId)}" title="GPT 음성 공부용으로 대화 전체 복사">📋 GPT용</button>` : ""}
            <button class="done-btn ${done ? "active" : ""}" data-done-id="${esc(cardId)}">${done ? "✓ 완료" : "읽음"}</button>
          </div>
        </div>
        <div class="card-body ${openByDefault ? "" : "hidden"}">
          ${bodyHtml}
        </div>
      </section>
    `;
  }

  function matchesQuery(q, ...fields) {
    if (!q) return true;
    const low = q.toLowerCase();
    return fields.some((f) => String(f || "").toLowerCase().includes(low));
  }

  // ---------------- TAB RENDERERS ----------------

  async function renderRecent() {
    const data = await fetchJson("data/recent.json");
    els.subControls.classList.remove("hidden");
    els.subControls.innerHTML = lengthChipsHtml(data.map((dl) => dialogLength(dl.lines)));
    bindLengthChips(renderRecent);
    const q = state.search.trim();
    let html = `
      <div class="summary-banner">
        <strong>최근 대화 ${data.length}건</strong> (최신순) · 제목을 터치하면 대화가 펼쳐집니다. 위 버튼으로 긴 대화만 골라볼 수 있습니다.
      </div>
    `;
    let count = 0;
    data.forEach((dl) => {
      if (dialogLength(dl.lines) < state.minLines) return;
      const sp = dl.speaker_ko && dl.speaker_ko !== dl.speaker_en ? `${dl.speaker_en} (${dl.speaker_ko})` : dl.speaker_en;
      const lvl = dl.level_ko ? `${dl.level_en} (${dl.level_ko})` : dl.level_en;
      const lines = (dl.lines || []).filter((ln) =>
        matchesQuery(q, sp, lvl, ln.speaker_en, ln.speaker_ko, ln.en, ln.ko)
      );
      if (!lines.length) return;
      count++;
      const bodyHtml = lines
        .map((ln) => {
          const lsp = ln.speaker_ko && ln.speaker_ko !== ln.speaker_en ? `${ln.speaker_en} (${ln.speaker_ko})` : ln.speaker_en;
          return renderLineHtml({
            speaker: lsp + (ln.is_player ? " (Player)" : ""),
            en: ln.en,
            ko: ln.ko,
            isChoice: ln.is_player,
            source: `최근 대화: ${sp}`,
          });
        })
        .join("");
      html += renderCard({
        cardId: `recent_${dl.dialog_id}_${dl.timestamp}`,
        title: `${sp}`,
        meta: `${lvl} · ${fmtTime(dl.timestamp)} · ${lines.length}줄`,
        bodyHtml,
        openByDefault: !!q, // cards start folded; search results open to show the match
        gptCopy: true,
      });
    });
    if (!count) html += `<div class="empty-box">조건에 맞는 대화가 없습니다.</div>`;
    els.main.innerHTML = html;
  }

  async function renderChanges() {
    const ch = await fetchJson("data/changes.json");
    const lengths = [
      ...(ch.recent_dialogs || []).map((dl) => dialogLength(dl.lines)),
      ...(ch.triggered_dialogs || []).map((d) => dialogLength(d.entries)),
    ];
    els.subControls.classList.toggle("hidden", !lengths.length);
    els.subControls.innerHTML = lengthChipsHtml(lengths);
    bindLengthChips(renderChanges);
    const q = state.search.trim();
    const nRec = (ch.recent_dialogs || []).length;
    const nQ = (ch.quest_updates || []).reduce((acc, x) => acc + (x.added || []).length, 0);
    const nDlg = (ch.triggered_dialogs || []).length;

    let html = `
      <div class="summary-banner">
        <strong>최근 업데이트 변경분</strong><br/>
        기준 세이브: <strong>${esc(ch.save_name || state.meta.save_name)}</strong>
        ${ch.prev_save_name ? ` (직전: ${esc(ch.prev_save_name)})` : ""}<br/>
        신규 대화 로그 <strong>${nRec}건</strong> · 퀘스트 업데이트 <strong>${nQ}건</strong> · 신규 매칭 대화 <strong>${nDlg}개</strong>
      </div>
    `;

    if (!nRec && !nQ && !nDlg) {
      html += `<div class="empty-box">직전 동기화 대비 새로 추가된 항목이 없습니다.<br/>게임을 더 진행한 뒤 <code>update_save_progress.py</code>를 실행해 주세요.</div>`;
      els.main.innerHTML = html;
      return;
    }

    if (nRec) {
      ch.recent_dialogs.forEach((dl) => {
        if (dialogLength(dl.lines) < state.minLines) return;
        const sp = dl.speaker_ko && dl.speaker_ko !== dl.speaker_en ? `${dl.speaker_en} (${dl.speaker_ko})` : dl.speaker_en;
        const lines = (dl.lines || []).filter((ln) => matchesQuery(q, sp, ln.speaker_en, ln.en, ln.ko));
        if (!lines.length) return;
        const bodyHtml = lines
          .map((ln) => {
            const lsp = ln.speaker_ko && ln.speaker_ko !== ln.speaker_en ? `${ln.speaker_en} (${ln.speaker_ko})` : ln.speaker_en;
            return renderLineHtml({ speaker: lsp, en: ln.en, ko: ln.ko, isChoice: ln.is_player, source: `신규 대화: ${sp}` });
          })
          .join("");
        html += renderCard({
          cardId: `chg_rec_${dl.dialog_id}_${dl.timestamp}`,
          title: `💬 [신규 대화] ${sp}`,
          meta: `${fmtTime(dl.timestamp)} · ${lines.length}줄`,
          bodyHtml,
          openByDefault: !!q,
        });
      });
    }

    if (nQ) {
      ch.quest_updates.forEach((qu) => {
        const t = qu.title_ko && qu.title_ko !== qu.title_en ? `${qu.title_en} (${qu.title_ko})` : qu.title_en;
        const added = (qu.added || []).filter((st) => matchesQuery(q, t, st.en, st.ko));
        if (!added.length) return;
        const bodyHtml = added
          .map((st) => renderLineHtml({ speaker: fmtTime(st.timestamp), en: st.en, ko: st.ko, source: `퀘스트: ${t}` }))
          .join("");
        html += renderCard({
          cardId: `chg_q_${qu.quest_id}`,
          title: `📜 [신규 퀘스트] ${t}`,
          meta: `${added.length}개 저널 업데이트`,
          bodyHtml,
          openByDefault: !!q,
        });
      });
    }

    if (nDlg) {
      ch.triggered_dialogs.forEach((d) => {
        if (dialogLength(d.entries) < state.minLines) return;
        const entries = (d.entries || []).filter((e) => matchesQuery(q, d.title, d.stem, e.s, e.en, e.ko));
        if (!entries.length) return;
        const bodyHtml = entries
          .map((e) =>
            renderLineHtml({
              speaker: e.c ? "Player (선택지)" : e.s,
              en: e.en,
              ko: e.ko,
              isChoice: !!e.c,
              depth: e.d,
              isHit: !!e.h,
              source: `신규 대본: ${d.title}`,
            })
          )
          .join("");
        html += renderCard({
          cardId: `chg_dlg_${d.stem}`,
          title: `🗺️ [신규 대본] ${d.title}`,
          meta: `${d.stem} · ${entries.length}줄`,
          bodyHtml,
          openByDefault: !!q,
        });
      });
    }

    els.main.innerHTML = html;
  }

  async function renderQuests() {
    els.subControls.classList.remove("hidden");
    els.subControls.innerHTML = `
      <button class="chip ${state.questFilter === "all" ? "active" : ""}" data-qf="all">전체</button>
      <button class="chip ${state.questFilter === "active" ? "active" : ""}" data-qf="active">🔵 진행 중</button>
      <button class="chip ${state.questFilter === "closed" ? "active" : ""}" data-qf="closed">✅ 완료</button>
    `;
    els.subControls.querySelectorAll("[data-qf]").forEach((btn) => {
      btn.onclick = () => {
        state.questFilter = btn.dataset.qf;
        renderQuests();
      };
    });

    const quests = await fetchJson("data/quests.json");
    const q = state.search.trim();
    const filtered = quests.filter((item) => {
      if (state.questFilter === "active" && item.closed) return false;
      if (state.questFilter === "closed" && !item.closed) return false;
      return true;
    });

    let html = `<div class="summary-banner"><strong>내 퀘스트 저널 (${filtered.length}개)</strong> · 프롤로그부터 시간순 정렬</div>`;
    let count = 0;
    filtered.forEach((item) => {
      const title = item.title_ko && item.title_ko !== item.title_en ? `${item.title_en} (${item.title_ko})` : item.title_en;
      const entries = (item.entries || []).filter((e) => matchesQuery(q, title, item.category_en, item.category_ko, e.en, e.ko));
      if (!entries.length) return;
      count++;
      const status = item.closed ? "✅ 완료" : "🔵 진행 중";
      const cat = item.category_ko || item.category_en;
      const bodyHtml = entries
        .map((e) => renderLineHtml({ speaker: fmtTime(e.timestamp), en: e.en, ko: e.ko, source: `퀘스트: ${title}` }))
        .join("");
      html += renderCard({
        cardId: `quest_${item.quest_id}`,
        title,
        meta: `${status} · ${cat} · ${entries.length}개 기록`,
        bodyHtml,
        openByDefault: !!q,
      });
    });
    if (!count) html += `<div class="empty-box">조건에 맞는 퀘스트가 없습니다.</div>`;
    els.main.innerHTML = html;
  }

  async function renderAreas() {
    const areas = state.meta.areas || [];
    if (!state.selectedAreaId) {
      els.subControls.classList.add("hidden");
      let html = `
        <div class="summary-banner">
          <strong>실제 플레이 기록 매칭 지역 대사</strong> (${state.meta.counts.triggered_dialogs}개 대화)<br/>
          지역을 선택하면 해당 지역의 영한 대조 대본을 불러옵니다.
        </div>
        <div class="area-list">
      `;
      areas.forEach((a) => {
        html += `
          <div class="area-card" data-area-id="${esc(a.id)}">
            <div>
              <div class="area-name">${esc(a.title)}</div>
              <div class="area-stat">대화 ${a.dialogs}개 · 총 ${a.lines.toLocaleString()}줄 (★ 매칭 분기 ${a.hit_lines}줄)</div>
            </div>
            <span>›</span>
          </div>
        `;
      });
      html += `</div>`;
      els.main.innerHTML = html;
      els.main.querySelectorAll(".area-card").forEach((el) => {
        el.onclick = () => {
          state.selectedAreaId = el.dataset.areaId;
          state.areaLimit = 25;
          renderAreas();
          window.scrollTo({ top: 0, behavior: "instant" });
        };
      });
      return;
    }

    const areaMeta = areas.find((a) => a.id === state.selectedAreaId) || areas[0];
    els.subControls.classList.remove("hidden");
    els.subControls.innerHTML = `
      <button class="chip" id="btnBackAreas">← 지역 목록</button>
      <select class="select-box" id="areaSelect">
        ${areas.map((a) => `<option value="${esc(a.id)}" ${a.id === areaMeta.id ? "selected" : ""}>${esc(a.title)} (${a.dialogs})</option>`).join("")}
      </select>
      <button class="chip ${state.onlyHitLines ? "active" : ""}" id="btnOnlyHit">★ 트리거 대사만</button>
      <div class="chip-row" id="areaLengthChips"></div>
    `;
    document.getElementById("btnBackAreas").onclick = () => {
      state.selectedAreaId = null;
      renderAreas();
    };
    document.getElementById("areaSelect").onchange = (e) => {
      state.selectedAreaId = e.target.value;
      state.areaLimit = 25;
      renderAreas();
      window.scrollTo({ top: 0, behavior: "instant" });
    };
    document.getElementById("btnOnlyHit").onclick = () => {
      state.onlyHitLines = !state.onlyHitLines;
      renderAreas();
    };

    els.main.innerHTML = `<div class="loading-box">${esc(areaMeta.title)} 대사를 불러오는 중...</div>`;
    const areaData = await fetchJson(areaMeta.file);
    const lengthChips = document.getElementById("areaLengthChips");
    if (!lengthChips) return; // left this area while it was loading
    lengthChips.innerHTML = lengthChipsHtml(areaData.dialogs.map((d) => dialogLength(d.entries)));
    bindLengthChips(renderAreas);
    const q = state.search.trim();

    const matchedDlgs = [];
    for (const d of areaData.dialogs) {
      if (dialogLength(d.entries) < state.minLines) continue;
      let entries = d.entries;
      if (state.onlyHitLines) {
        entries = entries.filter((e) => e.h);
      }
      if (q) {
        const titleHit = matchesQuery(q, d.title, d.stem);
        if (!titleHit) {
          entries = entries.filter((e) => matchesQuery(q, e.s, e.en, e.ko));
        }
      }
      if (entries.length) matchedDlgs.push({ ...d, entries });
    }

    let html = `
      <div class="summary-banner">
        <strong>${esc(areaMeta.title)}</strong> · 표시 중인 대화 <strong>${matchedDlgs.length}개</strong>
        ${state.onlyHitLines ? " (★ 세이브 트리거 대사만 필터링)" : ""}
      </div>
    `;

    const slice = matchedDlgs.slice(0, state.areaLimit);
    slice.forEach((d) => {
      const bodyHtml = d.entries
        .map((e) =>
          renderLineHtml({
            speaker: e.c ? "Player (선택지)" : e.s,
            en: e.en,
            ko: e.ko,
            isChoice: !!e.c,
            depth: e.d,
            isHit: !!e.h,
            source: `${areaMeta.title} · ${d.title}`,
          })
        )
        .join("");
      html += renderCard({
        cardId: `area_${d.stem}`,
        title: d.title,
        meta: `${d.stem} · ${d.entries.length}줄 · 매칭 플래그 ${d.flags.length}개`,
        bodyHtml,
        openByDefault: !!q,
      });
    });

    if (matchedDlgs.length > state.areaLimit) {
      html += `<button class="load-more-btn" id="btnLoadMore">더 보기 (${matchedDlgs.length - state.areaLimit}개 남음)</button>`;
    }
    if (!matchedDlgs.length) {
      html += `<div class="empty-box">조건에 맞는 대사가 없습니다.</div>`;
    }

    els.main.innerHTML = html;
    const moreBtn = document.getElementById("btnLoadMore");
    if (moreBtn) {
      moreBtn.onclick = () => {
        state.areaLimit += 30;
        renderAreas();
      };
    }
  }

  async function renderCutscenes() {
    els.subControls.classList.add("hidden");
    const list = await fetchJson("data/cutscenes.json");
    const q = state.search.trim();
    let html = `<div class="summary-banner"><strong>시나리오 컷신 & 오리진 인트로</strong> (${list.length}편, Act 2까지)</div>`;
    let count = 0;
    list.forEach((cs, idx) => {
      const lines = (cs.lines || []).filter((ln) => matchesQuery(q, cs.title, ln.en, ln.ko));
      if (!lines.length) return;
      count++;
      const bodyHtml = lines
        .map((ln) => renderLineHtml({ speaker: `#${ln.num}`, en: ln.en, ko: ln.ko, source: `컷신: ${cs.title}` }))
        .join("");
      html += renderCard({
        cardId: `cs_${idx}`,
        title: cs.title,
        meta: `${lines.length}줄`,
        bodyHtml,
        openByDefault: !!q,
      });
    });
    if (!count) html += `<div class="empty-box">검색 결과가 없습니다.</div>`;
    els.main.innerHTML = html;
  }

  async function renderSaved() {
    const items = Object.values(state.savedLines).sort((a, b) => (b.ts || 0) - (a.ts || 0));
    els.subControls.classList.remove("hidden");
    els.subControls.innerHTML = `
      <button class="chip active" id="btnCopySaved">📋 텍스트 복사</button>
      <button class="chip" id="btnExportCsv">⬇️ Anki CSV 다운로드</button>
    `;
    document.getElementById("btnCopySaved").onclick = async () => {
      if (!items.length) return showToast("저장된 문장이 없습니다.");
      const txt = items.map((x) => `${x.en}\n→ ${x.ko}\n(${x.source})`).join("\n\n");
      try {
        await navigator.clipboard.writeText(txt);
        showToast(`${items.length}개 문장을 클립보드에 복사했습니다.`);
      } catch {
        showToast("복사에 실패했습니다.");
      }
    };
    document.getElementById("btnExportCsv").onclick = () => {
      if (!items.length) return showToast("저장된 문장이 없습니다.");
      const csvEsc = (s) => `"${String(s || "").replace(/"/g, '""')}"`;
      const rows = ["English,Korean,Speaker,Source", ...items.map((x) => [x.en, x.ko, x.speaker, x.source].map(csvEsc).join(","))];
      const blob = new Blob(["\uFEFF" + rows.join("\n")], { type: "text/csv;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "dos2_english_vocab.csv";
      a.click();
      showToast("Anki용 CSV를 다운로드했습니다.");
    };

    const q = state.search.trim();
    const filtered = items.filter((x) => matchesQuery(q, x.speaker, x.en, x.ko, x.source));
    let html = `<div class="summary-banner"><strong>⭐ 내 단어장 / 즐겨찾기 (${filtered.length}개)</strong> · 이 기기 브라우저에 자동 저장됩니다.</div>`;
    if (!filtered.length) {
      html += `<div class="empty-box">아직 저장한 문장이 없습니다.<br/>공부하고 싶은 영어 문장의 <strong>☆</strong> 버튼을 눌러 모아보세요!</div>`;
    } else {
      const bodyHtml = filtered
        .map((x) => renderLineHtml({ speaker: `${x.speaker} · ${x.source}`, en: x.en, ko: x.ko, source: x.source }))
        .join("");
      html += `<section class="card"><div class="card-body">${bodyHtml}</div></section>`;
    }
    els.main.innerHTML = html;
  }

  async function renderCurrentTab() {
    stopPlayer(); // the lines being played are about to be re-rendered
    try {
      if (state.tab === "recent") await renderRecent();
      else if (state.tab === "changes") await renderChanges();
      else if (state.tab === "quests") await renderQuests();
      else if (state.tab === "areas") await renderAreas();
      else if (state.tab === "cutscenes") await renderCutscenes();
      else if (state.tab === "saved") await renderSaved();
    } catch (err) {
      els.main.innerHTML = `<div class="empty-box">데이터를 불러오지 못했습니다: ${esc(err.message)}</div>`;
    }
  }

  // Event Delegation on Main Content
  els.main.addEventListener("click", (e) => {
    const ttsBtn = e.target.closest(".btn-tts");
    if (ttsBtn) {
      e.stopPropagation();
      if (player.lines.length) stopPlayer();
      speakEnglish(ttsBtn.dataset.en, ttsBtn);
      return;
    }

    const starBtn = e.target.closest(".btn-star");
    if (starBtn) {
      e.stopPropagation();
      toggleStar(
        starBtn.dataset.id,
        starBtn.dataset.speaker,
        starBtn.dataset.en,
        starBtn.dataset.ko,
        starBtn.dataset.source,
        starBtn
      );
      return;
    }

    const playBtn = e.target.closest(".play-all-btn");
    if (playBtn) {
      e.stopPropagation();
      startPlayer(playBtn.closest(".card"));
      return;
    }

    const gptBtn = e.target.closest(".gpt-copy-btn");
    if (gptBtn) {
      e.stopPropagation();
      copyForGpt(gptBtn.dataset.gptId);
      return;
    }

    const doneBtn = e.target.closest(".done-btn");
    if (doneBtn) {
      e.stopPropagation();
      const card = doneBtn.closest(".card");
      toggleDone(doneBtn.dataset.doneId, card, doneBtn);
      return;
    }

    const header = e.target.closest(".card-header");
    if (header) {
      const body = header.nextElementSibling;
      if (body) body.classList.toggle("hidden");
      return;
    }

    const line = e.target.closest(".line-item");
    if (!line) return;
    // Hidden parts open one tap at a time (English, then Korean); the next tap hides them again.
    const steps = [];
    if (state.hideEn) steps.push("revealed-en");
    if (state.hideKo && line.querySelector(".ko-text")) steps.push("revealed");
    const nextStep = steps.find((c) => !line.classList.contains(c));
    if (nextStep) line.classList.add(nextStep);
    else line.classList.remove(...steps);
  });

  // Topbar controls
  els.btnKoToggle.onclick = () => {
    state.hideKo = !state.hideKo;
    localStorage.setItem(LS_HIDE_KO, String(state.hideKo));
    document.querySelectorAll(".line-item.revealed").forEach((el) => el.classList.remove("revealed"));
    applyPrefs();
  };

  els.btnEnToggle.onclick = () => {
    state.hideEn = !state.hideEn;
    localStorage.setItem(LS_HIDE_EN, String(state.hideEn));
    document.querySelectorAll(".line-item.revealed-en").forEach((el) => el.classList.remove("revealed-en"));
    applyPrefs();
  };

  // Player bar
  els.btnPlayPrev.onclick = () => movePlayer(-1);
  els.btnPlayNext.onclick = () => movePlayer(1);
  els.btnPlayStop.onclick = stopPlayer;
  els.btnPlayToggle.onclick = () => (player.playing ? pausePlayer() : movePlayer(0));
  els.btnPlayRepeat.onclick = () => {
    state.playRepeat = (state.playRepeat % 3) + 1;
    localStorage.setItem(LS_REPEAT, String(state.playRepeat));
    applyPrefs();
  };
  els.btnPlayGap.onclick = () => {
    state.playGap = !state.playGap;
    localStorage.setItem(LS_GAP, String(state.playGap));
    applyPrefs();
    showToast(state.playGap ? "한 줄마다 따라 말할 시간을 둡니다." : "쉬지 않고 이어서 재생합니다.");
  };

  els.btnSpeed.onclick = () => {
    const speeds = [0.8, 0.9, 1.0, 1.15];
    const next = speeds[(speeds.indexOf(state.ttsSpeed) + 1) % speeds.length];
    state.ttsSpeed = next;
    localStorage.setItem(LS_SPEED, String(next));
    audio.playbackRate = next;
    applyPrefs();
    showToast(`영어 읽기 속도: ${next.toFixed(2).replace(/\.00$/, ".0")}x`);
  };

  els.btnFontDown.onclick = () => {
    state.fontSize = Math.max(13, state.fontSize - 1);
    localStorage.setItem(LS_FONT, String(state.fontSize));
    applyPrefs();
  };

  els.btnFontUp.onclick = () => {
    state.fontSize = Math.min(22, state.fontSize + 1);
    localStorage.setItem(LS_FONT, String(state.fontSize));
    applyPrefs();
  };

  els.btnTheme.onclick = () => {
    state.theme = state.theme === "dark" ? "light" : "dark";
    localStorage.setItem(LS_THEME, state.theme);
    applyPrefs();
  };

  let searchTimer = null;
  els.searchInput.addEventListener("input", () => {
    state.search = els.searchInput.value;
    els.btnClearSearch.classList.toggle("hidden", !state.search);
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => renderCurrentTab(), 160);
  });

  els.btnClearSearch.onclick = () => {
    els.searchInput.value = "";
    state.search = "";
    els.btnClearSearch.classList.add("hidden");
    renderCurrentTab();
  };

  // Bottom navigation
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.tab = btn.dataset.tab;
      renderCurrentTab();
      window.scrollTo({ top: 0, behavior: "instant" });
    };
  });

  // Boot
  async function init() {
    applyPrefs();
    try {
      state.meta = await fetchJson("data/meta.json");
      els.saveBadge.textContent = `${state.meta.save_name} · ${state.meta.playtime_str || state.meta.synced_at}`;
      state.audioKeys = new Set(await fetchJson("data/audio.json").catch(() => []));
      await renderCurrentTab();
    } catch (err) {
      els.main.innerHTML = `<div class="empty-box">초기화 오류: ${esc(err.message)}</div>`;
    }
  }

  init();
})();
