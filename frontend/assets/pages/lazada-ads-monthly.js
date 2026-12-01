(() => {
  const $ = HQYL.$;
  let currentOutputRoot = "";
  let latestManifestPath = "";
  let latestOutputDir = "";
  let latestDateRange = null;
  let taskRunning = false;
  let previewRunning = false;

  function updateRunningControls() {
    const disabled = taskRunning || previewRunning;
    for (const id of ["previewBtn", "startBtn", "retryBtn", "monthInput", "startDateInput", "endDateInput", "countrySelect", "storesInput", "chooseOutputBtn"]) {
      $(id).disabled = disabled;
    }
  }

  function localDateText(date) {
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
  }

  function monthRange(month) {
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) return null;
    const [year, number] = month.split("-").map(Number);
    const end = new Date(year, number, 0);
    return { start_date: `${month}-01`, end_date: localDateText(end) };
  }

  function rangeLabel(range) {
    return `${range.start_date} 至 ${range.end_date}`;
  }

  function dateRangeFromInputs() {
    const start = $("startDateInput").value;
    const end = $("endDateInput").value;
    if (!start || !end) throw new Error("请选择开始日期和结束日期");
    const isDate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value)
      && localDateText(new Date(`${value}T12:00:00`)) === value;
    if (!isDate(start) || !isDate(end)) throw new Error("请选择有效的日期");
    if (start > end) throw new Error("开始日期不能晚于结束日期");
    if (end >= localDateText(new Date())) throw new Error("结束日期最晚可选择昨天");
    return { start_date: start, end_date: end };
  }

  function updateDateRangeHint() {
    try {
      const range = dateRangeFromInputs();
      $("dateRangeHint").textContent = `采集 ${rangeLabel(range)}（含首尾当天）。可跨月；重试沿用原批次日期。`;
    } catch (err) {
      $("dateRangeHint").textContent = `${err.message}。可跨月，报表按实际日期范围生成。`;
    }
  }

  function fillMonthDates() {
    const range = monthRange($("monthInput").value);
    if (range) {
      $("startDateInput").value = range.start_date;
      $("endDateInput").value = range.end_date;
    }
    updateDateRangeHint();
  }

  function handleDateInput() {
    const month = monthRange($("monthInput").value);
    if (month && (month.start_date !== $("startDateInput").value || month.end_date !== $("endDateInput").value)) {
      $("monthInput").value = "";
    }
    updateDateRangeHint();
  }

  function getStoreNames() {
    const raw = String($("storesInput").value || "");
    const lines = raw.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    return Array.from(new Set(lines));
  }

  function updateCounts() {
    $("inputCount").textContent = String(getStoreNames().length);
  }

  function renderResults(stores) {
    const tbody = $("resultBody");
    tbody.replaceChildren();

    if (!Array.isArray(stores) || stores.length === 0) {
      const tr = document.createElement("tr");
      tr.innerHTML = '<td colspan="9">暂无店铺结果</td>';
      tbody.appendChild(tr);
      return;
    }

    let successCount = 0;
    let failCount = 0;

    stores.forEach((st) => {
      const isSuccess = st.status === "success";
      if (isSuccess) successCount += 1;
      else failCount += 1;

      const tr = document.createElement("tr");
      const statusClass = isSuccess ? "status-tag success" : "status-tag failed";
      const statusText = ({success:"成功", partial:"部分完成", pending:"待处理", running:"采集中", blocked:"已阻塞", cancelled:"已取消", failed:"失败"})[st.status] || "待处理";

      tr.innerHTML = `
        <td><strong>${escapeHtml(st.store_name || st.requested_name || "—")}</strong></td>
        <td>${escapeHtml(st.ads_spend != null ? String(st.ads_spend) : "—")}</td>
        <td>${escapeHtml(st.affiliate_spend != null ? String(st.affiliate_spend) : "—")}</td>
        <td>${escapeHtml(st.coupon_amount != null ? String(st.coupon_amount) : "—")}</td>
        <td><strong style="color: ${isSuccess ? "var(--accent-green, #10b981)" : "inherit"};">${escapeHtml(st.actual_spend != null ? String(st.actual_spend) : "—")}</strong></td>
        <td>${escapeHtml(st.country || "—")}</td>
        <td>${escapeHtml(st.currency || "—")}</td>
        <td><span class="${statusClass}">${statusText}</span></td>
        <td><small>${escapeHtml(st.note || "")}</small></td>
      `;
      tbody.appendChild(tr);
    });

    $("successCount").textContent = String(successCount);
    $("failureBadge").textContent = failCount > 0 ? `未完成 ${failCount}` : "全部成功";
    if (failCount > 0 && latestManifestPath) {
      $("retryBtn").style.display = "inline-block";
    } else {
      $("retryBtn").style.display = "none";
    }
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  async function loadInitialInfo() {
    try {
      const res = await HQYL.api().get_lazada_ads_monthly_info();
      if (!res.ok) throw new Error(res.error || "初始化配置加载失败");

      $("monthInput").value = res.default_month || "";
      const today = new Date();
      $("monthInput").max = localDateText(today).slice(0, 7);
      const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
      $("startDateInput").max = localDateText(yesterday);
      $("endDateInput").max = localDateText(yesterday);
      fillMonthDates();
      currentOutputRoot = res.default_output_dir || "";
      $("outputDirInput").value = currentOutputRoot;

      $("runtimeHint").textContent = res.client_installed
        ? "已检测到紫鸟 V6，使用当前绑定账号采集。"
        : "请先安装紫鸟 V6，并在管理账号中绑定、选择紫鸟账号。";
    } catch (err) {
      HQYL.showToast(err.message || String(err));
    }
  }

  async function handlePreview() {
    if (taskRunning || previewRunning) return;
    if (!HQYL.activeAccount("ziniao")) {
      HQYL.openAccountDialog("ziniao", handlePreview);
      return;
    }
    const stores = getStoreNames();
    if (!stores.length) {
      HQYL.showToast("请输入至少一个店铺名称");
      return;
    }
    try {
      const range = dateRangeFromInputs();
      previewRunning = true;
      updateRunningControls();
      HQYL.appendLog("正在进行紫鸟店铺匹配与预检...");
      const payload = {
        account_id: HQYL.activeAccount("ziniao").id,
        month: range.start_date.slice(0, 7),
        ...range,
        country: $("countrySelect").value,
        store_names: stores,
        output_root: $("outputDirInput").value,
      };
      const res = await HQYL.api().preview_lazada_ads_monthly(payload);
      $("matchedCount").textContent = String(res.matched_count || 0);
      if (res.issues && res.issues.length > 0) {
        HQYL.showToast(`存在 ${res.issues.length} 个店铺匹配问题，请查看日志`);
        res.issues.forEach((iss) => {
          HQYL.appendLog(`[预检警告] ${iss.requested_name}：${iss.error}`);
        });
      } else {
        if (!res.ok) throw new Error(res.error || "预检失败");
        HQYL.showToast(`店铺预检通过，已唯一匹配 ${res.matched_count} 家店铺`);
        HQYL.appendLog(`[预检成功] ${res.matched_count} 家店铺均已唯一匹配`);
      }
    } catch (err) {
      HQYL.showToast(err.message || String(err));
      HQYL.appendLog(`[预检异常] ${err.message}`);
    } finally {
      previewRunning = false;
      updateRunningControls();
    }
  }

  async function handleStart() {
    if (!HQYL.activeAccount("ziniao")) {
      HQYL.openAccountDialog("ziniao", handleStart);
      return;
    }
    const stores = getStoreNames();
    if (!stores.length) {
      HQYL.showToast("请输入至少一个店铺名称");
      return;
    }
    let range;
    try {
      range = dateRangeFromInputs();
    } catch (err) {
      HQYL.showToast(err.message || String(err));
      return;
    }

    const payload = {
      account_id: HQYL.activeAccount("ziniao").id,
      month: range.start_date.slice(0, 7),
      ...range,
      country: $("countrySelect").value,
      store_names: stores,
      output_root: $("outputDirInput").value,
    };

    await HQYL.startTask(
      () => {
        $("resultPeriod").textContent = `统计日期范围：${rangeLabel(range)}`;
        HQYL.appendLog(`开始执行 Lazada 广告月报采集：${rangeLabel(range)}，店铺数 ${stores.length}`);
        return HQYL.api().start_lazada_ads_monthly(payload);
      }
    );
  }

  async function handleRetry() {
    if (!HQYL.activeAccount("ziniao")) {
      HQYL.openAccountDialog("ziniao", handleRetry);
      return;
    }
    if (!latestManifestPath) {
      HQYL.showToast("暂无可重试的批次");
      return;
    }
    const retryManifest = latestManifestPath;
    const accountId = HQYL.activeAccount("ziniao").id;
    const retryRange = latestDateRange ? { ...latestDateRange } : {};
    await HQYL.startTask(
      () => {
        const period = retryRange.start_date ? rangeLabel(retryRange) : "原批次日期范围";
        $("resultPeriod").textContent = `统计日期范围：${period}`;
        HQYL.appendLog(`重试未完成店铺，沿用 ${period}，批次清单: ${retryManifest}`);
        return HQYL.api().retry_lazada_ads_monthly({ account_id: accountId, manifest_path: retryManifest, ...retryRange });
      }
    );
  }

  async function handleOpenOutput() {
    if (latestOutputDir && HQYL.api().open_path) {
      const result = await HQYL.api().open_path(latestOutputDir);
      if (!result.ok) HQYL.showToast(result.error || "打开目录失败");
    } else {
      HQYL.showToast("未找到输出目录");
    }
  }

  const page = {
    key: "lazada_ads_monthly",
    title: "Lazada 广告月报",
    taskKey: "lazada_ads_monthly",
    setRunning(running) {
      taskRunning = !!running;
      updateRunningControls();
    },
    async init() {
      $("storesInput").addEventListener("input", updateCounts);
      $("monthInput").addEventListener("change", fillMonthDates);
      $("startDateInput").addEventListener("input", handleDateInput);
      $("endDateInput").addEventListener("input", handleDateInput);
      $("previewBtn").addEventListener("click", handlePreview);
      $("adsMonthlyForm").addEventListener("submit", (e) => {
        e.preventDefault();
        return handleStart();
      });
      $("retryBtn").addEventListener("click", handleRetry);
      $("openOutputBtn").addEventListener("click", handleOpenOutput);
      $("chooseOutputBtn").addEventListener("click", async () => {
        try {
          const result = await HQYL.api().choose_output_dir($("outputDirInput").value);
          if (result.ok) $("outputDirInput").value = result.path;
          else if (!result.cancelled) throw new Error(result.error || "选择目录失败");
        } catch (error) { HQYL.showToast(error.message || String(error)); }
      });

      await loadInitialInfo();
    },
    resetResult() {
      latestManifestPath = "";
      latestOutputDir = "";
      latestDateRange = null;
      $("resultPeriod").textContent = "统计日期范围：尚未运行";
      $("matchedCount").textContent = "0";
      $("successCount").textContent = "0";
      $("outputFile").textContent = "未生成";
      $("openOutputBtn").disabled = true;
      $("retryBtn").style.display = "none";
      $("failureBadge").textContent = "未就绪";
      renderResults([]);
      updateCounts();
    },
    onTaskUpdate(task) {
      const res = task.result || {};
      const source = res.start_date && res.end_date ? res : (task.context || {});
      const range = source.start_date && source.end_date
        ? { start_date: source.start_date, end_date: source.end_date }
        : monthRange(res.month || source.month || "");
      if (range) {
        latestDateRange = range;
        $("resultPeriod").textContent = `统计日期范围：${rangeLabel(range)}`;
      }
      if (res.workbook_path) {
        $("outputFile").textContent = res.workbook_path.split(/[\\/]/).pop();
        latestOutputDir = res.batch_dir || "";
        $("openOutputBtn").disabled = false;
      }
      if (res.manifest_path) {
        latestManifestPath = res.manifest_path;
      }
      if (Array.isArray(res.stores)) {
        renderResults(res.stores);
      }
    },
  };

  HQYL.boot(page);
})();
