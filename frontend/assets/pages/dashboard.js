(() => {
  const $ = HQYL.$;
  const TOOL_META = {
    temu_on_sale_export: { href: "temu-on-sale-export.html", icon: "store", tone: "violet" },
    temu_fee_refund_export: { href: "temu-fee-refund-export.html", icon: "invoice", tone: "orange" },
    temu_financial_export: { href: "temu-financial-export.html", icon: "chart", tone: "blue" },
    temu_activity_export: { href: "temu-activity-export.html", icon: "gift", tone: "pink" },
    temu_balance_statistics: { href: "temu-balance-statistics.html", icon: "finance", tone: "teal" },
    lazada_balance_statistics: { href: "lazada-balance-statistics.html", icon: "finance", tone: "violet" },
    purchase_log: { href: "purchase-log.html", icon: "invoice", tone: "blue" },
    mabang_arrival_query: { href: "mabang-arrival-query.html", icon: "truck", tone: "orange" },
    sku_inventory_query: { href: "sku-inventory-query.html", icon: "mabang", tone: "violet" },
    lz_warehouse_inventory: { href: "lz-warehouse-realtime-inventory.html", icon: "store", tone: "teal" },
    mabang_stock_label_sku_export: { href: "mabang-stock-label-sku-export.html", icon: "sheet", tone: "blue" },
    developer_sales_income_summary: { href: "developer-sales-income-summary.html", icon: "chart", tone: "teal" },
    mabang_income_expense_report: { href: "mabang-income-expense-report.html", icon: "invoice", tone: "violet" },
    mabang_order_sku_export: { href: "mabang-order-sku-export.html", icon: "sheet", tone: "blue" },
    mabang_order_weight_export: { href: "mabang-order-weight-export.html", icon: "scale", tone: "orange" },
    mabang_order_logistics_query: { href: "mabang-order-logistics-query.html", icon: "truck", tone: "teal" },
    temu_shipping_channel: { href: "temu-shipping-channel.html", icon: "truck", tone: "violet" },
    ph_group_sales_report: { href: "group-sales.html", icon: "chart", tone: "blue" },
    warehouse_sales_export: { href: "warehouse-sales-export.html", icon: "mabang", tone: "orange" },
    ph_cancel_refund_sync: { href: "ph-cancel-refund-sync.html", icon: "sync", tone: "pink" },
    shopee_ads: { href: "shopee-ads.html", icon: "finance", tone: "orange" },
    shopee_id_monthly_invoice: { href: "shopee-id-monthly-invoice.html", icon: "invoice", tone: "teal" },
    lazada_withdrawal_statistics: { href: "lazada-withdrawal-statistics.html", icon: "finance", tone: "teal" },
    lazada_ads_monthly: { href: "lazada-ads-monthly.html", icon: "chart", tone: "violet" },
    lazada_monthly_report: { href: "lazada-monthly-report.html", icon: "download", tone: "blue" },
    lazada_ads_data: { href: "lazada-ads-data.html", icon: "echotik", tone: "orange" },
    lazada_bill_detail: { href: "lazada-bill-detail.html", icon: "invoice", tone: "pink" },
    lazada_campaign_download: { href: "lazada-campaign-download.html", icon: "download", tone: "orange" },
    lazada_campaign_workbook: { href: "lazada-campaign-workbook.html", icon: "sheet", tone: "teal", local: true },
    bigseller_sync: { href: "bigseller-sync.html", icon: "sync", tone: "blue" },
    bigseller_item_id_query: { href: "bigseller-item-id-query.html", icon: "search", tone: "teal" },
    bigseller_sku_benchmark: { href: "bigseller-sku-benchmark.html", icon: "chart", tone: "violet" },
    bigseller_claim_query: { href: "bigseller-claim-query.html", icon: "store", tone: "orange" },
    bigseller_link_query: { href: "bigseller-link-query.html", icon: "link", tone: "blue" },
    erp_sku_earliest_store: { href: "erp-sku-earliest-store.html", icon: "link", tone: "violet", local: true },
    erp_sku_promo_price: { href: "erp-sku-promo-price.html", icon: "price", tone: "blue", local: true },
    sample_registration: { href: "sample-registration.html", icon: "gift", tone: "pink" },
    mabang_warehouse_permission: { href: "mabang-warehouse-permission.html", icon: "shield", tone: "violet" },
    mabang_developer_permission: { href: "mabang-developer-permission.html", icon: "account", tone: "blue" },
    echotik_collect: { href: "echotik-collect.html", icon: "echotik", tone: "teal" },
    kec_bill_download: { href: "kec-bill-download.html", icon: "download", tone: "blue" },
    kec_reconciliation: { href: "kec-reconciliation.html", icon: "scale", tone: "teal" },
    tax_declaration: { href: "tax-declaration.html", icon: "invoice", tone: "orange" },
    vietnam_income_reconciliation: { href: "vietnam-income-reconciliation.html", icon: "scale", tone: "violet" },
  };
  const VENDORS = {
    local: "通用工具",
    mabang: "马帮 ERP",
    ziniao: "紫鸟浏览器",
    joint: "紫鸟 + 马帮 ERP",
    bigseller: "BigSeller",
    echotik: "EchoTik",
    kec: "KEC",
  };
  const PREVIEW_TOOLS = [
    { key: "temu_on_sale_export", name: "TEMU 在售商品导出", description: "自定义选店、原文件归档、全部在售 SKU 汇总与失败重试。", vendor: "ziniao" },
    { key: "temu_fee_refund_export", name: "TEMU 面单费与退货退款导出", description: "按店铺和日期导出发货面单费、退货面单费及已退款售后单。", vendor: "ziniao" },
    { key: "temu_financial_export", name: "TEMU 财务报表导出", description: "按店铺和日期导出全球财务明细，保留原始文件并合并全部工作表。", vendor: "ziniao" },
    { key: "temu_activity_export", name: "TEMU 活动报名导出", description: "按店铺批量导出活动申报模板，核对站点、活动主题与报价行数。", vendor: "ziniao" },
    { key: "temu_balance_statistics", name: "TEMU 余额统计", description: "按所选月份采集待处理款项，保存当前账户总金额和页面截图。", vendor: "ziniao" },
    { key: "lazada_balance_statistics", name: "Lazada 余额统计", description: "多站点采集当前 Income、Balance、Ads 与处理中提现，并保存截图。", vendor: "ziniao" },
    { key: "mabang_arrival_query", name: "到货查询与导出", description: "批量按备注查询调拨批次并导出到货明细 Excel。", vendor: "mabang" },
    { key: "mabang_warehouse_permission", name: "马帮仓库权限批量开通", description: "批量匹配员工并新增指定仓库的数据权限。", vendor: "mabang" },
    { key: "mabang_developer_permission", name: "马帮批量添加开发员", description: "按员工名单添加开发员岗位，设置按商品父目录查看并保存。", vendor: "mabang" },
    { key: "sku_inventory_query", name: "SKU库存与可售天数查询", description: "按开发员查询爆款旺款缺失的东南亚仓库，或查看库存、未发货和在途明细。", vendor: "mabang" },
    { key: "lz_warehouse_inventory", name: "lz各仓实时库存", description: "多选账号有权限的仓库，每仓独立导出 Excel，仓内全部分页自动合并。", vendor: "mabang" },
    { key: "mabang_stock_label_sku_export", name: "自定义分类SKU导出", description: "多选马帮商品自定义分类，按一分类一个 Sheet 或合并单表导出全部 SKU。", vendor: "mabang" },
    { key: "developer_sales_income_summary", name: "开发与销售收入汇总导出", description: "按付款日期和开发员名单汇总开发、销售收入订单金额（美元）。", vendor: "mabang" },
    { key: "mabang_income_expense_report", name: "马帮收支报表", description: "按店铺自定义分类、海外仓和发货时间导出收支明细 CSV。", vendor: "mabang" },
    { key: "mabang_order_sku_export", name: "马帮订单批量查询与 SKU 汇总", description: "导入或粘贴订单编号批量查询，汇总唯一 SKU、订单明细与未查询到订单。", vendor: "mabang" },
    { key: "mabang_order_weight_export", name: "出库订单重量核查", description: "按发货时间汇总所选平台、站点的订单重量、利润率和退货标识。", vendor: "mabang" },
    { key: "mabang_order_logistics_query", name: "订单重量与物流渠道查询", description: "支持粘贴最多 10,000 个订单号或导入文件，批量查询订单重量、物流渠道、物流公司、货运单号等信息并导出 Excel。", vendor: "mabang" },
    { key: "temu_shipping_channel", name: "TEMU发货渠道更改", description: "导入每日随机长宽高 Excel，按顺序设置已开启的 TEMU 渠道并核验，关闭渠道不占用 Excel 行。", vendor: "mabang" },
    { key: "ph_group_sales_report", name: "菲律宾各组商品销量报表", description: "按小组和时间范围导出马帮商品销量报表。", vendor: "mabang" },
    { key: "warehouse_sales_export", name: "商品仓库报表按月导出", description: "多选自定义分类与仓库，按月份导出商品仓库报表，每月一个 sheet 合并成一张表。", vendor: "mabang" },
    { key: "ph_cancel_refund_sync", name: "菲律宾取消订单同步退款", description: "预览菲律宾 Shopee 取消订单，确认后同步订单信息并复查。", vendor: "mabang" },
    { key: "purchase_log", name: "SKU 采购日志查询", description: "按 SKU 查询马帮采购日志并导出 Excel。", vendor: "mabang" },
    { key: "sample_registration", name: "网红寄样登记", description: "查询样品订单、导出 Excel、同步钉钉在线表格。", vendor: "mabang" },
    { key: "shopee_ads", name: "Shopee 广告充值", description: "多站点店铺广告充值，支持印尼、泰国、菲律宾、越南、马来。", vendor: "ziniao" },
    { key: "shopee_id_monthly_invoice", name: "Shopee 印尼月度账单与税票下载", description: "按月下载 Released 收入 Excel 与全部服务费账单、税票 PDF，优先复用导出历史。", vendor: "ziniao" },
    { key: "lazada_withdrawal_statistics", name: "Lazada跨境店铺提现统计", description: "四站跨境店铺上月提现流水、来源截图与在线登记。", vendor: "ziniao" },
    { key: "lazada_ads_monthly", name: "Lazada 广告月报", description: "采集完整自然月的广告、联盟及优惠券金额，导出金额与原始截图。", vendor: "ziniao" },
    { key: "lazada_monthly_report", name: "Lazada 月度账单下载", description: "按国家、月份和店铺批量下载月度报告，并以店铺名称保存。", vendor: "ziniao" },
    { key: "lazada_ads_data", name: "泰国 Lazada 广告数据", description: "采集指定日期的广告费与业绩，写入钉钉指定 Sheet 并保存本地结果。", vendor: "ziniao" },
    { key: "lazada_bill_detail", name: "Lazada 后台收支数据", description: "按国家和账单区间采集总金额、收入与扣减项，写入钉钉指定 Sheet 并保存截图。", vendor: "ziniao" },
    { key: "lazada_campaign_workbook", name: "Excel 折扣筛选", description: "批量导入表格，设置最低折扣率，导出筛选 Excel 与异常明细。", vendor: "local" },
    { key: "lazada_campaign_download", name: "Lazada 活动模板下载", description: "按店铺下载子活动模板，全部下载成功后按最低折扣率筛选。", vendor: "ziniao" },
    { key: "bigseller_sync", name: "BigSeller 同步", description: "通过 BigSeller 接口同步产品或库存，支持在售、售完状态。", vendor: "bigseller" },
    { key: "bigseller_item_id_query", name: "BS 商品ID查询", description: "SKU（含子SKU）模糊搜索，取 Views 降序首条 Item ID 并导出 Excel。", vendor: "bigseller" },
    { key: "bigseller_claim_query", name: "新品认领时间查询", description: "导入 Excel，查询主 SKU 最早创建商品的店铺和两个时间。", vendor: "bigseller" },
    { key: "bigseller_sku_benchmark", name: "滞销SKU爆款对标", description: "导入滞销 SKU 表，按浏览量或销量比较各店最高单商品指标并导出 Excel。", vendor: "bigseller" },
    { key: "bigseller_link_query", name: "BS 抓取链接", description: "批量输入 SKU，在售优先、无匹配再查下架，查询最早上架商品的店铺和链接。", vendor: "bigseller" },
    { key: "erp_sku_earliest_store", name: "ERP抓取链接", description: "直连 ERP 只读库，支持按创建时间、浏览量或销量查询 TOP1 店铺（状态顺延、不含已封禁），也支持统计正常/已售完在线链接数量。", vendor: "local" },
    { key: "erp_sku_promo_price", name: "ERP SKU 促销价查询", description: "直连 ERP 只读库，按店铺组与变体 SKU 模糊匹配，统计促销价众数（并列取最低价）并导出 Excel。", vendor: "local" },
    { key: "echotik_collect", name: "EchoTik 商品达人采集", description: "固定泰国站，按关键词采集商品库和商品达人列表。", vendor: "echotik" },
    { key: "kec_bill_download", name: "KEC 账单数据下载", description: "下载越南胡志明仓的入库和出库明细，按账单月份生成 Excel。", vendor: "kec" },
    { key: "kec_reconciliation", name: "KEC 对账", description: "核对 KEC 账单五项费用，仓租费改以实际体积为核算基数并回查马帮订单。", vendor: "mabang" },
    { key: "tax_declaration", name: "电子税务局申报", description: "批量导出申报记录，或在确认后执行正式申报并导出。", vendor: "local" },
  ];
  const { icon, workspace } = HQYL;
  const vendorOrder = Object.keys(VENDORS);
  let tools = [];
  let scope = "all";
  let selectedVendor = "all";

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[character]);
  }

  function catalog(entries) {
    // This cross-platform workflow is registered in the menu but has no single provider in the bridge.
    const items = entries.slice();
    if (!items.some((item) => item.key === "vietnam_income_reconciliation")) {
      const page = workspace.byHref("vietnam-income-reconciliation.html");
      items.push({ key: page.id, name: page.name, description: "汇总越南 Shopee 补贴、广告与马帮收支数据，核对差异并生成报表。", vendor: "joint" });
    }
    return items.filter((tool) => Object.hasOwn(TOOL_META, tool.key)).map((tool) => {
      const meta = TOOL_META[tool.key];
      // The sales report has different menu and bridge keys. The HTML route is shared.
      const page = workspace.byHref(meta.href);
      const search = [tool.name, tool.description, VENDORS[tool.vendor], page.name, page.category, page.tag, page.keywords, page.group.name]
        .join(" ").normalize("NFKC").toLowerCase();
      return { ...tool, page, meta, search };
    }).sort((a, b) => vendorOrder.indexOf(a.vendor) - vendorOrder.indexOf(b.vendor));
  }

  function renderCard(tool, favorites) {
    const { page, meta, vendor } = tool;
    const account = HQYL.activeAccount(vendor);
    const disabled = tool.status === "unavailable";
    const favorite = favorites.includes(page.id);
    const provider = VENDORS[vendor];
    const availability = disabled ? "精简版不可用 · 请使用完整版"
      : tool.key === "tax_declaration" ? "财务流程 · 使用本地账号表"
      : vendor === "joint" ? "紫鸟 + 马帮 ERP"
      : meta.local ? "本地处理 · 无需绑定账号"
      : account ? `${provider} · ${account.name || account.username}` : `${provider} · 待绑定账号`;
    const title = escapeHtml(tool.name);
    const description = escapeHtml(tool.description);
    return `<article class="tool-card" data-tone="${meta.tone}">
      <a class="dashboard-tool" ${disabled ? 'aria-disabled="true" tabindex="-1"' : `href="${meta.href}"`} title="${disabled ? escapeHtml(tool.unavailable_reason || availability) : description}">
        <span class="dashboard-tool-icon">${icon(meta.icon, 21)}</span>
        <span class="dashboard-tool-title">${title}</span>
        <span class="dashboard-tool-description">${description}</span>
        <span class="dashboard-tool-account${disabled ? " unavailable" : ""}" title="${escapeHtml(availability)}">${escapeHtml(availability)}</span>
        <span class="tool-arrow">${icon("next", 15)}</span>
      </a>
      <button type="button" class="tool-favorite" data-tool-favorite="${page.id}" aria-pressed="${favorite}" aria-label="${favorite ? "取消常用" : "设为常用"}：${title}" title="${favorite ? "取消常用" : "设为常用（最多 5 个）"}">${icon("star", 17)}</button>
    </article>`;
  }

  function renderTools() {
    const favorites = workspace.favorites();
    const recent = workspace.recent();
    const ordered = (ids) => ids.map((id) => tools.find((tool) => tool.page.id === id)).filter(Boolean);
    const groups = { all: tools, favorites: ordered(favorites), recent: ordered(recent) };
    const keywords = $("toolSearch").value.trim().normalize("NFKC").toLowerCase().split(/\s+/);
    const filtered = groups[scope].filter((tool) => {
      const joint = tool.vendor === "joint" && ["mabang", "ziniao"].includes(selectedVendor);
      return (selectedVendor === "all" || selectedVendor === tool.vendor || joint)
        && keywords.every((word) => tool.search.includes(word));
    });
    $("toolCount").textContent = tools.length;
    $("favoriteCount").textContent = groups.favorites.length;
    $("recentCount").textContent = groups.recent.length;
    $("boundAccountCount").textContent = HQYL.state.accounts.length;
    $("toolHeading").textContent = { all: "工具中心", favorites: "我的常用", recent: "最近打开" }[scope];
    $("resultCount").textContent = `共 ${filtered.length} 个工具`;
    document.querySelectorAll("[data-scope]").forEach((card) => card.setAttribute("aria-pressed", String(card.dataset.scope === scope)));
    $("vendorTabs").querySelectorAll("button").forEach((tab) => tab.setAttribute("aria-pressed", String(tab.dataset.vendor === selectedVendor)));
    const activeStar = document.activeElement?.dataset.toolFavorite;
    $("toolGroups").innerHTML = filtered.length
      ? `<div class="dashboard-group" data-vendor="${selectedVendor}">${filtered.map((tool) => renderCard(tool, favorites)).join("")}</div>` : "";
    $("toolEmpty").hidden = filtered.length > 0;
    if (!filtered.length) {
      const empty = !groups[scope].length;
      $("emptyTitle").textContent = empty && scope === "favorites" ? "还没有常用工具"
        : empty && scope === "recent" ? "还没有打开过工具" : "没有找到匹配的工具";
      $("emptyHint").textContent = empty && scope === "favorites" ? "点击工具右上角的星标，最多可固定 5 个工具。"
        : empty && scope === "recent" ? "这里会显示本次启动后最近打开的 12 个工具。" : "试试其他关键词，或切换平台。";
    }
    if (activeStar) {
      const next = document.querySelector(`[data-tool-favorite="${activeStar}"]`) || document.querySelector(".tool-favorite") || $("resetTools");
      next.focus({ preventScroll: true });
    }
  }

  function setScope(value) {
    scope = value;
    selectedVendor = "all";
    $("toolSearch").value = "";
    renderTools();
  }

  function setView(value) {
    const list = value === "list";
    $("toolGroups").classList.toggle("list-view", list);
    document.querySelectorAll("[data-view]").forEach((button) => {
      button.setAttribute("aria-pressed", String((button.dataset.view === "list") === list));
    });
  }

  function bindFilters() {
    document.querySelector(".dashboard-search").insertAdjacentHTML("afterbegin", icon("search", 17));
    document.querySelectorAll("[data-view]").forEach((button) => {
      button.innerHTML = icon(button.dataset.view === "grid" ? "dashboard" : "list", 17);
      button.addEventListener("click", () => {
        setView(button.dataset.view);
        workspace.writePreference("view", button.dataset.view);
      });
    });
    setView(workspace.readPreference("view", "grid"));
    document.querySelectorAll("[data-scope]").forEach((card) => {
      card.addEventListener("click", () => setScope(card.dataset.scope));
    });
    $("vendorTabs").addEventListener("click", (event) => {
      const button = event.target.closest("[data-vendor]");
      if (!button) return;
      selectedVendor = button.dataset.vendor;
      renderTools();
    });
    $("toolGroups").addEventListener("click", (event) => {
      const button = event.target.closest("[data-tool-favorite]");
      if (button) workspace.toggleFavorite(button.dataset.toolFavorite);
    });
    $("toolSearch").addEventListener("input", renderTools);
    $("resetTools").addEventListener("click", () => {
      setScope("all");
      $("toolSearch").focus();
    });
  }

  HQYL.boot({
    key: "dashboard",
    title: "工作台",
    init(info) {
      tools = catalog(Array.isArray(info.tools) && info.tools.length ? info.tools : PREVIEW_TOOLS);
      bindFilters();
      renderTools();
    },
    onAccountsChanged() { if (tools.length) renderTools(); },
    onFavoritesChanged() { if (tools.length) renderTools(); },
  });
})();
