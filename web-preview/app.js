import { createPreview } from "./preview.js";

const preview = createPreview(document.getElementById("view"));
const logEl = document.getElementById("log");
const form = document.getElementById("chat-form");
const textEl = document.getElementById("prompt");
const seedEl = document.getElementById("seed");
const voxelResEl = document.getElementById("voxel-res");
const voxelSymEl = document.getElementById("voxel-sym");
const voxelDenoiseEl = document.getElementById("voxel-denoise");
const openLocalBtn = document.getElementById("btn-open-local");
const localGlbInput = document.getElementById("local-glb-input");
const exportBar = document.getElementById("export-bar");
const dlQb = document.getElementById("dl-qb");
const dlVox = document.getElementById("dl-vox");
const dlGlb = document.getElementById("dl-glb");
const dlZip = document.getElementById("dl-zip");
const histBtn = document.getElementById("btn-history");
const histModal = document.getElementById("history-modal");
const histList = document.getElementById("hist-list");
const histRefreshBtn = document.getElementById("hist-refresh");
const histCloseBtn = document.getElementById("hist-close");
const forgeBtn = document.getElementById("btn-forge");
const gateBtn = document.getElementById("btn-gate-c");
const attachInput = document.getElementById("attach");
const ghost = document.getElementById("ghost");
const jobPill = document.getElementById("job-pill");
const routePill = document.getElementById("route-pill");
const fsmPill = document.getElementById("fsm-pill");
const statPill = document.getElementById("stat-pill");
const gateB = document.getElementById("gate-b");
const gateBTitle = document.getElementById("gate-b-title");
const gateBRetryBtn = document.getElementById("btn-s2-retry");
const gateBGrid = document.getElementById("gate-b-grid");
const s3Panel = document.getElementById("s3-panel");
const s3Title = document.getElementById("s3-title");
const s3Status = document.getElementById("s3-status");
const s3Views = document.getElementById("s3-views");
const s3RetryBtn = document.getElementById("btn-s3-retry");
const s3ConfirmBtn = document.getElementById("btn-s3-confirm");
const stageTabsEl = document.getElementById("stage-tabs");
const tabS2 = document.getElementById("tab-s2");
const tabS3 = document.getElementById("tab-s3");
const tabS4 = document.getElementById("tab-s4");
const cfgBtn = document.getElementById("btn-config");
const cfgDot = document.getElementById("cfg-dot");
const cfgModal = document.getElementById("cfg-modal");
const cfgMode = document.getElementById("cfg-mode");
const cfgProfile = document.getElementById("cfg-profile");
const cfgFields = document.getElementById("cfg-fields");
const cfgChecks = document.getElementById("cfg-checks");
const cfgSaveBtn = document.getElementById("cfg-save");
const cfgTestBtn = document.getElementById("cfg-test");
const cfgMockBtn = document.getElementById("cfg-mock");
const cfgCloseBtn = document.getElementById("cfg-close");

const KEY_LABELS = {
  DASHSCOPE_API_KEY: "阿里云百炼 API Key（规划 + 看图 + 万相画师）",
  TENCENT_TOKENHUB_API_KEY: "腾讯云 TokenHub API Key（混元 3D 图生三维）",
  OPENAI_API_KEY: "OpenAI API Key（规划 + 看图）",
  RECRAFT_API_TOKEN: "Recraft API Token（画师）",
  FAL_KEY: "fal.ai API Key（图生三维 + 抠图）",
  BRAVE_API_KEY: "Brave Search API Key（可选，外观取材）",
};

const HOST_LABELS = {
  LOCAL_PAINTER_URL: "本地/局域网 LoRA 画师地址（默认 http://127.0.0.1:8788，4080 主机填 http://<局域网IP>:8788）",
  DASHSCOPE_API_HOST: "百炼专用域名（可选，如 https://<WorkspaceId>.cn-beijing.maas.aliyuncs.com）",
  TENCENT_TOKENHUB_BASE_URL: "腾讯云 TokenHub 地址（可选，默认 https://tokenhub.tencentmaas.com）",
  OPENAI_BASE_URL: "OpenAI 兼容网关地址（可选）",
};

let lastConfig = null;

const PLACEHOLDER_INGEST = "想做什么？Ctrl+Enter 或点发送先收件。过门 D 之后再说改什么。";
const PLACEHOLDER_REVISE = "改稿：叶子再长 / 侧面不对 / 不是这个东西";

const views = {
  front: { file: null, dataUrl: null },
  side: { file: null, dataUrl: null },
  top: { file: null, dataUrl: null },
};

const extras = [];
let currentId = null;
let canConfirmC = false;
let canForge = false;
let lastCandidates = [];
let fsmState = null;

function now() {
  return new Date().toLocaleTimeString("zh-CN", { hour12: false });
}

function pushMsg(text, kind = "sys") {
  const el = document.createElement("article");
  el.className = `msg ${kind}`;
  el.innerHTML = `<time>${now()}</time><div></div>`;
  el.querySelector("div").textContent = text;
  logEl.appendChild(el);
  logEl.scrollTop = logEl.scrollHeight;
}

function setBusy(kind) {
  if (!kind) {
    document.body.classList.remove("busy");
    document.body.removeAttribute("data-busy");
    return;
  }
  document.body.classList.add("busy");
  document.body.setAttribute("data-busy", kind);
}

function readFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

async function setView(name, file, dataUrl) {
  views[name].file = file || null;
  views[name].dataUrl = dataUrl;
  const slot = document.querySelector(`[data-view="${name}"]`);
  const img = slot.querySelector("img");
  img.src = dataUrl;
  img.hidden = false;
  slot.classList.add("filled");
}

function applyHud(data) {
  currentId = data.id || currentId;
  canConfirmC = Boolean(data.can_confirm_c);
  canForge = Boolean(data.can_forge);
  if (currentId) jobPill.innerHTML = `工单 <b>${currentId}</b>`;
  if (data.route) routePill.innerHTML = `路线 <b>${data.route}</b>`;
  if (data.fsm) {
    fsmState = data.fsm.state || fsmState;
    const miss = (data.fsm.missing || []).join("、");
    fsmPill.classList.toggle("warn", Boolean(miss) || fsmState === "blocked" || fsmState === "rejected");
    fsmPill.innerHTML = miss ? `状态 <b>${fsmState}</b> · 缺 ${miss}` : `状态 <b>${fsmState}</b>`;
    textEl.placeholder = fsmState === "gate_d" || fsmState === "done" ? PLACEHOLDER_REVISE : PLACEHOLDER_INGEST;
  }
  gateBtn.hidden = !canConfirmC;
  forgeBtn.disabled = !canForge;
  if (data.pick_id) {
    statPill.innerHTML = `外观 <b>已锁</b>`;
  }
  if (data.ready_for_image_p1) {
    statPill.innerHTML = `三视 <b>可确认</b>`;
  }
  if (data.status === "thickness_unknown") {
    statPill.innerHTML = `侧顶 <b>厚度未定</b>`;
  }
  if (data.gate_d) {
    const iou = data.gate_d.iou;
    const iouText = typeof iou === "number" ? iou.toFixed(2) : "—";
    statPill.innerHTML = data.gate_d.pass
      ? `过门D <b>过</b> · IoU ${iouText}`
      : `过门D <b>没过</b>`;
  }
  const bundle = data.bundle;
  if (bundle?.artifacts) {
    for (const art of bundle.artifacts) {
      const slot = art.source?.slot;
      if (slot && views[slot] && art.uri) {
        setView(slot, views[slot].file, `/jobs/${art.uri}`);
      }
    }
  }
  if (data.views) {
    for (const name of Object.keys(views)) {
      if (data.views[name]) setView(name, views[name].file, data.views[name]);
    }
  }
}

function bindSlots() {
  for (const name of Object.keys(views)) {
    const slot = document.querySelector(`[data-view="${name}"]`);
    const input = slot.querySelector("input");
    input.addEventListener("change", async () => {
      const file = input.files?.[0];
      if (!file) return;
      const url = await readFile(file);
      await setView(name, file, url);
      canForge = false;
      forgeBtn.disabled = true;
      pushMsg(`已放入${slot.querySelector("header").textContent}草稿。点发送收件。`, "user");
    });
    slot.addEventListener("dragover", (e) => e.preventDefault());
    slot.addEventListener("drop", async (e) => {
      e.preventDefault();
      const file = e.dataTransfer?.files?.[0];
      if (!file) return;
      const url = await readFile(file);
      await setView(name, file, url);
      canForge = false;
      forgeBtn.disabled = true;
    });
  }
}

async function loadExampleBox() {
  const names = ["front", "side", "top"];
  for (const name of names) {
    const res = await fetch(`/examples/box/${name}.png`);
    if (!res.ok) throw new Error("示例三视图未找到");
    const blob = await res.blob();
    const file = new File([blob], `${name}.png`, { type: "image/png" });
    const url = await readFile(file);
    await setView(name, file, url);
  }
  textEl.value = "试炼：红盒子（正交三视）";
  pushMsg("工头把试炼红盒子的三视图摆上了铁架。发送收件后，还要确认三视才能开炉。", "ok");
  await sendIngest();
}

function shouldRevise() {
  return Boolean(currentId && (fsmState === "gate_d" || fsmState === "done") && extras.length === 0);
}

async function sendComposer() {
  if (shouldRevise()) {
    await sendTurn();
    return;
  }
  await sendIngest();
}

async function sendTurn() {
  const prompt = textEl.value.trim();
  if (!prompt) {
    pushMsg("改稿要说一句改什么。", "err");
    return;
  }
  if (!currentId) {
    pushMsg("还没有工单。", "err");
    return;
  }
  setBusy("ingest");
  pushMsg(prompt, "user");
  try {
    const res = await fetch("/api/turn", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: currentId, prompt, seed: Number(seedEl.value) || 42 }),
    });
    const data = await res.json();
    applyHud(data);
    const kind = data.ok ? "ok" : "err";
    pushMsg(data.message || data.error || "改稿结束。", kind);
    if (data.candidates) renderGateB(data.candidates, data.pick_id || null);
    if (data.ok && data.glb) {
      ghost.classList.add("hide");
      await preview.loadUrl(data.glb);
      if (data.filled && data.size) {
        statPill.innerHTML = `体素 <b>${data.filled}</b> · ${data.size.join("×")}`;
      }
    }
    if (data.revision?.target === "s3_retry" && data.views) {
      ghost.classList.remove("hide");
    }
  } catch (err) {
    pushMsg(String(err.message || err), "err");
  } finally {
    setBusy(null);
  }
}

async function sendIngest() {
  const prompt = textEl.value.trim();
  const hasSlots = Boolean(views.front.file || views.side.file || views.top.file);
  if (!prompt && !hasSlots && extras.length === 0) {
    pushMsg("先说一句要做什么，或把图丢上来。", "err");
    return;
  }
  const body = new FormData();
  body.append("prompt", prompt);
  body.append("seed", String(Number(seedEl.value) || 42));
  for (const name of Object.keys(views)) {
    if (views[name].file) body.append(name, views[name].file, views[name].file.name || `${name}.png`);
  }
  for (const file of extras) {
    body.append("attach", file, file.name || "upload.bin");
  }
  setBusy("ingest");
  pushMsg(prompt || "把图送去收件。", "user");
  try {
    const res = await fetch("/api/ingest", { method: "POST", body });
    const data = await res.json();
    applyHud(data);
    const kind = data.ok ? (data.status === "needs_user" ? "ask" : "ok") : "err";
    pushMsg(data.message || data.error || "收件了。", kind);
    if (data.gate_a && data.status === "needs_user") {
      pushMsg(data.gate_a, "ask");
    }
    extras.length = 0;
    const needS2 =
      data.ok &&
      data.status !== "needs_user" &&
      (data.route === "research_then_concept" || data.route === "concept_then_p1");
    if (needS2) {
      await runS2();
    } else if (data.ok && data.route === "p1_ortho") {
      renderGateB([], null);
      await runS3();
    } else {
      renderGateB([], null);
    }
  } catch (err) {
    pushMsg(String(err.message || err), "err");
  } finally {
    setBusy(null);
  }
}

function formatCandMetrics(metrics) {
  if (!metrics || typeof metrics !== "object") return "";
  const parts = [];
  if (typeof metrics.fg_coverage === "number") parts.push(`主体占比 ${(metrics.fg_coverage * 100).toFixed(1)}%`);
  if (typeof metrics.border_transparent === "number") parts.push(`边缘透明 ${(metrics.border_transparent * 100).toFixed(1)}%`);
  if (typeof metrics.palette_count === "number") parts.push(`色数 ${metrics.palette_count}`);
  if (typeof metrics.speckle_count === "number") parts.push(`噪点 ${metrics.speckle_count}`);
  if (typeof metrics.largest_component_ratio === "number") parts.push(`最大块 ${(metrics.largest_component_ratio * 100).toFixed(1)}%`);
  if (typeof metrics.hf_variance === "number") parts.push(`高频方差 ${metrics.hf_variance.toFixed(0)}`);
  return parts.join(" · ");
}

let stageReady = { s2: false, s3: false, s4: false };
let activeStage = null;

function syncStageTabs() {
  if (!stageTabsEl) return;
  const anyReady = stageReady.s2 || stageReady.s3 || stageReady.s4;
  stageTabsEl.classList.toggle("hide", !anyReady);
  const map = { s2: tabS2, s3: tabS3, s4: tabS4 };
  for (const [k, btn] of Object.entries(map)) {
    if (!btn) continue;
    btn.disabled = !stageReady[k];
    btn.classList.toggle("active", activeStage === k);
  }
}

function switchStage(stage) {
  if (!stage || !stageReady[stage]) return;
  activeStage = stage;
  ghost.classList.add("hide");
  gateB.classList.toggle("hide", stage !== "s2");
  if (s3Panel) s3Panel.classList.toggle("hide", stage !== "s3");
  syncStageTabs();
}

function updateExportBar(links) {
  if (!exportBar) return;
  const qb = links?.qb || null;
  const vox = links?.vox || null;
  const glb = links?.glb || null;
  const zip = links?.zip || null;
  const any = Boolean(qb || vox || glb || zip);
  exportBar.classList.toggle("hide", !any);
  const setLink = (el, href) => {
    if (!el) return;
    el.classList.toggle("hide", !href);
    if (href) el.href = href;
  };
  setLink(dlQb, qb);
  setLink(dlVox, vox);
  setLink(dlGlb, glb);
  setLink(dlZip, zip);
}

function resetStages() {
  stageReady = { s2: false, s3: false, s4: false };
  activeStage = null;
  lastCandidates = [];
  gateBGrid.innerHTML = "";
  gateB.classList.add("hide");
  if (gateBRetryBtn) gateBRetryBtn.classList.add("hide");
  hideS3Panel();
  updateExportBar(null);
  syncStageTabs();
}

for (const btn of [tabS2, tabS3, tabS4]) {
  if (btn) {
    btn.addEventListener("click", () => switchStage(btn.dataset.stage));
  }
}

function renderGateB(candidates, pickId, opts = {}) {
  lastCandidates = candidates || [];
  gateBGrid.innerHTML = "";
  const failed = Boolean(opts.failed);
  if (!lastCandidates.length) {
    stageReady.s2 = false;
    gateB.classList.add("hide");
    if (gateBRetryBtn) gateBRetryBtn.classList.add("hide");
    syncStageTabs();
    return;
  }
  stageReady.s2 = true;
  ghost.classList.add("hide");
  const passCount = lastCandidates.filter((c) => Boolean(c.hard_pass) && c.selectable !== false).length;
  if (gateBTitle) {
    gateBTitle.textContent =
      passCount > 0
        ? `过门 B · 点选外观（${passCount}/${lastCandidates.length} 张过门，还不能开炉）`
        : `过门 B · 本轮 ${lastCandidates.length} 张均未过硬指标（看下方原因或重画）`;
  }
  if (gateBRetryBtn) {
    gateBRetryBtn.classList.toggle("hide", Boolean(pickId) || (!failed && passCount > 0));
  }
  gateBGrid.classList.toggle("many", lastCandidates.length > 4);
  for (const cand of lastCandidates) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "gate-b-card";
    const selectable = Boolean(cand.hard_pass) && cand.selectable !== false;
    const reasons = Array.isArray(cand.reasons) && cand.reasons.length ? cand.reasons : cand.codes || [];
    const metricTip = formatCandMetrics(cand.metrics);
    card.title = [reasons.join("；"), metricTip].filter(Boolean).join("\n");

    const media = document.createElement("div");
    media.className = "gate-b-media";

    const badge = document.createElement("div");
    badge.className = "gate-b-badge";
    badge.textContent = selectable ? (pickId === cand.id ? "已锁定" : "过门") : "未过门";
    media.appendChild(badge);

    const img = document.createElement("img");
    img.alt = cand.id || "concept";
    img.src = cand.url;
    media.appendChild(img);
    card.appendChild(media);

    if (!selectable) {
      card.classList.add("fail");
      card.disabled = true;
      const flag = document.createElement("div");
      flag.className = "gate-b-flag";
      flag.textContent = reasons.join(" · ") || "硬失败";
      card.appendChild(flag);
      card.setAttribute("aria-label", "硬失败不可点选");
    } else {
      card.setAttribute("aria-label", pickId === cand.id ? "已锁定的概念图" : "点选锁定外观");
    }
    if (pickId && cand.id === pickId) card.classList.add("picked");
    if (selectable && !pickId) {
      card.addEventListener("click", () => pickConcept(cand.id));
    } else if (pickId && cand.id === pickId) {
      card.addEventListener("click", () => {
        if (stageReady.s3) {
          switchStage("s3");
        } else {
          showS3Pending();
        }
        pushMsg("这张概念图已锁定，可在「正交三视」面板查看进度或点击生成三视图。", "sys");
      });
    }
    gateBGrid.appendChild(card);
  }
  switchStage("s2");
}

if (gateBRetryBtn) {
  gateBRetryBtn.addEventListener("click", () => runS2());
}

function syncRecommendedRes(val) {
  if (!voxelResEl || val == null) return;
  const num = Number(val);
  if (!Number.isFinite(num) || num <= 0) return;
  const opts = Array.from(voxelResEl.options)
    .map((opt) => ({ value: opt.value, num: Number(opt.value) }))
    .filter((o) => Number.isFinite(o.num));
  if (!opts.length) return;
  let best = opts[0];
  let bestDiff = Math.abs(best.num - num);
  for (const o of opts) {
    const diff = Math.abs(o.num - num);
    if (diff < bestDiff) {
      best = o;
      bestDiff = diff;
    }
  }
  voxelResEl.value = best.value;
}

async function runS2() {
  if (!currentId) {
    pushMsg("还没有工单。", "err");
    return;
  }
  setBusy("s2");
  try {
    const res = await fetch("/api/s2/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: currentId }),
    });
    const data = await res.json();
    applyHud(data);
    syncRecommendedRes(data.recommended_res);
    const kind = data.ok ? "ok" : "err";
    pushMsg(data.message || data.error || "概念图循环结束。", kind);
    if (!data.ok && data.detail && (!data.message || !data.message.includes(data.detail))) {
      pushMsg(data.detail, "err");
    }
    renderGateB(data.candidates || [], data.pick_id || null, { failed: !data.ok });
  } catch (err) {
    pushMsg(String(err.message || err), "err");
  } finally {
    setBusy(null);
  }
}

async function pickConcept(pickId) {
  if (!currentId || !pickId) return;
  setBusy("s2");
  try {
    const res = await fetch("/api/s2/pick", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: currentId, pick_id: pickId }),
    });
    const data = await res.json();
    if (!res.ok || data.ok === false) throw new Error(data.error || "点选失败");
    applyHud(data);
    syncRecommendedRes(data.recommended_res);
    pushMsg(data.message || "外观锁了。", "ok");
    renderGateB(lastCandidates, data.pick_id);
    await runS3();
  } catch (err) {
    pushMsg(String(err.message || err), "err");
  } finally {
    setBusy(null);
  }
}

let s3Timer = null;
let s3PollTimer = null;

function stopS3Poll() {
  if (s3PollTimer) {
    clearInterval(s3PollTimer);
    s3PollTimer = null;
  }
}

function hideS3Panel() {
  if (s3Timer) {
    clearInterval(s3Timer);
    s3Timer = null;
  }
  stopS3Poll();
  if (s3Panel) s3Panel.classList.add("hide");
}

function showS3Pending() {
  if (s3Timer) {
    clearInterval(s3Timer);
    s3Timer = null;
  }
  stopS3Poll();
  if (!s3Panel) return;
  stageReady.s3 = true;
  ghost.classList.add("hide");
  if (s3Title) s3Title.textContent = "S3 · 外观已锁定，待生成正交三视图";
  if (s3Status) {
    s3Status.classList.remove("hide", "err");
    s3Status.textContent = "外观概念图已锁定，尚未产出正交三视图。请点击右上角「生成正交三视图」继续。";
  }
  if (s3Views) s3Views.classList.add("hide");
  if (s3RetryBtn) {
    s3RetryBtn.textContent = "生成正交三视图";
    s3RetryBtn.classList.remove("hide");
  }
  if (s3ConfirmBtn) s3ConfirmBtn.classList.add("hide");
  switchStage("s3");
}

function pollS3UntilReady(jobId) {
  stopS3Poll();
  showS3Loading("后台仍在生成 3D 网格并渲染正交三视图，页面正在自动同步进度…");
  s3PollTimer = setInterval(async () => {
    if (currentId !== jobId) {
      stopS3Poll();
      return;
    }
    try {
      const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
      if (!res.ok) return;
      const data = await res.json();
      if (currentId !== jobId) {
        stopS3Poll();
        return;
      }
      if (data.s3?.views) {
        stopS3Poll();
        applyHud({
          id: data.id,
          route: data.route,
          fsm: data.fsm,
          can_confirm_c: data.can_confirm_c,
          can_forge: data.can_forge,
          views: data.s3.views,
        });
        showS3Views(data.s3.views, Boolean(data.can_confirm_c && !data.can_forge));
        pushMsg("正交三视图已生成完成！请核对后点击「确认三视（过门 C）」。", "ok");
      } else if (!data.s3_running) {
        stopS3Poll();
        showS3Pending();
        pushMsg("后台 S3 已停止但尚未产出三视图，可点击「生成正交三视图」续跑。", "err");
      }
    } catch {
      // ignore transient poll error
    }
  }, 3000);
}

function showS3Loading(prefixText) {
  if (!s3Panel) return;
  stageReady.s3 = true;
  ghost.classList.add("hide");
  if (s3Title) s3Title.textContent = "S3 · 正在生成 3D 网格与正交三视图…";
  if (s3RetryBtn) {
    s3RetryBtn.textContent = "重跑三视图";
    s3RetryBtn.classList.add("hide");
  }
  if (s3ConfirmBtn) s3ConfirmBtn.classList.add("hide");
  if (s3Views) {
    s3Views.innerHTML = "";
    s3Views.classList.add("hide");
  }
  const baseMsg =
    prefixText || "正在调用 3D 模型生成三维网格并渲染正/侧/顶正交三视图（通常需 30–120 秒），请稍候…";
  const started = Date.now();
  const update = () => {
    const sec = Math.floor((Date.now() - started) / 1000);
    if (s3Status) {
      s3Status.classList.remove("hide", "err");
      s3Status.textContent = `${baseMsg} 已耗时 ${sec}s`;
    }
  };
  update();
  if (s3Timer) clearInterval(s3Timer);
  s3Timer = setInterval(update, 1000);
  switchStage("s3");
}

function showS3Error(msg) {
  if (s3Timer) {
    clearInterval(s3Timer);
    s3Timer = null;
  }
  if (!s3Panel) return;
  stageReady.s3 = true;
  if (s3Title) s3Title.textContent = "S3 · 正交三视图生成未完成";
  if (s3Status) {
    s3Status.classList.remove("hide");
    s3Status.classList.add("err");
    s3Status.textContent = msg || "S3 生成失败，请点击右上角「重跑三视图」重试。";
  }
  if (s3Views) s3Views.classList.add("hide");
  if (s3RetryBtn) s3RetryBtn.classList.remove("hide");
  if (s3ConfirmBtn) s3ConfirmBtn.classList.add("hide");
  switchStage("s3");
}

function showS3Views(views, readyForC) {
  if (s3Timer) {
    clearInterval(s3Timer);
    s3Timer = null;
  }
  if (!s3Panel || !s3Views) return;
  stageReady.s3 = true;
  ghost.classList.add("hide");
  if (s3Title) s3Title.textContent = "过门 C · 核对正交三视图（确认后即可开炉）";
  if (s3Status) s3Status.classList.add("hide");
  if (s3RetryBtn) s3RetryBtn.classList.remove("hide");
  if (s3ConfirmBtn) s3ConfirmBtn.classList.toggle("hide", !readyForC);
  s3Views.innerHTML = "";
  const labels = { front: "正视 Front", side: "侧视 Side", top: "顶视 Top" };
  for (const key of ["front", "side", "top"]) {
    const info = views?.[key];
    const url = typeof info === "string" ? info : info?.url || (info?.path ? `/jobs/${info.path}` : null);
    if (!url) continue;
    const card = document.createElement("div");
    card.className = "s3-view-card";
    const img = document.createElement("img");
    img.src = `${url}${url.includes("?") ? "&" : "?"}t=${Date.now()}`;
    img.alt = labels[key];
    const lbl = document.createElement("div");
    lbl.className = "s3-view-label";
    lbl.textContent = labels[key];
    card.appendChild(img);
    card.appendChild(lbl);
    s3Views.appendChild(card);
  }
  s3Views.classList.remove("hide");
  switchStage("s3");
}

if (s3RetryBtn) {
  s3RetryBtn.addEventListener("click", () => runS3());
}
if (s3ConfirmBtn) {
  s3ConfirmBtn.addEventListener("click", async () => {
    await confirmGateC();
    if (canForge) {
      if (s3Title) s3Title.textContent = "过门 C 已确认 · 点击右上角「开炉」开始体素熔铸";
      if (s3ConfirmBtn) s3ConfirmBtn.classList.add("hide");
    }
  });
}

async function runS3() {
  if (!currentId) return;
  setBusy("s3");
  pushMsg("开始 S3：正在调用 3D 模型生成三维网格并渲染正交三视图（预计 30–90 秒），请稍候…", "sys");
  showS3Loading();
  try {
    const res = await fetch("/api/s3/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: currentId }),
    });
    const data = await res.json();
    applyHud(data);
    const kind = res.ok && data.ok ? "ok" : "err";
    const msg = data.message || data.error || "三视循环结束。";
    pushMsg(msg, kind);
    if (res.ok && data.views && data.ok) {
      showS3Views(data.views, Boolean(data.can_confirm_c || data.ready_for_image_p1));
    } else {
      showS3Error(msg);
    }
  } catch (err) {
    const msg = String(err.message || err);
    pushMsg(msg, "err");
    showS3Error(msg);
  } finally {
    setBusy(null);
  }
}

async function confirmGateC() {
  if (!currentId) {
    pushMsg("还没有工单。", "err");
    return;
  }
  setBusy("ingest");
  try {
    const res = await fetch("/api/gate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: currentId }),
    });
    const data = await res.json();
    if (!res.ok || data.ok === false) throw new Error(data.error || "过门 C 失败");
    applyHud(data);
    pushMsg(data.message || "过门 C 过了。", "ok");
  } catch (err) {
    pushMsg(String(err.message || err), "err");
  } finally {
    setBusy(null);
  }
}

async function forge() {
  if (!currentId) {
    pushMsg("还不能开炉：先收件。", "err");
    return;
  }
  if (!canForge) {
    pushMsg("还不能开炉：合格三视要先过门 C 确认。", "err");
    return;
  }
  setBusy("forge");
  forgeBtn.disabled = true;
  pushMsg("开炉。", "user");
  try {
    const resVal = voxelResEl ? Number(voxelResEl.value) : 24;
    const symVal = voxelSymEl ? Boolean(voxelSymEl.checked) : false;
    const denoiseVal = voxelDenoiseEl ? Boolean(voxelDenoiseEl.checked) : true;
    const res = await fetch("/api/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: currentId,
        resolution: Number.isFinite(resVal) ? resVal : 24,
        symmetry: symVal,
        color_denoise: denoiseVal,
      }),
    });
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || "熔铸失败");
    applyHud(data);
    stageReady.s4 = true;
    switchStage("s4");
    await preview.loadUrl(`${data.glb}${data.glb.includes("?") ? "&" : "?"}t=${Date.now()}`);
    updateExportBar({
      qb: data.qb,
      vox: data.vox,
      glb: data.glb,
      zip: data.zip || `/api/jobs/${data.id}/export.zip`,
    });
    jobPill.innerHTML = `工单 <b>${data.id}</b>`;
    statPill.innerHTML = `体素 <b>${data.filled}</b> · ${data.size.join("×")}`;
    pushMsg(`出炉。填充 ${data.filled}，网格 ${data.size.join("×")}。拖拽旋转，滚轮推近。`, "ok");
    if (data.gate_d) {
      const iou = data.gate_d.iou;
      const iouText = typeof iou === "number" ? `剪影 IoU ${iou.toFixed(2)}。` : "";
      pushMsg(data.gate_d.pass ? `过门 D 过了。${iouText}可以改稿。` : `过门 D 没过：${(data.gate_d.errors || []).join("；")}`, data.gate_d.pass ? "ok" : "err");
    }
    if (data.qb) pushMsg(`体素包 ${data.qb}`, "sys");
    canForge = true;
    forgeBtn.disabled = false;
  } catch (err) {
    pushMsg(String(err.message || err), "err");
    forgeBtn.disabled = !canForge;
  } finally {
    setBusy(null);
  }
}

bindSlots();
pushMsg("工头在。先说话收件；纯文字走概念图再三视，过门 C 才能开炉。出炉后发送是改稿，不是新开一份胡萝卜文法。");
forgeBtn.disabled = true;

function setCfgDot(state) {
  cfgDot.className = `dot ${state}`;
}

function renderCfgFields() {
  if (!lastConfig) return;
  const profile = cfgProfile.value;
  const meta = lastConfig.profiles?.[profile] || { required: [], optional: [], hosts: [] };
  const keys = lastConfig.keys || {};
  const hosts = lastConfig.hosts || {};
  cfgFields.innerHTML = "";

  const allKeys = [
    ...meta.required.map((k) => ({ key: k, required: true })),
    ...(meta.optional || []).map((k) => ({ key: k, required: false })),
  ];
  for (const item of allKeys) {
    const info = keys[item.key] || { configured: false, masked: "" };
    const wrap = document.createElement("label");
    wrap.className = "cfg-field";
    const head = document.createElement("div");
    head.className = "cfg-field-head";
    const title = document.createElement("span");
    title.textContent = KEY_LABELS[item.key] || item.key;
    const badge = document.createElement("span");
    badge.className = `cfg-badge ${info.configured ? "ok" : item.required ? "miss" : ""}`;
    badge.textContent = info.configured ? `已配 ${info.masked}` : item.required ? "必填·未配" : "可选";
    head.appendChild(title);
    head.appendChild(badge);
    const input = document.createElement("input");
    input.type = "password";
    input.autocomplete = "off";
    input.dataset.secretKey = item.key;
    input.placeholder = info.configured ? `已保存（${info.masked}），留空保留原值` : `输入 ${item.key}`;
    wrap.appendChild(head);
    wrap.appendChild(input);
    cfgFields.appendChild(wrap);
  }

  for (const hostKey of meta.hosts || []) {
    const wrap = document.createElement("label");
    wrap.className = "cfg-field";
    const title = document.createElement("span");
    title.textContent = HOST_LABELS[hostKey] || hostKey;
    const input = document.createElement("input");
    input.type = "text";
    input.dataset.hostKey = hostKey;
    input.value = hosts[hostKey] || "";
    input.placeholder = "默认官方地址，留空即可";
    wrap.appendChild(title);
    wrap.appendChild(input);
    cfgFields.appendChild(wrap);
  }
}

function renderCfgChecks(result) {
  cfgChecks.innerHTML = "";
  if (!result) return;
  if (result.message) {
    const banner = document.createElement("div");
    banner.className = `cfg-check-item ${result.mode === "mock" ? "info" : result.ok ? "ok" : "err"}`;
    banner.textContent = result.message;
    cfgChecks.appendChild(banner);
  }
  for (const item of result.checks || []) {
    const row = document.createElement("div");
    row.className = `cfg-check-item ${item.ok ? "ok" : "err"}`;
    const left = document.createElement("span");
    left.textContent = `${item.key} · ${item.detail}`;
    const right = document.createElement("span");
    right.textContent = item.latency_ms ? `${item.latency_ms} ms` : item.ok ? "OK" : "未通";
    row.appendChild(left);
    row.appendChild(right);
    cfgChecks.appendChild(row);
  }
}

function openCfgModal(focusNote) {
  if (lastConfig) {
    cfgMode.value = lastConfig.mode || "prod";
    cfgProfile.value = lastConfig.profile || "cn";
    renderCfgFields();
  }
  if (focusNote) {
    renderCfgChecks({ ok: false, mode: "prod", message: focusNote, checks: [] });
  }
  cfgModal.classList.remove("hide");
}

function closeCfgModal() {
  cfgModal.classList.add("hide");
}

function collectCfgPayload(overrideMode) {
  const secrets = {};
  for (const input of cfgFields.querySelectorAll("input[data-secret-key]")) {
    const v = input.value.trim();
    if (v) secrets[input.dataset.secretKey] = v;
  }
  const hosts = {};
  for (const input of cfgFields.querySelectorAll("input[data-host-key]")) {
    hosts[input.dataset.hostKey] = input.value.trim();
  }
  return {
    mode: overrideMode || cfgMode.value,
    profile: cfgProfile.value,
    secrets,
    hosts,
  };
}

async function saveCfg(overrideMode, runCheck = false) {
  cfgSaveBtn.disabled = true;
  cfgTestBtn.disabled = true;
  try {
    const res = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectCfgPayload(overrideMode)),
    });
    const data = await res.json();
    if (!res.ok || data.ok === false) throw new Error(data.error || "保存配置失败");
    lastConfig = data;
    cfgMode.value = data.mode;
    cfgProfile.value = data.profile;
    renderCfgFields();
    if (data.mode === "mock") {
      setCfgDot("warn");
      pushMsg("已切到 Mock 演示模式（不连外网）。随时可点顶栏「配置」填入真 API Key。", "sys");
      closeCfgModal();
      return;
    }
    if (data.missing?.length) {
      setCfgDot("err");
      renderCfgChecks({
        ok: false,
        mode: "prod",
        message: `配置已保存，但还缺必填钥匙：${data.missing.join("、")}`,
        checks: [],
      });
      return;
    }
    setCfgDot("ok");
    if (runCheck) {
      await runCfgCheck(false);
    } else {
      const label = data.profiles?.[data.profile]?.label || data.profile;
      pushMsg(`API 配置已生效（${label}）。`, "ok");
      closeCfgModal();
    }
  } catch (err) {
    renderCfgChecks({ ok: false, mode: "prod", message: String(err.message || err), checks: [] });
  } finally {
    cfgSaveBtn.disabled = false;
    cfgTestBtn.disabled = false;
  }
}

async function runCfgCheck(autoPopup = false) {
  cfgTestBtn.disabled = true;
  renderCfgChecks({ ok: true, mode: "mock", message: "正在检测 API 连通性…", checks: [] });
  try {
    const res = await fetch("/api/config/check", { method: "POST" });
    const data = await res.json();
    renderCfgChecks(data);
    if (data.mode === "mock") {
      setCfgDot("warn");
    } else if (data.ok) {
      setCfgDot("ok");
      pushMsg("API 连通性检测通过，可以正常出概念图和三视。", "ok");
    } else {
      setCfgDot("err");
      if (autoPopup) openCfgModal();
      renderCfgChecks(data);
    }
    return data;
  } catch (err) {
    setCfgDot("err");
    renderCfgChecks({ ok: false, mode: "prod", message: `检测失败：${err.message || err}`, checks: [] });
    if (autoPopup) openCfgModal();
    return null;
  } finally {
    cfgTestBtn.disabled = false;
  }
}

async function bootConfigCheck() {
  try {
    const res = await fetch("/api/config");
    const data = await res.json();
    lastConfig = data;
    cfgMode.value = data.mode || "prod";
    cfgProfile.value = data.profile || "cn";
    renderCfgFields();
    if (data.mode === "mock") {
      setCfgDot("warn");
      if (data.needs_setup) {
        // Default the modal selectors to prod + cn so the user can fill keys right away.
        cfgMode.value = "prod";
        cfgProfile.value = "cn";
        renderCfgFields();
        openCfgModal("检测到还没有配置真 API 钥匙（当前是 Mock 演示）。填好百炼 + 腾讯云 Key 即可真出图，也可先点「先用 Mock 演示」。");
      }
      return;
    }
    if (data.missing?.length) {
      setCfgDot("err");
      openCfgModal(`当前为正式 API 模式，缺少：${data.missing.join("、")}。请补齐后检查连通。`);
      return;
    }
    await runCfgCheck(true);
  } catch (err) {
    setCfgDot("err");
    pushMsg(`读取配置失败：${err.message || err}`, "err");
  }
}

cfgBtn.addEventListener("click", () => openCfgModal());
cfgCloseBtn.addEventListener("click", () => closeCfgModal());
cfgProfile.addEventListener("change", () => renderCfgFields());
cfgSaveBtn.addEventListener("click", () => saveCfg(null, true));
cfgTestBtn.addEventListener("click", async () => {
  await saveCfg(null, true);
});
cfgMockBtn.addEventListener("click", () => saveCfg("mock", false));
cfgModal.addEventListener("click", (e) => {
  if (e.target === cfgModal) closeCfgModal();
});
bootConfigCheck();

form.addEventListener("submit", (e) => {
  e.preventDefault();
  sendComposer();
});
textEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
    e.preventDefault();
    sendComposer();
  }
});
document.getElementById("btn-example").addEventListener("click", () => {
  loadExampleBox().catch((err) => pushMsg(String(err.message || err), "err"));
});
document.getElementById("btn-attach").addEventListener("click", () => attachInput.click());
attachInput.addEventListener("change", () => {
  for (const file of attachInput.files || []) extras.push(file);
  if (attachInput.files?.length) {
    pushMsg(`附了 ${attachInput.files.length} 个文件（文件名不会进模型）。点发送收件。`, "user");
  }
  attachInput.value = "";
});
gateBtn.addEventListener("click", () => confirmGateC());
forgeBtn.addEventListener("click", () => forge());
let localObjectUrl = null;
if (openLocalBtn && localGlbInput) {
  openLocalBtn.addEventListener("click", () => localGlbInput.click());
  localGlbInput.addEventListener("change", async () => {
    const file = localGlbInput.files?.[0];
    localGlbInput.value = "";
    if (!file) return;
    if (localObjectUrl) URL.revokeObjectURL(localObjectUrl);
    localObjectUrl = URL.createObjectURL(file);
    try {
      stageReady.s4 = true;
      switchStage("s4");
      ghost.classList.add("hide");
      await preview.loadUrl(localObjectUrl);
      pushMsg(`已加载本地 3D 模型：${file.name}（拖拽旋转，滚轮推近）`, "ok");
    } catch (err) {
      pushMsg(`加载本地模型失败：${err.message || err}`, "err");
    }
  });
}

document.getElementById("btn-reset").addEventListener("click", () => preview.reset());

function closeHistoryModal() {
  if (histModal) histModal.classList.add("hide");
}

async function loadHistoryList() {
  if (!histList) return;
  histList.innerHTML = `<p class="modal-note">正在读取历史工单…</p>`;
  try {
    const res = await fetch("/api/jobs");
    const data = await res.json();
    const jobs = data.jobs || [];
    if (!jobs.length) {
      histList.innerHTML = `<p class="modal-note">还没有历史工单。</p>`;
      return;
    }
    histList.innerHTML = "";
    for (const item of jobs) {
      const card = document.createElement("div");
      card.className = "hist-card";

      const thumb = document.createElement("div");
      thumb.className = "hist-thumb";
      if (item.thumb) {
        const img = document.createElement("img");
        img.src = item.thumb;
        img.alt = item.id;
        thumb.appendChild(img);
      } else {
        thumb.textContent = "无图";
      }
      card.appendChild(thumb);

      const meta = document.createElement("div");
      meta.className = "hist-meta";
      const title = document.createElement("div");
      title.className = "hist-prompt";
      title.textContent = item.prompt || item.id;
      const sub = document.createElement("div");
      sub.className = "hist-sub";
      const badge = document.createElement("span");
      badge.className = `hist-badge${item.state === "done" ? " done" : ""}`;
      badge.textContent = item.state || "—";
      sub.appendChild(badge);
      const idSpan = document.createElement("span");
      idSpan.textContent = item.id;
      sub.appendChild(idSpan);
      if (Array.isArray(item.size) && item.filled) {
        const szSpan = document.createElement("span");
        szSpan.textContent = `${item.size.join("×")} · ${item.filled}体素`;
        sub.appendChild(szSpan);
      }
      meta.appendChild(title);
      meta.appendChild(sub);
      card.appendChild(meta);

      const acts = document.createElement("div");
      acts.className = "hist-actions";
      const loadBtn = document.createElement("button");
      loadBtn.type = "button";
      loadBtn.className = "btn-iron btn-sm";
      loadBtn.textContent = "加载";
      loadBtn.addEventListener("click", () => loadJobById(item.id));
      acts.appendChild(loadBtn);
      if (item.downloads?.zip) {
        const zipA = document.createElement("a");
        zipA.className = "btn-mint btn-dl";
        zipA.href = item.downloads.zip;
        zipA.download = `${item.id}.zip`;
        zipA.textContent = "ZIP";
        acts.appendChild(zipA);
      }
      card.appendChild(acts);
      histList.appendChild(card);
    }
  } catch (err) {
    histList.innerHTML = `<p class="modal-note">读取失败：${err.message || err}</p>`;
  }
}

async function loadJobById(jobId) {
  closeHistoryModal();
  try {
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || "加载工单失败");
    resetStages();
    currentId = data.id;
    applyHud({
      id: data.id,
      route: data.route,
      fsm: data.fsm,
      can_confirm_c: data.can_confirm_c,
      can_forge: data.can_forge,
      views: data.s3?.views || null,
    });
    if (data.s2?.candidates?.length) {
      renderGateB(data.s2.candidates, data.s2.pick_id || null, { failed: data.s2.status === "failed" });
    }
    if (data.s2?.recommended_res) {
      syncRecommendedRes(data.s2.recommended_res);
    }
    if (data.s3?.views) {
      showS3Views(data.s3.views, Boolean(data.can_confirm_c && !data.can_forge));
    } else if (data.s3_running) {
      pollS3UntilReady(data.id);
    } else if (data.s2?.pick_id || data.fsm?.state === "s3") {
      showS3Pending();
    }
    if (data.s4?.glb) {
      stageReady.s4 = true;
      switchStage("s4");
      await preview.loadUrl(`${data.s4.glb}?t=${Date.now()}`);
      if (Array.isArray(data.s4.size) && data.s4.filled) {
        statPill.innerHTML = `体素 <b>${data.s4.filled}</b> · ${data.s4.size.join("×")}`;
      }
      updateExportBar({
        qb: data.s4.qb,
        vox: data.s4.vox,
        glb: data.s4.glb,
        zip: data.s4.zip,
      });
    } else if (stageReady.s3) {
      switchStage("s3");
    } else if (stageReady.s2) {
      switchStage("s2");
    }
    if (data.s3_running) {
      pushMsg(`已加载历史工单 ${data.id}（${data.prompt}）：后台正在生成正交三视图，已自动接管进度同步。`, "sys");
    } else if (!data.s3?.views && (data.s2?.pick_id || data.fsm?.state === "s3")) {
      pushMsg(`已加载历史工单 ${data.id}（${data.prompt}）：外观已锁定，点击「生成正交三视图」即可续跑。`, "ok");
    } else {
      pushMsg(`已加载历史工单 ${data.id}（${data.prompt}）。可切换顶部阶段标签回看，或调整分辨率/对称/去杂色原地重铸。`, "ok");
    }
  } catch (err) {
    pushMsg(String(err.message || err), "err");
  }
}

if (histBtn && histModal) {
  histBtn.addEventListener("click", () => {
    histModal.classList.remove("hide");
    loadHistoryList();
  });
}
if (histRefreshBtn) histRefreshBtn.addEventListener("click", () => loadHistoryList());
if (histCloseBtn) histCloseBtn.addEventListener("click", closeHistoryModal);
if (histModal) {
  histModal.addEventListener("click", (ev) => {
    if (ev.target === histModal) closeHistoryModal();
  });
}
document.getElementById("btn-clear").addEventListener("click", () => {
  preview.showHearth();
  ghost.classList.remove("hide");
  canForge = false;
  canConfirmC = false;
  currentId = null;
  fsmState = null;
  forgeBtn.disabled = true;
  gateBtn.hidden = true;
  fsmPill.classList.remove("warn");
  fsmPill.innerHTML = `状态 <b>—</b>`;
  textEl.placeholder = PLACEHOLDER_INGEST;
  resetStages();
});
