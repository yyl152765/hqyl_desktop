(() => {
  const { $ } = HQYL;
  const tool = "mabang_order_weight_export";
  const siteNames = { TH: "泰国", PH: "菲律宾", MY: "马来西亚", ID: "印尼", VN: "越南" };
  const fieldNames = "店铺名、订单编号、商品总重量、重量、订单利润率、退货标识";
  let initialized = false;
  let accountId = "";
  let generation = 0;
  let loading = false;
  let running = false;
  let platforms = [];
  let outputFile = "";

  function checked(container) {
    return Array.from($(container).querySelectorAll("input:checked"), input => input.value);
  }

  function monthBounds(month) {
    const [year, number] = month.split("-").map(Number);
    const lastDay = new Date(Date.UTC(year, number, 0)).getUTCDate();
    return [month + "-01T00:00:00", month + "-" + lastDay + "T23:59:59"];
  }

  function syncMonth() {
    const start = $("weightStart").value;
    const end = $("weightEnd").value;
    const month = start.slice(0, 7);
    if (!month) { $("weightMonth").value = ""; return; }
    const [first, last] = monthBounds(month);
    $("weightMonth").value = (start === first || start + ":00" === first) && end === last ? month : "";
  }

  function updateControls() {
    const ids = checked("weightPlatforms");
    const countries = checked("weightCountries");
    const selected = platforms.filter(item => ids.includes(item.id));
    const shops = selected.reduce((total, item) =>
      total + countries.reduce((n, code) => n + Number(item.shops[code] || 0), 0), 0);
    $("platformSummary").textContent = selected.map(item => item.name).join("、") || "选择平台";
    if (platforms.length && !loading) $("platformStatus").textContent = "当前选择匹配 " + shops + " 家店铺";
    $("weightForm").querySelectorAll("input").forEach(input => { input.disabled = running; });
    $("refreshPlatforms").disabled = running || loading;
    $("chooseWeightDir").disabled = running;
    $("runWeightExport").disabled = running || loading || !shops || !$("weightOutputDir").value.trim();
    $("openWeightFile").disabled = !outputFile;
    $("openWeightDir").disabled = !outputFile;
  }

  async function loadPlatforms(previous) {
    const revision = ++generation;
    const id = accountId;
    platforms = [];
    $("weightPlatforms").replaceChildren();
    loading = Boolean(id);
    $("platformStatus").textContent = id ? "正在读取马帮授权店铺…" : "请先绑定马帮账号，再刷新平台。";
    updateControls();
    if (!id) return;
    try {
      const result = await HQYL.api().get_mabang_order_weight_platforms({ account_id: id });
      if (revision !== generation) return;
      if (!result.ok || result.account_id !== id) throw new Error(result.error || "平台列表与当前账号不一致");
      platforms = result.platforms || [];
      platforms.forEach(item => {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = item.id;
        input.checked = previous ? previous.includes(item.id) : item.name === "Lazada";
        label.append(input, document.createTextNode(item.name));
        $("weightPlatforms").append(label);
      });
      if (!platforms.length) $("platformStatus").textContent = "当前账号没有匹配五个站点的店铺。";
    } catch (error) {
      if (revision === generation) $("platformStatus").textContent = error.message || "读取平台失败，请刷新重试。";
    } finally {
      if (revision === generation) { loading = false; updateControls(); }
    }
  }

  async function startExport() {
    const id = HQYL.activeAccount("mabang")?.id;
    if (running || loading || !id) return;
    const start = $("weightStart").value;
    const end = $("weightEnd").value;
    if (!start || !end || start > end) { HQYL.showToast("请核对发货开始和结束时间"); return; }
    const payload = { account_id: id, start_time: start, end_time: end, platform_ids: checked("weightPlatforms"),
      countries: checked("weightCountries"), output_dir: $("weightOutputDir").value.trim() };
    $("platformPicker").open = false;
    await HQYL.startTask(() => HQYL.api().start_mabang_order_weight_export(payload), () => id === accountId);
  }

  const page = {
    key: tool, taskKeys: [tool], title: "出库订单重量核查",
    async init(info) {
      const config = info[tool];
      $("weightStart").value = config.start_time.replace(" ", "T");
      $("weightEnd").value = config.end_time.replace(" ", "T");
      $("weightOutputDir").value = config.output_dir;
      syncMonth();
      $("weightMonth").addEventListener("change", () => {
        if ($("weightMonth").value) {
          [$("weightStart").value, $("weightEnd").value] = monthBounds($("weightMonth").value);
        }
      });
      ["weightStart", "weightEnd"].forEach(id => $(id).addEventListener("input", syncMonth));
      $("weightForm").addEventListener("submit", event => { event.preventDefault(); startExport(); });
      $("weightPlatforms").addEventListener("change", updateControls);
      $("weightCountries").addEventListener("change", updateControls);
      $("weightOutputDir").addEventListener("input", updateControls);
      $("refreshPlatforms").addEventListener("click", () => {
        if (accountId) loadPlatforms(platforms.length ? checked("weightPlatforms") : null);
        else HQYL.openAccountDialog("mabang");
      });
      $("chooseWeightDir").addEventListener("click", async () => {
        const result = await HQYL.api().choose_scoped_output_dir({ tool, current_dir: $("weightOutputDir").value });
        if (result.ok) $("weightOutputDir").value = result.output_dir || result.path;
        else if (!result.cancelled) HQYL.showToast(result.error || "选择目录失败");
        updateControls();
      });
      $("openWeightFile").addEventListener("click", async () => {
        const result = await HQYL.api().open_path(outputFile);
        if (!result.ok) HQYL.showToast(result.error || "打开 Excel 失败");
      });
      $("openWeightDir").addEventListener("click", () => HQYL.openOutput(outputFile));
      initialized = true;
      accountId = HQYL.activeAccount("mabang")?.id || "";
      loadPlatforms();
    },
    onAccountsChanged() {
      const next = HQYL.activeAccount("mabang")?.id || "";
      if (!initialized || next === accountId) return;
      accountId = next;
      running = false;
      window.clearInterval(HQYL.state.pollTimer);
      HQYL.state.taskId = "";
      $("taskBadge").className = "status-pill idle";
      $("taskBadge").textContent = "待运行";
      $("statusText").textContent = "等待导出";
      $("logBox").textContent = "";
      page.resetResult();
      loadPlatforms();
      if (next) HQYL.restoreLatestTaskFromKeys([tool], ctx => accountId === next && page.taskContextFilter(ctx));
    },
    taskContextFilter(context) { return Boolean(accountId) && context.account_id === accountId; },
    setRunning(value) { running = value; updateControls(); },
    resetResult() {
      outputFile = "";
      $("weightResult").textContent = fieldNames;
      $("weightResultPeriod").hidden = true;
      $("weightRows").replaceChildren();
      $("weightResultTable").hidden = true;
      updateControls();
    },
    applyResult(result) {
      outputFile = result.output_file || "";
      $("weightRows").replaceChildren();
      for (const item of result.summary || []) {
        const row = $("weightRows").insertRow();
        [item.month, siteNames[item.country], item.shops, item.orders.toLocaleString()].forEach(value => {
          row.insertCell().textContent = value;
        });
      }
      $("weightResultTable").hidden = !result.summary?.length;
      $("weightResult").textContent = result.preview ? "界面演示，请在桌面端导出真实订单。"
        : "已导出 " + Number(result.order_count || 0).toLocaleString() + " 笔订单";
      $("weightResultPeriod").hidden = !result.start_time;
      if (result.start_time) {
        $("weightResultPeriod").textContent = result.scope + " · " + result.start_time + " 至 " + result.end_time;
      }
      updateControls();
    },
  };
  HQYL.boot(page);
})();
