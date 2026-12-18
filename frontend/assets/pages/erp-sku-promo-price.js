(() => {
  const $ = HQYL.$;
  const RESULT_PAGE_SIZE = 50;
  const PREVIEW_LIMIT = 500;
  const LAST_GROUP_STORAGE_KEY = "hqyl_erp_promo_last_group_id";
  const DEFAULT_GROUP_NAME = "余瑶怡组";

  const STATES = {
    matched: { label: "已匹配", className: "success" },
    not_found: { label: "未找到", className: "no_data" },
    no_price: { label: "无促销价", className: "failed" },
    failed: { label: "查询失败", className: "failed" },
    not_run: { label: "未执行", className: "failed" },
  };
  const STATUS_LABELS = {
    normal_only: "仅正常在售",
    normal_with_sold_out: "正常在售 + 已售完",
    all_active: "全部未归档（含下架）",
  };
  const MATCH_LABELS = {
    fuzzy: "变体 SKU 模糊匹配（含组合品）",
    exact: "变体 SKU 精确匹配",
  };
  const TIE_LABELS = {
    lowest: "按变体记录条数取众数 / 并列取最低价",
    highest: "按变体记录条数取众数 / 并列取最高价",
  };

  let outputDir = "";
  let resultOutputDir = "";
  let outputFile = "";
  let allGroups = [];
  let resultRows = [];
  let resultPage = 1;
  let running = false;
  let inspecting = false;
  let preparing = false;
  let loadingGroups = false;
  let inspectedPath = "";
  let restoredTaskId = "";
  let progressCompleted = 0;
  let progressTotal = 0;

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
  }

  function syncRuleBanner() {
    $("ruleStatus").textContent = STATUS_LABELS[$("statusScope").value] || STATUS_LABELS.normal_only;
    $("ruleMatch").textContent = MATCH_LABELS[$("matchMode").value] || MATCH_LABELS.fuzzy;
    $("ruleTie").textContent = TIE_LABELS[$("tieBreak").value] || TIE_LABELS.lowest;
  }

  function updateControls() {
    const busy = running || inspecting || preparing;
    [
      "runBtn", "skuText", "sourceFile", "chooseFileBtn", "inspectFileBtn",
      "groupSearch", "statusScope", "matchMode", "tieBreak", "countries",
      "outputDir", "chooseDirBtn",
    ].forEach((id) => { $(id).disabled = busy; });
    $("sheetName").disabled = busy || !$("sheetName").value;
    $("groupSelect").disabled = busy || loadingGroups || !allGroups.length;
    $("refreshGroupsBtn").disabled = busy || loadingGroups;
    $("refreshGroupsBtn").textContent = loadingGroups ? "加载中…" : "刷新";
    $("runBtn").textContent = running ? "正在查询…" : inspecting || preparing ? "正在准备…" : "查询并导出";
  }

  function renderGroupOptions(preferredId) {
    const keyword = $("groupSearch").value.trim().toLowerCase();
    const currentVal = preferredId !== undefined && preferredId !== null && String(preferredId) !== ""
      ? String(preferredId)
      : $("groupSelect").value;
    const filtered = keyword
      ? allGroups.filter((g) => String(g.group_name || "").toLowerCase().includes(keyword) || String(g.group_id) === keyword)
      : allGroups;

    if (!filtered.length) {
      $("groupSelect").innerHTML = `<option value="">${allGroups.length ? "无匹配店铺组" : "暂无可用店铺组"}</option>`;
      $("groupHint").textContent = allGroups.length ? `共 ${allGroups.length} 个店铺组，当前关键字无匹配。` : "未读取到店铺组，请点击刷新重试。";
      updateControls();
      return;
    }

    $("groupSelect").innerHTML = filtered.map((g) => {
      const regionsText = Array.isArray(g.regions) && g.regions.length ? ` · ${g.regions.join("/")}` : "";
      const label = `${g.group_name}（${g.shop_count} 店${regionsText}）`;
      return `<option value="${escapeHtml(g.group_id)}">${escapeHtml(label)}</option>`;
    }).join("");

    const validIds = new Set(filtered.map((g) => String(g.group_id)));
    if (currentVal && validIds.has(currentVal)) {
      $("groupSelect").value = currentVal;
    } else {
      const preferred = filtered.find((g) => g.group_name === DEFAULT_GROUP_NAME) || filtered[0];
      $("groupSelect").value = String(preferred.group_id);
    }

    const selected = allGroups.find((g) => String(g.group_id) === $("groupSelect").value);
    if (selected) {
      const regionsText = Array.isArray(selected.regions) && selected.regions.length ? selected.regions.join("/") : "未标注";
      $("groupHint").textContent = `已加载 ${allGroups.length} 个店铺组；当前选中「${selected.group_name}」（ID ${selected.group_id}，${selected.shop_count} 家店铺，站点 ${regionsText}）。`;
    }
    updateControls();
  }

  async function loadShopGroups(preferredId) {
    if (loadingGroups) return;
    loadingGroups = true;
    updateControls();
    $("groupHint").textContent = "正在从 ERP 读取店铺组列表…";
    try {
      const result = await HQYL.api().list_erp_shop_groups();
      if (!result || !result.ok) throw new Error(result?.error || "读取店铺组失败");
      allGroups = Array.isArray(result.groups) ? result.groups : [];
      let savedId = "";
      try { savedId = window.localStorage.getItem(LAST_GROUP_STORAGE_KEY) || ""; } catch (_err) { /* ignore */ }
      renderGroupOptions(preferredId || savedId);
    } catch (error) {
      allGroups = [];
      $("groupSelect").innerHTML = '<option value="">加载店铺组失败</option>';
      $("groupHint").textContent = error.message || String(error);
      HQYL.showToast(error.message || String(error));
    } finally {
      loadingGroups = false;
      updateControls();
    }
  }

  function setSheets(sheets, selected) {
    const names = Array.isArray(sheets) ? sheets.filter((name) => typeof name === "string" && name) : [];
    $("sheetName").innerHTML = names.length
      ? names.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("")
      : '<option value="">请选择工作表</option>';
    if (names.includes(selected)) $("sheetName").value = selected;
    updateControls();
  }

  function applyInspection(result, sourcePath) {
    if (!result.ok) throw new Error(result.error || "读取工作表失败");
    if (!Array.isArray(result.sheets) || !result.sheets.length) throw new Error("Excel 中没有可读取的工作表");
    const previousSheet = $("sheetName").value;
    setSheets(result.sheets, result.sheets.includes(previousSheet) ? previousSheet : result.sheet_name);
    inspectedPath = sourcePath;
    const warnings = Array.isArray(result.warnings) ? result.warnings.filter(Boolean).map(String) : [];
    const countPart = Number(result.sku_count) > 0 ? `（默认表识别到 ${result.sku_count} 个不同 SKU）` : "";
    $("sourceFileHint").textContent = `已读取 ${result.sheets.length} 个工作表${countPart}。${warnings.length ? ` ${warnings.join("；")}` : ""}`;
  }

  async function inspectSource() {
    if (running || inspecting) return false;
    const sourcePath = $("sourceFile").value.trim();
    if (!sourcePath) { HQYL.showToast("请先选择或输入来源 Excel 路径"); $("sourceFile").focus(); return false; }
    inspecting = true;
    updateControls();
    $("sourceFileHint").textContent = "正在读取工作表…";
    try {
      applyInspection(await HQYL.api().inspect_erp_promo_sku_file(sourcePath), sourcePath);
      return true;
    } catch (error) {
      inspectedPath = "";
      setSheets([], "");
      $("sourceFileHint").textContent = error.message || String(error);
      HQYL.showToast(error.message || String(error));
      return false;
    } finally {
      inspecting = false;
      updateControls();
    }
  }

  async function chooseSource() {
    if (running || inspecting || preparing) return;
    inspecting = true;
    updateControls();
    try {
      const result = await HQYL.api().choose_erp_promo_sku_file();
      if (result.cancelled) return;
      if (!result.ok) throw new Error(result.error || "选择 Excel 失败");
      $("sourceFile").value = result.path || "";
      inspectedPath = "";
      setSheets([], "");
      applyInspection(result, $("sourceFile").value.trim());
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    } finally {
      inspecting = false;
      updateControls();
    }
  }

  async function chooseOutputDir() {
    try {
      const result = await HQYL.api().choose_output_dir($("outputDir").value.trim() || outputDir);
      if (result.ok) { outputDir = result.path; $("outputDir").value = result.path; }
      else if (!result.cancelled) HQYL.showToast(result.error || "选择目录失败");
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  function setProgress(completed, total, message) {
    progressTotal = Math.max(0, Number(total) || 0);
    progressCompleted = Math.min(progressTotal, Math.max(0, Number(completed) || 0));
    const percent = progressTotal ? Math.min(progressCompleted < progressTotal ? 99 : 100, Math.round(progressCompleted / progressTotal * 100)) : 0;
    $("progressCount").textContent = `${progressCompleted} / ${progressTotal}`;
    $("queryProgressBar").style.width = `${percent}%`;
    $("queryProgress").setAttribute("aria-valuenow", String(percent));
    $("queryProgress").setAttribute("aria-valuetext", `已处理 ${progressCompleted} / ${progressTotal} 个 SKU`);
    $("progressText").textContent = message;
  }

  function buildRequest() {
    const request = {
      group_id: $("groupSelect").value,
      status_scope: $("statusScope").value || "normal_only",
      match_mode: $("matchMode").value || "fuzzy",
      tie_break: $("tieBreak").value || "lowest",
      output_dir: $("outputDir").value.trim() || outputDir,
    };
    const skuText = $("skuText").value.trim();
    const sourcePath = $("sourceFile").value.trim();
    if (skuText) request.sku_text = skuText;
    if (sourcePath) {
      request.source_file = sourcePath;
      request.sheet_name = $("sheetName").value;
    }
    if ($("countries").value.trim()) request.countries = $("countries").value.trim();
    return request;
  }

  async function runQuery() {
    if (running || inspecting || preparing) return;
    const skuText = $("skuText").value.trim();
    const sourcePath = $("sourceFile").value.trim();
    if (skuText && sourcePath) { HQYL.showToast("手动输入 SKU 与来源 Excel 只能二选一"); return; }
    if (!skuText && !sourcePath) { HQYL.showToast("请输入 SKU 或选择来源 Excel"); $("skuText").focus(); return; }
    if (!$("groupSelect").value) { HQYL.showToast("请先选择店铺组"); $("groupSelect").focus(); return; }
    preparing = true;
    updateControls();
    try {
      if (sourcePath) {
        if (inspectedPath !== sourcePath && !await inspectSource()) return;
        if (!$("sheetName").value) { HQYL.showToast("请选择需要处理的工作表"); return; }
      }
      const request = buildRequest();
      if (!request.output_dir) { HQYL.showToast("请选择输出目录"); return; }
      outputDir = request.output_dir;
      try { window.localStorage.setItem(LAST_GROUP_STORAGE_KEY, String(request.group_id)); } catch (_err) { /* ignore */ }
      const selectedGroup = allGroups.find((g) => String(g.group_id) === String(request.group_id));
      const groupLabel = selectedGroup ? selectedGroup.group_name : `ID ${request.group_id}`;
      const task = await HQYL.startTask(() => {
        HQYL.appendLog(`准备查询：店铺组「${groupLabel}」，${sourcePath ? `${sourcePath} / ${request.sheet_name}` : "手动输入 SKU"}；${STATUS_LABELS[request.status_scope]} / ${MATCH_LABELS[request.match_mode]} / ${TIE_LABELS[request.tie_break]}。`);
        return HQYL.api().start_erp_sku_promo_price(request);
      });
      if (!task) setProgress(progressCompleted, progressTotal, "任务启动失败，请查看运行日志后重试");
    } finally {
      preparing = false;
      updateControls();
    }
  }

  function renderResultPage() {
    const pageCount = Math.max(1, Math.ceil(resultRows.length / RESULT_PAGE_SIZE));
    resultPage = Math.max(1, Math.min(resultPage, pageCount));
    const displayText = (value) => (value === null || value === undefined || value === "" ? "—" : String(value));
    $("resultTableBody").innerHTML = resultRows.slice((resultPage - 1) * RESULT_PAGE_SIZE, resultPage * RESULT_PAGE_SIZE).map((row) => {
      const status = STATES[row.status] || { label: "未知状态", className: "" };
      const priceText = row.promo_price === null || row.promo_price === undefined ? "—" : Number(row.promo_price).toFixed(2);
      const countsText = row.total_count ? `${row.mode_count || 0} / ${row.total_count}` : "0 / 0";
      const tiedText = row.is_tied ? "是" : "否";
      const cell = (value) => {
        const text = displayText(value);
        return `<td title="${escapeHtml(text === "—" ? "" : text)}">${escapeHtml(text)}</td>`;
      };
      return `<tr>${cell(row.sku)}${cell(priceText)}${cell(row.currency)}${cell(countsText)}${cell(tiedText)}${cell(row.top5_dist)}<td><span class="collection-state ${status.className}">${status.label}</span></td>${cell(row.message)}</tr>`;
    }).join("");
    $("resultEmpty").hidden = resultRows.length > 0;
    $("resultPrevBtn").disabled = resultPage <= 1;
    $("resultNextBtn").disabled = resultPage >= pageCount;
    $("resultPageText").textContent = `第 ${resultPage} / ${pageCount} 页`;
  }

  function restoreInputs(context) {
    if (context.status_scope && STATUS_LABELS[context.status_scope]) $("statusScope").value = context.status_scope;
    if (context.match_mode && MATCH_LABELS[context.match_mode]) $("matchMode").value = context.match_mode;
    if (context.tie_break && TIE_LABELS[context.tie_break]) $("tieBreak").value = context.tie_break;
    syncRuleBanner();
    if (context.group_id && allGroups.length) renderGroupOptions(context.group_id);
    if (context.source_file) {
      const changed = $("sourceFile").value.trim() !== context.source_file;
      $("sourceFile").value = context.source_file;
      if (context.sheet_name) {
        const available = Array.from($("sheetName").options).some((opt) => opt.value === context.sheet_name);
        if (changed || !available) setSheets([context.sheet_name], context.sheet_name);
        else $("sheetName").value = context.sheet_name;
      }
    }
    if (Array.isArray(context.countries)) $("countries").value = context.countries.join(",");
    if (context.output_dir) { outputDir = context.output_dir; $("outputDir").value = outputDir; }
  }

  const page = {
    key: "erp_sku_promo_price",
    taskKey: "erp_sku_promo_price",
    title: "ERP SKU 促销价查询",
    async init(info) {
      outputDir = info.settings?.output_dir || "";
      $("outputDir").value = outputDir;
      syncRuleBanner();
      $("promoForm").addEventListener("submit", (event) => { event.preventDefault(); return runQuery(); });
      $("sourceFile").addEventListener("input", () => { inspectedPath = ""; setSheets([], ""); $("sourceFileHint").textContent = "路径已更新，请点击读取工作表列表。"; });
      $("chooseFileBtn").addEventListener("click", chooseSource);
      $("inspectFileBtn").addEventListener("click", inspectSource);
      $("groupSearch").addEventListener("input", () => renderGroupOptions());
      $("groupSelect").addEventListener("change", () => {
        const selected = allGroups.find((g) => String(g.group_id) === $("groupSelect").value);
        if (selected) {
          const regionsText = Array.isArray(selected.regions) && selected.regions.length ? selected.regions.join("/") : "未标注";
          $("groupHint").textContent = `当前选中「${selected.group_name}」（ID ${selected.group_id}，${selected.shop_count} 家店铺，站点 ${regionsText}）。`;
          try { window.localStorage.setItem(LAST_GROUP_STORAGE_KEY, String(selected.group_id)); } catch (_err) { /* ignore */ }
        }
      });
      $("refreshGroupsBtn").addEventListener("click", () => loadShopGroups($("groupSelect").value));
      ["statusScope", "matchMode", "tieBreak"].forEach((id) => $(id).addEventListener("change", syncRuleBanner));
      $("chooseDirBtn").addEventListener("click", chooseOutputDir);
      $("openOutputBtn").addEventListener("click", () => HQYL.openOutput(outputFile || resultOutputDir));
      $("openFileBtn").addEventListener("click", async () => {
        if (!outputFile) return;
        try { const result = await HQYL.api().open_path(outputFile); if (!result.ok) HQYL.showToast(result.error || "打开 Excel 失败"); }
        catch (error) { HQYL.showToast(error.message || String(error)); }
      });
      $("resultPrevBtn").addEventListener("click", () => { resultPage -= 1; renderResultPage(); });
      $("resultNextBtn").addEventListener("click", () => { resultPage += 1; renderResultPage(); });
      updateControls();
      await loadShopGroups();
    },
    setRunning(value) { running = value; updateControls(); },
    resetResult() {
      outputFile = "";
      resultOutputDir = "";
      resultRows = [];
      resultPage = 1;
      $("queryResult").hidden = true;
      $("previewNotice").hidden = true;
      $("failureNotice").hidden = true;
      $("openOutputBtn").disabled = true;
      $("openFileBtn").disabled = true;
      $("skuCount").textContent = "0";
      $("sourceRowsText").textContent = "正在读取输入";
      $("matchedCount").textContent = "0 / 0";
      $("unmatchedCount").textContent = "0 / 0 / 0";
      $("outputFile").textContent = "未生成";
      setProgress(0, 0, "正在准备查询，请稍候…");
      updateControls();
    },
    onTaskUpdate(task) {
      if (task.id && task.id !== restoredTaskId) {
        restoredTaskId = task.id;
        restoreInputs({ ...(task.result || {}), ...(task.context || {}) });
      }
      let completed = progressCompleted;
      let total = Number(task.context?.sku_count || progressTotal);
      if (task.result) {
        total = Number(task.result.sku_count || total);
        completed = Number(task.result.confirmed_count ?? total);
      } else {
        for (const line of (task.logs || []).slice().reverse()) {
          const match = String(line).match(/\[ERP促销价进度\s+(\d+)\/(\d+)\]/);
          if (match) { completed = Number(match[1]); total = Number(match[2]); break; }
        }
      }
      if (task.status === "running" || task.status === "pending") {
        if (total) $("skuCount").textContent = String(total);
        setProgress(completed, total, completed ? "正在分批查询 ERP 变体促销价…" : "正在连接 ERP 只读库并解析店铺组…");
      } else if (task.status === "failed") {
        setProgress(completed, total, task.result?.completion_message || "任务失败，请查看运行日志后重试");
      }
    },
    applyResult(result) {
      outputFile = result.output_file || "";
      resultOutputDir = result.run_dir || result.output_dir || "";
      const allRows = Array.isArray(result.rows) ? result.rows : [];
      resultRows = allRows.slice(0, PREVIEW_LIMIT);
      resultPage = 1;
      const total = Number(result.sku_count ?? resultRows.length);
      const matched = Number(result.matched_count || 0);
      const tied = Number(result.tied_count || 0);
      const notFound = Number(result.not_found_count || 0);
      const noPrice = Number(result.no_price_count || 0);
      const failed = Number(result.failed_count || 0) + Number(result.not_run_count || 0);
      const confirmed = Number(result.confirmed_count ?? (matched + notFound + noPrice));
      const incomplete = result.is_complete === false || failed > 0;

      $("taskBadge").className = `status-pill ${incomplete ? "failed" : "success"}`;
      $("taskBadge").textContent = incomplete ? "结果不完整" : "已完成";
      $("statusText").textContent = result.completion_message || (incomplete ? "存在未完成项" : "全部查询完成");
      $("skuCount").textContent = String(total);
      $("sourceRowsText").textContent = result.source_file
        ? `来源 ${result.sheet_name || "所选工作表"} · ${Number(result.total_rows ?? total)} 行`
        : "手动输入 SKU";
      $("matchedCount").textContent = `${matched} / ${tied}`;
      $("matchedCardHint").textContent = `${result.group_name || "所选店铺组"}（${Number(result.shop_count || 0)} 店，明细 ${Number(result.detail_count || 0)} 条）`;
      $("unmatchedCount").textContent = `${notFound} / ${noPrice} / ${failed}`;
      $("outputFile").textContent = outputFile || (result.is_preview ? "演示模式，不生成文件" : "未生成");
      $("openOutputBtn").disabled = result.is_preview || (!outputFile && !resultOutputDir);
      $("openFileBtn").disabled = result.is_preview || !outputFile;
      $("queryResult").hidden = false;
      $("previewNotice").hidden = !result.is_preview;
      $("failureNotice").hidden = !incomplete;
      $("failureNotice").textContent = `已处理 ${confirmed} / ${total} 个 SKU，存在 ${failed} 个失败/未执行项；失败项不会被当作未找到，请查看日志后重试。`;
      $("resultSummary").textContent = `店铺组「${result.group_name || ""}」（${Number(result.shop_count || 0)} 店），共查询 ${total} 个 SKU：命中 ${matched}（并列取价 ${tied}），未找到 ${notFound}，无促销价 ${noPrice}，失败 ${failed}，明细共 ${Number(result.detail_count || 0)} 条。${outputFile ? "完整结果见 Excel。" : ""}`;
      $("resultLimitNote").textContent = result.preview_limited || allRows.length > PREVIEW_LIMIT
        ? `预览前 ${resultRows.length} 个 SKU，完整内容见 Excel`
        : `共 ${resultRows.length} 条，每页 ${RESULT_PAGE_SIZE} 条`;
      setProgress(confirmed, total, incomplete ? (result.completion_message || "结果不完整") : result.is_preview ? "界面演示已完成，未连接 ERP" : "全部 SKU 查询并导出完成");
      renderResultPage();
      updateControls();
    },
  };

  HQYL.boot(page);
})();
