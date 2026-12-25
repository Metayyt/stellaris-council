(() => {
  const savedOrient = (() => {
    try {
      return JSON.parse(localStorage.getItem("sc_map_orient") || "null");
    } catch { return null; }
  })();

  const state = {
    status: null,
    map: null,
    schedule: null,
    playbooks: null,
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
    webRec: null,
    voiceInputs: {},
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

  // ---------------- Native macOS / Browser Voice Input ----------------
  function setMicRecordingVisual(targetId, active) {
    document.querySelectorAll(".mic-btn").forEach((b) => {
      b.classList.toggle("recording", active && b.dataset.voiceTarget === targetId);
    });
  }

  function writeVoiceText(targetId, text) {
    const el = state.voiceInputs[targetId] || $(targetId);
    if (!el) return;
    el.value = text;
    el.focus();
  }

  window.__onNativeVoiceEvent = (ev) => {
    const tid = ev.targetId || state.activeVoiceTarget || "chatInput";
    if (ev.type === "start") {
      state.activeVoiceTarget = tid;
      setMicRecordingVisual(tid, true);
    } else if (ev.type === "partial" || ev.type === "final") {
      writeVoiceText(tid, ev.text || "");
      if (ev.type === "final") {
        setMicRecordingVisual(tid, false);
        state.activeVoiceTarget = null;
      }
    } else if (ev.type === "end") {
      setMicRecordingVisual(tid, false);
      state.activeVoiceTarget = null;
    } else if (ev.type === "error") {
      setMicRecordingVisual(tid, false);
      state.activeVoiceTarget = null;
      appendMsg("ai", `语音输入提示：${ev.error || "识别失败"}`);
    }
  };

  function stopAnyVoice() {
    if (window.__STELLARIS_NATIVE_VOICE__ && window.webkit?.messageHandlers?.voiceInput) {
      window.webkit.messageHandlers.voiceInput.postMessage({ action: "stop" });
    }
    if (state.webRec) {
      try { state.webRec.stop(); } catch {}
      state.webRec = null;
    }
    if (state.activeVoiceTarget) {
      setMicRecordingVisual(state.activeVoiceTarget, false);
      state.activeVoiceTarget = null;
    }
  }

  function toggleVoice(targetId) {
    if (state.activeVoiceTarget === targetId) {
      stopAnyVoice();
      return;
    }
    stopAnyVoice();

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

    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      appendMsg("ai", "当前环境不支持网页语音识别；请直接使用 Stellaris Council.app，或使用系统听写（连按两次 Fn）。");
      return;
    }
    const rec = new SR();
    rec.lang = state.voiceLocale;
    rec.interimResults = true;
    rec.continuous = false;
    state.webRec = rec;
    state.activeVoiceTarget = targetId;
    setMicRecordingVisual(targetId, true);
    rec.onresult = (e) => {
      let text = "";
      for (let i = 0; i < e.results.length; i++) text += e.results[i][0].transcript;
      writeVoiceText(targetId, text);
    };
    rec.onerror = (e) => {
      appendMsg("ai", `语音识别提示：${e.error}`);
      stopAnyVoice();
    };
    rec.onend = () => {
      setMicRecordingVisual(targetId, false);
      state.activeVoiceTarget = null;
      state.webRec = null;
    };
    rec.start();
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

      const input = document.createElement("input");
      input.id = inputId;
      input.className = "voice-input";
      input.placeholder = placeholder;
      state.voiceInputs[inputId] = input;

      const sendBtn = document.createElement("button");
      sendBtn.type = "button";
      sendBtn.className = "btn btn-sm btn-primary";
      sendBtn.textContent = bar.classList.contains("voice-bar-compact") ? t("execute") : t("send_to_ai");

      const fire = () => {
        const text = input.value.trim();
        if (!text) return;
        input.value = "";
        sendChat(text, scope);
      };
      sendBtn.onclick = fire;
      input.onkeydown = (e) => {
        if (e.key === "Enter") { e.preventDefault(); fire(); }
      };

      bar.innerHTML = "";
      bar.appendChild(micBtn);
      bar.appendChild(input);
      bar.appendChild(sendBtn);
    });

    $("btnMicChat").dataset.voiceTarget = "chatInput";
    $("btnMicChat").onclick = () => toggleVoice("chatInput");
    $("btnMicDoctrine").dataset.voiceTarget = "doctrineText";
    $("btnMicDoctrine").onclick = () => toggleVoice("doctrineText");
    $("btnVoiceLang").onclick = () => {
      state.voiceLocale = state.voiceLocale === "zh-CN" ? "en-US" : "zh-CN";
      $("btnVoiceLang").textContent = state.voiceLocale === "zh-CN" ? "中文" : "EN";
    };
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

    const pausedStr = st.paused === true ? t("pause") : st.paused === false ? `${(st.speed ?? 0) + 1}x` : "Snapshot";
    $("dateBadge").textContent = `${st.date || "--"} · ${pausedStr}`;
    if (st.speed !== null && st.speed !== undefined) $("speedSelect").value = String(st.speed);

    const evoBadge = $("evolveCountBadge");
    const evoN = Number(st.pending_evolutions_count || 0);
    evoBadge.textContent = String(evoN);
    evoBadge.classList.toggle("hidden", evoN === 0);

    $("doctrineText").value = st.doctrine?.doctrine_text || "";
    $("executionMode").value = st.doctrine?.execution_mode || "semi_auto";
    renderPending(st.pending_actions || []);
    renderProcessInfo(st.process);

    await Promise.all([
      loadSchedule(),
      loadMap(),
      loadEmpire(),
      loadSafety(),
      loadAiEmpires(),
      loadPlaybooks(),
      loadEvolveProposals(),
    ]);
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
    $("pendingCount").textContent = items.length;
    const box = $("pendingList");
    if (!items.length) {
      box.innerHTML = `<div class="muted">—</div>`;
      return;
    }
    box.innerHTML = items.map((p) => {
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
    await Promise.all([loadSchedule(), loadEmpire(), loadSafety()]);
  };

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

  function appendMsg(role, text, traces) {
    const box = $("chatMessages");
    const div = document.createElement("div");
    div.className = `msg ${role === "user" ? "msg-user" : "msg-ai"}`;
    div.textContent = text;
    if (traces?.length) {
      const tr = document.createElement("div");
      tr.className = "tool-trace";
      tr.textContent = traces.map(trc => `${trc.tool} (${trc.summary})`).join(" → ");
      div.appendChild(tr);
    }
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }

  async function sendChat(customText, scope) {
    const text = (customText ?? $("chatInput").value).trim();
    if (!text) return;
    if (!customText) $("chatInput").value = "";
    appendMsg("user", text);
    const res = await apiPost("/api/chat", {
      message: text,
      target_empire_id: state.targetEmpireId,
      ui_context: currentUiContext(scope),
    });
    appendMsg("ai", res.reply || res.error || "(empty)", res.tool_traces);
    renderPending(res.pending_actions || []);
    loadEvolveProposals();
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
    btn.onclick = () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      state.activeTab = btn.dataset.tab;
      $(`tab-${btn.dataset.tab}`).classList.add("active");
      if (btn.dataset.tab === "map") drawGalaxy();
      if (btn.dataset.tab === "schedule") loadSchedule();
      if (btn.dataset.tab === "playbooks") loadPlaybooks();
      if (btn.dataset.tab === "evolve") loadEvolveProposals();
    };
  });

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
  $("btnSendChat").onclick = () => sendChat();
  $("chatInput").onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendChat(); }
  };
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

  mountVoiceBars();
  appendMsg("ai", "欢迎来到 Stellaris Council。你可以切换中/英文界面、在「策略技巧库」勾选流派技巧注入 AI、在星图上调整朝向或框选星域，并通过「自我进化」审批 AI 提出的启动台改进补丁。");
  refreshAll();
  window.addEventListener("resize", drawGalaxy);
})();
