(() => {
  const $ = HQYL.$;
  const COUNTRY_NAMES = { PH: "菲律宾", MY: "马来西亚", TH: "泰国", VN: "越南" };
  const CURRENCIES = { PH: "PHP", MY: "MYR", TH: "THB", VN: "VND" };
  const COUNTRY_CODES = Object.keys(COUNTRY_NAMES);
  let outputDir = "";
  let catalog = null;
  let catalogSequence = 0;
  let catalogLoading = false;
  let running = false;
  let latestResult = null;
  let runContext = null;
  let retryStoreIds = [];

  function selectedCountries() {
    return COUNTRY_CODES.filter((code) => $("lazadaCountry" + code).checked);
  }

  function selectedNames() {
    return Array.from(new Set($("lazadaStores").value.split(/[\r\n,，;；]+/).map((name) => name.trim()).filter(Boolean)));
  }

  function isSelectedScope() { return $("lazadaStoreScope").value === "selected"; }

  function currentCatalogKey() {
    return [HQYL.activeAccount("ziniao")?.id || "", $("lazadaMonth").value, selectedCountries().join(",")].join("|");
  }

  function previousMonth() {
    const now = new Date();
    const previous = new Date(now.getFullYear(), now.getMonth() - 1, 1);
    return `${previous.getFullYear()}-${String(previous.getMonth() + 1).padStart(2, "0")}`;
  }

  function updatePeriod() {
    const month = $("lazadaMonth").value;
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) {
      $("lazadaPeriod").textContent = "请选择统计月份";
      return;
    }
    const [year, number] = month.split("-").map(Number);
    const days = new Date(year, number, 0).getDate();
    $("lazadaPeriod").textContent = `${month}-01 至 ${month}-${String(days).padStart(2, "0")}`;
  }

  function updateStoreCount() {
    $("skuCount").textContent = isSelectedScope() ? String(selectedNames().length) : catalog ? String(catalog.stores.length) : "待刷新";
    $("lazadaStores").disabled = running || !isSelectedScope();
    $("lazadaStores").required = isSelectedScope();
    $("lazadaSelectedStores").hidden = !isSelectedScope();
  }

  function renderCountries(countries) {
    const enabled = new Set((countries || []).map((item) => item.code));
    COUNTRY_CODES.forEach((code) => {
      const input = $("lazadaCountry" + code);
      input.checked = !enabled.size || enabled.has(code);
      input.disabled = running || (enabled.size > 0 && !enabled.has(code));
      input.datasetSupported = !input.disabled;
    });
  }

  function renderOperators(info) {
    const select = $("lazadaDingtalkOperator");
    const previous = select.value;
    const names = Array.isArray(info.operator_names) ? info.operator_names : [];
    select.textContent = "";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = names.length ? "请选择钉钉操作人" : "请先在设置中配置钉钉用户";
    select.appendChild(placeholder);
    names.forEach((name) => {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      select.appendChild(option);
    });
    select.value = names.includes(previous) ? previous : info.default_dingtalk_operator_name || "";
    const status = $("lazadaDingtalkStatus");
    status.textContent = !info.dingtalk_configured
      ? "请先在设置中保存钉钉 AppKey 和 AppSecret。"
      : !names.length ? "钉钉应用已配置，请在设置中配置钉钉用户。"
      : "使用已保存的钉钉应用和所选操作人登记在线表及归档来源凭证。";
    status.classList.toggle("error-text", !info.dingtalk_configured || !names.length);
  }

  function payload(account) {
    return {
      account_id: account ? account.id : "",
      company: account?.extra?.company || "",
      dingtalk_operator_name: $("lazadaDingtalkOperator").value,
      username: account ? account.username : "",
      password: "",
      month: $("lazadaMonth").value,
      countries: selectedCountries(),
      store_scope: isSelectedScope() ? "selected" : "all_crossborder",
      store_names: isSelectedScope() ? selectedNames().join("\n") : "",
      store_ids: isSelectedScope() ? [...retryStoreIds] : [],
      max_concurrent_stores: $("lazadaConcurrent").value,
      browser_window_mode: $("lazadaWindowMode").value,
      client_path: $("lazadaClientPath").value,
      webdriver_path: $("lazadaDriverPath").value,
    };
  }

  function invalidateCatalog() {
    catalogSequence += 1;
    catalog = null;
    catalogLoading = false;
    $("lazadaCatalogStatus").textContent = "名单尚未刷新；开始任务时会重新核对当前账号可访问的全部跨境店铺。";
    $("lazadaCatalogBody").textContent = "";
    $("lazadaPendingList").textContent = "";
    $("lazadaPendingDetails").hidden = true;
    $("lazadaRefreshCatalogBtn").disabled = running;
    updateStoreCount();
  }

  function restoreRunScope(context) {
    if (context.month && context.account_id) runContext = { ...runContext, ...context };
    const previousKey = currentCatalogKey();
    if (/^\d{4}-(0[1-9]|1[0-2])$/.test(context.month || "")) $("lazadaMonth").value = context.month;
    if (Array.isArray(context.countries) && context.countries.some((code) => COUNTRY_CODES.includes(code))) {
      COUNTRY_CODES.forEach((code) => { $("lazadaCountry" + code).checked = context.countries.includes(code); });
    }
    if (previousKey !== currentCatalogKey()) {
      retryStoreIds = [];
      invalidateCatalog();
    }
    updatePeriod();
  }

  function appendCell(row, text) {
    const cell = document.createElement("td");
    cell.textContent = text;
    row.appendChild(cell);
    return cell;
  }

  function renderCatalog(result, fromTask = false) {
    const stores = Array.isArray(result.stores) ? result.stores : [];
    const pending = Array.isArray(result.pending) ? result.pending : [];
    const legacyRows = Array.isArray(result.legacy_unbound_rows) ? result.legacy_unbound_rows : [];
    catalog = { stores, pending };
    const counts = selectedCountries().map((code) => `${COUNTRY_NAMES[code]} ${result.counts?.[code] ?? stores.filter((store) => store.country === code).length}`);
    const prefix = result.preview ? "演示名单 · " : fromTask ? "本批次名单 · " : "";
    const scope = fromTask ? "名单按本批次执行账号的授权范围保存。" : "名单仅覆盖当前账号的授权范围。";
    const legacyNote = legacyRows.length ? `；旧表待核对 ${legacyRows.length} 行` : "";
    $("lazadaCatalogStatus").textContent = `${prefix}${counts.join(" / ")}；目录待核对 ${pending.length}${legacyNote}。${scope}`;
    const body = $("lazadaCatalogBody");
    body.textContent = "";
    stores.forEach((store) => {
      const row = document.createElement("tr");
      appendCell(row, store.store_name || store.name || "—");
      appendCell(row, COUNTRY_NAMES[store.country] || store.country || "待核对");
      body.appendChild(row);
    });
    const list = $("lazadaPendingList");
    list.textContent = "";
    pending.forEach((store) => {
      const item = document.createElement("li");
      item.textContent = `${store.store_name || store.name || store.store_id || "未识别店铺"}：${store.reason || store.message || "身份或站点需核对"}`;
      list.appendChild(item);
    });
    legacyRows.forEach((store) => {
      const item = document.createElement("li");
      item.textContent = `旧表第 ${store.row_number} 行 · ${store.store_name || "未识别店铺"}：${store.reason || "店铺身份需核对"}`;
      list.appendChild(item);
    });
    $("lazadaPendingDetails").hidden = pending.length + legacyRows.length === 0;
    updateStoreCount();
  }

  async function refreshCatalog() {
    if (running || catalogLoading) return;
    const account = HQYL.activeAccount("ziniao");
    if (!account) { HQYL.openAccountDialog("ziniao", refreshCatalog); return; }
    if (!selectedCountries().length) { HQYL.showToast("请至少选择一个国家"); return; }
    const key = currentCatalogKey();
    const sequence = ++catalogSequence;
    catalogLoading = true;
    $("lazadaRefreshCatalogBtn").disabled = true;
    $("lazadaCatalogStatus").textContent = "正在读取跨境店铺名单…";
    try {
      const result = await HQYL.api().get_lazada_withdrawal_catalog({ ...payload(account), store_scope: "all_crossborder", store_names: "", store_ids: [] });
      if (sequence !== catalogSequence || key !== currentCatalogKey()) return;
      if (!result.ok) throw new Error(result.error || "店铺名单读取失败");
      renderCatalog(result);
    } catch (error) {
      if (sequence !== catalogSequence || key !== currentCatalogKey()) return;
      catalog = null;
      $("lazadaCatalogBody").textContent = "";
      $("lazadaPendingList").textContent = "";
      $("lazadaPendingDetails").hidden = true;
      $("lazadaCatalogStatus").textContent = error.message || String(error);
      updateStoreCount();
    } finally {
      if (sequence === catalogSequence) {
        catalogLoading = false;
        $("lazadaRefreshCatalogBtn").disabled = running;
      }
    }
  }

  async function runStatistics() {
    if (running) return;
    const account = HQYL.activeAccount("ziniao");
    if (!account) { HQYL.openAccountDialog("ziniao", runStatistics); return; }
    const request = payload(account);
    if (!request.month || !request.countries.length) { HQYL.showToast("请选择统计月份和国家"); return; }
    if (request.store_scope === "selected" && !request.store_names) { HQYL.showToast("请输入需要补跑的店铺，每行一个"); return; }
    runContext = { ...request, countries: [...request.countries] };
    await HQYL.startTask(() => {
      HQYL.appendLog(`准备启动 Lazada跨境店铺提现统计：${request.month}，${request.countries.map((code) => COUNTRY_NAMES[code]).join("、")}`);
      return HQYL.api().start_lazada_withdrawal_statistics(request);
    });
  }

  async function refreshInfo(showMessage = true) {
    try {
      const result = await HQYL.api().get_lazada_withdrawal_statistics_info();
      if (!result.ok) throw new Error(result.error || "默认配置加载失败");
      renderCountries(result.countries || []);
      renderOperators(result);
      $("lazadaMonth").value = result.default_month || String(result.period?.start_date || "").slice(0, 7) || previousMonth();
      $("lazadaStoreScope").value = "all_crossborder";
      retryStoreIds = [];
      $("lazadaClientPath").value = result.client_path || "";
      $("lazadaDriverPath").value = result.webdriver_path || "";
      updatePeriod();
      invalidateCatalog();
      if (showMessage) HQYL.showToast("已恢复上个月、全部跨境店铺和运行路径");
    } catch (error) { HQYL.showToast(error.message || String(error)); }
  }

  async function choosePath(method, targetId, message) {
    try {
      const result = await HQYL.api()[method]();
      if (result.ok) $(targetId).value = result.path;
      else if (!result.cancelled) throw new Error(result.error || message);
    } catch (error) { HQYL.showToast(error.message || String(error)); }
  }

  async function openLocal(path) {
    try {
      const result = await HQYL.api().open_path(path);
      if (!result.ok) throw new Error(result.error || "打开本地目录失败");
    } catch (error) { HQYL.showToast(error.message || String(error)); }
  }

  function safeDingTalkUrl(value) {
    try {
      const url = new URL(value);
      return url.protocol === "https:" && !url.username && !url.password && (url.hostname === "dingtalk.com" || url.hostname.endsWith(".dingtalk.com")) ? url.href : "";
    } catch (_error) { return ""; }
  }

  function registered(store) { return store.sheet_write_status === "written"; }

  function statusText(store) {
    if (registered(store)) return store.no_data || store.status === "no_data" ? "已登记 · 无提现" : "已登记";
    if (store.sheet_write_status === "write_failed") return "登记失败，待补跑";
    if (store.evidence_complete === false && ["success", "partial_success", "no_data"].includes(store.status)) return "来源凭证不完整";
    return {
      running: "采集中", pending: "待处理", collecting: "采集中", archiving: "凭证归档中", registering: "登记中",
      success: "采集完成，尚未登记", no_data: "已确认无提现，尚未登记", partial_success: "部分完成，待补跑",
      no_matching_statement: "无匹配账单", page_unavailable: "页面未开放", unmatched_store: "未匹配店铺",
      need_manual_review: "需人工核对", failed: "失败，待补跑", evidence_failed: "凭证失败，待补跑",
      preview: "界面演示",
    }[store.status] || store.status || "待核对";
  }

  function retryableStores() {
    return (latestResult?.stores || []).filter((store) => !registered(store) && COUNTRY_CODES.includes(store.country) && (store.store_name || store.requested_store_name));
  }

  function updateRetryButton() {
    const count = retryableStores().length;
    $("lazadaRetryFailedBtn").disabled = running || !count || !runContext?.month || !runContext?.account_id || Boolean(latestResult?.preview || latestResult?.is_preview);
    $("lazadaRetryFailedBtn").textContent = count ? `补跑未完成店铺（${count}）` : "补跑未完成店铺";
  }

  function retryFailed() {
    if (running || !runContext) return;
    const account = HQYL.activeAccount("ziniao");
    if (!account || account.id !== runContext.account_id) { HQYL.showToast("请先切回原批次的紫鸟账号，再补跑未完成店铺"); return; }
    const stores = retryableStores();
    if (!stores.length) return;
    $("lazadaMonth").value = runContext.month;
    COUNTRY_CODES.forEach((code) => { $("lazadaCountry" + code).checked = stores.some((store) => store.country === code); });
    $("lazadaStoreScope").value = "selected";
    $("lazadaStores").value = Array.from(new Set(stores.map((store) => store.store_name || store.requested_store_name))).join("\n");
    retryStoreIds = Array.from(new Set(stores.map((store) => store.store_id).filter(Boolean)));
    // A partial ID list must not silently drop failed stores lacking a resolved ID.
    if (stores.some((store) => !store.store_id)) retryStoreIds = [];
    updatePeriod();
    invalidateCatalog();
    return runStatistics();
  }

  function renderResults(stores) {
    const body = $("lazadaResultBody");
    body.textContent = "";
    if (!Array.isArray(stores) || !stores.length) {
      const row = document.createElement("tr");
      appendCell(row, "没有店铺结果").colSpan = 8;
      body.appendChild(row);
      return;
    }
    stores.forEach((store) => {
      const row = document.createElement("tr");
      appendCell(row, store.store_name || store.requested_store_name || "—");
      appendCell(row, COUNTRY_NAMES[store.country] || store.country || "待核对");
      appendCell(row, store.amount == null || store.amount === "" ? "—" : `${store.amount} ${store.currency || CURRENCIES[store.country] || ""}`);
      appendCell(row, store.usd_total == null || store.usd_total === "" ? "—" : `${store.usd_total} USD`);
      appendCell(row, statusText(store));
      const evidenceCell = appendCell(row, "");
      if (store.evidence_dir) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary compact-btn";
        button.textContent = "本地截图";
        button.addEventListener("click", () => openLocal(store.evidence_dir));
        evidenceCell.appendChild(button);
      }
      const evidenceUrl = safeDingTalkUrl(store.evidence_url);
      if (evidenceUrl) {
        const link = document.createElement("a");
        link.href = evidenceUrl;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "钉盘凭证";
        evidenceCell.appendChild(link);
      }
      if (!store.evidence_dir && !evidenceUrl) evidenceCell.textContent = "未生成";
      appendCell(row, store.updated_at || store.finished_at || "—");
      const archiveNote = store.balance_page_unavailable ? "My Balance 未开放，未取得提现流水；" : "";
      appendCell(row, archiveNote + (store.message || store.sheet_write_reason || "—"));
      body.appendChild(row);
    });
  }

  const page = {
    key: "lazada_withdrawal_statistics",
    taskKey: "lazada_withdrawal_statistics",
    title: "Lazada跨境店铺提现统计",
    async init(info) {
      outputDir = (info.settings || {}).output_dir || "";
      await refreshInfo(false);
      $("lazadaWithdrawalForm").addEventListener("submit", (event) => { event.preventDefault(); return runStatistics(); });
      $("lazadaStores").addEventListener("input", () => { retryStoreIds = []; updateStoreCount(); });
      $("lazadaStoreScope").addEventListener("change", () => { retryStoreIds = []; updateStoreCount(); });
      $("lazadaMonth").addEventListener("change", () => { retryStoreIds = []; updatePeriod(); invalidateCatalog(); });
      COUNTRY_CODES.forEach((code) => $("lazadaCountry" + code).addEventListener("change", () => { retryStoreIds = []; invalidateCatalog(); }));
      $("lazadaRefreshBtn").addEventListener("click", () => refreshInfo(true));
      $("lazadaRefreshCatalogBtn").addEventListener("click", refreshCatalog);
      $("lazadaRetryFailedBtn").addEventListener("click", retryFailed);
      $("chooseClientPathBtn").addEventListener("click", () => choosePath("choose_client_path", "lazadaClientPath", "选择客户端失败"));
      $("chooseDriverPathBtn").addEventListener("click", () => choosePath("choose_driver_path", "lazadaDriverPath", "选择驱动目录失败"));
      $("lazadaOpenOutputBtn").addEventListener("click", () => HQYL.openOutput(outputDir));
      updateStoreCount();
      updateRetryButton();
    },
    onAccountsChanged() { retryStoreIds = []; invalidateCatalog(); updateRetryButton(); },
    onTaskUpdate(task) {
      if (task.status === "running" || task.status === "pending") page.setRunning(true);
      restoreRunScope(task.context || {});
      if (task.result?.stores) page.applyResult(task.result);
    },
    setRunning(value) {
      running = value;
      ["lazadaRunBtn", "lazadaRefreshBtn", "lazadaDingtalkOperator", "lazadaMonth", "lazadaStoreScope", "lazadaConcurrent", "lazadaWindowMode", "chooseClientPathBtn", "chooseDriverPathBtn"].forEach((id) => { $(id).disabled = running; });
      COUNTRY_CODES.forEach((code) => { const input = $("lazadaCountry" + code); input.disabled = running || input.datasetSupported === false; });
      $("lazadaRefreshCatalogBtn").disabled = running || catalogLoading;
      updateStoreCount();
      updateRetryButton();
    },
    resetResult() {
      latestResult = null;
      $("matchedCount").textContent = "0";
      $("recordCount").textContent = "0";
      $("failedCount").textContent = "等待采集和登记";
      $("lazadaOpenOutputBtn").disabled = true;
      renderResults([]);
      updateStoreCount();
      updateRetryButton();
    },
    applyResult(result) {
      latestResult = result;
      restoreRunScope(result);
      const stores = Array.isArray(result.stores) ? result.stores : [];
      const pending = Array.isArray(result.pending) ? result.pending : [];
      const legacyRows = Array.isArray(result.legacy_unbound_rows) ? result.legacy_unbound_rows : [];
      const written = stores.filter(registered).length;
      const unavailable = stores.filter((store) => store.balance_page_unavailable || store.status === "page_unavailable").length;
      $("matchedCount").textContent = String(result.matched_store_count ?? stores.length);
      $("recordCount").textContent = String(written);
      $("failedCount").textContent = result.preview || result.is_preview ? "界面演示，未登记真实数据" : `已登记 ${written} / 未完成 ${stores.length - written} / 目录待核对 ${pending.length} / 旧表待核对 ${legacyRows.length} 行 / My Balance 未开放 ${unavailable}`;
      outputDir = result.output_dir || outputDir;
      $("outputFile").textContent = result.output_file ? "结果已生成" : "未生成";
      $("lazadaOpenOutputBtn").disabled = !outputDir;
      // A late preview response must not replace the actual batch disposition.
      catalogSequence += 1;
      catalogLoading = false;
      $("lazadaRefreshCatalogBtn").disabled = running;
      renderCatalog({ ...result, stores, pending }, true);
      renderResults(stores);
      updateRetryButton();
    },
  };
  HQYL.boot(page);
})();
