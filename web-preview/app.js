import { createPreview } from "./preview.js";

const preview = createPreview(document.getElementById("view"));
const logEl = document.getElementById("log");
const form = document.getElementById("chat-form");
const textEl = document.getElementById("prompt");
const seedEl = document.getElementById("seed");
const forgeBtn = document.getElementById("btn-forge");
const gateBtn = document.getElementById("btn-gate-c");
const attachInput = document.getElementById("attach");
const ghost = document.getElementById("ghost");
const jobPill = document.getElementById("job-pill");
const routePill = document.getElementById("route-pill");
const fsmPill = document.getElementById("fsm-pill");
const statPill = document.getElementById("stat-pill");
const gateB = document.getElementById("gate-b");
const gateBGrid = document.getElementById("gate-b-grid");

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

function renderGateB(candidates, pickId) {
  lastCandidates = candidates || [];
  gateBGrid.innerHTML = "";
  if (!lastCandidates.length) {
    gateB.classList.add("hide");
    return;
  }
  ghost.classList.add("hide");
  gateB.classList.remove("hide");
  for (const cand of lastCandidates.slice(0, 4)) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "gate-b-card";
    const selectable = Boolean(cand.hard_pass) && cand.selectable !== false;
    if (!selectable) {
      card.classList.add("fail");
      card.disabled = true;
      const flag = document.createElement("div");
      flag.className = "gate-b-flag";
      flag.textContent = (cand.codes || []).join(" · ") || "硬失败";
      card.appendChild(flag);
      card.setAttribute("aria-label", "硬失败不可点选");
    } else {
      card.setAttribute("aria-label", pickId === cand.id ? "已锁定的概念图" : "点选锁定外观");
    }
    if (pickId && cand.id === pickId) card.classList.add("picked");
    const img = document.createElement("img");
    img.alt = cand.id || "concept";
    img.src = cand.url;
    card.appendChild(img);
    if (selectable && !pickId) {
      card.addEventListener("click", () => pickConcept(cand.id));
    }
    gateBGrid.appendChild(card);
  }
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
    const kind = data.ok ? "ok" : "err";
    pushMsg(data.message || data.error || "概念图循环结束。", kind);
    renderGateB(data.candidates || [], data.pick_id || null);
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
    pushMsg(data.message || "外观锁了。", "ok");
    renderGateB(lastCandidates, data.pick_id);
    await runS3();
  } catch (err) {
    pushMsg(String(err.message || err), "err");
  } finally {
    setBusy(null);
  }
}

async function runS3() {
  if (!currentId) return;
  setBusy("s3");
  try {
    const res = await fetch("/api/s3/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: currentId }),
    });
    const data = await res.json();
    applyHud(data);
    const kind = data.ok ? "ok" : "err";
    pushMsg(data.message || data.error || "三视循环结束。", kind);
    if (data.views && data.ok) {
      renderGateB([], null);
    }
  } catch (err) {
    pushMsg(String(err.message || err), "err");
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
    const res = await fetch("/api/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: currentId }),
    });
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || "熔铸失败");
    applyHud(data);
    ghost.classList.add("hide");
    await preview.loadUrl(data.glb);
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
document.getElementById("btn-reset").addEventListener("click", () => preview.reset());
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
  renderGateB([], null);
});
