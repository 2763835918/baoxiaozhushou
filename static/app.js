const state = {
  config: null,
  folderPath: "",
  invoices: [],
  proofs: [],
  payments: [],
  activeInvoiceId: null,
  subsidyCustom: false,
};

function evalSubsidyFormula(expr) {
  const s = (expr || "")
    .trim()
    .replace(/[×＊xX]/g, "*")
    .replace(/÷/g, "/")
    .replace(/（/g, "(")
    .replace(/）/g, ")")
    .replace(/＋/g, "+")
    .replace(/－/g, "-")
    .replace(/元/g, "")
    .trim();
  if (!s || !/^[0-9.+\-*/()\s]+$/.test(s)) return null;
  try {
    const val = Function(`"use strict"; return (${s});`)();
    if (typeof val === "number" && isFinite(val) && val >= 0) {
      return Math.round(val * 100) / 100;
    }
  } catch (e) {}
  return null;
}

const $ = (id) => document.getElementById(id);

function fmtMoney(val) {
  const n = Math.round((Number(val) || 0) * 100) / 100;
  if (Math.abs(n - Math.round(n)) < 1e-6) return String(Math.round(n));
  return n.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
}

function previewUrl(path, dpi = 95) {
  return `/api/preview?path=${encodeURIComponent(path)}&dpi=${dpi}`;
}

function showAlert(msg, isError = false) {
  const bar = $("alertBar");
  if (!msg) {
    bar.classList.add("hidden");
    return;
  }
  bar.textContent = msg;
  bar.classList.toggle("error", isError);
  bar.classList.remove("hidden");
}

function openZoom(path, title) {
  $("zoomTitle").textContent = title || path;
  $("zoomImg").src = previewUrl(path, 190);
  $("zoomModal").classList.remove("hidden");
}

function closeZoom() {
  $("zoomModal").classList.add("hidden");
  $("zoomImg").src = "";
}

async function loadConfig() {
  const res = await fetch("/api/config");
  state.config = await res.json();
  applyConfigToForm();
  renderRecents();
}

function fillDatalist(id, items) {
  const dl = $(id);
  if (!dl) return;
  dl.innerHTML = "";
  (items || []).forEach((v) => {
    const opt = document.createElement("option");
    opt.value = v;
    dl.appendChild(opt);
  });
}

function applyConfigToForm() {
  const cfg = state.config;
  if (!cfg) return;
  if (!$("fName").value) $("fName").value = cfg.name || "";
  if (!$("fStudentId").value) $("fStudentId").value = cfg.student_id || "";
  if (!$("fSubsidyRate").value) $("fSubsidyRate").value = cfg.default_subsidy_rate ?? 180;
  if (!$("fAccountNote").value && cfg.name) {
    $("fAccountNote").value = `转账到${cfg.name}个人账户`;
  }

  fillDatalist("nameOptions", cfg.names || (cfg.name ? [cfg.name] : []));
  fillDatalist("studentIdOptions", cfg.student_ids || (cfg.student_id ? [cfg.student_id] : []));
  fillDatalist("teacherOptions", cfg.teachers || []);
  fillDatalist("locationOptions", cfg.locations || []);
  fillDatalist("locationShortOptions", cfg.location_shorts || []);
  fillDatalist("reasonOptions", cfg.reasons || []);

  const sel = $("fProjectPreset");
  sel.innerHTML = `<option value="">-- 选择已保存的项目（共 ${(cfg.projects || []).length} 个）--</option>`;
  (cfg.projects || []).forEach((p, idx) => {
    const opt = document.createElement("option");
    opt.value = String(idx);
    opt.textContent = p.label || p.short_name;
    sel.appendChild(opt);
  });
}

async function syncHistoryPresets() {
  const btn = $("btnSyncHistory");
  btn.disabled = true;
  btn.textContent = "⏳ 请选择历史总目录...";
  try {
    const pickRes = await fetch("/api/pick-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ initial_dir: (state.config && state.config.default_base_dir) || "" }),
    });
    const pickData = await pickRes.json();
    if (!pickData.folder_path) return;

    btn.textContent = "⏳ 正在扫描历史...";
    const res = await fetch("/api/sync-history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_dir: pickData.folder_path }),
    });
    const data = await res.json();
    state.config = data;
    applyConfigToForm();
    showAlert(`✅ 已从「${pickData.folder_path}」同步常用项：${(data.teachers || []).length} 位老师、${(data.locations || []).length} 个地点、${(data.projects || []).length} 个事由项目，已写入 config.json。`);
  } finally {
    btn.disabled = false;
    btn.textContent = "📚 同步历史常用项";
  }
}

function renderRecents() {
  const container = $("recentList");
  if (!container || !state.config) return;
  const recents = state.config.recent_folders || [];
  if (!recents.length) {
    container.innerHTML = "";
    return;
  }
  container.innerHTML = `<div class="muted" style="margin-bottom:4px;">最近使用：</div>`;
  recents.slice(0, 5).forEach((fp) => {
    const btn = document.createElement("button");
    btn.className = "recent-item";
    btn.textContent = fp;
    btn.onclick = () => {
      $("folderInput").value = fp;
      scanCurrentFolder();
    };
    container.appendChild(btn);
  });
}

async function pickFolder() {
  const res = await fetch("/api/pick-folder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ initial_dir: $("folderInput").value || "" }),
  });
  const data = await res.json();
  if (data.error) {
    showAlert(data.error, true);
    return;
  }
  if (data.folder_path) {
    $("folderInput").value = data.folder_path;
    await scanCurrentFolder();
  }
}

async function createBlankFolder() {
  const name = prompt("请输入新报销文件夹名称（留空则按今天日期自动命名）：", "");
  if (name === null) return;
  const res = await fetch("/api/create-blank-folder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ folder_name: name }),
  });
  const data = await res.json();
  if (data.error) {
    showAlert(data.error, true);
    return;
  }
  $("folderInput").value = data.folder_path;
  showAlert(`已新建空白报销文件夹并自动打开：${data.folder_path}。请将文件放入「发票」和「支付记录」后点击「重新扫描」。`);
  await scanCurrentFolder();
}

async function scanCurrentFolder() {
  const fp = $("folderInput").value.trim();
  if (!fp) {
    showAlert("请先选择报销文件夹", true);
    return;
  }
  showAlert("⏳ 正在解析 PDF 发票并对支付截图进行本地 OCR 自动绑定，请稍候几秒...");
  $("btnScan").disabled = true;
  $("btnPick").disabled = true;
  $("resultBox").classList.add("hidden");

  try {
    const res = await fetch("/api/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ folder_path: fp }),
    });
    const data = await res.json();
    if (!res.ok || data.error) {
      showAlert(data.error || "扫描失败", true);
      return;
    }

    state.folderPath = data.folder_path;
    state.invoices = data.invoices || [];
    state.proofs = data.proofs || [];
    state.payments = data.payments || [];
    state.activeInvoiceId = state.invoices.length ? state.invoices[0].id : null;

    const boundCount = new Set(state.invoices.flatMap((i) => i.payment_ids || [])).size;
    const modeTag = data.flat_mode ? "（已自动区分发票/证明/支付截图）" : "";
    showAlert(`✅ 扫描完成${modeTag}！识别到 ${state.invoices.length} 张发票、${state.proofs.length} 份证明、${state.payments.length} 张支付截图，已自动绑定 ${boundCount}/${state.payments.length} 张。`);

    // Fill inferred trip metadata
    state.subsidyCustom = false;
    const meta = data.meta || {};
    if (meta.start_date) $("fStartDate").value = meta.start_date;
    if (meta.end_date) $("fEndDate").value = meta.end_date;
    if (meta.days) $("fDays").value = meta.days;
    if (meta.location) {
      $("fLocation").value = meta.location;
      $("fLocationShort").value = meta.location;
    }
    if (meta.teacher) $("fTeacher").value = meta.teacher;

    renderAll();
  } finally {
    $("btnScan").disabled = false;
    $("btnPick").disabled = false;
  }
}

function getBoundInvoicesForPayment(payId) {
  return state.invoices.filter((inv) => (inv.payment_ids || []).includes(payId));
}

function getBoundInvoicesForProof(proofId) {
  return state.invoices.filter((inv) => (inv.proof_ids || []).includes(proofId));
}

function toggleBindPayment(payId) {
  const active = state.invoices.find((i) => i.id === state.activeInvoiceId);
  if (!active) {
    showAlert("请先在左侧点击选中一张发票，再点击右侧截图进行绑定。");
    return;
  }
  const alreadyHere = active.payment_ids.includes(payId);
  if (alreadyHere) {
    active.payment_ids = active.payment_ids.filter((id) => id !== payId);
  } else {
    active.payment_ids.push(payId);
  }
  renderAll();
}

function toggleBindProof(proofId) {
  const active = state.invoices.find((i) => i.id === state.activeInvoiceId);
  if (!active) {
    showAlert("请先在左侧点击选中一张发票，再绑定证明文件。");
    return;
  }
  const alreadyHere = active.proof_ids.includes(proofId);
  if (alreadyHere) {
    active.proof_ids = active.proof_ids.filter((id) => id !== proofId);
  } else {
    active.proof_ids.push(proofId);
  }
  renderAll();
}

function convertInvoiceToProof(invId) {
  const idx = state.invoices.findIndex((i) => i.id === invId);
  if (idx === -1) return;
  const [item] = state.invoices.splice(idx, 1);
  item.category = "proof";
  state.proofs.push(item);
  if (state.activeInvoiceId === invId) {
    state.activeInvoiceId = state.invoices.length ? state.invoices[0].id : null;
  }
  renderAll();
}

function invoiceRequiresPayment(inv) {
  const amt = Number(inv.amount) || 0;
  if (amt >= 500) return true;
  // Same seller + same date cumulative >= 500
  const seller = (inv.seller || "").trim();
  const date = (inv.date || "").trim();
  if (seller && date) {
    const groupSum = state.invoices
      .filter((x) => (x.seller || "").trim() === seller && (x.date || "").trim() === date)
      .reduce((acc, x) => acc + (Number(x.amount) || 0), 0);
    if (groupSum >= 500) return true;
  }
  return false;
}

function invoiceHasBreakfast(inv) {
  if (inv.has_breakfast) return true;
  return (inv.payment_ids || []).some((pid) => {
    const p = state.payments.find((x) => x.id === pid);
    return p && p.has_breakfast;
  });
}

function deductBreakfast20() {
  const el = $("fSubsidyFormula");
  if (!el) return;
  const cur = el.value.trim() || `${fmtMoney(Number($("fSubsidyRate").value || 180))}*${Math.max(1, parseInt($("fDays").value || "1", 10))}`;
  el.value = `${cur}-20`;
  state.subsidyCustom = true;
  updateTotalsAndPreview();
}

function renderInvoices() {
  const list = $("invoiceList");
  if (!state.invoices.length) {
    list.innerHTML = `<div class="empty-state"><p>未在「发票」子文件夹中找到发票文件</p></div>`;
    $("countTransport").textContent = "0";
    $("countHotel").textContent = "0";
    $("invoiceSummary").textContent = "共 0 张发票";
    return;
  }

  const transportCount = state.invoices.filter((i) => i.category === "transport").length;
  const hotelCount = state.invoices.filter((i) => i.category === "hotel").length;
  $("countTransport").textContent = String(transportCount);
  $("countHotel").textContent = String(hotelCount);
  $("invoiceSummary").textContent = `共 ${state.invoices.length} 张发票（点击卡片切换当前绑定目标）`;

  list.innerHTML = "";
  state.invoices.forEach((inv) => {
    const card = document.createElement("div");
    card.className = `invoice-card ${inv.id === state.activeInvoiceId ? "active" : ""}`;
    card.onclick = (e) => {
      if (["INPUT", "SELECT", "BUTTON", "LABEL"].includes(e.target.tagName)) return;
      state.activeInvoiceId = inv.id;
      renderAll();
    };

    const missingProof = inv.needs_proof && (!inv.proof_ids || inv.proof_ids.length === 0);
    const missingPayment = !inv.payment_ids || inv.payment_ids.length === 0;
    const mustHavePayment = missingPayment && invoiceRequiresPayment(inv);
    const hasBreakfast = inv.category === "hotel" && invoiceHasBreakfast(inv);

    const boundProofChips = (inv.proof_ids || [])
      .map((pid) => {
        const prf = state.proofs.find((p) => p.id === pid);
        if (!prf) return "";
        return `<span class="chip chip-proof">📑 ${prf.title} <button type="button" data-unbind-proof="${pid}" data-inv="${inv.id}">×</button></span>`;
      })
      .join("");

    const boundPayChips = (inv.payment_ids || [])
      .map((payId) => {
        const pay = state.payments.find((p) => p.id === payId);
        if (!pay) return "";
        const label = pay.ocr_amount != null ? `¥${fmtMoney(pay.ocr_amount)}` : "支付记录";
        return `<span class="chip chip-pay"><img src="${previewUrl(pay.path, 60)}" /> ${label} <button type="button" data-unbind-pay="${payId}" data-inv="${inv.id}">×</button></span>`;
      })
      .join("");

    card.innerHTML = `
      <div class="invoice-top">
        <div class="inv-thumb-wrap">
          <img src="${previewUrl(inv.path, 75)}" alt="${inv.filename}" />
          <button type="button" class="zoom-btn" data-zoom="${inv.path}" data-ztitle="${inv.filename}">🔍</button>
        </div>
        <div class="inv-fields">
          <div class="inv-row">
            <select data-field="category" data-inv="${inv.id}">
              <option value="transport" ${inv.category === "transport" ? "selected" : ""}>🚄 交通</option>
              <option value="hotel" ${inv.category === "hotel" ? "selected" : ""}>🏨 住宿</option>
              <option value="to_proof">📑 转为证明</option>
            </select>
            <input type="text" class="inv-title-input" data-field="title" data-inv="${inv.id}" value="${(inv.title || "").replace(/"/g, "&quot;")}" placeholder="路线/酒店名" />
            <input type="number" step="0.01" class="inv-amt-input" data-field="amount" data-inv="${inv.id}" value="${inv.amount ?? ""}" placeholder="金额" />
            <input type="text" class="inv-date-input" data-field="date" data-inv="${inv.id}" value="${inv.date || ""}" placeholder="日期" />
          </div>
          <div class="inv-meta-row">
            <span title="${inv.filename}">📄 ${inv.filename}</span>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              ${mustHavePayment ? `<span class="badge badge-warn">⚠️ 必补支付记录 (≥500元)</span>` : missingPayment ? `<span class="badge badge-muted">可不提供支付记录(&lt;500元)</span>` : ""}
              ${missingProof ? `<span class="badge badge-warn">⚠️ 缺少证明</span>` : ""}
              ${hasBreakfast ? `<span class="badge badge-amber">🍳 含早餐(可能扣餐补)</span><button type="button" class="btn-mini" data-deduct-bf="1" title="在补助公式末尾追加 -20">−20元</button>` : ""}
              <label class="proof-check">
                <input type="checkbox" data-field="needs_proof" data-inv="${inv.id}" ${inv.needs_proof ? "checked" : ""} />
                需要证明
              </label>
            </div>
          </div>
        </div>
      </div>
      <div class="bound-area">
        ${boundProofChips}
        ${boundPayChips}
        ${!boundProofChips && !boundPayChips ? `<span class="muted">未绑定证明/支付截图（选中本卡片后点击右侧图片即可绑定）</span>` : ""}
      </div>
    `;

    list.appendChild(card);
  });

  // Bind events inside invoice cards
  list.querySelectorAll("[data-field]").forEach((el) => {
    const inv = state.invoices.find((i) => i.id === el.dataset.inv);
    if (!inv) return;
    if (el.dataset.field === "category") {
      el.onchange = () => {
        if (el.value === "to_proof") {
          convertInvoiceToProof(inv.id);
        } else {
          inv.category = el.value;
          renderAll();
        }
      };
    } else if (el.dataset.field === "needs_proof") {
      el.onchange = () => {
        inv.needs_proof = el.checked;
        renderAll();
      };
    } else if (el.dataset.field === "amount") {
      el.oninput = () => {
        inv.amount = el.value === "" ? null : Number(el.value);
        updateTotalsAndPreview();
      };
    } else {
      el.oninput = () => {
        inv[el.dataset.field] = el.value;
        if (el.dataset.field === "title") renderPools();
      };
    }
  });

  list.querySelectorAll("[data-unbind-proof]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const inv = state.invoices.find((i) => i.id === btn.dataset.inv);
      if (inv) {
        inv.proof_ids = inv.proof_ids.filter((id) => id !== btn.dataset.unbindProof);
        renderAll();
      }
    };
  });

  list.querySelectorAll("[data-unbind-pay]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const inv = state.invoices.find((i) => i.id === btn.dataset.inv);
      if (inv) {
        inv.payment_ids = inv.payment_ids.filter((id) => id !== btn.dataset.unbindPay);
        renderAll();
      }
    };
  });

  list.querySelectorAll("[data-zoom]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      openZoom(btn.dataset.zoom, btn.dataset.ztitle);
    };
  });

  list.querySelectorAll("[data-deduct-bf]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      deductBreakfast20();
    };
  });
}

function renderPools() {
  const active = state.invoices.find((i) => i.id === state.activeInvoiceId);
  $("activeTargetHint").textContent = active
    ? `当前绑定目标：${active.category === "transport" ? "🚄" : "🏨"} ${active.title || active.filename}`
    : "请先在左侧点击选中一张发票";

  // Proofs
  $("proofCount").textContent = `${state.proofs.length} 份`;
  const pGrid = $("proofGrid");
  if (!state.proofs.length) {
    pGrid.innerHTML = `<div class="muted-small">暂无证明文件</div>`;
  } else {
    pGrid.innerHTML = "";
    state.proofs.forEach((prf) => {
      const boundInvs = getBoundInvoicesForProof(prf.id);
      const isBoundActive = active && boundInvs.some((b) => b.id === active.id);
      const card = document.createElement("div");
      card.className = `thumb-card ${isBoundActive ? "bound-active" : boundInvs.length ? "bound-other" : ""}`;
      card.onclick = () => toggleBindProof(prf.id);
      const statusText = boundInvs.length
        ? `已绑: ${boundInvs.map((b) => b.title).join(" + ")}`
        : "未绑定（点击绑定）";
      card.innerHTML = `
        <div class="thumb-img-box">
          <img src="${previewUrl(prf.path, 80)}" alt="${prf.filename}" />
          <button type="button" class="zoom-btn">🔍</button>
        </div>
        <div class="thumb-info">
          <div class="thumb-name" title="${prf.filename}">${prf.title || prf.filename}</div>
          <div class="thumb-status" title="${statusText}">${statusText}</div>
        </div>
      `;
      card.querySelector(".zoom-btn").onclick = (e) => {
        e.stopPropagation();
        openZoom(prf.path, prf.filename);
      };
      pGrid.appendChild(card);
    });
  }

  // Payments
  $("payCount").textContent = `${state.payments.length} 张`;
  const payGrid = $("paymentGrid");
  if (!state.payments.length) {
    payGrid.innerHTML = `<div class="muted-small">暂无支付记录截图</div>`;
  } else {
    payGrid.innerHTML = "";
    state.payments.forEach((pay) => {
      const boundInvs = getBoundInvoicesForPayment(pay.id);
      const isBoundActive = active && boundInvs.some((b) => b.id === active.id);
      const card = document.createElement("div");
      card.className = `thumb-card ${isBoundActive ? "bound-active" : boundInvs.length ? "bound-other" : ""}`;
      card.onclick = () => toggleBindPayment(pay.id);
      const amtTag = pay.ocr_amount != null ? `¥${fmtMoney(pay.ocr_amount)}` : "";
      const ocrLabel = [amtTag, pay.ocr_merchant || ""].filter(Boolean).join(" ") || pay.filename;
      const statusText = boundInvs.length
        ? `已绑: ${boundInvs.map((b) => b.title).join(" + ")}`
        : "未绑定（点击绑定）";
      card.innerHTML = `
        <div class="thumb-img-box">
          <img src="${previewUrl(pay.path, 85)}" alt="${pay.filename}" />
          <button type="button" class="zoom-btn">🔍</button>
        </div>
        <div class="thumb-info">
          <div class="thumb-name" title="${ocrLabel} (${pay.filename})">${ocrLabel}</div>
          <div class="thumb-status" title="${statusText}">${statusText}</div>
        </div>
      `;
      card.querySelector(".zoom-btn").onclick = (e) => {
        e.stopPropagation();
        openZoom(pay.path, `${ocrLabel} - ${pay.filename}`);
      };
      payGrid.appendChild(card);
    });
  }
}

function updateTotalsAndPreview() {
  const transportTotal = state.invoices
    .filter((i) => i.category === "transport")
    .reduce((acc, i) => acc + (Number(i.amount) || 0), 0);
  const hotelTotal = state.invoices
    .filter((i) => i.category === "hotel")
    .reduce((acc, i) => acc + (Number(i.amount) || 0), 0);
  const days = Math.max(1, parseInt($("fDays").value || "1", 10));
  const rate = Math.max(0, Number($("fSubsidyRate").value || 0));
  const formulaEl = $("fSubsidyFormula");
  if (!state.subsidyCustom && formulaEl) {
    formulaEl.value = `${fmtMoney(rate)}*${days}`;
  }
  const customVal = formulaEl ? evalSubsidyFormula(formulaEl.value) : null;
  const subsidyTotal = customVal !== null ? customVal : days * rate;
  const grandTotal = transportTotal + hotelTotal + subsidyTotal;

  $("sumTransport").textContent = fmtMoney(transportTotal);
  $("sumHotel").textContent = fmtMoney(hotelTotal);
  $("sumSubsidy").textContent = fmtMoney(subsidyTotal);
  $("sumGrand").textContent = fmtMoney(grandTotal);

  const name = $("fName").value.trim() || "姓名";
  const sid = $("fStudentId").value.trim() || "学号";
  const dateCompact = ($("fStartDate").value || "").replace(/\D/g, "").slice(0, 8) || "日期";
  const loc = ($("fLocationShort").value.trim() || $("fLocation").value.split("/")[0].trim() || "地点");
  const teacher = $("fTeacher").value.trim() || "老师";

  $("namePreview").textContent = `${name}-${sid}-${dateCompact}-${loc}-${teacher}-${fmtMoney(grandTotal)}.docx`;

  // Warnings
  const warnings = [];
  const mustPayMissing = state.invoices.filter((i) => (!i.payment_ids || !i.payment_ids.length) && invoiceRequiresPayment(i));
  if (mustPayMissing.length) {
    warnings.push(`⚠️ 有 ${mustPayMissing.length} 张 ≥500元 发票必补支付记录：${mustPayMissing.map((i) => i.title || i.filename).join("、")}`);
  }
  const bfHotels = state.invoices.filter((i) => i.category === "hotel" && invoiceHasBreakfast(i));
  if (bfHotels.length) {
    warnings.push(`🍳 检测到 ${bfHotels.length} 笔住宿含早餐（可能扣餐补，可点卡片「−20元」或更换无早截图）：${bfHotels.map((i) => i.title || i.filename).join("、")}`);
  }
  const missingProofs = state.invoices.filter((i) => i.needs_proof && (!i.proof_ids || !i.proof_ids.length));
  if (missingProofs.length) {
    warnings.push(`⚠️ 有 ${missingProofs.length} 张发票标记了「需要证明」但尚未绑定证明文件：${missingProofs.map((i) => i.title || i.filename).join("、")}`);
  }
  const boundPaySet = new Set(state.invoices.flatMap((i) => i.payment_ids || []));
  const unboundPayCount = state.payments.filter((p) => !boundPaySet.has(p.id)).length;
  if (unboundPayCount > 0) {
    warnings.push(`ℹ️ 还有 ${unboundPayCount} 张支付记录截图尚未绑定到任何发票。`);
  }
  const wEl = $("warningLine");
  if (warnings.length) {
    wEl.textContent = warnings.join("  |  ");
    wEl.classList.remove("hidden");
  } else {
    wEl.classList.add("hidden");
  }
}

function renderAll() {
  renderInvoices();
  renderPools();
  updateTotalsAndPreview();
}

function recalcDaysFromDates() {
  const s = $("fStartDate").value;
  const e = $("fEndDate").value;
  if (s && e) {
    const d1 = new Date(s);
    const d2 = new Date(e);
    const diff = Math.round((d2 - d1) / (1000 * 3600 * 24)) + 1;
    if (diff >= 1 && diff <= 120) {
      $("fDays").value = String(diff);
    }
  }
  updateTotalsAndPreview();
}

async function generateAll() {
  if (!state.folderPath) {
    showAlert("请先选择报销文件夹并扫描！", true);
    return;
  }
  const btn = $("btnGenerate");
  btn.disabled = true;
  btn.textContent = "⏳ 正在高清渲染 PDF 并生成 Word...";
  showAlert("");
  $("resultBox").classList.add("hidden");

  try {
    const boundPaySet = new Set(state.invoices.flatMap((i) => i.payment_ids || []));
    const items = state.invoices.map((inv) => ({
      id: inv.id,
      category: inv.category,
      title: inv.title,
      filename: inv.filename,
      path: inv.path,
      amount: inv.amount,
      date: inv.date,
      proofs: (inv.proof_ids || [])
        .map((pid) => state.proofs.find((p) => p.id === pid))
        .filter(Boolean),
      payments: (inv.payment_ids || [])
        .map((payId) => state.payments.find((p) => p.id === payId))
        .filter(Boolean),
    }));

    const unassignedPayments = $("optIncludeUnassigned").checked
      ? state.payments.filter((p) => !boundPaySet.has(p.id))
      : [];

    const payload = {
      folder_path: state.folderPath,
      form: {
        name: $("fName").value,
        student_id: $("fStudentId").value,
        teacher: $("fTeacher").value,
        project_short: $("fProjectShort").value,
        project_card: $("fProjectCard").value,
        project_full: $("fProjectFull").value,
        start_date: $("fStartDate").value,
        end_date: $("fEndDate").value,
        days: Number($("fDays").value || 1),
        subsidy_rate: Number($("fSubsidyRate").value || 180),
        subsidy_formula: $("fSubsidyFormula") ? $("fSubsidyFormula").value.trim() : "",
        location: $("fLocation").value,
        location_short: $("fLocationShort").value,
        reason: $("fReason").value,
        account_note: $("fAccountNote").value,
        ride_reward: $("fRideReward").value,
        external_subsidy: $("fExternalSubsidy").value,
        remark: $("fRemark").value,
      },
      items,
      all_proofs: state.proofs,
      all_payments: state.payments,
      unassigned_payments: unassignedPayments,
      options: {
        rotate_invoice_landscape: $("optRotateInvoice").checked,
        organize_subfolders: $("optOrganize").checked,
        rename_folder: $("optRename").checked,
        create_zip: $("optZip").checked,
      },
    };

    const res = await fetch("/api/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || data.error) {
      showAlert(data.error || "生成失败", true);
      return;
    }

    // Update all file paths after subfolder organize and/or folder rename so previews never break
    const pmap = data.path_map || {};
    const oldFolder = data.old_folder || state.folderPath;
    const newFolder = data.final_folder || state.folderPath;
    const remapPath = (p) => {
      if (!p) return p;
      if (pmap[p]) return pmap[p];
      if (oldFolder && newFolder && oldFolder !== newFolder && p.toLowerCase().startsWith(oldFolder.toLowerCase())) {
        return newFolder + p.slice(oldFolder.length);
      }
      return p;
    };
    state.invoices.forEach((inv) => { inv.path = remapPath(inv.path); });
    state.proofs.forEach((prf) => { prf.path = remapPath(prf.path); });
    state.payments.forEach((pay) => { pay.path = remapPath(pay.path); });
    if (newFolder !== state.folderPath) {
      state.folderPath = newFolder;
      $("folderInput").value = newFolder;
    }
    renderAll();

    const box = $("resultBox");
    box.innerHTML = `
      <div>
        <div><b>✅ 生成成功！共约 ${data.estimated_pages} 页</b>（合计 ¥${fmtMoney(data.totals.grand_total)}）</div>
        <div style="font-size:12px;margin-top:4px;">Word 路径：<code>${data.docx_path}</code></div>
        ${data.zip_path ? `<div style="font-size:12px;">压缩包：<code>${data.zip_path}</code></div>` : ""}
        ${data.rename_note ? `<div style="font-size:12px;color:#b45309;">提示：${data.rename_note}</div>` : ""}
      </div>
      <div class="result-actions">
        <button class="btn btn-primary" id="btnOpenDocx">📄 打开 Word 检查</button>
        <button class="btn btn-secondary" id="btnOpenDir">📂 打开文件夹</button>
      </div>
    `;
    box.classList.remove("hidden");

    $("btnOpenDocx").onclick = () => openSystemPath(data.docx_path);
    $("btnOpenDir").onclick = () => openSystemPath(data.final_folder);

    await loadConfig();
  } finally {
    btn.disabled = false;
    btn.textContent = "✨ 一键生成报销 Word 与规范目录";
  }
}

async function openSystemPath(p) {
  try {
    const res = await fetch("/api/open-path", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: p }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) {
      showAlert(`打开失败：${data.error || res.statusText}`, true);
    }
  } catch (err) {
    showAlert("无法连接本地服务，请确认黑色命令行窗口未关闭（可重新双击启动脚本）。", true);
  }
}

// Wire up events
$("btnPick").onclick = pickFolder;
$("btnScan").onclick = scanCurrentFolder;
$("btnNewBlank").onclick = createBlankFolder;
$("btnGenerate").onclick = generateAll;
$("btnSyncHistory").onclick = syncHistoryPresets;
$("btnCloseZoom").onclick = closeZoom;
$("modalBackdrop").onclick = closeZoom;
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeZoom();
});

$("fProjectPreset").onchange = () => {
  const idx = $("fProjectPreset").value;
  if (idx === "" || !state.config) return;
  const p = (state.config.projects || [])[Number(idx)];
  if (!p) return;
  $("fProjectShort").value = p.short_name || "";
  $("fProjectCard").value = p.card_no || "";
  $("fProjectFull").value = p.full_name || "";
};

["fName", "fStudentId", "fTeacher", "fLocation", "fLocationShort"].forEach((id) => {
  $(id).addEventListener("input", updateTotalsAndPreview);
});
["fDays", "fSubsidyRate"].forEach((id) => {
  $(id).addEventListener("input", () => {
    state.subsidyCustom = false;
    updateTotalsAndPreview();
  });
});
$("fSubsidyFormula").addEventListener("input", () => {
  const v = $("fSubsidyFormula").value.trim();
  state.subsidyCustom = v.length > 0;
  updateTotalsAndPreview();
});
$("fStartDate").addEventListener("change", () => {
  state.subsidyCustom = false;
  recalcDaysFromDates();
});
$("fEndDate").addEventListener("change", () => {
  state.subsidyCustom = false;
  recalcDaysFromDates();
});

$("fName").addEventListener("input", () => {
  const cur = $("fAccountNote").value;
  if (!cur || cur.startsWith("转账到")) {
    $("fAccountNote").value = `转账到${$("fName").value.trim()}个人账户`;
  }
});

loadConfig();
