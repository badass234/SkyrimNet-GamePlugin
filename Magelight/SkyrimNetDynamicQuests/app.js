(function () {
  const PROXY_BASE = "http://127.0.0.1:9002";
  const SCALE_STORAGE_KEY = "skynet_mw_ui_scale";
  const MIN_SCALE = 0.7;
  const MAX_SCALE = 1.5;
  const SCALE_STEP = 0.1;

  let userScale = 1.0;
  try {
    const saved = parseFloat(window.localStorage.getItem(SCALE_STORAGE_KEY) || "1.0");
    if (Number.isFinite(saved)) {
      userScale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, Math.round(saved * 10) / 10));
    }
  } catch (e) {}

  function applyUiScale() {
    const w = window.innerWidth || 1920;
    const h = window.innerHeight || 1080;
    const baseScale = Math.min(w / 1920, h / 1080);
    const rootPx = Math.max(12, Math.min(48, 16 * baseScale * userScale));
    document.documentElement.style.fontSize = rootPx.toFixed(2) + "px";
    const lbl = document.getElementById("scale-reset");
    if (lbl) {
      lbl.textContent = Math.round(userScale * 100) + "%";
    }
  }

  function setUserScale(nextVal) {
    userScale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, Math.round(nextVal * 10) / 10));
    try {
      window.localStorage.setItem(SCALE_STORAGE_KEY, String(userScale));
    } catch (e) {}
    applyUiScale();
  }

  applyUiScale();
  window.addEventListener("resize", applyUiScale);

  const CATEGORY_ORDER = ["say", "learn", "rumors", "work", "conflict"];
  const state = {
    open: false,
    sessionId: 0,
    speaker: "Собеседник",
    speakerUuid: "",
    location: "",
    questTitle: "Свободная сцена",
    factions: [],
    inCombat: false,
    playerGold: 0,
    playerSpeech: 15,
    vanillaTopics: [],
    transcript: [],
    optimisticTurns: [],
    categories: { say: [], learn: [], rumors: [], work: [], conflict: [] },
    highlightTerms: [],
    activeTab: "say",
    conflictDetected: false,
    conflictForced: false,
    isRecording: false,
    latestEventId: 0,
    pollTimer: null,
    refreshPending: false,
  };

  function safeParse(raw) {
    if (typeof raw === "string") {
      return JSON.parse(raw);
    }
    return raw || {};
  }

  function sendBridge(name, payload) {
    const str = payload == null ? "" : String(payload);
    if (typeof window[name] === "function") {
      window[name](str);
    } else if (window.magelight && typeof window.magelight.send === "function") {
      window.magelight.send(name, str);
    }
  }

  function setVoiceBadge(mode, text) {
    const el = document.getElementById("voice-badge");
    if (!el) return;
    el.className = "mw-voice-badge " + (mode || "state-idle");
    el.textContent = text;
  }

  function pillClassForTurn(turn) {
    const sub = String(turn.sublabel || "").toLowerCase();
    const cat = String(turn.category || "say").toLowerCase();
    if (sub === "флирт") return "cat-flirt";
    if (sub === "дружеское") return "cat-friendly";
    if (cat === "learn") return "cat-learn";
    if (cat === "rumors") return "cat-rumors";
    if (cat === "work") return "cat-work";
    if (cat === "conflict") return "cat-conflict";
    return "cat-say";
  }

  function escapeRegExp(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function renderHighlightedText(container, text) {
    const raw = String(text || "");
    const terms = (state.highlightTerms || []).filter((t) => t && t.term && t.term.length >= 3);
    if (!terms.length) {
      container.textContent = raw;
      return;
    }

    const sorted = terms.slice().sort((a, b) => b.term.length - a.term.length);
    const byLower = new Map();
    const parts = [];
    for (const item of sorted) {
      const low = item.term.toLowerCase();
      if (!byLower.has(low)) {
        byLower.set(low, item);
        parts.push(escapeRegExp(item.term));
      }
    }
    if (!parts.length) {
      container.textContent = raw;
      return;
    }

    const rx = new RegExp("(^|[^А-Яа-яЁёA-Za-z0-9_'-])(" + parts.join("|") + ")(?=$|[^А-Яа-яЁёA-Za-z0-9_'-])", "gi");
    let lastIdx = 0;
    let match;
    while ((match = rx.exec(raw)) !== null) {
      const lead = match[1] || "";
      const matchedStr = match[2];
      const termStart = match.index + lead.length;
      if (termStart > lastIdx) {
        container.appendChild(document.createTextNode(raw.slice(lastIdx, termStart)));
      }
      const info = byLower.get(matchedStr.toLowerCase());
      if (info) {
        const link = document.createElement("button");
        link.type = "button";
        link.className = "mw-link";
        link.textContent = matchedStr;
        link.title = info.line || ("Узнать: " + info.label);
        link.addEventListener("click", () =>
          handleTagClick(info.category || "say", info.label, info.line, 0, info.category || "say", info.tag_id || "")
        );
        container.appendChild(link);
      } else {
        container.appendChild(document.createTextNode(matchedStr));
      }
      lastIdx = termStart + matchedStr.length;
    }
    if (lastIdx < raw.length) {
      container.appendChild(document.createTextNode(raw.slice(lastIdx)));
    }
  }

  function renderHeader() {
    document.getElementById("npc-name").textContent = state.speaker || "Собеседник";
    const metaParts = [];
    if (state.location) metaParts.push(state.location);
    if (state.factions && state.factions.length) metaParts.push(state.factions.join(", "));
    if (state.questTitle && state.questTitle !== "Свободная сцена") metaParts.push(state.questTitle);
    document.getElementById("npc-meta").textContent = metaParts.join(" • ") || "Скайрим";

    const conflictBtn = document.getElementById("conflict-toggle");
    if (conflictBtn) {
      conflictBtn.classList.toggle("active", Boolean(state.conflictDetected || state.conflictForced));
    }
  }

  function renderVanillaTopics() {
    const listEl = document.getElementById("vanilla-topics");
    listEl.innerHTML = "";
    const topics = state.vanillaTopics || [];
    if (!topics.length) {
      const emp = document.createElement("div");
      emp.className = "mw-empty";
      emp.textContent = "Нет стандартных веток — говори голосом или выбирай теги ниже.";
      listEl.appendChild(emp);
      return;
    }

    topics.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mw-vanilla-item" + (item.n === false ? " read" : "");
      btn.textContent = item.t || "";
      btn.addEventListener("click", () => {
        stopPolling();
        hidePanel();
        sendBridge("pickVanillaTopic", String(item.i));
      });
      listEl.appendChild(btn);
    });
  }

  function renderTranscript() {
    const logEl = document.getElementById("transcript-log");
    logEl.innerHTML = "";

    const merged = (state.transcript || []).slice();
    const seenTexts = new Set(merged.map((t) => String(t.text || "").trim().toLowerCase()));
    for (const opt of state.optimisticTurns || []) {
      const norm = String(opt.text || "").trim().toLowerCase();
      if (norm && !seenTexts.has(norm)) {
        merged.push(opt);
      }
    }

    if (!merged.length) {
      const emp = document.createElement("div");
      emp.className = "mw-empty";
      emp.textContent = "Разговор только начинается. Нажми F4 и скажи что-нибудь голосом, или выбери тему справа.";
      logEl.appendChild(emp);
      return;
    }

    merged.forEach((t) => {
      const row = document.createElement("div");
      row.className = "mw-turn " + (t.role === "player" ? "role-player" : "role-npc");

      const head = document.createElement("div");
      head.className = "mw-turn-head";

      const spk = document.createElement("span");
      spk.className = "mw-turn-speaker";
      spk.textContent = t.speaker || (t.role === "player" ? "Вы" : state.speaker);

      const pill = document.createElement("span");
      pill.className = "mw-cat-pill " + pillClassForTurn(t);
      pill.textContent = t.sublabel || (t.role === "player" ? "Сказать" : "Ответ");

      head.appendChild(spk);
      head.appendChild(pill);

      const body = document.createElement("div");
      body.className = "mw-turn-body";
      if (t.role === "npc") {
        renderHighlightedText(body, t.text);
      } else {
        body.textContent = t.text || "";
      }

      row.appendChild(head);
      row.appendChild(body);
      logEl.appendChild(row);
    });

    logEl.scrollTop = logEl.scrollHeight;
  }

  function renderTabsAndChoices() {
    const showConflict = Boolean(state.conflictDetected || state.conflictForced);
    const tabsEl = document.getElementById("category-tabs");
    const tabButtons = tabsEl.querySelectorAll(".mw-tab");

    tabButtons.forEach((btn) => {
      const cat = btn.getAttribute("data-cat");
      if (cat === "conflict") {
        btn.classList.toggle("hidden", !showConflict);
      }
      const items = (state.categories && state.categories[cat]) || [];
      const cntEl = document.getElementById("cnt-" + cat);
      if (cntEl) cntEl.textContent = String(items.length);
      btn.classList.toggle("active", cat === state.activeTab);
    });

    if (state.activeTab === "conflict" && !showConflict) {
      state.activeTab = "say";
    }

    const activeItems = (state.categories && state.categories[state.activeTab]) || [];
    const chipsEl = document.getElementById("tag-chips");
    const cardsEl = document.getElementById("tag-cards");
    chipsEl.innerHTML = "";
    cardsEl.innerHTML = "";

    if (!activeItems.length) {
      const emp = document.createElement("div");
      emp.className = "mw-empty";
      emp.textContent = "Пока нет тем в этой категории — поговори с другими NPC или скажи что-то голосом.";
      cardsEl.appendChild(emp);
      return;
    }

    activeItems.forEach((item) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "mw-chip";
      chip.textContent = "#" + item.tag;
      chip.title = item.line || item.tag;
      chip.addEventListener("click", () => handleTagClick(state.activeTab, item.tag, item.line, item.gold || 0, item.approach, item.tag_id || ""));
      chipsEl.appendChild(chip);

      const card = document.createElement("button");
      card.type = "button";
      card.className = "mw-card" + (item.approach ? " approach-" + item.approach : "");
      card.addEventListener("click", () => handleTagClick(state.activeTab, item.tag, item.line, item.gold || 0, item.approach, item.tag_id || ""));

      const chead = document.createElement("div");
      chead.className = "mw-card-head";
      const tSpan = document.createElement("span");
      tSpan.textContent = item.tag;
      const subSpan = document.createElement("span");
      subSpan.textContent = item.sublabel || "";
      chead.appendChild(tSpan);
      chead.appendChild(subSpan);

      const cline = document.createElement("div");
      cline.className = "mw-card-line";
      cline.textContent = item.line || "";

      card.appendChild(chead);
      card.appendChild(cline);
      cardsEl.appendChild(card);
    });
  }

  function submitPlayerUtterance(category, approachOrTag, gold, line, sublabelOverride) {
    const cleanLine = String(line || "").trim();
    if (!cleanLine) return;

    const catMap = {
      say: "Сказать",
      learn: "Узнать",
      rumors: "Слухи",
      work: "Работа",
      conflict: "Конфликт",
    };
    state.optimisticTurns.push({
      id: 99999999 + state.optimisticTurns.length,
      role: "player",
      speaker: "Вы",
      text: cleanLine,
      category: category || "say",
      sublabel: sublabelOverride || catMap[category] || "Сказать",
    });
    renderTranscript();
    setVoiceBadge("state-thinking", "💭 Собеседник слушает...");

    const tagName = approachOrTag || category || "say";
    sendBridge("pickTag", [tagName, String(gold || 0), cleanLine].join("|"));
  }

  function handleTagClick(category, tag, line, gold, approach, tagId) {
    if (line && String(line).trim()) {
      submitPlayerUtterance(category, approach || category, gold || 0, line);
      return;
    }
    fetch(PROXY_BASE + "/dialogue/tag_line", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        category,
        tag,
        tag_id: tagId || "",
        speaker: state.speaker,
        location: state.location,
      }),
    })
      .then((r) => r.json())
      .then((res) => {
        if (res && res.line) {
          submitPlayerUtterance(category, approach || category, gold || 0, res.line);
        }
      })
      .catch(() => {
        submitPlayerUtterance(category, approach || category, gold || 0, "Расскажи подробнее: " + tag + ".");
      });
  }

  function fetchSessionState(keepTab) {
    const mySid = state.sessionId;
    return fetch(PROXY_BASE + "/dialogue/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        speaker: state.speaker,
        speaker_uuid: state.speakerUuid,
        location: state.location,
        quest_context: state.questTitle,
        in_combat: state.inCombat,
        player_gold: state.playerGold,
        player_speech: state.playerSpeech,
      }),
    })
      .then((r) => r.json())
      .then((data) => {
        if (!state.open || state.sessionId !== mySid || !data || !data.ok) return;
        state.latestEventId = Math.max(state.latestEventId, Number(data.latest_event_id || 0));
        if (data.location) state.location = data.location;
        state.factions = Array.isArray(data.factions) ? data.factions : [];
        state.conflictDetected = Boolean(data.conflict_active);
        state.transcript = Array.isArray(data.transcript) ? data.transcript : [];
        state.categories = data.categories || state.categories;
        state.highlightTerms = Array.isArray(data.highlight_terms) ? data.highlight_terms : [];

        // Drop optimistic turns that are now present in authoritative DB transcript
        const txLower = new Set(state.transcript.map((t) => String(t.text || "").trim().toLowerCase()));
        state.optimisticTurns = (state.optimisticTurns || []).filter(
          (o) => !txLower.has(String(o.text || "").trim().toLowerCase())
        );

        if (!keepTab && state.conflictDetected) {
          state.activeTab = "conflict";
        }
        renderHeader();
        renderTranscript();
        renderTabsAndChoices();
        document.getElementById("status-hint").textContent =
          data.source === "llm" ? "Теги обновлены по диалогу" : "Готово • Говори (F4) или кликай теги";
      })
      .catch((err) => {
        document.getElementById("status-hint").textContent = "Прокси недоступен (" + (err && err.message ? err.message : "офлайн") + ")";
      });
  }

  function pollNow() {
    if (!state.open || state.refreshPending) return;
    const mySid = state.sessionId;
    const url =
      PROXY_BASE +
      "/dialogue/poll?speaker=" +
      encodeURIComponent(state.speaker || "") +
      "&speaker_uuid=" +
      encodeURIComponent(state.speakerUuid || "") +
      "&since_id=" +
      encodeURIComponent(String(state.latestEventId || 0));

    fetch(url)
      .then((r) => r.json())
      .then((res) => {
        if (!state.open || state.sessionId !== mySid || !res || !res.ok) return;
        if (res.has_updates) {
          state.refreshPending = true;
          fetchSessionState(true).finally(() => {
            state.refreshPending = false;
          });
        } else if (res.latest_event_id) {
          state.latestEventId = Math.max(state.latestEventId, Number(res.latest_event_id));
        }
      })
      .catch(() => {});
  }

  function startPolling() {
    stopPolling();
    state.pollTimer = window.setInterval(pollNow, 900);
  }

  function stopPolling() {
    if (state.pollTimer !== null) {
      window.clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function hidePanel() {
    state.open = false;
    document.getElementById("root").classList.add("hidden");
  }

  window.openSession = function (rawJson) {
    let wrapped = {};
    try {
      wrapped = safeParse(rawJson);
    } catch (e) {
      return;
    }
    const base = wrapped.base ? safeParse(wrapped.base) : wrapped;

    state.open = true;
    state.sessionId = Number(base.sessionId || Date.now());
    state.speaker = base.speaker || "Собеседник";
    state.speakerUuid = wrapped.speakerUuid || base.speakerUuid || "";
    state.location = base.location || "";
    state.questTitle = wrapped.questTitle || base.questTitle || "Свободная сцена";
    state.factions = [];
    state.inCombat = Boolean(base.inCombat);
    state.playerGold = Number(base.playerGold || 0);
    state.playerSpeech = Number(base.playerSpeech || 15);
    state.vanillaTopics = Array.isArray(base.topics) ? base.topics : [];
    state.transcript = [];
    state.optimisticTurns = [];
    state.highlightTerms = [];
    state.conflictDetected = state.inCombat;
    state.conflictForced = false;
    state.isRecording = false;
    state.activeTab = state.inCombat ? "conflict" : "say";
    state.latestEventId = 0;

    setVoiceBadge("state-idle", "🎙 Говори голосом (F4)");
    document.getElementById("status-hint").textContent = "Загрузка контекста и тегов...";
    applyUiScale();
    renderHeader();
    renderVanillaTopics();
    renderTranscript();
    renderTabsAndChoices();
    document.getElementById("root").classList.remove("hidden");

    fetchSessionState(false);
    startPolling();
  };

  window.closeSession = function () {
    state.isRecording = false;
    stopPolling();
    hidePanel();
  };

  window.onGameSignal = function (signal) {
    if (!state.open) return;
    const s = String(signal || "");
    if (s === "recording_started") {
      state.isRecording = true;
      setVoiceBadge("state-listening", "🎙 Идёт запись голоса... (отпусти F4)");
      document.getElementById("status-hint").textContent = "SkyrimNet записывает голос...";
    } else if (s === "recording_stopped") {
      state.isRecording = false;
      setVoiceBadge("state-thinking", "💭 Обработка речи...");
      document.getElementById("status-hint").textContent = "Запись завершена • ожидание ответа...";
      pollNow();
    } else if (s === "recording_cancelled") {
      state.isRecording = false;
      setVoiceBadge("state-idle", "🎙 Говори голосом (F4)");
      document.getElementById("status-hint").textContent = "Готово • Говори (F4) или кликай теги";
    } else if (s === "SkyrimNet_SpeechStarted" || s === "speech_start") {
      if (!state.isRecording) {
        setVoiceBadge("state-thinking", "💭 Готовит ответ...");
      }
      pollNow();
    } else if (s === "SkyrimNet_AudioStarted" || s === "audio_start") {
      if (!state.isRecording) {
        setVoiceBadge("state-speaking", "🔊 " + state.speaker + " говорит...");
      }
      pollNow();
    } else if (s === "SkyrimNet_AudioEnded" || s === "audio_end" || s === "SkyrimNet_SpeechComplete") {
      if (!state.isRecording) {
        setVoiceBadge("state-idle", "🎙 Говори голосом (F4)");
      }
      pollNow();
    }
  };

  // Legacy stubs kept for backward compatibility
  window.setLoading = function () {};
  window.setChoices = function () {};
  window.hideOverlay = window.closeSession;

  document.getElementById("voice-badge").addEventListener("click", () => {
    if (!state.open) return;
    const inp = document.getElementById("custom-input");
    if (inp && typeof inp.blur === "function") inp.blur();
    sendBridge("toggleVoice", "toggle");
  });

  document.getElementById("scale-down").addEventListener("click", () => setUserScale(userScale - SCALE_STEP));
  document.getElementById("scale-up").addEventListener("click", () => setUserScale(userScale + SCALE_STEP));
  document.getElementById("scale-reset").addEventListener("click", () => setUserScale(1.0));

  document.getElementById("category-tabs").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".mw-tab");
    if (!btn) return;
    state.activeTab = btn.getAttribute("data-cat") || "say";
    renderTabsAndChoices();
  });

  document.getElementById("conflict-toggle").addEventListener("click", () => {
    state.conflictForced = !state.conflictForced;
    if (state.conflictForced) {
      state.activeTab = "conflict";
    } else if (!state.conflictDetected && state.activeTab === "conflict") {
      state.activeTab = "say";
    }
    renderHeader();
    renderTabsAndChoices();
  });

  document.getElementById("classic-btn").addEventListener("click", () => {
    stopPolling();
    hidePanel();
    sendBridge("toggleClassicMode", "classic");
  });

  document.getElementById("close-btn").addEventListener("click", () => {
    stopPolling();
    hidePanel();
    sendBridge("closeDialogue", "close");
  });

  document.getElementById("custom-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const inp = document.getElementById("custom-input");
    const txt = (inp.value || "").trim();
    if (!txt) return;
    inp.value = "";
    const curCat = CATEGORY_ORDER.includes(state.activeTab) ? state.activeTab : "say";
    submitPlayerUtterance(curCat, curCat === "conflict" ? "peaceful" : curCat, 0, txt);
  });

  document.addEventListener("keydown", (ev) => {
    if (!state.open) return;
    if (ev.key === "F4") {
      ev.preventDefault();
      if (ev.repeat) return;
      if (document.activeElement && typeof document.activeElement.blur === "function") {
        document.activeElement.blur();
      }
      sendBridge("voiceKeyDown", "f4");
      return;
    }
    if (ev.ctrlKey && (ev.key === "=" || ev.key === "+")) {
      ev.preventDefault();
      setUserScale(userScale + SCALE_STEP);
      return;
    }
    if (ev.ctrlKey && ev.key === "-") {
      ev.preventDefault();
      setUserScale(userScale - SCALE_STEP);
      return;
    }
    if (ev.ctrlKey && ev.key === "0") {
      ev.preventDefault();
      setUserScale(1.0);
      return;
    }
    const activeTag = document.activeElement && document.activeElement.tagName;
    if (ev.key === "Escape" || (ev.key === "Tab" && activeTag !== "INPUT")) {
      ev.preventDefault();
      stopPolling();
      hidePanel();
      sendBridge("closeDialogue", "close");
    }
  });

  document.addEventListener("keyup", (ev) => {
    if (!state.open) return;
    if (ev.key === "F4") {
      ev.preventDefault();
      sendBridge("voiceKeyUp", "f4");
    }
  });
})();
