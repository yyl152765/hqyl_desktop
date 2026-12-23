(() => {
  const $ = HQYL.$;
  const TOOL_META = {
    temu_on_sale_export: { href: "temu-on-sale-export.html", icon: "导", featured: true },
    temu_fee_refund_export: { href: "temu-fee-refund-export.html", icon: "费", featured: true },
    temu_financial_export: { href: "temu-financial-export.html", icon: "报", featured: true },
    temu_activity_export: { href: "temu-activity-export.html", icon: "活", featured: true },
    temu_balance_statistics: { href: "temu-balance-statistics.html", icon: "余", featured: true },
    lazada_balance_statistics: { href: "lazada-balance-statistics.html", icon: "余", featured: true },
    purchase_log: { href: "purchase-log.html", icon: "SKU" },
    mabang_arrival_query: { href: "mabang-arrival-query.html", icon: "到", featured: true },
    sku_inventory_query: { href: "sku-inventory-query.html", icon: "存", featured: true },
    lz_warehouse_inventory: { href: "lz-warehouse-realtime-inventory.html", icon: "存", featured: true },
    developer_sales_income_summary: { href: "developer-sales-income-summary.html", icon: "汇", featured: true },
    mabang_income_expense_report: { href: "mabang-income-expense-report.html", icon: "收", featured: true },
    mabang_order_sku_export: { href: "mabang-order-sku-export.html", icon: "SKU", featured: true },
    mabang_order_weight_export: { href: "mabang-order-weight-export.html", icon: "秤", featured: true },
    mabang_order_logistics_query: { href: "mabang-order-logistics-query.html", icon: "流", featured: true },
    temu_shipping_channel: { href: "temu-shipping-channel.html", icon: "运", featured: true },
    ph_group_sales_report: { href: "group-sales.html", icon: "销" },
    warehouse_sales_export: { href: "warehouse-sales-export.html", icon: "仓", featured: true },
    ph_cancel_refund_sync: { href: "ph-cancel-refund-sync.html", icon: "退", featured: true },
    shopee_ads: { href: "shopee-ads.html", icon: "充" },
    shopee_id_monthly_invoice: { href: "shopee-id-monthly-invoice.html", icon: "票", featured: true },
    lazada_withdrawal_statistics: { href: "lazada-withdrawal-statistics.html", icon: "提" },
    lazada_ads_monthly: { href: "lazada-ads-monthly.html", icon: "告", featured: true },
    lazada_monthly_report: { href: "lazada-monthly-report.html", icon: "月", featured: true },
    lazada_ads_data: { href: "lazada-ads-data.html", icon: "广", featured: true },
    lazada_bill_detail: { href: "lazada-bill-detail.html", icon: "账", featured: true },
    lazada_campaign_download: { href: "lazada-campaign-download.html", icon: "活" },
    lazada_campaign_workbook: { href: "lazada-campaign-workbook.html", icon: "表", featured: true, local: true },
    bigseller_sync: { href: "bigseller-sync.html", icon: "同" },
    bigseller_item_id_query: { href: "bigseller-item-id-query.html", icon: "ID", featured: true },
    bigseller_sku_benchmark: { href: "bigseller-sku-benchmark.html", icon: "标", featured: true },
    bigseller_claim_query: { href: "bigseller-claim-query.html", icon: "新", featured: true },
    bigseller_link_query: { href: "bigseller-link-query.html", icon: "链", featured: true },
    erp_sku_earliest_store: { href: "erp-sku-earliest-store.html", icon: "链", featured: true, local: true },
    erp_sku_promo_price: { href: "erp-sku-promo-price.html", icon: "价", featured: true, local: true },
    sample_registration: { href: "sample-registration.html", icon: "样" },
    mabang_warehouse_permission: { href: "mabang-warehouse-permission.html", icon: "仓", featured: true },
    mabang_developer_permission: { href: "mabang-developer-permission.html", icon: "开", featured: true },
    echotik_collect: { href: "echotik-collect.html", icon: "采" },
    kec_reconciliation: { href: "kec-reconciliation.html", icon: "K", featured: true },
    tax_declaration: { href: "tax-declaration.html", icon: "税", featured: true },
  };
  const VENDORS = {
    local: { label: "通用工具", mark: "表" },
    mabang: { label: "马帮 ERP", mark: "M" },
    ziniao: { label: "紫鸟浏览器", mark: "Z" },
    bigseller: { label: "BigSeller", mark: "B" },
    echotik: { label: "EchoTik", mark: "E" },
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
    { key: "shopee_id_monthly_invoice", name: "Shopee月度账单与税票下载", description: "按完整自然月下载越南、印尼收入 Excel 与费用 PDF，按国家店号命名交付，保留印尼税票。", vendor: "ziniao" },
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
    { key: "erp_sku_earliest_store", name: "ERP抓取链接", description: "直连 ERP 只读库，优先查正常/已售完商品，无匹配按已下架→卖家删除→审核中→平台删除顺延（不含已封禁），按创建时间、浏览量或销量查询 TOP1 店铺。", vendor: "local" },
    { key: "erp_sku_promo_price", name: "ERP SKU 促销价查询", description: "直连 ERP 只读库，按店铺组与变体 SKU 模糊匹配，统计促销价众数（并列取最低价）并导出 Excel。", vendor: "local" },
    { key: "echotik_collect", name: "EchoTik 商品达人采集", description: "固定泰国站，按关键词采集商品库和商品达人列表。", vendor: "echotik" },
    { key: "kec_reconciliation", name: "KEC 对账", description: "核对 KEC 账单五项费用，仓租费改以实际体积为核算基数并回查马帮订单。", vendor: "mabang" },
    { key: "tax_declaration", name: "电子税务局申报", description: "批量导出申报记录，或在确认后执行正式申报并导出。", vendor: "local" },
  ];
  let tools = [];
  let selectedVendor = "all";

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[character]);
  }

  function visibleTools() {
    const keyword = $("toolSearch").value.trim().toLowerCase();
    return tools.filter((tool) => {
      if (!TOOL_META[tool.key]) return false;
      if (selectedVendor !== "all" && tool.vendor !== selectedVendor) return false;
      return !keyword || `${tool.name} ${tool.description}`.toLowerCase().includes(keyword);
    });
  }

  function renderTools() {
    const filtered = visibleTools();
    const groups = Object.keys(VENDORS).map((vendor) => ({ vendor, items: filtered.filter((tool) => tool.vendor === vendor) })).filter((group) => group.items.length);
    $("toolGroups").innerHTML = groups.map((group) => {
      const vendor = VENDORS[group.vendor];
      const cards = group.items.map((tool) => {
        const meta = TOOL_META[tool.key];
        const account = HQYL.activeAccount(tool.vendor);
        const unavailable = tool.status === "unavailable";
        const availability = unavailable ? "精简版不可用 · 请使用完整版" : meta.local ? "本地处理 · 无需绑定账号" : account ? `账号：${escapeHtml(account.name || account.username)}` : "进入后绑定账号";
        return `<a class="dashboard-tool${meta.featured ? " featured" : ""}" ${unavailable ? 'aria-disabled="true" tabindex="-1"' : `href="${meta.href}"`}>
          <span class="dashboard-tool-icon">${meta.icon}</span>
          <span class="dashboard-tool-content"><span class="dashboard-tool-title">${escapeHtml(tool.name)}${meta.featured ? '<em>新功能</em>' : ""}</span><span class="dashboard-tool-description">${escapeHtml(tool.description)}</span><span class="dashboard-tool-account">${availability}</span></span>
          <span class="dashboard-tool-arrow">›</span>
        </a>`;
      }).join("");
      return `<section class="dashboard-group" data-vendor="${group.vendor}"><div class="dashboard-group-head"><span class="dashboard-vendor-mark">${vendor.mark}</span><div><h2>${vendor.label}</h2><p>${group.items.length} 个工具</p></div></div><div class="dashboard-tool-grid">${cards}</div></section>`;
    }).join("");
    $("toolEmpty").hidden = filtered.length > 0;
  }

  function bindFilters() {
    $("vendorTabs").addEventListener("click", (event) => {
      const button = event.target.closest("[data-vendor]");
      if (!button) return;
      selectedVendor = button.dataset.vendor;
      document.querySelectorAll(".dashboard-tab").forEach((tab) => tab.classList.toggle("active", tab === button));
      renderTools();
    });
    $("toolSearch").addEventListener("input", renderTools);
  }

  HQYL.boot({
    key: "dashboard",
    title: "工作台",
    async init(info) {
      tools = Array.isArray(info.tools) && info.tools.length ? info.tools : PREVIEW_TOOLS;
      $("boundAccountCount").textContent = String((info.account_state?.accounts || []).length);
      bindFilters();
      renderTools();
    },
    onAccountsChanged() {
      $("boundAccountCount").textContent = String(HQYL.state.accounts.length);
      if (tools.length) renderTools();
    },
  });
})();
