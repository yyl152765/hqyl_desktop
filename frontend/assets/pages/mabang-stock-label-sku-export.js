(() => {
  const $ = HQYL.$;
  const EXPORT_MODE_LABELS = {
    per_label_sheet: "按分类分表",
    single_sheet: "合并单表",
  };
  const COLUMN_MODE_LABELS = {
    sku_only: "仅库存SKU",
    with_details: "含商品基础信息",
  };

  let outputDir = "";
  let outputFile = "";
  let running = false;
  let initialized = false;
  let accountId = "";
  let loadSequence = 0;

  const listState = {
    items: [],
    selected: new Set(),
    loading: false,
    error: "",
  };

  function locked() {
    return running || listState.loading;
  }

  function selectedIds() {
    return listState.items.filter((item) => listState.selected.has(item.id)).map((item) => item.id);
  }

  function visibleItems() {
    const keyword = $("labelSearch").value.trim().toLowerCase();
    return listState.items.filter(
      (item) => !keyword || item.name.toLowerCase().includes(keyword) || item.id.toLowerCase().includes(keyword)
    );
  }

  function updateSummaryCards() {
    const count = selectedIds().length;
    $("selectedLabelCount").textContent = String(count);
    $("loadedLabelSummary").textContent = listState.items.length
      ? `已加载 ${listState.items.length} 个分类`
      : "加载分类后可多选";
    $("exportModeSummary").textContent = EXPORT_MODE_LABELS[$("labelExportMode").value] || "按分类分表";
    $("columnModeSummary").textContent = COLUMN_MODE_LABELS[$("labelColumnMode").value] || "仅库存SKU";
  }

  function updateControls() {
    const disabled = locked();
    const count = selectedIds().length;
    const shown = visibleItems();
    const hasSearch = Boolean($("labelSearch").value.trim());

    $("labelSummary").textContent = `共 ${listState.items.length} 个分类 · 当前显示 ${shown.length} 个 · 已选 ${count} 个`;
    $("labelSearch").disabled = disabled;
    $("labelChecklist").querySelectorAll("input").forEach((input) => {
      input.disabled = disabled;
    });
    $("selectAllLabelsBtn").disabled = disabled || !shown.length;
    $("selectAllLabelsBtn").textContent = hasSearch ? "全选搜索结果" : "全选全部分类";
    $("clearLabelsBtn").disabled = disabled || !count;

    $("reloadLabelsBtn").disabled = disabled;
    $("reloadLabelsBtn").textContent = listState.loading ? "正在加载…" : "重新加载";
    $("labelStatus").disabled = running;
    $("labelExportMode").disabled = running;
    $("labelColumnMode").disabled = running;
    $("labelIncludeSummary").disabled = running;
    $("labelOutputDir").disabled = running;
    $("labelChooseDirBtn").disabled = running;
    $("labelRunBtn").disabled = disabled || !listState.items.length;
    $("labelOpenFileBtn").disabled = !outputFile;
    $("labelOpenOutputBtn").disabled = !outputDir && !outputFile;
    updateSummaryCards();
  }

  function renderChecklist() {
    const container = $("labelChecklist");
    container.textContent = "";
    const items = visibleItems();
    if (listState.loading || listState.error || !items.length) {
      const empty = document.createElement("div");
      empty.className = "developer-empty";
      empty.textContent = listState.loading
        ? "正在从马帮读取全部商品自定义分类…"
        : listState.error || (listState.items.length ? "没有匹配的自定义分类，请尝试其他关键词" : "请先绑定马帮账号，再点击重新加载");
      container.appendChild(empty);
    } else {
      items.forEach((item) => {
        const label = document.createElement("label");
        label.className = "developer-option";
        label.title = `${item.name}（ID: ${item.id}）`;
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = item.id;
        input.checked = listState.selected.has(item.id);
        const span = document.createElement("span");
        span.textContent = item.name;
        label.append(input, span);
        container.appendChild(label);
      });
    }
    updateControls();
  }

  function resetList() {
    listState.items = [];
    listState.selected = new Set();
    listState.loading = false;
    listState.error = "";
    $("labelSearch").value = "";
    renderChecklist();
  }

  async function loadLabels() {
    const account = HQYL.activeAccount("mabang");
    if (!account) {
      HQYL.openAccountDialog("mabang", loadLabels);
      return;
    }
    const sequence = ++loadSequence;
    listState.loading = true;
    listState.error = "";
    renderChecklist();
    try {
      const response = await HQYL.api().get_stock_label_export_options({ account_id: account.id });
      if (sequence !== loadSequence) return;
      if (!response.ok) throw new Error(response.error || "商品自定义分类加载失败");
      const previousSelected = new Set(listState.selected);
      listState.items = (response.labels || []).map((item) => ({
        id: String(item.id),
        name: String(item.name),
      }));
      const validIds = new Set(listState.items.map((item) => item.id));
      listState.selected = new Set([...previousSelected].filter((id) => validIds.has(id)));
      if (response.output_dir && !$("labelOutputDir").value.trim()) {
        outputDir = response.output_dir;
        $("labelOutputDir").value = outputDir;
      }
      if (!listState.items.length) {
        listState.error = "当前账号没有可见的商品自定义分类，请确认库存权限后重试";
      }
    } catch (error) {
      if (sequence !== loadSequence) return;
      listState.items = [];
      listState.selected = new Set();
      listState.error = `加载失败：${error.message || String(error)}。请点击重新加载。`;
    } finally {
      if (sequence === loadSequence) {
        listState.loading = false;
        renderChecklist();
      }
    }
  }

  async function chooseOutputDir() {
    if (running) return;
    const currentDir = $("labelOutputDir").value.trim() || outputDir;
    const response = await HQYL.api().choose_scoped_output_dir({
      tool: "mabang_stock_label_sku_export",
      current_dir: currentDir,
    });
    if (response?.cancelled) return;
    if (!response?.ok) {
      HQYL.showToast(response?.error || "选择输出目录失败");
      return;
    }
    outputDir = response.path || outputDir;
    $("labelOutputDir").value = outputDir;
    updateControls();
  }

  async function runExport() {
    const account = HQYL.activeAccount("mabang");
    if (!account) {
      HQYL.openAccountDialog("mabang", runExport);
      return;
    }
    if (running) return;
    const labelIds = selectedIds();
    if (!labelIds.length) {
      HQYL.showToast("请至少选择一个商品自定义分类");
      return;
    }
    const chosenOutputDir = $("labelOutputDir").value.trim() || outputDir;
    if (!chosenOutputDir) {
      HQYL.showToast("请选择输出目录");
      return;
    }
    outputDir = chosenOutputDir;
    await HQYL.startTask(() => {
      HQYL.appendLog(`准备导出 ${labelIds.length} 个商品自定义分类 SKU`);
      return HQYL.api().start_stock_label_sku_export({
        account_id: account.id,
        label_ids: labelIds,
        status: $("labelStatus").value,
        export_mode: $("labelExportMode").value,
        column_mode: $("labelColumnMode").value,
        include_summary_sheet: $("labelIncludeSummary").checked,
        output_dir: chosenOutputDir,
      });
    });
  }

  function renderResultTable(labels, failedLabels, uniqueSkuCount, totalRows) {
    const section = $("labelResultSection");
    const tbody = $("labelResultBody");
    const failureNote = $("labelFailureNote");
    tbody.textContent = "";

    if (!labels.length && !failedLabels.length) {
      section.hidden = true;
      return;
    }

    labels.forEach((item, index) => {
      const tr = document.createElement("tr");
      [String(index + 1), item.label_name || "", item.sheet_name || "", String(item.sku_count ?? 0)].forEach((text) => {
        const td = document.createElement("td");
        td.textContent = text;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });

    if (labels.length) {
      const totalRow = document.createElement("tr");
      totalRow.style.fontWeight = "600";
      [
        "合计",
        `${labels.length} 个分类`,
        `${new Set(labels.map((item) => item.sheet_name)).size} 个 Sheet`,
        `${totalRows}（跨分类去重 ${uniqueSkuCount}）`,
      ].forEach((text) => {
        const td = document.createElement("td");
        td.textContent = text;
        totalRow.appendChild(td);
      });
      tbody.appendChild(totalRow);
    }

    if (failedLabels.length) {
      failureNote.hidden = false;
      failureNote.textContent = `以下 ${failedLabels.length} 个分类导出失败：` + failedLabels
        .map((item) => `${item.label_name || item.label_id}（${item.error || "未知错误"}）`)
        .join("；");
    } else {
      failureNote.hidden = true;
      failureNote.textContent = "";
    }

    $("labelResultSummary").textContent = `成功 ${labels.length} 个分类 · 总 SKU 行数 ${totalRows} · 跨分类去重 ${uniqueSkuCount}`;
    $("labelResultBadge").textContent = failedLabels.length ? `${failedLabels.length} 个失败` : "已回读校验";
    section.hidden = false;
  }

  const page = {
    key: "mabang_stock_label_sku_export",
    taskKey: "mabang_stock_label_sku_export",
    title: "自定义分类SKU导出",
    async init(info) {
      const detail = info.mabang_stock_label_sku_export || {};
      outputDir = detail.output_dir || "";
      $("labelOutputDir").value = outputDir;
      accountId = HQYL.activeAccount("mabang")?.id || "";
      initialized = true;

      $("stockLabelExportForm").addEventListener("submit", (event) => {
        event.preventDefault();
        return runExport();
      });
      $("reloadLabelsBtn").addEventListener("click", loadLabels);
      $("labelSearch").addEventListener("input", renderChecklist);
      $("labelSearch").addEventListener("keydown", (event) => {
        if (event.key === "Enter") event.preventDefault();
      });
      $("labelChecklist").addEventListener("change", (event) => {
        const input = event.target;
        if (input.type !== "checkbox") return;
        if (input.checked) listState.selected.add(input.value);
        else listState.selected.delete(input.value);
        updateControls();
      });
      $("selectAllLabelsBtn").addEventListener("click", () => {
        visibleItems().forEach((item) => listState.selected.add(item.id));
        renderChecklist();
      });
      $("clearLabelsBtn").addEventListener("click", () => {
        listState.selected.clear();
        renderChecklist();
      });
      $("labelExportMode").addEventListener("change", updateSummaryCards);
      $("labelColumnMode").addEventListener("change", updateSummaryCards);
      $("labelChooseDirBtn").addEventListener("click", chooseOutputDir);
      $("labelOpenFileBtn").addEventListener("click", () => HQYL.openOutput(outputFile));
      $("labelOpenOutputBtn").addEventListener("click", () => HQYL.openOutput(outputDir || outputFile));

      renderChecklist();
      if (accountId) loadLabels();
      else updateControls();
    },
    onAccountsChanged() {
      const nextAccountId = HQYL.activeAccount("mabang")?.id || "";
      if (!initialized || nextAccountId === accountId) return;
      accountId = nextAccountId;
      ++loadSequence;
      resetList();
      if (accountId) loadLabels();
    },
    setRunning(value) {
      running = value;
      updateControls();
    },
    resetResult() {
      $("recordCount").textContent = "0";
      $("uniqueSkuSummary").textContent = "跨分类去重 0";
      $("outputFile").textContent = "未生成";
      $("statusText").textContent = "等待任务启动";
      $("labelResultSection").hidden = true;
      $("labelResultBody").textContent = "";
      outputFile = "";
      updateControls();
    },
    applyResult(result) {
      const labels = Array.isArray(result.labels) ? result.labels : [];
      const failed = Array.isArray(result.failed_labels) ? result.failed_labels : [];
      const totalRows = Number(result.record_count ?? 0);
      const uniqueCount = Number(result.unique_sku_count ?? 0);

      $("recordCount").textContent = String(totalRows);
      $("uniqueSkuSummary").textContent = `跨分类去重 ${uniqueCount}`;
      outputFile = result.output_file || "";
      outputDir = result.output_dir || outputDir;
      $("outputFile").textContent = outputFile || "未生成";
      $("statusText").textContent = failed.length
        ? `已完成 ${labels.length} 个分类，${failed.length} 个失败`
        : `已完成 ${labels.length} 个分类导出`;
      renderResultTable(labels, failed, uniqueCount, totalRows);
      updateControls();
    },
  };

  HQYL.boot(page);
})();
