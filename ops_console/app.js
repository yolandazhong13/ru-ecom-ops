const state = { token: "", overview: null, tasks: [], modules: [], schedules: [], orders: [], orderSummary: null, pendingConfirm: null };
const labels = {
  pending_review: "待审核", approved: "已审核", pending_execution: "待执行",
  publishing: "执行中", verified: "已核验", rejected: "已拒绝", failed: "失败",
  working: "运行中", partial: "部分可用", planned: "待建设", overdue: "已超时"
};
const titles = {
  overview: ["经营总览", "证据、任务和执行状态"],
  reviews: ["审核队列", "先审核内容，再确认执行"],
  orders: ["订单对账", "订单追踪、平台核对与异常标记"],
  modules: ["流程模块", "现有能力与证据完整度"],
  workflows: ["工作流管理", "启用/禁用流程模块与配置参数"],
  schedule: ["运行计划", "后台调度与人工闸门"]
};
const esc = (value) => String(value ?? "").replace(/[&<>'"]/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[char]));
const badge = value => `<span class="badge ${esc(value)}">${esc(labels[value] || value)}</span>`;
const shortTime = value => value ? new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false}).format(new Date(value)) : "-";

async function api(path, options = {}) {
  const headers = {"Content-Type":"application/json", ...(options.headers || {})};
  if (state.token) headers["X-Ops-Token"] = state.token;
  const response = await fetch(path, {...options, headers});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function toast(message) {
  const el = document.querySelector("#toast");
  el.textContent = message; el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2600);
}

function renderKpis() {
  const o = state.overview, t = o.tasks, m = o.modules, ord = o.orders || {};
  const ordLabel = ord.available ? `${ord.matched || 0} 已对账 / ${ord.missing || 0} 差异` : "数据库未连接";
  const cards = [
    ["待审核", t.pending_review, `扫描：${o.runtime?.buyer_watch?.status || "unknown"} · ${t.overdue} 条超时`, t.overdue ? "alert" : ""],
    ["待执行", t.approved + t.pending_execution, "必须二次确认", ""],
    ["已核验", t.verified, "写后回读完成", ""],
    ["运行模块", m.working, `${m.partial} 部分可用 / ${m.planned} 待建设`, ""],
    ["订单总数", ord.available ? ord.total : "-", ordLabel, ord.missing > 0 ? "alert" : ""],
  ];
  document.querySelector("#kpis").innerHTML = cards.map(c => `<div class="kpi ${c[3]}"><div class="kpi-label">${c[0]}</div><div class="kpi-value">${c[1]}</div><div class="kpi-meta">${c[2]}</div></div>`).join("");
}

function actionTasks() { return state.tasks.filter(t => ["pending_review","approved","pending_execution","failed"].includes(t.state)); }
function renderActionTable() {
  const tasks = actionTasks();
  document.querySelector("#action-count").textContent = `${tasks.length} 项`;
  document.querySelector("#action-table").innerHTML = tasks.length ? `<table><thead><tr><th>优先级</th><th>任务</th><th>对象</th><th>状态</th><th>SLA</th><th>发现</th><th>操作</th></tr></thead><tbody>${tasks.map(t => `<tr><td>${esc(t.priority)}</td><td>${esc(t.kind)}</td><td>${esc(t.product?.name || t.source_id)}</td><td>${badge(t.state)}</td><td>${t.sla_state === "overdue" ? badge("overdue") : "正常"}</td><td>${shortTime(t.discovered_at)}</td><td class="action-cell">${taskActions(t)}</td></tr>`).join("")}</tbody></table>` : `<div class="empty">当前没有待处理任务</div>`;
}

function renderModuleHealth() {
  const modules = state.modules.slice(0, 7);
  document.querySelector("#module-summary").textContent = `${state.modules.length} 个模块`;
  document.querySelector("#module-health").innerHTML = modules.map(m => `<div class="health-row"><span>${esc(m.id)}</span>${badge(m.status)}<span class="muted">${m.evidence_present}/${m.evidence_total} 证据</span><button class="button small" data-action="configure-module" data-id="${esc(m.id)}" title="配置">⚙</button></div>`).join("");
  const guards = ["平台发布", "价格与促销", "广告预算", "库存上架", "采购与供应商外联"];
  document.querySelector("#guards").innerHTML = guards.map(g => `<div class="guard">${g}：人工审核</div>`).join("");
}

function renderModuleManagement() {
  document.querySelector("#workflow-table").innerHTML = state.modules.length ? `<table><thead><tr><th>模块</th><th>状态</th><th>证据</th><th>启用状态</th><th>操作</th></tr></thead><tbody>${state.modules.map(m => `<tr><td class="mono">${esc(m.id)}</td><td>${badge(m.status)}</td><td>${m.evidence_present}/${m.evidence_total}</td><td><span class="status-toggle ${m.enabled ? "enabled" : "disabled"}">${m.enabled ? "已启用" : "已禁用"}</span></td><td class="action-cell"><button class="button small" data-action="toggle-module" data-id="${esc(m.id)}">${m.enabled ? "禁用" : "启用"}</button><button class="button small secondary" data-action="configure-module" data-id="${esc(m.id)}">配置</button></td></tr>`).join("")}</tbody></table>` : `<div class="empty">当前没有流程模块</div>`;
}

function taskActions(t) {
  if (t.state === "pending_review") return `<button class="button small success" data-action="approve" data-id="${esc(t.task_id)}">审核通过</button><button class="button small secondary" data-action="reject" data-id="${esc(t.task_id)}">拒绝</button>`;
  if (t.state === "approved") return `<button class="button small danger" data-action="confirm" data-id="${esc(t.task_id)}">确认推送</button><button class="button small secondary" data-action="reject" data-id="${esc(t.task_id)}">拒绝</button>`;
  if (t.state === "pending_execution") return `<span class="muted">等待受控执行器</span>`;
  return "";
}

function renderReviews() {
  const tasks = state.tasks.filter(t => t.kind?.startsWith("buyer_") && t.state !== "rejected");
  document.querySelector("#review-count").textContent = `${tasks.length} 条`;
  document.querySelector("#review-list").innerHTML = tasks.length ? tasks.map(t => `<article class="review-item priority-${esc(t.priority)}"><div class="review-head"><div><div class="review-title">${esc(t.product?.name || t.source_id)}</div><div class="review-meta"><span class="badge">${esc(t.priority)}</span>${t.rating ? `<span class="badge">${t.rating} 星</span>` : ""}${badge(t.state)}${t.sla_state === "overdue" ? badge("overdue") : ""}</div></div><div class="mono">${esc(t.task_id)}</div></div><div class="review-body"><div class="copy-block"><div class="copy-label">买家原文</div><div class="copy-text">${esc(t.buyer_text || "无文字")}</div><div class="copy-label" style="margin-top:10px">俄文拟回复</div><div class="copy-text">${esc(t.draft?.ru || "")}</div></div><div class="copy-block"><div class="copy-label">中文对照 · 禁止推送</div><div class="copy-text">${esc(t.draft?.zh_review_only || "")}</div><div class="copy-label" style="margin-top:10px">证据</div><div class="copy-text mono">source: ${esc(t.source_id)}\nhash: ${esc(t.content_hash)}\ndue: ${esc(shortTime(t.due_at))}</div></div></div><div class="review-actions">${taskActions(t)}</div></article>`).join("") : `<div class="empty">当前没有买家沟通任务</div>`;
}

function renderModules() {
  document.querySelector("#module-table").innerHTML = `<table><thead><tr><th>模块</th><th>状态</th><th>证据</th><th>范围 / 下一步</th></tr></thead><tbody>${state.modules.map(m => `<tr><td class="mono">${esc(m.id)}</td><td>${badge(m.status)}</td><td>${m.evidence_present}/${m.evidence_total}</td><td>${esc(m.scope || m.next || "-")}</td></tr>`).join("")}</tbody></table>`;
}

function renderSchedule() {
  document.querySelector("#schedule-table").innerHTML = state.schedules.length ? `<table><thead><tr><th>任务</th><th>频率</th><th>运行内容</th><th>闸门</th><th>状态</th><th>操作</th></tr></thead><tbody>${state.schedules.map(s => `<tr><td>${esc(s.name)}</td><td>${esc(s.cadence)}</td><td>${esc(s.mode)}</td><td>${esc(s.guard)}</td><td><span class="status-toggle ${s.active ? "enabled" : "disabled"}">${s.active ? "活动" : "暂停"}</span></td><td class="action-cell"><button class="button small" data-action="run-schedule" data-id="${esc(s.id)}" title="立即运行">▶</button><button class="button small secondary" data-action="edit-schedule" data-id="${esc(s.id)}">编辑</button></td></tr>`).join("")}</tbody></table>` : `<div class="empty">当前没有排期任务</div>`;
}

function renderOrders() {
  const s = state.orderSummary;
  const kpiEl = document.querySelector("#orders-kpis");
  if (!s || !s.available) {
    kpiEl.innerHTML = `<div class="kpi"><div class="kpi-label">订单数据库</div><div class="kpi-value" style="font-size:1.2rem">未连接</div><div class="kpi-meta">数据库尚未建立，运行订单追踪脚本后自动加载</div></div>`;
  } else {
    kpiEl.innerHTML = [
      ["总订单", s.total, "全部平台累计", ""],
      ["已对账", s.matched, "平台数据匹配", ""],
      ["差异/缺失", s.missing, "需人工核查", s.missing > 0 ? "alert" : ""],
      ["审计事件", s.audit_events, "状态变更记录", ""],
    ].map(c => `<div class="kpi ${c[3]}"><div class="kpi-label">${c[0]}</div><div class="kpi-value">${c[1]}</div><div class="kpi-meta">${c[2]}</div></div>`).join("");
  }

  const tableEl = document.querySelector("#orders-table");
  if (!state.orders.length) {
    tableEl.innerHTML = `<div class="empty">暂无订单数据。运行 order_tracker.py 后刷新。</div>`;
    return;
  }
  const statusLabel = { matched: "已匹配", flagged: "差异", pending: "待对账", unmatched: "未匹配" };
  tableEl.innerHTML = `<table><thead><tr><th>订单号</th><th>平台</th><th>店铺</th><th>状态</th><th>金额</th><th>对账</th><th>更新时间</th></tr></thead><tbody>${
    state.orders.map(o => `<tr>
      <td class="mono" style="font-size:0.8em">${esc(o.order_id)}</td>
      <td>${esc(o.platform || "-")}</td>
      <td>${esc(o.shop_id || "-")}</td>
      <td>${badge(o.state_machine_state || "unknown")}</td>
      <td>${esc(o.total_amount != null ? o.total_amount + " " + (o.currency || "") : "-")}</td>
      <td>${badge(o.reconciliation_status || "pending")} ${o.missing_flag ? "⚠️" : ""}</td>
      <td>${shortTime(o.updated_at)}</td>
    </tr>`).join("")
  }</tbody></table>`;
}

function renderAll() { renderKpis(); renderActionTable(); renderModuleHealth(); renderReviews(); renderModules(); renderModuleManagement(); renderSchedule(); renderOrders(); }

async function refresh() {
  const platform = document.querySelector("#orders-platform-filter")?.value || "";
  const status = document.querySelector("#orders-status-filter")?.value || "";
  const ordersUrl = "/api/orders?" + new URLSearchParams({...(platform && {platform}), ...(status && {reconciliation_status: status}), limit: 200});
  const [o, t, m, s, orders, orderSummary] = await Promise.all([
    api("/api/overview"), api("/api/tasks"), api("/api/modules"), api("/api/schedules"),
    api(ordersUrl), api("/api/orders/summary"),
  ]);
  state.overview = o; state.tasks = t.tasks; state.modules = m.modules; state.schedules = s.schedules;
  state.orders = orders.orders || []; state.orderSummary = orderSummary;
  renderAll();
}

async function taskAction(action, id) {
  const task = state.tasks.find(t => t.task_id === id); if (!task) return;
  if (action === "confirm") {
    state.pendingConfirm = task;
    document.querySelector("#confirm-input").value = "";
    document.querySelector("#confirm-dialog").showModal(); return;
  }
  try {
    await api(`/api/tasks/${encodeURIComponent(id)}/${action}`, {method:"POST", body:JSON.stringify({actor:"zhongsiyuan", expected_hash:task.content_hash})});
    toast(action === "approve" ? "已记录审核通过" : "已拒绝任务"); await refresh();
  } catch (error) { toast(error.message); }
}

async function moduleAction(action, id) {
  try {
    if (action === "toggle-module") {
      const module = state.modules.find(m => m.id === id);
      if (!module) return;
      await api(`/api/modules/${encodeURIComponent(id)}/toggle`, {
        method:"POST",
        body:JSON.stringify({enabled: !module.enabled, actor:"zhongsiyuan"})
      });
      toast(module.enabled ? "已禁用模块" : "已启用模块");
      await refresh();
    } else if (action === "configure-module") {
      state.configModule = id;
      document.querySelector("#config-module-name").textContent = id;
      document.querySelector("#module-config-dialog").showModal();
    }
  } catch (error) { toast(error.message); }
}

async function scheduleAction(action, id) {
  try {
    if (action === "run-schedule") {
      await api(`/api/schedules/${encodeURIComponent(id)}/run`, {
        method:"POST",
        body:JSON.stringify({actor:"zhongsiyuan"})
      });
      toast("已触发任务，运行中...");
      await refresh();
    } else if (action === "edit-schedule") {
      const schedule = state.schedules.find(s => s.id === id);
      if (!schedule) return;
      state.editSchedule = schedule;
      document.querySelector("#schedule-name-input").value = schedule.name;
      document.querySelector("#schedule-cadence-input").value = schedule.cadence;
      document.querySelector("#schedule-mode-input").value = schedule.mode;
      document.querySelector("#schedule-guard-input").value = schedule.guard;
      document.querySelector("#schedule-dialog").showModal();
    }
  } catch (error) { toast(error.message); }
}

document.querySelectorAll(".nav-item").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll(".nav-item,.view").forEach(el => el.classList.remove("active"));
  button.classList.add("active"); const view = button.dataset.view; document.querySelector(`#${view}-view`).classList.add("active");
  document.querySelector("#page-title").textContent = titles[view][0]; document.querySelector("#page-subtitle").textContent = titles[view][1];
  if (view === "orders") refresh();
}));
document.body.addEventListener("click", event => {
  const b = event.target.closest("[data-action]");
  if (!b) return;
  const action = b.dataset.action;
  const id = b.dataset.id;
  if (["approve", "reject", "confirm"].includes(action)) taskAction(action, id);
  else if (["toggle-module", "configure-module"].includes(action)) moduleAction(action, id);
  else if (["run-schedule", "edit-schedule"].includes(action)) scheduleAction(action, id);
});
document.querySelector("#refresh").addEventListener("click", () => refresh().then(() => toast("已刷新")));
document.querySelector("#orders-platform-filter")?.addEventListener("change", () => refresh());
document.querySelector("#orders-status-filter")?.addEventListener("change", () => refresh());
document.querySelector("#confirm-dialog").addEventListener("close", async event => {
  if (event.target.returnValue !== "confirm" || !state.pendingConfirm) return;
  const phrase = document.querySelector("#confirm-input").value;
  if (phrase !== "确认推送") { toast("确认文字不匹配"); return; }
  const task = state.pendingConfirm; state.pendingConfirm = null;
  try {
    toast("正在调用店铺 API 并回读核验");
    await api(`/api/tasks/${encodeURIComponent(task.task_id)}/confirm`, {method:"POST", body:JSON.stringify({actor:"zhongsiyuan", expected_hash:task.content_hash, confirmation:phrase})});
    toast("推送成功，回读核验通过"); await refresh();
  } catch (error) { toast(error.message); await refresh(); }
});
document.querySelector("#module-config-dialog").addEventListener("close", async event => {
  if (event.target.returnValue !== "save") return;
  const moduleId = state.configModule;
  const params = document.querySelector("#config-params-input").value;
  try {
    await api(`/api/modules/${encodeURIComponent(moduleId)}/configure`, {
      method:"POST",
      body:JSON.stringify({params: JSON.parse(params || "{}"), actor:"zhongsiyuan"})
    });
    toast("模块配置已保存");
    state.configModule = null;
    await refresh();
  } catch (error) { toast(error.message); }
});
document.querySelector("#schedule-dialog").addEventListener("close", async event => {
  if (event.target.returnValue !== "save") return;
  const scheduleId = state.editSchedule?.id;
  if (!scheduleId) return;
  const name = document.querySelector("#schedule-name-input").value;
  const cadence = document.querySelector("#schedule-cadence-input").value;
  const mode = document.querySelector("#schedule-mode-input").value;
  const guard = document.querySelector("#schedule-guard-input").value;
  try {
    await api(`/api/schedules/${encodeURIComponent(scheduleId)}/update`, {
      method:"POST",
      body:JSON.stringify({name, cadence, mode, guard, actor:"zhongsiyuan"})
    });
    toast("排期任务已更新");
    state.editSchedule = null;
    await refresh();
  } catch (error) { toast(error.message); }
});

setInterval(() => { document.querySelector("#clock").textContent = new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai", year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false}).format(new Date()); }, 1000);
(async () => { const boot = await api("/api/bootstrap"); state.token = boot.token; state.overview = boot.overview; await refresh(); })().catch(error => toast(error.message));
