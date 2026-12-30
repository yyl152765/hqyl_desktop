(() => {
  const { $ } = HQYL;
  const tool = "kec_bill_download";
  const monthPattern = /^(?!9999)[1-9]\d{3}-(0[1-9]|1[0-2])$/;
  let running = false;
  let stopping = false;
  let currentTask = null;
  let outputFile = "";

  function selectedAccounts() {
    const kec = HQYL.activeAccount("kec");
    const mail = HQYL.vendorAccounts("mail").find(item => item.id === kec?.extra?.mail_account_id);
    return { kec, mail };
  }

  function renderAccounts() {
    const { kec, mail } = selectedAccounts();
    const needsMail = HQYL.vendorAccounts("mail").length === 0;
    $("kecAccount").textContent = kec ? (kec.name === kec.username ? kec.username : `${kec.name} · ${kec.username}`) : "尚未绑定 KEC 账号";
    $("linkedMail").textContent = mail ? `验证码邮箱 · ${mail.username}`
      : needsMail ? "请先添加网易 163 邮箱，再关联 KEC 账号" : "请在 KEC 账号中选择接收验证码的邮箱";
    $("manageAccount").href = needsMail ? "settings.html?focus=mail" : "settings.html?focus=kec";
    $("manageAccount").textContent = needsMail ? "添加邮箱" : !kec ? "绑定 KEC" : mail ? "管理账号" : "关联邮箱";
    updateControls();
  }

  function previousMonth() {
    const now = new Date(Date.now() + 8 * 3600000);
    return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 0)).toISOString().slice(0, 7);
  }

  function range(month, before, after) {
    if (!monthPattern.test(month)) return "请选择月份";
    const [year, number] = month.split("-").map(Number);
    const date = (m, d) => new Date(Date.UTC(year, m, d)).toISOString().slice(0, 10);
    return `${date(number - 1, 1 - before)} 至 ${date(number, after)}`;
  }

  function readOptions() {
    const outbound = $("outbound").checked;
    return {
      month: $("month").value,
      inbound: $("inbound").checked,
      outbound,
      before_days: outbound ? $("beforeDays").valueAsNumber : 0,
      after_days: outbound ? $("afterDays").valueAsNumber : 0,
      full_columns: $("columns").value === "full",
      reuse_reports: outbound && $("reuseReports").checked,
      output_dir: $("outputDir").value.trim(),
    };
  }

  function updateControls() {
    const options = readOptions();
    const { kec, mail } = selectedAccounts();
    const validDays = [options.before_days, options.after_days].every(day => Number.isInteger(day) && day >= 0 && day <= 31);
    $("columnHint").hidden = !options.full_columns || !options.outbound;
    $("inboundRange").textContent = options.inbound ? range(options.month, 0, 0) : "不下载";
    $("outboundRange").textContent = !options.outbound ? "不下载" : validDays
      ? range(options.month, options.before_days, options.after_days) : "请检查扩展天数";
    $("downloadForm").querySelectorAll("input, select, #chooseDirBtn").forEach(input => { input.disabled = running; });
    $("beforeDays").disabled = $("afterDays").disabled = running || !options.outbound;
    $("reuseSection").hidden = !options.outbound;
    $("reuseReports").disabled = running || !options.outbound;
    let hint = "";
    if (!options.inbound && !options.outbound) hint = "请至少选择一种明细";
    else if (!monthPattern.test(options.month)) hint = "请填写有效的账单月份";
    else if (!validDays) hint = "扩展天数应为 0 至 31 之间的整数";
    else if (!options.output_dir) hint = "请选择输出目录";
    $("formHint").textContent = hint;
    $("formHint").hidden = !hint;
    $("downloadBtn").disabled = running || !kec || !mail || Boolean(hint);
    $("downloadBtn").textContent = running ? "下载中…" : "开始下载";
    $("stopBtn").hidden = !running;
    $("stopBtn").disabled = !running || stopping || !currentTask?.cancellable;
    $("stopBtn").textContent = stopping ? "正在停止…" : "停止下载";
    $("openFileBtn").disabled = $("openDirBtn").disabled = !outputFile;
  }

  function showCodeForm(visible) {
    if (!visible) $("mailCode").value = "";
    if (visible === !$("mailCodeForm").hidden) return;
    $("mailCodeForm").hidden = !visible;
    if (visible) {
      $("submitCodeBtn").disabled = false;
      $("mailCode").focus();
    }
  }

  async function submitCode(event) {
    event.preventDefault();
    const id = currentTask?.id;
    if (!id || !running || stopping || !currentTask.waiting_for_code || $("submitCodeBtn").disabled) return;
    const code = $("mailCode").value;
    $("mailCode").value = "";
    $("submitCodeBtn").disabled = true;
    try {
      const response = await HQYL.api().submit_kec_mail_code(id, code);
      if (id !== currentTask?.id || !running || stopping) return;
      if (response.ok) showCodeForm(false);
      else HQYL.showToast(response.error || "验证码提交失败");
    } catch {
      HQYL.showToast("验证码提交失败，请检查客户端连接");
    } finally {
      if (id === currentTask?.id) $("submitCodeBtn").disabled = false;
    }
  }

  async function stopDownload() {
    if ($("stopBtn").disabled) return;
    const id = currentTask.id;
    stopping = true;
    updateControls();
    try {
      const response = await HQYL.api().stop_kec_bill_download(id);
      if (id !== currentTask?.id || !running) return;
      if (!response.ok) throw new Error(response.error || "停止失败");
      showCodeForm(false);
    } catch (error) {
      if (id !== currentTask?.id || !running) return;
      stopping = false;
      HQYL.showToast(error.message || "停止失败，请重试");
      updateControls();
    }
  }

  async function startDownload(event) {
    event.preventDefault();
    updateControls();
    if ($("downloadBtn").disabled) return;
    const payload = readOptions();
    const task = await HQYL.startTask(() => HQYL.api().start_kec_bill_download(payload));
    if (!task) {
      running = false;
      updateControls();
      $("statusText").textContent = "启动失败";
      $("resultMessage").textContent = "未能启动下载，请查看运行日志。";
    }
  }

  async function chooseDirectory() {
    try {
      const result = await HQYL.api().choose_scoped_output_dir({ tool, current_dir: $("outputDir").value.trim() });
      if (result.ok) $("outputDir").value = result.output_dir || result.path;
      else if (!result.cancelled) HQYL.showToast(result.error || "选择目录失败");
      updateControls();
    } catch {
      HQYL.showToast("无法打开目录选择窗口，请手动填写输出目录");
    }
  }

  HQYL.boot({
    key: tool,
    title: "KEC 账单数据下载",
    taskKeys: [tool],
    taskContextFilter(context) {
      return Boolean(context.account_id) && context.account_id === HQYL.activeAccount("kec")?.id;
    },
    onAccountsChanged: renderAccounts,
    init(info) {
      $("month").value = previousMonth();
      $("outputDir").value = info[tool]?.output_dir || info.settings?.output_dir || "";
      $("downloadForm").addEventListener("input", updateControls);
      $("downloadForm").addEventListener("submit", startDownload);
      $("mailCodeForm").addEventListener("submit", submitCode);
      $("stopBtn").addEventListener("click", stopDownload);
      $("chooseDirBtn").addEventListener("click", chooseDirectory);
      $("openDirBtn").addEventListener("click", () => HQYL.openOutput(outputFile));
      $("openFileBtn").addEventListener("click", async () => {
        const response = await HQYL.api().open_path(outputFile);
        if (!response.ok) HQYL.showToast(response.error || "无法打开 Excel");
      });
      updateControls();
    },
    setRunning(value) {
      running = value;
      if (!value) {
        stopping = false;
        showCodeForm(false);
      }
      updateControls();
    },
    onTaskUpdate(task) {
      currentTask = task;
      const live = ["running", "pending"].includes(task.status);
      if (task.stop_requested) stopping = true;
      showCodeForm(live && !stopping && task.waiting_for_code === true);
      if (live) $("resultMessage").textContent = stopping ? "正在停止下载…" : task.waiting_for_code ? "等待输入验证码" : "正在下载，请查看运行日志。";
      if (task.status === "failed") $("resultMessage").textContent = "下载失败，请查看运行日志。";
    },
    onTaskRestored(task) {
      const context = task.context;
      $("month").value = context.month;
      $("inbound").checked = context.inbound;
      $("outbound").checked = context.outbound;
      $("beforeDays").value = context.outbound ? context.before_days : 3;
      $("afterDays").value = context.outbound ? context.after_days : 3;
      $("columns").value = context.full_columns ? "full" : "compact";
      $("reuseReports").checked = Boolean(context.reuse_reports);
      $("outputDir").value = context.output_dir;
      updateControls();
    },
    resetResult() {
      currentTask = null;
      outputFile = "";
      stopping = false;
      showCodeForm(false);
      $("resultPath").hidden = true;
      $("resultPath").textContent = "";
      $("resultMessage").textContent = "正在启动下载…";
      for (const id of ["inboundCount", "outboundCount", "excludedCount"]) $(id).textContent = "—";
    },
    applyResult(result) {
      outputFile = result.output_file || "";
      const count = value => value == null ? "—" : Number(value).toLocaleString("zh-CN");
      $("inboundCount").textContent = currentTask.context.inbound ? count(result.inbound_count) : "—";
      $("outboundCount").textContent = currentTask.context.outbound ? count(result.outbound_count) : "—";
      $("excludedCount").textContent = count(result.excluded_count);
      $("resultMessage").textContent = result.message || result.completion_message || (result.stopped ? "已停止下载" : outputFile ? "下载完成" : "未生成文件");
      $("resultPath").hidden = !outputFile;
      $("resultPath").textContent = outputFile;
      updateControls();
    },
  });
})();
