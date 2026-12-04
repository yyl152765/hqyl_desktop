(() => {
  const $ = HQYL.$;
  const ORDER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_\-]{3,63}$/;
  const HEADER_PREFIXES = [
    "订单编号",
    "订单号",
    "平台订单编号",
    "平台订单号",
    "平台订单id",
    "orderid",
    "ordernumber",
    "platformorderid",
    "交易号",
  ];
  let maxBatch = 2000;
  let maxPaste = 10000;
  let maxFile = 50000;

  let outputDir = "";
  let resultOutputDir = "";
  let outputFile = "";
  let parsedFile = null;
  let running = false;
  let pasteDebounceTimer = 0;

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
  }

  function basename(path) {
    return String(path || "").split(/[\\/]/).pop() || "";
  }

  function isHeaderToken(token) {
    const folded = token.replace(/[\s_\-:：]/g, "").toLowerCase();
    if (!folded) return false;
    return HEADER_PREFIXES.some((prefix) => folded === prefix || folded.startsWith(prefix));
  }

  function parsePastedStats() {
    const raw = $("orderText").value || "";
    const seen = new Set();
    let duplicates = 0;
    let invalid = 0;
    if (!raw.trim()) {
      return { count: 0, duplicates: 0, invalid: 0 };
    }
    const tokens = raw.split(/[\s,，;；、|]+/);
    for (let i = 0; i < tokens.length; i += 1) {
      const token = tokens[i].trim();
      if (!token || isHeaderToken(token)) continue;
      if (!ORDER_PATTERN.test(token)) {
        invalid += 1;
        continue;
      }
      if (seen.has(token)) {
        duplicates += 1;
        continue;
      }
      seen.add(token);
    }
    return { count: seen.size, duplicates, invalid };
  }

  function updateOrderCount() {
    const summaryEl = $("fileParseSummary");
    if (parsedFile) {
      const count = Number(parsedFile.order_count) || 0;
      const overLimit = count > maxFile;
      $("orderCount").textContent = String(count);
      const parts = [`有效 ${count} 个`];
      if (parsedFile.duplicate_count) parts.push(`重复 ${parsedFile.duplicate_count} 行`);
      if (parsedFile.invalid_count) parts.push(`无效 ${parsedFile.invalid_count} 行`);
      if (overLimit) parts.push(`超出上限 ${maxFile}`);
      $("orderCountHint").textContent = parts.join(" · ");
      summaryEl.textContent = overLimit
        ? `文件「${parsedFile.name}」包含 ${count} 个订单编号，超过文件导入上限 ${maxFile} 个，请拆分后重试`
        : `已读取 ${parsedFile.name}${parsedFile.sheet_name ? `（Sheet「${parsedFile.sheet_name}」` : "（"}${parsedFile.column_name ? `，列「${parsedFile.column_name}」）` : "）"}：有效 ${count} 个订单编号`;
      summaryEl.classList.toggle("is-over-limit", overLimit);
      return { count, overLimit, mode: "file" };
    }

    const stats = parsePastedStats();
    const count = stats.count;
    const overLimit = count > maxPaste;
    $("orderCount").textContent = String(count);

    if (overLimit) {
      $("orderCountHint").textContent = `已超出粘贴上限 ${maxPaste} 个`;
      summaryEl.textContent = `当前粘贴去重后共 ${count} 个订单编号，超过最多 ${maxPaste} 个限制，请分批查询或改用文件导入`;
    } else if (count) {
      const batchText = count > maxBatch ? `分 ${Math.ceil(count / maxBatch)} 批查询` : "单批查询";
      const extra = [];
      if (stats.duplicates) extra.push(`已自动去重 ${stats.duplicates} 个`);
      if (stats.invalid) extra.push(`忽略无效 ${stats.invalid} 个`);
      $("orderCountHint").textContent = `${batchText}（上限 ${maxPaste}）`;
      summaryEl.textContent = `已粘贴有效订单编号 ${count} 个（${batchText}${extra.length ? `，${extra.join("，")}` : ""}）`;
    } else {
      $("orderCountHint").textContent = `粘贴最多 ${maxPaste.toLocaleString()} 个 · 或导入文件`;
      summaryEl.textContent = `尚未读取订单编号文件；也可以直接在下方粘贴订单编号（最多 ${maxPaste.toLocaleString()} 个）`;
    }
    summaryEl.classList.toggle("is-over-limit", overLimit);
    return { count, overLimit, mode: "paste" };
  }

  async function chooseOrderFile() {
    try {
      const result = await HQYL.api().choose_mabang_order_file();
      if (result.cancelled) return;
      if (!result.ok) {
        HQYL.showToast(result.error || "读取订单编号文件失败");
        return;
      }
      parsedFile = result;
      $("orderFilePath").value = result.path || "";
      $("orderText").value = "";
      updateOrderCount();
      if (!Number(result.order_count)) HQYL.showToast("文件中没有解析到有效订单编号");
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  async function chooseOutputDir() {
    try {
      const result = await HQYL.api().choose_scoped_output_dir({
        tool: "mabang_order_logistics_query",
        kind: "output",
        current_dir: $("orderOutputDir").value.trim() || outputDir,
      });
      if (result.ok) {
        outputDir = result.output_dir || result.path || outputDir;
        $("orderOutputDir").value = outputDir;
      } else if (!result.cancelled) {
        HQYL.showToast(result.error || "选择目录失败");
      }
    } catch (error) {
      HQYL.showToast(error.message || String(error));
    }
  }

  async function runQuery() {
    if (running) return;
    const state = updateOrderCount();
    if (!state.count) {
      HQYL.showToast("请先粘贴订单编号，或选择订单编号文件");
      $("orderText").focus();
      return;
    }
    if (state.overLimit) {
      HQYL.showToast(
        state.mode === "paste"
          ? `粘贴输入最多支持 ${maxPaste} 个订单编号，当前共 ${state.count} 个`
          : `文件导入最多支持 ${maxFile} 个订单编号，当前共 ${state.count} 个`,
      );
      return;
    }
    const selectedOutputDir = $("orderOutputDir").value.trim() || outputDir;
    if (!selectedOutputDir) {
      HQYL.showToast("请选择输出目录");
      return;
    }
    outputDir = selectedOutputDir;

    const account = HQYL.activeAccount("mabang");
    if (!account) {
      HQYL.openAccountDialog("mabang", runQuery);
      return;
    }

    const payload = {
      account_id: account.id,
      output_dir: selectedOutputDir,
      include_not_found: $("includeNotFound").checked,
    };
    if (parsedFile && parsedFile.path) payload.source_file = parsedFile.path;
    else payload.order_text = $("orderText").value;

    await HQYL.startTask(() => {
      HQYL.appendLog(`准备查询 ${state.count} 个订单编号的订单重量与物流渠道`);
      HQYL.appendLog("流程：按订单编号批量查询 → 解析重量与物流字段 → 导出 Excel");
      return HQYL.api().start_mabang_order_logistics_query(payload);
    });
  }

  function renderResultTable(rows) {
    const body = $("resultTableBody");
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="10" class="result-empty">暂无数据</td></tr>';
      return;
    }
    body.innerHTML = rows
      .map(
        (row) => `<tr>
          <td class="mono-cell">${escapeHtml(row.order_no)}</td>
          <td class="num-cell">${escapeHtml(row.order_weight)}</td>
          <td>${escapeHtml(row.logistics_channel)}</td>
          <td>${escapeHtml(row.logistics_company)}</td>
          <td>${escapeHtml(row.shipping_service)}</td>
          <td class="mono-cell">${escapeHtml(row.track_number)}</td>
          <td>${escapeHtml(row.shop)}</td>
          <td>${escapeHtml(row.warehouse)}</td>
          <td class="mono-cell">${escapeHtml(row.ship_time)}</td>
          <td>${escapeHtml(row.order_status)}</td>
        </tr>`,
      )
      .join("");
  }

  function clearResultTable() {
    renderResultTable([]);
    $("resultTableHint").textContent = "查询完成后展示前 200 条记录（完整结果见 Excel）";
  }

  const page = {
    key: "mabang_order_logistics_query",
    taskKeys: ["mabang_order_logistics_query"],
    title: "订单重量与物流渠道查询",
    taskContextFilter(context) {
      const account = HQYL.activeAccount("mabang");
      return !context.account_id || String(context.account_id) === String(account?.id || "");
    },
    async init() {
      $("orderLogisticsForm").addEventListener("submit", (event) => {
        event.preventDefault();
        runQuery();
      });
      $("chooseOrderFileBtn").addEventListener("click", chooseOrderFile);
      $("chooseOutputDirBtn").addEventListener("click", chooseOutputDir);
      $("orderText").addEventListener("input", () => {
        if (parsedFile) {
          parsedFile = null;
          $("orderFilePath").value = "";
        }
        window.clearTimeout(pasteDebounceTimer);
        pasteDebounceTimer = window.setTimeout(updateOrderCount, 120);
      });
      $("clearOrderInputBtn").addEventListener("click", () => {
        parsedFile = null;
        $("orderText").value = "";
        $("orderFilePath").value = "";
        updateOrderCount();
      });
      $("openOutputBtn").addEventListener("click", () => HQYL.openOutput(resultOutputDir || outputFile || outputDir));

      try {
        const info = await HQYL.api().get_mabang_order_logistics_query_info();
        if (info.ok) {
          maxBatch = Number(info.max_batch) || maxBatch;
          maxPaste = Number(info.max_paste) || maxPaste;
          maxFile = Number(info.max_file) || maxFile;
          outputDir = info.output_dir || outputDir;
          if (!$("orderOutputDir").value) $("orderOutputDir").value = outputDir;
        }
      } catch (_error) {
        /* Fallback defaults remain active. */
      }
      updateOrderCount();
    },
    setRunning(value) {
      running = Boolean(value);
      $("runQueryBtn").disabled = running;
      $("clearOrderInputBtn").disabled = running;
      $("chooseOrderFileBtn").disabled = running;
      $("chooseOutputDirBtn").disabled = running;
      $("orderText").disabled = running;
      $("includeNotFound").disabled = running;
    },
    resetResult() {
      outputFile = "";
      resultOutputDir = "";
      $("matchedCount").textContent = "0";
      $("matchedHint").textContent = "未查询到 0 个";
      $("resultSummary").textContent = "尚未生成文件";
      $("openOutputBtn").disabled = true;
      clearResultTable();
      updateOrderCount();
    },
    onTaskRestored(task) {
      const context = task?.context || {};
      const count = Number(context.order_count || 0);
      if (count > 0) {
        $("orderCount").textContent = String(count);
        $("orderCountHint").textContent = "上次任务的订单编号数量";
      }
      if (context.source_file) $("orderFilePath").value = context.source_file;
      if (context.output_dir) {
        outputDir = context.output_dir;
        $("orderOutputDir").value = outputDir;
      }
    },
    applyResult(result) {
      outputFile = result.output_file || "";
      resultOutputDir = result.output_dir || "";
      if (resultOutputDir) {
        outputDir = resultOutputDir;
        $("orderOutputDir").value = resultOutputDir;
      }
      const inputCount = Number(result.input_order_count || 0);
      const matchedCount = Number(result.matched_order_count || 0);
      const notFoundCount = Number(result.not_found_count || 0);
      $("orderCount").textContent = String(inputCount || updateOrderCount().count);
      $("matchedCount").textContent = String(matchedCount);
      $("matchedHint").textContent = `未查询到 ${notFoundCount} 个`;
      $("outputFile").textContent = outputFile ? basename(outputFile) : "未生成";

      const summaryParts = [`输入 ${inputCount} 个订单号`, `命中 ${matchedCount} 条`];
      if (notFoundCount) summaryParts.push(`未查询到 ${notFoundCount} 个`);
      $("resultSummary").textContent = summaryParts.join(" · ") + (outputFile ? `；文件：${basename(outputFile)}` : "");

      const previewRows = Array.isArray(result.preview_rows) ? result.preview_rows : [];
      renderResultTable(previewRows);
      $("resultTableHint").textContent = result.preview_truncated
        ? `共 ${matchedCount} 条命中记录，页面展示前 ${previewRows.length} 条（完整清单见 Excel）`
        : `共 ${matchedCount} 条命中记录`;
      $("openOutputBtn").disabled = !(resultOutputDir || outputFile);
    },
  };

  HQYL.boot(page);
})();
