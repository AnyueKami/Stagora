/* Stagora（序场）· 游戏研发四环节流程前端 */
(() => {
  "use strict";

  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
  const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false }) : "—";
  const fmtSize = (n) => n > 1024 ? (n / 1024).toFixed(1) + " KB" : (n || 0) + " B";
  const elapsed = (a, b) => (a && b) ? `${Math.max(0, Math.round(b - a))}s` : (a ? "进行中" : "—");
  const fmtSec = (s) => { const n = Math.max(0, Math.round(s || 0)); return n >= 60 ? `${Math.floor(n / 60)} 分 ${n % 60} 秒` : `${n} 秒`; };

  const COLORS = {
    triage: "#626f86", plan: "#0c66e4", impl: "#6e5dc6", review: "#e56910",
    verify: "#00875a", human: "#b65c02", done: "#1f845a", parked: "#ae2e24",
  };
  const STATUS_TAG = {
    triage: ["tag", "待定"], ready: ["tag tag-blue", "就绪"], todo: ["tag tag-blue", "待办"],
    running: ["tag tag-purple", "执行中"], review: ["tag tag-orange", "验收中"],
    blocked: ["tag tag-red", "阻塞"], archived: ["tag", "已归档"], done: ["tag tag-green", "完成"],
  };
  const PRIORITY_TAG = { "高": "tag tag-red", "中": "tag tag-orange", "低": "tag tag-blue" };
  const FLOW_STATUS_TAG = {
    draft: ["tag", "未启动"], queued: ["tag tag-blue", "排队中"],
    running: ["tag tag-purple", "执行中"], waiting_human: ["tag tag-orange", "待人工验收"],
    done: ["tag tag-green", "阶段完成"], blocked: ["tag tag-red", "阻塞"],
    waiting_input: ["tag tag-orange", "等待人工回复"],
  };
  // 阶段完成（done）的文案按阶段区分：② 完成只是「实施完成」，不代表验收通过
  const FLOW_DONE_LABEL = { plan: "方案完成", impl: "实施完成", review: "评审完成", verify: "验收通过" };
  const flowStatusTag = (f) => {
    if (f && f.stage_status === "done") return ["tag tag-green", FLOW_DONE_LABEL[f.stage] || "阶段完成"];
    return FLOW_STATUS_TAG[f && f.stage_status] || ["tag", ""];
  };
  const KIND_LABEL = {
    created: "创建", claimed: "领取", attached: "持久附件", completed: "完成",
    reclaimed: "重启回收", crashed: "崩溃", blocked: "阻塞", comment: "评论",
    spawn_failed: "派发失败", timed_out: "超时", failed: "失败",
    step_started: "阶段开始", step_completed: "阶段完成", unblocked: "解除阻塞",
    started: "流程启动", stage_dispatched: "阶段交接", stage_passed: "阶段通过",
    await_human: "等待人工验收", human_approved: "人工通过", returned: "退回重做",
    retried: "重试阶段", error: "推进器异常",
    paused: "已暂停", resumed: "已恢复", question: "人工提问", answered: "人工回复",
    auto_completed: "自动完成", model_switched: "切换成员模型",
    stage_rejected: "结论不通过", auto_returned: "按结论自动退回", verify_skipped: "跳过AI验收",
    verdict_rejected: "等待人工处理", verdict_conditional_pass: "附条件通过",
  };

  const state = {
    boards: [], archivedBoards: [], slug: "", issues: [], health: null, detail: null,
    tab: "board", drawerTab: "detail", search: "", laneMode: "module",
    collapsed: new Set(), selectedId: "", previewFile: "",
    agentData: null, installed: [], pollTimer: null,
    modules: ["未分类", "策划", "客户端", "服务端", "测试", "集成验证"], aiTeam: null,
  };

  async function api(path, opts = {}) {
    const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
    const data = await r.json().catch(() => ({ ok: false, error: `服务返回的内容不是有效 JSON（HTTP ${r.status}）` }));
    // Older servers expose member readiness as the response's ok flag.
    if (r.ok && ["/api/ai-team/status", "/api/ai-team/check"].includes(path) && Array.isArray(data?.members) && !data.error)
      return { ...data, ok: true, ready: data.ready ?? data.members.every(m => m.ok) };
    if (!r.ok || data.ok === false) throw new Error(data.error || `HTTP ${r.status}`);
    return data;
  }

  function toast(msg, isErr = false) {
    const el = $("#toast");
    el.textContent = msg;
    el.className = "toast show" + (isErr ? " err" : "");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => (el.className = "toast"), 3400);
  }

  const stages = () => state.health?.stages || [];
  const stageName = (id) => (stages().find((s) => s.id === id) || {}).name || id;
  const agentById = (id) => (state.agentData?.agents || []).find((a) => a.id === id) || null;
  const agentLabel = (id) => {
    const a = agentById(id);
    return a ? (a.display_name || a.id) : (id || "—");
  };

  // ---------- 数据加载 ----------
  async function loadHealth() {
    state.health = await api("/api/health");
    const version=$(".nav-phase");
    if(state.health.demo) {
      version.textContent="离线演示 · 模拟模型";
      $("#project-name").title="临时数据，关闭服务后清除";
      $("#btn-new-project").hidden=true;
      $("#btn-dispatch").hidden=true;
    } else if(state.health.build==="8.0"){
      version.textContent="V8.0 · 本机工作台";
      $("#upgrade-alert")?.remove();
    } else if(!$("#upgrade-alert")){
      const notice=document.createElement("div");
      notice.id="upgrade-alert";
      notice.textContent="当前使用旧服务，尚未加载 V8.0。请确认无活动任务，关闭本工程旧版 server.py，再运行 start.bat 并刷新。离线演示可直接运行 demo.bat。";
      document.querySelector(".main").prepend(notice);
      version.textContent="旧后端 · 等待重启";
    }
    renderGatewayBadge();
  }

  async function loadBoards() {
    const [d, arch] = await Promise.all([
      api("/api/boards"),
      api("/api/archived-boards").catch(() => ({ boards: [] })),
    ]);
    state.boards = (d.boards || []).filter((b) => !b.archived);
    state.archivedBoards = arch.boards || [];
    const ac = $("#archived-count");
    if (ac) ac.textContent = state.archivedBoards.length ? `(${state.archivedBoards.length})` : "";
    const saved = (() => { try { return localStorage.getItem("wb.slug") || ""; } catch { return ""; } })();
    if (!state.slug || !state.boards.some((b) => b.slug === state.slug)) {
      state.slug = ((state.boards.find((b) => b.slug === saved) ||
                     state.boards.find((b) => b.slug !== "wb-verify") ||
                     state.boards[0]) || {}).slug || "";
    }
    try { localStorage.setItem("wb.slug", state.slug); } catch { /* ignore */ }
    renderProjectList();
    renderProjectHeader();
  }

  async function loadIssues(silent = false) {
    if (!state.slug) return;
    const slug = state.slug;
    const d = await api(`/api/boards/${encodeURIComponent(slug)}/issues`);
    if (state.slug !== slug) return;
    state.issues = d.issues;
    $("#issue-count").textContent = `${d.issues.length} 个任务`;
    $("#last-updated").textContent = `更新于 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
    renderBoard();
    if (!silent || state.tab === "overview") renderOverview();
    renderVerify();
    if (state.selectedId) {
      const exists = state.issues.some((x) => x.id === state.selectedId);
      if (exists) await loadDetail(state.selectedId, true);
      else closeDrawer();
    }
    if (!silent) renderProjectList();
  }

  async function loadDetail(id, silent = false) {
    const d = await api(`/api/boards/${encodeURIComponent(state.slug)}/issues/${encodeURIComponent(id)}`);
    if (silent && state.selectedId !== id) return;
    state.detail = d.issue;
    if (!silent) {
      state.selectedId = id;
      state.drawerTab = "detail";
      state.previewFile = "";
      openDrawer();
    }
    renderDrawer();
  }

  async function loadModules() {
    try {
      const d = await api("/api/modules");
      state.modules = d.modules || state.modules;
    } catch { /* 保留默认模块 */ }
  }

  async function loadAiTeamStatus(deep = false) {
    try {
      const d = await api(deep ? "/api/ai-team/check" : "/api/ai-team/status",
                          { method: deep ? "POST" : "GET", ...(deep ? { body: "{}" } : {}) });
      state.aiTeam = d;
      if (state.agentData) renderAgentPage();
      return d;
    } catch (e) { toast("检测本机执行通道失败: " + e.message, true); return null; }
  }

  let scanPollTimer = null;
  function pollScanResult(notifyDone = false) {
    if (scanPollTimer) return;
    scanPollTimer = setTimeout(async () => {
      scanPollTimer = null;
      try {
        state.agentData = await api("/api/agents?board=" + encodeURIComponent(state.slug) + "&discover=1");
        state.installed = state.agentData.installed || state.installed;
        renderAgentPage();
        renderBoard();
        if (state.agentData.scan?.refreshing) {
          pollScanResult(true);
        } else if (notifyDone) {
          const d = state.agentData;
          toast(`后台同步完成：${(d.scan?.error) ? "扫描异常：" + d.scan.error : `Agent 池 ${(d.agents || []).length} 个、技能 ${(d.skills || []).length} 个、MCP ${(d.mcp || []).length} 个`}`, !!d.scan?.error);
        }
      } catch { /* 服务重启等暂时不可用，忽略 */ }
    }, 4000);
  }

  async function loadAgentConfig(refresh = false) {
    try {
      state.agentData = await api("/api/agents?board=" + encodeURIComponent(state.slug) + (refresh ? "&refresh=1&discover=1" : ""));
      state.installed = state.agentData.installed || state.installed;
      renderAgentPage();
      renderBoard();
      if (state.agentData.scan?.refreshing) pollScanResult();
    } catch (e) { toast("加载 Agent 配置失败: " + e.message, true); }
  }

  // ---------- 渲染：左侧栏与头部 ----------
  function renderGatewayBadge() {
    const g = state.health?.gateway || {};
    const ok = !!g.webapp_ok;
    $("#gateway-badge").className = "gateway-badge";
    $("#gateway-badge").innerHTML = `<span class="dot${ok ? "" : " off"}"></span>
      <span>${ok ? `Gateway 在线 · PID ${g.pid || "—"}` : "Gateway 离线"}</span>`;
  }

  function renderProjectList() {
    $("#project-list").innerHTML = state.boards.map((b) => `
      <div class="project-item${b.slug === state.slug ? " active" : ""}">
        <button class="proj-main" data-slug="${esc(b.slug)}" type="button" title="${esc(b.workdir || b.slug)}">
          <span class="proj-key">${esc(b.prefix.slice(0, 3))}</span>
          <span class="proj-info">
            <div class="proj-name">${esc(b.name)}</div>
            <div class="proj-count">${b.workdir ? "📁 " + esc(b.workdir.split(/[\\/]/).pop()) : esc(b.slug)} · ${b.total} 个任务</div>
            ${b.scope && b.scope.scope !== "both" ? `<div class="scope-mini">${esc(b.scope.label)}</div>` : ""}
          </span>
        </button>
        <button class="proj-remove" data-remove="${esc(b.slug)}" type="button" title="移除项目（归档保留，可恢复）">×</button>
      </div>`).join("");
    $$(".proj-main").forEach((el) => el.addEventListener("click", () => {
      if (el.dataset.slug === state.slug) return;
      state.slug = el.dataset.slug;
      try { localStorage.setItem("wb.slug", state.slug); } catch { /* ignore */ }
      state.selectedId = "";
      closeDrawer();
      renderProjectList(); renderProjectHeader();
      loadIssues(); loadAgentConfig().catch(() => {});
    }));
    $$(".proj-remove").forEach((el) => el.addEventListener("click", () => showRemoveProject(el.dataset.remove)));
  }

  function showRemoveProject(slug) {
    const b = state.boards.find((x) => x.slug === slug);
    if (!b) return;
    showModal(`
      <h2>移除项目「${esc(b.name)}」</h2>
      <p class="muted" style="margin-top:-8px">类似移除分组：把项目从左侧列表移走，不再出现在看板里。</p>
      <div class="callout" style="margin-bottom:12px"><div class="callout-text">
        ✅ <b>归档保留，不删除任何数据</b><br/>
        该项目下的 ${b.total} 个任务、交付物附件、事件记录与项目修改范围都会保留；<br/>
        随时可在「📦 已归档项目」里恢复，工作台配置也不受影响。
      </div></div>
      <div class="form-row"><label>项目标识</label><input class="input" value="${esc(b.slug)}" readonly /></div>
      ${b.workdir ? `<div class="form-row"><label>项目文件夹（不会被删除）</label><input class="input" value="${esc(b.workdir)}" readonly /></div>` : ""}
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">确认移除</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", async () => {
      try {
        if (!await withModalBusy("正在归档项目，请稍候…", async () => {
          await api(`/api/boards/${encodeURIComponent(slug)}/archive`, {
            method: "POST", body: JSON.stringify({}),
          });
          await loadBoards().catch(() => {});
          renderProjectHeader();
          loadIssues().catch(() => {});
        })) return;
        hideModal();
        toast(`已移除「${b.name}」，数据归档保留，可在「已归档项目」恢复`);
      } catch (e) { toast(e.message, true); }
    });
  }

  function showArchivedModal() {
    const list = state.archivedBoards || [];
    showModal(`
      <h2>📦 已归档项目 (${list.length})</h2>
      <p class="muted" style="margin-top:-8px">从项目列表移除的项目都在这里，数据完整保留，点「恢复」即可回到左侧列表。早期验证时留下的归档也在此列。</p>
      ${list.length ? `<div class="archived-list">${list.map((b) => `
        <div class="archived-row">
          <div class="archived-info">
            <strong>${esc(b.name)}</strong> <code>${esc(b.slug)}</code>
            <div class="muted" style="font-size:11px">${b.archived_at ? "归档于 " + new Date(b.archived_at * 1000).toLocaleString("zh-CN", { hour12: false }) : "归档时间未知"} · ${b.cards} 张业务卡${b.workdir ? " · 📁 " + esc(b.workdir) : ""}</div>
          </div>
          <button class="btn btn-mini" data-restore="${esc(b.slug)}" type="button"${b.restore_ready ? "" : " disabled title=\"该项目已有活跃数据\""}>恢复</button>
        </div>`).join("")}</div>`
        : `<div class="callout"><div class="callout-text">暂无已归档项目。</div></div>`}
      <div class="modal-actions"><button class="btn btn-subtle" id="m-close" type="button">关闭</button></div>`);
    $("#m-close").addEventListener("click", hideModal);
    $$("[data-restore]").forEach((el) => el.addEventListener("click", async () => {
      try {
        if (!await withModalBusy("正在恢复项目，请稍候…", async () => {
          await api(`/api/boards/${encodeURIComponent(el.dataset.restore)}/restore`, {
            method: "POST", body: JSON.stringify({}),
          });
          await loadBoards().catch(() => {});
          renderProjectHeader();
          loadIssues().catch(() => {});
        })) return;
        hideModal();
        toast("已恢复项目，数据回到左侧列表");
      } catch (e) { toast(e.message, true); }
    }));
  }

  function renderProjectHeader() {
    const b = state.boards.find((x) => x.slug === state.slug);
    if (!b) return;
    $("#project-avatar").textContent = b.prefix.slice(0, 3);
    $("#project-name").textContent = b.name;
    $("#project-desc").innerHTML = `
      ${esc(b.description || "Hermes 原生看板")}
      <span class="workdir-bar">
        <span class="scope-chip" title="${esc((b.scope?.rule || "") + (b.scope?.note ? " · " + b.scope.note : ""))}">🧭 修改范围：${esc(b.scope?.label || "客户端 + 服务端")}</span>
        ${b.workdir
          ? `<span class="workdir-chip" title="${esc(b.workdir)}">📁 ${esc(b.workdir)}</span>
             <span class="workdir-hint">项目内任务在此目录执行</span>
             <button class="btn-link" id="btn-open-folder" type="button">打开文件夹</button>
             <button class="btn-link" id="btn-edit-folder" type="button">更换目录</button>`
          : `<span class="muted">未绑定本地文件夹</span><button class="btn-link" id="btn-edit-folder" type="button">＋ 绑定项目文件夹</button>`}
      </span>`;
    const openBtn = $("#btn-open-folder");
    if (openBtn) openBtn.addEventListener("click", async () => {
      try {
        await api(`/api/boards/${encodeURIComponent(state.slug)}/open-folder`, {
          method: "POST", body: JSON.stringify({}),
        });
      } catch (e) { toast(e.message, true); }
    });
    $("#btn-edit-folder").addEventListener("click", () => showEditWorkdir(b));
  }

  // ---------- 渲染：看板 ----------
  function getColumns() {
    return state.health?.columns || [
      { id: "triage", name: "待定", hint: "一句话建卡", kind: "draft" },
      { id: "plan", name: "① 策划方案", kind: "stage" },
      { id: "impl", name: "② 实施开发", kind: "stage" },
      { id: "review", name: "③ 工程验证", kind: "stage" },
      { id: "verify", name: "④ 功能验收", kind: "stage" },
      { id: "human", name: "人工验收", kind: "human" },
      { id: "done", name: "完成", kind: "done" },
      { id: "parked", name: "暂不处理", kind: "parked" },
    ];
  }

  function filteredIssues() {
    const q = state.search.trim().toLowerCase();
    if (!q) return state.issues;
    return state.issues.filter((x) =>
      [x.issue_key, x.title, x.assignee, x.module, x.result, x.id,
       agentLabel(x.flow?.current_agent), stageName(x.flow?.stage)].some((v) => String(v || "").toLowerCase().includes(q))
    );
  }

  function cardHtml(x) {
    const f = x.flow || {};
    const isFlow = f.mode === "flow";
    const prioCls = PRIORITY_TAG[x.priority_label] || "tag";
    const [stCls, stText] = STATUS_TAG[x.status] || ["tag", x.status];
    const [flCls, flText] = flowStatusTag(f);
    const activeRun = x.runs.slice().reverse().find((r) => r.status === "running");
    const agentName = isFlow && f.current_agent ? agentLabel(f.current_agent) : (activeRun?.profile || x.assignee);
    const stepIdx = stages().findIndex((s) => s.id === f.stage);
    const branches=f.graph?Object.values(JSON.parse(f.graph).nodes):[];
    const progress = branches.length ? branches.filter(n=>n.state==="passed").length+"/"+branches.length : isFlow && stepIdx >= 0 ? `${stepIdx + 1}/4` : "";
    const blocked = f.stage_status === "blocked" || f.stage_status === "waiting_input" || x.status === "blocked";
    return `<div class="card${state.selectedId === x.id ? " selected" : ""}${blocked ? " card-blocked" : ""}${isFlow && f.stage_status === "waiting_human" ? " card-human" : ""}" data-id="${esc(x.id)}">
      <div class="card-top">
        <span class="card-key">${esc(x.issue_key)}</span>
        <span class="card-right-top">${progress ? `<span class="card-step">${progress}</span>` : ""}<span class="${prioCls}">${esc(x.priority_label || "中")}</span></span>
      </div>
      <div class="card-title">${esc(x.title)}</div>
      <div class="card-meta">
        ${isFlow ? `<span class="${flCls}">${esc(flText)}</span>` : `<span class="${stCls}">${esc(stText)}</span>`}
        ${activeRun ? `<span class="tag tag-purple">运行中</span>` : ""}
        ${f.stage_status === "blocked" ? `<span class="tag tag-red" title="${esc(f.blocked_reason || "")}">需处理</span>` : ""}
        ${f.paused ? `<span class="tag tag-orange" title="${esc(f.pause_reason || "")}">⏸ 已暂停</span>` : ""}
        <span class="card-icons">
          ${x.attachments.length ? `<span title="持久附件">📎 ${x.attachments.length}</span>` : ""}
          ${x.run_count ? `<span title="运行次数">▶ ${x.run_count}</span>` : ""}
          <span class="avatar" title="执行 Agent: ${esc(agentName)}">${esc(String(agentName || "D").slice(0, 1).toUpperCase())}</span>
        </span>
      </div>
      ${agentName ? `<div class="card-agent">🤖 ${esc(agentName)}</div>` : ""}
      ${blocked && f.blocked_reason ? `<div class="card-block-reason">${esc(f.blocked_reason.slice(0, 60))}</div>` : ""}
    </div>`;
  }

  function agentSelectHtml(stageId, sel) {
    const agents = (state.agentData?.agents || []).filter((a) => a.enabled !== false);
    return `<select class="col-agent-select" data-stage="${esc(stageId)}" title="仅对当前项目「${esc((state.boards.find((b) => b.slug === state.slug) || {}).name || state.slug)}」生效：改这里不影响其他项目的同环节">
      <option value="">未指定</option>
      ${agents.map((a) => `<option value="${esc(a.id)}" title="${esc(a.display_name || a.id)}${a.model ? " · 主用 " + esc(a.model) : ""}"${a.id === sel ? " selected" : ""}>${esc((a.display_name || a.id).split(" · ")[0])}</option>`).join("")}
    </select>`;
  }

  function renderBoard() {
    const cols = getColumns();
    const items = filteredIssues();
    const laneMap = new Map();
    if (state.laneMode === "none") {
      laneMap.set("全部任务", items);
    } else {
      for (const x of items) {
        const k = x.module || "未分类";
        if (!laneMap.has(k)) laneMap.set(k, []);
        laneMap.get(k).push(x);
      }
    }
    const ordered = [...laneMap.entries()].sort((a, b) => {
      const rank = (k) => state.modules.slice().reverse().indexOf(k);
      return (rank(a[0]) === -1 ? 99 : rank(a[0])) - (rank(b[0]) === -1 ? 99 : rank(b[0]));
    });
    const sa = state.agentData?.stage_agents || {};

    const head = `<div class="board-head">
      <div class="lane-head">泳道 · ${state.laneMode === "module" ? "模块" : "不分组"}</div>
      ${cols.map((c) => {
        const agentBox = c.kind === "stage"
          ? `<div class="col-agent">${agentSelectHtml(c.id, sa[c.id] || "")}</div>`
          : c.kind === "human" ? `<div class="col-agent col-agent-human">👤 人工最终确认</div>` : "";
        return `<div class="col-head" style="--col-color:${COLORS[c.id] || "#626f86"}">
          <div class="col-head-top"><div class="col-name">${esc(c.name)}</div>
            <span class="col-count">${items.filter((x) => x.column === c.id).length}</span></div>
          <div class="col-hint">${esc(c.hint || "")}</div>
          ${agentBox}
        </div>`;
      }).join("")}
    </div>`;

    const rows = ordered.map(([lane, list]) => {
      const collapsed = state.collapsed.has(lane);
      return `<div class="lane-row">
        <div class="lane-head">
          <button class="lane-toggle" data-lane="${esc(lane)}" type="button">${collapsed ? "▸" : "▾"}</button>
          <span>${esc(lane)}</span><span class="lane-badge">${list.length}</span>
        </div>
        ${collapsed ? cols.map(() => `<div></div>`).join("") : cols.map((c) => {
          const cell = list.filter((x) => x.column === c.id);
          return `<div class="lane-cell${cell.length ? "" : " empty"}">${cell.map(cardHtml).join("")}</div>`;
        }).join("")}
      </div>`;
    }).join("");

    $("#board").innerHTML = head + rows;
    $$(".col-agent-select").forEach((el) => el.addEventListener("change", async () => {
      try {
        const r = await api("/api/stage-agents?board=" + encodeURIComponent(state.slug), {
          method: "PATCH",
          body: JSON.stringify({ stage_agents: { [el.dataset.stage]: el.value } }),
        });
        state.agentData.stage_agents = r.stage_agents || state.agentData.stage_agents;
        state.agentData.stage_agents_scope = "project";
        toast(`已更新本项目「${stageName(el.dataset.stage)}」的执行成员（其他项目不受影响）`);
        renderAgentPage();
      } catch (e) { toast(e.message, true); loadAgentConfig().catch(() => {}); }
    }));
    $$(".lane-toggle").forEach((el) => el.addEventListener("click", () => {
      const k = el.dataset.lane;
      state.collapsed.has(k) ? state.collapsed.delete(k) : state.collapsed.add(k);
      renderBoard();
    }));
    $$(".card").forEach((el) => el.addEventListener("click", () => {
      state.selectedId = el.dataset.id;
      loadDetail(el.dataset.id);
      renderBoard();
    }));
  }

  // ---------- 渲染：概览 ----------
  async function renderChecks(slug) {
    const box = $("#project-checks");
    if (!box || !slug) return;
    const url = "/api/boards/" + encodeURIComponent(slug) + "/checks";
    try {
      const { checks: cfg } = await api(url);
      if (!box.isConnected || slug !== state.slug) return;
      box.innerHTML = `
        <h3>③ 工程验证与 ④ 功能验收</h3>
        <p class="field-note">本机直连执行。先跑项目检查，失败时直接交回错误证据。未配置流程测试时，实机操作交给人工确认。</p>
        <label class="radio-row"><input id="check-isolate" type="checkbox" ${cfg.isolate ? "checked" : ""}> 新启动的直连卡使用独立 Git 工作区</label>
        <p class="field-note">每卡在项目旁创建一份检出，包含未提交的代码，忽略文件需要另行准备。大工程请先确认磁盘空间。人工通过时再合入，已启动的卡不变。</p>
        <label class="radio-row"><input id="check-git" type="checkbox" ${cfg.git ? "checked" : ""}> ③ 检查 Git 差异格式（本卡改过的已跟踪文件）</label>
        <label class="radio-row"><input id="check-strict" type="checkbox" ${cfg.strict ? "checked" : ""}> 缺少适用的专项或流程测试时暂停，等待补齐</label>
        <div class="form-row"><label>每项超时（秒）</label><input class="input" id="check-timeout" type="number" min="1" max="3600" value="${Number(cfg.timeout)}"></div>
        ${cfg.rules.map(r => `<div class="list-row"><b>${r.stage === "review" ? "③" : "④"} ${esc(r.name)}</b> <span class="muted">${esc(r.paths.join(", ") || "始终运行")}</span></div>`).join("")}
        <p class="field-note">本机检查清单 <code>data/checks/${esc(slug)}.json</code> · 参见 docs/工程验证.md</p>
        <button type="button" class="btn btn-primary" id="check-save">保存验证设置</button>`;
      box.oninput = () => { box.dataset.edited = "1"; };
      $("#check-save").onclick = async () => {
        try {
          await api(url, {method:"POST", body:JSON.stringify({isolate:$("#check-isolate").checked, git:$("#check-git").checked,
            strict:$("#check-strict").checked, timeout:Number($("#check-timeout").value)})});
          delete box.dataset.edited;
          toast("项目验证设置已保存");
          renderChecks(slug);
        } catch (e) { toast(e.message, true); }
      };
    } catch (e) { box.textContent = "读取验证配置失败 · " + e.message; }
  }

  function qualityPanel(f) {
    const q=f.quality;
    if(!q)return "";
    const last=f.attempts.filter(a=>a.stage===(f.graph?"node:_join":"verify")).at(-1);
    const current=f.graph?last?.native_task_id===JSON.parse(f.graph).nodes._join.run:last?.round===f.round;
    const rows=current?last?.evidence?.rows||[]:[];
    const latest=f.attempts.filter(a=>a.evidence?.rows?.length).at(-1);
    const results=(latest?.evidence?.rows||[]).map(r=>`<p>${esc(r.name)} · ${esc(r.inconclusive?"未验证":({pass:"通过",fail:"失败",skip:"不适用",unknown:"缺少差异",unavailable:"未执行"}[r.status]||r.status))}
      ${esc(r.detail||r.observed||"")} ${r.log?`<a target="_blank" rel="noopener" href="/api/boards/${encodeURIComponent(state.slug)}/attachments/${encodeURIComponent(latest.native_task_id)}/${encodeURIComponent(r.log)}">检查日志</a>`:""}</p>`).join("");
    const items=(q.required.length?q.required:["未编号"]).map(id=>{
      const match=rows.filter(r=>r.covers?.includes(id)||r.observed?.toUpperCase().split(/[^A-Z0-9_-]+/).includes(id));
      const failed=match.find(r=>r.status==="fail");
      const passed=last?.decision==="pass"&&match.find(r=>r.status==="pass"&&r.observed&&!r.inconclusive);
      const step=q.items.find(x=>x.includes(id))||q.request;
      return `<p><b>${esc(id)}</b> · ${failed?"失败 · "+esc(failed.name):passed?"实测通过 · "+esc(passed.name):"未验证 · 按原话复现并记录预期与实际结果，附截图或日志"}<br>${esc(step)}</p>`;
    }).join("");
    const moves=q.moves.map(m=>`<p>${esc(m.owner||"待定位")} · ${esc(m.checks.join("、"))} · ${esc(m.reason)} · ${esc(m.actor[1])}${m.action==="stop"?"":" → "+esc(m.target)} · 当时剩余 ${Number(m.remaining)} 轮${esc((m.budgets||[]).map(b=>b.calls!=null?" · "+b.scope+"余 "+b.calls+" 次派发":"").join(""))}</p>`).join("");
    return `<div class="callout"><b>质量记录 · ${esc(q.mode)} · 检查版 ${esc(q.version.slice(0,10))}</b>
      ${items}${results?`<details><summary>最近检查 · ${esc(latest.native_task_id)}</summary>${results}</details>`:""}${moves}${q.note?"<p>"+esc(q.note)+"</p>":""}
      <p>查看「协作中心 → 证据」中的日志、补丁和 AI 判断。</p>
      ${f.stage==="done"?"":`<button class="btn" id="q-hold">${q.hold?"恢复自动接管":"暂停自动接管"}</button>
      <button class="btn" id="q-note">补充信息</button>
      ${["blocked","waiting_input"].includes(f.stage_status)?'<button class="btn" id="q-now">立即换人</button>':""}`}</div>`;
  }

  function checkResults(a) {
    const e = a.evidence;
    if (!e || !Array.isArray(e.rows)) return "";
    const labels = { pass:"通过", fail:"失败", unavailable:"未执行", unknown:"缺少差异", skip:"不适用" };
    return `<div class="muted">模型派发 ${Number(e.calls)} 次 · 任务单 ${Number(e.input_chars || 0)} 字符 · 输出 ${Number(e.output_chars || 0)} 字符${e.files != null ? " · 变更文件 " + Number(e.files) : ""}</div>
      ${e.reproduced?.length?`<p>优先复测 · ${esc(e.reproduced.map(r=>r.name+" "+r.status+" "+(r.log||"")).join("，"))}</p>`:""}
      ${e.cli?`<p>${esc(e.cli)} · ${esc(e.actual)} · ${esc(e.session)}</p>`:""}
      ${e.coverage ? `<pre>验收映射 ${esc(JSON.stringify(e.coverage,null,2))}</pre>` : ""}
      ${e.max_steps ? `<p>Reasonix 工具轮数上限 ${esc(e.max_steps)}</p>` : ""}
      ${e.usage ? `<p>输入 ${e.usage.input_tokens??"未知"} · 输出 ${e.usage.output_tokens??"未知"} · 缓存读取 ${e.usage.cached_input_tokens??"未知"} · 未缓存输入 ${e.usage.input_tokens!=null && e.usage.cached_input_tokens!=null ? e.usage.input_tokens-e.usage.cached_input_tokens : "未知"} · 请求 ${e.usage.requests??"未知"}</p>` : ""}
      ${e.version ? `<details><summary>实施版本 <code>${esc(e.version)}</code> · 查看变更文件</summary>
        <pre style="white-space:pre-wrap">${esc((e.changed || []).join("\n") || "无代码差异")}</pre></details>` : ""}
      ${e.log?.length ? `<details><summary>执行日志</summary><pre style="white-space:pre-wrap">${esc(e.log.join("\n"))}</pre></details>` : ""}
      ${e.warning ? `<p class="tag tag-orange">${esc(e.warning)}</p>` : ""}
      ${e.rows.map(r => `<div class="list-row"><span class="tag ${r.status === "pass" && !r.inconclusive ? "tag-green" : r.status === "skip" ? "" : "tag-red"}">${esc(r.inconclusive?"待核实":labels[r.status] || r.status)}</span>
        ${esc(r.name)} ${esc(r.origin||"")} <span class="muted">${r.code != null ? "exit " + Number(r.code) : ""} ${r.seconds != null ? Number(r.seconds) + "s" : ""}</span>
        ${r.observed ? `<p>${esc(r.observed)}</p>` : ""}
        ${r.detail ? `<details><summary>错误摘要</summary><pre style="white-space:pre-wrap">${esc(r.detail)}</pre></details>` : ""}</div>`).join("")}`;
  }

  function studio(card,initial) {
    if (!state.health?.demo && state.health?.build!=="8.0") return toast("请关闭旧版服务后运行 start.bat",true);
    window.openStudio({initial,slug:state.slug,card,api,esc,demo:state.health?.demo,refresh:()=>loadIssues(true),openCard:loadDetail,evidence:checkResults});
  }

  function renderOverview() {
    const checksPanel = $("#project-checks");
    if (checksPanel?.dataset.slug === state.slug && (checksPanel.contains(document.activeElement) || checksPanel.dataset.edited)) return;
    const xs = state.issues;
    const count = (col) => xs.filter((x) => x.column === col).length;
    const atts = xs.reduce((n, x) => n + x.attachments.length, 0);
    const runs = xs.reduce((n, x) => n + x.run_count, 0);
    const allEvents = xs.flatMap((x) => ((x.flow?.events || []).map((e) => ({ ...e, key: x.issue_key, title: x.title, source: "flow" })))
      .concat((x.events || []).map((e) => ({ ...e, key: x.issue_key, title: x.title, source: "native" }))));
    const recentEvents = allEvents.sort((a, b) => (b.created_at || 0) - (a.created_at || 0)).slice(0, 12);
    const h = state.health || {};
    const b = state.boards.find((x) => x.slug === state.slug);

    $("#overview").innerHTML = `
      <div class="stat-grid">
        <div class="stat-card"><div class="stat-label">全部业务卡</div><div class="stat-value">${xs.length}</div><div class="stat-sub">原生 Board: ${esc(state.slug)}</div></div>
        <div class="stat-card"><div class="stat-label">待定</div><div class="stat-value">${count("triage")}</div><div class="stat-sub">仅保存，不调用模型</div></div>
        <div class="stat-card"><div class="stat-label">四环节进行中</div><div class="stat-value" style="color:var(--purple)">${count("plan") + count("impl") + count("review") + count("verify")}</div><div class="stat-sub">自动交接 · 累计运行 ${runs}</div></div>
        <div class="stat-card"><div class="stat-label">待人工验收</div><div class="stat-value" style="color:var(--orange)">${count("human")}</div><div class="stat-sub">人工通过后进入完成</div></div>
        <div class="stat-card"><div class="stat-label">完成</div><div class="stat-value" style="color:var(--green)">${count("done")}</div><div class="stat-sub">持久附件 ${atts} 个</div></div>
      </div>
      <div class="panel-grid">
        <div class="panel">
          <h3>🧭 项目修改范围（四环节强制约束）</h3>
          <div class="form-row"><label for="sc-select">范围</label>
            <select id="sc-select" class="select">
              <option value="both"${b?.scope?.scope === "both" ? " selected" : ""}>客户端 + 服务端（都可改）</option>
              <option value="client"${b?.scope?.scope === "client" ? " selected" : ""}>仅客户端（禁止改服务端逻辑）</option>
              <option value="server"${b?.scope?.scope === "server" ? " selected" : ""}>仅服务端（禁止改客户端逻辑）</option>
              <option value="custom"${b?.scope?.scope === "custom" ? " selected" : ""}>自定义约束</option>
            </select></div>
          <div class="form-row"><label for="sc-note">补充说明（写入任务单与评审必查项）</label>
            <textarea id="sc-note" class="input" rows="2" placeholder="如：服务端逻辑由专门同事负责，本项目只产出交接清单与接口约定">${esc(b?.scope?.note || "")}</textarea></div>
          <div class="field-note" style="margin-bottom:8px">当前规则：${esc(b?.scope?.rule || "")}</div>
          <button class="btn btn-primary" id="sc-save" type="button">保存项目修改范围</button>
        </div>
        <div class="panel">
          <h3>本机 Hermes 集成状态</h3>
          <div class="kv">
            <div class="k">Gateway Webapp</div><div class="v">${h.gateway?.webapp_ok ? "在线" : "离线"} (${esc(h.gateway?.webapp_url || "")})</div>
            <div class="k">Gateway PID</div><div class="v">${esc(h.gateway?.pid || "—")}</div>
            <div class="k">工程级 Agent 池</div><div class="v">${(state.agentData?.agents || []).length} 个 · 配置见 <code>data/agents.json</code></div>
            <div class="k">可用 Profile</div><div class="v">${esc((h.profiles || []).join(", "))}</div>
            <div class="k">流程引擎</div><div class="v">本地服务常驻（关闭浏览器仍继续）</div>
          </div>
        </div>
        <div class="panel">
          <h3>最近派发输出</h3>
          <div id="dispatch-box" class="muted">加载中…</div>
        </div>
      </div>
      <div class="panel" style="margin-top:14px">
        <button class="btn btn-primary" id="project-studio">协作中心 · 项目质量、预算与知识</button>
        <div id="project-checks" data-slug="${esc(state.slug)}"></div>
      </div>
      <div class="panel" style="margin-top:14px">
        <h3>🗂 分组归档记录（所有 Agent 通用）</h3>
        <div id="activity-box" class="muted">加载中…</div>
      </div>
      <div class="panel" style="margin-top:14px">
        <h3>最近流程事件与 Hermes 事件</h3>
        ${recentEvents.length ? recentEvents.map((e) => `
          <div class="list-row">
            <span class="tag tag-blue">${esc(KIND_LABEL[e.kind] || e.kind)}</span>
            <span class="link" data-open="${esc(issueIdByKey(e.key))}">${esc(e.key)}</span>
            <span class="muted">${fmtTime(e.created_at)}</span>
            <span>${esc(String(e.detail || e.payload || "").slice(0, 160))}</span>
          </div>`).join("") : `<div class="muted">暂无事件</div>`}
      </div>`;

    $$("#overview [data-open]").forEach((el) => el.addEventListener("click", () => loadDetail(el.dataset.open)));
    $("#project-studio").onclick=()=>studio(null);
    renderChecks(state.slug);
    const scSave = $("#sc-save");
    if (scSave) scSave.addEventListener("click", async () => {
      try {
        await api(`/api/boards/${encodeURIComponent(state.slug)}/scope`, {
          method: "POST",
          body: JSON.stringify({ scope: $("#sc-select").value, scope_note: $("#sc-note").value.trim() }),
        });
        toast("项目修改范围已保存，新启动的卡片生效");
        await loadBoards(); renderProjectHeader(); renderOverview();
      } catch (e) { toast(e.message, true); }
    });
    api("/api/dispatch-log").then((d) => {
      const box = $("#dispatch-box");
      if (!box) return;
      const rows = (d.history || []).slice(0, 3);
      box.innerHTML = rows.length ? rows.map((r) => `
        <div class="list-row"><span class="muted">${fmtTime(r.created_at)}</span>
        <span>exit ${r.exit_code}</span><span style="white-space:pre-wrap">${esc(r.output.slice(0, 180))}</span></div>`).join("")
        : "尚未手动触发派发；流程引擎会自动派发各阶段任务。";
    }).catch(() => {});
    api(`/api/boards/${encodeURIComponent(state.slug)}/activity`).then((d) => {
      const box = $("#activity-box");
      if (!box) return;
      const mods = d.modules || [];
      if (!mods.length) {
        box.innerHTML = `<div class="muted">暂无执行记录。派发后各 Agent 的工作记录会按「项目 → 分组」汇总在此，产物归档目录为 <code>${esc(d.workdir || "（未绑定项目文件夹）")}/&lt;分组&gt;/&lt;编号&gt;/</code>。</div>`;
        return;
      }
      box.innerHTML = mods.map((m) => `
        <div class="activity-group">
          <div class="activity-head"><b>📁 ${esc(m.module)}</b>
            <span class="muted">${m.attempts.length} 条执行记录 · 归档目录 <code>${esc(d.workdir || "")}/${esc(m.module)}/&lt;编号&gt;/</code></span></div>
          ${m.attempts.slice(0, 20).map((a) => `
            <div class="list-row">
              <span class="tag tag-blue">${esc(a.issue_key)}</span>
              <span class="tag">${esc(stageName(a.stage))}</span>
              <span class="link" data-open="${esc(a.root_task_id)}">${esc(a.title || a.root_task_id)}</span>
              <span>${esc(a.agent || "")}${a.model ? " · " + esc(a.model) : ""}</span>
              <span class="muted">${fmtTime(a.created_at)}</span>
              ${a.artifacts && a.artifacts.length ? `<span class="muted" title="${esc(a.artifacts.map((x) => x.path).join("\n"))}">📄 ${esc(a.artifacts.map((x) => x.filename).join(", "))}</span>` : ""}
            </div>`).join("")}
        </div>`).join("");
      $$("#activity-box [data-open]").forEach((el) => el.addEventListener("click", () => loadDetail(el.dataset.open)));
    }).catch(() => { $("#activity-box").textContent = "加载归档记录失败"; });
  }

  function issueIdByKey(key) {
    return (state.issues.find((x) => x.issue_key === key) || {}).id || "";
  }

  // ---------- 渲染：流程设置（阶段 2B） ----------
  let flowSettings = null;
  async function loadFlowSettings() {
    try {
      const d = await api(`/api/boards/${encodeURIComponent(state.slug)}`);
      flowSettings = { policy: d.policy, templates: d.templates, scope: d.scope };
      renderFlowPage();
    } catch (e) { toast("加载流程设置失败: " + e.message, true); }
  }

  function renderFlowPage() {
    if (!flowSettings) { $("#flow-page").innerHTML = `<div class="callout"><div class="callout-text">正在加载流程设置…</div></div>`; return; }
    const p = flowSettings.policy || {};
    const tpl = flowSettings.templates || [];
    const sc = flowSettings.scope || {};
    $("#flow-page").innerHTML = `
      <div class="callout"><div class="callout-text">
        <b>流程设置是工程级的</b>：策略与四环节模板保存在 <code>data/flow-policy.json</code> / <code>data/flow-templates.json</code>，所有 Hermes 项目共用。
        项目修改范围则是项目级的，在「项目概览」里单独设置（当前项目：<b>${esc(sc.label || "客户端 + 服务端")}</b>）。
      </div></div>

      <div class="agent-section">
        <div class="agent-section-head"><h2>⚙️ 流程控制策略</h2><span class="muted">影响暂停、返工与自动完成</span></div>
        <div class="form-grid">
          <div class="form-row"><label for="fp-auto">④ 功能验收通过后的行为</label>
            <select id="fp-auto" class="select">
              <option value="manual"${p.auto_complete === "manual" ? " selected" : ""}>停在「人工验收」，由我点通过（默认）</option>
              <option value="after_verify"${p.auto_complete === "after_verify" ? " selected" : ""}>自动完成（仍保留完整交付物与事件追溯）</option>
            </select></div>
          <div class="form-row"><label for="fp-rounds">单卡最大轮次上限</label>
            <input id="fp-rounds" class="input" type="number" min="1" max="20" value="${esc(p.max_rounds || 3)}" />
            <div class="field-note">退回或重试超过该轮次时要求人工强制确认，避免无限返工。</div></div>
          <div class="form-row"><label for="fp-timeout">单阶段预期耗时（秒，用于提示）</label>
            <input id="fp-timeout" class="input" type="number" min="60" max="14400" value="${esc(p.stage_timeout_hint || 1800)}" /></div>
          <div class="form-row"><label class="radio-row"><input id="fp-pause-blocked" type="checkbox"${p.pause_on_blocked ? " checked" : ""} /> 阶段阻塞时自动转为「等待人工回复」并提问</label></div>
          <div class="form-row"><label class="radio-row"><input id="fp-auto-return" type="checkbox"${p.auto_return_on_reject !== false ? " checked" : ""} /> ③/④ 报告结论不通过时自动退回上游重做</label>
            <div class="field-note">只读取报告里的结论标识行（结论 / 综合验收 / 验收判定 / 最终处理建议），不受正文「余额不足」「FAIL 用例」等描述影响；超轮次上限或报告未更新时交还人工。</div></div>
          <div class="form-row"><label for="fp-review-mode">评审退回口径</label>
            <select id="fp-review-mode" class="select">
              <option value="blocking_only"${p.review_mode !== "strict" ? " selected" : ""}>仅阻塞项退回（默认）：报告列出 P0/P1 可修阻塞项才退回，阻塞项=0 判附条件通过</option>
              <option value="strict"${p.review_mode === "strict" ? " selected" : ""}>严格：报告结论不通过就退回</option>
            </select>
            <div class="field-note">阻塞/待人工确认/建议 三类由报告结论下方三行汇总给出；待人工确认（范围、实机验证等）不再拖住流程，随报告交人工验收。</div></div>
          <div class="form-row"><label for="fp-max-returns">单卡自动退回次数上限（0=不限）</label>
            <input id="fp-max-returns" class="input" type="number" min="0" max="20" value="${esc(p.max_auto_returns ?? 2)}" />
            <div class="field-note">达到上限、或本轮阻塞项没有比上轮减少（疑似无进展/范围扩张）时，自动转人工处理，避免在 ②↔③ 之间空转。</div></div>
          <div class="form-row"><label for="fp-verify-mode">④ 功能验收模式（省额度）</label>
            <select id="fp-verify-mode" class="select">
              <option value="light"${p.verify_mode !== "full" && p.verify_mode !== "skip" ? " selected" : ""}>轻量功能验收（默认） · 核对原话、关键场景与证据，报告最多 10 行</option>
              <option value="full"${p.verify_mode === "full" ? " selected" : ""}>完整验收 · 逐项核对验收标准</option>
              <option value="skip"${p.verify_mode === "skip" ? " selected" : ""}>跳过 AI 验收：③ 通过后直接交人工验收，不再消耗模型额度</option>
            </select>
            <div class="field-note">轻量直连每轮通常派发一次，只读摘要，不重复工程审查。保留已登记的功能检查。精确单行文案替换可免模型，显示效果仍需人工确认。</div></div>
          <div class="form-row"><label for="fp-return-stage">自动退回目标环节</label>
            <select id="fp-return-stage" class="select">
              <option value="plan"${p.auto_return_stage === "plan" ? " selected" : ""}>① 策划方案</option>
              <option value="impl"${p.auto_return_stage === "impl" || !p.auto_return_stage ? " selected" : ""}>② 实施开发（默认）</option>
              <option value="review"${p.auto_return_stage === "review" ? " selected" : ""}>③ 工程验证</option>
            </select>
            <div class="field-note">仅对 ③ 工程验证 / ④ 功能验收生效；目标必须早于触发判定的环节，否则交还人工。</div></div>
        </div>
        <div class="agent-section-actions"><button class="btn btn-primary" id="fp-save" type="button">保存流程策略</button></div>
      </div>

      <div class="agent-section">
        <div class="agent-section-head"><h2>📝 四环节职责与交付物模板</h2><span class="muted">保存后用于新启动的卡，进行中的卡保留启动模板</span></div>
        ${tpl.map((s, i) => `<div class="tpl-card">
          <div class="tpl-head"><strong>${esc(s.name)}</strong><span class="muted">${esc(s.id)} · 产物文件名 <code>${esc(s.filename)}</code></span></div>
          <div class="form-grid">
            <div class="form-row"><label for="tpl-name-${i}">阶段名称</label><input id="tpl-name-${i}" class="input" value="${esc(s.name)}" /></div>
            <div class="form-row"><label for="tpl-file-${i}">默认产物文件名</label><input id="tpl-file-${i}" class="input" value="${esc(s.filename)}" /></div>
          </div>
          <div class="form-row"><label for="tpl-hint-${i}">列头提示</label><input id="tpl-hint-${i}" class="input" value="${esc(s.hint)}" /></div>
          <div class="form-row"><label for="tpl-role-${i}">职责说明（写入任务单）</label><textarea id="tpl-role-${i}" rows="3">${esc(s.role)}</textarea></div>
          <div class="form-row"><label for="tpl-deliv-${i}">交付物要求</label><textarea id="tpl-deliv-${i}" rows="2">${esc(s.deliverable)}</textarea></div>
        </div>`).join("")}
        <div class="agent-section-actions"><button class="btn btn-primary" id="tpl-save" type="button">保存四环节模板</button></div>
      </div>`;

    $("#fp-save").addEventListener("click", async () => {
      try {
        await api("/api/flow-policy", { method: "POST", body: JSON.stringify({
          auto_complete: $("#fp-auto").value,
          max_rounds: Number($("#fp-rounds").value),
          stage_timeout_hint: Number($("#fp-timeout").value),
          pause_on_blocked: $("#fp-pause-blocked").checked,
          auto_return_on_reject: $("#fp-auto-return").checked,
          auto_return_stage: $("#fp-return-stage").value,
          review_mode: $("#fp-review-mode").value,
          max_auto_returns: Number($("#fp-max-returns").value),
          verify_mode: $("#fp-verify-mode").value,
        })});
        toast("流程策略已保存，所有项目生效");
        await loadFlowSettings();
      } catch (e) { toast(e.message, true); }
    });
    $("#tpl-save").addEventListener("click", async () => {
      try {
        const items = tpl.map((s, i) => ({
          id: s.id, name: $("#tpl-name-" + i).value.trim(), hint: $("#tpl-hint-" + i).value.trim(),
          filename: $("#tpl-file-" + i).value.trim(), role: $("#tpl-role-" + i).value.trim(),
          deliverable: $("#tpl-deliv-" + i).value.trim(),
        }));
        await api("/api/flow-templates", { method: "POST", body: JSON.stringify({ templates: items }) });
        toast("四环节模板已保存，新启动的卡片生效");
        await loadHealth(); await loadFlowSettings();
      } catch (e) { toast(e.message, true); }
    });
  }

  // ---------- 渲染：集成验证面板 ----------
  function renderVerify() {
    // 该页展示阶段 0 的本机实测记录；他人本机没有这个演示看板时给出说明，不做无效跳转
    if (!state.boards.some((b) => b.slug === "wb-verify")) {
      $("#verify").innerHTML = `<div class="panel"><h3>集成验证看板</h3>
        <p class="muted">此页展示阶段 0 在本机的三项实测记录（记录于 <code>wb-verify</code> 看板）。当前本机没有该演示看板，属正常情况；实测结论见 <code>docs/阶段0-集成验证报告.md</code>。</p></div>`;
      return;
    }
    if (state.slug !== "wb-verify") {
      $("#verify").innerHTML = `<div class="panel"><h3>集成验证看板</h3>
        <p class="muted">阶段 0 的三项真实实测记录在 <span class="link" id="jump-verify">wb-verify</span> 看板中。点击切换到该看板查看。</p></div>`;
      const j = $("#jump-verify");
      if (j) j.addEventListener("click", () => {
        state.slug = "wb-verify"; renderProjectList(); renderProjectHeader(); loadIssues();
      });
      return;
    }
    const byKey = Object.fromEntries(state.issues.map((x) => [x.id, x]));
    const steps = [
      { title: "幂等创建 + 指定看板派发 + scratch 产物持久化",
        desc: "同一 idempotency-key 重复创建返回同一 ID；Hermes 用 deepseek-flash 真实执行，kanban_complete 将产物转为持久附件。",
        id: "t_ba56bcb2", evidence: "reward-rules.md" },
      { title: "跨阶段附件可用 + 依赖 + 连续派发不重复",
        desc: "第二阶段通过 --parent 与上游绝对路径，真实读取第一阶段产物并生成验收用例；连续两次 dispatch 只 spawn 一次。",
        id: "t_84f41e11", evidence: "acceptance-cases.md" },
      { title: "重启对账（模拟崩溃残留 claim）",
        desc: "构造过期 claim、失效 PID 的残留 run；dispatch 输出 Reclaimed: 1、Spawned: 1，重新领取并完成。",
        id: "t_5d297eb2", evidence: "reclaimed → claimed → done" },
    ];
    $("#verify").innerHTML = `
      <div class="panel" style="margin-bottom:14px">
        <h3>阶段 0 · 集成验证结果（全部基于真实 Hermes 执行）</h3>
        <p class="muted" style="margin:0">点击任一验证项可打开任务详情，查看事件时间线、运行记录与持久附件。</p>
      </div>
      <div class="panel">
        ${steps.map((s, i) => {
          const x = byKey[s.id];
          return `<div class="verify-step">
            <div class="verify-num">${i + 1}</div>
            <div class="verify-body">
              <strong>${esc(s.title)}</strong><p>${esc(s.desc)}</p>
              <div>
                ${x ? `<span class="link" data-open="${esc(s.id)}">${esc(x.issue_key)} · ${esc(x.title)}</span>` : `<span class="muted">任务不存在</span>`}
                <span class="tag tag-green" style="margin-left:8px">${x ? esc(x.status) + " · " + x.run_count + " 次运行 · " + x.attachments.length + " 附件" : "—"}</span>
                <span class="muted" style="margin-left:8px">证据: ${esc(s.evidence)}</span>
              </div>
            </div>
          </div>`;
        }).join("")}
      </div>`;
    $$("#verify [data-open]").forEach((el) => el.addEventListener("click", () => loadDetail(el.dataset.open)));
  }

  // ---------- 渲染：详情抽屉 ----------
  function openDrawer() { $("#drawer").classList.add("open"); $("#drawer-backdrop").classList.add("open"); }
  function closeDrawer() {
    $("#drawer").classList.remove("open"); $("#drawer-backdrop").classList.remove("open");
    state.selectedId = ""; state.detail = null; renderBoard();
  }

  function stageStripHtml(x) {
    const f = x.flow || {};
    const items = [{ id: "draft", name: "待定" }, ...stages(), { id: "human", name: "人工验收" }, { id: "done", name: "完成" }];
    const curIdx = items.findIndex((s) => s.id === f.stage);
    return `<div class="stage-strip">${items.map((s, i) => {
      const done = f.mode === "flow" && curIdx > i;
      const active = f.mode === "flow" && curIdx === i;
      const agent = stages().some((z) => z.id === s.id) ? agentLabel((state.agentData?.stage_agents || {})[s.id]) : (s.id === "human" ? "我" : "");
      return `<div class="stage-step${done ? " done" : ""}${active ? " active" : ""}">
        <div class="stage-dot">${done ? "✓" : i + 1}</div>
        <div class="stage-step-name">${esc(s.name)}</div>
        ${agent ? `<div class="stage-step-agent">${esc(agent)}</div>` : ""}
      </div>`;
    }).join("")}</div>`;
  }

  function renderDrawer() {
    const x = state.detail;
    if (!x) return;
    const f = x.flow || {};
    const isFlow = f.mode === "flow";
    const [tagCls, tagText] = STATUS_TAG[x.status] || ["tag", x.status];
    const [flCls, flText] = flowStatusTag(f);
    const tabs = [["detail", "详情"], ["stages", `阶段进度 (${(f.attempts || []).length})`],
      ["artifacts", `本卡附件 (${x.attachments.length})`], ["timeline", `时间线 (${x.events.length})`],
      ["runs", `运行记录 (${x.runs.length})`], ["comments", `讨论 (${x.comments.length})`]];

    let body = "";
    if (state.drawerTab === "detail") {
      let nextHint = "";
      if (isFlow) {
        if (f.stage === "draft") nextHint = "已保存为待定，尚未调用模型。点击「启动四环节」后，从①策划方案开始依次自动交接。";
        else if (f.stage === "human") nextHint = "四环节已完成，请查看阶段进度与交付物，点击「人工通过」或「退回重做」。";
        else if (f.stage === "done") nextHint = "人工验收已通过，本任务完成。";
        else if (f.stage_status === "waiting_input") nextHint = `流程已暂停等待你的回复：${f.waiting_question || f.blocked_reason || "请在下方填写补充说明并点「回复并继续」"}。`;
        else if (f.stage_status === "blocked") nextHint = `流程阻塞：${f.blocked_reason || "请检查阶段任务"}。可点击「重试当前阶段」。`;
        else nextHint = `当前处于「${stageName(f.stage)}」，由 ${agentLabel(f.current_agent)} 执行。完成后自动交给下一环节。`;
        if (f.paused) nextHint = "⏸ 已人工暂停：" + (f.pause_reason || "未填原因") + "。点击「恢复」后继续推进。";
        if (f.stage==="human" && !f.graph && f.events?.some(e=>e.kind==="verify_skipped" && e.detail?.includes("未配置流程检查")) && f.attempts?.at(-1)?.stage==="review")
          nextHint="③ 已完成，未配置流程检查，④ 未执行。请先核对服务端交接报告并人工实测，联调结果尚未确认。";
        if (f.graph && f.stage==="human") nextHint="联合验证完成，请进入协作中心查看证据与未覆盖项，再决定是否合入。";
        if (f.graph && !["done","human"].includes(f.stage)) nextHint="父任务 · 进入协作中心查看分支、审批方案或回复问题。"+(f.blocked_reason||"");
        if (f.quota_hint) nextHint += " ⚠ 疑似模型额度/限流问题：若主用模型不可用，可点「🔄 切换模型重试」显式切换到已登记的备用模型；工具不会自动换模型。";
      } else {
        nextHint = x.status === "done" ? "已完成并保留最终交付物。" :
          x.status === "running" ? "Hermes 正在执行，等待完成事件与产物校验。" :
          "存量任务，可按原生状态操作或派发。";
      }
      const board = state.boards.find((b) => b.slug === state.slug);
      const breakdown=Object.entries(f.stage_usage||{}).map(([key,t])=>{
        const name=({preflight:"前置复核",diagnosis:"独立诊断"})[key]||stageName(key);
        const value=t.measured?t.tokens.toLocaleString()+" Token":t.unknown?"未上报": "0 Token";
        const missing=t.unknown&&t.measured?"，另有 "+t.unknown+" 轮未上报":"";
        return `<div><b>${esc(name)}</b>　${value} · ${t.calls} 次派发 · ${t.rounds} 轮${missing}</div>`;
      }).join("");
      const scale = `累计耗时 ${fmtSec(f.total_elapsed_seconds || 0)} · 已记录派发 ${Number(f.calls || 0)} 次 · ${f.tokens!=null ? "已上报 " + Number(f.tokens) + " tokens" : "未上报 Token"}`;
      const over = (f.policy?.stage_timeout_hint || 0) && (f.attempts || []).some((a) => (a.elapsed_seconds || 0) > f.policy.stage_timeout_hint);
      body = `
        <div class="callout${f.stage === "done" ? " ok" : ""}">
          <div class="callout-title">当前结论与下一步</div>
          <div class="callout-text">${esc(x.result || "尚无执行结论")}\n\n下一步：${esc(nextHint)}</div>
        </div>
        ${qualityPanel(f)}
        ${breakdown?`<details class="callout" open><summary>分环节 Token · 含返工</summary>${breakdown}<div class="field-note">输入与输出合计，缓存读取不重复累加。缺失用量不估算，辅助调用单列。</div></details>`:""}
        ${f.stage === "human" ? ["review", "verify"].map(id => {
          const last = (f.attempts || []).filter(a => a.stage === id && a.decision === "pass").pop();
          if (!last?.evidence?.manual) return "";
          return `<div class="callout scope-warn" style="margin-top:10px"><b>${esc(stageName(id))} · 待人工确认</b>
            <div class="body-text">${esc(last.evidence.warning)}
${esc(last.summary || "")}</div></div>`;
        }).join("") : ""}
        ${board?.scope ? `<div class="callout" style="margin-top:10px"><div class="callout-text">🧭 项目修改范围：<b>${esc(board.scope.label)}</b>${board.scope.note ? " · " + esc(board.scope.note) : ""}</div></div>` : ""}
        ${isFlow && f.current_model ? `<div class="callout${f.quota_hint ? " scope-warn" : ""}" style="margin-top:10px"><div class="callout-text">🤖 本轮成员模型：<b>${esc(f.current_model)}</b>${f.model_switchable && f.model_options?.length > 1 ? ` · 备用：${esc(f.model_options.slice(1).join("、"))}` : ""}${f.quota_hint ? ` · ⚠ 疑似额度/限流，${f.model_switchable && f.model_options?.length > 1 ? "可用「🔄 切换模型重试」" : "请先在「Agent 与阶段 → 成员模型方案」登记备用模型"}` : ""}</div></div>` : ""}
        <div class="field-note" style="margin-top:10px">⏱ ${esc(scale)}${over ? " · ⚠ 有阶段已超过预期耗时，可考虑暂停/提问或重试" : ""} · 轮次上限 ${esc(f.policy?.max_rounds || 3)}</div>
        ${isFlow && !f.graph && f.stage_status === "waiting_input" ? `<div class="answer-box">
          <div class="section-title">回复人工提问</div>
          <div class="body-text" style="margin-bottom:8px">${esc(f.waiting_question || f.blocked_reason || "")}</div>
          <textarea id="answer-input" class="input" rows="2" placeholder="补充约束、修正方向或说明如何处理…"></textarea>
          <div style="margin-top:8px"><button class="btn btn-primary" id="btn-flow-answer" type="button">回复并继续（重试当前阶段）</button></div>
        </div>` : ""}
        ${f.checkout ? `<div class="callout"><b>独立工作区 · ${f.publication === "applied" ? "已合入" : f.publication === "reverted" ? "已撤销" : "待合入"}</b>
          <div class="body-text" style="overflow-wrap:anywhere">${esc(f.checkout)}</div>
          <p class="field-note">在「协作中心 → 证据」查看实施版本和 changes.patch。合入仅修改主工程工作目录，不提交或推送。</p></div>` : ""}
        ${f.execution?.log?.length ? `<div class="section-title">执行动态 ${f.execution.pid ? "· PID " + Number(f.execution.pid) : ""}</div>
          <pre style="white-space:pre-wrap">${esc(f.execution.log.join("\n"))}</pre>` : ""}
        ${stageStripHtml(x)}
        <div class="section-title">字段</div>
        <div class="field-grid">
          <div class="k">当前环节</div><div>${isFlow ? `<span class="${flCls}">${esc(stageName(f.stage))} · ${esc(flText)}</span>` : `<span class="${tagCls}">${esc(tagText)}</span>`}</div>
          <div class="k">执行 Agent</div><div class="v">${esc(isFlow && f.current_agent ? agentLabel(f.current_agent) : x.assignee)}</div>
          <div class="k">轮次</div><div class="v">${isFlow ? `第 ${f.round} 轮` : "—"}</div>
          <div class="k">模块</div><div><select class="select" id="meta-module" ${isFlow&&f.stage!=="draft"?"disabled":""}>${(state.modules.includes(x.module) ? state.modules : [x.module, ...state.modules]).map((m) => `<option${m === x.module ? " selected" : ""}>${esc(m)}</option>`).join("")}</select></div>
          <div class="k">优先级</div><div><select class="select" id="meta-prio">${["高", "中", "低"].map((m) => `<option${m === x.priority_label ? " selected" : ""}>${m}</option>`).join("")}</select></div>
          <div class="k">工作目录</div><div class="v">${x.workspace_path ? `📁 ${esc(x.workspace_path)} <span class="tag tag-blue">${esc(x.workspace_kind)}</span>` : "临时 scratch（未绑定项目文件夹）"}</div>
          <div class="k">原生 ID</div><div class="v">${esc(x.id)}</div>
          <div class="k">创建时间</div><div>${fmtTime(x.created_at)}</div>
          ${f.blocked_reason ? `<div class="k">阻塞原因</div><div class="tag tag-red">${esc(f.blocked_reason)}</div>` : ""}
          ${x.last_failure_error ? `<div class="k">最近错误</div><div class="tag tag-red">${esc(x.last_failure_error)}</div>` : ""}
        </div>
        <div class="section-title">原始需求 / 任务正文</div>
        <div class="body-text">${esc(x.body || "（无正文）")}</div>`;
    } else if (state.drawerTab === "stages") {
      const attempts = f.attempts || [];
      body = f.graph ? Object.entries(JSON.parse(f.graph).nodes).map(([key,n])=>
        `<div class="stage-detail-card"><strong>${esc(key)} · ${esc(n.task)}</strong>
          <p>${esc(({waiting:"等待",running:"运行中",question:"待回复",passed:"通过",failed:"阻塞",cancelled:"已停止"})[n.state])} · 第 ${Number(n.round||0)} 轮 · 依赖 ${esc(n.deps?.join("、")||"无")}</p>
          <div class="body-text">${esc(n.reason||n.summary||"")}</div>
          ${checkResults(attempts.find(a=>a.native_task_id===n.run)||{})}</div>`).join("") :
        `<p class="muted" style="margin-top:0">每个环节都直连派发给本机 ai-team 成员，顺序串行、上游产物自动传给下游；③/④ 报告结论不通过时按流程策略自动退回上游，同一张业务卡始终只占一个看板卡位。</p>
        ${stages().map((s, idx) => {
          const list = attempts.filter((a) => a.stage === s.id);
          const cur = list.slice().reverse()[0];
          const stTag = !cur ? ["tag", "未开始"] : cur.decision === "pass" ? ["tag tag-green", "已通过"]
            : cur.decision === "rejected" ? ["tag tag-red", "结论不通过"]
            : ["invalid","fail","interrupted","cancelled"].includes(cur.decision) ? ["tag tag-red", "需处理"]
            : cur.decision === "stale" ? ["tag", "已过期"] : ["tag tag-purple", cur.native_status || "执行中"];
          return `<div class="stage-detail-card">
            <div class="stage-detail-head">
              <strong>${esc(s.name)}</strong>
              <span class="${stTag[0]}">${stTag[1]}</span>
              <span class="muted" style="margin-left:auto">${esc(s.hint)}</span>
            </div>
            <div class="muted" style="font-size:11px;margin:4px 0 8px">指派 Agent：${esc(agentLabel((state.agentData?.stage_agents || {})[s.id]))}${cur ? ` · 实际执行：${esc(agentLabel(cur.agent))} · 第 ${cur.round} 轮 · 原生 ${esc(cur.native_task_id)}` : ""}</div>
            ${cur ? `<div class="stage-detail-body">
              ${checkResults(cur)}
              ${cur.error ? `<div class="body-text">${esc(cur.error)}</div>` : ""}
              ${cur.summary ? `<div style="margin-bottom:6px">结论：${esc(cur.summary.slice(0, 260))}</div>` : ""}
              ${(cur.attachments || []).length ? `<div class="stage-files">${cur.attachments.map((a) => `
                <span class="file-chip">📄 <span class="link" data-stage-file="${esc(cur.native_task_id)}/${esc(a.filename)}">${esc(a.filename)}</span> <span class="muted">${fmtSize(a.size)}</span></span>`).join("")}</div>` : `<span class="muted" style="font-size:11px">尚无交付物</span>`}
            </div>` : ""}
            ${list.length > 1 ? `<details class="field-note"><summary>历史执行（${list.length - 1}）</summary>${list.slice(0,-1).reverse().map(a =>
              `<div>第 ${Number(a.round)} 轮 · ${esc(a.decision || a.native_status)} ${a.archive ? (a.attachments || []).map(file =>
                `<span class="link" data-stage-file="${esc(a.native_task_id)}/${esc(file.filename)}">${esc(file.filename)}</span>`).join(" · ") : "旧记录无独立快照"}</div>`).join("")}</details>` : ""}
          </div>`;
        }).join("")}
        ${(f.events || []).length ? `<div class="section-title">流程审计</div>
          <div class="timeline">${f.events.map((e) => `
            <div class="tl-item"><div class="tl-head"><span class="tl-kind">${esc(KIND_LABEL[e.kind] || e.kind)}</span>
              <span class="muted">${esc(stageName(e.stage))}</span><span class="tl-time">${fmtTime(e.created_at)}</span></div>
              ${e.detail ? `<div class="tl-payload">${esc(e.detail)}</div>` : ""}</div>`).join("")}</div>` : ""}`;
    } else if (state.drawerTab === "artifacts") {
      body = x.attachments.length ? x.attachments.map((a) => `
        <div class="artifact-row">
          <span>📄</span>
          <div style="flex:1"><div class="fname">${esc(a.filename)}</div>
            <div class="muted" style="font-size:11px">${fmtSize(a.size)} · ${fmtTime(a.created_at)}</div></div>
          <button class="btn-link" data-preview="${esc(a.filename)}">预览</button>
          <button class="btn-link" data-download="${esc(a.filename)}">下载</button>
        </div>
        ${state.previewFile === a.filename ? `<div class="artifact-preview" id="artifact-preview">加载中…</div>` : ""}
      `).join("") : `<div class="muted">本卡根任务暂无附件；各阶段交付物请在「阶段进度」中查看与预览。</div>`;
    } else if (state.drawerTab === "timeline") {
      body = `<div class="timeline">${x.events.slice().reverse().map((e) => `
        <div class="tl-item kind-${esc(e.kind)}">
          <div class="tl-head"><span class="tl-kind">${esc(KIND_LABEL[e.kind] || e.kind)}</span>
            ${e.run_id ? `<span class="tag">run #${e.run_id}</span>` : ""}
            <span class="tl-time">${fmtTime(e.created_at)}</span></div>
          ${e.payload ? `<div class="tl-payload">${esc(prettyPayload(e.payload))}</div>` : ""}
        </div>`).join("")}</div>`;
    } else if (state.drawerTab === "runs") {
      body = x.runs.length ? x.runs.slice().reverse().map((r) => `
        <div class="panel" style="margin-bottom:10px;padding:12px">
          <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
            <strong>Run #${r.id}</strong>
            <span class="tag ${r.outcome === "completed" ? "tag-green" : r.status === "running" ? "tag-purple" : "tag-red"}">${esc(r.outcome || r.status)}</span>
            <span class="muted" style="margin-left:auto">${esc(r.profile || "default")} · ${fmtTime(r.started_at)}</span>
          </div>
          <div class="muted" style="font-size:11px">耗时 ${elapsed(r.started_at, r.ended_at)} · worker_pid ${esc(r.worker_pid || "—")}</div>
          ${r.summary ? `<div style="margin-top:6px">${esc(r.summary)}</div>` : ""}
          ${r.error ? `<div class="tag tag-red" style="margin-top:6px">${esc(r.error)}</div>` : ""}
        </div>`).join("") : `<div class="muted">尚无运行记录。</div>`;
    } else {
      body = `${x.comments.length ? x.comments.map((c) => `
        <div class="list-row"><span class="avatar">${esc((c.author || "U").slice(0, 1).toUpperCase())}</span>
          <div><strong>${esc(c.author)}</strong> <span class="muted">${fmtTime(c.created_at)}</span>
          <div style="margin-top:3px;white-space:pre-wrap">${esc(c.body)}</div></div></div>`).join("") : `<div class="muted">暂无讨论。</div>`}
        <div class="comment-box">
          <textarea id="comment-input" class="input" placeholder="写一条评论，会写入 Hermes 原生任务上下文…"></textarea>
          <div><button id="btn-comment" class="btn btn-primary" type="button">发表评论</button></div>
        </div>`;
    }

    const actions = [];
    if(isFlow) actions.push('<button class="btn btn-primary" id="btn-studio">协作中心</button>');
    if (isFlow && f.current_task_id?.startsWith("local:") && ["queued","running"].includes(f.stage_status))
      actions.push(`<button class="btn btn-subtle" id="btn-flow-cancel" type="button">停止本轮</button>`);
    if (isFlow && f.stage === "done" && f.publication === "applied")
      actions.push(`<button class="btn btn-subtle" id="btn-flow-revert" type="button">撤销合入</button>`);
    if (isFlow && f.stage === "draft") actions.push(`<button class="btn btn-primary" id="btn-flow-start" type="button">▶ 启动四环节</button>`);
    if (isFlow && f.stage === "human") {
      actions.push(`<button class="btn btn-primary" id="btn-flow-approve" type="button">${f.checkout ? "通过并合入" : "✓ 人工通过"}</button>`);
      if(!f.graph) actions.push(`<button class="btn btn-subtle" id="btn-flow-return" type="button">↩ 退回重做</button>`);
    }
    if (isFlow && !f.graph && ["impl","review","verify"].includes(f.stage) && ["waiting_input","blocked"].includes(f.stage_status))
      if(!f.graph) actions.push(`<button class="btn btn-subtle" id="btn-flow-return" type="button">↩ 退回重做</button>`);
    if (isFlow && !f.graph && (f.stage_status === "blocked" || f.stage_status === "waiting_input")) actions.push(`<button class="btn btn-primary" id="btn-flow-retry" type="button">↻ 重试当前阶段</button>`);
    if (isFlow && !f.graph && ["plan","impl","review","verify"].includes(f.stage)) {
      actions.push(f.paused
        ? `<button class="btn btn-subtle" id="btn-flow-resume" type="button">▶ 恢复</button>`
        : `<button class="btn btn-subtle" id="btn-flow-pause" type="button">⏸ 暂停</button>`);
      if (!["queued","running"].includes(f.stage_status)||f.current_task_id?.startsWith("local:")) actions.push(`<button class="btn btn-subtle" id="btn-flow-ask" type="button">❓ 向人工提问</button>`);
      if (f.model_switchable && (f.model_options || []).length > 1)
        actions.push(`<button class="btn btn-subtle" id="btn-flow-model" type="button">🔄 切换模型重试</button>`);
    }
    if (!isFlow) actions.push(`<button class="btn btn-subtle" id="btn-dispatch-one" type="button">▶ 派发一次</button>`);
    if (!isFlow) {
      actions.push(x.status !== "blocked" ? `<button class="btn btn-subtle" id="btn-block" type="button">阻塞</button>` : `<button class="btn btn-subtle" id="btn-unblock" type="button">解除阻塞</button>`);
      actions.push(x.status !== "archived" ? `<button class="btn btn-subtle" id="btn-archive" type="button">归档</button>` : "");
    }

    $("#drawer-content").innerHTML = `
      <div class="drawer-head">
        <div class="drawer-head-top">
          <span class="card-key">${esc(x.issue_key)}</span><span>·</span>
          <span>${esc(x.module)}</span><span>·</span><span>${esc(x.id)}</span>
          <button class="btn-link" id="btn-close-drawer" style="margin-left:auto">✕ 关闭</button>
        </div>
        <h2>${esc(x.title)}</h2>
        <div class="drawer-actions">${actions.join("")}</div>
      </div>
      <div class="drawer-tabs">
        ${tabs.map(([k, label]) => `<button class="drawer-tab${state.drawerTab === k ? " active" : ""}" data-dtab="${k}" type="button">${esc(label)}</button>`).join("")}
      </div>
      <div class="drawer-body">${body}</div>`;

    $("#btn-close-drawer").addEventListener("click", closeDrawer);
    $$(".drawer-tab").forEach((el) => el.addEventListener("click", () => {
      state.drawerTab = el.dataset.dtab; state.previewFile = ""; renderDrawer();
    }));
    $$("#drawer-content [data-open]").forEach((el) => el.addEventListener("click", () => loadDetail(el.dataset.open)));
    const bindAct = (id, fn) => { const b = $(id); if (b) b.addEventListener("click", fn); };
    bindAct("#btn-dispatch-one", triggerDispatch);
    bindAct("#btn-block", () => changeStatus("blocked"));
    bindAct("#btn-unblock", () => changeStatus("unblock"));
    bindAct("#btn-archive", () => changeStatus("archived"));
    bindAct("#btn-studio",()=>studio(x));
    bindAct("#q-hold",()=>flowAction("quality",{hold:!f.quality.hold}));
    bindAct("#q-note",()=>{const note=prompt("补充给后续执行的事实",f.quality.note||"");if(note!==null)flowAction("quality",{note});});
    bindAct("#q-now",()=>{
      const key=f.graph?prompt("失败节点编号",Object.keys(JSON.parse(f.graph).nodes).find(k=>JSON.parse(f.graph).nodes[k].state==="failed")||""):"impl";
      if(key&&confirm("已核对旧执行退出及残留改动？诊断与实施分别计费。"+(!f.graph&&!f.checkout?"原地写入无法撤销。":"")))flowAction("takeover",{key});
    });
    bindAct("#btn-flow-start", () => flowAction("start"));
    bindAct("#btn-flow-approve", () => {
      const warnings=[...new Set((f.attempts||[]).filter(a=>a.decision==="pass").map(a=>a.evidence?.warning).filter(Boolean))];
      const question=(warnings.length?"请先核对以下人工事项（含历史轮次）\n"+warnings.join("\n")+"\n":"")+(f.checkout?"将已验证的补丁应用到主工程工作目录？若目标文件已改变会停止。":"确认通过验收？");
      if (confirm(question)) flowAction("approve");
    });
    bindAct("#btn-flow-cancel", () => {
      if (confirm("停止当前排队或正在运行的本机执行及子进程？已经写入的文件会保留。")) flowAction("cancel");
    });
    bindAct("#btn-flow-revert", () => {
      if (confirm("撤销这张卡合入的补丁并返回人工验收？如检测到后续改动会停止。")) flowAction("revert");
    });
    bindAct("#btn-flow-retry", () => flowAction("retry"));
    bindAct("#btn-flow-model", () => showModelModal(x));
    bindAct("#btn-flow-return", () => showReturnModal(x));
    bindAct("#btn-flow-pause", () => showAskModal("暂停流程", "填写暂停原因（可选）", "暂停后推进器不再交接下一环节", "pause", "暂停"));
    bindAct("#btn-flow-resume", () => flowAction("resume"));
    bindAct("#btn-flow-ask", () => showAskModal("向人工提问", "写下需要人工确认的问题", "正在运行的直连任务会停止，已写入的改动保留。回复后从当前阶段重试", "ask", "发出提问"));
    bindAct("#btn-flow-answer", async () => {
      const answer = $("#answer-input")?.value.trim();
      if (!answer) return toast("请填写回复内容", true);
      await flowAction("answer", { answer });
    });

    if (state.drawerTab === "detail") {
      const saveMeta = async () => {
        try {
          await api(`/api/boards/${encodeURIComponent(state.slug)}/issues/${encodeURIComponent(x.id)}/meta`, {
            method: "PATCH", body: JSON.stringify({
              module: $("#meta-module").value, priority_label: $("#meta-prio").value,
            }),
          });
          toast("已更新模块与优先级"); loadIssues(true);
        } catch (e) { toast(e.message, true); }
      };
      $("#meta-module").addEventListener("change", saveMeta);
      $("#meta-prio").addEventListener("change", saveMeta);
    }
    if (state.drawerTab === "artifacts" || state.drawerTab === "stages") {
      $$("[data-preview]").forEach((el) => el.addEventListener("click", async () => {
        state.previewFile = state.previewFile === el.dataset.preview ? "" : el.dataset.preview;
        renderDrawer();
        if (!state.previewFile) return;
        const u = `/api/boards/${encodeURIComponent(state.slug)}/attachments/${encodeURIComponent(x.id)}/${encodeURIComponent(state.previewFile)}`;
        try { const r = await fetch(u); $("#artifact-preview").textContent = await r.text(); }
        catch (e) { $("#artifact-preview").textContent = "读取失败: " + e.message; }
      }));
      $$("[data-download]").forEach((el) => el.addEventListener("click", () => {
        const u = `/api/boards/${encodeURIComponent(state.slug)}/attachments/${encodeURIComponent(x.id)}/${encodeURIComponent(el.dataset.download)}`;
        window.open(u, "_blank");
      }));
      $$("[data-stage-file]").forEach((el) => el.addEventListener("click", () => {
        const [nid, ...rest] = el.dataset.stageFile.split("/");
        const fn = rest.join("/");
        window.open(`/api/boards/${encodeURIComponent(state.slug)}/attachments/${encodeURIComponent(nid)}/${encodeURIComponent(fn)}`, "_blank");
      }));
    }
    if (state.drawerTab === "comments") {
      $("#btn-comment").addEventListener("click", async () => {
        const body = $("#comment-input").value.trim();
        if (!body) return toast("请输入评论内容", true);
        try {
          await api(`/api/boards/${encodeURIComponent(state.slug)}/issues/${encodeURIComponent(x.id)}/comment`, {
            method: "POST", body: JSON.stringify({ body }),
          });
          toast("评论已写入 Hermes 任务"); loadDetail(x.id, true); loadIssues(true);
          $("#comment-input").value = "";
        } catch (e) { toast(e.message, true); }
      });
    }
  }

  function prettyPayload(raw) { try { return JSON.stringify(JSON.parse(raw), null, 2); } catch { return raw; } }

  async function changeStatus(target) {
    if (!state.selectedId) return;
    try {
      await api(`/api/boards/${encodeURIComponent(state.slug)}/issues/${encodeURIComponent(state.selectedId)}/status`, {
        method: "POST", body: JSON.stringify({ status: target }),
      });
      toast("状态已更新"); loadIssues();
    } catch (e) { toast(e.message, true); }
  }

  async function flowAction(action, extra = {}) {
    if (!state.selectedId) return;
    try {
      await api(`/api/boards/${encodeURIComponent(state.slug)}/flow/${encodeURIComponent(state.selectedId)}/${action}`, {
        method: "POST", body: JSON.stringify({revision:state.detail?.flow?.revision, expected:state.detail?.flow?.current_task_id || "", workspace:state.detail?.flow?.checkout || "", ...extra}),
      });
      toast({ cancel:"已停止本轮，可核对后重试", revert:"已撤销本次合入", start: "四环节流程已启动", approve: "人工验收通过，任务已完成",
              return: "已退回指定阶段并重跑", retry: "已重新派发当前阶段",
              pause: "流程已暂停", resume: "流程已恢复", ask: "问题已发出，等待人工回复",
              answer: "已记录回复并重试当前阶段",
              switch_model: "已切换成员模型并重新派发当前环节" }[action] || "已更新");
      hideModal();
      await loadIssues();
      await loadDetail(state.selectedId, true);
    } catch (e) { toast(e.message, true); }
  }

  function showReturnModal(x) {
    showModal(`
      <h2>退回重做 · ${esc(x.issue_key)}</h2>
      <p class="muted" style="margin-top:-8px">选择要回到的环节，填写退回意见。下游环节结果会标为过期并重新验证，历史记录保留。</p>
      <div class="form-row"><label for="rt-stage">退回目标环节</label>
        <select id="rt-stage" class="select">${stages().filter((s,i) => x.flow.stage === "human" || i < stages().findIndex(v => v.id === x.flow.stage)).map((s, i) => `<option value="${esc(s.id)}"${i === 0 ? " selected" : ""}>${esc(s.name)} · ${esc(s.hint)}</option>`).join("")}</select></div>
      <div class="form-row"><label for="rt-reason">退回意见 *</label>
        <textarea id="rt-reason" placeholder="例如：验收标准缺少跨天重置的边界用例，请补充后重跑…"></textarea></div>
      <div class="form-row"><label class="radio-row"><input id="rt-force" type="checkbox" /> 超过最大轮次上限时强制继续（需人工确认）</label></div>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">确认退回并重跑</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", () => {
      const reason = $("#rt-reason").value.trim();
      if (!reason) return toast("请填写退回意见", true);
      flowAction("return", { to_stage: $("#rt-stage").value, reason, force: $("#rt-force").checked });
    });
  }

  function showModelModal(x) {
    const f = x.flow || {};
    const opts = f.model_options || [];
    const cur = f.current_model || opts[0] || "";
    showModal(`
      <h2>切换成员模型 · ${esc(x.issue_key)}</h2>
      <p class="muted" style="margin-top:-8px">只影响这张卡的当前环节，从新的一轮重新派发；上游已通过的交付物保留，切换记录写入流程审计。工具不会自动换模型，本操作完全由你确认。</p>
      <div class="callout"><div class="callout-text">当前环节：${esc(stageName(f.stage))} · 本轮模型 <b>${esc(cur)}</b>${f.quota_hint ? " · ⚠ 疑似额度/限流" : ""}</div></div>
      <div class="form-row"><label for="ms-model">切换到</label>
        <select id="ms-model" class="select">${opts.map((m, i) => `<option value="${esc(m)}"${i === 0 ? " selected" : ""}>${esc(m)}${i === 0 ? "（主用）" : "（备用）"}${m === cur ? " · 当前" : ""}</option>`).join("")}</select></div>
      <div class="form-row"><label for="ms-reason">原因（写入任务单与审计）</label>
        <textarea id="ms-reason" rows="2" placeholder="例如：hy4.1flash 额度用完，改用 hy4 完成验收复核">${esc(f.quota_hint ? "主用模型额度/限流不可用，改用备用模型完成本环节" : "")}</textarea></div>
      <div class="form-row"><label class="radio-row"><input id="ms-force" type="checkbox" /> 强制（仍在运行中或已超轮次上限时）</label></div>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">切换并重新派发</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", () => {
      flowAction("switch_model", { model: $("#ms-model").value,
        reason: $("#ms-reason").value.trim(), force: $("#ms-force").checked });
    });
  }

  function showAskModal(title, label, hint, action, submitText) {
    showModal(`
      <h2>${esc(title)}</h2>
      <p class="muted" style="margin-top:-8px">${esc(hint)}</p>
      <div class="form-row"><label for="ask-text">${esc(label)}</label>
        <textarea id="ask-text" rows="3" placeholder="填写说明…"></textarea></div>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">${esc(submitText)}</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", () => {
      const key = action === "pause" ? "reason" : "question";
      flowAction(action, { [key]: $("#ask-text").value.trim() });
    });
  }

  async function triggerDispatch() {
    try {
      await api(`/api/boards/${encodeURIComponent(state.slug)}/dispatch`, {
        method: "POST", body: JSON.stringify({ max: 4 }),
      });
      toast("已触发 Hermes 派发，正在后台运行…");
      setTimeout(() => loadIssues(), 1500);
      setTimeout(() => loadIssues(), 5000);
    } catch (e) { toast(e.message, true); }
  }

  // ---------- 弹窗 ----------
  function showModal(html) { $("#modal").innerHTML = html; $("#modal-backdrop").classList.add("open"); }
  function hideModal() { $("#modal-backdrop").classList.remove("open"); }

  // 耗时操作：弹窗中央转圈 + 期间禁止重复点击/点遮罩关闭，逻辑处理完圈消失
  async function withModalBusy(text, fn) {
    const modal = $("#modal"), backdrop = $("#modal-backdrop");
    if (backdrop.classList.contains("busy")) return false;
    const buttons = $$("button", modal).map((el) => ({ el, was: el.disabled }));
    buttons.forEach(({ el }) => { el.disabled = true; });
    backdrop.classList.add("busy");
    const veil = document.createElement("div");
    veil.className = "modal-busy";
    veil.innerHTML = `<div class="busy-box"><span class="spin"></span><span>${esc(text)}</span></div>`;
    modal.appendChild(veil);
    try {
      await fn();
      return true;
    } finally {
      veil.remove();
      backdrop.classList.remove("busy");
      buttons.forEach(({ el, was }) => { el.disabled = was; });
    }
  }

  function showCreateIssue() {
    const board = state.boards.find((b) => b.slug === state.slug);
    const sa = state.agentData?.stage_agents || {};
    const preview = stages().map((s) => `${s.short}→${agentLabel(sa[s.id])}`).join(" · ");
    showModal(`
      <h2>一句话建卡 · ${esc(state.slug)}</h2>
      <p class="muted" style="margin-top:-8px">说一件事就建一张业务卡。默认保存在「待定」，不调用模型。小任务可启动四环节。多分支任务创建后打开「协作中心」拆分。</p>
      ${board?.workdir ? `<div class="callout" style="margin-bottom:12px"><div class="callout-text">📁 本卡所有环节将在项目文件夹 <code>${esc(board.workdir)}</code> 内执行</div></div>` : ""}
      ${board?.scope ? `<div class="callout" style="margin-bottom:12px"><div class="callout-text">🧭 本项目修改范围：<b>${esc(board.scope.label)}</b>${board.scope.note ? " · " + esc(board.scope.note) : ""}<br/><span class="muted">四环节任务单与评审/验收均强制遵守，范围外内容只输出交接清单。</span></div></div>` : ""}
      <div class="callout" style="margin-bottom:12px"><div class="callout-text">当前工程级阶段分配：${esc(preview)} → 人工验收<br/><span class="muted">可在看板顶部列头或「Agent 与阶段」页全局调整</span></div></div>
      <div class="form-row">
        <label for="f-title">一句话需求 *</label>
        <input id="f-title" class="input" placeholder="例如：给好友系统加一个每天只能领一次的奖励" />
      </div>
      <div class="form-row">
        <label for="f-body">补充说明（可选：素材、约束、目标平台…）</label>
        <textarea id="f-body" placeholder="第一阶段策划 Agent 会自动补全方案、验收标准与测试用例"></textarea>
      </div>
      <div class="form-grid">
        <div class="form-row"><label for="f-module">模块（泳道）</label>
          <select id="f-module" class="select">${state.modules.map((m) => `<option>${esc(m)}</option>`).join("")}</select></div>
        <div class="form-row"><label for="f-prio">优先级</label>
          <select id="f-prio" class="select"><option>中</option><option>高</option><option>低</option></select></div>
      </div>
      <div class="form-row"><label class="radio-row"><input id="f-autostart" type="checkbox" /> 创建后立即启动四环节（不勾选则先保存在「待定」）</label></div>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">创建任务卡</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", async () => {
      const title = $("#f-title").value.trim();
      if (!title) return toast("请输入一句话需求", true);
      const startNow=$("#f-autostart").checked;
      const submit=$("#m-submit");
      submit.disabled=true;
      try {
        const d = await api(`/api/boards/${encodeURIComponent(state.slug)}/issues`, {
          method: "POST", body: JSON.stringify({
            title, body: $("#f-body").value.trim(), status: "triage",
            module: $("#f-module").value, priority_label: $("#f-prio").value,
            auto_start: startNow,
          }),
        });
        hideModal();
        toast(d.start_error?"已保存待定，启动失败："+d.start_error:startNow ? `已创建 ${d.meta.issue_key} 并启动四环节` : `已保存为待定 ${d.meta.issue_key}，未调用模型`);
        await loadIssues();
        loadDetail(d.task_id);
      } catch (e) { toast(e.message, true); } finally {submit.disabled=false;}
    });
  }

  function chooseFolder(inputEl) {
    let bd = document.getElementById("folder-dialog-backdrop");
    if (!bd) {
      bd = document.createElement("div");
      bd.id = "folder-dialog-backdrop";
      bd.className = "folder-backdrop";
      document.body.appendChild(bd);
    }
    bd.classList.add("open");
    const close = () => bd.classList.remove("open");
    let currentPath = inputEl.value.trim();

    async function render(path) {
      let data;
      try { data = await api("/api/fs" + (path ? "?path=" + encodeURIComponent(path) : "")); }
      catch (e) { toast(e.message, true); return; }
      currentPath = data.path || "";
      bd.innerHTML = `
        <div class="folder-dialog">
          <h2>选择项目文件夹</h2>
          <p class="muted" style="margin-top:-8px">直接浏览本机目录，回填完整绝对路径（如 E:\\GL）。</p>
          <div class="folder-path-row">
            <input id="fd-path" class="input" value="${esc(currentPath)}" placeholder="输入绝对路径，如 E:\\GL" />
            <button class="btn btn-subtle" id="fd-go" type="button">进入</button>
          </div>
          <div class="fd-drives">
            ${data.drives.map((d) => `<button class="fd-drive${currentPath.toLowerCase() === d.toLowerCase() ? " active" : ""}" data-path="${esc(d)}" type="button">${esc(d)}</button>`).join("")}
          </div>
          <div class="fd-list">
            ${data.parent ? `<button class="fd-dir fd-up" data-path="${esc(data.parent)}" type="button">↑ 上级目录</button>` : ""}
            ${data.dirs.map((d) => `<div class="fd-row"><button class="fd-dir" data-path="${esc(d.path)}" type="button">📁 ${esc(d.name)}</button><button class="fd-pick" data-path="${esc(d.path)}" type="button">选此目录</button></div>`).join("") || `<div class="fd-empty">该目录下暂无子文件夹</div>`}
          </div>
          <div class="fd-new">
            <input id="fd-new-name" class="input" placeholder="在当前目录下新建子文件夹名" />
            <button class="btn btn-subtle" id="fd-mkdir" type="button">新建并进入</button>
          </div>
          <div class="modal-actions">
            <button class="btn btn-subtle" id="fd-cancel" type="button">取消</button>
            <button class="btn btn-primary" id="fd-ok" type="button">选择此目录</button>
          </div>
        </div>`;
      bd.querySelectorAll("[data-path]").forEach((el) => el.addEventListener("click", () => render(el.getAttribute("data-path"))));
      $("#fd-go").addEventListener("click", () => render($("#fd-path").value.trim()));
      $("#fd-path").addEventListener("keydown", (e) => { if (e.key === "Enter") render($("#fd-path").value.trim()); });
      $("#fd-mkdir").addEventListener("click", async () => {
        const name = $("#fd-new-name").value.trim();
        if (!name) return toast("请输入文件夹名称", true);
        try {
          const d = await api("/api/fs/mkdir", { method: "POST", body: JSON.stringify({ parent: currentPath, name }) });
          toast(`已创建 ${d.path}`); await render(d.path);
        } catch (e) { toast(e.message, true); }
      });
      $("#fd-cancel").addEventListener("click", close);
      $("#fd-ok").addEventListener("click", () => {
        const val = $("#fd-path").value.trim();
        if (!val) return toast("请先选择或输入目录", true);
        inputEl.value = val; inputEl.dispatchEvent(new Event("input", { bubbles: true })); close();
      });
    }
    render(currentPath);
  }

  function showEditWorkdir(board) {
    showModal(`
      <h2>绑定本地文件夹 · ${esc(board.name)}</h2>
      <p class="muted" style="margin-top:-8px">绑定后，本项目所有阶段都会在该文件夹内执行，并写入 Hermes Board 的默认工作目录。</p>
      <div class="form-row"><label for="w-dir">项目文件夹绝对路径 *</label>
        <div class="folder-picker-row">
          <input id="w-dir" class="input" value="${esc(board.workdir || "")}" placeholder="例如 E:\\GL" />
          <button class="btn btn-subtle" id="w-pick" type="button">📁 选择</button>
        </div></div>
      <div class="form-row"><label class="radio-row"><input id="w-create" type="checkbox" /> 文件夹不存在时自动创建</label></div>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">保存目录</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#w-pick").addEventListener("click", () => chooseFolder($("#w-dir")));
    $("#m-submit").addEventListener("click", async () => {
      try {
        await api(`/api/boards/${encodeURIComponent(state.slug)}/workdir`, {
          method: "PATCH", body: JSON.stringify({ workdir: $("#w-dir").value.trim(), create_folder: $("#w-create").checked }),
        });
        hideModal(); toast("项目文件夹已更新"); await loadBoards(); await loadIssues();
      } catch (e) { toast(e.message, true); }
    });
  }

  function deriveProjectKeys(name, workdir) {
    const folder = String(workdir || "").replace(/\\/g, "/").split("/").filter(Boolean).pop() || "";
    const candidate = [folder, name].find((s) => /[a-z0-9]/i.test(String(s || ""))) || "";
    let slug = String(candidate).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 36);
    if (!slug) slug = "proj-" + String(Date.now()).slice(-5);
    const asciiName = String(name || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    const prefix = (/^[A-Z]/.test(asciiName) ? asciiName : slug.toUpperCase().replace(/[^A-Z0-9]/g, "")).slice(0, 4) || "PROJ";
    return { slug, prefix };
  }

  function showCreateProject() {
    showModal(`
      <h2>新建项目（独立分组）</h2>
      <p class="muted" style="margin-top:-8px">每个项目 = 一块独立 Hermes Board + 一个本地文件夹。项目下所有任务都在该文件夹内执行；四个环节的 Agent 由工程级配置统一提供。</p>
      <div class="form-row"><label for="p-name">项目名称 *</label>
        <input id="p-name" class="input" placeholder="如：星海手游" /></div>
      <div class="form-row"><label for="p-workdir">本地项目文件夹（绝对路径）*</label>
        <div class="folder-picker-row">
          <input id="p-workdir" class="input" placeholder="例如 E:\\xinghai-game" />
          <button class="btn btn-subtle" id="p-pick" type="button">📁 选择</button>
        </div>
        <div class="field-note">点「📁 选择」可浏览本机目录，自动回填完整绝对路径。</div></div>
      <div class="form-row"><label class="radio-row"><input id="p-create-dir" type="checkbox" checked /> 文件夹不存在时自动创建</label></div>
      <div class="form-row"><label for="p-desc">项目说明</label><input id="p-desc" class="input" placeholder="项目描述" /></div>
      <div class="form-row"><label for="p-scope">🧭 项目修改范围（四环节强制约束）</label>
        <select id="p-scope" class="select">
          <option value="both">客户端 + 服务端（都可改）</option>
          <option value="client">仅客户端（不改服务端逻辑）</option>
          <option value="server">仅服务端（不改客户端逻辑）</option>
          <option value="custom">自定义约束</option>
        </select>
        <div class="field-note">写入每个阶段任务单与评审/验收必查项；范围外内容只输出交接清单，不直接改动。</div></div>
      <div class="form-row"><label for="p-scope-note">范围补充说明（可选）</label>
        <textarea id="p-scope-note" class="input" rows="2" placeholder="如：服务端由专门同事负责；只产出接口约定与交接清单"></textarea></div>
      <div class="callout" id="p-key-preview" style="margin:4px 0 12px"><div class="callout-text">任务编号将自动生成，例如 <code>PROJ-1</code>、<code>PROJ-2</code></div></div>
      <details class="advanced-box">
        <summary>高级：底层标识（一般自动派生，无需修改）</summary>
        <div class="form-grid">
          <div class="form-row"><label for="p-slug">Hermes Board Slug</label><input id="p-slug" class="input" placeholder="由项目文件夹自动生成" /></div>
          <div class="form-row"><label for="p-prefix">任务编号前缀（Jira 项目 KEY）</label><input id="p-prefix" class="input" placeholder="由项目名自动生成" /></div>
        </div>
      </details>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">创建项目</button>
      </div>`);
    const dirty = { slug: false, prefix: false };
    const syncKeys = () => {
      const { slug, prefix } = deriveProjectKeys($("#p-name").value.trim(), $("#p-workdir").value.trim());
      if (!dirty.slug) $("#p-slug").value = slug;
      if (!dirty.prefix) $("#p-prefix").value = prefix;
      const eff = ($("#p-prefix").value.trim() || prefix).toUpperCase();
      $("#p-key-preview").innerHTML = `<div class="callout-text">任务编号将自动生成，例如 <code>${esc(eff)}-1</code>、<code>${esc(eff)}-2</code></div>`;
    };
    ["#p-name", "#p-workdir"].forEach((sel) => {
      $(sel).addEventListener("input", syncKeys);
      $(sel).addEventListener("change", syncKeys);
    });
    $("#p-slug").addEventListener("input", () => { dirty.slug = true; });
    $("#p-prefix").addEventListener("input", () => { dirty.prefix = true; syncKeys(); });
    syncKeys();
    $("#m-cancel").addEventListener("click", hideModal);
    $("#p-pick").addEventListener("click", () => chooseFolder($("#p-workdir")));
    $("#m-submit").addEventListener("click", async () => {
      const workdir = $("#p-workdir").value.trim();
      if (!workdir) return toast("请填写本地项目文件夹", true);
      try {
        const d = await api("/api/boards", {
          method: "POST", body: JSON.stringify({
            slug: $("#p-slug").value.trim(), name: $("#p-name").value.trim(),
            prefix: $("#p-prefix").value.trim(), description: $("#p-desc").value.trim(),
            scope: $("#p-scope").value, scope_note: $("#p-scope-note").value.trim(),
            workdir, create_folder: $("#p-create-dir").checked,
          }),
        });
        hideModal(); state.slug = d.slug;
        try { localStorage.setItem("wb.slug", d.slug); } catch { /* ignore */ }
        toast(`项目 ${d.slug} 已创建，工作目录 ${d.workdir}`);
        await loadBoards(); await loadIssues();
      } catch (e) { toast(e.message, true); }
    });
  }

  // ---------- 工程级 Agent 与阶段配置页 ----------
  function renderAgentPage() {
    const d = state.agentData;
    if (!d) { $("#agent-page").innerHTML = `<div class="callout"><div class="callout-text">正在加载工程级 Agent 配置…</div></div>`; return; }
    const agents = d.agents || [];
    const sa = d.stage_agents || {};
    const st = d.stages || [];
    const stageOpts = (sel) => `<option value="">未指定</option>` + agents.filter((a) => a.enabled !== false)
      .map((a) => `<option value="${esc(a.id)}"${sel === a.id ? " selected" : ""}>${esc(a.display_name || a.id)} · ${esc(a.model ? (a.provider ? a.provider + "/" : "") + a.model : a.hermes_profile)}</option>`).join("");
    const curLabel = (id) => {
      const a = agents.find((x) => x.id === id);
      return a ? `${a.display_name || a.id} · ${a.provider ? a.provider + "/" : ""}${a.model || a.hermes_profile}` : "未指定";
    };
    const skills = d.skills || [];
    const bySource = skills.reduce((acc, s) => { acc[s.source] = (acc[s.source] || 0) + 1; return acc; }, {});
    const mcp = d.mcp || [];
    const localSkills = d.project_skills || [];
    const at = state.aiTeam || { enabled: true, docs_sandbox: "read-only", timeout: 1800,
                                 bind_stages: true, bound: true, workbuddy_model: "hy4.1flash", members: [] };

    $("#agent-page").innerHTML = `
      <div class="callout"><div class="callout-text">
        <b>Agent 池工程级共用，四环节分配按项目独立</b>：可用成员与模型方案是工程级的（<code>data/ai-team.json</code>），但「哪个环节由谁执行」保存在本机数据库的<b>项目级配置</b>里；<code>${esc(d.registry_path)}</code> 只作为<b>新项目默认分配</b>。<br/>
        看板列头的四个下拉、这里的「四环节成员分配」改的是<b>当前项目「${esc((state.boards.find((b) => b.slug === state.slug) || {}).name || state.slug)}」</b>这一份配置，选中的成员就是该环节真正执行的人；其他项目不受影响。
        ${d.scan?.refreshing ? `<div class="field-note" style="margin-top:6px">⏳ 本机 Agent / 技能清单正在后台刷新，不影响看板操作，完成时会有提示并自动更新。</div>` : ""}
        ${d.scan?.error ? `<div class="field-note" style="margin-top:6px;color:#b42318">⚠ 上次后台扫描异常：${esc(d.scan.error)}（可再点一次「扫描本机并同步 Profile」）</div>` : ""}
      </div></div>

      <div class="agent-section">
        <div class="agent-section-head"><h2>⚡ 本机执行通道（ai-team）</h2>
          <div><button class="btn btn-mini" id="at-check" type="button">检测本机运行时</button>
            <label class="radio-row" style="font-size:12px"><input id="at-enabled" type="checkbox"${at.enabled ? " checked" : ""}/> 启用</label></div></div>
        <div class="field-note" style="margin-bottom:10px">启用且绑定后，四个环节由工作台直连调用本机 ai-team 成员（Codex / Reasonix / OpenCode plan / WorkBuddy CLI）按成员模型方案执行；成员失败、额度耗尽、空输出、成员擅自切换模型或需授权时立即暂停，<b>不自动换模型、不代写</b>。关闭或解绑时回退为 Hermes 原生 profile 派发（此时不支持单卡切换模型）。<br/>
          当前：<b>${at.bound ? "✅ 四环节已绑定本机成员（直连执行，无需 Hermes 协调者模型）" : "⚠ 未绑定，回退走 Hermes 原生 profile"}</b></div>
        <div class="at-grid">
          ${(at.members || []).map((m) => `<div class="at-member${m.ok ? "" : " at-off"}">
            <span class="dot${m.ok ? "" : " off"}"></span>
            <div><b>${esc(m.label)}</b><div class="muted" style="font-size:11px">${esc(m.model)} · ${esc(m.ok ? (m.path || "已就绪") : (m.reason || "未检测到运行时"))}</div></div>
          </div>`).join("")}
        </div>
        <div class="at-config">
          <label>docs 沙箱<select id="at-sandbox" class="select">
            <option value="read-only"${at.docs_sandbox === "read-only" ? " selected" : ""}>read-only（默认，严格只读）</option>
            <option value="danger-full-access"${at.docs_sandbox === "danger-full-access" ? " selected" : ""}>danger-full-access（需确认，仍要求只读并零写入自证）</option>
          </select></label>
          <label>成员超时（秒）<input id="at-timeout" class="input" type="number" min="60" max="5400" value="${esc(at.timeout || 1800)}" /></label>
          <label class="radio-row" style="font-size:12px"><input id="at-bind" type="checkbox"${at.bind_stages ? " checked" : ""}/> 四环节绑定本机成员</label>
          <button class="btn btn-mini" id="at-save" type="button">保存通道设置（含成员模型方案）</button>
        </div>
        <div class="agent-section-head" id="at-model-plan" style="margin-top:14px"><h3>🎛 成员模型方案（工程级 Agent 池）</h3><span class="muted">主用模型 + 备用模型（逗号分隔）· 只写本机配置</span></div>
        <div class="field-note" style="margin-bottom:10px">额度用完或限流时，工具<b>不会自动换模型</b>：会停住并在卡片详情提示「🔄 切换模型重试」，由你从下面登记的备用模型里显式选一个，只影响当前这张卡的当前环节。<code>code</code>/<code>review</code> 的模型由 Hermes ai-team skill 的 <code>team.py</code> 常量锁定，工作台不代改该文件，因此不支持切换。</div>
        <div class="agent-assign-grid">
          ${(at.members || []).map((m) => `<div class="form-row"><label>${esc(m.label)}</label>
            <input id="rm-model-${esc(m.role)}" class="input" value="${esc(m.model || "")}" placeholder="主用模型" />
            <input id="rm-fb-${esc(m.role)}" class="input" value="${esc((m.fallbacks || []).join(", "))}" placeholder="备用模型，逗号分隔"${m.switchable ? "" : " disabled"} />
            <div class="field-note">${m.switchable ? "✅ 可切换：" + esc(m.model || "") + ((m.fallbacks || []).length ? " → " + esc(m.fallbacks.join(" / ")) : "（尚未登记备用模型）") : "🔒 " + esc(m.lock_reason || "模型由 skill 锁定")}</div></div>`).join("")}
        </div>
        ${at.checks ? `<details class="advanced-box" style="margin-top:10px"><summary>运行时检测详情</summary><div class="code-preview" style="max-height:220px;margin-top:8px">${esc(JSON.stringify(at.checks, null, 2))}</div></details>` : ""}
      </div>

      <div class="agent-section">
        <div class="agent-section-head"><h2>🎯 四环节成员分配（本项目）</h2><span class="muted">每个环节从工程级 Agent 池里选 1 个成员</span></div>
        <div class="field-note" style="margin-bottom:8px">选中的成员就是<b>该项目该环节的实际执行者</b>：任务单与 runner 的 <code>--role</code> / <code>--model</code> 都会跟着换成这个成员及其模型方案；改完<b>只对当前项目「${esc((state.boards.find((b) => b.slug === state.slug) || {}).name || state.slug)}」立即生效</b>。${d.stage_agents_scope === "inherited" ? " 当前项目尚未单独配置，下面显示的是继承来的工程默认。" : " 当前项目已有独立配置。"}${at.bound ? "" : " ⚠ 本机执行通道未绑定，当前回退为 Hermes Profile 派发。"}</div>
        <div class="agent-assign-grid">
          ${st.map((s) => `<div class="form-row"><label for="sa-${esc(s.id)}">${esc(s.name)}</label>
            <select id="sa-${esc(s.id)}" class="select" title="${esc(curLabel(sa[s.id] || ""))}">${stageOpts(sa[s.id] || "")}</select>
            <div class="field-note">${esc(s.hint)}</div></div>`).join("")}
        </div>
        <div class="agent-section-actions"><button class="btn btn-primary" id="ag-save-stages" type="button">保存到本项目</button>
          <button class="btn btn-mini" id="ag-reset-stages" type="button"${d.stage_agents_scope === "inherited" ? " disabled" : ""}>↩ 恢复工程默认</button>
          <span class="muted" style="align-self:center">↳ 与看板顶部列头实时同步，仅本项目生效</span></div>
      </div>

      <details class="advanced-box" style="margin-bottom:14px">
        <summary>高级：Hermes Profile 回退通道（扫描本机已安装 Agent / 导入配置）</summary>
        <div class="field-note" style="margin:10px 0">正常使用时只用上面这套成员体系；这里的东西只在上面「四环节绑定本机成员」关闭后，回退为 Hermes 原生 Profile 派发时才用得到。扫描、导入、新建 Agent 不影响当前的成员池。</div>
        <div class="discover-list" id="discover-list">${state.installed.length ? state.installed.map((it) => `
          <div class="discover-row">
            <div><strong>${esc(it.label)}</strong> <span class="tag ${it.imported ? "tag-green" : ""}">${it.imported ? "已接入" : "检测到"}</span>
              <div class="muted" style="font-size:11px">${esc(it.description)} · <code>${esc(it.path)}</code></div></div>
            <div class="discover-actions">
              ${!it.imported && it.command ? `<button class="btn btn-mini" data-preview-import="${esc(it.kind)}" type="button">预览导入</button>
                <button class="btn btn-mini" data-do-import="${esc(it.kind)}" type="button">导入到 Hermes</button>` : `<span class="muted" style="font-size:11px">${it.imported ? "已同步为 Hermes Profile" : "手动登记模型端点"}</span>`}
            </div>
          </div>`).join("") : `<button class="btn btn-subtle" id="ag-discover-inline" type="button">点击扫描本机已安装 Agent</button>`}</div>
        <div class="agent-section-actions" style="margin-top:10px">
          <button class="btn btn-subtle" id="ag-discover" type="button">扫描本机已安装 Agent / 同步 Profile</button>
          <button class="btn btn-mini" id="ag-template" type="button">给 AI 的配置模板</button>
          <button class="btn btn-mini" id="ag-import" type="button">导入配置 JSON</button>
          <a class="btn btn-mini" href="/api/agents/export" download>导出配置</a>
          <button class="btn btn-mini" id="ag-new" type="button">＋ 新建 Agent</button>
        </div>
      </details>

      <div class="agent-section">
        <div class="agent-section-head"><h2>🤖 工程级 Agent 池（${agents.length}）</h2>
          <span class="muted">所有项目共用 · 模型在「🎛 成员模型方案」里改</span></div>
        <div class="agent-cards">
          ${agents.map((a) => `
            <div class="agent-card${a.enabled === false ? " agent-disabled" : ""}">
              <div class="agent-card-top">
                <div class="agent-avatar">${esc((a.display_name || a.id).slice(0, 1).toUpperCase())}</div>
                <div><div class="agent-name">${esc(a.display_name || a.id)}</div>
                  <div class="agent-sub">${esc(a.id)} · ${a.source === "ai-team" ? "本机执行通道成员" : "Hermes Profile: " + esc(a.hermes_profile || a.id)}${a.hermes_exists === false ? " <span class='tag tag-red'>Profile 不存在</span>" : ""}</div></div>
                <button class="btn btn-mini ag-model" type="button">🎛 改模型方案</button>
              </div>
              <div class="agent-model">模型：<code>${esc(a.provider ? a.provider + "/" : "")}${esc(a.model || "Profile 默认")}</code>
                ${a.source ? `<span class="tag">${esc(a.source)}</span>` : ""}
                ${(a.fallbacks || []).length ? `<span class="muted" style="font-size:11px">备用：${esc(a.fallbacks.join(" / "))}</span>` : ""}
                ${a.switchable === false ? `<span class="tag tag-orange">🔒 模型由 skill 锁定</span>` : ""}</div>
              ${a.runtime ? `<div class="agent-runtime">
                <span class="tag tag-blue">${esc(a.runtime.kind === "desktop" ? "桌面端" : "本机 CLI")}</span>
                <b>${esc(a.runtime.tool || "")}</b>
                <div class="muted" style="font-size:11px">${esc(a.runtime.permissions || "")}</div>
                <code>${esc(a.runtime.command || "")}</code></div>` : ""}
              ${(() => { const c = a.credentials || { ready: true, present: [], missing: [] }; return `
              <div class="agent-cred${c.ready ? " ok" : " warn"}">
                <span>${c.ready ? "✅ 模型凭证已就绪" : "⚠️ 缺少凭证：" + esc((c.missing || []).join("、") || "未知")}</span>
                ${c.ready ? "" : `<button class="btn btn-mini ag-sync" data-agent="${esc(a.id)}" type="button">同步本机凭证</button>`}
              </div>`; })()}
              <div class="agent-role">${a.role ? esc(a.role) : `<span class="muted">未设置角色说明；将使用对应环节的默认职责</span>`}</div>
              <div class="agent-foot"><span>负责环节：${st.filter((s) => sa[s.id] === a.id).map((s) => esc(s.name)).join("、") || "未分配"}</span></div>
            </div>`).join("")}
        </div>
      </div>

      <div class="agent-section">
        <div class="agent-section-head"><h2>🧩 技能与 MCP</h2><span class="muted">通用能力自动可用，项目技能按需信任</span></div>
        <div class="cap-grid">
          <div class="cap-card">
            <div class="cap-title">通用技能 <span class="pill-count">${skills.length} 个</span></div>
            <div class="cap-desc">内置 ${bySource.builtin || 0} · 本地 ${bySource.local || 0} · 仓库 ${bySource.hub || 0} 等。Hermes 会在复杂任务后提醒 Agent 自动沉淀新技能，无需逐条分配。</div>
            <details class="advanced-box"><summary>查看已装技能</summary>
              <div class="cap-list">${skills.map((s) => `<span class="cap-tag" title="${esc(s.category)} / ${esc(s.source)} / ${esc(s.trust)}">${esc(s.name)}</span>`).join("")}</div></details>
          </div>
          <div class="cap-card">
            <div class="cap-title">项目级技能 <span class="pill-count">${localSkills.length} 个</span></div>
            <div class="cap-desc">放在项目文件夹 <code>.hermes/skills</code> 或 <code>.agents/skills</code> 下，仅对该项目生效，需信任一次目录。</div>
            ${localSkills.length ? `<div class="cap-list">${localSkills.map((s) => `<span class="cap-tag">📁 ${esc(s.name)}</span>`).join("")}</div>` : `<div class="muted" style="font-size:12px">当前项目文件夹内暂无项目技能</div>`}
            <div class="cap-actions">
              <button class="btn btn-mini" id="ag-trust" type="button">信任此项目技能</button>
              <button class="btn btn-mini" id="ag-open-dir" type="button">打开项目文件夹</button>
            </div>
            <div class="field-note">项目目录：${esc(d.workdir || "未绑定")}</div>
          </div>
          <div class="cap-card">
            <div class="cap-title">MCP 服务 <span class="pill-count">${mcp.length} 个</span></div>
            <div class="cap-desc">全局通用工具连接，配置一次，所有 Agent 都能按权限使用。</div>
            ${mcp.length ? `<div class="cap-list">${mcp.map((m) => `<div class="cap-mcp">${esc(m.raw)}</div>`).join("")}</div>` : `<div class="muted" style="font-size:12px">当前未配置 MCP 服务</div>`}
            <div class="cap-actions"><button class="btn btn-mini" id="ag-mcp" type="button">＋ 添加 MCP 服务</button></div>
          </div>
        </div>
      </div>

      <div class="agent-section">
        <div class="agent-section-head"><h2>🗂 模块（泳道）管理</h2><span class="muted">建卡分类与看板分组，不影响四环节流程</span></div>
        <div class="module-list">
          ${state.modules.map((m, i) => `<div class="module-row">
            <span class="module-name">${esc(m)}</span>
            <span class="muted" style="font-size:11px">${m === "未分类" ? "默认分组，不可删除" : ""}</span>
            <span class="module-actions">
              <button class="btn btn-mini mod-act" data-act="rename" data-name="${esc(m)}" type="button">改名</button>
              <button class="btn btn-mini mod-act" data-act="up" data-name="${esc(m)}" ${i === 0 ? "disabled" : ""} type="button">↑</button>
              <button class="btn btn-mini mod-act" data-act="down" data-name="${esc(m)}" ${i === state.modules.length - 1 ? "disabled" : ""} type="button">↓</button>
              ${m === "未分类" ? "" : `<button class="btn btn-mini mod-act" data-act="delete" data-name="${esc(m)}" type="button">删除</button>`}
            </span>
          </div>`).join("")}
        </div>
        <div class="module-add"><input id="mod-new" class="input" placeholder="新增模块名，如：战斗 / 好友 / 背包 / UI" /><button class="btn btn-mini" id="mod-add" type="button">＋ 添加模块</button></div>
      </div>`;

    $("#ag-save-stages").addEventListener("click", async () => {
      const payload = { stage_agents: {} };
      for (const s of st) payload.stage_agents[s.id] = $("#sa-" + s.id).value;
      try {
        await api("/api/stage-agents?board=" + encodeURIComponent(state.slug),
                  { method: "PATCH", body: JSON.stringify(payload) });
        toast("四环节分配已保存到当前项目，其他项目不受影响");
        await loadAgentConfig();
      } catch (e) { toast(e.message, true); }
    });
    $("#ag-reset-stages").addEventListener("click", async () => {
      try {
        await api("/api/stage-agents?board=" + encodeURIComponent(state.slug),
                  { method: "PATCH", body: JSON.stringify({ reset: true }) });
        toast("本项目已恢复为工程默认分配");
        await loadAgentConfig();
      } catch (e) { toast(e.message, true); }
    });
    const discover = async () => {
      const bDisc = $("#ag-discover") || $("#ag-discover-inline");
      if (bDisc) { bDisc.disabled = true; bDisc.textContent = "⏳ 扫描中…"; }
      toast("正在扫描本机已安装 Agent，Hermes Profile / 技能将在后台同步…");
      try {
        const r = await api("/api/agents/discover", { method: "POST", body: "{}" });
        state.installed = r.installed || [];
        await loadAgentConfig();
        const n = state.installed.filter((x) => !x.imported).length;
        toast(`扫描完成：检测到 ${n} 个可导入的本地 Agent` + (r.scan?.refreshing ? "，后台同步 Hermes Profile 中" : "，Hermes Profile 已同步"));
        if (r.scan?.refreshing) pollScanResult(true);
      } catch (e) {
        toast("扫描失败：" + e.message, true);
        if (bDisc) { bDisc.disabled = false; bDisc.textContent = "扫描本机已安装 Agent / 同步 Profile"; }
      }
    };
    $$("#ag-discover, #ag-discover-inline").forEach((b) => b.addEventListener("click", discover));
    $$("[data-preview-import]").forEach((b) => b.addEventListener("click", () => runImport(b.dataset.previewImport, true)));
    $$("[data-do-import]").forEach((b) => b.addEventListener("click", () => runImport(b.dataset.doImport, false)));
    $("#ag-new").addEventListener("click", () => showAgentEditor());
    $$(".ag-edit").forEach((b) => b.addEventListener("click", () => showAgentEditor(b.dataset.agent)));
    $$(".ag-model").forEach((b) => b.addEventListener("click", () => {
      const el = $("#at-model-plan");
      if (!el) return;
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      el.classList.add("flash-outline");
      setTimeout(() => el.classList.remove("flash-outline"), 1800);
    }));
    $$(".ag-sync").forEach((b) => b.addEventListener("click", async () => {
      try {
        const r = await api(`/api/agents/${encodeURIComponent(b.dataset.agent)}/sync-credentials`, { method: "POST", body: "{}" });
        toast(`已同步 ${r.synced.length} 项模型凭证到 ${b.dataset.agent}`);
        await loadAgentConfig();
      } catch (e) { toast(e.message, true); }
    }));
    $("#ag-template").addEventListener("click", showImportTemplate);
    $("#ag-import").addEventListener("click", showImportConfig);
    $("#ag-trust").addEventListener("click", async () => {
      try {
        await api(`/api/boards/${encodeURIComponent(state.slug)}/skills/trust`, { method: "POST", body: "{}" });
        toast("已信任此项目技能目录"); await loadAgentConfig();
      } catch (e) { toast(e.message, true); }
    });
    $("#ag-open-dir").addEventListener("click", () => {
      if (d.workdir) window.open("file:///" + d.workdir.replace(/\\/g, "/"), "_blank");
    });
    $("#ag-mcp").addEventListener("click", showMcpEditor);

    $("#at-check").addEventListener("click", async () => {
      toast("正在检测本机运行时…");
      const st = await loadAiTeamStatus(true);
      if (st) {
        const missing = st.members.filter(m => !m.ok).map(m => m.label.split(" · ")[0]);
        toast(st.ready ? "已检测到全部成员运行时" : "未检测到运行时 · " + missing.join("、"), !st.ready);
      }
    });
    const saveAt = async (extra = {}) => {
      const sandbox = $("#at-sandbox")?.value || "read-only";
      const payload = {
        enabled: $("#at-enabled")?.checked ?? true,
        bind_stages: $("#at-bind")?.checked ?? true,
        docs_sandbox: sandbox,
        timeout: Number($("#at-timeout")?.value || 1800),
        ...extra,
      };
      const roles = (state.aiTeam?.members || []).map((m) => m.role);
      if (roles.length) {
        payload.role_models = {};
        roles.forEach((role) => {
          const el = $(`#rm-model-${role}`);
          const fb = $(`#rm-fb-${role}`);
          payload.role_models[role] = {
            model: el?.value.trim() || "",
            fallbacks: fb && !fb.disabled ? fb.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean) : [],
          };
        });
      }
      if (sandbox === "danger-full-access" && !payload.confirm_sandbox) {
        showModal(`<h2>确认切换 docs 沙箱</h2>
          <p class="muted">danger-full-access 可解决本机 Windows 沙箱故障，但会给 Codex 更高权限。任务单仍严格声明只读：禁改文件、禁 Unity/svn 写、只跑只读命令，并要求跑前跑后做零写入自证。确认继续？</p>
          <div class="modal-actions"><button class="btn btn-subtle" id="m-cancel" type="button">取消</button><button class="btn btn-primary" id="m-confirm" type="button">确认启用</button></div>`);
        $("#m-cancel").addEventListener("click", hideModal);
        $("#m-confirm").addEventListener("click", async () => { hideModal(); await saveAt({ confirm_sandbox: true }); });
        return;
      }
      try {
        const r = await api("/api/ai-team/config", { method: "POST", body: JSON.stringify(payload) });
        state.aiTeam = r.status;
        // 启停绑定会切换工程级 Agent 池（成员 ↔ Hermes Profile），保存后立刻重新拉取
        await loadAgentConfig();
        renderAgentPage();
        toast("本机执行通道设置已保存");
      } catch (e) { toast(e.message, true); }
    };
    $("#at-save").addEventListener("click", () => saveAt());

    const modOp = async (payload, okMsg) => {
      try {
        const r = await api("/api/modules", { method: "POST", body: JSON.stringify(payload) });
        state.modules = r.modules;
        renderAgentPage(); renderBoard();
        if (state.detail) renderDrawer();
        toast(okMsg);
      } catch (e) { toast(e.message, true); }
    };
    $("#mod-add").addEventListener("click", () => {
      const v = $("#mod-new").value.trim();
      if (!v) return;
      modOp({ action: "add", name: v }, "已添加模块 " + v);
    });
    const showRename = (oldName) => {
      showModal(`<h2>重命名模块</h2>
        <div class="form-row"><label for="mod-rename-input">新名称</label><input id="mod-rename-input" class="input" value="${esc(oldName)}" /></div>
        <div class="modal-actions"><button class="btn btn-subtle" id="m-cancel" type="button">取消</button><button class="btn btn-primary" id="m-submit" type="button">保存</button></div>`);
      $("#m-cancel").addEventListener("click", hideModal);
      $("#m-submit").addEventListener("click", () => {
        const v = $("#mod-rename-input").value.trim();
        if (!v) return;
        hideModal();
        modOp({ action: "rename", name: oldName, new_name: v }, "已重命名为 " + v);
      });
    };
    $$(".mod-act").forEach((b) => b.addEventListener("click", () => {
      const act = b.dataset.act, name = b.dataset.name;
      if (act === "rename") return showRename(name);
      if (act === "delete") return modOp({ action: "delete", name }, "已删除模块 " + name);
      modOp({ action: "move", name, direction: act }, "模块顺序已更新");
    }));
  }

  async function runImport(kind, dryRun) {
    try {
      const r = await api("/api/agents/import-hermes", { method: "POST", body: JSON.stringify({ kind, dry_run: dryRun }) });
      showModal(`<h2>${dryRun ? "导入预览" : "导入结果"} · ${esc(kind)}</h2>
        <p class="muted">${r.ok ? "执行成功" : "Hermes 返回非零状态，请查看输出"}</p>
        <pre class="code-preview">${esc(r.output || "（无输出）")}</pre>
        <div class="modal-actions"><button class="btn btn-primary" id="m-close" type="button">关闭</button></div>`);
      $("#m-close").addEventListener("click", () => { hideModal(); if (!dryRun) loadAgentConfig(true).catch(() => {}); });
    } catch (e) { toast(e.message, true); }
  }

  async function showImportTemplate() {
    try {
      const r = await api("/api/agents/template");
      showModal(`<h2>给 AI 的 Agent 配置模板</h2>
        <p class="muted">把本机已装 Agent 按此结构整理成 JSON，用「导入配置 JSON」写入；hermes_profile 需是 Hermes 可执行的 Profile（可先用上面的「导入到 Hermes」生成）。</p>
        <pre class="code-preview">${esc(JSON.stringify(r.config, null, 2))}</pre>
        <div class="modal-actions"><button class="btn btn-primary" id="m-close" type="button">关闭</button></div>`);
      $("#m-close").addEventListener("click", hideModal);
    } catch (e) { toast(e.message, true); }
  }

  function showImportConfig() {
    showModal(`
      <h2>导入 Agent 配置 JSON</h2>
      <p class="muted">支持工程级 Agent 池与四环节 phase/impl/review/verify 分配。导入后所有项目立即生效。</p>
      <div class="form-row"><label for="ic-json">配置 JSON *</label>
        <textarea id="ic-json" style="min-height:260px;font-family:ui-monospace,Consolas,monospace;font-size:12px" placeholder='{"version":1,"stage_agents":{"plan":"planner",...},"agents":[...]}'></textarea></div>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">导入并保存</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", async () => {
      try {
        const r = await api("/api/agents/import", {
          method: "POST", body: JSON.stringify({ config: $("#ic-json").value.trim() }),
        });
        hideModal(); toast(`已导入 ${r.imported} 个 Agent`); await loadAgentConfig();
      } catch (e) { toast(e.message, true); }
    });
  }

  function showAgentEditor(name = "") {
    const a = (state.agentData?.agents || []).find((x) => x.id === name);
    showModal(`
      <h2>${a ? "编辑 Agent" : "新建 Agent"} ${a ? "· " + esc(a.id) : ""}</h2>
      <p class="muted" style="margin-top:-8px">模型、Profile 与职责说明均为工程级配置；角色说明会同步写入 Hermes Profile Description。</p>
      ${a ? "" : `<div class="form-row"><label for="ae-name">Agent 标识（小写英文）*</label>
        <input id="ae-name" class="input" placeholder="如 planner、dev、reviewer、qa" /></div>`}
      <div class="form-grid">
        <div class="form-row"><label for="ae-display">显示名称</label>
          <input id="ae-display" class="input" value="${esc(a?.display_name || "")}" placeholder="如：策划 Agent" /></div>
        <div class="form-row"><label for="ae-profile">Hermes Profile</label>
          <input id="ae-profile" class="input" value="${esc(a?.hermes_profile || "")}" placeholder="默认同 Agent 标识" /></div>
        <div class="form-row"><label for="ae-provider">模型 Provider</label>
          <input id="ae-provider" class="input" value="${esc(a?.provider || "")}" placeholder="如 anthropic / deepseek" /></div>
        <div class="form-row"><label for="ae-model">模型 ID</label>
          <input id="ae-model" class="input" value="${esc(a?.model || "")}" placeholder="如 claude-opus-4.6 / deepseek-flash" /></div>
      </div>
      <div class="form-row"><label for="ae-role">角色说明（职责、适用阶段、约束）</label>
        <textarea id="ae-role" placeholder="例如：负责需求拆解与验收标准编写，输出规则和测试用例，不写代码。">${esc(a?.role || "")}</textarea></div>
      ${a ? `<div class="form-row"><label class="radio-row"><input id="ae-enabled" type="checkbox"${a.enabled !== false ? " checked" : ""} /> 启用此 Agent</label></div>`
          : `<div class="field-note">新 Agent 会克隆默认 Agent 的模型与凭证，不复制消息平台机器人令牌；创建后可单独改模型。</div>`}
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">${a ? "保存" : "创建 Agent"}</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", async () => {
      try {
        if (a) {
          await api("/api/agents/" + encodeURIComponent(a.id), {
            method: "PATCH",
            body: JSON.stringify({
              display_name: $("#ae-display").value.trim(),
              hermes_profile: $("#ae-profile").value.trim(),
              provider: $("#ae-provider").value.trim(),
              model: $("#ae-model").value.trim(),
              role: $("#ae-role").value.trim(),
              enabled: $("#ae-enabled").checked,
            }),
          });
          toast("Agent 配置已更新");
        } else {
          const d = await api("/api/agents", {
            method: "POST", body: JSON.stringify({
              name: $("#ae-name").value.trim(),
              display_name: $("#ae-display").value.trim(),
              provider: $("#ae-provider").value.trim(),
              model: $("#ae-model").value.trim(),
              role: $("#ae-role").value.trim(),
            }),
          });
          toast(`Agent ${d.name} 已创建`);
        }
        hideModal(); await loadAgentConfig();
      } catch (e) { toast(e.message, true); }
    });
  }

  function showMcpEditor() {
    showModal(`
      <h2>添加 MCP 服务</h2>
      <p class="muted" style="margin-top:-8px">MCP 为全局通用工具连接；添加后所有 Agent 都可使用。</p>
      <div class="form-row"><label for="mc-name">服务名称 *</label><input id="mc-name" class="input" placeholder="如 filesystem、git" /></div>
      <div class="form-row"><label for="mc-url">HTTP / SSE 端点 URL</label><input id="mc-url" class="input" placeholder="http://127.0.0.1:3000/mcp" /></div>
      <div class="form-row"><label for="mc-cmd">或本地启动命令（与 URL 二选一）</label><input id="mc-cmd" class="input" placeholder="如 npx" /></div>
      <div class="modal-actions">
        <button class="btn btn-subtle" id="m-cancel" type="button">取消</button>
        <button class="btn btn-primary" id="m-submit" type="button">添加 MCP</button>
      </div>`);
    $("#m-cancel").addEventListener("click", hideModal);
    $("#m-submit").addEventListener("click", async () => {
      try {
        await api("/api/mcp", { method: "POST", body: JSON.stringify({
          name: $("#mc-name").value.trim(), url: $("#mc-url").value.trim(), command: $("#mc-cmd").value.trim(),
        }) });
        hideModal(); toast("MCP 服务已添加"); await loadAgentConfig();
      } catch (e) { toast(e.message, true); }
    });
  }

  // ---------- 事件绑定与启动 ----------
  function bind() {
    $("#btn-inbox").onclick=()=>state.slug?studio(null,"收件箱"):toast("请先选择项目",true);
    $("#btn-project-studio").onclick=()=>state.slug?studio(null):toast("请先选择项目",true);
    $("#btn-refresh").addEventListener("click", () => { loadHealth(); loadBoards(); loadIssues(); loadAgentConfig().catch(() => {}); loadModules().catch(() => {}); loadAiTeamStatus().catch(() => {}); toast("已刷新"); });
    $("#btn-dispatch").addEventListener("click", triggerDispatch);
    $("#btn-create").addEventListener("click", async () => { await loadAgentConfig(); showCreateIssue(); });
    $("#btn-new-project").addEventListener("click", showCreateProject);
    $("#btn-archived").addEventListener("click", showArchivedModal);
    $("#btn-agents").addEventListener("click", () => {
      state.tab = "agents";
      $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === "agents"));
      $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-agents"));
      loadAgentConfig();
    });
    $("#search-input").addEventListener("input", (e) => { state.search = e.target.value; renderBoard(); });
    $("#lane-select").addEventListener("change", (e) => { state.laneMode = e.target.value; renderBoard(); });
    $("#btn-toggle-lanes").addEventListener("click", () => {
      const lanes = [...new Set(state.issues.map((x) => x.module || "未分类"))];
      if (state.collapsed.size >= lanes.length) state.collapsed.clear();
      else lanes.forEach((l) => state.collapsed.add(l));
      $("#btn-toggle-lanes").textContent = state.collapsed.size ? "全部展开" : "全部折叠";
      renderBoard();
    });
    $$(".tab").forEach((el) => el.addEventListener("click", () => {
      state.tab = el.dataset.tab;
      $$(".tab").forEach((t) => t.classList.toggle("active", t === el));
      $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${state.tab}`));
      if (state.tab === "overview") renderOverview();
      if (state.tab === "agents") loadAgentConfig();
      if (state.tab === "flow") loadFlowSettings();
      if (state.tab === "verify") renderVerify();
    }));
    $("#drawer-backdrop").addEventListener("click", closeDrawer);
    $("#modal-backdrop").addEventListener("click", (e) => {
      if (e.target.id === "modal-backdrop" && !$("#modal-backdrop").classList.contains("busy")) hideModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !document.querySelector("dialog[open]") && !$("#modal-backdrop").classList.contains("busy")) { hideModal(); closeDrawer(); }
    });
  }

  async function boot() {
    bind();
    try {
      await loadHealth();
      await loadBoards();
      // Agent 配置（本机扫描结果）不阻塞看板首屏，就绪后自动补渲染
      loadModules().catch(() => {});
      loadAgentConfig().catch(() => {});
      loadAiTeamStatus().catch(() => {});
      await loadIssues();
      const h = (location.hash || "").replace("#", "");
      if (["agents", "flow", "overview", "verify"].includes(h)) {
        const tab = $(`.tab[data-tab="${h}"]`);
        if (tab) tab.click();
      }
    } catch (e) { toast("初始化失败: " + e.message, true); }
    state.pollTimer = setInterval(() => {
      loadHealth().catch(() => {});
      loadIssues(true).catch(() => {});
    }, 5000);
  }
  boot();
})();
