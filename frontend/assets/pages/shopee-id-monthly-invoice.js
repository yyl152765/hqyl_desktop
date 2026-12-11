(() => {
  const $ = HQYL.$;
  const outputTool = "shopee_id_monthly_invoice";
  let profile = "", snapshot = null;
  let running = false, preparing = false, polling = false, revision = 0;
  let accountId = "", initialized = false;
  let outputSaveQueue = Promise.resolve();
  const excludedMonths = new Set();
  const countries = ["ID", "VN"];
  const countryLabel = code => ({ ID: "印尼", VN: "越南" }[code] || code || "—");
  const selectedCountries = () => countries.filter(code => $("country" + code).checked);
  const countrySummary = codes => codes.map(countryLabel).join(" / ");
  const deliveryFailed = result => !result?.preview
    && ["complete", "complete_with_unavailable", "incomplete", "failed"].includes(result?.status)
    && ["failed", "partial", "pending"].includes(result?.delivery_status);

  function monthRange() {
    const start = $("invoiceMonth").value.trim();
    const end = $("invoiceEndMonth").value.trim() || start;
    const valid = value => /^\d{4}-(0[1-9]|1[0-2])$/.test(value) && Number(value.slice(0, 4)) > 0;
    if (!valid(start) || !valid(end)) throw new Error("请选择有效的起始和结束月份。");
    if (start > end) throw new Error("起始月份不能晚于结束月份。");
    if ($("invoiceMonth").max && end > $("invoiceMonth").max) throw new Error("仅支持已结束的完整自然月。");
    const ordinal = value => Number(value.slice(0, 4)) * 12 + Number(value.slice(5)) - 1;
    const months = [];
    for (let i = ordinal(start); i <= ordinal(end); i++) {
      months.push(`${String(Math.floor(i / 12)).padStart(4, "0")}-${String(i % 12 + 1).padStart(2, "0")}`);
    }
    return months;
  }
  const selectedMonths = () => monthRange().filter(month => !excludedMonths.has(month));
  const monthPayload = () => ({ month: selectedMonths()[0], months: selectedMonths() });

  function renderMonthChoices() {
    const choices = $("monthChoices");
    choices.replaceChildren();
    let months;
    try { months = monthRange(); } catch (_) { return; }
    months.forEach(month => {
      const label = document.createElement("label");
      label.style = "display:inline-flex;align-items:center;gap:6px;margin:4px 12px 4px 0";
      const input = document.createElement("input");
      input.type = "checkbox";
      input.style = "width:auto";
      input.checked = !excludedMonths.has(month);
      input.disabled = busy();
      input.addEventListener("change", () => {
        if (input.checked) excludedMonths.delete(month); else excludedMonths.add(month);
        invalidate();
      });
      label.appendChild(input);
      const text = document.createElement("span");
      text.textContent = month;
      label.appendChild(text);
      choices.appendChild(label);
    });
    $("monthSummary").textContent = `已选 ${months.filter(month => !excludedMonths.has(month)).length} 个月，每店按月份依次下载`;
  }

  const busy = () => running || preparing;
  const activeId = () => HQYL.activeAccount("ziniao")?.id || "";
  const allStores = () => ["all_selected", "all_indonesia"].includes($("storeScope").value);
  const selectionPayload = () => ({
    store_scope: $("storeScope").value,
    countries: selectedCountries(),
    store_names: allStores() ? "" : $("storeNames").value.trim(),
  });
  const accountPayload = () => ({
    account_id: activeId(),
    client_path: $("clientPath").value.trim(),
    webdriver_path: $("driverPath").value.trim(),
  });

  function ensureAccount(continuation) {
    if (activeId()) return true;
    HQYL.openAccountDialog("ziniao", continuation);
    return false;
  }

  async function call(method, payload) {
    const result = await HQYL.api()[method](payload);
    if (!result.ok) throw new Error(result.error || "操作失败");
    return result;
  }

  function validation() {
    const rawNames = $("storeNames").value;
    const outDir = $("outputDir").value.trim();
    try { if (!selectedMonths().length) return "请至少勾选一个账单月份。"; }
    catch (error) { return error.message; }
    if (!selectedCountries().length) return "请至少选择一个国家。";
    if (!outDir) return "请设置输出目录。";
    if (![1, 2, 3, 4, 5].includes(Number($("maxWorkers").value))) return "请选择同时运行的店铺数（1–5）。";
    if (allStores()) return "";
    const lines = rawNames.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    if (!lines.length) {
      return "请至少输入一个所选国家的 Shopee 店铺名或国家店号简称。";
    }
    if (new Set(lines.map(item => item.toLowerCase())).size !== lines.length) {
      return "店铺名称不能重复，请检查输入。";
    }
    return "";
  }

  function controls() {
    const disabled = busy();
    ["countryID", "countryVN", "invoiceMonth", "invoiceEndMonth", "maxWorkers", "storeScope", "storeNames", "outputDir", "chooseOutputBtn", "chooseClientBtn", "chooseDriverBtn"].forEach(id => {
      $(id).disabled = disabled;
    });
    $("namesPanel").hidden = allStores();
    $("storeNames").disabled = disabled || allStores();
    $("previewBtn").textContent = allStores() ? "查看全部店铺" : "预览匹配店铺";
    $("startBtn").textContent = allStores() ? "开始处理全部店铺" : "开始下载";
    const hasBasicInputs = Boolean($("invoiceMonth").value.trim() && (allStores() || $("storeNames").value.trim()));
    $("previewBtn").disabled = disabled || !hasBasicInputs || !selectedCountries().length;
    $("startBtn").disabled = disabled || Boolean(validation());
    $("retryBtn").disabled = disabled || !activeId() || !snapshot?.can_retry || (Boolean(profile) && snapshot.profile !== profile);
    $("supplementBtn").disabled = disabled || !activeId() || !snapshot?.can_supplement || (Boolean(profile) && snapshot.profile !== profile);
    $("openDirectoryBtn").disabled = !snapshot?.output_dir || Boolean(snapshot?.preview);
    $("openDeliveryBtn").disabled = !snapshot?.delivery_dir || Boolean(snapshot?.preview);
    $("buildDeliveryBtn").disabled = disabled || !activeId() || !snapshot?.can_build_delivery
      || !snapshot?.manifest_path || Boolean(snapshot?.preview) || (Boolean(profile) && snapshot.profile !== profile);
    renderMonthChoices();
  }

  function showIssue(message) {
    $("startIssues").hidden = !message;
    $("startIssues").textContent = message || "";
  }

  function showPreview(message) {
    $("previewBox").hidden = !message;
    $("previewBox").textContent = message || "";
  }

  function invalidate() {
    revision++;
    showIssue("");
    showPreview("");
    controls();
  }

  function saveOutputDir() {
    const output_dir = $("outputDir").value.trim();
    if (!output_dir || typeof HQYL.api().save_scoped_output_dirs !== "function") {
      return Promise.resolve();
    }
    const operation = outputSaveQueue
      .catch(() => {})
      .then(() => call("save_scoped_output_dirs", { tool: outputTool, output_dir }));
    outputSaveQueue = operation;
    return operation;
  }

  async function prepare(action) {
    if (busy()) return;
    preparing = true;
    controls();
    try {
      await action();
    } catch (error) {
      showIssue(error.message || String(error));
      HQYL.showToast(error.message || String(error));
    } finally {
      preparing = false;
      controls();
    }
  }

  async function openPath(path) {
    if (!path) return;
    try {
      await call("open_path", path);
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  function render(result) {
    if (!result || typeof result !== "object") return;
    snapshot = result;
    $("storeCount").textContent = String(result.store_count || 0);
    $("batchScope").textContent = `${countrySummary(result.countries || ["ID"])} · ${(result.months || [result.month]).filter(Boolean).length} 个月 · 共 ${result.task_count || result.store_count || 0} 个店铺月份 · 最多并发 ${result.max_workers || 5} 家`;
    $("completedCount").textContent = String(result.completed_count || 0);
    $("noDataCount").textContent = `无账单 ${result.empty_month_count || 0} · 待补税票 ${result.unavailable_count || 0} · 失败 ${result.failed_count || 0}`;
    const originalCount = Array.isArray(result.output_files)
      ? new Set(result.output_files.filter(path => typeof path === "string" && path)).size
      : Number(result.file_count || 0);
    $("recordCount").textContent = originalCount.toLocaleString();
    $("recordLabel").textContent = result.preview ? "示例文件数" : "已保存原件";
    $("invoiceBreakdown").textContent = `收入报表 ${result.income_report_count || 0} 组 · Master ${result.master_invoice_count || 0} · Tax ${result.tax_invoice_count || 0}`;
    const deliveryLabels = { success: "财务交付已生成", complete: "财务交付已生成", partial: "财务交付部分完成", failed: "财务交付生成失败", pending: "财务交付待生成", preview: "界面演示，未生成真实文件" };
    const onlyUnavailable = result.status === "complete_with_unavailable" && result.execution_complete !== false;
    $("deliveryMessage").textContent = result.preview
      ? "界面演示，未下载或生成真实文件。"
      : [deliveryLabels[result.delivery_status] || "尚未生成财务交付文件。", result.delivery_error || "",
         deliveryFailed(result) ? (onlyUnavailable
           ? "平台未提供的税票需点击“补查税票”；已有原件的交付文件可本地重新生成。"
           : "可点击“重新生成财务交付”校验并修复，无需重新下载。") : ""].filter(Boolean).join("；");
    $("outputFile").textContent = onlyUnavailable ? "可用文件已保存" : result.is_complete ? "下载已完成" : (result.file_count ? "部分已保存" : "未完成");
    $("batchLabel").textContent = result.run_id || "尚无批次";
    $("resultMessage").textContent =
      result.status === "running"
        ? `最多同时运行 ${result.max_workers || 5} 家店铺，每店依次处理所选月份；下方按店铺和月份显示进度。`
        : result.status === "interrupted"
          ? "上次批次已中断，已下载的文件已保留，可点击重试继续未完成店铺。"
          : (result.completion_message || "批次已结束");

    if (!running && !["running", "pending"].includes(result.status)) {
      $("taskBadge").className = `status-pill ${result.is_complete || onlyUnavailable ? "success" : "failed"}`;
      $("taskBadge").textContent = onlyUnavailable ? "已完成，可补查税票" : result.is_complete ? "已完成" : "结果不完整";
      $("statusText").textContent = result.is_complete ? "文件已校验，无账单店铺已跳过" : onlyUnavailable ? "可用文件已保存，可稍后补查税票" : "可处理失败项后重试";
    }

    if (!running && result.status !== "running" && deliveryFailed(result)) {
      $("taskBadge").className = "status-pill failed";
      $("taskBadge").textContent = "财务交付待处理";
      $("outputFile").textContent = "交付未完成";
      $("statusText").textContent = "已下载原件保留，请查看财务交付说明";
    }
    if (result.preview) {
      $("taskBadge").className = "status-pill idle";
      $("taskBadge").textContent = "界面演示";
      $("outputFile").textContent = "演示数据";
      $("statusText").textContent = "未处理真实文件";
    }

    const labels = {
      preview: "示例",
      pending: "等待",
      running: "运行中",
      success: "成功",
      unavailable: "平台未提供税票",
      no_data: "旧批次待核对",
      empty_month: "当月无账单，已跳过",
      failed: "失败",
    };
    const body = $("storeResults");
    body.replaceChildren();
    (result.stores || []).forEach(store => {
      const bundledIncome = (store.files || []).some(file => file.invoice_type === "income_report"
        && Array.isArray(file.income_components) && file.income_components.length === 2
        && new Set(file.income_components.map(component => component.component)).size === 2
        && file.income_components.every(component => ["main", "shopee_xi"].includes(component.component)));
      const row = document.createElement("tr");
      const countryCell = document.createElement("td");
      countryCell.textContent = countryLabel(store.country || "ID");
      row.appendChild(countryCell);
      const nameCell = document.createElement("td");
      nameCell.textContent = store.store_name || "—";
      const sub = document.createElement("small");
      const req = store.requested_name && store.requested_name !== store.store_name ? `输入：${store.requested_name} · ` : "";
      sub.textContent = `${req}ID ${store.store_id}`;
      nameCell.appendChild(sub);
      row.appendChild(nameCell);

      const monthCell = document.createElement("td");
      monthCell.textContent = store.month || result.month || "—";
      row.appendChild(monthCell);

      const statusCell = document.createElement("td");
      statusCell.textContent = labels[store.status] || store.status || "—";
      row.appendChild(statusCell);

      const incomeCell = document.createElement("td");
      incomeCell.textContent = bundledIncome ? `${store.income_report_count || 0} 组（双本）` : `${store.income_report_count || 0} 份`;
      row.appendChild(incomeCell);

      const rowCountCell = document.createElement("td");
      rowCountCell.textContent = store.row_count == null ? "—" : String(store.row_count);
      row.appendChild(rowCountCell);

      const masterCell = document.createElement("td");
      masterCell.textContent = `${store.master_invoice_count || 0} 份`;
      row.appendChild(masterCell);

      const taxCell = document.createElement("td");
      taxCell.textContent = store.evidence?.tax_invoice_policy === "not_applicable"
        ? "不适用" : `${store.tax_invoice_count || 0} 份`;
      row.appendChild(taxCell);

      const folderCell = document.createElement("td");
      [[store.delivery_dir, "财务交付"], [store.store_output_dir, "原始文件"]].forEach(([path, label]) => {
        if (!path || result.preview) return;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "secondary compact-btn";
        btn.textContent = label;
        btn.addEventListener("click", () => openPath(path));
        folderCell.appendChild(btn);
      });
      if (!folderCell.childNodes.length) folderCell.textContent = "—";
      row.appendChild(folderCell);

      const noteCell = document.createElement("td");
      if (store.error) {
        noteCell.textContent = store.error;
      } else if (store.status === "empty_month") {
        noteCell.textContent = `${store.month || result.month || ""} 收入报表、服务费账单和税票均已核对为空`;
      } else if (store.status === "no_data") {
        noteCell.textContent = "旧批次仅确认无税票，请重试核对收入报表";
      } else if (store.status === "success") {
        noteCell.textContent = `已校验 ${store.income_report_count || 0} 组收入报表、${(store.master_invoice_count || 0) + (store.tax_invoice_count || 0)} 份 PDF${store.evidence?.empty_text === "No receipt found" ? "（当月无税票）" : ""}${store.evidence?.income_no_data ? "（当月无收入报表）" : ""} (SHA-256)`;
      } else {
        noteCell.textContent = "—";
      }
      if (bundledIncome) {
        noteCell.textContent = `${noteCell.textContent === "—" ? "" : noteCell.textContent + "；"}收入来源为普通收入与 ShopeeXI 两本，财务交付合成一份 Excel，分别保留全部工作表`;
      }
      if (store.delivery_error) {
        noteCell.textContent = `${noteCell.textContent === "—" ? "" : noteCell.textContent + "；"}财务交付：${store.delivery_error}`;
      }
      row.appendChild(noteCell);

      body.appendChild(row);
    });
    if (!body.childNodes.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 10;
      cell.textContent = "尚未运行";
      row.appendChild(cell);
      body.appendChild(row);
    }
    controls();
  }

  async function previewStores() {
    if (busy()) return;
    if (!ensureAccount(previewStores)) return;
    if (!selectedCountries().length) { showIssue("请至少选择一个国家。"); return; }
    await prepare(async () => {
      showIssue("");
      showPreview("");
      const payload = {
        ...accountPayload(),
        ...monthPayload(),
        ...selectionPayload(),
      };
      const version = revision;
      const result = await call("preview_shopee_id_monthly_invoice_stores", payload);
      if (version !== revision || payload.account_id !== activeId()) return;
      if (result.issues && result.issues.length) {
        const issueText = result.issues.map(item => `${item.name}：${item.error}`).join("\n");
        showIssue(issueText);
      }
      const excluded = Number(result.excluded_count || 0);
      const selectionNotice = [
        Number.isSafeInteger(excluded) && excluded > 0 ? `另有 ${excluded} 家店铺未纳入本批。` : "",
        typeof result.selection_notice === "string" ? result.selection_notice.trim() : "",
      ].filter(Boolean).join(" ");
      if (result.stores && result.stores.length) {
        const matchedText = result.stores.slice(0, 10)
          .map(item => `${item.requested_name || item.store_name} → ${item.store_name} (ID ${item.store_id})`)
          .join("；");
        const remaining = result.stores.length > 10 ? `；另有 ${result.stores.length - 10} 家` : "";
        showPreview(`当前账号在 ${countrySummary(payload.countries)} 共匹配 ${result.stores.length} 家 Shopee 店铺：${matchedText}${remaining}。启动时会重新核对店铺名单。${selectionNotice ? " " + selectionNotice : ""}`);
      } else if (selectionNotice) {
        showPreview(selectionNotice);
      }
    });
  }

  async function updateProgress(path) {
    if (polling || !path) return;
    polling = true;
    const version = revision;
    try {
      const request = { ...accountPayload(), manifest_path: path };
      const result = await call("get_shopee_id_monthly_invoice_progress", request);
      if (!result.result) return;
      if (version === revision && request.account_id === activeId() && (!profile || result.result.profile === profile)) {
        render(result.result);
      }
    } catch (error) {
      if (version === revision) {
        $("resultMessage").textContent = `读取进度失败：${error.message}`;
      }
    } finally {
      polling = false;
    }
  }

  async function start(retry = false) {
    if (busy()) return;
    if (!retry) {
      const err = validation();
      if (err) {
        showIssue(err);
        return;
      }
    }
    if (!ensureAccount(() => start(retry))) return;
    const payload = {
      ...accountPayload(),
      ...(retry
        ? { manifest_path: snapshot?.manifest_path, retry_mode: retry === "supplement" ? "supplement" : "failed" }
        : {
            ...monthPayload(),
            max_workers: Number($("maxWorkers").value),
            ...selectionPayload(),
            output_dir: $("outputDir").value.trim(),
          }),
    };
    const version = ++revision;
    showIssue("");
    $("connectionNotice").textContent = retry
      ? (retry === "supplement" ? "只补查本批平台未提供税票的店铺月份…" : "只恢复本批失败或中断的店铺月份，跳过成功、无账单和平台未提供税票项…")
      : "正在核对紫鸟账号下所选国家的 Shopee 店铺并启动下载…";
    await HQYL.startTask(
      async () => {
        try {
          if (!retry) await saveOutputDir();
          const task = await call(
            retry ? "retry_shopee_id_monthly_invoice" : "start_shopee_id_monthly_invoice",
            payload
          );
          if (version === revision && payload.account_id === activeId()) {
            profile = task.context?.profile || profile;
            $("connectionNotice").textContent = "任务已启动，按店铺并行、按月份依次下载；失败重试和补查税票分别处理。";
          }
          return task;
        } catch (error) {
          if (version === revision && payload.account_id === activeId()) {
            showIssue(error.message || String(error));
            $("connectionNotice").textContent = "启动未完成，请按提示处理后重新开始。";
          }
          throw error;
        }
      },
      () => version === revision && payload.account_id === activeId()
    );
    controls();
  }

  async function buildDelivery() {
    if (busy() || !snapshot?.manifest_path || !snapshot?.can_build_delivery || snapshot.preview) return;
    if (!ensureAccount(buildDelivery)) return;
    if (profile && snapshot.profile !== profile) return;
    const request = { account_id: activeId(), manifest_path: snapshot.manifest_path };
    const version = ++revision;
    await prepare(async () => {
      try {
        const response = await call("build_shopee_monthly_delivery", request);
        if (version !== revision || request.account_id !== activeId()) return;
        if (response.result && (!profile || response.result.profile === profile)) render(response.result);
      } catch (error) {
        if (version === revision && request.account_id === activeId()) throw error;
      }
    });
  }

  async function loadInfo() {
    const request = accountPayload();
    const version = revision;
    try {
      const result = await call("get_shopee_id_monthly_invoice_info", request);
      if (version !== revision || request.account_id !== activeId()) return;
      profile = result.profile || "";
      if (!$("invoiceMonth").value) $("invoiceMonth").value = result.default_month || "";
      $("invoiceMonth").max = result.default_month || "";
      $("invoiceEndMonth").max = result.default_month || "";
      if (!$("clientPath").value) $("clientPath").value = result.client_path || "";
      if (!$("driverPath").value) $("driverPath").value = result.webdriver_path || "";
      if (!$("outputDir").value.trim()) $("outputDir").value = result.output_dir || "";
      if (result.latest) render(result.latest);
    } catch (error) {
      if (version === revision) $("connectionNotice").textContent = error.message || String(error);
    }
    controls();
  }

  const page = {
    key: "shopee_id_monthly_invoice",
    taskKey: "shopee_id_monthly_invoice",
    title: "Shopee月度账单与税票下载",
    taskContextFilter: context =>
      Boolean(activeId()) &&
      context.account_id === activeId() &&
      (!profile || !context.profile || context.profile === profile),
    async init() {
      accountId = activeId();
      if (!$("storeScope").value) $("storeScope").value = "all_selected";
      if (!selectedCountries().length) $("countryID").checked = true;
      countries.forEach(code => $("country" + code).addEventListener("change", invalidate));
      if (!$("maxWorkers").value) $("maxWorkers").value = "5";
      $("storeScope").addEventListener("change", invalidate);
      $("exportForm").addEventListener("submit", event => {
        event.preventDefault();
        void start(false);
      });
      ["invoiceMonth", "invoiceEndMonth"].forEach(id => {
        $(id).addEventListener("input", () => { excludedMonths.clear(); invalidate(); });
      });
      ["storeNames", "maxWorkers"].forEach(id => {
        $(id).addEventListener("input", invalidate);
      });
      $("outputDir").addEventListener("input", () => {
        showIssue("");
        controls();
      });
      $("outputDir").addEventListener("change", () => {
        void saveOutputDir().catch(error => showIssue(error.message || String(error)));
      });
      $("chooseOutputBtn").addEventListener("click", () =>
        prepare(async () => {
          await outputSaveQueue.catch(() => {});
          const result = await HQYL.api().choose_scoped_output_dir({
            tool: outputTool,
            kind: "output",
            current_dir: $("outputDir").value.trim(),
          });
          if (result.ok) {
            $("outputDir").value = result.path;
            controls();
          } else if (!result.cancelled) {
            throw new Error(result.error);
          }
        })
      );
      [
        ["chooseClientBtn", "clientPath", "choose_client_path"],
        ["chooseDriverBtn", "driverPath", "choose_driver_path"],
      ].forEach(([button, input, method]) => {
        $(button).addEventListener("click", () =>
          prepare(async () => {
            const result = await HQYL.api()[method]();
            if (result.ok) {
              $(input).value = result.path;
              invalidate();
            } else if (!result.cancelled) {
              throw new Error(result.error);
            }
          })
        );
      });
      $("previewBtn").addEventListener("click", () => void previewStores());
      $("openDeliveryBtn").addEventListener("click", () => openPath(snapshot?.delivery_dir));
      $("buildDeliveryBtn").addEventListener("click", () => void buildDelivery());
      $("openDirectoryBtn").addEventListener("click", () => openPath(snapshot?.output_dir));
      $("retryBtn").addEventListener("click", () => void start(true));
      $("supplementBtn").addEventListener("click", () => void start("supplement"));
      initialized = true;
      await loadInfo();
      controls();
    },
    onAccountsChanged() {
      if (!initialized || accountId === activeId()) return;
      accountId = activeId();
      profile = "";
      running = false;
      invalidate();
      page.resetResult();
      $("logBox").textContent = "";
      $("taskBadge").className = "status-pill idle";
      $("taskBadge").textContent = "待运行";
      $("statusText").textContent = "已切换账号，请核对店铺范围";
      $("connectionNotice").textContent = "账号已切换，开始下载时将使用当前紫鸟账号匹配所选国家的 Shopee 店铺。";
      $("resultMessage").textContent = "所选账号尚未加载批次。";
      void loadInfo();
    },
    setRunning(value) {
      running = value;
      controls();
    },
    resetResult() {
      snapshot = null;
      $("storeResults").replaceChildren();
      $("storeCount").textContent = "0";
      $("batchScope").textContent = "最多同时运行 5 家店铺";
      $("completedCount").textContent = "0";
      $("recordCount").textContent = "0";
      $("recordLabel").textContent = "已保存原件";
      $("noDataCount").textContent = "无账单 0 · 待补税票 0 · 失败 0";
      $("invoiceBreakdown").textContent = "收入报表 0 组 · Master 0 · Tax 0";
      $("outputFile").textContent = "未生成";
      $("batchLabel").textContent = "准备新任务";
      $("deliveryMessage").textContent = "尚未生成财务交付文件。";
      $("resultMessage").textContent = "正在启动，请稍候…";
      controls();
    },
    onTaskUpdate(task) {
      if (task.context?.account_id === activeId() && task.context?.manifest_path) {
        void updateProgress(task.context.manifest_path);
      }
    },
    applyResult(result) {
      if (result && result.manifest_path && (!profile || !result.profile || result.profile === profile)) {
        revision++;
        render(result);
      }
    },
  };
  HQYL.boot(page);
})();
