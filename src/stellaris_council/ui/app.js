(() => {
  const savedOrient = (() => {
    try {
      return JSON.parse(localStorage.getItem("sc_map_orient") || "null");
    } catch { return null; }
  })();

  const isCompactMode = (() => {
    try {
      return new URLSearchParams(window.location.search).get("compact") === "1";
    } catch { return false; }
  })();

  const state = {
    status: null,
    map: null,
    schedule: null,
    playbooks: null,
    attention: null,
    activeEvents: [],
    deltas: [],
    galcom: null,
    diplomacy: null,
    fleetsWars: null,
    selectedFleetIds: new Set(),
    compactMode: isCompactMode,
    runUntilBusy: false,
    pollTimer: null,
    targetEmpireId: null,
    activeTab: "launcher",
    selectedSystemId: null,
    selectedSystemName: null,
    cam: { x: 0, y: 0, zoom: 1.25 },
    // Default Stellaris 2D map orientation (verified): flipX = true, flipY = false
    orient: savedOrient || { flipX: true, flipY: false, rot90: 0 },
    mapMode: "pan", // "pan" | "select"
    dragging: false,
    lassoStart: null,
    lassoCur: null,
    selectedRegion: null, // { system_ids, system_names, chokepoints, owner_names }
    lastMouse: { x: 0, y: 0 },
    llmPresets: [],
    selectedPreset: "deepseek",
    uiLang: "zh-CN",
    voiceLocale: "zh-CN",
    activeVoiceTarget: null,
    voiceBaseText: "",
    voiceCommittedText: "",
    userWantsVoiceRecording: false,
    webRec: null,
    voiceInputs: {},
    chatStreaming: false,
    chatAbortController: null,
    chatAutoScroll: true,
    chatUserTurnCount: 0,
  };

  const $ = (id) => document.getElementById(id);
  const t = (k, fb) => (window.scT ? window.scT(k, fb) : (fb || k));

  async function apiGet(url) {
    const res = await fetch(url);
    return res.json();
  }
  async function apiPost(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return res.json();
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;");
  }

  function projectToScreen(sys, cx, cy, z) {
    let mx = state.orient.flipX ? -sys.x : sys.x;
    let my = state.orient.flipY ? -sys.y : sys.y;
    const rot = ((state.orient.rot90 % 4) + 4) % 4;
    for (let i = 0; i < rot; i++) {
      const nx = -my;
      my = mx;
      mx = nx;
    }
    return [cx + mx * z, cy + my * z];
  }

  function saveOrient() {
    try { localStorage.setItem("sc_map_orient", JSON.stringify(state.orient)); } catch {}
  }

  function currentUiContext(scope) {
    return {
      active_tab: state.activeTab,
      sub_window: scope || state.activeTab,
      target_empire_id: state.targetEmpireId,
      selected_system_id: state.selectedSystemId,
      selected_system_name: state.selectedSystemName,
      selected_region: state.selectedRegion,
      kb_query: $("kbQuery")?.value?.trim() || "",
    };
  }

  // ---------------- Native macOS / Browser Voice Input (Continuous + History) ----------------
  const VOICE_HISTORY_KEY = "sc_voice_history_v1";

  function loadVoiceHistory() {
    try {
      const arr = JSON.parse(localStorage.getItem(VOICE_HISTORY_KEY) || "[]");
      return Array.isArray(arr) ? arr.slice(0, 25) : [];
    } catch { return []; }
  }

  function pushVoiceHistory(text) {
    const clean = String(text || "").trim();
    if (clean.length < 2) return;
    const list = loadVoiceHistory().filter((x) => x.text !== clean);
    list.unshift({ text: clean, ts: new Date().toLocaleTimeString() });
    try {
      localStorage.setItem(VOICE_HISTORY_KEY, JSON.stringify(list.slice(0, 25)));
    } catch {}
    renderVoiceHistoryList();
  }

  function renderVoiceHistoryList() {
    const box = $("voiceHistoryList");
    if (!box) return;
    const list = loadVoiceHistory();
    if (!list.length) {
      box.innerHTML = `<div class="muted" style="font-size:11.5px;padding:6px;">${escapeHtml(t("voice_history_empty", "暂无语音记录。"))}</div>`;
      return;
    }
    box.innerHTML = list.map((it, idx) =>
      `<button type="button" class="voice-history-item" data-vh-idx="${idx}"><span class="muted" style="font-size:10px;">[${escapeHtml(it.ts)}]</span> ${escapeHtml(it.text)}</button>`
    ).join("");
    box.querySelectorAll("[data-vh-idx]").forEach((btn) => {
      btn.onclick = () => {
        const item = list[Number(btn.dataset.vhIdx)];
        const el = $("chatInput");
        if (item && el) {
          const cur = el.value.trim();
          el.value = cur ? `${cur} ${item.text}` : item.text;
          autoGrowTextarea(el, 320);
          el.focus();
        }
        $("voiceHistoryPopover")?.classList.add("hidden");
      };
    });
  }

  function autoGrowTextarea(el, maxH = 160) {
    if (!el || el.tagName !== "TEXTAREA") return;
    el.style.height = "auto";
    const next = Math.min(maxH, Math.max(el.id === "chatInput" ? (wb?.chatInputHeight || 74) : 34, el.scrollHeight + 2));
    el.style.height = `${next}px`;
  }

  function setMicRecordingVisual(targetId, active) {
    document.querySelectorAll(".mic-btn").forEach((b) => {
      b.classList.toggle("recording", active && b.dataset.voiceTarget === targetId);
    });
  }

  function joinVoiceParts(base, spoken) {
    const b = String(base || "").trimEnd();
    const s = String(spoken || "").trim();
    if (!b) return s;
    if (!s) return b;
    const last = b[b.length - 1];
    const first = s[0];
    const needSpace = /[A-Za-z0-9]/.test(last) && /[A-Za-z0-9]/.test(first);
    return b + (needSpace ? " " : "") + s;
  }

  function writeVoiceText(targetId, spokenText, useBase = true) {
    const el = state.voiceInputs[targetId] || $(targetId);
    if (!el) return;
    el.value = useBase ? joinVoiceParts(state.voiceBaseText, spokenText) : String(spokenText || "");
    if (el.tagName === "TEXTAREA") {
      autoGrowTextarea(el, el.id === "chatInput" ? 360 : 160);
    }
    el.focus();
  }

  window.__onNativeVoiceEvent = (ev) => {
    const tid = ev.targetId || state.activeVoiceTarget || "chatInput";
    if (ev.type === "start") {
      state.activeVoiceTarget = tid;
      setMicRecordingVisual(tid, true);
    } else if (ev.type === "partial") {
      writeVoiceText(tid, ev.text || "", true);
    } else if (ev.type === "final") {
      if (ev.text) {
        writeVoiceText(tid, ev.text, true);
        pushVoiceHistory(ev.text);
      }
      state.userWantsVoiceRecording = false;
      setMicRecordingVisual(tid, false);
      state.activeVoiceTarget = null;
    } else if (ev.type === "end") {
      state.userWantsVoiceRecording = false;
      setMicRecordingVisual(tid, false);
      state.activeVoiceTarget = null;
    } else if (ev.type === "error") {
      state.userWantsVoiceRecording = false;
      setMicRecordingVisual(tid, false);
      state.activeVoiceTarget = null;
      appendMsg("ai", `语音输入提示：${ev.error || "识别失败"}`);
    }
  };

  function stopAnyVoice() {
    state.userWantsVoiceRecording = false;
    if (window.__STELLARIS_NATIVE_VOICE__ && window.webkit?.messageHandlers?.voiceInput) {
      window.webkit.messageHandlers.voiceInput.postMessage({ action: "stop" });
    }
    if (state.webRec) {
      try { state.webRec.stop(); } catch {}
      state.webRec = null;
    }
    if (state.voiceCommittedText) {
      pushVoiceHistory(state.voiceCommittedText);
      state.voiceCommittedText = "";
    }
    if (state.activeVoiceTarget) {
      setMicRecordingVisual(state.activeVoiceTarget, false);
      state.activeVoiceTarget = null;
    }
  }

  function startWebSpeechSession(targetId) {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      appendMsg("ai", "当前环境不支持网页语音识别；请直接使用 Stellaris Council.app，或使用系统听写（连按两次 Fn）。");
      return;
    }
    const rec = new SR();
    rec.lang = state.voiceLocale;
    rec.interimResults = true;
    rec.continuous = true;
    state.webRec = rec;
    state.activeVoiceTarget = targetId;
    setMicRecordingVisual(targetId, true);
    let sessionFinal = "";
    rec.onresult = (e) => {
      let interim = "";
      let finals = "";
      for (let i = 0; i < e.results.length; i++) {
        const chunk = e.results[i][0].transcript;
        if (e.results[i].isFinal) finals += chunk;
        else interim += chunk;
      }
      sessionFinal = finals;
      const combined = joinVoiceParts(state.voiceCommittedText, joinVoiceParts(finals, interim));
      writeVoiceText(targetId, combined, true);
    };
    rec.onerror = (e) => {
      if (e.error === "no-speech" && state.userWantsVoiceRecording) return;
      appendMsg("ai", `语音识别提示：${e.error}`);
      stopAnyVoice();
    };
    rec.onend = () => {
      if (sessionFinal) {
        state.voiceCommittedText = joinVoiceParts(state.voiceCommittedText, sessionFinal);
      }
      if (state.userWantsVoiceRecording) {
        try { setTimeout(() => { if (state.userWantsVoiceRecording) startWebSpeechSession(targetId); }, 80); } catch {}
        return;
      }
      if (state.voiceCommittedText) {
        pushVoiceHistory(state.voiceCommittedText);
        state.voiceCommittedText = "";
      }
      setMicRecordingVisual(targetId, false);
      state.activeVoiceTarget = null;
      state.webRec = null;
    };
    rec.start();
  }

  function toggleVoice(targetId) {
    if (state.activeVoiceTarget === targetId) {
      stopAnyVoice();
      return;
    }
    stopAnyVoice();

    // Preserve whatever text is already in the target input before speaking!
    const el = state.voiceInputs[targetId] || $(targetId);
    state.voiceBaseText = el ? el.value : "";
    state.voiceCommittedText = "";
    state.userWantsVoiceRecording = true;

    if (window.__STELLARIS_NATIVE_VOICE__ && window.webkit?.messageHandlers?.voiceInput) {
      state.activeVoiceTarget = targetId;
      setMicRecordingVisual(targetId, true);
      window.webkit.messageHandlers.voiceInput.postMessage({
        action: "start",
        locale: state.voiceLocale,
        targetId,
      });
      return;
    }
    startWebSpeechSession(targetId);
  }

  function mountVoiceBars() {
    document.querySelectorAll(".voice-bar").forEach((bar, idx) => {
      const scope = bar.dataset.scope || `win_${idx}`;
      const placeholder = bar.dataset.placeholder || t("chat_placeholder");
      const inputId = `voice_in_${scope}`;
      const micBtn = document.createElement("button");
      micBtn.type = "button";
      micBtn.className = bar.classList.contains("voice-bar-compact") ? "mic-btn mic-btn-sm" : "mic-btn";
      micBtn.dataset.voiceTarget = inputId;
      micBtn.title = "Voice";
      micBtn.textContent = "🎤";
      micBtn.onclick = () => toggleVoice(inputId);

      const input = document.createElement("textarea");
      input.id = inputId;
      input.rows = 1;
      input.className = "voice-input";
      input.placeholder = placeholder;
      input.addEventListener("input", () => autoGrowTextarea(input, 160));
      state.voiceInputs[inputId] = input;

      const sendBtn = document.createElement("button");
      sendBtn.type = "button";
      sendBtn.className = "btn btn-sm btn-primary";
      sendBtn.textContent = bar.classList.contains("voice-bar-compact") ? t("execute") : t("send_to_ai");

      const fire = () => {
        const text = input.value.trim();
        if (!text) return;
        input.value = "";
        input.style.height = "";
        sendChat(text, scope);
      };
      sendBtn.onclick = fire;
      input.onkeydown = (e) => {
        if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); fire(); }
      };

      bar.innerHTML = "";
      bar.appendChild(micBtn);
      bar.appendChild(input);
      bar.appendChild(sendBtn);
    });

    if ($("btnMicChat")) {
      $("btnMicChat").dataset.voiceTarget = "chatInput";
      $("btnMicChat").onclick = () => toggleVoice("chatInput");
    }
    if ($("btnMicDoctrine")) {
      $("btnMicDoctrine").dataset.voiceTarget = "doctrineText";
      $("btnMicDoctrine").onclick = () => toggleVoice("doctrineText");
    }
    if ($("btnMicCompact")) {
      $("btnMicCompact").dataset.voiceTarget = "compactVoiceInput";
      $("btnMicCompact").onclick = () => toggleVoice("compactVoiceInput");
    }
    if ($("btnVoiceLang")) {
      $("btnVoiceLang").onclick = () => {
        state.voiceLocale = state.voiceLocale === "zh-CN" ? "en-US" : "zh-CN";
        $("btnVoiceLang").textContent = state.voiceLocale === "zh-CN" ? "中文" : "EN";
      };
    }
  }

  // ---------------- Process & Status ----------------
  function renderProcessInfo(proc) {
    if (!proc) return;
    const banner = $("processBanner");
    const heroCard = $("heroStatusCard");
    $("procDiagnosis").textContent = proc.diagnosis || "";
    $("procRecommend").textContent = proc.recommended_action || "";

    const cg = proc.continue_game || {};
    $("continueGameInfo").innerHTML = cg.desc
      ? `<div><b>${escapeHtml(cg.desc)}</b></div><div>日期：${escapeHtml(cg.date || "--")}</div><div style="word-break:break-all;">${escapeHtml(cg.title || "")}</div>`
      : "暂未找到 continue_game.json";

    const stClass = proc.state === "injected_active"
      ? "badge-ok"
      : proc.state === "launcher_running"
        ? "badge-info"
        : "badge-warn";
    const stText = proc.state === "injected_active"
      ? "已注入运行中"
      : proc.state === "running_uninjected_steam_arg" || proc.state === "running_uninjected"
        ? "运行中（未注入）"
        : proc.state === "launcher_running"
          ? "启动器运行中"
          : "游戏未启动";

    heroCard.innerHTML = `
      <div style="margin-bottom:6px;"><span class="badge ${stClass}">${stText}</span></div>
      <div>Socket：<code>${escapeHtml(proc.socket_path || "")}</code></div>
      <div>群星进程数：<b>${(proc.stellaris_processes || []).length}</b></div>
      <div>启动器进程数：<b>${(proc.launcher_processes || []).length}</b></div>
    `;

    const rows = [];
    for (const sp of proc.stellaris_processes || []) {
      rows.push(`
        <tr>
          <td>${sp.pid}</td>
          <td><b>Stellaris</b></td>
          <td>${escapeHtml(sp.elapsed)}</td>
          <td>${sp.rss_mb} MB</td>
          <td><span class="badge ${sp.bridge_dylib_loaded ? "badge-ok" : "badge-danger"}">${sp.bridge_dylib_loaded ? "已加载" : "未加载"}</span></td>
          <td><span class="badge ${sp.mt_dylib_loaded ? "badge-ok" : "badge-neutral"}">${sp.mt_dylib_loaded ? "已加载" : "未加载"}</span></td>
          <td>${sp.steam_launch_arg_bug ? `<span class="badge badge-warn">Steam 参数未执行</span>` : "正常"}</td>
        </tr>
      `);
    }
    for (const lp of proc.launcher_processes || []) {
      rows.push(`
        <tr>
          <td>${lp.pid}</td>
          <td>Paradox Launcher</td>
          <td>${escapeHtml(lp.elapsed)}</td>
          <td>${lp.rss_mb} MB</td>
          <td colspan="3" class="muted">等待启动游戏</td>
        </tr>
      `);
    }
    document.querySelector("#procTable tbody").innerHTML =
      rows.join("") || `<tr><td colspan="7" class="muted">当前没有运行中的群星或启动器进程。</td></tr>`;

    if (proc.state === "running_uninjected_steam_arg" || proc.state === "running_uninjected") {
      banner.classList.remove("hidden");
      document.body.classList.add("has-banner");
      banner.innerHTML = `
        <span><b>提示：</b>${escapeHtml(proc.diagnosis)}</span>
        <button class="btn btn-sm btn-primary" onclick="window._openLauncher()">${escapeHtml(t("open_launcher"))}</button>
      `;
    } else {
      banner.classList.add("hidden");
      document.body.classList.remove("has-banner");
    }
  }

  function renderLlmBadge(llm) {
    const el = $("llmBadge");
    if (!el) return;
    if (llm?.configured) {
      el.className = "badge badge-ok";
      el.textContent = `${llm.preset || llm.provider} · ${llm.model}`;
    } else {
      el.className = "badge badge-neutral";
      el.textContent = "未配置 LLM";
    }
  }

  async function refreshAll() {
    const st = await apiGet("/api/status");
    state.status = st;
    if (!state.targetEmpireId) state.targetEmpireId = st.player_id || "0";

    if (st.ui_lang && st.ui_lang !== state.uiLang) {
      state.uiLang = st.ui_lang;
      state.voiceLocale = st.ui_lang;
      $("langSelect").value = st.ui_lang;
      $("btnVoiceLang").textContent = st.ui_lang === "zh-CN" ? "中文" : "EN";
      if (window.scApplyI18n) window.scApplyI18n(st.ui_lang);
    }

    const bb = $("bridgeBadge");
    if (st.bridge?.connected && st.bridge?.mode === "active") {
      bb.className = "badge badge-ok";
      bb.textContent = `PID ${st.bridge.pid}`;
    } else if (st.process?.stellaris_processes?.length) {
      bb.className = "badge badge-warn";
      bb.textContent = `未注入 PID ${st.process.stellaris_processes[0].pid}`;
    } else {
      bb.className = "badge badge-neutral";
      bb.textContent = state.uiLang === "en-US" ? "Save Ready" : "存档就绪";
    }

    renderLlmBadge(st.llm);
    renderSessionMode(st.session_mode, st.chat_mode);

    const pausedStr = st.paused === true ? t("pause") : st.paused === false ? `${(st.speed ?? 0) + 1}x` : "Snapshot";
    $("dateBadge").textContent = `${st.date || "--"} · ${pausedStr}`;
    if ($("compactDateBadge")) $("compactDateBadge").textContent = `${st.date || "--"} · ${pausedStr}`;
    if (st.speed !== null && st.speed !== undefined) $("speedSelect").value = String(st.speed);

    const evoBadge = $("evolveCountBadge");
    const evoN = Number(st.pending_evolutions_count || 0);
    evoBadge.textContent = String(evoN);
    evoBadge.classList.toggle("hidden", evoN === 0);

    $("doctrineText").value = st.doctrine?.doctrine_text || "";
    $("executionMode").value = st.doctrine?.execution_mode || "semi_auto";
    renderPending(st.pending_actions || []);
    renderProcessInfo(st.process);

    if (state.compactMode) {
      await Promise.all([
        loadAttention(),
        loadActiveEvents(),
      ]);
      return;
    }

    await Promise.all([
      loadAttention(),
      loadActiveEvents(),
      loadDeltas(),
      loadSchedule(),
      loadMap(),
      loadEmpire(),
      loadSafety(),
      loadAiEmpires(),
      loadGalacticCommunity(),
      loadDiplomacy(),
      loadFleetsWars(),
      loadPlaybooks(),
      loadEvolveProposals(),
    ]);
  }

  function switchTab(tabName) {
    const btn = document.querySelector(`.tab[data-tab="${tabName}"]`);
    const panel = $(`tab-${tabName}`);
    if (!btn || !panel) return;
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    panel.classList.add("active");
    state.activeTab = tabName;
    if (tabName === "map") drawGalaxy();
    if (tabName === "schedule") { loadSchedule(); loadDeltas(); loadActiveEvents(); }
    if (tabName === "events") loadActiveEvents();
    if (tabName === "ai") { loadAiEmpires(); loadGalacticCommunity(); loadDiplomacy(); }
    if (tabName === "military") loadFleetsWars();
    if (tabName === "playbooks") loadPlaybooks();
    if (tabName === "evolve") loadEvolveProposals();
  }

  // ---------------- Live Attention Strip & Run-Until ----------------
  function inferAlertTab(alert) {
    const link = alert?.link || {};
    if (link.tab) return link.tab;
    const tool = String(link.tool || "");
    const kind = String(alert?.kind || "");
    if (kind === "live_event" || tool.includes("event")) return "events";
    if (kind.includes("trade") || tool.includes("trade") || tool.includes("safety")) return "economy";
    if (kind.includes("diplo") || tool.includes("diplo") || tool.includes("galcom")) return "ai";
    if (kind.includes("war") || kind.includes("fleet") || tool.includes("fleet")) return "military";
    if (kind.includes("tech") || kind.includes("tradition") || kind.includes("perk")) return "governance";
    return "schedule";
  }

  async function loadAttention() {
    try {
      const att = await apiGet(`/api/attention?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
      state.attention = att;
      const evCount = Number(att.open_event_count || 0);
      const alerts = att.alerts || [];
      const highCount = alerts.filter(a => a.severity === "high").length;

      const evBtn = $("attnEventsBtn");
      const evCntEl = $("attnEventsCount");
      if (evCntEl) evCntEl.textContent = String(evCount);
      if (evBtn) {
        evBtn.className = `attn-pill ${evCount > 0 ? (highCount > 0 ? "attn-pill-danger" : "attn-pill-warn") : "attn-pill-neutral"}`;
      }
      if ($("compactEventCount")) {
        $("compactEventCount").textContent = String(evCount);
        $("compactEventCount").className = `badge ${evCount > 0 ? (highCount > 0 ? "badge-danger" : "badge-warn") : "badge-neutral"}`;
      }

      const chipHtml = alerts.length
        ? alerts.slice(0, 6).map((a) => {
            const cls = a.severity === "high" ? "attn-chip-danger" : a.severity === "medium" ? "attn-chip-warn" : "attn-chip-info";
            const tab = inferAlertTab(a);
            const title = a.title || a.kind || "Alert";
            return `<button type="button" class="attn-chip ${cls}" title="${escapeHtml(a.detail || "")}" onclick="window._jumpAlert('${escapeHtml(tab)}')">${escapeHtml(title)}</button>`;
          }).join("")
        : `<span class="muted">${escapeHtml(t("attn_clear"))}</span>`;

      if ($("attnAlertsList")) $("attnAlertsList").innerHTML = chipHtml;
      if ($("compactAttentionStrip")) {
        $("compactAttentionStrip").innerHTML = chipHtml;
      }
    } catch {}
  }

  window._jumpAlert = (tab) => {
    if (state.compactMode) {
      expandMainWindow();
      return;
    }
    switchTab(tab);
  };

  async function triggerRunUntil(params) {
    if (state.runUntilBusy) return;
    state.runUntilBusy = true;
    const statusEl = $("runUntilStatus");
    if (statusEl) statusEl.textContent = t("running_until");
    try {
      const res = await apiPost("/api/clock/run_until", params);
      if (res.ok) {
        const msg = `${res.stopped_reason || "done"} · ${res.end_date || "--"} (${res.elapsed_seconds ?? 0}s)`;
        if (statusEl) statusEl.textContent = msg;
        appendMsg("ai", `快进推进结束：${msg}`);
      } else {
        const err = res.error || res.stopped_reason || "unavailable";
        if (statusEl) statusEl.textContent = err;
        appendMsg("ai", `快进推进提示：${err}`);
      }
    } catch (e) {
      if (statusEl) statusEl.textContent = String(e);
    } finally {
      state.runUntilBusy = false;
      await refreshAll();
    }
  }

  // ---------------- Live Event Pop-up Triage Card ----------------
  function renderLiveEventsHtml(events, diagnostic, supported) {
    if (!events || !events.length) {
      const diagNote = (!supported && diagnostic) ? ` <span class="muted">(${escapeHtml(diagnostic)})</span>` : "";
      return `<div class="muted">${escapeHtml(t("no_live_events"))}${diagNote}</div>`;
    }
    return events.map((ev) => {
      const risk = ev.risk || {};
      const tier = risk.risk_tier || "low";
      const isHigh = tier === "high" || Boolean(risk.requires_approval);
      const badgeCls = isHigh ? "badge-danger" : tier === "medium" ? "badge-warn" : "badge-ok";
      const badgeText = isHigh ? t("risk_high") : tier === "medium" ? t("risk_medium") : t("risk_low");
      const flagsText = (risk.flags || []).length ? ` · ${escapeHtml(risk.flags.join(", "))}` : "";
      const winId = String(ev.window_id ?? "");
      const opts = ev.options || [];
      return `
        <div class="live-event-card ${isHigh ? "live-event-high-risk" : ""}">
          <div class="row-between">
            <div>
              <b>${escapeHtml(ev.title || ev.event_key || `Event #${winId}`)}</b>
              ${ev.event_key ? `<span class="muted" style="margin-left:6px;">${escapeHtml(ev.event_key)}</span>` : ""}
            </div>
            <span class="badge ${badgeCls}">${escapeHtml(badgeText)}${flagsText}</span>
          </div>
          ${ev.description ? `<div class="live-event-desc">${escapeHtml(ev.description)}</div>` : ""}
          ${isHigh && risk.summary ? `<div class="mini-meta" style="color:var(--crimson);font-weight:600;">${escapeHtml(risk.summary)}</div>` : ""}
          <div class="event-options-list">
            ${opts.map((opt) => {
              const disabled = opt.enabled === false;
              const optIdx = Number(opt.index ?? 0);
              return `
                <div class="event-option-row">
                  <button type="button" class="btn btn-xs ${isHigh ? "btn-danger" : "btn-primary"} event-opt-btn" ${disabled ? "disabled" : ""}
                    onclick="window._selectLiveEvent('${escapeHtml(winId)}', ${optIdx}, ${isHigh ? "true" : "false"})">
                    ${optIdx + 1}. ${escapeHtml(opt.label || `Option ${optIdx + 1}`)}
                  </button>
                  ${opt.tooltip ? `<div class="event-opt-tooltip">${escapeHtml(opt.tooltip)}</div>` : ""}
                </div>
              `;
            }).join("") || `<div class="muted">—</div>`}
          </div>
          <div style="display:flex;justify-content:flex-end;margin-top:7px;">
            <button type="button" class="btn btn-xs" onclick="window._askCouncilEvent('${escapeHtml(winId)}')">${escapeHtml(t("ask_council_decide"))}</button>
          </div>
        </div>
      `;
    }).join("");
  }

  async function loadActiveEvents() {
    try {
      const data = await apiGet("/api/events/active");
      state.activeEvents = data.events || [];
      const html = renderLiveEventsHtml(state.activeEvents, data.diagnostic, data.supported);
      if ($("schedLiveEventsCard")) $("schedLiveEventsCard").innerHTML = html;
      if ($("eventsLiveCard")) $("eventsLiveCard").innerHTML = html;
      if ($("compactLiveEvents")) $("compactLiveEvents").innerHTML = html;
    } catch {}
  }

  window._selectLiveEvent = async (windowId, optIndex, isHighRisk) => {
    if (isHighRisk) {
      if (!window.confirm(t("risk_confirm_prompt"))) return;
    }
    const res = await apiPost("/api/events/select", {
      window_id: windowId,
      option_index: optIndex,
      force_override: Boolean(isHighRisk),
    });
    if (res.requires_confirmation) {
      appendMsg("ai", `高风险事件已暂停并加入待确认队列：${res.detail || res.pending_id || ""}`);
    } else if (res.ok) {
      appendMsg("ai", `已选择事件选项：window=${windowId}, option=${optIndex + 1}`);
    } else {
      appendMsg("ai", `事件选择未执行：${res.reason || res.detail || res.error || "failed"}`);
    }
    await Promise.all([loadActiveEvents(), loadAttention(), refreshStatusOnly()]);
  };

  window._askCouncilEvent = (windowId) => {
    const ev = (state.activeEvents || []).find((e) => String(e.window_id) === String(windowId));
    if (!ev) return;
    const optSummary = (ev.options || []).map((o) => `[${Number(o.index) + 1}] ${o.label}${o.enabled === false ? " (disabled)" : ""}`).join("；");
    sendChat(
      `请裁决当前弹窗事件「${ev.title || ev.event_key || windowId}」（ID: ${ev.event_key || "unknown"}, window=${windowId}）。选项：${optSummary}。请结合本地事件脚本、风险评估与执政方针给出推荐选择。`,
      "live_event_triage"
    );
  };

  async function refreshStatusOnly() {
    const st = await apiGet("/api/status");
    state.status = st;
    const pausedStr = st.paused === true ? t("pause") : st.paused === false ? `${(st.speed ?? 0) + 1}x` : "Snapshot";
    $("dateBadge").textContent = `${st.date || "--"} · ${pausedStr}`;
    if ($("compactDateBadge")) $("compactDateBadge").textContent = `${st.date || "--"} · ${pausedStr}`;
    renderPending(st.pending_actions || []);
  }

  // ---------------- Campaign Delta Timeline ----------------
  async function loadDeltas() {
    try {
      const data = await apiGet("/api/deltas?limit=25");
      state.deltas = data.deltas || [];
      const html = state.deltas.length
        ? state.deltas.map((d) => `
            <div class="delta-item">
              <span class="delta-date">${escapeHtml(d.date || "--")}</span>
              <span class="delta-tag">${escapeHtml(d.kind || d.event_type || "delta")}</span>
              <span>${escapeHtml(d.summary || d.detail || JSON.stringify(d))}</span>
            </div>
          `).join("")
        : `<div class="muted">${escapeHtml(t("no_recent_deltas"))}</div>`;
      if ($("launcherDeltasList")) $("launcherDeltasList").innerHTML = html;
      if ($("schedDeltasList")) $("schedDeltasList").innerHTML = html;
    } catch {}
  }

  // ---------------- Unified Schedule & Council Agenda Tab ----------------
  async function loadSchedule() {
    const sc = await apiGet(`/api/schedule?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
    state.schedule = sc;
    const clk = sc.clock || {};
    $("schedClockDate").textContent = `${clk.date || "--"} (tick ${clk.tick ?? "--"})`;
    $("schedClockSpeed").textContent = `${clk.speed_label || "--"} · ${clk.in_game ? "Active" : "Offline"}`;
    const stEl = $("schedClockState");
    if (clk.paused === true) { stEl.className = "badge badge-warn"; stEl.textContent = t("pause"); }
    else if (clk.paused === false) { stEl.className = "badge badge-ok"; stEl.textContent = "Running"; }
    else { stEl.className = "badge badge-neutral"; stEl.textContent = "Snapshot"; }

    if (sc.error || !sc.is_player) {
      $("schedAgendaBody").innerHTML = `<div class="muted">${escapeHtml(sc.error || "—")}</div>`;
      $("schedResearchBody").innerHTML = `<div class="muted">—</div>`;
      $("schedSituationsBody").innerHTML = `<div class="muted">—</div>`;
      $("schedFocusBody").innerHTML = `<div class="muted">—</div>`;
      $("schedCooldownsBody").innerHTML = `<div class="muted">—</div>`;
      document.querySelector("#schedIncomingTable tbody").innerHTML = "";
      document.querySelector("#schedQueuesTable tbody").innerHTML = "";
      document.querySelector("#schedFirstContactTable tbody").innerHTML = "";
      return;
    }

    const ag = sc.council_agenda || {};
    const pct = Math.max(0, Math.min(100, Number(ag.progress || 0)));
    $("schedAgendaBody").innerHTML = `
      <div><b>${escapeHtml(ag.agenda_label || ag.agenda || "—")}</b></div>
      <div class="progress-track"><div class="progress-fill" style="width:${pct}%;"></div></div>
      <div class="mini-meta">${pct.toFixed(1)}% · Next Election: ${escapeHtml(ag.next_election || "--")}</div>
      ${(ag.positions || []).length ? `<div class="mini-meta">Seats: ${ag.positions.map(p => escapeHtml(p.type || p.id)).join(", ")}</div>` : ""}
      ${(ag.cooldowns || []).length ? `<div class="mini-meta">Cooldown: ${ag.cooldowns.map(c => escapeHtml(c.label || c.key)).join(", ")}</div>` : ""}
    `;

    const agSel = $("agendaSelect");
    agSel.innerHTML = (sc.eligible_agendas || []).map(a =>
      `<option value="${escapeHtml(a.key)}">${escapeHtml(a.label)}</option>`
    ).join("") || `<option value="">--</option>`;

    $("schedResearchBody").innerHTML = (sc.current_research || []).map(r => `
      <div style="margin-bottom:6px;">
        <b>${escapeHtml(r.area)}</b>: ${escapeHtml(r.label)}
        <span class="badge badge-info">${r.progress}</span>
      </div>
    `).join("") || `<div class="muted">—</div>`;

    document.querySelector("#schedIncomingTable tbody").innerHTML = (sc.incoming_actions || []).map(a => `
      <tr>
        <td><b>${escapeHtml(a.action_type)}</b></td>
        <td>${escapeHtml(a.actor_name)}</td>
        <td>${escapeHtml(a.timeout || "--")}</td>
        <td><span class="badge ${a.waiting_for_vote ? "badge-warn" : "badge-info"}">${a.waiting_for_vote ? "Vote" : "Pending"}</span></td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">—</td></tr>`;

    $("schedSituationsBody").innerHTML = (sc.situations || []).map(s => `
      <div style="margin-bottom:8px;">
        <b>${escapeHtml(s.label || s.type)}</b> <span class="badge badge-info">Stage ${s.stage}</span>
        <div class="mini-meta">${s.progress} (${s.last_month_progress >= 0 ? "+" : ""}${s.last_month_progress}/mo) · ${escapeHtml(s.approach || "--")} · ${s.elapsed_months}m</div>
      </div>
    `).join("") || `<div class="muted">—</div>`;

    document.querySelector("#schedQueuesTable tbody").innerHTML = (sc.build_queues || []).map(q => `
      <tr><td><b>${escapeHtml(q.type)}</b></td><td>${escapeHtml(q.location_id || "--")}</td><td><span class="badge badge-info">${q.item_count}</span></td></tr>
    `).join("") || `<tr><td colspan="3" class="muted">—</td></tr>`;

    document.querySelector("#schedFirstContactTable tbody").innerHTML = (sc.first_contacts || []).map(fc => `
      <tr><td><b>${escapeHtml(fc.code_name)}</b></td><td>${escapeHtml(fc.stage)}</td><td>${fc.clues}</td><td><span class="badge badge-warn">${fc.days_left}d</span></td></tr>
    `).join("") || `<tr><td colspan="4" class="muted">—</td></tr>`;

    $("schedFocusBody").innerHTML = (sc.focus_cards || []).map(f =>
      `<span class="badge badge-info" style="margin:2px 4px 2px 0;">${escapeHtml(f.label || f.type)}</span>`
    ).join("") || `<div class="muted">—</div>`;

    $("schedCooldownsBody").innerHTML = (sc.policy_cooldowns || []).length
      ? sc.policy_cooldowns.map(c => `${escapeHtml(c.label)} (${escapeHtml(c.last_changed)})`).join(", ")
      : "—";
    $("schedTradesBody").innerHTML = (sc.trade_deal_schedule || []).length
      ? sc.trade_deal_schedule.slice(0, 6).map(td => `${escapeHtml(td.counterparty_name)} (${escapeHtml(td.date)})`).join(", ")
      : "";
  }

  function renderPending(items) {
    const html = !items.length
      ? `<div class="muted">—</div>`
      : items.map((p) => {
          const blocked = p.guard?.risk_level === "blocked";
          return `
            <div class="pending-item">
              <div><b>${escapeHtml(p.summary)}</b> <span class="badge ${blocked ? "badge-danger" : "badge-warn"}">${escapeHtml(p.guard?.risk_level || "safe")}</span></div>
              <div class="muted" style="margin:3px 0;">${escapeHtml(p.guard?.reason || p.rationale)}</div>
              <div style="display:flex;gap:6px;">
                <button class="btn btn-xs ${blocked ? "btn-danger" : "btn-primary"}" onclick="window._approve('${p.id}', ${blocked})">${blocked ? "Override" : "Approve"}</button>
                <button class="btn btn-xs" onclick="window._reject('${p.id}')">${escapeHtml(t("btn_reject_evolve"))}</button>
              </div>
            </div>
          `;
        }).join("");
    if ($("pendingCount")) $("pendingCount").textContent = items.length;
    if ($("pendingList")) $("pendingList").innerHTML = html;
    if ($("compactPendingCount")) $("compactPendingCount").textContent = items.length;
    if ($("compactPendingList")) $("compactPendingList").innerHTML = html;
  }

  window._approve = async (id, force) => {
    const res = await apiPost("/api/action/approve", { id, force_override: force });
    appendMsg("ai", res.ok ? `Executed: ${res.detail}` : `Rejected: ${res.detail || res.error}`);
    await refreshAll();
  };
  window._reject = async (id) => {
    await apiPost("/api/action/reject", { id });
    await refreshAll();
  };
  window._openLauncher = async () => {
    const res = await apiPost("/api/launcher/open", { with_mt: true });
    appendMsg("ai", res.ok ? `Paradox Launcher started (PID ${res.pid})` : `Error: ${res.error}`);
    setTimeout(async () => renderProcessInfo(await apiGet("/api/process?force=1")), 1500);
  };

  // ---------------- Galaxy Map (Fixed Stellaris Orientation + Region Lasso) ----------------
  async function loadMap() {
    const m = await apiGet("/api/map");
    state.map = m;
    const s = m.summary || {};
    $("mapSummary").textContent =
      `Known ${s.total_systems || 0} · Owned ${s.owned_systems || 0} · Chokepoints ${s.empire_chokepoints?.length || 0}`;
    drawGalaxy();
  }

  function drawGalaxy() {
    const canvas = $("galaxyCanvas");
    if (!canvas || !state.map) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    canvas.width = Math.max(400, rect.width);
    canvas.height = Math.max(300, rect.height);
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    const cx = canvas.width / 2 + state.cam.x;
    const cy = canvas.height / 2 + state.cam.y;
    const z = state.cam.zoom;

    ctx.strokeStyle = "rgba(186, 214, 255, 0.06)";
    ctx.lineWidth = 1;
    for (const r of [120, 240, 360]) {
      ctx.beginPath();
      ctx.arc(cx, cy, r * z, 0, Math.PI * 2);
      ctx.stroke();
    }

    const byId = {};
    for (const sys of state.map.systems) byId[sys.id] = sys;
    const selSet = new Set((state.selectedRegion?.system_ids) || []);

    ctx.strokeStyle = "rgba(148, 197, 255, 0.24)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (const [a, b] of state.map.edges || []) {
      const sa = byId[a], sb = byId[b];
      if (!sa || !sb) continue;
      const [ax, ay] = projectToScreen(sa, cx, cy, z);
      const [bx, by] = projectToScreen(sb, cx, cy, z);
      ctx.moveTo(ax, ay);
      ctx.lineTo(bx, by);
    }
    ctx.stroke();

    const pid = state.map.player_id;
    for (const sys of state.map.systems) {
      const [sx, sy] = projectToScreen(sys, cx, cy, z);
      const isFringe = sys.visibility === "sensor_fringe";

      if (selSet.has(sys.id)) {
        ctx.strokeStyle = "#22d3ee";
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.arc(sx, sy, 9.5, 0, Math.PI * 2);
        ctx.stroke();
      }
      if (sys.owner_id && !isFringe) {
        ctx.fillStyle = sys.owner_id === pid
          ? "rgba(56, 189, 248, 0.18)"
          : "rgba(244, 114, 182, 0.15)";
        ctx.beginPath();
        ctx.arc(sx, sy, 13 * Math.min(1.5, z), 0, Math.PI * 2);
        ctx.fill();
      }
      if (sys.is_chokepoint) {
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(sx, sy, 6.8, 0, Math.PI * 2);
        ctx.stroke();
      }
      if (isFringe) {
        ctx.strokeStyle = "#94a3b8";
        ctx.lineWidth = 1.3;
        ctx.beginPath();
        ctx.arc(sx, sy, 3.0, 0, Math.PI * 2);
        ctx.stroke();
      } else {
        ctx.fillStyle = sys.owner_id === pid ? "#38bdf8" : sys.owner_id ? "#f472b6" : "#cbd5e1";
        ctx.beginPath();
        ctx.arc(sx, sy, sys.planets > 0 ? 4.0 : 2.6, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    // Active drag selection circle/box overlay
    if (state.mapMode === "select" && state.lassoStart && state.lassoCur) {
      const r = Math.hypot(state.lassoCur.x - state.lassoStart.x, state.lassoCur.y - state.lassoStart.y);
      ctx.fillStyle = "rgba(34, 211, 238, 0.14)";
      ctx.strokeStyle = "#22d3ee";
      ctx.lineWidth = 1.6;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.arc(state.lassoStart.x, state.lassoStart.y, r, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  function finalizeRegionSelection(center, radius) {
    if (!state.map || radius < 8) return;
    const canvas = $("galaxyCanvas");
    const cx = canvas.width / 2 + state.cam.x;
    const cy = canvas.height / 2 + state.cam.y;
    const z = state.cam.zoom;

    const hits = [];
    const owners = new Set();
    let chokes = 0;
    for (const sys of state.map.systems) {
      const [sx, sy] = projectToScreen(sys, cx, cy, z);
      if (Math.hypot(sx - center.x, sy - center.y) <= radius) {
        hits.push(sys);
        if (sys.is_chokepoint) chokes += 1;
        if (sys.owner_id && state.map.owners?.[sys.owner_id]) owners.add(state.map.owners[sys.owner_id]);
      }
    }
    if (!hits.length) {
      state.selectedRegion = null;
      $("regionBar").classList.add("hidden");
      drawGalaxy();
      return;
    }
    state.selectedRegion = {
      system_ids: hits.slice(0, 60).map(s => s.id),
      system_names: hits.slice(0, 20).map(s => s.name),
      count: hits.length,
      chokepoints: chokes,
      owner_names: Array.from(owners),
    };
    $("regionSummary").textContent =
      `已框选 ${hits.length} 个星系（含 ${chokes} 个咽喉）｜涉及帝国：${Array.from(owners).join("、") || "无主/未知"}`;
    $("regionBar").classList.remove("hidden");
    drawGalaxy();
  }

  async function onMapClick(ev) {
    if (!state.map || state.mapMode === "select") return;
    const canvas = $("galaxyCanvas");
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const cx = canvas.width / 2 + state.cam.x;
    const cy = canvas.height / 2 + state.cam.y;
    const z = state.cam.zoom;

    let best = null, bestDist = 14;
    for (const sys of state.map.systems) {
      const [sx, sy] = projectToScreen(sys, cx, cy, z);
      const d = Math.hypot(mx - sx, my - sy);
      if (d < bestDist) { bestDist = d; best = sys; }
    }
    if (!best) return;
    const detail = await apiGet(`/api/system?id=${encodeURIComponent(best.id)}`);
    if (detail.error) return;
    state.selectedSystemId = detail.id;
    state.selectedSystemName = detail.name;
    $("sysName").textContent = detail.name;
    $("sysBody").innerHTML = `
      <div class="mini-meta">${detail.visibility === "sensor_fringe" ? "边缘未探索" : "已探索"} · ${escapeHtml(detail.star_class)}</div>
      <div class="mini-meta">归属：${escapeHtml(detail.owner_name || "无主/未知")} · 咽喉：${detail.is_chokepoint ? "是" : "否"}</div>
      <div class="mini-meta">邻接：${(detail.neighbors || []).map(n => escapeHtml(n.name)).join("、") || "无"}</div>
      ${detail.colonies?.length ? `<div style="margin-top:6px;"><b>殖民地：</b>${detail.colonies.map(c => `<div>• ${escapeHtml(c.name)} (${escapeHtml(c.designation)}${c.stability !== null ? `, 稳定 ${c.stability}` : ""})</div>`).join("")}</div>` : ""}
    `;
    $("systemInspector").classList.remove("hidden");
  }

  // ---------------- Economy & Market Orders ----------------
  async function loadSafety() {
    const rep = await apiGet(`/api/safety?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
    $("tradeAlerts").innerHTML = (rep.alerts || []).map(a =>
      `<div class="badge ${a.severity === "danger" ? "badge-danger" : "badge-warn"}" style="display:flex;margin-bottom:6px;border-radius:7px;padding:7px 10px;white-space:normal;">${escapeHtml(a.message)}</div>`
    ).join("") || `<div class="badge badge-ok" style="display:flex;margin-bottom:6px;border-radius:7px;padding:7px 10px;">贸易协定安全。</div>`;

    document.querySelector("#tradeDealsTable tbody").innerHTML = (rep.deals || []).map(d => `
      <tr>
        <td>${escapeHtml(d.id)}</td>
        <td><b>${escapeHtml(d.counterparty_name)}</b></td>
        <td>${Object.entries(d.outflow || {}).map(([k,v]) => `${k}: -${v}`).join(", ") || "-"}</td>
        <td>${Object.entries(d.inflow || {}).map(([k,v]) => `${k}: +${v}`).join(", ") || "-"}</td>
        <td>${escapeHtml(d.date)}</td>
      </tr>
    `).join("") || `<tr><td colspan="5" class="muted">—</td></tr>`;

    document.querySelector("#resourceSafetyTable tbody").innerHTML = Object.values(rep.resources || {}).map(r => {
      const cls = r.status === "danger" ? "badge-danger" : r.status === "safe" ? "badge-ok" : "badge-warn";
      return `
        <tr>
          <td><b>${escapeHtml(r.resource)}</b></td>
          <td>${r.stockpile}</td>
          <td>${r.mid_month_spent}</td>
          <td style="color:${r.projected_monthly_net < 0 ? "var(--crimson)" : "var(--jade)"};font-weight:600;">${r.projected_monthly_net >= 0 ? "+" : ""}${r.projected_monthly_net}</td>
          <td>${r.committed_trade_outflow}</td>
          <td>${r.minimum_safe_reserve}</td>
          <td><b>${r.safe_spendable}</b></td>
          <td><span class="badge ${cls}">${r.status}</span></td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="8" class="muted">—</td></tr>`;
  }

  // ---------------- Governance: Colonies, Active Research, Unity/Relics, Eligible Edicts, Policies ----------------
  async function loadEmpire() {
    const emp = await apiGet(`/api/empire?id=${encodeURIComponent(state.targetEmpireId || "")}`);
    if (emp.error) {
      $("planetsGrid").innerHTML = `<div class="muted">${escapeHtml(emp.error)}</div>`;
      return;
    }

    // Monthly market orders table in Economy tab
    document.querySelector("#marketTradesTable tbody").innerHTML = (emp.monthly_market_trades || []).map(m => `
      <tr>
        <td>${escapeHtml(m.id)}</td>
        <td><span class="badge ${m.trade_type === "market_buy" ? "badge-info" : "badge-warn"}">${escapeHtml(m.trade_type)}</span></td>
        <td><b>${escapeHtml(m.resource)}</b></td>
        <td>${m.amount}</td>
        <td>${m.price || "市场价"}</td>
      </tr>
    `).join("") || `<tr><td colspan="5" class="muted">—</td></tr>`;

    // Colonies
    $("planetsGrid").innerHTML = (emp.planets || []).map(pl => `
      <div class="mini-card">
        <div class="mini-title">${escapeHtml(pl.name)} <span class="badge badge-info">${escapeHtml(pl.designation)}</span> ${pl.ascension_tier ? `<span class="badge badge-fog">T${pl.ascension_tier}</span>` : ""}</div>
        <div class="mini-meta">
          ${pl.stability !== null ? `稳定 ${pl.stability}｜` : ""}
          ${pl.num_pops !== null ? `人口 ${pl.num_pops}｜` : ""}
          ${pl.free_housing !== null ? `空房 ${pl.free_housing}/${pl.total_housing}` : `尺寸 ${pl.size}`}
        </div>
        ${(pl.build_queue_summary || []).length ? `<div class="mini-meta" style="color:var(--accent);">${escapeHtml(pl.build_queue_summary.join("、"))}</div>` : ""}
        ${emp.is_player ? `
          <div class="mini-meta">${Object.entries(pl.districts || {}).map(([k,v]) => `${k}×${v}`).join(", ") || "-"}</div>
          <div style="display:flex;gap:5px;flex-wrap:wrap;">
            <select id="desig_${pl.id}" style="flex:1;border:1px solid var(--border-strong);border-radius:5px;padding:3px;">
              ${["research_world","industrial_world","mining_world","generator_world","agricultural_world","trade_world","unity_world","fortress_world"].map(d =>
                `<option value="${d}" ${pl.designation===d?"selected":""}>${d}</option>`).join("")}
            </select>
            <button class="btn btn-xs btn-primary" onclick="window._setDirective('${pl.id}')">应用</button>
            <button class="btn btn-xs" onclick="window._ascendPlanet('${pl.id}')">${escapeHtml(t("btn_ascend_planet"))}</button>
          </div>
        ` : ""}
      </div>
    `).join("") || `<div class="muted">—</div>`;

    // Populate Planetary Construction & Decision quick controls
    const cPlanetSel = $("constructPlanetSelect");
    if (cPlanetSel) {
      const prevPid = cPlanetSel.value;
      cPlanetSel.innerHTML = (emp.planets || []).map((pl) =>
        `<option value="${escapeHtml(pl.id)}">${escapeHtml(pl.name)} (#${escapeHtml(pl.id)})</option>`
      ).join("") || `<option value="">--</option>`;
      if (prevPid && (emp.planets || []).some((pl) => String(pl.id) === prevPid)) cPlanetSel.value = prevPid;
    }
    const cKeyList = $("constructKeyList");
    if (cKeyList) {
      const suggestions = [
        "building_research_lab_1",
        "building_foundry_1",
        "building_factory_1",
        "building_holo_theatres",
        "building_bureaucratic_1",
        "building_commercial_zone",
        "district_city",
        "district_mining",
        "district_generator",
        "district_farming",
        "district_industrial",
        ...(emp.eligible_decisions || []).map((d) => typeof d === "string" ? d : (d.key || "")),
      ].filter(Boolean);
      cKeyList.innerHTML = [...new Set(suggestions)].map((k) => `<option value="${escapeHtml(k)}"></option>`).join("");
    }
    const cChips = $("constructQuickChips");
    if (cChips && emp.is_player) {
      const quickItems = [
        { label: "研究所", kind: "queue_building", key: "building_research_lab_1" },
        { label: "合金铸造", kind: "queue_building", key: "building_foundry_1" },
        { label: "全息剧场", kind: "queue_building", key: "building_holo_theatres" },
        { label: "城市区划", kind: "queue_district", key: "district_city" },
        { label: "采矿区划", kind: "queue_district", key: "district_mining" },
        { label: "发电区划", kind: "queue_district", key: "district_generator" },
      ];
      cChips.innerHTML = quickItems.map((q) =>
        `<button type="button" class="chip" onclick="window._fillConstruct('${q.kind}', '${q.key}')">${escapeHtml(q.label)}</button>`
      ).join("");
    }

    // Currently researching + alternatives per science branch
    const curByArea = {};
    for (const cr of emp.current_research_list || []) curByArea[cr.area] = cr;
    $("techGrid").innerHTML = ["physics", "society", "engineering"].map(area => {
      const cur = curByArea[area];
      const items = (emp.tech_alternatives || {})[area] || [];
      return `
        <div class="mini-card">
          <div class="mini-title">${area}</div>
          ${cur ? `
            <div class="active-research-card">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                <div><span class="badge badge-info">${escapeHtml(t("currently_researching"))}</span> <b>${escapeHtml(cur.label)}</b></div>
                <button class="btn btn-xs" onclick="window._cancelTech('${escapeHtml(cur.technology)}')">${escapeHtml(t("btn_cancel_research"))}</button>
              </div>
              <div class="mini-meta" style="margin:3px 0 0 0;">${cur.progress} · ${escapeHtml(cur.cost || "")}</div>
            </div>
          ` : ""}
          <div class="mini-meta">${escapeHtml(t("alternatives"))}</div>
          ${items.map(tk => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:5px 0;border-bottom:1px solid #edf1f7;">
              <span>${escapeHtml(tk.label)}</span>
              <button class="btn btn-xs" onclick="window._pickTech('${escapeHtml(tk.key)}')">研究</button>
            </div>
          `).join("") || `<div class="muted">—</div>`}
        </div>
      `;
    }).join("");

    // Unity Progression (Adopted Traditions, New Trees, Ascension Perks, Relics, Leaders, Factions)
    const up = emp.unity_progression || {};
    const ap = up.ascension_perks || {};
    const unityHtml = emp.is_player ? `
      <div class="card-row">
        <div class="card">
          <h3>传统树 (Traditions)</h3>
          ${(up.adopted_trees || []).map(tr => `
            <div class="mini-card" style="margin-bottom:7px;">
              <div class="mini-title">${escapeHtml(tr.label)} <span class="badge ${tr.finished ? "badge-ok" : "badge-info"}">${tr.picked_count}/${tr.total_count}${tr.finished ? " ✓" : ""}</span></div>
              <div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px;">
                ${(tr.available_next_traditions || []).map(nt =>
                  `<button class="btn btn-xs btn-primary" onclick="window._activateTradition('${escapeHtml(nt.key)}')">+ ${escapeHtml(nt.label)}</button>`
                ).join("") || `<span class="muted">已点满</span>`}
              </div>
            </div>
          `).join("") || `<div class="muted">暂无已开启传统树</div>`}
          ${(up.available_new_trees || []).length ? `
            <details style="margin-top:6px;">
              <summary class="muted" style="cursor:pointer;">可开启新传统树 (${up.available_new_trees.length})</summary>
              <div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:6px;">
                ${up.available_new_trees.map(nt =>
                  `<button class="btn btn-xs" onclick="window._activateTradition('${escapeHtml(nt.adoption_bonus || nt.key)}')">+ ${escapeHtml(nt.label)}</button>`
                ).join("")}
              </div>
            </details>
          ` : ""}
        </div>

        <div class="card">
          <h3>飞升天赋 (Ascension Perks) <span class="badge badge-fog">${ap.used_count || 0}/${ap.unlocked_slots || 0} (空位 ${ap.open_slots || 0})</span></h3>
          <div style="display:flex;gap:5px;flex-wrap:wrap;margin-bottom:8px;">
            ${(ap.active_perks || []).map(p => `<span class="badge badge-ok">${escapeHtml(p.label)}</span>`).join("") || `<span class="muted">—</span>`}
          </div>
          <div class="mini-meta">当前可选飞升：</div>
          <div style="display:flex;gap:5px;flex-wrap:wrap;">
            ${(ap.eligible_perks || []).slice(0, 14).map(p =>
              `<button class="btn btn-xs btn-primary" onclick="window._activatePerk('${escapeHtml(p.key)}')">+ ${escapeHtml(p.label)}</button>`
            ).join("") || `<span class="muted">—</span>`}
          </div>
          <h3 style="margin-top:12px;">遗珍 (Relics)</h3>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            ${(up.relics || []).map(r =>
              `<button class="btn btn-xs" onclick="window._activateRelic('${escapeHtml(r.key)}')">✦ ${escapeHtml(r.label)} (${escapeHtml(t("btn_activate_relic"))})</button>`
            ).join("") || `<span class="muted">暂无遗珍</span>`}
          </div>
          ${(up.factions || []).length ? `
            <h3 style="margin-top:12px;">派系满意度</h3>
            <div style="display:flex;gap:5px;flex-wrap:wrap;">
              ${up.factions.map(f => `<span class="badge ${f.approval >= 60 ? "badge-ok" : f.approval >= 40 ? "badge-warn" : "badge-danger"}">${escapeHtml(f.name)} ${f.approval}%</span>`).join("")}
            </div>
          ` : ""}
        </div>
      </div>
    ` : `<div class="muted">—</div>`;
    $("unitySection").innerHTML = unityHtml;

    // Edicts (STRICTLY separated: Active + Eligible vs Collapsed Locked)
    const eligibleEdicts = emp.edicts || [];
    const lockedEdicts = emp.locked_edicts || [];
    $("edictsCountLabel").textContent = `${t("eligible_edicts")} ${eligibleEdicts.length} · Locked ${lockedEdicts.length}`;
    $("edictsGrid").innerHTML = eligibleEdicts.map(ed => `
      <div class="mini-card ${ed.active ? "active-item" : ""}">
        <div class="mini-title">${escapeHtml(ed.label)} <span class="badge ${ed.active ? "badge-ok" : "badge-info"}">${ed.active ? t("active_edicts") : t("eligible_edicts")}</span></div>
        <div class="mini-meta">${escapeHtml(ed.key)}</div>
        ${emp.is_player ? `<button class="btn btn-xs ${ed.active ? "btn-danger" : "btn-primary"}" onclick="window._toggleEdict('${escapeHtml(ed.key)}', ${!ed.active})">${ed.active ? "关闭法令" : "启用法令"}</button>` : ""}
      </div>
    `).join("") || `<div class="muted">${escapeHtml(t("no_eligible_edicts"))}</div>`;

    $("lockedEdictsSummary").textContent = `${t("sec_locked_edicts")} (${lockedEdicts.length})`;
    $("lockedEdictsGrid").innerHTML = lockedEdicts.map(ed => `
      <div class="mini-card" style="opacity:0.78;">
        <div class="mini-title">${escapeHtml(ed.label)}</div>
        <div class="mini-meta">${escapeHtml((ed.blocked_reasons || []).join("；") || "条件未满足")}</div>
      </div>
    `).join("") || `<div class="muted">—</div>`;

    // Policies
    $("policiesGrid").innerHTML = (emp.policies || []).map(pol => `
      <div class="mini-card">
        <div class="mini-title">${escapeHtml(pol.label)}</div>
        <div class="mini-meta">${escapeHtml(pol.key)}${pol.cooldown_date ? ` · ${escapeHtml(pol.cooldown_date)}` : ""}</div>
        <select ${emp.is_player ? "" : "disabled"} onchange="window._setPolicy('${escapeHtml(pol.key)}', this.value)" style="width:100%;border:1px solid var(--border-strong);border-radius:5px;padding:4px;">
          ${(pol.options || []).map(o => `<option value="${escapeHtml(o.key)}" ${o.key===pol.selected?"selected":""}>${escapeHtml(o.label)}</option>`).join("")}
        </select>
      </div>
    `).join("") || `<div class="muted">—</div>`;

    $("activeEventsList").innerHTML = (emp.active_events || []).map(ev => `
      <div class="mini-card" style="margin-bottom:6px;">
        <div class="mini-title">${escapeHtml(ev.name || ev.id)}</div>
        <div class="mini-meta">${escapeHtml(ev.event_chain || "--")}</div>
      </div>
    `).join("") || `<div class="muted">—</div>`;
  }

  // Action dispatchers
  window._setDirective = async (pid) => {
    const desig = $(`desig_${pid}`).value;
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "set_designation", planet_id: pid,
      payload: { designation: desig }, rationale: `UI designation ${desig}`,
    });
    appendMsg("ai", `星球规划：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._ascendPlanet = async (pid) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "ascend_planet", planet_id: pid,
      summary: `行星飞升 #${pid}`, rationale: "UI ascend planet",
    });
    appendMsg("ai", `行星飞升：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._pickTech = async (key) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "select_research",
      payload: { tech: key }, summary: `研究科技 ${key}`, rationale: "UI select research",
    });
    appendMsg("ai", `科技指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._cancelTech = async (key) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "cancel_research",
      payload: { tech: key }, summary: `取消研究 ${key}`, rationale: "UI cancel research",
    });
    appendMsg("ai", `取消研究：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._toggleEdict = async (key, enable) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "toggle_edict",
      payload: { edict: key, enable }, summary: `${enable ? "启用" : "关闭"}法令 ${key}`,
      rationale: `UI toggle edict ${key}`,
    });
    appendMsg("ai", `法令指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._setPolicy = async (policy, option) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "set_policy",
      payload: { policy, option }, summary: `修改政策 ${policy} -> ${option}`,
      rationale: "UI policy change",
    });
    appendMsg("ai", `政策指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._activateTradition = async (key) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "activate_tradition",
      payload: { tradition: key }, summary: `激活传统 ${key}`, rationale: "UI activate tradition",
    });
    appendMsg("ai", `传统指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._activatePerk = async (key) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "activate_ascension_perk",
      payload: { perk: key }, summary: `激活飞升 ${key}`, rationale: "UI activate perk",
    });
    appendMsg("ai", `飞升指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._activateRelic = async (key) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "activate_relic",
      payload: { relic: key }, summary: `激活遗珍 ${key}`, rationale: "UI activate relic",
    });
    appendMsg("ai", `遗珍指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };

  // ---------------- AI Empires ----------------
  async function loadAiEmpires() {
    const data = await apiGet("/api/ai_empires");
    const sel = $("targetEmpire");
    const prev = state.targetEmpireId || data.player_id;
    const validIds = new Set([data.player_id, ...(data.empires || []).map(a => a.id)]);
    sel.innerHTML = `<option value="${data.player_id}">${escapeHtml(state.status?.player_name || data.player_id)}</option>` +
      (data.empires || []).map(a => `<option value="${a.id}">${escapeHtml(a.name)} (#${a.id}, ${a.intel})</option>`).join("");
    sel.value = validIds.has(prev) ? prev : data.player_id;

    document.querySelector("#aiTable tbody").innerHTML = (data.empires || []).map(a => `
      <tr>
        <td>${escapeHtml(a.id)}</td>
        <td><b>${escapeHtml(a.name)}</b></td>
        <td><span class="badge badge-info">${a.intel}</span></td>
        <td>${escapeHtml(a.behavior)}</td>
        <td>${a.military_power !== null ? a.military_power : a.relative_military}</td>
        <td>${a.economy_power !== null ? a.economy_power : a.relative_economy}</td>
        <td>${a.tech_power !== null ? a.tech_power : a.relative_tech}</td>
        <td>${a.border_jumps ?? "-"}</td>
        <td><span class="badge ${a.threat_score >= 60 ? "badge-danger" : a.threat_score >= 30 ? "badge-warn" : "badge-neutral"}">${a.threat_score}</span></td>
        <td><button class="btn btn-xs btn-primary" onclick="window._switchEmpire('${a.id}')">查看</button></td>
      </tr>
    `).join("") || `<tr><td colspan="10" class="muted">—</td></tr>`;
  }

  window._switchEmpire = async (eid) => {
    state.targetEmpireId = eid;
    $("targetEmpire").value = eid;
    await Promise.all([loadSchedule(), loadEmpire(), loadSafety(), loadGalacticCommunity(), loadDiplomacy(), loadFleetsWars()]);
  };

  // ---------------- Planetary Construction Quick Controls ----------------
  window._fillConstruct = (kind, key) => {
    if ($("constructKindSelect")) $("constructKindSelect").value = kind;
    if ($("constructKeyInput")) $("constructKeyInput").value = key;
  };

  async function submitConstruction(dryRun) {
    const pid = $("constructPlanetSelect")?.value || "";
    const kind = $("constructKindSelect")?.value || "queue_building";
    const key = $("constructKeyInput")?.value?.trim() || "";
    const fb = $("constructFeedback");
    if (!key) {
      if (fb) {
        fb.className = "construct-feedback err";
        fb.textContent = "请输入建筑 / 区划 / 功能区 / 障碍 / 决策 key。";
      }
      return;
    }
    const payload = kind === "enact_decision" ? { decision: key, key } : { key };
    const res = await apiPost("/api/construction/queue", {
      empire_id: state.targetEmpireId,
      planet_id: pid || undefined,
      kind,
      payload,
      dry_run: Boolean(dryRun),
      summary: `${dryRun ? "[试算] " : ""}${kind}: ${key}`,
    });
    if (fb) {
      const ok = Boolean(res.ok);
      fb.className = `construct-feedback ${ok ? "ok" : "err"}`;
      fb.textContent = `${dryRun ? "Dry-Run" : "Execute"}: ${res.reason || res.detail || res.status || res.error || (ok ? "OK" : "Rejected")}`;
    }
    if (!dryRun) {
      appendMsg("ai", `建造指令：${res.status || (res.ok ? "ok" : "rejected")} — ${res.detail || res.reason || res.error || ""}`);
      await refreshAll();
    }
  }

  // ---------------- Galactic Community & Diplomacy/Federations ----------------
  async function loadGalacticCommunity() {
    const elSum = $("galcomSummary");
    const elBody = $("galcomResolutionsBody");
    if (!elSum || !elBody) return;
    try {
      const gc = await apiGet(`/api/galactic_community?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
      state.galcom = gc;
      if (!gc.supported && gc.diagnostic) {
        elSum.textContent = `暂未接入共同体投影（${gc.diagnostic}）`;
        elBody.innerHTML = "";
        return;
      }
      elSum.innerHTML = `
        状态：<b>${gc.formed ? "已成立" : "未成立"}</b> ·
        本国身份：<b>${gc.player_is_member ? "成员国" : "非成员"}</b> ·
        成员数：<b>${(gc.members || []).length}</b>
        ${gc.senate_in_session ? ` · <span class="badge badge-info">参议院开会中</span>` : ""}
      `;
      const resList = gc.resolutions || gc.proposed_resolutions || gc.active_resolutions || [];
      elBody.innerHTML = resList.length
        ? `<table class="data-table"><thead><tr><th>决议</th><th>状态/支持</th><th>操作</th></tr></thead><tbody>` +
          resList.map((r) => {
            const rkey = r.key || r.id || r.resolution || "";
            const label = r.label || rkey;
            return `
              <tr>
                <td><b>${escapeHtml(label)}</b></td>
                <td>${escapeHtml(r.status || r.category || "--")}</td>
                <td style="display:flex;gap:4px;flex-wrap:wrap;">
                  <button type="button" class="btn btn-xs" onclick="window._galcomAction('galcom_support', '${escapeHtml(rkey)}')">${escapeHtml(t("btn_support"))}</button>
                  <button type="button" class="btn btn-xs" onclick="window._galcomAction('galcom_oppose', '${escapeHtml(rkey)}')">${escapeHtml(t("btn_oppose"))}</button>
                  <button type="button" class="btn btn-xs" onclick="window._galcomAction('galcom_abstain', '${escapeHtml(rkey)}')">${escapeHtml(t("btn_abstain"))}</button>
                  <button type="button" class="btn btn-xs btn-danger" onclick="window._galcomAction('galcom_veto', '${escapeHtml(rkey)}')">${escapeHtml(t("btn_veto"))}</button>
                </td>
              </tr>
            `;
          }).join("") +
          `</tbody></table>`
        : `<div class="muted">当前无待表决决议。</div>`;
    } catch {}
  }

  window._galcomAction = async (kind, resolution) => {
    const resKey = resolution ?? ($("galcomResolutionInput")?.value?.trim() || "");
    const res = await apiPost("/api/galcom/action", {
      empire_id: state.targetEmpireId,
      kind,
      payload: resKey ? { resolution: resKey } : {},
      summary: `${kind}${resKey ? `: ${resKey}` : ""}`,
    });
    appendMsg("ai", `星海共同体指令：${res.status || (res.ok ? "ok" : "rejected")} — ${res.detail || res.error || ""}`);
    await loadGalacticCommunity();
  };

  async function loadDiplomacy() {
    const incEl = $("diploIncomingBody");
    const fedEl = $("diploFederationsBody");
    const agrEl = $("diploAgreementsBody");
    if (!incEl || !fedEl || !agrEl) return;
    try {
      const d = await apiGet(`/api/diplomacy?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
      state.diplomacy = d;
      if (!d.supported && d.diagnostic) {
        incEl.textContent = `暂未接入外交投影（${d.diagnostic}）`;
        fedEl.textContent = "—";
        agrEl.textContent = "—";
        return;
      }
      const incoming = d.incoming_actions || [];
      incEl.innerHTML = incoming.length
        ? `<table class="data-table"><thead><tr><th>提议</th><th>发起方</th><th>截止</th><th>操作</th></tr></thead><tbody>` +
          incoming.map((a) => `
            <tr>
              <td><b>${escapeHtml(a.action_type || a.type || "offer")}</b></td>
              <td>${escapeHtml(a.actor_name || a.actor_id || "--")}</td>
              <td>${escapeHtml(a.timeout || "--")}</td>
              <td style="display:flex;gap:4px;">
                <button type="button" class="btn btn-xs btn-primary" onclick="window._diploRespond('${escapeHtml(a.id || a.action_type || "")}', '${escapeHtml(a.actor_id || "")}', true)">${escapeHtml(t("btn_accept"))}</button>
                <button type="button" class="btn btn-xs btn-danger" onclick="window._diploRespond('${escapeHtml(a.id || a.action_type || "")}', '${escapeHtml(a.actor_id || "")}', false)">${escapeHtml(t("btn_decline"))}</button>
              </td>
            </tr>
          `).join("") +
          `</tbody></table>`
        : `<div class="muted">暂无待答复外交提议。</div>`;

      const feds = d.federations || [];
      fedEl.innerHTML = feds.length
        ? feds.map((f) => `<div class="mini-card" style="margin-bottom:6px;"><b>${escapeHtml(f.name || f.id)}</b> · ${escapeHtml(f.type || "--")} <span class="badge badge-info">Lv ${f.level ?? "--"}</span><div class="mini-meta">${(f.member_names || f.members || []).map(escapeHtml).join("、")}</div></div>`).join("")
        : `<div class="muted">未加入联邦。</div>`;

      const agrs = d.agreements || [];
      agrEl.innerHTML = agrs.length
        ? agrs.map((ag) => `<div class="mini-card" style="margin-bottom:6px;"><b>${escapeHtml(ag.subject_name || ag.subject_id || "--")}</b> ↔ ${escapeHtml(ag.overlord_name || ag.overlord_id || "--")}<div class="mini-meta">${escapeHtml(ag.preset || ag.type || "agreement")}</div></div>`).join("")
        : `<div class="muted">暂无附庸/宗主协议。</div>`;
    } catch {}
  }

  window._diploRespond = async (actionId, actorId, accept) => {
    const res = await apiPost("/api/diplomacy/action", {
      empire_id: state.targetEmpireId,
      kind: "diplo_respond",
      payload: { action_id: actionId, target_empire_id: actorId, accept: Boolean(accept) },
      summary: `${accept ? "接受" : "拒绝"}外交提议 ${actionId}`,
    });
    appendMsg("ai", `外交答复：${res.status || (res.ok ? "ok" : "rejected")} — ${res.detail || res.error || ""}`);
    await Promise.all([loadDiplomacy(), loadSchedule()]);
  };

  // ---------------- Military / Fleets / Starbases / Wars Tab ----------------
  async function loadFleetsWars() {
    const warsEl = $("warsList");
    const claimsBody = document.querySelector("#claimsTable tbody");
    const fleetsBody = document.querySelector("#fleetsTable tbody");
    const tmplBody = document.querySelector("#templatesTable tbody");
    const sbBody = document.querySelector("#starbasesTable tbody");
    if (!fleetsBody) return;
    try {
      const data = await apiGet(`/api/fleets_wars?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
      state.fleetsWars = data;
      const wars = data.wars || [];
      if (warsEl) {
        warsEl.innerHTML = wars.length
          ? wars.map((w) => `
              <div class="mini-card" style="margin-bottom:6px;">
                <b>${escapeHtml(w.name || w.id)}</b>
                <div class="mini-meta">攻方疲惫 ${w.attacker_exhaustion ?? "--"}% · 守方疲惫 ${w.defender_exhaustion ?? "--"}%</div>
              </div>
            `).join("")
          : `<div class="muted">${data.supported === false && data.diagnostic ? escapeHtml(data.diagnostic) : "当前无进行中的战争。"}</div>`;
      }
      if (claimsBody) {
        const claims = data.claims || [];
        claimsBody.innerHTML = claims.map((c) => `
          <tr>
            <td><b>${escapeHtml(c.system_name || c.system_id)}</b></td>
            <td>${escapeHtml(c.target_name || c.owner_name || "--")}</td>
            <td>${c.claims ?? c.level ?? 1}</td>
            <td><button type="button" class="btn btn-xs" onclick="window._fleetAction('remove_claim', {system_id:'${escapeHtml(c.system_id)}'})">${escapeHtml(t("btn_remove_claim"))}</button></td>
          </tr>
        `).join("") || `<tr><td colspan="4" class="muted">—</td></tr>`;
      }
      const fleets = data.fleets || [];
      fleetsBody.innerHTML = fleets.map((f) => {
        const fid = String(f.id ?? "");
        const chk = state.selectedFleetIds.has(fid) ? "checked" : "";
        return `
          <tr>
            <td><input type="checkbox" class="fleet-chk" value="${escapeHtml(fid)}" ${chk} /></td>
            <td><b>${escapeHtml(f.name || `Fleet #${fid}`)}</b></td>
            <td><span class="badge badge-info">${escapeHtml(f.type || f.kind || "fleet")}</span></td>
            <td>${escapeHtml(f.system_name || f.system_id || "--")}</td>
            <td>${f.military_power !== undefined && f.military_power !== null ? Math.round(f.military_power) : escapeHtml(f.status || "--")}</td>
            <td style="display:flex;gap:4px;flex-wrap:wrap;">
              <button type="button" class="btn btn-xs" onclick="window._fleetAction('fleet_upgrade', {fleet_id:'${escapeHtml(fid)}'})">${escapeHtml(t("btn_upgrade"))}</button>
              <button type="button" class="btn btn-xs" onclick="window._fleetAction('fleet_survey', {fleet_id:'${escapeHtml(fid)}', system_id:'${escapeHtml(f.system_id || "")}'})">${escapeHtml(t("btn_survey"))}</button>
              <button type="button" class="btn btn-xs" onclick="window._fleetAction('fleet_cancel_orders', {fleet_id:'${escapeHtml(fid)}'})">${escapeHtml(t("btn_cancel_orders"))}</button>
            </td>
          </tr>
        `;
      }).join("") || `<tr><td colspan="6" class="muted">—</td></tr>`;
      fleetsBody.querySelectorAll(".fleet-chk").forEach((el) => {
        el.onchange = () => {
          if (el.checked) state.selectedFleetIds.add(el.value);
          else state.selectedFleetIds.delete(el.value);
        };
      });

      if (tmplBody) {
        const tmpls = data.templates || [];
        tmplBody.innerHTML = tmpls.map((tp) => `
          <tr>
            <td><b>${escapeHtml(tp.name || tp.id)}</b></td>
            <td>${escapeHtml(tp.design_summary || tp.ships || "--")}</td>
            <td>${tp.target_count ?? tp.count ?? "--"}</td>
          </tr>
        `).join("") || `<tr><td colspan="3" class="muted">—</td></tr>`;
      }
      if (sbBody) {
        const sbs = data.starbases || [];
        sbBody.innerHTML = sbs.map((sb) => `
          <tr>
            <td><b>${escapeHtml(sb.system_name || sb.system_id || sb.id)}</b></td>
            <td><span class="badge badge-info">${escapeHtml(sb.level || sb.starbase_level || "--")}</span></td>
            <td>${escapeHtml((sb.modules || []).concat(sb.buildings || []).join(", ") || "--")}</td>
            <td><button type="button" class="btn btn-xs btn-primary" onclick="window._fleetAction('upgrade_starbase', {starbase_id:'${escapeHtml(sb.id || "")}', system_id:'${escapeHtml(sb.system_id || "")}'})">${escapeHtml(t("btn_upgrade_starbase"))}</button></td>
          </tr>
        `).join("") || `<tr><td colspan="4" class="muted">—</td></tr>`;
      }
    } catch {}
  }

  window._fleetAction = async (kind, payload) => {
    const res = await apiPost("/api/fleet/action", {
      empire_id: state.targetEmpireId,
      kind,
      payload: payload || {},
      summary: `${kind}`,
    });
    appendMsg("ai", `军事/舰队指令：${res.status || (res.ok ? "ok" : "rejected")} — ${res.detail || res.error || ""}`);
    await loadFleetsWars();
  };

  function expandMainWindow() {
    if (window.__STELLARIS_NATIVE_HUD__ && window.webkit?.messageHandlers?.windowMode) {
      window.webkit.messageHandlers.windowMode.postMessage({ action: "showMain" });
      return;
    }
    window.location.href = window.location.pathname;
  }

  // ---------------- Strategy Playbooks Tab ----------------
  async function loadPlaybooks() {
    const data = await apiGet("/api/playbooks");
    state.playbooks = data;
    const isEn = state.uiLang === "en-US";
    const byCat = {};
    for (const p of data.playbooks || []) {
      (byCat[p.category] = byCat[p.category] || []).push(p);
    }
    $("playbooksContainer").innerHTML = (data.categories || []).map(cat => `
      <div class="playbook-cat">
        <h4>${escapeHtml(isEn ? cat.title_en : cat.title_zh)}</h4>
        <div class="playbook-grid">
          ${(byCat[cat.id] || []).map(p => `
            <label class="playbook-card ${p.enabled ? "enabled" : ""}">
              <input type="checkbox" class="pb-chk" value="${escapeHtml(p.id)}" ${p.enabled ? "checked" : ""} />
              <div>
                <div class="mini-title">${escapeHtml(isEn ? p.title_en : p.title_zh)}</div>
                <div class="mini-meta" style="margin:0;">${escapeHtml(isEn ? p.summary_en : p.summary_zh)}</div>
              </div>
            </label>
          `).join("")}
        </div>
      </div>
    `).join("");

    document.querySelectorAll(".pb-chk").forEach(chk => {
      chk.onchange = () => chk.closest(".playbook-card").classList.toggle("enabled", chk.checked);
    });
  }

  // ---------------- Self-Evolution Tab ----------------
  async function loadEvolveProposals() {
    const data = await apiGet("/api/evolve/proposals");
    const items = data.proposals || [];
    const pendingN = items.filter(x => x.status === "pending_approval").length;
    const b = $("evolveCountBadge");
    b.textContent = String(pendingN);
    b.classList.toggle("hidden", pendingN === 0);

    $("evolveProposalsList").innerHTML = items.map(p => {
      const cls = p.status === "applied" ? "badge-ok"
        : p.status === "pending_approval" ? "badge-warn"
        : "badge-danger";
      return `
        <div class="mini-card">
          <div class="row-between">
            <div><b>${escapeHtml(p.title)}</b> <span class="badge ${cls}">${escapeHtml(p.status)}</span> ${p.paused_game ? `<span class="badge badge-info">已暂停游戏</span>` : ""}</div>
            <div style="display:flex;gap:6px;">
              ${p.status === "pending_approval" ? `
                <button class="btn btn-xs btn-primary" onclick="window._evoApprove('${p.id}')">${escapeHtml(t("btn_approve_evolve"))}</button>
                <button class="btn btn-xs" onclick="window._evoReject('${p.id}')">${escapeHtml(t("btn_reject_evolve"))}</button>
              ` : ""}
              ${p.can_rollback ? `<button class="btn btn-xs btn-danger" onclick="window._evoRollback('${p.id}')">${escapeHtml(t("btn_rollback_evolve"))}</button>` : ""}
            </div>
          </div>
          <div class="mini-meta"><b>Diagnosis:</b> ${escapeHtml(p.diagnosis)}</div>
          <div class="mini-meta"><b>Files:</b> ${escapeHtml((p.files || []).join(", "))} · rebuild=${escapeHtml(p.rebuild_target)}</div>
          <pre class="diff-box">${escapeHtml(p.diff || "")}</pre>
          ${p.test_output ? `<div class="mini-meta"><b>Verify:</b> ${escapeHtml(p.test_output.slice(-300))}</div>` : ""}
        </div>
      `;
    }).join("") || `<div class="muted">—</div>`;
  }

  window._evoApprove = async (id) => {
    const r = await apiPost("/api/evolve/approve", { id });
    appendMsg("ai", r.ok ? `自我进化已应用并通过测试：${r.proposal?.title}` : `未应用（已自动回滚）：${r.error}`);
    await loadEvolveProposals();
  };
  window._evoReject = async (id) => {
    await apiPost("/api/evolve/reject", { id });
    await loadEvolveProposals();
  };
  window._evoRollback = async (id) => {
    const r = await apiPost("/api/evolve/rollback", { id });
    appendMsg("ai", r.ok ? `已回滚提议 ${id}` : `回滚失败：${r.error}`);
    await loadEvolveProposals();
  };

  // ---------------- Knowledge & Chat ----------------
  async function doKbSearch() {
    const kind = $("kbKind").value;
    const q = $("kbQuery").value.trim();
    if (!q) return;
    $("kbResult").textContent = "查询中…";
    const res = await apiGet(`/api/knowledge?kind=${encodeURIComponent(kind)}&query=${encodeURIComponent(q)}`);
    $("kbResult").textContent = JSON.stringify(res, null, 2);
  }

  function renderMdSafe(text, isStreaming) {
    if (window.scRenderMarkdown) {
      return window.scRenderMarkdown(text, {
        isStreaming: Boolean(isStreaming),
        copyLabel: t("copy_code", "Copy"),
      });
    }
    return `<p>${escapeHtml(text).replaceAll("\n", "<br />")}</p>`;
  }

  function renderThinkingSafe(text) {
    if (window.scRenderThinkingText) return window.scRenderThinkingText(text);
    return `<p>${escapeHtml(text).replaceAll("\n", "<br />")}</p>`;
  }

  async function copyTextWithFeedback(text, btn, defaultLabel) {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      if (btn) {
        btn.classList.add("ok");
        btn.textContent = `✓ ${t("copied_ok", "Copied")}`;
        setTimeout(() => {
          btn.classList.remove("ok");
          btn.textContent = defaultLabel;
        }, 1400);
      }
    } catch {}
  }

  function updateScrollBottomBtn() {
    const box = $("chatMessages");
    const btn = $("btnChatScrollBottom");
    if (!box || !btn) return;
    const dist = box.scrollHeight - box.scrollTop - box.clientHeight;
    state.chatAutoScroll = dist <= 48;
    btn.classList.toggle("hidden", state.chatAutoScroll || box.scrollHeight <= box.clientHeight + 40);
  }

  function scrollChatIfPinned(force) {
    const box = $("chatMessages");
    if (!box) return;
    if (force || state.chatAutoScroll) {
      box.scrollTop = box.scrollHeight;
      state.chatAutoScroll = true;
      $("btnChatScrollBottom")?.classList.add("hidden");
    }
  }

  function setChatStreamingUI(streaming) {
    state.chatStreaming = Boolean(streaming);
    const btn = $("btnSendChat");
    if (!btn) return;
    if (streaming) {
      btn.classList.add("btn-stop");
      btn.classList.remove("btn-primary");
      btn.textContent = `■ ${t("stop_generating", "Stop")}`;
    } else {
      btn.classList.remove("btn-stop");
      btn.classList.add("btn-primary");
      btn.textContent = t("send", "Send");
    }
  }

  function stopChatStream() {
    if (state.chatAbortController) {
      try { state.chatAbortController.abort(); } catch {}
    }
  }

  function buildThinkingDrawer(initialState) {
    const block = document.createElement("div");
    block.className = "thinking-block";
    block.dataset.state = initialState || "done";

    const header = document.createElement("button");
    header.type = "button";
    header.className = "thinking-header";
    header.setAttribute("aria-expanded", "false");
    header.innerHTML =
      `<span class="think-spinner" aria-hidden="true"></span>` +
      `<span class="think-state-icon" aria-hidden="true">✓</span>` +
      `<span class="think-title"></span>` +
      `<span class="think-caret" aria-hidden="true">▸</span>`;

    const snippet = document.createElement("div");
    snippet.className = "think-live-snippet";

    const body = document.createElement("div");
    body.className = "thinking-body";

    const metaPill = document.createElement("div");
    metaPill.className = "thinking-meta-pill hidden";

    const textEl = document.createElement("div");
    textEl.className = "thinking-text";

    const toolsEl = document.createElement("div");
    toolsEl.className = "thinking-tools";

    body.appendChild(metaPill);
    body.appendChild(textEl);
    body.appendChild(toolsEl);

    block.appendChild(header);
    block.appendChild(snippet);
    block.appendChild(body);

    header.onclick = () => {
      const open = block.classList.toggle("open");
      header.setAttribute("aria-expanded", open ? "true" : "false");
      block.dataset.userToggled = "1";
    };

    return {
      block,
      header,
      titleEl: header.querySelector(".think-title"),
      iconEl: header.querySelector(".think-state-icon"),
      snippetEl: snippet,
      metaPillEl: metaPill,
      textEl,
      toolsEl,
    };
  }

  function createToolStepEl(ev) {
    const el = document.createElement("div");
    el.className = "tool-step running";
    el.dataset.callId = ev.call_id || "";
    const argsStr = (() => {
      try { return JSON.stringify(ev.args || {}, null, 2); } catch { return "{}"; }
    })();
    el.innerHTML =
      `<div class="tool-step-head">` +
      `<span class="tool-step-spinner" aria-hidden="true"></span>` +
      `<span class="tool-step-name">${escapeHtml(ev.tool || "tool")}</span>` +
      `<span class="tool-step-summary">${escapeHtml(t("thinking_tool_running", "Calling"))}…</span>` +
      `<span class="tool-step-ms"></span>` +
      `</div>` +
      `<details class="tool-step-detail"><summary>args / result</summary><pre class="tool-step-args">${escapeHtml(argsStr)}</pre><pre class="tool-step-res hidden"></pre></details>`;
    return el;
  }

  function finalizeToolStepEl(el, ev) {
    if (!el) return;
    const isCb = Boolean(ev.circuit_breaker);
    el.classList.remove("running");
    el.classList.add(isCb ? "cb" : "done");
    const spin = el.querySelector(".tool-step-spinner");
    if (spin) {
      const ic = document.createElement("span");
      ic.className = "tool-step-icon";
      ic.textContent = isCb ? "⊘" : "✓";
      spin.replaceWith(ic);
    }
    const sumEl = el.querySelector(".tool-step-summary");
    if (sumEl) sumEl.textContent = ev.summary || "";
    const msEl = el.querySelector(".tool-step-ms");
    if (msEl && ev.duration_ms !== undefined) msEl.textContent = `${ev.duration_ms}ms`;
    const resPre = el.querySelector(".tool-step-res");
    if (resPre && ev.result_preview) {
      resPre.textContent = ev.result_preview;
      resPre.classList.remove("hidden");
    }
  }

  function startInlineEditUserTurn(wrap, turnIdx, currentText) {
    if (state.chatStreaming) return;
    const bubble = wrap.querySelector(".msg-user");
    const acts = wrap.querySelector(".msg-user-actions");
    if (!bubble) return;
    bubble.classList.add("hidden");
    if (acts) acts.classList.add("hidden");

    const editor = document.createElement("div");
    editor.className = "msg-user-edit-box";
    const ta = document.createElement("textarea");
    ta.value = currentText;
    const row = document.createElement("div");
    row.className = "msg-user-edit-actions";
    const btnCancel = document.createElement("button");
    btnCancel.type = "button";
    btnCancel.className = "btn btn-xs";
    btnCancel.textContent = t("cancel", "Cancel");
    const btnSave = document.createElement("button");
    btnSave.type = "button";
    btnSave.className = "btn btn-xs btn-primary";
    btnSave.textContent = t("save_and_resend", "Save & Send");
    row.appendChild(btnCancel);
    row.appendChild(btnSave);
    editor.appendChild(ta);
    editor.appendChild(row);
    wrap.appendChild(editor);
    ta.focus();

    const closeEditor = () => {
      editor.remove();
      bubble.classList.remove("hidden");
      if (acts) acts.classList.remove("hidden");
    };
    btnCancel.onclick = closeEditor;
    btnSave.onclick = () => {
      const nextText = ta.value.trim();
      if (!nextText) return;
      closeEditor();
      sendChat(nextText, null, { truncateToUserTurn: turnIdx });
    };
    ta.onkeydown = (e) => {
      if (e.key === "Escape") { e.preventDefault(); closeEditor(); }
      else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); btnSave.click(); }
    };
  }

  function appendUserBubble(text, userTurnIndex) {
    const box = $("chatMessages");
    const wrap = document.createElement("div");
    wrap.className = "msg-user-wrap";
    if (userTurnIndex !== undefined && userTurnIndex !== null) {
      wrap.dataset.userTurn = String(userTurnIndex);
    }

    const bubble = document.createElement("div");
    bubble.className = "msg msg-user";
    bubble.textContent = text;

    const actions = document.createElement("div");
    actions.className = "msg-user-actions";

    const btnCopy = document.createElement("button");
    btnCopy.type = "button";
    btnCopy.className = "msg-act-btn";
    btnCopy.textContent = t("copy_markdown", "Copy");
    btnCopy.onclick = () => copyTextWithFeedback(text, btnCopy, t("copy_markdown", "Copy"));
    actions.appendChild(btnCopy);

    if (userTurnIndex !== undefined && userTurnIndex !== null) {
      const btnEdit = document.createElement("button");
      btnEdit.type = "button";
      btnEdit.className = "msg-act-btn";
      btnEdit.textContent = t("edit_prompt", "Edit");
      btnEdit.onclick = () => startInlineEditUserTurn(wrap, userTurnIndex, text);
      actions.appendChild(btnEdit);
    }

    wrap.appendChild(bubble);
    wrap.appendChild(actions);
    box.appendChild(wrap);
    scrollChatIfPinned(true);
    return wrap;
  }

  function appendMsg(role, text, traces, opts) {
    const box = $("chatMessages");
    if (!box) return null;
    if (role === "user") {
      return appendUserBubble(text, opts?.userTurnIndex);
    }
    if (role === "system" || opts?.system) {
      const div = document.createElement("div");
      div.className = "msg msg-system";
      div.textContent = text;
      box.appendChild(div);
      scrollChatIfPinned(false);
      return div;
    }

    const div = document.createElement("div");
    div.className = "msg msg-ai";

    if ((traces && traces.length) || opts?.thinking) {
      const dr = buildThinkingDrawer("done");
      const nTools = traces ? traces.length : 0;
      const parts = [t("thinking_done", "Thought")];
      if (nTools > 0) parts.push(`${nTools} ${t("thinking_tools_count", "tool calls")}`);
      dr.titleEl.textContent = parts.join(" · ");
      dr.iconEl.textContent = "✓";
      if (opts?.thinking) {
        dr.textEl.innerHTML = renderThinkingSafe(opts.thinking);
      } else {
        dr.textEl.classList.add("muted");
        dr.textEl.textContent = t("thinking_no_detail", "No internal reasoning text emitted.");
      }
      if (traces?.length) {
        traces.forEach((trc) => {
          const st = createToolStepEl({ call_id: "", tool: trc.tool, args: trc.args || {} });
          finalizeToolStepEl(st, { summary: trc.summary || "", circuit_breaker: false });
          dr.toolsEl.appendChild(st);
        });
        const legacy = document.createElement("div");
        legacy.className = "tool-trace hidden";
        legacy.textContent = traces.map((trc) => `${trc.tool} (${trc.summary})`).join(" → ");
        dr.toolsEl.appendChild(legacy);
      }
      div.appendChild(dr.block);
    }

    const mdEl = document.createElement("div");
    mdEl.className = "md-body";
    mdEl.innerHTML = renderMdSafe(text, false);
    div.appendChild(mdEl);

    if (String(text || "").length >= 24 && !opts?.noFooter) {
      const footer = document.createElement("div");
      footer.className = "msg-ai-footer";
      const fa = document.createElement("div");
      fa.className = "msg-ai-footer-actions";
      const btnCopy = document.createElement("button");
      btnCopy.type = "button";
      btnCopy.className = "msg-act-btn";
      btnCopy.textContent = t("copy_markdown", "Copy");
      btnCopy.onclick = () => copyTextWithFeedback(text, btnCopy, t("copy_markdown", "Copy"));
      fa.appendChild(btnCopy);
      footer.appendChild(fa);
      div.appendChild(footer);
    }

    box.appendChild(div);
    scrollChatIfPinned(false);
    return div;
  }

  function createStreamingAiTurn(userWrapRef) {
    const box = $("chatMessages");
    const div = document.createElement("div");
    div.className = "msg msg-ai streaming";

    const dr = buildThinkingDrawer("thinking");
    const mdEl = document.createElement("div");
    mdEl.className = "md-body";
    const actsStrip = document.createElement("div");
    actsStrip.className = "msg-actions-strip hidden";
    const errSlot = document.createElement("div");
    errSlot.className = "hidden";
    const footer = document.createElement("div");
    footer.className = "msg-ai-footer hidden";

    div.appendChild(dr.block);
    div.appendChild(mdEl);
    div.appendChild(actsStrip);
    div.appendChild(errSlot);
    div.appendChild(footer);
    box.appendChild(div);

    const startTime = performance.now();
    let thinkingText = "";
    let answerText = "";
    let toolCount = 0;
    let activeToolName = "";
    let rafId = null;
    let finished = false;
    let metaInfo = {};
    const toolEls = new Map();

    const formatElapsed = (ms) => `${Math.max(0.1, ms / 1000).toFixed(1)}s`;
    const updateLiveHeader = () => {
      const sec = formatElapsed(performance.now() - startTime);
      let label = `${t("thinking_in_progress", "Deep thinking")} · ${sec}`;
      if (toolCount > 0) label += ` · ${toolCount} ${t("thinking_tools_count", "tool calls")}`;
      dr.titleEl.textContent = label;
      if (activeToolName) {
        dr.snippetEl.textContent = `${t("thinking_tool_running", "Calling")} ${activeToolName}…`;
      } else if (thinkingText) {
        const lastLine = thinkingText.trim().split("\n").filter(Boolean).pop() || "";
        dr.snippetEl.textContent = lastLine.slice(-90);
      } else {
        dr.snippetEl.textContent = "";
      }
    };
    updateLiveHeader();
    const timer = setInterval(() => {
      if (!finished) updateLiveHeader();
    }, 100);

    const scheduleMdRender = (isStreaming) => {
      if (rafId !== null) return;
      rafId = requestAnimationFrame(() => {
        rafId = null;
        mdEl.innerHTML = renderMdSafe(answerText, isStreaming);
        scrollChatIfPinned(false);
      });
    };

    const flushMdRender = (isStreaming) => {
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      mdEl.innerHTML = renderMdSafe(answerText, isStreaming);
    };

    const finalizeThinkingHeader = (stateName, elapsedMs, finalToolCount) => {
      finished = true;
      clearInterval(timer);
      dr.block.dataset.state = stateName;
      const prefixMap = {
        done: t("thinking_done", "Thought"),
        stopped: t("thinking_stopped", "Thinking stopped"),
        error: t("thinking_error", "Thinking interrupted"),
      };
      dr.iconEl.textContent = stateName === "done" ? "✓" : (stateName === "stopped" ? "■" : "!");
      const segs = [
        prefixMap[stateName] || prefixMap.done,
        `${t("thinking_elapsed_prefix", "took")} ${formatElapsed(elapsedMs)}`,
      ];
      if (finalToolCount > 0) segs.push(`${finalToolCount} ${t("thinking_tools_count", "tool calls")}`);
      dr.titleEl.textContent = segs.join(" · ");
      if (!thinkingText.trim()) {
        dr.textEl.classList.add("muted");
        dr.textEl.textContent = t("thinking_no_detail", "No internal reasoning text emitted.");
      }
      if (!dr.block.dataset.userToggled) {
        dr.block.classList.remove("open");
        dr.header.setAttribute("aria-expanded", "false");
      }
    };

    const renderFooter = (stoppedNote) => {
      footer.innerHTML = "";
      const fa = document.createElement("div");
      fa.className = "msg-ai-footer-actions";

      if (answerText) {
        const btnCopy = document.createElement("button");
        btnCopy.type = "button";
        btnCopy.className = "msg-act-btn";
        btnCopy.textContent = t("copy_markdown", "Copy");
        btnCopy.onclick = () => copyTextWithFeedback(answerText, btnCopy, t("copy_markdown", "Copy"));
        fa.appendChild(btnCopy);
      }

      const btnRegen = document.createElement("button");
      btnRegen.type = "button";
      btnRegen.className = "msg-act-btn";
      btnRegen.textContent = `↻ ${t("regenerate_reply", "Regenerate")}`;
      btnRegen.onclick = () => sendChat("", null, { regenerate: true });
      fa.appendChild(btnRegen);

      const meta = document.createElement("span");
      meta.className = stoppedNote ? "msg-stopped-note" : "msg-meta-note";
      if (stoppedNote) {
        meta.textContent = stoppedNote;
      } else {
        const bits = [];
        if (metaInfo.session_mode) {
          bits.push(metaInfo.session_mode === "live_command" ? t("session_live", "Live") : t("session_review", "Review"));
        }
        if (metaInfo.model) bits.push(metaInfo.model);
        meta.textContent = bits.join(" · ");
      }
      footer.appendChild(fa);
      footer.appendChild(meta);
      footer.classList.remove("hidden");
    };

    scrollChatIfPinned(true);

    return {
      el: div,
      onMeta(ev) {
        metaInfo = ev || {};
        if (ev.session_mode) renderSessionMode(ev.session_mode);
        if (userWrapRef && ev.user_turn_index !== undefined && !userWrapRef.dataset.userTurn) {
          userWrapRef.dataset.userTurn = String(ev.user_turn_index);
        }
        const mBits = [];
        if (ev.session_mode) mBits.push(ev.session_mode === "live_command" ? t("session_live", "Live") : t("session_review", "Review"));
        if (ev.briefing_tokens) mBits.push(`~${ev.briefing_tokens} tok briefing`);
        if (ev.model) mBits.push(ev.model);
        if (mBits.length) {
          dr.metaPillEl.textContent = mBits.join(" · ");
          dr.metaPillEl.classList.remove("hidden");
        }
      },
      onThinkingDelta(chunk) {
        thinkingText += chunk || "";
        dr.textEl.classList.remove("muted");
        dr.textEl.innerHTML = renderThinkingSafe(thinkingText);
        updateLiveHeader();
        scrollChatIfPinned(false);
      },
      onStepCommentaryReset(commentary) {
        // Move interim pre-tool chatter into the thinking drawer so the final Markdown stays clean.
        if (commentary && commentary.trim()) {
          thinkingText += (thinkingText ? "\n\n" : "") + commentary.trim();
          dr.textEl.classList.remove("muted");
          dr.textEl.innerHTML = renderThinkingSafe(thinkingText);
        }
        answerText = "";
        flushMdRender(true);
      },
      onToolStart(ev) {
        toolCount += 1;
        activeToolName = ev.tool || "tool";
        const el = createToolStepEl(ev);
        toolEls.set(ev.call_id || `idx_${toolCount}`, el);
        dr.toolsEl.appendChild(el);
        updateLiveHeader();
        scrollChatIfPinned(false);
      },
      onToolEnd(ev) {
        activeToolName = "";
        const key = ev.call_id || `idx_${toolCount}`;
        const el = toolEls.get(key) || dr.toolsEl.lastElementChild;
        finalizeToolStepEl(el, ev);
        updateLiveHeader();
        scrollChatIfPinned(false);
      },
      onAction(ev) {
        const a = ev.action || {};
        const pill = document.createElement("span");
        pill.className = "msg-action-pill" + (a.status === "pending_approval" ? " pending" : "");
        pill.textContent = `${a.status || "ok"}: ${a.summary || a.detail || a.kind || ""}`;
        actsStrip.appendChild(pill);
        actsStrip.classList.remove("hidden");
        if (ev.pending_actions) renderPending(ev.pending_actions);
        scrollChatIfPinned(false);
      },
      onAnswerDelta(chunk) {
        answerText += chunk || "";
        scheduleMdRender(true);
      },
      onDone(ev) {
        div.classList.remove("streaming");
        if (ev.reply !== undefined && (!answerText || answerText.trim() !== String(ev.reply).trim())) {
          answerText = String(ev.reply || "");
        }
        if (ev.thinking && !thinkingText.trim()) {
          thinkingText = String(ev.thinking);
          dr.textEl.classList.remove("muted");
          dr.textEl.innerHTML = renderThinkingSafe(thinkingText);
        }
        metaInfo = { ...metaInfo, ...ev };
        const finalTools = Array.isArray(ev.tool_traces) ? Math.max(toolCount, ev.tool_traces.length) : toolCount;
        finalizeThinkingHeader("done", ev.thinking_ms ?? (performance.now() - startTime), finalTools);
        flushMdRender(false);
        renderFooter("");
        if ($("compactLastReply")) {
          $("compactLastReply").textContent = answerText;
          $("compactLastReply").classList.remove("hidden");
        }
        if (ev.pending_actions) renderPending(ev.pending_actions);
        scrollChatIfPinned(false);
      },
      onStopped() {
        div.classList.remove("streaming");
        finalizeThinkingHeader("stopped", performance.now() - startTime, toolCount);
        flushMdRender(false);
        renderFooter(t("generation_stopped", "Generation stopped"));
        scrollChatIfPinned(false);
      },
      onError(ev) {
        div.classList.remove("streaming");
        finalizeThinkingHeader("error", performance.now() - startTime, toolCount);
        flushMdRender(false);
        errSlot.innerHTML =
          `<div class="msg-error-card">${escapeHtml(ev.error || "Unknown error")}` +
          (ev.hint ? `<div class="msg-error-hint">${escapeHtml(ev.hint)}</div>` : "") +
          `</div>`;
        errSlot.classList.remove("hidden");
        renderFooter("");
        scrollChatIfPinned(false);
      },
    };
  }

  async function sendChat(customText, scope, opts) {
    const options = opts || {};
    const regenerate = Boolean(options.regenerate);
    const truncateIdx = (options.truncateToUserTurn !== undefined && options.truncateToUserTurn !== null)
      ? Number(options.truncateToUserTurn)
      : null;

    if (state.chatStreaming) {
      stopChatStream();
      return;
    }

    const text = regenerate ? "" : (customText ?? $("chatInput").value).trim();
    if (!regenerate && !text) return;
    if (!regenerate && !customText) $("chatInput").value = "";

    const box = $("chatMessages");
    let userWrapRef = null;
    if (truncateIdx !== null && box) {
      // Remove DOM nodes starting at the edited user turn
      const targetWrap = box.querySelector(`.msg-user-wrap[data-user-turn="${truncateIdx}"]`);
      if (targetWrap) {
        while (targetWrap.nextSibling) targetWrap.nextSibling.remove();
        targetWrap.remove();
      }
      state.chatUserTurnCount = truncateIdx;
      userWrapRef = appendUserBubble(text, truncateIdx);
      state.chatUserTurnCount = truncateIdx + 1;
    } else if (regenerate && box) {
      // Remove trailing AI turn(s) so regeneration replaces them cleanly
      while (box.lastElementChild && box.lastElementChild.classList.contains("msg-ai")) {
        box.lastElementChild.remove();
      }
    } else {
      const idx = state.chatUserTurnCount;
      userWrapRef = appendUserBubble(text, idx);
      state.chatUserTurnCount += 1;
    }

    const turn = createStreamingAiTurn(userWrapRef);
    const controller = new AbortController();
    state.chatAbortController = controller;
    setChatStreamingUI(true);

    try {
      const res = await fetch("/api/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          message: text,
          target_empire_id: state.targetEmpireId,
          ui_context: currentUiContext(scope),
          regenerate,
          truncate_to_user_turn: truncateIdx,
        }),
      });
      if (!res.ok || !res.body) {
        let errMsg = `HTTP ${res.status}`;
        try {
          const j = await res.json();
          if (j?.error) errMsg = j.error;
        } catch {}
        turn.onError({ error: errMsg, hint: "" });
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";

      const dispatchFrame = (rawFrame) => {
        if (!rawFrame) return;
        let evName = "message";
        const dataLines = [];
        for (const line of rawFrame.split(/\r?\n/)) {
          if (!line || line.startsWith(":")) continue;
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
        }
        if (!dataLines.length) return;
        let payload = {};
        try { payload = JSON.parse(dataLines.join("\n")); } catch { return; }
        const kind = payload.type || evName;
        if (kind === "meta") turn.onMeta(payload);
        else if (kind === "thinking_delta") turn.onThinkingDelta(payload.text || "");
        else if (kind === "step_commentary_reset") turn.onStepCommentaryReset(payload.text || "");
        else if (kind === "tool_start") turn.onToolStart(payload);
        else if (kind === "tool_end") turn.onToolEnd(payload);
        else if (kind === "action") turn.onAction(payload);
        else if (kind === "answer_delta") turn.onAnswerDelta(payload.text || "");
        else if (kind === "done") turn.onDone(payload);
        else if (kind === "error") turn.onError(payload);
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split(/\r?\n\r?\n/);
        buf = parts.pop() || "";
        for (const frame of parts) dispatchFrame(frame);
      }
      buf += decoder.decode();
      if (buf.trim()) dispatchFrame(buf);
      loadEvolveProposals();
    } catch (err) {
      if (err && err.name === "AbortError") {
        turn.onStopped();
      } else {
        turn.onError({ error: String(err?.message || err || "Stream failed"), hint: "" });
      }
    } finally {
      if (state.chatAbortController === controller) state.chatAbortController = null;
      setChatStreamingUI(false);
    }
  }

  // ---------------- Native LLM Preset Modal ----------------
  function renderPresetCards() {
    const grid = $("llmPresetGrid");
    const cur = state.status?.llm || {};
    const savedSet = new Set(cur.saved_key_presets || []);
    grid.innerHTML = state.llmPresets.map((p) => {
      const sel = p.id === state.selectedPreset ? "selected" : "";
      const mark = savedSet.has(p.id) ? " · Key" : (!p.needs_key ? " · Local" : "");
      return `
        <button type="button" class="preset-card ${sel}" data-preset="${p.id}">
          <div class="preset-name">${escapeHtml(p.label)}</div>
          <div class="preset-sub">${escapeHtml(p.provider === "gemini" ? "Gemini REST" : "OpenAI")}${mark}</div>
        </button>
      `;
    }).join("");
    grid.querySelectorAll(".preset-card").forEach((card) => {
      card.onclick = () => selectPreset(card.dataset.preset, false);
    });
  }

  function populateModelList(models) {
    $("llmModelList").innerHTML = (models || []).map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
  }

  function selectPreset(presetId, keepExistingValues) {
    state.selectedPreset = presetId;
    const meta = state.llmPresets.find((p) => p.id === presetId);
    const cur = state.status?.llm || {};
    renderPresetCards();
    if (!meta) return;
    if (!keepExistingValues) {
      $("llmBaseUrl").value = meta.base_url || "";
      $("llmModel").value = (cur.preset === presetId && cur.model) ? cur.model : (meta.default_model || "");
    }
    $("llmApiKey").placeholder = meta.key_placeholder || "API Key";
    $("llmApiKey").value = "";
    populateModelList(meta.models || []);
    const mask = (cur.saved_key_masks || {})[presetId];
    $("llmKeyStatus").textContent = mask ? `Saved Key: ${mask}` : (meta.doc_hint || "");
    $("llmTestResult").classList.add("hidden");
  }

  async function openLlmModal() {
    const data = await apiGet("/api/config/llm/presets");
    state.llmPresets = data.presets || [];
    const cur = data.current || {};
    state.status = state.status || {};
    state.status.llm = cur;
    state.selectedPreset = cur.preset || "deepseek";
    $("llmBaseUrl").value = cur.base_url || "";
    $("llmModel").value = cur.model || "";
    selectPreset(state.selectedPreset, true);
    $("llmModal").classList.remove("hidden");
  }

  function showTestResult(res) {
    const box = $("llmTestResult");
    box.classList.remove("hidden", "ok", "err", "loading");
    if (res.ok) {
      box.classList.add("ok");
      box.textContent = `✓ ${res.latency_ms} ms · ${res.model} · ${res.reply_preview}`;
    } else {
      box.classList.add("err");
      box.textContent = `✕ (${res.latency_ms || 0} ms) ${res.error || ""}${res.hint ? `\n${res.hint}` : ""}`;
    }
  }

  function collectLlmPayload(extra) {
    const meta = state.llmPresets.find((p) => p.id === state.selectedPreset) || {};
    return {
      preset: state.selectedPreset,
      provider: meta.provider || "openai_compatible",
      base_url: $("llmBaseUrl").value.trim(),
      model: $("llmModel").value.trim(),
      api_key: $("llmApiKey").value.trim(),
      ...(extra || {}),
    };
  }

  function openMcpModal() {
    $("mcpHttpUrl").textContent = `${window.location.origin}/mcp`;
    $("mcpStdioConfig").textContent = JSON.stringify({
      mcpServers: {
        "stellaris-council": {
          command: "/usr/bin/python3",
          args: ["-m", "stellaris_council", "mcp", "--control"],
          env: { PYTHONPATH: "/Users/yuyuetao/Documents/game/stellaris-council/src" }
        }
      }
    }, null, 2);
    $("mcpModal").classList.remove("hidden");
  }

  // ---------------- Wire Events ----------------
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.onclick = () => switchTab(btn.dataset.tab);
  });

  if (state.compactMode) {
    document.body.classList.add("compact-mode");
    if ($("compactHud")) $("compactHud").classList.remove("hidden");
  }
  if (window.__STELLARIS_NATIVE_HUD__ && $("btnCompactHud")) {
    $("btnCompactHud").classList.remove("hidden");
    $("btnCompactHud").onclick = () => {
      window.webkit?.messageHandlers?.windowMode?.postMessage({ action: "toggleCompact" });
    };
  }
  if ($("btnExpandMain")) $("btnExpandMain").onclick = expandMainWindow;

  if ($("attnEventsBtn")) $("attnEventsBtn").onclick = () => switchTab("events");
  if ($("btnRun7d")) $("btnRun7d").onclick = () => triggerRunUntil({ days: 7 });
  if ($("btnRun30d")) $("btnRun30d").onclick = () => triggerRunUntil({ days: 30 });
  if ($("btnRunNextEvent")) $("btnRunNextEvent").onclick = () => triggerRunUntil({ days: 365, max_seconds: 30 });
  if ($("btnCompactRun7d")) $("btnCompactRun7d").onclick = () => triggerRunUntil({ days: 7 });
  if ($("btnCompactRunNext")) $("btnCompactRunNext").onclick = () => triggerRunUntil({ days: 365, max_seconds: 30 });
  if ($("btnRefreshLiveEventsSched")) $("btnRefreshLiveEventsSched").onclick = loadActiveEvents;
  if ($("btnRefreshLiveEventsTab")) $("btnRefreshLiveEventsTab").onclick = loadActiveEvents;
  if ($("btnRefreshLauncherDeltas")) $("btnRefreshLauncherDeltas").onclick = loadDeltas;
  if ($("btnRefreshSchedDeltas")) $("btnRefreshSchedDeltas").onclick = loadDeltas;
  if ($("btnConstructDryRun")) $("btnConstructDryRun").onclick = () => submitConstruction(true);
  if ($("btnConstructQueue")) $("btnConstructQueue").onclick = () => submitConstruction(false);
  if ($("btnGalcomJoin")) $("btnGalcomJoin").onclick = () => window._galcomAction("galcom_join", "");
  if ($("btnGalcomLeave")) $("btnGalcomLeave").onclick = () => window._galcomAction("galcom_leave", "");
  if ($("btnGalcomPropose")) $("btnGalcomPropose").onclick = () => window._galcomAction("galcom_propose");
  if ($("btnGalcomSupport")) $("btnGalcomSupport").onclick = () => window._galcomAction("galcom_support");
  if ($("btnGalcomOppose")) $("btnGalcomOppose").onclick = () => window._galcomAction("galcom_oppose");
  if ($("btnGalcomAbstain")) $("btnGalcomAbstain").onclick = () => window._galcomAction("galcom_abstain");
  if ($("btnGalcomVeto")) $("btnGalcomVeto").onclick = () => window._galcomAction("galcom_veto");
  if ($("btnGalcomFreeze")) $("btnGalcomFreeze").onclick = () => window._galcomAction("galcom_freeze");
  if ($("btnRefreshDiplo")) $("btnRefreshDiplo").onclick = loadDiplomacy;
  if ($("btnRefreshMilitary")) $("btnRefreshMilitary").onclick = loadFleetsWars;
  if ($("btnAddClaim")) $("btnAddClaim").onclick = () => {
    const sid = $("claimSystemInput")?.value?.trim();
    if (sid) window._fleetAction("add_claim", { system_id: sid });
  };
  if ($("btnRemoveClaim")) $("btnRemoveClaim").onclick = () => {
    const sid = $("claimSystemInput")?.value?.trim();
    if (sid) window._fleetAction("remove_claim", { system_id: sid });
  };
  if ($("btnMergeSelectedFleets")) $("btnMergeSelectedFleets").onclick = () => {
    const ids = Array.from(state.selectedFleetIds);
    if (ids.length < 2) {
      appendMsg("ai", "请先勾选至少 2 支舰队再合并。");
      return;
    }
    window._fleetAction("merge_fleets", { fleet_ids: ids });
  };
  if ($("btnCompactPause")) $("btnCompactPause").onclick = () => doClock({ action: "pause" });
  if ($("btnCompactResume")) $("btnCompactResume").onclick = () => doClock({ action: "resume" });
  if ($("btnCompactSend")) $("btnCompactSend").onclick = () => {
    const inp = $("compactVoiceInput");
    const text = inp?.value?.trim();
    if (!text) return;
    inp.value = "";
    sendChat(text, "compact_hud");
  };
  if ($("compactVoiceInput")) $("compactVoiceInput").onkeydown = (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("btnCompactSend")?.click();
    }
  };

  $("langSelect").onchange = async (e) => {
    const lang = e.target.value;
    state.uiLang = lang;
    state.voiceLocale = lang;
    $("btnVoiceLang").textContent = lang === "zh-CN" ? "中文" : "EN";
    if (window.scApplyI18n) window.scApplyI18n(lang);
    await apiPost("/api/config/language", { ui_lang: lang });
    mountVoiceBars();
    await refreshAll();
  };

  $("targetEmpire").onchange = (e) => window._switchEmpire(e.target.value);
  $("btnOpenLauncher").onclick = window._openLauncher;
  $("btnHeroOpenLauncher").onclick = window._openLauncher;
  $("btnRefreshProcess").onclick = async () => renderProcessInfo(await apiGet("/api/process?force=1"));

  const doClock = async (body) => {
    const r = await apiPost("/api/clock", body);
    if (!r.ok && r.detail) appendMsg("ai", r.detail);
    await refreshAll();
  };
  $("btnPause").onclick = () => doClock({ action: "pause" });
  $("btnResume").onclick = () => doClock({ action: "resume" });
  $("speedSelect").onchange = (e) => doClock({ action: "speed", speed: Number(e.target.value) });
  $("btnSchedPause").onclick = () => doClock({ action: "pause" });
  $("btnSchedResume").onclick = () => doClock({ action: "resume" });
  document.querySelectorAll("[data-speed]").forEach((b) => {
    b.onclick = () => doClock({ action: "speed", speed: Number(b.dataset.speed) });
  });

  $("btnLaunchAgenda").onclick = async () => {
    const ag = $("agendaSelect").value;
    if (!ag) return;
    const r = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "set_council_agenda",
      payload: { agenda: ag }, summary: `启动议程 ${ag}`, rationale: "UI launch agenda",
    });
    appendMsg("ai", `议程指令：${r.status} — ${r.detail || r.pending_id || ""}`);
    await refreshAll();
  };
  $("btnFinishAgenda").onclick = async () => {
    const r = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "finish_agenda",
      summary: "完成当前内阁议程", rationale: "UI finish agenda",
    });
    appendMsg("ai", `议程指令：${r.status} — ${r.detail || r.pending_id || ""}`);
    await refreshAll();
  };
  $("btnEarlyFinishAgenda").onclick = async () => {
    const r = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "early_finish_agenda",
      summary: "提前结束当前内阁议程", rationale: "UI early finish agenda",
    });
    appendMsg("ai", `议程指令：${r.status} — ${r.detail || r.pending_id || ""}`);
    await refreshAll();
  };
  $("btnAutoResearch").onclick = async () => {
    const r = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "toggle_auto_research",
      summary: "切换自动研究", rationale: "UI toggle auto research",
    });
    appendMsg("ai", `自动研究：${r.status} — ${r.detail || r.pending_id || ""}`);
    await refreshAll();
  };

  $("btnSavePlaybooks").onclick = async () => {
    const ids = Array.from(document.querySelectorAll(".pb-chk:checked")).map(c => c.value);
    const res = await apiPost("/api/playbooks", { enabled_ids: ids });
    appendMsg("ai", `策略技巧库已更新并注入 LLM（共 ${res.enabled_ids?.length || 0} 条生效）。`);
  };
  $("btnAskEvolve").onclick = () => {
    sendChat("请检查本启动台代码（可调用 inspect_console_code / search_console_code），找出当前最值得改进的一个真实问题，并提交一份带 diff 的自我进化提议等待我批准。", "evolve");
  };
  $("btnRefreshEvolve").onclick = loadEvolveProposals;

  $("btnSync").onclick = async () => {
    const r = await apiPost("/api/clock", { action: "sync" });
    appendMsg("ai", r.ok ? `Synced: ${r.date} (${r.synced_via})` : `Sync error: ${r.error}`);
    refreshAll();
  };
  $("btnSaveDoctrine").onclick = async () => {
    await apiPost("/api/doctrine", {
      doctrine_text: $("doctrineText").value,
      execution_mode: $("executionMode").value,
    });
    appendMsg("ai", state.uiLang === "en-US" ? "Doctrine saved." : "执政方针已保存。");
  };
  $("btnSendChat").onclick = () => {
    if (state.chatStreaming) stopChatStream();
    else sendChat();
  };
  $("chatInput").onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (!state.chatStreaming) sendChat();
    }
  };
  $("chatMessages") && $("chatMessages").addEventListener("scroll", updateScrollBottomBtn);
  $("chatMessages") && $("chatMessages").addEventListener("click", (e) => {
    const cpBtn = e.target.closest?.(".md-code-copy");
    if (!cpBtn) return;
    const codeEl = cpBtn.closest(".md-code-block")?.querySelector("pre code");
    if (!codeEl) return;
    copyTextWithFeedback(codeEl.textContent || "", cpBtn, t("copy_code", "Copy"));
  });
  $("btnChatScrollBottom") && ($("btnChatScrollBottom").onclick = () => scrollChatIfPinned(true));
  document.querySelectorAll(".chip").forEach((c) => { c.onclick = () => sendChat(c.dataset.q); });

  $("btnKbSearch").onclick = doKbSearch;
  $("btnAskAiEvent").onclick = () => {
    const q = $("kbQuery").value.trim();
    if (q) sendChat(`请查阅事件/机制 "${q}" 的本地脚本和 Wiki，按我的执政方针推荐选择。`, "events");
  };
  $("btnCloseInspector").onclick = () => {
    state.selectedSystemId = null;
    state.selectedSystemName = null;
    $("systemInspector").classList.add("hidden");
  };

  // Map orientation & region-selection controls
  $("btnMapPan").onclick = () => {
    state.mapMode = "pan";
    $("btnMapPan").classList.add("btn-primary");
    $("btnMapSelect").classList.remove("btn-primary");
    $("galaxyCanvas").style.cursor = "grab";
  };
  $("btnMapSelect").onclick = () => {
    state.mapMode = "select";
    $("btnMapSelect").classList.add("btn-primary");
    $("btnMapPan").classList.remove("btn-primary");
    $("galaxyCanvas").style.cursor = "crosshair";
  };
  $("btnFlipX").onclick = () => { state.orient.flipX = !state.orient.flipX; saveOrient(); drawGalaxy(); };
  $("btnFlipY").onclick = () => { state.orient.flipY = !state.orient.flipY; saveOrient(); drawGalaxy(); };
  $("btnRotateMap").onclick = () => { state.orient.rot90 = (state.orient.rot90 + 1) % 4; saveOrient(); drawGalaxy(); };
  $("btnResetMap").onclick = () => {
    state.orient = { flipX: true, flipY: false, rot90: 0 };
    state.cam = { x: 0, y: 0, zoom: 1.25 };
    saveOrient();
    drawGalaxy();
  };
  $("btnClearRegion").onclick = () => {
    state.selectedRegion = null;
    $("regionBar").classList.add("hidden");
    drawGalaxy();
  };
  $("btnFocusRegion").onclick = () => {
    if (!state.selectedRegion) return;
    const names = (state.selectedRegion.system_names || []).slice(0, 8).join("、");
    sendChat(`请重点分析并规划我刚刚在星图上框选的星域（共 ${state.selectedRegion.count} 个星系，含 ${state.selectedRegion.chokepoints} 个咽喉，涉及帝国：${(state.selectedRegion.owner_names || []).join("、") || "无主"}，示例：${names}）。`, "map_region");
  };

  const canvas = $("galaxyCanvas");
  let moved = false;
  canvas.onmousedown = (e) => {
    const rect = canvas.getBoundingClientRect();
    if (state.mapMode === "select") {
      state.dragging = true;
      state.lassoStart = { x: e.clientX - rect.left, y: e.clientY - rect.top };
      state.lassoCur = { ...state.lassoStart };
    } else {
      state.dragging = true;
      moved = false;
      state.lastMouse = { x: e.clientX, y: e.clientY };
    }
  };
  window.onmousemove = (e) => {
    if (!state.dragging) return;
    if (state.mapMode === "select" && state.lassoStart) {
      const rect = canvas.getBoundingClientRect();
      state.lassoCur = { x: e.clientX - rect.left, y: e.clientY - rect.top };
      drawGalaxy();
    } else {
      const dx = e.clientX - state.lastMouse.x;
      const dy = e.clientY - state.lastMouse.y;
      if (Math.abs(dx) + Math.abs(dy) > 2) moved = true;
      state.cam.x += dx; state.cam.y += dy;
      state.lastMouse = { x: e.clientX, y: e.clientY };
      drawGalaxy();
    }
  };
  window.onmouseup = () => {
    if (state.mapMode === "select" && state.dragging && state.lassoStart && state.lassoCur) {
      const r = Math.hypot(state.lassoCur.x - state.lassoStart.x, state.lassoCur.y - state.lassoStart.y);
      finalizeRegionSelection(state.lassoStart, r);
      state.lassoStart = null;
      state.lassoCur = null;
    }
    state.dragging = false;
  };
  canvas.onclick = (e) => { if (!moved && state.mapMode === "pan") onMapClick(e); };
  canvas.onwheel = (e) => {
    e.preventDefault();
    state.cam.zoom = Math.max(0.35, Math.min(5.0, state.cam.zoom * (e.deltaY < 0 ? 1.12 : 0.89)));
    drawGalaxy();
  };

  $("btnMcpModal").onclick = openMcpModal;
  $("btnHeroMcp").onclick = openMcpModal;
  $("btnCloseMcp").onclick = () => $("mcpModal").classList.add("hidden");
  $("btnCopyMcp").onclick = async () => {
    try {
      await navigator.clipboard.writeText($("mcpStdioConfig").textContent);
      $("btnCopyMcp").textContent = "Copied";
      setTimeout(() => ($("btnCopyMcp").textContent = t("copy_stdio")), 1500);
    } catch {}
  };

  $("btnLlmSettings").onclick = openLlmModal;
  $("llmBadge").onclick = openLlmModal;
  $("btnCloseLlm").onclick = () => $("llmModal").classList.add("hidden");
  $("btnTestLlm").onclick = async () => {
    const box = $("llmTestResult");
    box.classList.remove("hidden", "ok", "err");
    box.classList.add("loading");
    box.textContent = "Testing…";
    showTestResult(await apiPost("/api/config/llm/test", collectLlmPayload()));
  };
  $("btnRefreshModels").onclick = async () => {
    $("btnRefreshModels").textContent = "…";
    const res = await apiPost("/api/config/llm/models", collectLlmPayload());
    $("btnRefreshModels").textContent = t("refresh_models");
    if (res.ok && res.models?.length) {
      populateModelList(res.models);
      showTestResult({ ok: true, latency_ms: 0, model: `${res.models.length} models`, reply_preview: res.models.slice(0, 5).join(", ") });
    } else {
      showTestResult({ ok: false, latency_ms: 0, error: res.error || "failed" });
    }
  };
  $("btnSaveLlm").onclick = async () => {
    const box = $("llmTestResult");
    box.classList.remove("hidden", "ok", "err");
    box.classList.add("loading");
    box.textContent = "Saving & Testing…";
    const res = await apiPost("/api/config/llm", collectLlmPayload({ test: true }));
    renderLlmBadge(res.llm);
    if (state.status) state.status.llm = res.llm;
    if (res.test_result) {
      showTestResult(res.test_result);
      if (res.test_result.ok) {
        appendMsg("ai", `LLM ready: ${res.llm.preset} · ${res.llm.model} (${res.test_result.latency_ms} ms)`);
      }
    } else {
      $("llmModal").classList.add("hidden");
    }
  };

  // ---------------- Orch-Style Workbench, Resizer, Drag Cards & Cmd+K Palette ----------------
  const WORKBENCH_STORAGE_KEY = "sc_workbench_v1";
  const DEFAULT_RIGHT_WIDTH = 390;

  function defaultOrchPanels() {
    return {
      map: { visible: true, x: 14, y: 42, w: 560, h: 420, z: 12, shaded: false, maximized: false },
      clock: { visible: true, x: 588, y: 42, w: 380, h: 255, z: 14, shaded: false, maximized: false },
      military: { visible: true, x: 588, y: 310, w: 380, h: 280, z: 11, shaded: false, maximized: false },
      deltas: { visible: true, x: 14, y: 476, w: 560, h: 170, z: 10, shaded: false, maximized: false },
      economy: { visible: false, x: 64, y: 66, w: 500, h: 360, z: 15, shaded: false, maximized: false },
      governance: { visible: false, x: 108, y: 80, w: 560, h: 420, z: 16, shaded: false, maximized: false },
      diplomacy: { visible: false, x: 140, y: 92, w: 540, h: 400, z: 17, shaded: false, maximized: false },
      playbooks: { visible: false, x: 172, y: 104, w: 520, h: 380, z: 18, shaded: false, maximized: false },
    };
  }

  function loadWorkbenchState() {
    try {
      const raw = JSON.parse(localStorage.getItem(WORKBENCH_STORAGE_KEY) || "null");
      if (raw && typeof raw === "object") {
        return {
          preset: ["standard", "orch", "map_focus", "war_room"].includes(raw.preset) ? raw.preset : "standard",
          rightWidth: Math.max(280, Math.min(680, Number(raw.rightWidth) || DEFAULT_RIGHT_WIDTH)),
          councilCollapsed: Boolean(raw.councilCollapsed),
          panels: Object.assign(defaultOrchPanels(), raw.panels || {}),
          cardOrder: (raw.cardOrder && typeof raw.cardOrder === "object") ? raw.cardOrder : {},
        };
      }
    } catch {}
    return {
      preset: "standard",
      rightWidth: DEFAULT_RIGHT_WIDTH,
      councilCollapsed: false,
      panels: defaultOrchPanels(),
      cardOrder: {},
    };
  }

  const wb = loadWorkbenchState();
  let topZ = 30;
  // Map of panelId -> array of { node, placeholder }
  const mountedNodes = new Map();
  let cmdFiltered = [];
  let cmdSelectedIdx = 0;

  function saveWorkbenchState() {
    try {
      localStorage.setItem(WORKBENCH_STORAGE_KEY, JSON.stringify(wb));
    } catch {}
  }

  function applySplitState() {
    const ws = document.querySelector(".workspace");
    if (!ws) return;
    document.documentElement.style.setProperty("--right-pane-width", `${wb.rightWidth}px`);
    ws.classList.toggle("council-collapsed", Boolean(wb.councilCollapsed));
    const tog = $("btnToggleCouncil");
    if (tog) tog.classList.toggle("btn-primary", !wb.councilCollapsed);
    setTimeout(() => drawGalaxy(), 40);
  }

  function collectPanelSourceNodes(panelId) {
    if (panelId === "map") {
      const wrap = document.querySelector("#tab-map .map-wrap");
      return wrap ? [wrap] : [];
    }
    if (panelId === "clock") {
      return [$("#scheduleClockBanner"), $("#schedLiveEventsWrapper")].filter(Boolean);
    }
    if (panelId === "deltas") {
      const el = $("#schedDeltasList")?.closest(".card");
      return el ? [el] : [];
    }
    if (panelId === "economy") {
      return Array.from(document.querySelectorAll("#tab-economy > :not(.voice-bar)"));
    }
    if (panelId === "governance") {
      return Array.from(document.querySelectorAll("#tab-governance > :not(.voice-bar)"));
    }
    if (panelId === "military") {
      return Array.from(document.querySelectorAll("#tab-military > :not(.voice-bar)"));
    }
    if (panelId === "diplomacy") {
      return Array.from(document.querySelectorAll("#tab-ai > :not(.voice-bar)"));
    }
    if (panelId === "playbooks") {
      return Array.from(document.querySelectorAll("#tab-playbooks > :not(.voice-bar)"));
    }
    return [];
  }

  function restorePanelNodes(panelId) {
    const list = mountedNodes.get(panelId);
    if (!list) return;
    for (const item of list) {
      if (item.placeholder && item.placeholder.parentNode) {
        item.placeholder.parentNode.insertBefore(item.node, item.placeholder);
        item.placeholder.remove();
      }
    }
    mountedNodes.delete(panelId);
  }

  function restoreAllPanelNodes() {
    for (const pid of Array.from(mountedNodes.keys())) {
      restorePanelNodes(pid);
    }
  }

  function refreshDataForPanel(panelId) {
    if (panelId === "map") setTimeout(drawGalaxy, 30);
    if (panelId === "clock") { loadSchedule(); loadActiveEvents(); }
    if (panelId === "deltas") loadDeltas();
    if (panelId === "military") loadFleetsWars();
    if (panelId === "diplomacy") { loadAiEmpires(); loadGalacticCommunity(); loadDiplomacy(); }
    if (panelId === "playbooks") loadPlaybooks();
  }

  function clampPanelRect(rect) {
    const host = $("orchWindowsHost");
    const hw = host ? Math.max(400, host.clientWidth) : 960;
    const hh = host ? Math.max(300, host.clientHeight) : 640;
    const w = Math.max(240, Math.min(hw - 12, Number(rect.w) || 440));
    const h = rect.shaded ? Math.max(180, Number(rect.h) || 300) : Math.max(120, Math.min(hh - 12, Number(rect.h) || 300));
    const x = Math.max(0, Math.min(hw - Math.min(w, 120), Number(rect.x) || 12));
    const y = Math.max(0, Math.min(hh - 40, Number(rect.y) || 12));
    return { x, y, w, h };
  }

  function raiseOrchWindow(winEl, panelId) {
    topZ += 1;
    winEl.style.zIndex = String(topZ);
    if (wb.panels[panelId]) wb.panels[panelId].z = topZ;
    document.querySelectorAll(".orch-window").forEach((el) => el.classList.remove("focused"));
    winEl.classList.add("focused");
  }

  function panelTitle(panelId) {
    const map = {
      map: "panel_map",
      clock: "panel_clock",
      economy: "panel_economy",
      governance: "panel_governance",
      military: "panel_military",
      diplomacy: "panel_diplomacy",
      deltas: "panel_deltas",
      playbooks: "panel_playbooks",
    };
    return t(map[panelId] || panelId, panelId);
  }

  function renderOrchDock() {
    const dock = $("orchModuleDock");
    if (!dock) return;
    const order = ["map", "clock", "economy", "governance", "military", "diplomacy", "deltas", "playbooks"];
    dock.innerHTML = `<span class="muted" style="margin:0 4px 0 0;font-size:11px;font-weight:600;">${escapeHtml(t("orch_dock_label", "Dock"))}</span>` +
      order.map((pid) => {
        const open = Boolean(wb.panels[pid]?.visible);
        return `<button type="button" class="orch-dock-item ${open ? "open" : ""}" data-dock-panel="${pid}">${open ? "● " : "+ "}${escapeHtml(panelTitle(pid))}</button>`;
      }).join("");
    dock.querySelectorAll("[data-dock-panel]").forEach((btn) => {
      btn.onclick = () => {
        const pid = btn.dataset.dockPanel;
        if (!wb.panels[pid]) wb.panels[pid] = defaultOrchPanels()[pid];
        wb.panels[pid].visible = !wb.panels[pid].visible;
        if (wb.panels[pid].visible) wb.panels[pid].shaded = false;
        saveWorkbenchState();
        renderOrchWorkspace();
        if (wb.panels[pid].visible) refreshDataForPanel(pid);
      };
    });
  }

  function makeWindowInteractive(winEl, panelId, bodyEl) {
    const header = winEl.querySelector(".orch-win-header");
    const grip = winEl.querySelector(".orch-resize-handle");
    winEl.addEventListener("pointerdown", () => raiseOrchWindow(winEl, panelId));

    header.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button")) return;
      if (wb.panels[panelId].maximized) return;
      e.preventDefault();
      raiseOrchWindow(winEl, panelId);
      header.setPointerCapture?.(e.pointerId);
      const startX = e.clientX;
      const startY = e.clientY;
      const initLeft = parseFloat(winEl.style.left) || 0;
      const initTop = parseFloat(winEl.style.top) || 0;

      const onMove = (mv) => {
        const host = $("orchWindowsHost");
        const hw = host ? host.clientWidth : 960;
        const hh = host ? host.clientHeight : 640;
        const nx = Math.max(0, Math.min(hw - 100, initLeft + (mv.clientX - startX)));
        const ny = Math.max(0, Math.min(hh - 36, initTop + (mv.clientY - startY)));
        winEl.style.left = `${Math.round(nx)}px`;
        winEl.style.top = `${Math.round(ny)}px`;
        wb.panels[panelId].x = Math.round(nx);
        wb.panels[panelId].y = Math.round(ny);
      };
      const onUp = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        saveWorkbenchState();
        if (panelId === "map") drawGalaxy();
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    });

    grip.addEventListener("pointerdown", (e) => {
      if (wb.panels[panelId].maximized || wb.panels[panelId].shaded) return;
      e.preventDefault();
      e.stopPropagation();
      raiseOrchWindow(winEl, panelId);
      const startX = e.clientX;
      const startY = e.clientY;
      const initW = winEl.offsetWidth;
      const initH = winEl.offsetHeight;
      const onMove = (mv) => {
        const nw = Math.max(240, initW + (mv.clientX - startX));
        const nh = Math.max(120, initH + (mv.clientY - startY));
        winEl.style.width = `${Math.round(nw)}px`;
        winEl.style.height = `${Math.round(nh)}px`;
        wb.panels[panelId].w = Math.round(nw);
        wb.panels[panelId].h = Math.round(nh);
        if (panelId === "map") drawGalaxy();
      };
      const onUp = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        saveWorkbenchState();
        if (panelId === "map") drawGalaxy();
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    });

    // Double-click header toggles shade
    header.addEventListener("dblclick", (e) => {
      if (e.target.closest("button")) return;
      wb.panels[panelId].shaded = !wb.panels[panelId].shaded;
      winEl.classList.toggle("shaded", wb.panels[panelId].shaded);
      saveWorkbenchState();
      if (!wb.panels[panelId].shaded && panelId === "map") setTimeout(drawGalaxy, 20);
    });

    winEl.querySelector("[data-act='shade']").onclick = (e) => {
      e.stopPropagation();
      wb.panels[panelId].shaded = !wb.panels[panelId].shaded;
      winEl.classList.toggle("shaded", wb.panels[panelId].shaded);
      saveWorkbenchState();
      if (!wb.panels[panelId].shaded && panelId === "map") setTimeout(drawGalaxy, 20);
    };
    winEl.querySelector("[data-act='max']").onclick = (e) => {
      e.stopPropagation();
      wb.panels[panelId].maximized = !wb.panels[panelId].maximized;
      winEl.classList.toggle("maximized", wb.panels[panelId].maximized);
      saveWorkbenchState();
      if (panelId === "map") setTimeout(drawGalaxy, 30);
    };
    winEl.querySelector("[data-act='close']").onclick = (e) => {
      e.stopPropagation();
      wb.panels[panelId].visible = false;
      restorePanelNodes(panelId);
      winEl.remove();
      saveWorkbenchState();
      renderOrchDock();
    };
    void bodyEl;
  }

  function renderOrchWorkspace() {
    const center = document.querySelector(".center-pane");
    const host = $("orchWindowsHost");
    if (!center || !host) return;
    const active = wb.preset !== "standard";
    center.classList.toggle("orch-active", active);
    restoreAllPanelNodes();
    host.innerHTML = "";
    if (!active) {
      if (state.activeTab === "map") setTimeout(drawGalaxy, 30);
      return;
    }

    const panelIds = Object.keys(wb.panels).filter((pid) => wb.panels[pid]?.visible);
    for (const pid of panelIds) {
      const cfg = wb.panels[pid];
      const nodes = collectPanelSourceNodes(pid);
      if (!nodes.length) continue;
      const rect = clampPanelRect(cfg);
      const winEl = document.createElement("div");
      winEl.className = "orch-window" + (cfg.shaded ? " shaded" : "") + (cfg.maximized ? " maximized" : "");
      winEl.dataset.panelId = pid;
      winEl.style.left = `${rect.x}px`;
      winEl.style.top = `${rect.y}px`;
      winEl.style.width = `${rect.w}px`;
      winEl.style.height = `${rect.h}px`;
      winEl.style.zIndex = String(cfg.z || 10);
      topZ = Math.max(topZ, Number(cfg.z) || 10);

      winEl.innerHTML = `
        <div class="orch-win-header">
          <div class="orch-win-title"><span class="orch-win-grip">⋮⋮</span><span>${escapeHtml(panelTitle(pid))}</span></div>
          <div class="orch-win-actions">
            <button type="button" class="orch-win-btn" data-act="shade" title="Collapse">−</button>
            <button type="button" class="orch-win-btn" data-act="max" title="Maximize">□</button>
            <button type="button" class="orch-win-btn close" data-act="close" title="Close">×</button>
          </div>
        </div>
        <div class="orch-win-body ${pid === "map" ? "flush" : ""}"></div>
        <div class="orch-resize-handle"></div>
      `;
      const bodyEl = winEl.querySelector(".orch-win-body");
      const saved = [];
      for (const node of nodes) {
        const ph = document.createElement("div");
        ph.className = "orch-slot-placeholder hidden";
        ph.dataset.orchHome = pid;
        if (node.parentNode) {
          node.parentNode.insertBefore(ph, node);
          bodyEl.appendChild(node);
          saved.push({ node, placeholder: ph });
        }
      }
      mountedNodes.set(pid, saved);
      host.appendChild(winEl);
      makeWindowInteractive(winEl, pid, bodyEl);
    }
    renderOrchDock();
    setTimeout(() => {
      for (const pid of panelIds) refreshDataForPanel(pid);
    }, 40);
  }

  function applyLayoutPreset(presetName, resetRects = true) {
    wb.preset = ["standard", "orch", "map_focus", "war_room"].includes(presetName) ? presetName : "standard";
    const sel = $("layoutPresetSelect");
    if (sel) sel.value = wb.preset;

    if (resetRects) {
      const host = $("orchWindowsHost");
      const center = document.querySelector(".center-pane");
      const hw = Math.max(760, (center?.clientWidth || window.innerWidth - wb.rightWidth) - 12);
      const hh = Math.max(520, (center?.clientHeight || window.innerHeight - 136) - 48);
      const base = defaultOrchPanels();

      if (wb.preset === "orch") {
        const lw = Math.round(hw * 0.56);
        const rw = Math.max(280, hw - lw - 28);
        base.map = { visible: true, x: 10, y: 38, w: lw, h: Math.round(hh * 0.62), z: 12, shaded: false, maximized: false };
        base.clock = { visible: true, x: lw + 20, y: 38, w: rw, h: Math.round(hh * 0.44), z: 14, shaded: false, maximized: false };
        base.military = { visible: true, x: lw + 20, y: Math.round(hh * 0.44) + 48, w: rw, h: Math.max(180, hh - Math.round(hh * 0.44) - 56), z: 11, shaded: false, maximized: false };
        base.deltas = { visible: true, x: 10, y: Math.round(hh * 0.62) + 48, w: lw, h: Math.max(140, hh - Math.round(hh * 0.62) - 56), z: 10, shaded: false, maximized: false };
      } else if (wb.preset === "map_focus") {
        Object.keys(base).forEach((k) => { base[k].visible = false; });
        base.map = { visible: true, x: 6, y: 6, w: hw - 8, h: hh - 12, z: 10, shaded: false, maximized: false };
        base.clock = { visible: true, x: hw - 360, y: 18, w: 340, h: 250, z: 20, shaded: false, maximized: false };
      } else if (wb.preset === "war_room") {
        Object.keys(base).forEach((k) => { base[k].visible = false; });
        const lw = Math.round(hw * 0.52);
        const rw = Math.max(300, hw - lw - 26);
        base.map = { visible: true, x: 8, y: 36, w: lw, h: hh - 46, z: 11, shaded: false, maximized: false };
        base.military = { visible: true, x: lw + 18, y: 36, w: rw, h: Math.round((hh - 54) * 0.58), z: 12, shaded: false, maximized: false };
        base.clock = { visible: true, x: lw + 18, y: Math.round((hh - 54) * 0.58) + 46, w: rw, h: Math.max(160, hh - Math.round((hh - 54) * 0.58) - 56), z: 13, shaded: false, maximized: false };
      }
      wb.panels = base;
    }

    saveWorkbenchState();
    applySplitState();
    renderOrchWorkspace();
  }

  function popOutModule(panelId) {
    if (wb.preset === "standard") {
      applyLayoutPreset("orch", false);
    }
    if (!wb.panels[panelId]) wb.panels[panelId] = defaultOrchPanels()[panelId];
    wb.panels[panelId].visible = true;
    wb.panels[panelId].shaded = false;
    wb.panels[panelId].z = ++topZ;
    saveWorkbenchState();
    renderOrchWorkspace();
  }

  function initWorkspaceResizer() {
    const resizer = $("workspaceResizer");
    const ws = document.querySelector(".workspace");
    if (!resizer || !ws) return;
    resizer.addEventListener("pointerdown", (e) => {
      if (wb.councilCollapsed) return;
      e.preventDefault();
      ws.classList.add("resizing");
      const startX = e.clientX;
      const startW = wb.rightWidth;
      const onMove = (mv) => {
        const nextW = Math.max(280, Math.min(680, startW + (startX - mv.clientX)));
        wb.rightWidth = Math.round(nextW);
        document.documentElement.style.setProperty("--right-pane-width", `${wb.rightWidth}px`);
        if (state.activeTab === "map" || wb.preset !== "standard") drawGalaxy();
      };
      const onUp = () => {
        ws.classList.remove("resizing");
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        saveWorkbenchState();
        drawGalaxy();
      };
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    });
    resizer.addEventListener("dblclick", () => {
      wb.rightWidth = DEFAULT_RIGHT_WIDTH;
      saveWorkbenchState();
      applySplitState();
    });
  }

  // Drag-to-reorder & Pop-out grips on top-level tab cards
  function initCardReorderAndPopout() {
    const tabPanelIds = ["launcher", "schedule", "economy", "governance", "military", "events", "ai", "playbooks", "evolve"];
    const tabToOrchPanel = {
      schedule: "clock",
      economy: "economy",
      governance: "governance",
      military: "military",
      ai: "diplomacy",
      playbooks: "playbooks",
    };

    tabPanelIds.forEach((tabKey) => {
      const container = $(`tab-${tabKey}`);
      if (!container) return;
      const cards = Array.from(container.children).filter((el) => el.classList.contains("card") && !el.classList.contains("clock-banner"));
      cards.forEach((card, idx) => {
        if (!card.dataset.cardKey) card.dataset.cardKey = card.id || `${tabKey}_card_${idx}`;
        const h3 = card.querySelector("h3");
        if (!h3 || card.querySelector(".card-grip")) return;
        const tools = document.createElement("span");
        tools.className = "card-tools";
        const grip = document.createElement("span");
        grip.className = "card-grip";
        grip.textContent = "⋮⋮";
        grip.title = "Drag to reorder";
        tools.appendChild(grip);
        if (tabToOrchPanel[tabKey]) {
          const popBtn = document.createElement("button");
          popBtn.type = "button";
          popBtn.className = "card-popout-btn";
          popBtn.textContent = "⤢";
          popBtn.title = t("pop_out", "Float");
          popBtn.onclick = (e) => { e.stopPropagation(); popOutModule(tabToOrchPanel[tabKey]); };
          tools.appendChild(popBtn);
        }
        const headerRow = h3.parentElement;
        if (headerRow && headerRow.classList.contains("row-between")) {
          headerRow.appendChild(tools);
        } else {
          h3.style.display = "flex";
          h3.style.alignItems = "center";
          h3.appendChild(tools);
        }
        card.draggable = true;
        card.addEventListener("dragstart", (e) => {
          if (!e.target.classList.contains("card")) return;
          card.classList.add("dragging-card");
          e.dataTransfer?.setData("text/plain", card.dataset.cardKey);
        });
        card.addEventListener("dragend", () => {
          card.classList.remove("dragging-card");
          container.querySelectorAll(".drop-target").forEach((el) => el.classList.remove("drop-target"));
        });
        card.addEventListener("dragover", (e) => {
          e.preventDefault();
          if (!card.classList.contains("dragging-card")) card.classList.add("drop-target");
        });
        card.addEventListener("dragleave", () => card.classList.remove("drop-target"));
        card.addEventListener("drop", (e) => {
          e.preventDefault();
          card.classList.remove("drop-target");
          const dragging = container.querySelector(".dragging-card");
          if (!dragging || dragging === card) return;
          const allCards = Array.from(container.children).filter((el) => el.dataset.cardKey);
          const di = allCards.indexOf(dragging);
          const ti = allCards.indexOf(card);
          if (di < ti) container.insertBefore(dragging, card.nextSibling);
          else container.insertBefore(dragging, card);
          wb.cardOrder[tabKey] = Array.from(container.children)
            .filter((el) => el.dataset.cardKey)
            .map((el) => el.dataset.cardKey);
          saveWorkbenchState();
        });
      });

      // Restore saved card order
      const savedOrder = wb.cardOrder[tabKey];
      if (Array.isArray(savedOrder) && savedOrder.length) {
        const byKey = new Map();
        Array.from(container.children).forEach((el) => {
          if (el.dataset.cardKey) byKey.set(el.dataset.cardKey, el);
        });
        savedOrder.forEach((k) => {
          const el = byKey.get(k);
          if (el) container.appendChild(el);
        });
      }
    });
  }

  // ---------------- Spotlight Command Palette (Cmd+K / Ctrl+K) ----------------
  function buildCommandItems() {
    const items = [];
    const gLayout = t("cmd_group_layout", "Layouts");
    const gTabs = t("cmd_group_tabs", "Modules");
    const gGame = t("cmd_group_game", "Game");
    const gEnt = t("cmd_group_entities", "Entities");

    [
      ["standard", t("layout_standard", "Standard")],
      ["orch", t("layout_orch", "Free Canvas (Orch)")],
      ["map_focus", t("layout_map_focus", "Map Focus")],
      ["war_room", t("layout_war_room", "War Room")],
    ].forEach(([id, label]) => {
      items.push({ group: gLayout, label, hint: "layout", run: () => applyLayoutPreset(id, true) });
    });
    items.push({
      group: gLayout,
      label: t("toggle_council", "Toggle Council Sidebar"),
      hint: "⌘\\",
      run: () => { wb.councilCollapsed = !wb.councilCollapsed; saveWorkbenchState(); applySplitState(); },
    });
    items.push({
      group: gLayout,
      label: t("reset_layout", "Reset Layout"),
      hint: "reset",
      run: () => { localStorage.removeItem(WORKBENCH_STORAGE_KEY); wb.rightWidth = DEFAULT_RIGHT_WIDTH; wb.councilCollapsed = false; wb.cardOrder = {}; applyLayoutPreset("standard", true); },
    });
    if (window.__STELLARIS_NATIVE_HUD__ && window.webkit?.messageHandlers?.windowMode) {
      items.push({
        group: gLayout,
        label: t("compact_hud", "Compact HUD"),
        hint: "⌘⇧H",
        run: () => window.webkit.messageHandlers.windowMode.postMessage({ action: "toggleCompact" }),
      });
    }

    document.querySelectorAll(".tab[data-tab]").forEach((btn) => {
      items.push({
        group: gTabs,
        label: btn.textContent.trim(),
        hint: "tab",
        run: () => {
          if (wb.preset !== "standard") applyLayoutPreset("standard", false);
          switchTab(btn.dataset.tab);
        },
      });
    });

    items.push(
      { group: gGame, label: t("pause", "Pause"), hint: "Space", run: () => $("btnPause")?.click() },
      { group: gGame, label: t("resume", "Resume"), hint: "Space", run: () => $("btnResume")?.click() },
      { group: gGame, label: t("sync_snapshot", "Sync Snapshot"), hint: "sync", run: () => $("btnSync")?.click() },
      { group: gGame, label: t("run_7d", "+7d"), hint: "run_until", run: () => $("btnRun7d")?.click() },
      { group: gGame, label: t("run_30d", "+30d"), hint: "run_until", run: () => $("btnRun30d")?.click() },
      { group: gGame, label: t("run_next_event", "Next Event"), hint: "run_until", run: () => $("btnRunNextEvent")?.click() },
      { group: gGame, label: t("open_launcher", "Open Paradox Launcher"), hint: "⌘L", run: () => $("btnOpenLauncher")?.click() },
      { group: gGame, label: t("llm_settings", "LLM Settings"), hint: "API", run: openLlmModal },
      { group: gGame, label: t("mcp_setup", "MCP Setup"), hint: "MCP", run: openMcpModal },
      { group: gGame, label: t("clear_chat", "Clear Chat"), hint: "reset", run: () => $("btnClearChat")?.click() },
      { group: gGame, label: "中文 / English", hint: "i18n", run: () => { const next = state.uiLang === "zh-CN" ? "en-US" : "zh-CN"; $("langSelect").value = next; $("langSelect").dispatchEvent(new Event("change")); } },
    );

    const fleets = state.fleetsWars?.fleets || [];
    fleets.slice(0, 12).forEach((f) => {
      items.push({
        group: gEnt,
        label: `Fleet: ${f.name || f.id}`,
        hint: "military",
        run: () => { if (wb.preset !== "standard") applyLayoutPreset("standard", false); switchTab("military"); },
      });
    });
    return items;
  }

  function renderCmdPalette(query) {
    const list = $("cmdPaletteList");
    if (!list) return;
    const q = (query || "").trim().toLowerCase();
    const all = buildCommandItems();
    cmdFiltered = q ? all.filter((it) => `${it.group} ${it.label} ${it.hint}`.toLowerCase().includes(q)) : all;
    cmdSelectedIdx = Math.min(cmdSelectedIdx, Math.max(0, cmdFiltered.length - 1));
    if (!cmdFiltered.length) {
      list.innerHTML = `<div class="muted" style="padding:14px;text-align:center;">${escapeHtml(t("cmd_empty", "No matching commands."))}</div>`;
      return;
    }
    let lastGroup = "";
    list.innerHTML = cmdFiltered.map((it, idx) => {
      const gh = it.group !== lastGroup ? `<div class="cmd-group-label">${escapeHtml(it.group)}</div>` : "";
      lastGroup = it.group;
      return `${gh}<div class="cmd-item ${idx === cmdSelectedIdx ? "selected" : ""}" data-cmd-idx="${idx}"><span>${escapeHtml(it.label)}</span><span class="cmd-item-hint">${escapeHtml(it.hint)}</span></div>`;
    }).join("");
    list.querySelectorAll("[data-cmd-idx]").forEach((row) => {
      row.onclick = () => {
        const it = cmdFiltered[Number(row.dataset.cmdIdx)];
        closeCmdPalette();
        if (it) it.run();
      };
    });
  }

  function openCmdPalette() {
    const modal = $("cmdPaletteModal");
    const input = $("cmdPaletteInput");
    if (!modal || !input) return;
    modal.classList.remove("hidden");
    input.value = "";
    cmdSelectedIdx = 0;
    renderCmdPalette("");
    setTimeout(() => input.focus(), 10);
  }

  function closeCmdPalette() {
    $("cmdPaletteModal")?.classList.add("hidden");
  }

  $("btnCmdPalette") && ($("btnCmdPalette").onclick = openCmdPalette);
  $("cmdPaletteModal") && ($("cmdPaletteModal").onclick = (e) => { if (e.target.id === "cmdPaletteModal") closeCmdPalette(); });
  $("cmdPaletteInput") && ($("cmdPaletteInput").oninput = (e) => { cmdSelectedIdx = 0; renderCmdPalette(e.target.value); });
  $("cmdPaletteInput") && ($("cmdPaletteInput").onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); closeCmdPalette(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); cmdSelectedIdx = Math.min(cmdFiltered.length - 1, cmdSelectedIdx + 1); renderCmdPalette($("cmdPaletteInput").value); }
    else if (e.key === "ArrowUp") { e.preventDefault(); cmdSelectedIdx = Math.max(0, cmdSelectedIdx - 1); renderCmdPalette($("cmdPaletteInput").value); }
    else if (e.key === "Enter") {
      e.preventDefault();
      const it = cmdFiltered[cmdSelectedIdx];
      closeCmdPalette();
      if (it) it.run();
    }
  });

  $("layoutPresetSelect") && ($("layoutPresetSelect").onchange = (e) => applyLayoutPreset(e.target.value, true));
  $("btnToggleCouncil") && ($("btnToggleCouncil").onclick = () => {
    wb.councilCollapsed = !wb.councilCollapsed;
    saveWorkbenchState();
    applySplitState();
  });
  $("btnResetLayout") && ($("btnResetLayout").onclick = () => {
    try { localStorage.removeItem(WORKBENCH_STORAGE_KEY); } catch {}
    wb.rightWidth = DEFAULT_RIGHT_WIDTH;
    wb.councilCollapsed = false;
    wb.cardOrder = {};
    applyLayoutPreset("standard", true);
  });
  $("btnClearChat") && ($("btnClearChat").onclick = async () => {
    stopChatStream();
    await apiPost("/api/chat/clear", {});
    state.chatUserTurnCount = 0;
    const box = $("chatMessages");
    if (box) box.innerHTML = "";
    appendMsg("system", state.uiLang === "en-US" ? "Conversation history cleared." : "已清空当前对话上下文。");
  });

  // Global keyboard shortcuts (disabled while typing inside form fields)
  window.addEventListener("keydown", (e) => {
    const tag = (e.target?.tagName || "").toLowerCase();
    const typing = tag === "input" || tag === "textarea" || tag === "select" || e.target?.isContentEditable;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      const open = !$("cmdPaletteModal")?.classList.contains("hidden");
      if (open) closeCmdPalette(); else openCmdPalette();
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key === "\\") {
      e.preventDefault();
      wb.councilCollapsed = !wb.councilCollapsed;
      saveWorkbenchState();
      applySplitState();
      return;
    }
    if (e.key === "Escape") {
      if (state.chatStreaming) stopChatStream();
      closeCmdPalette();
      return;
    }
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.code === "Space") {
      e.preventDefault();
      if (state.status?.paused) $("btnResume")?.click();
      else $("btnPause")?.click();
    } else if (["1", "2", "3", "4", "5"].includes(e.key)) {
      const sp = Number(e.key) - 1;
      const sel = $("speedSelect");
      if (sel) { sel.value = String(sp); sel.dispatchEvent(new Event("change")); }
    }
  });

  function renderSessionMode(sessionMode, chatMode) {
    const badge = $("sessionModeBadge");
    if (badge) {
      const isLive = sessionMode === "live_command";
      badge.className = `badge ${isLive ? "badge-ok" : "badge-info"}`;
      badge.textContent = isLive ? t("session_live", "实时指挥") : t("session_review", "复盘讨论");
    }
    const sel = $("chatModeSelect");
    if (sel && chatMode) sel.value = chatMode;
  }

  function initChatComposerResizerAndHistory() {
    const resizer = $("chatInputResizer");
    const ta = $("chatInput");
    if (ta && wb && wb.chatInputHeight) {
      ta.style.height = `${Math.max(54, Math.min(360, Number(wb.chatInputHeight) || 74))}px`;
    }
    if (resizer && ta) {
      resizer.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        const startY = e.clientY;
        const startH = ta.getBoundingClientRect().height || 74;
        const onMove = (mv) => {
          const nextH = Math.max(54, Math.min(360, Math.round(startH + (startY - mv.clientY))));
          ta.style.height = `${nextH}px`;
          if (wb) wb.chatInputHeight = nextH;
        };
        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          saveWorkbenchState();
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      });
      resizer.addEventListener("dblclick", () => {
        ta.style.height = "74px";
        if (wb) { wb.chatInputHeight = 74; saveWorkbenchState(); }
      });
    }
    if ($("btnVoiceHistory")) {
      $("btnVoiceHistory").onclick = () => {
        const pop = $("voiceHistoryPopover");
        if (!pop) return;
        renderVoiceHistoryList();
        pop.classList.toggle("hidden");
      };
    }
    $("btnCloseVoiceHistory") && ($("btnCloseVoiceHistory").onclick = () => $("voiceHistoryPopover")?.classList.add("hidden"));
    $("btnClearVoiceHistory") && ($("btnClearVoiceHistory").onclick = () => {
      try { localStorage.removeItem(VOICE_HISTORY_KEY); } catch {}
      renderVoiceHistoryList();
    });
    $("chatModeSelect") && ($("chatModeSelect").onchange = async (e) => {
      const res = await apiPost("/api/chat/mode", { chat_mode: e.target.value });
      if (res.ok) renderSessionMode(res.session_mode, res.chat_mode);
    });
  }

  mountVoiceBars();
  initWorkspaceResizer();
  initCardReorderAndPopout();
  initChatComposerResizerAndHistory();
  applySplitState();
  if (!state.compactMode && wb.preset !== "standard") {
    applyLayoutPreset(wb.preset, false);
  }
  appendMsg(
    "ai",
    "欢迎来到 **Stellaris Council**。现在支持实时 **深度思考** 折叠展示、**Markdown** 排版与流式输出：\n- 按 `⌘K` 打开命令面板，或切换「自由悬浮 (Orch)」工作台自由拖动模块\n- 在「策略技巧库」勾选流派技巧，直接注入帝国战略议会\n- 游戏未启动时自动处于 **复盘讨论模式**，秒答局势分析",
    null,
    { noFooter: true }
  );
  refreshAll();
  window.addEventListener("resize", () => { drawGalaxy(); if (wb.preset !== "standard") renderOrchWorkspace(); });
  state.pollTimer = setInterval(() => {
    if (document.hidden || state.runUntilBusy) return;
    if (state.status?.bridge?.connected || state.compactMode) {
      loadAttention();
      loadActiveEvents();
    }
  }, state.compactMode ? 4000 : 8000);
})();
