(() => {
  const $ = HQYL.$;
  let outputDir = "";
  let outputFile = "";
  let running = false;
  let initialized = false;
  let accountId = "";
  let loadSequence = 0;

  function createChecklist(options) {
    const state = { items: [], selected: new Set(), loading: false, error: "" };

    function locked() {
      return running || state.loading;
    }

    function selectedIds() {
      return state.items.filter((item) => state.selected.has(item.id)).map((item) => item.id);
    }

    function visible() {
      const keyword = $(options.searchId).value.trim().toLowerCase();
      return state.items.filter((item) => !keyword || item.name.toLowerCase().includes(keyword) || item.id.toLowerCase().includes(keyword));
    }

    function update() {
      const count = selectedIds().length;
      const disabled = locked();
      $(options.summaryId).textContent = `共 ${state.items.length} 个${options.noun} · 当前显示 ${visible().length} 个 · 已选 ${count} 个`;
      $(options.searchId).disabled = disabled;
      $(options.listId).querySelectorAll("input").forEach((input) => { input.disabled = disabled; });
      $(options.clearId).disabled = disabled || !count;
      $(options.selectAllId).disabled = disabled || !visible().length;
      $(options.selectAllId).textContent = $(options.searchId).value.trim() ? "全选搜索结果" : `全选全部${options.noun}`;
      options.onChange();
    }

    function render() {
      const list = $(options.listId);
      list.textContent = "";
      const items = visible();
      if (state.loading || state.error || !items.length) {
        const message = document.createElement("div");
        message.className = "developer-empty";
        message.textContent = state.loading
          ? `正在从马帮读取全部${options.noun}…`
          : state.error || (state.items.length ? `没有匹配的${options.noun}，请尝试其他关键词` : "请先绑定马帮账号，再点击重新加载");
        list.appendChild(message);
      } else {
        items.forEach((item) => {
          const label = document.createElement("label");
          label.className = "developer-option";
          label.title = `${item.name}（${item.id}）`;
          const input = document.createElement("input");
          input.type = "checkbox";
          input.value = item.id;
          input.checked = state.selected.has(item.id);
          const name = document.createElement("span");
          name.textContent = item.name;
          label.append(input, name);
          list.appendChild(label);
        });
      }
      update();
    }

    function setItems(items) {
      state.items = items.map((item) => ({ id: String(item.id), name: String(item.name) }));
      state.selected = new Set(selectedIds());
    }

    function toggle(input) {
      if (input.checked) state.selected.add(input.value);
      else state.selected.delete(input.value);
      update();
    }

    function selectAllVisible() {
      visible().forEach((item) => state.selected.add(item.id));
      render();
    }

    function clear() {
      state.selected.clear();
      render();
    }

    function reset() {
      state.items = [];
      state.selected = new Set();
      state.loading = false;
      state.error = "";
      $(options.searchId).value = "";
      render();
    }

    $(options.searchId).addEventListener("input", render);
    $(options.searchId).addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
    $(options.listId).addEventListener("change", (event) => {
      const input = event.target;
      if (input.type !== "checkbox") return;
      toggle(input);
    });
    $(options.selectAllId).addEventListener("click", selectAllVisible);
    $(options.clearId).addEventListener("click", clear);

    return { state, selectedIds, render, setItems, reset, update };
  }

  const categoryList = createChecklist({
    listId: "categorySelect",
    searchId: "categorySearch",
    summaryId: "categorySummary",
    selectAllId: "selectAllCategoriesBtn",
    clearId: "clearCategoriesBtn",
    noun: "分类",
    onChange: () => updateControls(),
  });

  const warehouseList = createChecklist({
    listId: "warehouseSelect",
    searchId: "warehouseSearch",
    summaryId: "warehouseSummary",
    selectAllId: "selectAllWarehousesBtn",
    clearId: "clearWarehousesBtn",
    noun: "仓库",
    onChange: () => updateControls(),
  });

  const developerList = createChecklist({
    listId: "developerSelect",
    searchId: "developerSearch",
    summaryId: "developerSummary",
    selectAllId: "selectAllDevelopersBtn",
    clearId: "clearDevelopersBtn",
    noun: "开发员",
    onChange: () => updateControls(),
  });

  const salespersonList = createChecklist({
    listId: "salespersonSelect",
    searchId: "salespersonSearch",
    summaryId: "salespersonSummary",
    selectAllId: "selectAllSalespeopleBtn",
    clearId: "clearSalespeopleBtn",
    noun: "销售员",
    onChange: () => updateControls(),
  });

  const allLists = [categoryList, warehouseList, developerList, salespersonList];

  function updatePeriodVisibility() {
    const isRange = $("warehousePeriodMode").value === "range";
    $("warehouseStartMonthField").hidden = isRange;
    $("warehouseEndMonthField").hidden = isRange;
    $("warehouseStartDateField").hidden = !isRange;
    $("warehouseEndDateField").hidden = !isRange;
  }

  function updateModeOverview() {
    const periodLabel = $("warehousePeriodMode").value === "range" ? "自定义区间" : "按月分表";
    const timeLabel = $("warehouseTimeKey").value === "expressTime" ? "发货时间" : "付款日期";
    const currency = $("warehouseMoneyType").value || "RMB";
    const fastMode = $("warehouseFastMode").checked;
    const includeTotal = $("warehouseIncludeTotal").checked;
    $("exportModeLabel").textContent = `${periodLabel} · ${timeLabel}`;
    $("exportCurrencyLabel").textContent = `${currency} · ${fastMode ? "快速原表" : "完整资料"}${includeTotal ? " · 含合计行" : ""}`;
  }

  function updateControls() {
    const loading = allLists.some((list) => list.state.loading);
    const empty = allLists.every((list) => !list.state.items.length);
    const devCount = developerList.selectedIds().length;
    const saleCount = salespersonList.selectedIds().length;

    $("warehouseRunBtn").disabled = running || loading || empty;
    const reloadLabel = loading ? "正在加载…" : "重新加载";
    $("reloadCategoriesBtn").disabled = running || loading;
    $("reloadWarehousesBtn").disabled = running || loading;
    $("reloadCategoriesBtn").textContent = reloadLabel;
    $("reloadWarehousesBtn").textContent = reloadLabel;

    $("warehousePeriodMode").disabled = running;
    $("warehouseStartMonth").disabled = running;
    $("warehouseEndMonth").disabled = running;
    $("warehouseStartDate").disabled = running;
    $("warehouseEndDate").disabled = running;
    $("warehouseTimeKey").disabled = running;
    $("warehouseMoneyType").disabled = running;
    $("warehouseSplitMode").disabled = running;
    $("warehouseIncludeTotal").disabled = running;
    $("warehouseFastMode").disabled = running;
    $("warehouseOutputDir").disabled = running;
    $("warehouseChooseDirBtn").disabled = running;
    $("warehouseOpenFileBtn").disabled = !outputFile;
    $("warehouseOpenOutputBtn").disabled = !outputFile && !outputDir;

    $("categoryCount").textContent = `${categoryList.selectedIds().length} / ${warehouseList.selectedIds().length}`;
    $("personCount").textContent = `开发员 ${devCount} · 销售员 ${saleCount}`;
    $("personSelectionSummary").textContent = `更多筛选：开发员 / 销售员（已选 ${devCount} / ${saleCount}）`;
    updateModeOverview();
  }

  async function loadOptions() {
    const account = HQYL.activeAccount("mabang");
    if (!account) {
      HQYL.openAccountDialog("mabang", loadOptions);
      return;
    }
    const sequence = ++loadSequence;
    allLists.forEach((list) => {
      list.state.loading = true;
      list.state.error = "";
      list.render();
    });
    updateControls();
    try {
      const response = await HQYL.api().get_warehouse_export_options({ account_id: account.id });
      if (sequence !== loadSequence) return;
      if (!response.ok) throw new Error(response.error || "筛选项加载失败");
      categoryList.setItems(response.categories || []);
      warehouseList.setItems(response.warehouses || []);
      developerList.setItems(response.developers || []);
      salespersonList.setItems(response.salespeople || []);
      if (response.output_dir && !$("warehouseOutputDir").value.trim()) {
        outputDir = response.output_dir;
        $("warehouseOutputDir").value = outputDir;
      }
      if (!categoryList.state.items.length) categoryList.state.error = "当前账号没有可用分类，请确认权限后重新加载";
      if (!warehouseList.state.items.length) warehouseList.state.error = "当前账号没有可用仓库，请确认权限后重新加载";
      if (!developerList.state.items.length) developerList.state.error = "当前账号未返回开发员选项";
      if (!salespersonList.state.items.length) salespersonList.state.error = "当前账号未返回销售员选项";
    } catch (error) {
      if (sequence !== loadSequence) return;
      allLists.forEach((list) => list.reset());
      categoryList.state.error = `加载失败：${error.message || String(error)}。请点击重新加载。`;
    } finally {
      if (sequence === loadSequence) {
        allLists.forEach((list) => {
          list.state.loading = false;
          list.render();
        });
        updateControls();
      }
    }
  }

  async function chooseOutputDir() {
    if (running) return;
    const currentDir = $("warehouseOutputDir").value.trim() || outputDir;
    const response = await HQYL.api().choose_scoped_output_dir({
      tool: "warehouse_sales_export",
      current_dir: currentDir,
    });
    if (response?.cancelled) return;
    if (!response?.ok) {
      HQYL.showToast(response?.error || "选择输出目录失败");
      return;
    }
    outputDir = response.path || outputDir;
    $("warehouseOutputDir").value = outputDir;
    updateControls();
  }

  async function runExport() {
    const account = HQYL.activeAccount("mabang");
    if (!account) {
      HQYL.openAccountDialog("mabang", runExport);
      return;
    }
    if (running) return;
    const categoryIds = categoryList.selectedIds();
    const warehouseIds = warehouseList.selectedIds();
    const developerIds = developerList.selectedIds();
    const salespersonIds = salespersonList.selectedIds();
    if (!categoryIds.length && !warehouseIds.length && !developerIds.length && !salespersonIds.length) {
      HQYL.showToast("请至少选择一个自定义分类、仓库、开发员或销售员");
      return;
    }

    const periodMode = $("warehousePeriodMode").value;
    const splitMode = $("warehouseSplitMode").value;
    if (splitMode === "by_category" && !categoryIds.length) {
      HQYL.showToast("按自定义分类分 Sheet 时，请至少选择一个自定义分类");
      return;
    }

    const startMonth = $("warehouseStartMonth").value;
    const endMonth = $("warehouseEndMonth").value;
    const startDate = $("warehouseStartDate").value;
    const endDate = $("warehouseEndDate").value;
    if (periodMode === "monthly") {
      if (!startMonth || !endMonth) {
        HQYL.showToast("请选择开始月份和结束月份");
        return;
      }
      if (startMonth > endMonth) {
        HQYL.showToast("开始月份不能晚于结束月份");
        return;
      }
    } else {
      if (!startDate || !endDate) {
        HQYL.showToast("请选择开始日期和结束日期");
        return;
      }
      if (startDate > endDate) {
        HQYL.showToast("开始日期不能晚于结束日期");
        return;
      }
    }

    const chosenOutputDir = $("warehouseOutputDir").value.trim() || outputDir;
    outputDir = chosenOutputDir;

    await HQYL.startTask(() => {
      HQYL.appendLog("准备启动商品仓库报表导出");
      return HQYL.api().start_warehouse_sales_export({
        account_id: account.id,
        period_mode: periodMode,
        start_month: startMonth,
        end_month: endMonth,
        start_date: startDate,
        end_date: endDate,
        time_key: $("warehouseTimeKey").value,
        money_type: $("warehouseMoneyType").value,
        split_mode: splitMode,
        include_total_row: $("warehouseIncludeTotal").checked,
        enrich_product_metadata: !$("warehouseFastMode").checked,
        output_dir: chosenOutputDir,
        category_ids: categoryIds,
        warehouse_ids: warehouseIds,
        developer_ids: developerIds,
        salesperson_ids: salespersonIds,
      });
    });
  }

  function defaultDateBounds(startMonth, endMonth) {
    const start = startMonth ? `${startMonth}-01` : "";
    let end = "";
    if (endMonth && /^\d{4}-\d{2}$/.test(endMonth)) {
      const [year, month] = endMonth.split("-").map(Number);
      const lastDay = new Date(year, month, 0).getDate();
      end = `${endMonth}-${String(lastDay).padStart(2, "0")}`;
    }
    return { start, end };
  }

  const page = {
    key: "warehouse_sales_export",
    taskKey: "warehouse_sales_export",
    title: "商品仓库报表按月导出",
    async init(info) {
      const detail = info.warehouse_sales_export || {};
      const months = detail.month_range || {};
      outputDir = detail.output_dir || "";
      $("warehouseStartMonth").value = months.start_month || "";
      $("warehouseEndMonth").value = months.end_month || "";
      const bounds = defaultDateBounds(months.start_month, months.end_month);
      $("warehouseStartDate").value = bounds.start;
      $("warehouseEndDate").value = bounds.end;
      $("warehouseOutputDir").value = outputDir;
      accountId = HQYL.activeAccount("mabang")?.id || "";
      initialized = true;

      $("warehouseExportForm").addEventListener("submit", (event) => { event.preventDefault(); return runExport(); });
      $("reloadCategoriesBtn").addEventListener("click", loadOptions);
      $("reloadWarehousesBtn").addEventListener("click", loadOptions);
      $("warehousePeriodMode").addEventListener("change", () => {
        updatePeriodVisibility();
        updateModeOverview();
      });
      $("warehouseTimeKey").addEventListener("change", updateModeOverview);
      $("warehouseMoneyType").addEventListener("change", updateModeOverview);
      $("warehouseSplitMode").addEventListener("change", updateModeOverview);
      $("warehouseIncludeTotal").addEventListener("change", updateModeOverview);
      $("warehouseFastMode").addEventListener("change", updateModeOverview);
      $("warehouseChooseDirBtn").addEventListener("click", chooseOutputDir);
      $("warehouseOpenFileBtn").addEventListener("click", () => HQYL.openOutput(outputFile));
      $("warehouseOpenOutputBtn").addEventListener("click", () => HQYL.openOutput(outputDir || outputFile));

      updatePeriodVisibility();
      allLists.forEach((list) => list.render());
      updateControls();
      if (accountId) loadOptions();
      else updateControls();
    },
    onAccountsChanged() {
      const nextAccountId = HQYL.activeAccount("mabang")?.id || "";
      if (!initialized || nextAccountId === accountId) return;
      accountId = nextAccountId;
      ++loadSequence;
      allLists.forEach((list) => list.reset());
      updateControls();
      if (accountId) loadOptions();
    },
    setRunning(value) {
      running = value;
      allLists.forEach((list) => list.update());
      updateControls();
    },
    resetResult() {
      $("recordCount").textContent = "0";
      $("outputFile").textContent = "未生成";
      $("statusText").textContent = "等待任务启动";
      $("warehouseOpenFileBtn").disabled = true;
      $("warehouseOpenOutputBtn").disabled = !outputDir;
      outputFile = "";
      updateControls();
    },
    applyResult(result) {
      const months = result.months || [];
      const failed = result.failed_months || [];
      $("recordCount").textContent = String(result.record_count ?? 0);
      $("categoryCount").textContent = `${result.category_count ?? categoryList.selectedIds().length} / ${result.warehouse_count ?? warehouseList.selectedIds().length}`;
      $("personCount").textContent = `开发员 ${result.developer_count ?? developerList.selectedIds().length} · 销售员 ${result.salesperson_count ?? salespersonList.selectedIds().length}`;
      outputFile = result.output_file || "";
      outputDir = result.output_dir || outputDir;
      $("outputFile").textContent = outputFile || "未生成";
      const summary = `已完成 ${result.month_count ?? months.length} 个工作表`;
      $("statusText").textContent = failed.length ? `${summary}，${failed.length} 项失败：${failed.join("、")}` : summary;
      $("warehouseOpenFileBtn").disabled = !outputFile;
      $("warehouseOpenOutputBtn").disabled = !outputFile && !outputDir;
    },
  };

  HQYL.boot(page);
})();
