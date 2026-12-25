(() => {
  const state = {
    status: null,
    map: null,
    targetEmpireId: null,
    cam: { x: 0, y: 0, zoom: 1.25 },
    dragging: false,
    lastMouse: { x: 0, y: 0 },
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

    const pausedStr = st.paused === true ? "暂停" : st.paused === false ? `运行 ${st.speed ?? ""}` : "静态快照";
    $("dateBadge").textContent = `${st.date || "--"} · ${pausedStr}`;
    if (st.speed !== null && st.speed !== undefined) {
      $("speedSelect").value = String(st.speed);
    }

    $("doctrineText").value = st.doctrine?.doctrine_text || "";
    $("executionMode").value = st.doctrine?.execution_mode || "semi_auto";
    renderPending(st.pending_actions || []);
    renderProcessInfo(st.process);

    await Promise.all([loadMap(), loadEmpire(), loadSafety(), loadAiEmpires()]);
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
    setTimeout(async () => renderProcessInfo(await apiGet("/api/process")), 1500);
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

    // Subtle astronomical coordinate rings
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
        <div class="mini-meta">${escapeHtml(pol.key)}</div>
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
      empire_id: state.targetEmpireId, kind: "planet_directive", planet_id: pid,
      payload: { designation: desig }, rationale: `UI 规划星球为 ${desig}`,
    });
    appendMsg("ai", `殖民地总督已处理规划：${JSON.stringify(res.outcomes?.map(o => o.status || o.detail) || res)}`);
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
    await Promise.all([loadEmpire(), loadSafety()]);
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

  async function sendChat(customText) {
    const text = (customText ?? $("chatInput").value).trim();
    if (!text) return;
    if (!customText) $("chatInput").value = "";
    appendMsg("user", text);
    const res = await apiPost("/api/chat", { message: text, target_empire_id: state.targetEmpireId });
    appendMsg("ai", res.reply || res.error || "(无响应)", res.tool_traces);
    renderPending(res.pending_actions || []);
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

  // Wire events
  document.querySelectorAll(".tab").forEach(btn => {
    btn.onclick = () => {
      document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
      btn.classList.add("active");
      $(`tab-${btn.dataset.tab}`).classList.add("active");
      if (btn.dataset.tab === "map") drawGalaxy();
    };
  });

  $("targetEmpire").onchange = (e) => window._switchEmpire(e.target.value);
  $("btnOpenLauncher").onclick = window._openLauncher;
  $("btnHeroOpenLauncher").onclick = window._openLauncher;
  $("btnRefreshProcess").onclick = async () => renderProcessInfo(await apiGet("/api/process"));
  $("btnPause").onclick = async () => { await apiPost("/api/clock", { action: "pause" }); refreshAll(); };
  $("btnResume").onclick = async () => { await apiPost("/api/clock", { action: "resume" }); refreshAll(); };
  $("speedSelect").onchange = async (e) => {
    await apiPost("/api/clock", { action: "speed", speed: Number(e.target.value) });
    refreshAll();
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
  document.querySelectorAll(".chip").forEach(c => { c.onclick = () => sendChat(c.dataset.q); });

  $("btnKbSearch").onclick = doKbSearch;
  $("btnAskAiEvent").onclick = () => {
    const q = $("kbQuery").value.trim();
    if (q) sendChat(`请查阅事件/机制 "${q}" 的本地脚本和 Wiki，按我的执政方针与帝国思潮推荐最合适的选择。`);
  };
  $("btnCloseInspector").onclick = () => $("systemInspector").classList.add("hidden");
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

  $("btnLlmSettings").onclick = () => {
    const llm = state.status?.llm || {};
    $("llmProvider").value = llm.provider || "openai_compatible";
    $("llmBaseUrl").value = llm.base_url || "https://api.deepseek.com/v1";
    $("llmModel").value = llm.model || "deepseek-chat";
    $("llmApiKey").value = "";
    $("llmModal").classList.remove("hidden");
  };
  $("btnCloseLlm").onclick = () => $("llmModal").classList.add("hidden");
  $("btnSaveLlm").onclick = async () => {
    await apiPost("/api/config/llm", {
      provider: $("llmProvider").value,
      base_url: $("llmBaseUrl").value,
      model: $("llmModel").value,
      api_key: $("llmApiKey").value,
    });
    $("llmModal").classList.add("hidden");
    appendMsg("ai", "LLM 设置已保存。");
    refreshAll();
  };

  appendMsg("ai", "欢迎来到 Stellaris Council。已默认启用战争迷雾防作弊掩码。你可以先在左侧点击「打开 Paradox 启动器」挂载注入桥进入游戏，或通过右上角「MCP 接入」让外部 Agent 连接操控。");
  refreshAll();
  window.addEventListener("resize", drawGalaxy);
})();
