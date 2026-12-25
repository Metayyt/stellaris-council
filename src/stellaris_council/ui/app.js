(() => {
  const state = {
    status: null,
    map: null,
    schedule: null,
    targetEmpireId: null,
    activeTab: "launcher",
    selectedSystemId: null,
    selectedSystemName: null,
    cam: { x: 0, y: 0, zoom: 1.25 },
    dragging: false,
    lastMouse: { x: 0, y: 0 },
    llmPresets: [],
    selectedPreset: "deepseek",
    voiceLocale: "zh-CN",
    activeVoiceTarget: null,
    webRec: null,
    voiceInputs: {},
  };

  const $ = (id) => document.getElementById(id);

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

  function currentUiContext(scope) {
    return {
      active_tab: state.activeTab,
      sub_window: scope || state.activeTab,
      target_empire_id: state.targetEmpireId,
      selected_system_id: state.selectedSystemId,
      selected_system_name: state.selectedSystemName,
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
      appendMsg("ai", "当前浏览器不支持网页语音识别；请直接使用原生 Stellaris Council.app，或在文本框中使用系统听写（连按两下 Fn / 麦克风键）。");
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
      const placeholder = bar.dataset.placeholder || "用语音或自然语言指导 AI…";
      const inputId = `voice_in_${scope}`;
      const micBtn = document.createElement("button");
      micBtn.type = "button";
      micBtn.className = bar.classList.contains("voice-bar-compact") ? "mic-btn mic-btn-sm" : "mic-btn";
      micBtn.dataset.voiceTarget = inputId;
      micBtn.title = "点击开始/停止语音输入";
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
      sendBtn.textContent = bar.classList.contains("voice-bar-compact") ? "执行" : "发给 AI";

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
      : proc.state === "running_uninjected_steam_arg"
        ? "运行中（未注入）"
        : proc.state === "running_uninjected"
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
          <td>${sp.steam_launch_arg_bug ? `<span class="badge badge-warn">Steam 脚本参数未执行</span>` : "正常"}</td>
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
          <td colspan="3" class="muted">等待点击「开始/继续游戏」启动群星</td>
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
        <button class="btn btn-sm btn-primary" onclick="window._openLauncher()">打开 Paradox 启动器</button>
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

    const bb = $("bridgeBadge");
    if (st.bridge?.connected && st.bridge?.mode === "active") {
      bb.className = "badge badge-ok";
      bb.textContent = `已注入 PID ${st.bridge.pid}`;
    } else if (st.process?.stellaris_processes?.length) {
      bb.className = "badge badge-warn";
      bb.textContent = `游戏运行中 (未注入 PID ${st.process.stellaris_processes[0].pid})`;
    } else {
      bb.className = "badge badge-neutral";
      bb.textContent = "存档就绪（未注入）";
    }

    const fogEl = $("fogBadge");
    if (st.fog_of_war?.enabled) {
      fogEl.className = "badge badge-fog";
      fogEl.textContent = st.fog_of_war?.active_on_save ? "迷雾掩码已生效" : "迷雾掩码已启用";
    } else {
      fogEl.className = "badge badge-warn";
      fogEl.textContent = "迷雾已关闭";
    }

    renderLlmBadge(st.llm);

    const pausedStr = st.paused === true ? "暂停" : st.paused === false ? `运行 ${(st.speed ?? 0) + 1}x` : "静态快照";
    $("dateBadge").textContent = `${st.date || "--"} · ${pausedStr}`;
    if (st.speed !== null && st.speed !== undefined) {
      $("speedSelect").value = String(st.speed);
    }

    $("doctrineText").value = st.doctrine?.doctrine_text || "";
    $("executionMode").value = st.doctrine?.execution_mode || "semi_auto";
    renderPending(st.pending_actions || []);
    renderProcessInfo(st.process);

    await Promise.all([loadSchedule(), loadMap(), loadEmpire(), loadSafety(), loadAiEmpires()]);
  }

  // ---------------- Unified Schedule & Agenda Tab ----------------
  async function loadSchedule() {
    const sc = await apiGet(`/api/schedule?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
    state.schedule = sc;
    const clk = sc.clock || {};
    $("schedClockDate").textContent = `日期 ${clk.date || "--"}（tick ${clk.tick ?? "--"}）`;
    $("schedClockSpeed").textContent = `速率：${clk.speed_label || "未知"}｜注入：${clk.in_game ? "已连接" : "未连接（静态快照）"}`;
    const stEl = $("schedClockState");
    if (clk.paused === true) {
      stEl.className = "badge badge-warn"; stEl.textContent = "已暂停";
    } else if (clk.paused === false) {
      stEl.className = "badge badge-ok"; stEl.textContent = "运行中";
    } else {
      stEl.className = "badge badge-neutral"; stEl.textContent = "静态快照";
    }

    if (sc.error || !sc.is_player) {
      $("schedAgendaBody").innerHTML = `<div class="muted">${escapeHtml(sc.error || "非玩家帝国的日程与议程受迷雾保护。")}</div>`;
      $("schedResearchBody").innerHTML = `<div class="muted">受迷雾保护</div>`;
      $("schedSituationsBody").innerHTML = `<div class="muted">受迷雾保护</div>`;
      $("schedFocusBody").innerHTML = `<div class="muted">受迷雾保护</div>`;
      $("schedCooldownsBody").innerHTML = `<div class="muted">受迷雾保护</div>`;
      document.querySelector("#schedIncomingTable tbody").innerHTML = `<tr><td colspan="4" class="muted">受迷雾保护</td></tr>`;
      document.querySelector("#schedQueuesTable tbody").innerHTML = `<tr><td colspan="3" class="muted">受迷雾保护</td></tr>`;
      document.querySelector("#schedFirstContactTable tbody").innerHTML = `<tr><td colspan="4" class="muted">受迷雾保护</td></tr>`;
      return;
    }

    const ag = sc.council_agenda || {};
    const pct = Math.max(0, Math.min(100, Number(ag.progress || 0)));
    $("schedAgendaBody").innerHTML = `
      <div><b>当前议程：</b>${escapeHtml(ag.agenda_label || ag.agenda || "无")}</div>
      <div class="progress-track"><div class="progress-fill" style="width:${pct}%;"></div></div>
      <div class="mini-meta">进度 ${pct.toFixed(1)}%｜下次选举：${escapeHtml(ag.next_election || "--")}</div>
      ${(ag.positions || []).length ? `<div class="mini-meta">内阁席位：${ag.positions.map(p => escapeHtml(p.type || p.id)).join("、")}</div>` : ""}
      ${(ag.cooldowns || []).length ? `<div class="mini-meta">冷却中议程：${ag.cooldowns.map(c => escapeHtml(c.label || c.key)).join("、")}</div>` : ""}
    `;

    $("schedResearchBody").innerHTML = (sc.current_research || []).map(r => `
      <div style="margin-bottom:6px;">
        <b>${escapeHtml(r.area)}</b>：${escapeHtml(r.label)}
        <span class="badge badge-info">已积累 ${r.progress}</span>
      </div>
    `).join("") || `<div class="muted">当前无进行中科研记录。</div>`;

    document.querySelector("#schedIncomingTable tbody").innerHTML = (sc.incoming_actions || []).map(a => `
      <tr>
        <td><b>${escapeHtml(a.action_type)}</b></td>
        <td>${escapeHtml(a.actor_name)}</td>
        <td>${escapeHtml(a.timeout || "--")}</td>
        <td>${a.waiting_for_vote ? `<span class="badge badge-warn">待表决</span>` : `<span class="badge badge-info">待答复</span>`}</td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">暂无待答复外交提议。</td></tr>`;

    $("schedSituationsBody").innerHTML = (sc.situations || []).map(s => `
      <div style="margin-bottom:8px;">
        <b>${escapeHtml(s.label || s.type)}</b> <span class="badge badge-info">阶段 ${s.stage}</span>
        <div class="mini-meta">进度 ${s.progress}（月变动 ${s.last_month_progress >= 0 ? "+" : ""}${s.last_month_progress}）｜方案：${escapeHtml(s.approach || "--")}｜已持续 ${s.elapsed_months} 月</div>
      </div>
    `).join("") || `<div class="muted">暂无进行中的局势。</div>`;

    document.querySelector("#schedQueuesTable tbody").innerHTML = (sc.build_queues || []).map(q => `
      <tr>
        <td><b>${escapeHtml(q.type)}</b></td>
        <td>${escapeHtml(q.location_id || "--")}</td>
        <td><span class="badge badge-info">${q.item_count} 项</span></td>
      </tr>
    `).join("") || `<tr><td colspan="3" class="muted">暂无活跃建造队列。</td></tr>`;

    document.querySelector("#schedFirstContactTable tbody").innerHTML = (sc.first_contacts || []).map(fc => `
      <tr>
        <td><b>${escapeHtml(fc.code_name)}</b></td>
        <td>${escapeHtml(fc.stage)}</td>
        <td>${fc.clues}</td>
        <td><span class="badge badge-warn">${fc.days_left} 天</span></td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">暂无进行中的首次接触。</td></tr>`;

    $("schedFocusBody").innerHTML = (sc.focus_cards || []).map(f =>
      `<span class="badge badge-info" style="margin:2px 4px 2px 0;">${escapeHtml(f.label || f.type)}</span>`
    ).join("") || `<div class="muted">暂无激活焦点卡片。</div>`;

    $("schedCooldownsBody").innerHTML = (sc.policy_cooldowns || []).length
      ? `<b>政策最近修改：</b>` + sc.policy_cooldowns.map(c => `${escapeHtml(c.label)}(${escapeHtml(c.last_changed)})`).join("、")
      : `暂无政策冷却记录。`;
    $("schedTradesBody").innerHTML = (sc.trade_deal_schedule || []).length
      ? `<b>活跃贸易日程：</b>` + sc.trade_deal_schedule.slice(0, 6).map(t => `${escapeHtml(t.counterparty_name)}(${escapeHtml(t.date)})`).join("、")
      : `暂无活跃贸易协定。`;
  }

  function renderPending(items) {
    $("pendingCount").textContent = items.length;
    const box = $("pendingList");
    if (!items.length) {
      box.innerHTML = `<div class="muted">暂无待确认操作。</div>`;
      return;
    }
    box.innerHTML = items.map((p) => {
      const blocked = p.guard?.risk_level === "blocked";
      return `
        <div class="pending-item">
          <div><b>${escapeHtml(p.summary)}</b> <span class="badge ${blocked ? "badge-danger" : "badge-warn"}">${escapeHtml(p.guard?.risk_level || "safe")}</span></div>
          <div class="muted" style="margin:3px 0;">${escapeHtml(p.guard?.reason || p.rationale)}</div>
          <div style="display:flex;gap:6px;">
            <button class="btn btn-xs ${blocked ? "btn-danger" : "btn-primary"}" onclick="window._approve('${p.id}', ${blocked})">
              ${blocked ? "强制执行" : "批准执行"}
            </button>
            <button class="btn btn-xs" onclick="window._reject('${p.id}')">拒绝</button>
          </div>
        </div>
      `;
    }).join("");
  }

  window._approve = async (id, force) => {
    const res = await apiPost("/api/action/approve", { id, force_override: force });
    appendMsg("ai", res.ok ? `已执行：${res.detail}` : `执行未完成：${res.detail || res.error}`);
    await refreshAll();
  };
  window._reject = async (id) => {
    await apiPost("/api/action/reject", { id });
    await refreshAll();
  };
  window._openLauncher = async () => {
    const res = await apiPost("/api/launcher/open", { with_mt: true });
    if (res.ok) {
      appendMsg("ai", `已打开官方 Paradox 启动器（PID ${res.pid}），已挂载注入配置目录：${res.profile_dir}\n请在启动器内选择播放集并点击「开始/继续游戏」。`);
    } else {
      appendMsg("ai", `打开启动器失败：${res.error}`);
    }
    setTimeout(async () => renderProcessInfo(await apiGet("/api/process?force=1")), 1500);
  };

  async function loadMap() {
    const m = await apiGet("/api/map");
    state.map = m;
    const s = m.summary || {};
    $("mapSummary").textContent =
      `已知星系 ${s.total_systems || 0}｜本国 ${s.owned_systems || 0}｜已知咽喉 ${s.empire_chokepoints?.length || 0}｜接壤 ${(s.border_neighbor_names || []).join("、") || "暂无"}`;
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

    ctx.strokeStyle = "rgba(148, 197, 255, 0.24)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (const [a, b] of state.map.edges || []) {
      const sa = byId[a], sb = byId[b];
      if (!sa || !sb) continue;
      ctx.moveTo(cx + sa.x * z, cy - sa.y * z);
      ctx.lineTo(cx + sb.x * z, cy - sb.y * z);
    }
    ctx.stroke();

    const pid = state.map.player_id;
    for (const sys of state.map.systems) {
      const sx = cx + sys.x * z;
      const sy = cy - sys.y * z;
      const isFringe = sys.visibility === "sensor_fringe";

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
        ctx.lineWidth = 1.7;
        ctx.beginPath();
        ctx.arc(sx, sy, 7, 0, Math.PI * 2);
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
  }

  async function onMapClick(ev) {
    if (!state.map) return;
    const canvas = $("galaxyCanvas");
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const cx = canvas.width / 2 + state.cam.x;
    const cy = canvas.height / 2 + state.cam.y;
    const z = state.cam.zoom;

    let best = null, bestDist = 14;
    for (const sys of state.map.systems) {
      const d = Math.hypot(mx - (cx + sys.x * z), my - (cy - sys.y * z));
      if (d < bestDist) { bestDist = d; best = sys; }
    }
    if (!best) return;
    const detail = await apiGet(`/api/system?id=${encodeURIComponent(best.id)}`);
    if (detail.error) return;
    state.selectedSystemId = detail.id;
    state.selectedSystemName = detail.name;
    $("sysName").textContent = `${detail.name}`;
    $("sysBody").innerHTML = `
      <div class="mini-meta">可见度：${detail.visibility === "sensor_fringe" ? "边缘未探索（已屏蔽内部细节）" : "已探索"}</div>
      <div class="mini-meta">归属：${escapeHtml(detail.owner_name || "无主/未知")}</div>
      <div class="mini-meta">恒星：${escapeHtml(detail.star_class)}｜咽喉：${detail.is_chokepoint ? "是" : "否"}</div>
      <div class="mini-meta">已知邻接：${(detail.neighbors || []).map(n => escapeHtml(n.name)).join("、") || "无"}</div>
      ${detail.colonies?.length ? `<div style="margin-top:6px;"><b>可见殖民地：</b>${detail.colonies.map(c => `<div>• ${escapeHtml(c.name)} (${escapeHtml(c.designation)}${c.stability !== null ? `, 稳定 ${c.stability}` : ""})</div>`).join("")}</div>` : ""}
    `;
    $("systemInspector").classList.remove("hidden");
  }

  async function loadSafety() {
    const rep = await apiGet(`/api/safety?empire_id=${encodeURIComponent(state.targetEmpireId || "")}`);
    $("tradeAlerts").innerHTML = (rep.alerts || []).map(a =>
      `<div class="badge ${a.severity === "danger" ? "badge-danger" : "badge-warn"}" style="display:flex;margin-bottom:6px;border-radius:7px;padding:7px 10px;white-space:normal;">${escapeHtml(a.message)}</div>`
    ).join("") || `<div class="badge badge-ok" style="display:flex;margin-bottom:6px;border-radius:7px;padding:7px 10px;">活跃贸易协定储备充足，无月结断约风险。</div>`;

    document.querySelector("#tradeDealsTable tbody").innerHTML = (rep.deals || []).map(d => `
      <tr>
        <td>${escapeHtml(d.id)}</td>
        <td><b>${escapeHtml(d.counterparty_name)}</b></td>
        <td>${Object.entries(d.outflow || {}).map(([k,v]) => `${k}: -${v}`).join(", ") || "-"}</td>
        <td>${Object.entries(d.inflow || {}).map(([k,v]) => `${k}: +${v}`).join(", ") || "-"}</td>
        <td>${escapeHtml(d.date)}</td>
      </tr>
    `).join("") || `<tr><td colspan="5" class="muted">当前无活跃贸易协定</td></tr>`;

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
    }).join("") || `<tr><td colspan="8" class="muted">当前目标帝国的内部库存受迷雾保护或未公开。</td></tr>`;
  }

  async function loadEmpire() {
    const emp = await apiGet(`/api/empire?id=${encodeURIComponent(state.targetEmpireId || "")}`);
    if (emp.error) {
      $("planetsGrid").innerHTML = `<div class="muted">${escapeHtml(emp.error)}</div>`;
      return;
    }

    $("planetsGrid").innerHTML = (emp.planets || []).map(pl => `
      <div class="mini-card">
        <div class="mini-title">${escapeHtml(pl.name)} <span class="badge badge-info">${escapeHtml(pl.designation)}</span></div>
        <div class="mini-meta">
          ${pl.stability !== null ? `稳定 ${pl.stability}｜` : ""}
          ${pl.num_pops !== null ? `人口 ${pl.num_pops}｜` : ""}
          ${pl.free_housing !== null ? `空房 ${pl.free_housing}/${pl.total_housing}` : `尺寸 ${pl.size}`}
        </div>
        ${(pl.build_queue_summary || []).length ? `<div class="mini-meta" style="color:var(--accent);">${escapeHtml(pl.build_queue_summary.join("、"))}</div>` : ""}
        ${emp.is_player ? `
          <div class="mini-meta">区划: ${Object.entries(pl.districts || {}).map(([k,v]) => `${k}×${v}`).join(", ") || "无"}</div>
          <div style="display:flex;gap:6px;">
            <select id="desig_${pl.id}" style="flex:1;border:1px solid var(--border-strong);border-radius:5px;padding:3px;">
              ${["research_world","industrial_world","mining_world","generator_world","agricultural_world","trade_world","unity_world","fortress_world"].map(d =>
                `<option value="${d}" ${pl.designation===d?"selected":""}>${d}</option>`).join("")}
            </select>
            <button class="btn btn-xs btn-primary" onclick="window._setDirective('${pl.id}')">应用</button>
          </div>
        ` : `<div class="mini-meta">受情报等级保护</div>`}
      </div>
    `).join("") || `<div class="muted">当前情报等级下无可见殖民地详情。</div>`;

    $("techGrid").innerHTML = ["physics", "society", "engineering"].map(area => {
      const items = (emp.tech_alternatives || {})[area] || [];
      return `
        <div class="mini-card">
          <div class="mini-title">${area}</div>
          ${items.map(t => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:5px 0;border-bottom:1px solid #edf1f7;">
              <span>${escapeHtml(t.label)}</span>
              <button class="btn btn-xs" onclick="window._pickTech('${t.key}')">研究</button>
            </div>
          `).join("") || `<div class="muted">未公开 / 无备选</div>`}
        </div>
      `;
    }).join("");

    $("edictsGrid").innerHTML = (emp.edicts || []).map(ed => `
      <div class="mini-card ${ed.active ? "active-item" : ""}">
        <div class="mini-title">${escapeHtml(ed.label)}</div>
        <div class="mini-meta">${escapeHtml(ed.key)}</div>
        ${emp.is_player ? `<button class="btn btn-xs ${ed.active ? "btn-danger" : "btn-primary"}" onclick="window._toggleEdict('${ed.key}', ${!ed.active})">${ed.active ? "关闭法令" : "启用法令"}</button>` : ""}
      </div>
    `).join("") || `<div class="muted">无可见法令（需要情报 ≥ 60）。</div>`;

    $("policiesGrid").innerHTML = (emp.policies || []).map(pol => `
      <div class="mini-card">
        <div class="mini-title">${escapeHtml(pol.label)}</div>
        <div class="mini-meta">${escapeHtml(pol.key)}${pol.cooldown_date ? ` · 上次修改 ${escapeHtml(pol.cooldown_date)}` : ""}</div>
        <select ${emp.is_player ? "" : "disabled"} onchange="window._setPolicy('${pol.key}', this.value)" style="width:100%;border:1px solid var(--border-strong);border-radius:5px;padding:4px;">
          ${(pol.options || []).map(o => `<option value="${escapeHtml(o.key)}" ${o.key===pol.selected?"selected":""}>${escapeHtml(o.label)}</option>`).join("")}
        </select>
      </div>
    `).join("") || `<div class="muted">无可见政策（需要情报 ≥ 60）。</div>`;

    $("activeEventsList").innerHTML = (emp.active_events || []).map(ev => `
      <div class="mini-card" style="margin-bottom:6px;">
        <div class="mini-title">${escapeHtml(ev.name || ev.id)}</div>
        <div class="mini-meta">事件链：${escapeHtml(ev.event_chain || "--")}</div>
      </div>
    `).join("") || `<div class="muted">当前无可见线索（POI）。</div>`;
  }

  window._setDirective = async (pid) => {
    const desig = $(`desig_${pid}`).value;
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "set_designation", planet_id: pid,
      payload: { designation: desig }, rationale: `UI 规划星球为 ${desig}`,
    });
    appendMsg("ai", `星球规划指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._pickTech = async (key) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "select_research",
      payload: { tech: key }, summary: `研究科技 ${key}`, rationale: "UI 选择研究科技",
    });
    appendMsg("ai", `科技指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._toggleEdict = async (key, enable) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "toggle_edict",
      payload: { edict: key, enable }, summary: `${enable ? "启用" : "关闭"}法令 ${key}`,
      rationale: `UI ${enable ? "启用" : "关闭"}法令`,
    });
    appendMsg("ai", `法令指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };
  window._setPolicy = async (policy, option) => {
    const res = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "set_policy",
      payload: { policy, option }, summary: `修改政策 ${policy} -> ${option}`,
      rationale: "UI 修改帝国政策",
    });
    appendMsg("ai", `政策指令：${res.status} — ${res.detail || res.pending_id || ""}`);
    await refreshAll();
  };

  async function loadAiEmpires() {
    const data = await apiGet("/api/ai_empires");
    const sel = $("targetEmpire");
    const prev = state.targetEmpireId || data.player_id;
    const validIds = new Set([data.player_id, ...(data.empires || []).map(a => a.id)]);
    sel.innerHTML = `<option value="${data.player_id}">玩家帝国 (${escapeHtml(state.status?.player_name || data.player_id)})</option>` +
      (data.empires || []).map(a => `<option value="${a.id}">${escapeHtml(a.name)} (#${a.id}, 情报 ${a.intel})</option>`).join("");
    sel.value = validIds.has(prev) ? prev : data.player_id;

    document.querySelector("#aiTable tbody").innerHTML = (data.empires || []).map(a => `
      <tr>
        <td>${escapeHtml(a.id)}</td>
        <td><b>${escapeHtml(a.name)}</b></td>
        <td><span class="badge badge-info">${a.intel} (${a.intel_tier})</span></td>
        <td>${escapeHtml(a.behavior)}</td>
        <td>${a.military_power !== null ? a.military_power : a.relative_military}</td>
        <td>${a.economy_power !== null ? a.economy_power : a.relative_economy}</td>
        <td>${a.tech_power !== null ? a.tech_power : a.relative_tech}</td>
        <td>${a.border_jumps ?? "-"}</td>
        <td><span class="badge ${a.threat_score >= 60 ? "badge-danger" : a.threat_score >= 30 ? "badge-warn" : "badge-neutral"}">${a.threat_score}</span></td>
        <td><button class="btn btn-xs btn-primary" onclick="window._switchEmpire('${a.id}')">切换查看</button></td>
      </tr>
    `).join("") || `<tr><td colspan="10" class="muted">当前尚未与其他文明建立通讯。</td></tr>`;
  }

  window._switchEmpire = async (eid) => {
    state.targetEmpireId = eid;
    $("targetEmpire").value = eid;
    await Promise.all([loadSchedule(), loadEmpire(), loadSafety()]);
  };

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
      tr.textContent = "工具轨迹：" + traces.map(t => `${t.tool} (${t.summary})`).join(" → ");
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
    appendMsg("ai", res.reply || res.error || "(无响应)", res.tool_traces);
    renderPending(res.pending_actions || []);
  }

  // ---------------- Native LLM Preset Modal ----------------
  function renderPresetCards() {
    const grid = $("llmPresetGrid");
    const cur = state.status?.llm || {};
    const savedSet = new Set(cur.saved_key_presets || []);
    grid.innerHTML = state.llmPresets.map((p) => {
      const sel = p.id === state.selectedPreset ? "selected" : "";
      const mark = savedSet.has(p.id) ? " · 已存Key" : (!p.needs_key ? " · 免Key" : "");
      return `
        <button type="button" class="preset-card ${sel}" data-preset="${p.id}">
          <div class="preset-name">${escapeHtml(p.label)}</div>
          <div class="preset-sub">${escapeHtml(p.provider === "gemini" ? "Gemini REST" : "OpenAI 兼容")}${mark}</div>
        </button>
      `;
    }).join("");

    grid.querySelectorAll(".preset-card").forEach((card) => {
      card.onclick = () => selectPreset(card.dataset.preset, false);
    });
  }

  function populateModelList(models) {
    const dl = $("llmModelList");
    dl.innerHTML = (models || []).map((m) => `<option value="${escapeHtml(m)}"></option>`).join("");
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
    $("llmKeyStatus").textContent = mask
      ? `已记忆该服务商 Key：${mask}（留空则继续使用）`
      : meta.doc_hint || "";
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
      box.textContent = `✓ 连通成功！延迟 ${res.latency_ms} ms｜模型 ${res.model}｜回复：${res.reply_preview}`;
    } else {
      box.classList.add("err");
      box.textContent = `✕ 连接失败（${res.latency_ms || 0} ms）：${res.error || "未知错误"}${res.hint ? `\n建议：${res.hint}` : ""}`;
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
    const origin = window.location.origin;
    $("mcpHttpUrl").textContent = `${origin}/mcp`;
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
    };
  });

  $("targetEmpire").onchange = (e) => window._switchEmpire(e.target.value);
  $("btnOpenLauncher").onclick = window._openLauncher;
  $("btnHeroOpenLauncher").onclick = window._openLauncher;
  $("btnRefreshProcess").onclick = async () => renderProcessInfo(await apiGet("/api/process?force=1"));

  const doClock = async (body) => {
    const r = await apiPost("/api/clock", body);
    if (!r.ok && r.detail) appendMsg("ai", `时钟控制：${r.detail}`);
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

  $("btnFinishAgenda").onclick = async () => {
    const r = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "finish_agenda",
      summary: "完成当前内阁议程", rationale: "UI 完成内阁议程",
    });
    appendMsg("ai", `议程指令：${r.status} — ${r.detail || r.pending_id || ""}`);
    await refreshAll();
  };
  $("btnEarlyFinishAgenda").onclick = async () => {
    const r = await apiPost("/api/action/direct", {
      empire_id: state.targetEmpireId, kind: "early_finish_agenda",
      summary: "提前结束当前内阁议程", rationale: "UI 提前结束内阁议程",
    });
    appendMsg("ai", `议程指令：${r.status} — ${r.detail || r.pending_id || ""}`);
    await refreshAll();
  };

  $("btnSync").onclick = async () => {
    const r = await apiPost("/api/clock", { action: "sync" });
    appendMsg("ai", r.ok ? `已同步快照：${r.date} (${r.synced_via})` : `同步失败：${r.error}`);
    refreshAll();
  };
  $("btnSaveDoctrine").onclick = async () => {
    await apiPost("/api/doctrine", {
      doctrine_text: $("doctrineText").value,
      execution_mode: $("executionMode").value,
    });
    appendMsg("ai", "执政方针与托管模式已保存。");
  };
  $("btnSendChat").onclick = () => sendChat();
  $("chatInput").onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendChat(); }
  };
  document.querySelectorAll(".chip").forEach((c) => { c.onclick = () => sendChat(c.dataset.q); });

  $("btnKbSearch").onclick = doKbSearch;
  $("btnAskAiEvent").onclick = () => {
    const q = $("kbQuery").value.trim();
    if (q) sendChat(`请查阅事件/机制 "${q}" 的本地脚本和 Wiki，按我的执政方针与帝国思潮推荐最合适的选择。`, "events");
  };
  $("btnCloseInspector").onclick = () => {
    state.selectedSystemId = null;
    state.selectedSystemName = null;
    $("systemInspector").classList.add("hidden");
  };
  $("btnResetMap").onclick = () => { state.cam = { x: 0, y: 0, zoom: 1.25 }; drawGalaxy(); };

  const canvas = $("galaxyCanvas");
  let moved = false;
  canvas.onmousedown = (e) => { state.dragging = true; moved = false; state.lastMouse = { x: e.clientX, y: e.clientY }; };
  window.onmousemove = (e) => {
    if (!state.dragging) return;
    const dx = e.clientX - state.lastMouse.x;
    const dy = e.clientY - state.lastMouse.y;
    if (Math.abs(dx) + Math.abs(dy) > 2) moved = true;
    state.cam.x += dx; state.cam.y += dy;
    state.lastMouse = { x: e.clientX, y: e.clientY };
    drawGalaxy();
  };
  window.onmouseup = () => { state.dragging = false; };
  canvas.onclick = (e) => { if (!moved) onMapClick(e); };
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
      $("btnCopyMcp").textContent = "已复制";
      setTimeout(() => ($("btnCopyMcp").textContent = "复制 stdio 配置"), 1500);
    } catch {}
  };

  $("btnLlmSettings").onclick = openLlmModal;
  $("llmBadge").onclick = openLlmModal;
  $("btnCloseLlm").onclick = () => $("llmModal").classList.add("hidden");
  $("btnTestLlm").onclick = async () => {
    const box = $("llmTestResult");
    box.classList.remove("hidden", "ok", "err");
    box.classList.add("loading");
    box.textContent = "正在测试连通性…";
    const res = await apiPost("/api/config/llm/test", collectLlmPayload());
    showTestResult(res);
  };
  $("btnRefreshModels").onclick = async () => {
    $("btnRefreshModels").textContent = "读取中…";
    const res = await apiPost("/api/config/llm/models", collectLlmPayload());
    $("btnRefreshModels").textContent = "刷新模型";
    if (res.ok && res.models?.length) {
      populateModelList(res.models);
      showTestResult({ ok: true, latency_ms: 0, model: `${res.models.length} 个模型`, reply_preview: res.models.slice(0, 5).join(", ") });
    } else {
      showTestResult({ ok: false, latency_ms: 0, error: res.error || "未能获取到模型列表", hint: "可直接在输入框中手动填写模型 ID。" });
    }
  };
  $("btnSaveLlm").onclick = async () => {
    const box = $("llmTestResult");
    box.classList.remove("hidden", "ok", "err");
    box.classList.add("loading");
    box.textContent = "正在保存并测试连通性…";
    const res = await apiPost("/api/config/llm", collectLlmPayload({ test: true }));
    renderLlmBadge(res.llm);
    if (state.status) state.status.llm = res.llm;
    if (res.test_result) {
      showTestResult(res.test_result);
      if (res.test_result.ok) {
        appendMsg("ai", `LLM 已绑定并测试通过：${res.llm.preset} · ${res.llm.model}（${res.test_result.latency_ms} ms）`);
      }
    } else {
      $("llmModal").classList.add("hidden");
    }
  };

  mountVoiceBars();
  appendMsg("ai", "欢迎来到 Stellaris Council。已默认启用战争迷雾防作弊掩码、1:1 日程/议程同步视图与纯玩家合法原生指令。每个子窗口顶部都配有 🎤 语音输入栏，你可以随时口述指导 AI。");
  refreshAll();
  window.addEventListener("resize", drawGalaxy);
})();
