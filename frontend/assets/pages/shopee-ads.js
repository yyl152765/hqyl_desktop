(() => {
  const $ = HQYL.$;
  let outputDir = "";
  let activeTaskId = "";
  let taskRunning = false;
  let stopRequested = false;
  let catalog = [];
  let catalogLoaded = false;
  let catalogLoading = false;
  let catalogError = "";
  let catalogRevision = 0;
  let activeAccountId = "";
  const selectedAmounts = new Map();
  const budgetDaysBySite = new Map();

  const usesCatalog = () => $("shopeeAdsStoreSource").value === "catalog";
  const customAmount = () => $("shopeeAdsMode").value === "custom";
  const usesBudgetDays = () => $("shopeeAdsMode").value === "sheet" && budgetDaysBySite.has($("shopeeAdsSite").value);

  function updateBudgetField() {
    const visible = usesBudgetDays();
    $("shopeeAdsBudgetField").hidden = !visible;
    $("shopeeAdsStoreSourceField").classList.toggle("store-field", !visible);
    const input = $("shopeeAdsBudgetDays");
    input.disabled = taskRunning || !visible;
    if (visible) input.value = budgetDaysBySite.get($("shopeeAdsSite").value);
  }

  function validateBudgetDays() {
    if (!usesBudgetDays()) return true;
    const input = $("shopeeAdsBudgetDays");
    const days = Number(input.value);
    if (/^\d+$/.test(input.value) && Number.isSafeInteger(days) && days > 0) return true;
    HQYL.showToast("预算天数请输入正整数");
    input.focus();
    return false;
  }

  function updateStopButton() {
    const button = $("shopeeAdsStopBtn");
    if (!button) return;
    if (taskRunning && stopRequested) {
      button.disabled = true;
      button.textContent = "正在停止...";
      return;
    }
    button.disabled = !(taskRunning && (activeTaskId || HQYL.state.taskId));
    button.textContent = "停止运行";
  }

  function storeCount() {
    if (usesCatalog()) return selectedAmounts.size;
    return $("shopeeAdsStores").value.split(/\r?\n/).filter((line) => line.trim()).length;
  }

  function updateStoreCount() {
    $("skuCount").textContent = String(storeCount());
  }

  function updateStoreInputHint() {
    $("storeInputHint").textContent = customAmount() ? "每行一个：店铺名称 金额" : "每行一个店铺名称";
  }

  function updatePickerStatus(visibleCount) {
    const total = selectedAmounts.size;
    const invalidAmounts = customAmount()
      ? [...selectedAmounts.values()].filter((amount) => !/^\d+(?:\.\d+)?$/.test(amount) || Number(amount) <= 0).length
      : 0;
    $("shopeeAdsRunBtn").disabled = taskRunning || (usesCatalog() && (!total || invalidAmounts > 0 || catalogLoading));
    $("shopeeAdsListStoresBtn").disabled = taskRunning || catalogLoading;
    $("shopeeAdsStoreSearch").disabled = taskRunning || !catalogLoaded;
    $("shopeeAdsListStoresBtn").textContent = catalogLoading ? "正在加载…" : catalogLoaded ? "刷新店铺" : "加载店铺";
    const summary = $("shopeeAdsStoreSummary");
    if (catalogLoading) summary.textContent = "正在读取当前紫鸟账号的店铺…";
    else if (catalogError) summary.textContent = catalogError;
    else if (!catalogLoaded) summary.textContent = "加载当前站点的店铺后，勾选本次要充值的店铺。";
    else if (!catalog.length) summary.textContent = "当前账号下没有可选的本站点 Shopee 店铺。";
    else {
      const matches = visibleCount ?? $("shopeeAdsStoreList").childElementCount;
      const amountHint = invalidAmounts ? `，其中 ${invalidAmounts} 家需要填写有效金额` : "";
      summary.textContent = `显示 ${matches} / ${catalog.length} 家，已选 ${total} 家${amountHint}`;
    }
    updateStoreCount();
  }

  function renderPicker() {
    const query = $("shopeeAdsStoreSearch").value.trim().toLowerCase();
    const visibleStores = catalog.filter((store) => `${store.store_name} ${store.store_id}`.toLowerCase().includes(query));
    const list = $("shopeeAdsStoreList");
    const rows = visibleStores.map((store) => {
      const row = document.createElement("div");
      row.className = "ads-store-option";
      const label = document.createElement("label");
      label.className = "checkbox-field";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = selectedAmounts.has(store.store_id);
      checkbox.disabled = taskRunning;
      const name = document.createElement("span");
      name.textContent = `${store.store_name} · ${store.store_id}`;
      label.append(checkbox, name);
      row.appendChild(label);
      const amount = document.createElement("input");
      amount.type = "number";
      amount.min = "0";
      amount.step = "any";
      amount.placeholder = "充值金额";
      amount.setAttribute("aria-label", `${store.store_name}充值金额`);
      amount.value = selectedAmounts.get(store.store_id) || "";
      amount.hidden = !customAmount() || !checkbox.checked;
      amount.disabled = taskRunning || amount.hidden;
      amount.addEventListener("input", () => {
        selectedAmounts.set(store.store_id, amount.value);
        updatePickerStatus(visibleStores.length);
      });
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) selectedAmounts.set(store.store_id, amount.value);
        else selectedAmounts.delete(store.store_id);
        amount.hidden = !customAmount() || !checkbox.checked;
        amount.disabled = amount.hidden;
        updatePickerStatus(visibleStores.length);
      });
      row.appendChild(amount);
      return row;
    });
    list.replaceChildren(...rows);
    list.hidden = !visibleStores.length;
    updatePickerStatus(visibleStores.length);
  }

  function resetPicker() {
    catalogRevision++;
    catalog = [];
    catalogLoaded = false;
    catalogLoading = false;
    catalogError = "";
    selectedAmounts.clear();
    $("shopeeAdsStoreSearch").value = "";
    renderPicker();
  }

  function updateStoreSource() {
    $("shopeeAdsManualStores").hidden = usesCatalog();
    $("shopeeAdsStorePicker").hidden = !usesCatalog();
    updatePickerStatus();
  }

  async function loadStores() {
    if (taskRunning || catalogLoading || !usesCatalog()) return;
    const account = HQYL.activeAccount("ziniao");
    if (!account) {
      HQYL.openAccountDialog("ziniao", loadStores);
      return;
    }
    resetPicker();
    const revision = catalogRevision;
    catalogLoading = true;
    updatePickerStatus();
    try {
      const result = await HQYL.api().list_shopee_ads_stores(browserRequest(account));
      if (revision !== catalogRevision) return;
      if (!result.ok) throw new Error(result.error || "加载店铺失败");
      catalog = result.stores || [];
      catalogLoaded = true;
    } catch (error) {
      if (revision !== catalogRevision) return;
      catalogError = error.message || String(error);
    } finally {
      if (revision === catalogRevision) {
        catalogLoading = false;
        renderPicker();
      }
    }
  }

  function renderSites(sites) {
    const previousSite = $("shopeeAdsSite").value;
    $("shopeeAdsSite").textContent = "";
    sites.forEach((site) => {
      const option = document.createElement("option");
      option.value = site.code;
      option.textContent = `${site.name}（${site.label}）`;
      $("shopeeAdsSite").appendChild(option);
    });
    if (sites.some((site) => site.code === previousSite)) $("shopeeAdsSite").value = previousSite;
    if (previousSite && previousSite !== $("shopeeAdsSite").value) resetPicker();
  }

  function browserRequest(account) {
    return {
      account_id: account ? account.id : "",
      site_code: $("shopeeAdsSite").value,
      client_path: $("shopeeAdsClientPath").value,
      webdriver_path: $("shopeeAdsDriverPath").value,
    };
  }

  function payload(account) {
    const selectedStores = catalog
      .filter((store) => selectedAmounts.has(store.store_id))
      .map((store) => ({ ...store, amount: selectedAmounts.get(store.store_id) }));
    const catalogInput = usesCatalog() ? {
      selected_stores: selectedStores,
      store_names: selectedStores.map((store) => store.store_name),
      custom_recharge_items: customAmount() ? selectedStores : [],
    } : { store_names: $("shopeeAdsStores").value };
    return {
      ...browserRequest(account),
      company: account?.extra?.company || "",
      username: account ? account.username : "",
      password: "",
      recharge_mode: $("shopeeAdsMode").value,
      ...(usesBudgetDays() ? { budget_days: Number($("shopeeAdsBudgetDays").value) } : {}),
      ...catalogInput,
      max_concurrent_stores: $("shopeeAdsConcurrent").value,
      payment_wait_seconds: $("shopeeAdsPaymentWait").value,
      payment_card_type: $("shopeeAdsPaymentCardType").value,
      sms_verification_required: $("shopeeAdsSmsMode").value === "required",
      browser_window_mode: $("shopeeAdsWindowMode").value,
      sync_database: $("shopeeAdsSyncDb").checked,
    };
  }

  async function runRecharge() {
    if ($("shopeeAdsRunBtn").disabled || !validateBudgetDays()) return;
    const account = HQYL.activeAccount("ziniao");
    if (!account) {
      HQYL.openAccountDialog("ziniao", runRecharge);
      return;
    }
    await HQYL.startTask(() => {
      HQYL.appendLog("准备启动 Shopee 广告充值");
      return HQYL.api().start_shopee_ads_recharge(payload(account));
    });
  }

  async function stopRecharge() {
    if (!taskRunning || stopRequested) return;
    stopRequested = true;
    updateStopButton();
    try {
      const targetTaskId = activeTaskId || HQYL.state.taskId || "";
      const result = await HQYL.api().stop_shopee_ads_recharge(targetTaskId);
      if (!result || !result.ok) {
        throw new Error((result && result.error) || "停止任务失败");
      }
      HQYL.showToast("已发送停止请求，将停止未提交支付的店铺");
    } catch (error) {
      stopRequested = false;
      updateStopButton();
      HQYL.showToast(error.message || String(error));
    }
  }

  async function saveConfig() {
    if (!validateBudgetDays()) return;
    try {
      const result = await HQYL.api().save_shopee_ads_config(payload(HQYL.activeAccount("ziniao")));
      if (!result.ok) throw new Error(result.error || "配置保存失败");
      HQYL.showToast("充值配置已保存");
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  async function refreshPaths(showMessage = true) {
    try {
      const result = await HQYL.api().get_shopee_ads_info();
      if (!result.ok) throw new Error(result.error || "运行路径加载失败");
      renderSites(result.sites || []);
      for (const site of ["vn", "id"]) {
        if (!budgetDaysBySite.has(site)) budgetDaysBySite.set(site, result.budget_days_by_site?.[site] ?? 10);
      }
      updateBudgetField();
      $("shopeeAdsClientPath").value = result.client_path || "";
      $("shopeeAdsDriverPath").value = result.webdriver_path || "";
      if (showMessage) HQYL.showToast("路径已刷新");
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  async function choosePath(method, targetId, failureMessage) {
    try {
      const result = await HQYL.api()[method]();
      if (result.ok) $(targetId).value = result.path;
      else if (!result.cancelled) throw new Error(result.error || failureMessage);
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  const page = {
    key: "shopee_ads",
    taskKey: "shopee_ads",
    title: "Shopee 广告充值",
    async init(info) {
      outputDir = (info.settings || {}).output_dir || "";
      await refreshPaths(false);
      $("shopeeAdsForm").addEventListener("submit", (event) => { event.preventDefault(); runRecharge(); });
      $("shopeeAdsStopBtn").addEventListener("click", stopRecharge);
      $("shopeeAdsMode").addEventListener("change", () => {
        updateBudgetField();
        updateStoreInputHint();
        renderPicker();
      });
      $("shopeeAdsSite").addEventListener("change", () => {
        updateBudgetField();
        resetPicker();
      });
      $("shopeeAdsBudgetDays").addEventListener("input", (event) => {
        budgetDaysBySite.set($("shopeeAdsSite").value, event.target.value);
      });
      $("shopeeAdsStoreSource").addEventListener("change", updateStoreSource);
      $("shopeeAdsListStoresBtn").addEventListener("click", loadStores);
      $("shopeeAdsStoreSearch").addEventListener("input", renderPicker);
      $("shopeeAdsStorePicker").addEventListener("keydown", (event) => {
        if (event.key === "Enter" && event.target.matches("input")) event.preventDefault();
      });
      $("shopeeAdsStores").addEventListener("input", updateStoreCount);
      $("shopeeAdsSaveBtn").addEventListener("click", saveConfig);
      $("shopeeAdsRefreshBtn").addEventListener("click", () => refreshPaths(true));
      $("chooseClientPathBtn").addEventListener("click", () => choosePath("choose_client_path", "shopeeAdsClientPath", "选择客户端失败"));
      $("chooseDriverPathBtn").addEventListener("click", () => choosePath("choose_driver_path", "shopeeAdsDriverPath", "选择驱动目录失败"));
      $("shopeeAdsOpenLogBtn").addEventListener("click", () => HQYL.openOutput(outputDir));
      activeAccountId = HQYL.activeAccount("ziniao")?.id || "";
      updateStoreInputHint();
      updateStoreSource();
      updateStopButton();
    },
    onAccountsChanged() {
      const accountId = HQYL.activeAccount("ziniao")?.id || "";
      if (accountId !== activeAccountId) {
        activeAccountId = accountId;
        resetPicker();
      }
    },
    onTaskUpdate(task) {
      taskRunning = task.status === "running" || task.status === "pending";
      activeTaskId = taskRunning ? (task.id || activeTaskId) : "";
      stopRequested = taskRunning ? Boolean(task.stop_requested) : false;
      updateStopButton();
    },
    setRunning(running) {
      taskRunning = Boolean(running);
      $("shopeeAdsBudgetDays").disabled = taskRunning || !usesBudgetDays();
      ["shopeeAdsSite", "shopeeAdsMode", "shopeeAdsStoreSource", "shopeeAdsStores", "shopeeAdsSaveBtn", "shopeeAdsRefreshBtn", "chooseClientPathBtn", "chooseDriverPathBtn", "shopeeAdsPaymentCardType", "shopeeAdsSmsMode"].forEach((id) => { $(id).disabled = running; });
      $("shopeeAdsStoreList").querySelectorAll("input").forEach((input) => {
        input.disabled = running || input.hidden;
      });
      updatePickerStatus();
      updateStopButton();
    },
    resetResult() {
      activeTaskId = "";
      stopRequested = false;
      updateStopButton();
      updateStoreCount();
      $("shopeeAdsOpenLogBtn").disabled = true;
    },
    applyResult(result) {
      $("skuCount").textContent = String(result.matched_store_count ?? storeCount());
      $("recordCount").textContent = String(result.processed_store_count ?? 0);
      outputDir = result.output_dir || outputDir;
      $("outputFile").textContent = result.output_file || (outputDir ? "日志已生成" : "未生成");
      $("shopeeAdsOpenLogBtn").disabled = !outputDir;
    },
  };

  HQYL.boot(page);
})();
