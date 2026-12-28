(() => {
  const $ = HQYL.$;
  let resultOutputDir = "";
  let outputFile = "";
  let groups = [];
  let selectedIds = new Set();
  let loading = false;
  let running = false;
  let initialized = false;
  let accountId = "";
  let loadSequence = 0;
  let loadError = "";
  let wholeYear = false;

  function beijingToday() {
    return new Date(Date.now() + 8 * 60 * 60 * 1000).toISOString().slice(0, 10);
  }

  function refreshMonths() {
    const today = beijingToday();
    const [currentYear, month, day] = today.split("-");
    const year = $("groupYear").value;
    const valid = /^[1-9]\d{3}$/.test(year);
    const error = !valid ? "请输入四位年份" : year > currentYear ? "未来年份暂无销量，请选择今年或往年" : "";
    $("groupFullYear").disabled = Boolean(error);
    for (const input of $("groupMonths").querySelectorAll("input")) {
      input.disabled = Boolean(error) || (year === currentYear && input.value > month);
      if (wholeYear) input.checked = !input.disabled;
      else if (valid && input.disabled) input.checked = false;
    }
    const note = $("groupMonthNote");
    note.hidden = !error && year < currentYear;
    note.textContent = error || `${Number(month)} 月截至 ${today}（北京时间），日均销量按 ${Number(day)} 天计算。`;
    updatePeriodSummary();
    return { year, today, error };
  }

  function updatePeriodSummary() {
    const monthly = !$("groupMonthPicker").hidden;
    const count = monthly ? $("groupMonths").querySelectorAll(":checked").length : $("groupDateRanges").childElementCount;
    const label = monthly ? `已选 ${count} 个月` : `${count} 个时段`;
    const groupCount = selectedGroupIds().length;
    $("groupPeriodSummary").textContent = count && groupCount
      ? `${label} × ${groupCount} 个分类，预计导出 ${count * groupCount} 份 CSV 和 1 份 Excel。`
      : monthly ? `${label}，每月按自然月单独统计。` : "包含开始和结束日期。添加多个时段时，日期不能重叠。";
  }

  function setMonthly(monthly) {
    $("groupDateRanges").hidden = $("groupDateRanges").disabled = monthly;
    $("groupMonthPicker").hidden = $("groupMonthPicker").disabled = !monthly;
    $("groupAddPeriod").hidden = monthly;
    for (const [button, active] of [[$("groupDateMode"), !monthly], [$("groupMonthMode"), monthly]]) {
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    }
    if (monthly) refreshMonths();
    else updatePeriodSummary();
  }

  function setupPeriods(dates) {
    const ranges = $("groupDateRanges");
    $("groupStartDate").value = dates.start_date || "";
    $("groupEndDate").value = dates.end_date || "";
    $("groupYear").value = beijingToday().slice(0, 4);
    $("groupYear").addEventListener("input", refreshMonths);
    $("groupDateMode").addEventListener("click", () => setMonthly(false));
    $("groupMonthMode").addEventListener("click", () => setMonthly(true));
    $("groupAddPeriod").addEventListener("click", () => {
      const row = ranges.firstElementChild.cloneNode(true);
      row.querySelectorAll("input").forEach((input) => {
        input.removeAttribute("id");
        input.value = "";
      });
      ranges.append(row);
      row.querySelector("input").focus();
      updatePeriodSummary();
    });
    ranges.addEventListener("click", (event) => {
      if (!event.target.matches("button") || ranges.childElementCount === 1) return;
      event.target.closest(".period-row").remove();
      const [start, end] = ranges.firstElementChild.querySelectorAll("input");
      start.id = "groupStartDate";
      end.id = "groupEndDate";
      updatePeriodSummary();
    });
    const months = $("groupMonths");
    for (let month = 1; month <= 12; month++) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = String(month).padStart(2, "0");
      label.append(input, `${month}月`);
      months.append(label);
    }
    months.addEventListener("change", () => {
      wholeYear = false;
      refreshMonths();
    });
    $("groupFullYear").addEventListener("click", () => {
      wholeYear = true;
      refreshMonths();
    });
    $("groupClearMonths").addEventListener("click", () => {
      wholeYear = false;
      months.querySelectorAll("input").forEach((input) => { input.checked = false; });
      refreshMonths();
    });
  }

  function periodPayload() {
    if (!$("groupMonthPicker").hidden) {
      // 页面可能跨日或跨月停留，启动时重新计算可选月份和本月截止日。
      const { year, today, error } = refreshMonths();
      if (error) {
        $("groupYear").focus();
        throw new Error(error);
      }
      const periods = Array.from($("groupMonths").querySelectorAll(":checked"), ({ value: month }) => ({
        start_date: `${year}-${month}-01`,
        end_date: today.startsWith(`${year}-${month}-`) ? today
          : new Date(Date.UTC(Number(year), Number(month), 0)).toISOString().slice(0, 10),
      }));
      if (!periods.length) {
        $("groupFullYear").focus();
        throw new Error("请至少选择一个月份");
      }
      return { period_mode: "monthly", periods };
    }
    const periods = Array.from($("groupDateRanges").children, (row, index) => {
      const [start, end] = row.querySelectorAll("input");
      if (!start.value || !end.value) {
        (!start.value ? start : end).focus();
        throw new Error(`请填写第 ${index + 1} 个时段的开始和结束日期`);
      }
      if (start.value > end.value) {
        end.focus();
        throw new Error(`第 ${index + 1} 个时段的开始日期不能晚于结束日期`);
      }
      return { start_date: start.value, end_date: end.value };
    });
    periods.sort((a, b) => a.start_date.localeCompare(b.start_date));
    if (periods.some((item, index) => index && item.start_date <= periods[index - 1].end_date)) {
      $("groupStartDate").focus();
      throw new Error("付款时段不能重叠，请检查起止日期");
    }
    return periods.length === 1 ? periods[0] : { periods };
  }

  function selectedGroupIds() {
    return groups.filter((group) => selectedIds.has(group.id)).map((group) => group.id);
  }

  function visibleGroups() {
    const keyword = $("salesGroupSearch").value.trim().toLowerCase();
    return groups.filter((group) => !keyword || group.name.toLowerCase().includes(keyword) || group.id.toLowerCase().includes(keyword));
  }

  function updateGroupCount() {
    const count = selectedGroupIds().length;
    $("skuCount").textContent = String(count);
    $("groupSelectionSummary").textContent = `共 ${groups.length} 个分类 · 当前显示 ${visibleGroups().length} 个 · 已选 ${count} 个`;
    $("clearGroupsBtn").disabled = running || loading || !count;
    updatePeriodSummary();
  }

  function updateControls() {
    const unavailable = running || loading || !groups.length;
    $("groupRunBtn").disabled = unavailable;
    $("groupPeriods").disabled = running;
    $("groupOutputDir").disabled = running;
    $("groupChooseOutputBtn").disabled = running;
    $("reloadGroupsBtn").disabled = running || loading;
    $("reloadGroupsBtn").textContent = loading ? "正在加载…" : "重新加载";
    $("salesGroupSearch").disabled = unavailable;
    $("selectAllGroupsBtn").disabled = unavailable || !visibleGroups().length;
    $("selectAllGroupsBtn").textContent = $("salesGroupSearch").value.trim() ? "全选搜索结果" : "全选全部分类";
    $("salesGroupSelect").querySelectorAll("input").forEach((input) => { input.disabled = unavailable; });
    updateGroupCount();
  }

  function renderGroups() {
    const list = $("salesGroupSelect");
    list.textContent = "";
    const visible = visibleGroups();
    if (loading || loadError || !visible.length) {
      const message = document.createElement("div");
      message.className = "developer-empty";
      message.textContent = loading ? "正在从马帮读取全部自定义分类…" : loadError || (groups.length ? "没有匹配的自定义分类，请尝试其他关键词" : "请先绑定马帮账号，再点击重新加载");
      list.appendChild(message);
    } else visible.forEach((group) => {
      const label = document.createElement("label");
      label.className = "developer-option";
      label.title = `${group.name}（${group.id}）`;
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = group.id;
      input.checked = selectedIds.has(group.id);
      const name = document.createElement("span");
      name.textContent = group.name;
      label.append(input, name);
      list.appendChild(label);
    });
    updateControls();
  }

  async function loadGroups() {
    if (loading) return;
    const account = HQYL.activeAccount("mabang");
    if (!account) {
      HQYL.openAccountDialog("mabang", loadGroups);
      return;
    }
    const sequence = ++loadSequence;
    loading = true;
    loadError = "";
    renderGroups();
    try {
      const response = await HQYL.api().get_group_sales_options({ account_id: account.id });
      if (sequence !== loadSequence) return;
      if (!response.ok) throw new Error(response.error || "自定义分类加载失败");
      groups = (response.groups || []).map((group) => ({ id: String(group.id), name: String(group.name) }));
      // 进入报表或重新加载时都不自动勾选分类，也不恢复上次运行的选择；仅保留本次页面上仍存在的手动勾选。
      selectedIds = new Set(selectedGroupIds());
      if (!groups.length) loadError = "当前账号没有可用的自定义分类，请确认权限后重新加载";
    } catch (error) {
      if (sequence !== loadSequence) return;
      groups = [];
      loadError = `分类加载失败：${error.message || String(error)}。请点击重新加载。`;
    } finally {
      if (sequence === loadSequence) {
        loading = false;
        renderGroups();
      }
    }
  }

  async function runReport() {
    const account = HQYL.activeAccount("mabang");
    if (!account) {
      HQYL.openAccountDialog("mabang", runReport);
      return;
    }
    if (loading || running) return;
    if (!selectedGroupIds().length) {
      HQYL.showToast("请选择至少一个自定义分类");
      return;
    }
    let periodSelection;
    try {
      periodSelection = periodPayload();
    } catch (error) {
      HQYL.showToast(error.message);
      return;
    }
    const outputRoot = $("groupOutputDir").value.trim();
    if (!outputRoot) {
      HQYL.showToast("请输入输出目录");
      $("groupOutputDir").focus();
      return;
    }
    await HQYL.startTask(async () => {
      HQYL.appendLog("准备启动菲律宾各组商品销量报表导出");
      const task = await HQYL.api().start_group_sales_report({
        account_id: account.id,
        ...periodSelection,
        output_dir: outputRoot,
        group_ids: selectedGroupIds(),
      });
      if (task.ok && task.context?.output_root) $("groupOutputDir").value = task.context.output_root;
      return task;
    });
  }

  async function chooseOutputDirectory() {
    try {
      const result = await HQYL.api().choose_output_dir($("groupOutputDir").value.trim());
      if (result.ok) $("groupOutputDir").value = result.path;
      else if (!result.cancelled) HQYL.showToast(result.error || "选择目录失败");
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  const page = {
    key: "group_sales",
    taskKey: "group_sales",
    title: "菲律宾各组销量报表",
    async init(info) {
      const settings = info.settings || {};
      const dates = info.date_range || {};
      $("groupOutputDir").value = settings.output_dir || "D:\\报表\\";
      setupPeriods(dates);
      // 每次进入报表都从空选择开始，不沿用配置文件里上一次运行保存的分类。
      selectedIds = new Set();
      accountId = HQYL.activeAccount("mabang")?.id || "";
      initialized = true;
      $("groupSalesForm").addEventListener("submit", (event) => { event.preventDefault(); return runReport(); });
      $("salesGroupSearch").addEventListener("input", renderGroups);
      $("salesGroupSearch").addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
      $("salesGroupSelect").addEventListener("change", (event) => {
        const input = event.target;
        if (input.type !== "checkbox") return;
        if (input.checked) selectedIds.add(input.value);
        else selectedIds.delete(input.value);
        updateGroupCount();
      });
      $("reloadGroupsBtn").addEventListener("click", loadGroups);
      $("selectAllGroupsBtn").addEventListener("click", () => { visibleGroups().forEach((group) => selectedIds.add(group.id)); renderGroups(); });
      $("clearGroupsBtn").addEventListener("click", () => { selectedIds.clear(); renderGroups(); });
      $("groupChooseOutputBtn").addEventListener("click", chooseOutputDirectory);
      $("groupOpenOutputBtn").addEventListener("click", () => HQYL.openOutput(outputFile || resultOutputDir));
      renderGroups();
      if (accountId) loadGroups();
    },
    onAccountsChanged() {
      const nextAccountId = HQYL.activeAccount("mabang")?.id || "";
      if (!initialized || nextAccountId === accountId) return;
      accountId = nextAccountId;
      ++loadSequence;
      loading = false;
      groups = [];
      selectedIds.clear();
      loadError = "";
      $("salesGroupSearch").value = "";
      renderGroups();
      if (accountId) loadGroups();
    },
    setRunning(value) {
      running = value;
      updateControls();
    },
    resetResult() {
      updateGroupCount();
      $("groupSalesWarning").hidden = true;
      $("groupOpenOutputBtn").disabled = true;
      outputFile = "";
      resultOutputDir = "";
    },
    applyResult(result) {
      $("skuCount").textContent = String(result.group_count ?? selectedGroupIds().length);
      $("recordCount").textContent = String(result.record_count ?? 0);
      outputFile = result.output_file || "";
      // Restored results must never replace the user's next export root.
      resultOutputDir = result.output_dir || "";
      $("outputFile").textContent = outputFile || "未生成";
      const notices = [];
      if (result.is_complete === false) {
        notices.push(result.completion_message || `有 ${result.failed_count} 项导出失败。`);
        if (outputFile) notices.push("请查看 Excel 中的「时段汇总」。");
      } else if (outputFile && result.period_count && result.csv_file_count) {
        $("statusText").textContent = `已导出 ${result.period_count} 个时段 · ${result.csv_file_count} 份 CSV · 1 份 Excel`;
      }
      if (result.warning_count > 0) {
        notices.push(`有 ${result.warning_count} 行商品未匹配到 NCM，销量明细已保留。请查看「商品资料待核对」。`);
      }
      $("groupSalesWarning").hidden = !notices.length;
      $("groupSalesWarning").textContent = notices.join(" ");
      $("groupOpenOutputBtn").disabled = !outputFile && !resultOutputDir;
    },
  };

  HQYL.boot(page);
})();
