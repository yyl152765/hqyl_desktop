const HQYL = (() => {
  const commonScriptUrl = document.currentScript?.src;
  let featureOwnersReady;
  const state = {
    page: null,
    info: null,
    accounts: [],
    activeAccountIds: {},
    taskId: "",
    pollTimer: 0,
    outputFile: "",
    outputDir: "",
    accountContinuation: null,
  };

  const $ = (id) => document.getElementById(id);
  const VENDOR_META = {
    mabang: { label: "马帮", title: "马帮 ERP", eyebrow: "MABANG ERP", logo: "M", empty: "尚未绑定马帮账号", color: "" },
    ziniao: { label: "紫鸟", title: "紫鸟账号", eyebrow: "ZINIAO BROWSER", logo: "Z", empty: "尚未绑定紫鸟账号", color: "var(--accent-purple,#7c3aed)" },
    bigseller: { label: "BigSeller", title: "BigSeller 账号", eyebrow: "BIGSELLER", logo: "B", empty: "尚未绑定 BigSeller 账号", color: "var(--accent-orange,#f97316)" },
    echotik: { label: "EchoTik", title: "EchoTik 账号", eyebrow: "ECHOTIK", logo: "E", empty: "尚未绑定 EchoTik 账号", color: "var(--green,#138a72)" },
    mail: { label: "网易 163 邮箱", title: "网易 163 邮箱", eyebrow: "163 MAIL", logo: "@", empty: "尚未添加邮箱", color: "" },
    kec: { label: "KEC", title: "KEC 账号", eyebrow: "KEC", logo: "K", empty: "尚未绑定 KEC 账号", color: "" },
  };

  function vendorMeta(vendor) {
    return VENDOR_META[vendor] || { label: vendor, title: "业务账号", eyebrow: "ACCOUNT", logo: "?", empty: "尚未绑定账号", color: "" };
  }

  function api() {
    if (window.pywebview && window.pywebview.api) return window.pywebview.api;
    throw new Error("pywebview bridge is not ready");
  }

  function unavailableTool(key) {
    return state.info?.tools?.find((tool) => tool.key === key && tool.status === "unavailable");
  }

  const SIDEBAR_STORAGE_KEY = "hqyl.sidebar.v1";
  const SIDEBAR_FAVORITE_LIMIT = 5;
  // One catalog drives the full menu, search results, favorites, and current location.
  const SIDEBAR_GROUPS = [
    { id: "finance", name: "财务流程", icon: "¥", keywords: "财务 对账 Reconciliation", items: [
      { id: "vietnam_income_reconciliation", href: "vietnam-income-reconciliation.html", name: "越南收支报表", icon: "账", tag: "越南", category: "越南 Shopee", description: "紫鸟+马帮数据核对", keywords: "ziniao mabang 收入 支出 对账" },
      { id: "kec_bill_download", href: "kec-bill-download.html", name: "KEC 账单数据下载", icon: "K", tag: "KEC", category: "海外仓账单", description: "胡志明仓出入库明细", keywords: "kec 越南 胡志明仓 KECVN-04 入库 出库 账单 下载" },
      { id: "kec_reconciliation", href: "kec-reconciliation.html", name: "KEC 对账", icon: "K", tag: "KEC", category: "海外仓对账", description: "仓租费按实际体积核对", keywords: "kec 仓储 仓租 对账 实际体积 卸货 耗材 退件 杂费" },
      { id: "tax_declaration", href: "tax-declaration.html", name: "电子税务局申报", icon: "税", tag: "个税", category: "财务流程", description: "单位申报记录导出与批量申报", keywords: "税务 税局 申报 记录 扣缴 个税" },
    ] },
    { id: "mabang", name: "马帮流程", icon: "M", keywords: "马帮 Mabang ERP", items: [
      { id: "group_sales", href: "group-sales.html", name: "各组销量报表", icon: "销", tag: "菲律宾", category: "菲律宾 Shopee", description: "按小组导出销量", keywords: "销售 商品 小组" },
      { id: "warehouse_sales_export", href: "warehouse-sales-export.html", name: "商品仓库报表按月导出", icon: "仓", tag: "按月", category: "马帮报表", description: "多选分类、仓库与人员按月或区间分表", keywords: "仓库 报表 按月 月份 分类 多选 账单 商品仓库 warehouseReports 开发员 销售员 发货时间 付款日期 RMB USD 合计 快速原表 自定义日期" },
      { id: "sample_registration", href: "sample-registration.html", name: "网红寄样登记", icon: "样", tag: "TikTok", category: "TikTok", description: "样品订单查询与导出", keywords: "达人 钉钉 同步" },
      { id: "developer_sales_income_summary", href: "developer-sales-income-summary.html", name: "开发与销售收入汇总", icon: "汇", tag: "采购", category: "采购流程", description: "付款日期 · 美元收入", keywords: "开发员 订单金额 报表" },
      { id: "mabang_arrival_query", href: "mabang-arrival-query.html", name: "到货查询", icon: "到", tag: "调拨", category: "仓库调拨", description: "按备注查询调拨并导出", keywords: "仓储 仓库" },
      { id: "mabang_order_sku_export", href: "mabang-order-sku-export.html", name: "订单SKU汇总", icon: "SKU", tag: "订单", category: "订单管理", description: "导入订单号批量查询并汇总唯一 SKU", keywords: "订单 批量查询 订单导出 SKU 去重 唯一 汇总 订单编号" },
      { id: "mabang_order_weight_export", href: "mabang-order-weight-export.html", name: "出库订单重量核查", icon: "秤", tag: "订单", category: "订单管理", description: "多站点出库订单按发货月份导出", keywords: "重量 异常 发货 出库 退货 利润率 泰国 菲律宾 马来 印尼 越南" },
      { id: "mabang_order_logistics_query", href: "mabang-order-logistics-query.html", name: "订单重量与物流查询", icon: "流", tag: "订单", category: "订单管理", description: "按订单号批量查询订单重量与物流渠道", keywords: "订单 批量查询 订单重量 重量 物流渠道 物流公司 买家自选物流 货运单号 仓库 发货时间 店铺" },
      { id: "ph_cancel_refund_sync", href: "ph-cancel-refund-sync.html", name: "菲律宾取消订单同步退款", icon: "退", tag: "菲律宾", category: "订单管理", description: "预览取消订单，同步状态并复查", keywords: "菲律宾 Shopee 取消订单 退款同步 马帮异常订单" },
      { id: "mabang_income_expense_report", href: "mabang-income-expense-report.html", name: "收支报表", icon: "收", tag: "财务", category: "通用工具", description: "按分类、海外仓和发货时间导出", keywords: "收入 支出 财务导出" },
      { id: "temu_shipping_channel", href: "temu-shipping-channel.html", name: "TEMU发货渠道更改", icon: "运", tag: "TEMU", category: "物流授权", description: "按 Excel 顺序设置已开启渠道的长宽高和重量", keywords: "物流 发货 渠道 申报 重量" },
      { id: "mabang_warehouse_permission", href: "mabang-warehouse-permission.html", name: "仓库权限开通", icon: "仓", tag: "权限", category: "通用工具", description: "批量添加员工仓库", keywords: "授权 仓储 员工权限" },
      { id: "mabang_developer_permission", href: "mabang-developer-permission.html", name: "批量添加开发员", icon: "开", tag: "权限", category: "通用工具", description: "员工岗位与商品查看设置", keywords: "授权 员工权限" },
      { id: "sku_inventory_query", href: "sku-inventory-query.html", name: "SKU库存与可售天数", icon: "存", tag: "库存", category: "通用工具", description: "库存明细与爆款旺款缺失仓库", keywords: "仓储 SKU仓库库存 开发员 爆款 旺款 东南亚 缺失仓库" },
      { id: "lz_warehouse_inventory", href: "lz-warehouse-realtime-inventory.html", name: "lz各仓实时库存", icon: "存", tag: "库存", category: "通用工具", description: "多选仓库，每仓独立导出 Excel", keywords: "lz 实时库存 仓库多选 泰国 TH04 TH05 TH06 商品 库存查询" },
      { id: "mabang_stock_label_sku_export", href: "mabang-stock-label-sku-export.html", name: "自定义分类SKU导出", icon: "标", tag: "商品", category: "商品管理", description: "多选商品自定义分类按 Sheet 导出 SKU", keywords: "自定义分类 标签 labelId SKU 导出 运费 菲律宾 泰国 越南 印尼 马来 抛货 不备货 商品列表" },
      { id: "purchase_log", href: "purchase-log.html", name: "SKU 采购日志", icon: "购", tag: "采购", category: "通用工具", description: "查询采购记录", keywords: "采购流程" },
    ] },
    { id: "ziniao", name: "紫鸟流程", icon: "Z", keywords: "紫鸟 ZIniao Superbrowser", items: [
      { id: "temu_on_sale_export", href: "temu-on-sale-export.html", name: "在售商品导出", icon: "导", tag: "TEMU", category: "TEMU 东南亚", description: "选店导出、原文件归档与 Excel 汇总", keywords: "商品管理 SKU 在售中 失败重试" },
      { id: "temu_fee_refund_export", href: "temu-fee-refund-export.html", name: "面单费与退货退款导出", icon: "费", tag: "TEMU", category: "TEMU 财务", description: "按店铺和日期导出面单费及已退款售后单", keywords: "发货面单 退货面单 退货退款 已出账" },
      { id: "temu_financial_export", href: "temu-financial-export.html", name: "财务报表导出", icon: "报", tag: "TEMU", category: "TEMU 财务", description: "按店铺和日期导出全球财务明细并合并工作表", keywords: "财务报表 全球财务明细 对账中心 资金流向 资金" },
      { id: "temu_activity_export", href: "temu-activity-export.html", name: "活动报名导出", icon: "活", tag: "TEMU", category: "TEMU 活动", description: "按店铺批量导出活动申报模板并核对范围", keywords: "营销活动 批量报名 限时秒杀 官方大促 专题 清仓 模板 报价 库存" },
      { id: "temu_balance_statistics", href: "temu-balance-statistics.html", name: "余额统计", icon: "余", tag: "TEMU", category: "TEMU 财务", description: "当前账户总金额与指定月份待处理款项", keywords: "资金 月份 余额 财务 截图" },
      { id: "shopee_ads", href: "shopee-ads.html", name: "广告充值", icon: "充", tag: "Shopee", category: "Shopee 广告", description: "多站点店铺充值", keywords: "印尼 泰国 菲律宾 越南 马来西亚 马来 按表充值 营销" },
      { id: "shopee_id_monthly_invoice", href: "shopee-id-monthly-invoice.html", name: "印尼月度账单与税票下载", icon: "票", tag: "Shopee", category: "Shopee 印尼", description: "按月下载收入 Excel 与 Master / Tax Invoice PDF，优先复用导出历史", keywords: "Shopee 印尼 税票 Faktur Pajak Master Tax Invoice My Tax Invoices Income Released Excel PDF" },
      { id: "lazada_withdrawal_statistics", href: "lazada-withdrawal-statistics.html", name: "跨境店铺提现统计", icon: "提", tag: "Lazada", category: "Lazada 财务", description: "四站月度登记与来源截图", keywords: "菲律宾 马来西亚 泰国 越南 跨境 提现 月度 截图" },
      { id: "lazada_balance_statistics", href: "lazada-balance-statistics.html", name: "余额统计", icon: "余", tag: "Lazada", category: "Lazada 财务", description: "多站点当前余额与处理中提现截图", keywords: "Income Balance Ads processing 菲律宾 马来西亚 泰国 印尼 越南 新加坡" },
      { id: "lazada_monthly_report", href: "lazada-monthly-report.html", name: "月度账单下载", icon: "月", tag: "Lazada", category: "Lazada 财务", description: "按月份批量下载账单", keywords: "泰国 马来西亚 菲律宾 月报" },
      { id: "lazada_ads_monthly", href: "lazada-ads-monthly.html", name: "Lazada 广告月报", icon: "告", tag: "Lazada", category: "Lazada 广告", description: "六站点广告、联盟及优惠券月报导出", keywords: "Lazada 广告 联盟 优惠券 真实花费 月报 支出 Spend" },
      { id: "lazada_ads_data", href: "lazada-ads-data.html", name: "广告数据", icon: "广", tag: "Lazada", category: "Lazada 广告", description: "指定日期采集广告费与业绩并写入 Sheet", keywords: "泰国 钉钉 广告 支出 业绩 Sheet" },
      { id: "lazada_bill_detail", href: "lazada-bill-detail.html", name: "后台收支数据", icon: "账", tag: "Lazada", category: "Lazada 账单", description: "按国家采集店铺后台收支数据并写入指定 Sheet", keywords: "泰国 菲律宾 马来 印尼 越南 钉钉 总金额 收入 扣减项 截图 账单区间" },
      { id: "lazada_campaign_download", href: "lazada-campaign-download.html", name: "活动模板下载", icon: "活", tag: "Lazada", category: "Lazada 活动", description: "全部店铺下载成功后按最低折扣率筛选子活动模板", keywords: "报名 模板 子活动 站点 下载 Excel 折扣 筛选" },
    ] },
    { id: "tools", name: "通用工具", icon: "表", keywords: "本地 Excel 表格", items: [
      { id: "lazada_campaign_workbook", href: "lazada-campaign-workbook.html", name: "Excel 折扣筛选", icon: "表", tag: "Excel", category: "本地表格", description: "批量导入表格、按最低折扣率筛选并导出", keywords: "活动 导入 上传 模板 Excel xlsx xlsm 折扣 价格 筛选" },
    ] },
    { id: "echotik", name: "EchoTik", icon: "E", keywords: "EchoTik TikTok Data", items: [
      { id: "echotik_collect", href: "echotik-collect.html", name: "商品达人采集", icon: "采", tag: "泰国", category: "泰国商品库", description: "关键词或全库商品与达人导出", keywords: "网红 选品 TikTok" },
    ] },
    { id: "bigseller", name: "BigSeller", icon: "B", keywords: "BigSeller BS Listing Sync", items: [
      { id: "bigseller_sync", href: "bigseller-sync.html", name: "产品/库存同步", icon: "同", tag: "Shopee", category: "Shopee 商品", description: "接口同步在售/售完", keywords: "商品 库存" },
      { id: "bigseller_item_id_query", href: "bigseller-item-id-query.html", name: "BS 商品ID查询", icon: "ID", tag: "Shopee", category: "Shopee 商品", description: "批量 SKU 匹配商品ID", keywords: "子SKU Item ID Fuzzy Search Views" },
      { id: "bigseller_sku_benchmark", href: "bigseller-sku-benchmark.html", name: "滞销SKU爆款对标", icon: "标", tag: "Shopee", category: "Shopee 商品", description: "按浏览量或销量对标店铺", keywords: "选品 Views 销售" },
      { id: "bigseller_claim_query", href: "bigseller-claim-query.html", name: "新品认领时间查询", icon: "新", tag: "Shopee", category: "Shopee 商品", description: "导入 SKU 查询最早创建商品", keywords: "新品 认领 主SKU 创建时间 上架时间 店铺 Excel" },
      { id: "bigseller_link_query", href: "bigseller-link-query.html", name: "BS 抓取链接", icon: "链", tag: "Shopee", category: "Shopee 商品", description: "查询最早上架链接和店铺", keywords: "SKU 子SKU 店铺名 商品链接 上架时间 最早 Excel" },
    ] },
    { id: "erp", name: "ERP 数据库", icon: "E", keywords: "ERP 数据库 只读 Shopee SKU", items: [
      { id: "erp_sku_earliest_store", href: "erp-sku-earliest-store.html", name: "ERP抓取链接", icon: "链", tag: "Shopee", category: "ERP 只读查询", description: "查询创建时间/浏览量/销量 TOP1 店铺，或统计正常/已售完在线链接数量", keywords: "ERP抓取链接 抓取链接 在线链接数量 在线链接 链接数量 正常 已售完 SKU 主SKU ParentSKU TOP1 创建时间 浏览量 销量 第一店铺 最早 爆款 ERP 数据库 精确匹配 包含匹配 顺延 已下架 卖家删除 审核中 平台删除 归档 Excel" },
      { id: "erp_sku_promo_price", href: "erp-sku-promo-price.html", name: "ERP SKU 促销价查询", icon: "价", tag: "Shopee", category: "ERP 只读查询", description: "按店铺组与变体 SKU 模糊查询促销价众数并导出", keywords: "SKU 变体SKU 促销价 折扣价 众数 最低价 店铺组 余瑶怡组 模糊查询 ERP 数据库 Excel" },
    ] },
  ];
  const SIDEBAR_MODULES = SIDEBAR_GROUPS.flatMap((group) => group.items.map((item) => ({ ...item, group })));
  let sidebarController = null;
  let sidebarPreferences = null;
  let sidebarNativeLoad = null;
  let sidebarNativeReady = false;
  let sidebarSaveQueue = Promise.resolve();
  let sidebarPendingOperations = [];

  function normalizeSidebarPreferences(value) {
    const uniqueKnown = (values, known, limit) => Array.isArray(values)
      ? [...new Set(values.filter((id) => typeof id === "string" && known.has(id)))].slice(0, limit)
      : [];
    return {
      favorites: uniqueKnown(value?.favorites, new Set(SIDEBAR_MODULES.map((item) => item.id)), SIDEBAR_FAVORITE_LIMIT),
      expandedGroups: uniqueKnown(value?.expandedGroups, new Set(SIDEBAR_GROUPS.map((group) => group.id)), SIDEBAR_GROUPS.length),
    };
  }

  function cacheSidebarPreferences() {
    try { window.localStorage.setItem(SIDEBAR_STORAGE_KEY, JSON.stringify({ ...sidebarPreferences, pendingOperations: sidebarPendingOperations })); } catch (_error) { /* The desktop bridge remains authoritative. */ }
  }

  function validSidebarOperation(operation) {
    return operation?.type === "collapseAll"
      || (operation?.type === "favorite" && typeof operation.enabled === "boolean" && SIDEBAR_MODULES.some((item) => item.id === operation.id))
      || (operation?.type === "group" && typeof operation.enabled === "boolean" && SIDEBAR_GROUPS.some((group) => group.id === operation.id));
  }

  function applySidebarOperation(operation) {
    if (operation.type === "collapseAll") { sidebarPreferences.expandedGroups = []; return true; }
    const values = operation.type === "favorite" ? sidebarPreferences.favorites : sidebarPreferences.expandedGroups;
    const index = values.indexOf(operation.id);
    if (!operation.enabled && index >= 0) values.splice(index, 1);
    else if (operation.enabled && index < 0) {
      if (operation.type === "favorite" && values.length >= SIDEBAR_FAVORITE_LIMIT) return false;
      values.push(operation.id);
    }
    return true;
  }

  function queueNativeSidebarSave() {
    const bridge = window.pywebview?.api;
    if (!sidebarNativeReady || typeof bridge?.save_sidebar_preferences !== "function") return;
    sidebarSaveQueue = sidebarSaveQueue.then(async () => {
      const result = await bridge.save_sidebar_preferences(normalizeSidebarPreferences(sidebarPreferences));
      if (!result.ok) throw new Error(result.error || "导航偏好保存失败");
    }).catch(() => {
      showToast("导航偏好未能保存，重启后可能无法恢复，请稍后重试");
    });
  }

  function loadSidebarPreferences() {
    const bridge = window.pywebview?.api;
    if (sidebarNativeLoad || typeof bridge?.get_sidebar_preferences !== "function") return;
    sidebarNativeLoad = (async () => {
      try {
        const result = await bridge.get_sidebar_preferences();
        if (!result.ok) throw new Error(result.error || "无法读取导航偏好");
        const pending = sidebarPendingOperations;
        if (result.preferences !== null && result.preferences !== undefined) {
          sidebarPreferences = normalizeSidebarPreferences(result.preferences);
        }
        // Replay intents on the saved baseline; an early favorite must not erase older favorites.
        // With no native file, the cached state already includes every pending operation.
        const outcomes = result.preferences ? pending.map(applySidebarOperation) : [];
        sidebarController?.revealCurrentGroup(pending);
        sidebarNativeReady = true;
        sidebarPendingOperations = [];
        cacheSidebarPreferences();
        sidebarController?.update();
        state.page?.onFavoritesChanged?.();
        if (!pending.length) sidebarController?.scrollToCurrent();
        if (pending.length) queueNativeSidebarSave();
        if (outcomes.includes(false)) showToast("已恢复原有常用模块，最多固定 5 个，请先取消一个再添加");
      } catch (_error) {
        sidebarNativeLoad = null;
        showToast("导航偏好读取失败，暂时使用本次会话设置");
      }
    })();
  }

  function saveSidebarPreferences(operation) {
    if (!sidebarNativeReady) {
      // Keep pending intents across an early page change before pywebviewready.
      // Keep removals in order: they may free a slot for a later addition at the five-item limit.
      sidebarPendingOperations.push(operation);
    }
    cacheSidebarPreferences();
    if (sidebarNativeReady) queueNativeSidebarSave(); else loadSidebarPreferences();
  }

  // Local outline icons keep the desktop client independent of icon fonts and CDNs.
  const ICONS = {
    dashboard: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    finance: "M4 6h15a2 2 0 0 1 2 2v11a1 1 0 0 1-1 1H5a3 3 0 0 1-3-3V6a2 2 0 0 1 2-2l13-2v4 M21 11h-5a2 2 0 0 0 0 4h5 M17 13h.1",
    mabang: "m3 7 9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10 M7.5 4.5l9 5",
    ziniao: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M2 12h20 M12 2a16 16 0 0 0 0 20 16 16 0 0 0 0-20",
    tools: "M14.7 6.3a5 5 0 0 0-6.4 6.4l-5.5 5.5a2 2 0 0 0 3 3l5.5-5.5a5 5 0 0 0 6.4-6.4l-3 3-3-3Z",
    echotik: "M3 16l6-6 4 4 8-9 M15 5h6v6 M4 21h16",
    bigseller: "M4 8h16l1 13H3z M8 10V6a4 4 0 0 1 8 0v4",
    erp: "M20 5.5a8 3.5 0 1 1-16 0 8 3.5 0 1 1 16 0 M4 5.5v13a8 3.5 0 0 0 16 0v-13 M4 12a8 3.5 0 0 0 16 0",
    settings: "m10 2-.6 2.6-2 .9-2.3-1.2-2.4 4.1L5 10v4l-2.3 1.6 2.4 4.1 2.3-1.2 2 .9L10 22h4l.6-2.6 2-.9 2.3 1.2 2.4-4.1L19 14v-4l2.3-1.6-2.4-4.1-2.3 1.2-2-.9L14 2z M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
    search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0 M16 16l5 5",
    star: "m12 2 3.1 6.4 7 1-5.1 5 1.2 7-6.2-3.3-6.2 3.3 1.2-7-5.1-5 7-1z",
    fold: "m11 6-6 6 6 6 M19 6l-6 6 6 6",
    next: "m9 6 6 6-6 6",
    close: "m6 6 12 12 M18 6 6 18",
    help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9a3 3 0 1 1 5 2.2c-1 .8-2 1.1-2 2.6 M12 17h.1",
    folder: "M3 18V5a2 2 0 0 1 2-2h4l3 3h7a2 2 0 0 1 2 2v2 M3 19l2.5-8A1.5 1.5 0 0 1 7 10h14a1 1 0 0 1 1 1.3l-2.3 7.4A2 2 0 0 1 17.8 20H4a1 1 0 0 1-1-1z",
    account: "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M4.5 20a7.5 6 0 0 1 15 0",
    list: "M4 5h.2 M4 12h.2 M4 19h.2 M9 5h12 M9 12h12 M9 19h12",
    sheet: "M4 3h16v18H4z M4 9h16 M4 15h16 M10 9v12",
    chart: "M3 3v18h18 M8 16v-5 M13 16V5 M18 16V8",
    price: "M3 3h9l10 10-9 9L3 12z M9 7.5a1.5 1.5 0 1 1-3 0 1.5 1.5 0 1 1 3 0",
    truck: "M3 17H2V5h13v12H8 M15 8h4l3 5v4h-2 M15 13h7 M8 17.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0 M20 17.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0",
    link: "M10 13a4.5 4.5 0 0 0 6.8.4l3.5-3.5a4.5 4.5 0 0 0-6.4-6.4l-2 2 M14 11a4.5 4.5 0 0 0-6.8-.4l-3.5 3.5a4.5 4.5 0 0 0 6.4 6.4l2-2",
    invoice: "M5 2h10l4 4v16H5z M14 2v5h5 M9 11h6 M9 15h6 M9 19h3",
    scale: "M3 20 6 9h12l3 11z M15 6a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
    sync: "M3 10a9 9 0 0 1 15-5l3 3 M21 3v5h-5 M21 14a9 9 0 0 1-15 5l-3-3 M3 21v-5h5",
    shield: "M12 2 4 5v6q0 7 8 11 8-4 8-11V5z M8.5 11.5l2.5 2.5 5-5",
    download: "M12 3v12 M7 10l5 5 5-5 M3 15v5h18v-5",
    gift: "M4 11v10h16V11 M2 7h20v4H2z M12 7v14 M12 7C4 7 4 2 7 2c2 0 4 2 5 5 1-3 3-5 5-5 3 0 3 5-5 5",
    store: "M4 12v9h16v-9 M5 3h14l3 6a3.3 3.3 0 0 1-6.6 0 3.4 3.4 0 0 1-6.8 0A3.3 3.3 0 0 1 2 9Z M9 21v-6h6v6",
    bolt: "m14 2-11 12h8l-1 8 11-12h-8z",
  };

  function icon(name, size = 18) {
    return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="${ICONS[name] || ICONS.dashboard}"/></svg>`;
  }

  const WORKSPACE_PAGES = [
    { id: "dashboard", name: "工作台", href: "dashboard.html" },
    { id: "settings", name: "系统设置", href: "settings.html" },
    ...SIDEBAR_MODULES,
  ];
  const pageById = (id) => WORKSPACE_PAGES.find((page) => page.id === id);
  const isPreview = () => location.hostname === "127.0.0.1" && new URLSearchParams(location.search).has("preview");

  // Only known module ids and display preferences belong in browser storage.
  function readPreference(key, fallback, session = false) {
    try {
      const storage = session ? window.sessionStorage : window.localStorage;
      return JSON.parse(storage.getItem("hqyl.workspace." + key)) ?? fallback;
    } catch { return fallback; }
  }

  function writePreference(key, value, session = false) {
    try {
      const storage = session ? window.sessionStorage : window.localStorage;
      storage.setItem("hqyl.workspace." + key, JSON.stringify(value));
    } catch { /* Keep navigation usable with disabled storage. */ }
  }

  function workspaceIds(key, session = false) {
    const values = readPreference(key, [], session);
    return Array.isArray(values) ? [...new Set(values.filter((id) => pageById(id)))] : [];
  }

  async function navigateTo(href) {
    // Include preferences added while a previous save was in flight.
    await sidebarNativeLoad;
    let pendingSave;
    do {
      pendingSave = sidebarSaveQueue;
      await pendingSave;
    } while (pendingSave !== sidebarSaveQueue);
    const target = new URL(href, location.href);
    if (isPreview()) {
      target.searchParams.set("preview", "1");
      const account = new URLSearchParams(location.search).get("account");
      if (Object.hasOwn(VENDOR_META, account)) target.searchParams.set("account", account);
    }
    window.location.href = target.href;
  }

  function initWorkspace(activePage) {
    const main = document.querySelector(".app-shell > main");
    if (!main || !pageById(activePage)) return;
    const bar = document.createElement("div");
    bar.className = "workspace-bar";
    bar.innerHTML = `
      <nav class="workspace-tabs" aria-label="已打开页面"></nav>
      <div class="workspace-actions">
        <button type="button" id="workspaceFolder" title="打开默认输出目录" aria-label="打开默认输出目录">${icon("folder")}<span>输出目录</span></button>
        <button type="button" id="workspaceHelp" title="使用帮助" aria-label="使用帮助">${icon("help")}<span>使用帮助</span></button>
        <a class="workspace-account" href="settings.html" aria-label="账号管理" title="账号管理"><i>${icon("account", 20)}</i><span>账号管理</span></a>
      </div>
      <dialog class="workspace-help" aria-labelledby="workspaceHelpTitle">
        <div><h2 id="workspaceHelpTitle">使用帮助</h2><form method="dialog"><button type="submit" aria-label="关闭使用帮助">${icon("close")}</button></form></div>
        <dl>
          <dt>查找工具</dt><dd>按 Ctrl + K 搜索模块、平台或用途，Enter 打开首个结果，Esc 清空搜索。</dd>
          <dt>我的常用</dt><dd>点击工具旁的星标，最多固定 ${SIDEBAR_FAVORITE_LIMIT} 个。再次点击即可取消。</dd>
          <dt>切换页面</dt><dd>顶部页签可返回已打开的工具。切换时页面会重新加载，请先保存填写的内容。关闭页签不会停止后台任务。</dd>
          <dt>账号与文件</dt><dd>在账号管理中添加或切换业务账号。顶部文件夹打开默认输出目录，单独指定的目录请在对应工具中打开。</dd>
        </dl>
      </dialog>`;
    main.before(bar);
    const strip = bar.querySelector(".workspace-tabs");
    function openTabs() {
      const ids = workspaceIds("tabs", true).filter((id) => id !== "dashboard");
      if (activePage !== "dashboard" && !ids.includes(activePage)) ids.push(activePage);
      return ids;
    }
    let tabs = openTabs();
    function renderTabs() {
      writePreference("tabs", tabs, true);
      strip.innerHTML = ["dashboard", ...tabs].map((id) => {
        const item = pageById(id);
        const title = item.group?.id === "ziniao" && !item.name.includes(item.tag) ? item.tag + " " + item.name : item.name;
        const current = activePage === id;
        return `<div class="workspace-tab${current ? " current" : ""}">
          <a href="${item.href}"${current ? ' aria-current="page"' : ""} title="${title}">${title}</a>
          ${id === "dashboard" ? "" : `<button type="button" data-close-tab="${id}" aria-label="关闭 ${title}">${icon("close", 14)}</button>`}
        </div>`;
      }).join("");
      const selected = strip.querySelector(".current");
      if (selected) strip.scrollLeft = Math.max(0, selected.offsetLeft + selected.offsetWidth - strip.clientWidth);
    }
    renderTabs();
    strip.addEventListener("click", (event) => {
      const close = event.target.closest("[data-close-tab]");
      if (!close) return;
      const id = close.dataset.closeTab;
      const index = tabs.indexOf(id);
      tabs.splice(index, 1);
      renderTabs();
      if (id === activePage) navigateTo(pageById(tabs[index] || tabs[index - 1] || "dashboard").href);
      else strip.querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
    });
    strip.addEventListener("wheel", (event) => {
      if (event.deltaY && strip.scrollWidth > strip.clientWidth) {
        event.preventDefault();
        strip.scrollLeft += event.deltaY;
      }
    }, { passive: false });
    $("workspaceHelp").addEventListener("click", () => bar.querySelector("dialog").showModal());
    $("workspaceFolder").addEventListener("click", async () => {
      if (isPreview()) return showToast("界面预览不打开本地目录");
      const dir = activePage === "settings" ? state.outputDir : state.info?.settings?.output_dir;
      if (!dir) return showToast("请先在系统设置中配置默认输出目录");
      try { await openOutput(dir); } catch (error) { showToast(error.message || "打开输出目录失败"); }
    });
    main.parentElement.addEventListener("click", (event) => {
      const link = event.target.closest('.workspace-bar a[href], .dashboard-main a[href], main a[href^="settings.html"]');
      if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (activePage === "settings" && link.matches(".workspace-account")) {
        $("accountsTab").click();
        return;
      }
      if (!link.hasAttribute("aria-current")) navigateTo(link.href);
    });
    window.addEventListener("pageshow", (event) => {
      if (event.persisted) {
        tabs = openTabs();
        renderTabs();
      }
    });
  }

  function toggleFavorite(id) {
    if (!SIDEBAR_MODULES.some((item) => item.id === id)) return;
    const operation = { type: "favorite", id, enabled: !sidebarPreferences.favorites.includes(id) };
    if (!applySidebarOperation(operation)) {
      const message = "最多固定 5 个常用模块，请先取消一个";
      $("navAnnouncement").textContent = message;
      showToast(message);
      return;
    }
    saveSidebarPreferences(operation);
    sidebarController.update();
    $("navAnnouncement").textContent = operation.enabled ? "已添加到我的常用" : "已取消常用";
    state.page?.onFavoritesChanged?.();
  }


  function renderSidebar(activePage) {
    const sidebar = $("appSidebar");
    if (!sidebar || sidebarController?.element === sidebar) return;
    if (!sidebarPreferences) {
      try {
        const cached = JSON.parse(window.localStorage.getItem(SIDEBAR_STORAGE_KEY));
        sidebarPreferences = normalizeSidebarPreferences(cached);
        sidebarPendingOperations = Array.isArray(cached?.pendingOperations) ? cached.pendingOperations.filter(validSidebarOperation) : [];
      }
      catch (_error) { sidebarPreferences = normalizeSidebarPreferences(null); }
    }
    const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
    const current = SIDEBAR_MODULES.find((item) => item.id === activePage);
    sidebar.classList.add("sidebar-compact");
    sidebar.innerHTML = `
      <div class="brand-row">
        <a class="brand" href="dashboard.html" aria-label="返回工作台">
          <img src="../assets/logo.png" width="46" height="46" alt="" />
          <div class="brand-copy"><div class="brand-title">寰球云联</div><div class="brand-subtitle">自动化平台</div></div>
        </a>
        <button id="sidebarToggle" type="button" aria-controls="navGroups">${icon("fold", 17)}</button>
      </div>
      <div class="nav-toolbar">
        <div class="nav-search">${icon("search", 17)}<input id="navSearch" type="text" role="searchbox" enterkeyhint="search" placeholder="搜索模块 / 平台" aria-label="搜索模块、平台或用途" aria-keyshortcuts="Control+K Meta+K" autocomplete="off" /><kbd class="nav-search-shortcut">Ctrl K</kbd><button class="nav-search-clear" type="button" aria-label="清空模块搜索" hidden>${icon("close", 15)}</button></div>
        <button class="nav-expand-search" type="button" title="搜索模块 (Ctrl K)" aria-label="搜索模块">${icon("search")}</button>
        <a class="nav-settings nav-home${activePage === "dashboard" ? " active" : ""}" data-page="dashboard" title="工作台" href="dashboard.html"${activePage === "dashboard" ? ' aria-current="page"' : ""}>${icon("dashboard")}<span>工作台</span></a>
      </div>
      <nav class="nav-tree" aria-label="流程导航">
        <section class="nav-favorites" id="navFavorites" aria-label="我的常用" hidden><div class="nav-list-heading"><span>我的常用</span><span class="nav-list-count" id="navFavoriteCount"></span></div><div id="navFavoriteList"></div></section>
        <div class="nav-list-heading nav-browse-heading"><span id="navListTitle">全部模块</span><button type="button" class="nav-collapse-all" aria-label="收起全部分组">全部收起</button></div>
        <div id="navGroups"></div>
        <div id="navSearchResults" hidden></div>
        <div class="nav-empty-state" id="navSearchEmpty" hidden>没有找到模块，试试名称、平台或用途。</div>
      </nav>
      <div class="nav-footer">
        <a class="nav-settings${activePage === "settings" ? " active" : ""}" data-page="settings" title="系统设置" href="settings.html"${activePage === "settings" ? ' aria-current="page"' : ""}>${icon("settings")}<span>系统设置</span></a>
        <div class="side-status">
          <div class="side-version-row">${icon("bolt", 17)}<span>当前版本</span><strong>v<span id="appVersion">—</span></strong><span class="side-channel">稳定版</span></div>
          <div id="updateSummary" class="side-hint">模块按需加载</div>
        </div>
      </div>
      <div class="sr-only" id="navAnnouncement" role="status" aria-live="polite"></div>`;
    const search = $("navSearch");
    const tree = sidebar.querySelector(".nav-tree");
    const toggle = $("sidebarToggle");
    const narrow = window.matchMedia("(max-width: 900px)");
    function setCollapsed(collapsed) {
      sidebar.classList.toggle("folded", collapsed);
      toggle.title = collapsed ? "展开菜单" : "收起菜单";
      toggle.setAttribute("aria-label", toggle.title);
      toggle.setAttribute("aria-expanded", String(!collapsed));
    }
    function expandSearch() {
      setCollapsed(false);
      search.focus();
      search.select();
    }
    function restoreCollapsed() {
      setCollapsed(narrow.matches || readPreference("folded", false) === true);
    }
    restoreCollapsed();
    narrow.addEventListener("change", restoreCollapsed);
    toggle.addEventListener("click", () => {
      const collapsed = !sidebar.classList.contains("folded");
      setCollapsed(collapsed);
      if (!narrow.matches) writePreference("folded", collapsed);
      if (!collapsed) scrollToCurrent();
    });
    sidebar.querySelector(".nav-expand-search").addEventListener("click", expandSearch);
    search.addEventListener("focus", () => { if (narrow.matches) setCollapsed(false); });
    let composing = false;
    let browseScrollTop = 0;
    let wasSearching = false;
    const queryTokens = () => search.value.normalize("NFKC").trim().toLowerCase().split(/\s+/).filter(Boolean);
    const matches = () => {
      const tokens = queryTokens();
      return SIDEBAR_MODULES.filter((item) => {
        const text = [item.name, item.category, item.description, item.tag, item.keywords, item.group.name, item.group.keywords].join(" ").normalize("NFKC").toLowerCase();
        return tokens.every((token) => text.includes(token));
      });
    };
    function renderRow(item, searchResult = false) {
      const selected = item.id === activePage;
      const favorite = sidebarPreferences.favorites.includes(item.id);
      const path = `${item.group.name} / ${item.category}`;
      const title = `${item.name}\n${path}\n${item.description}`;
      const unavailable = unavailableTool(item.id);
      return `<div class="nav-row${selected ? " active" : ""}${searchResult ? " nav-search-result" : ""}"><a class="nav-leaf${selected ? " active" : ""}" data-page="${item.id}" ${unavailable ? 'aria-disabled="true" tabindex="-1"' : `href="${item.href}"`} title="${escape(unavailable?.unavailable_reason || title)}" aria-label="${escape(`${item.name}，${path}，${unavailable ? '精简版不可用' : item.description}`)}"${selected ? ' aria-current="page"' : ""}><span class="nav-leaf-icon" aria-hidden="true"></span><span class="nav-leaf-copy"><strong>${escape(item.name)}</strong>${searchResult ? `<small class="nav-result-path">${escape(unavailable ? '精简版不可用' : path)}</small>` : ""}</span>${searchResult ? "" : `<span class="nav-item-tag">${escape(unavailable ? '不可用' : item.tag)}</span>`}</a><button type="button" class="nav-favorite-toggle" data-nav-favorite="${item.id}" aria-pressed="${favorite}" aria-label="${favorite ? "取消常用" : "设为常用"}：${escape(item.name)}" title="${favorite ? "取消常用" : "设为常用（最多 5 个）"}">${icon("star", 15)}</button></div>`;
    }
    function update() {
      const focused = document.activeElement;
      const focusedFavorite = focused?.dataset?.navFavorite;
      const focusedGroup = focused?.dataset?.navGroup;
      const focusedContainer = focusedFavorite ? focused.closest("#navFavoriteList, #navSearchResults, #navGroups")?.id : null;
      const searching = queryTokens().length > 0;
      if (searching && !wasSearching) browseScrollTop = tree.scrollTop;
      const previousScrollTop = tree.scrollTop;
      $("navGroups").innerHTML = SIDEBAR_GROUPS.map((group) => {
        const expanded = sidebarPreferences.expandedGroups.includes(group.id);
        const groupItems = SIDEBAR_MODULES.filter((item) => item.group.id === group.id);
        return `<section class="nav-section"><button type="button" class="nav-group-title${current?.group.id === group.id ? " has-current" : ""}" data-nav-group="${group.id}" title="${escape(group.name)}" aria-expanded="${expanded}" aria-controls="navGroup-${group.id}">${icon(group.id)}<span class="nav-group-copy"><strong>${escape(group.name)}</strong></span><span class="nav-group-count" aria-label="${group.items.length} 个模块">${group.items.length}</span><span class="nav-chevron">${icon("next", 15)}</span></button><div class="nav-group-items" id="navGroup-${group.id}"${expanded ? "" : " hidden"}>${groupItems.map((item) => renderRow(item)).join("")}</div></section>`;
      }).join("");
      $("navFavoriteList").innerHTML = sidebarPreferences.favorites.map((id) => renderRow(SIDEBAR_MODULES.find((item) => item.id === id))).join("");
      $("navFavoriteCount").textContent = `${sidebarPreferences.favorites.length} / ${SIDEBAR_FAVORITE_LIMIT}`;
      $("navFavorites").hidden = searching || sidebarPreferences.favorites.length === 0;
      $("navGroups").hidden = searching;
      $("navSearchResults").hidden = !searching;
      const results = searching ? matches() : [];
      $("navSearchResults").innerHTML = results.map((item) => renderRow(item, true)).join("");
      $("navSearchEmpty").hidden = !searching || results.length > 0;
      $("navListTitle").textContent = searching ? `搜索结果 · ${results.length}` : `全部模块 · ${SIDEBAR_MODULES.length}`;
      sidebar.querySelector(".nav-collapse-all").hidden = searching || sidebarPreferences.expandedGroups.length === 0;
      sidebar.querySelector(".nav-search-clear").hidden = search.value.length === 0;
      sidebar.querySelector(".nav-search-shortcut").hidden = search.value.length > 0;
      tree.scrollTop = searching ? (wasSearching ? previousScrollTop : 0) : (wasSearching ? browseScrollTop : previousScrollTop);
      wasSearching = searching;
      if (searching) $("navAnnouncement").textContent = `找到 ${results.length} 个模块`;
      const focusReplacement = focusedFavorite && focusedContainer
        ? $(focusedContainer).querySelector(`[data-nav-favorite="${focusedFavorite}"]`)
        : focusedGroup ? sidebar.querySelector(`[data-nav-group="${focusedGroup}"]`) : null;
      if (focusReplacement?.getClientRects().length) focusReplacement.focus({ preventScroll: true });
      else if (focusedFavorite || focusedGroup) search.focus({ preventScroll: true });
    }
    function revealCurrentGroup(operations = []) {
      const choice = [...operations].reverse().find((operation) => operation.type === "collapseAll" || (operation.type === "group" && operation.id === current?.group.id));
      if (choice && (choice.type === "collapseAll" || !choice.enabled)) return;
      if (current && !sidebarPreferences.expandedGroups.includes(current.group.id)) sidebarPreferences.expandedGroups.push(current.group.id);
    }
    function scrollToCurrent() {
      if (queryTokens().length) return;
      const link = $("navGroups").querySelector('[aria-current="page"]');
      if (!link || !link.getClientRects().length) return;
      const rect = link.getBoundingClientRect();
      const viewport = tree.getBoundingClientRect();
      if (rect.bottom > viewport.bottom) tree.scrollTop += rect.bottom - viewport.bottom + 4;
      else if (rect.top < viewport.top) tree.scrollTop -= viewport.top - rect.top + 4;
    }
    function clearSearch() {
      search.value = "";
      update();
      search.focus();
      $("navAnnouncement").textContent = "已清空搜索，恢复模块分组";
    }
    sidebarController = { element: sidebar, update, revealCurrentGroup, scrollToCurrent };
    revealCurrentGroup();
    if (current && sidebarPendingOperations.length) {
      // Entering a new page reveals its group after earlier-page intents have been replayed.
      sidebarPendingOperations.push({ type: "group", id: current.group.id, enabled: true });
      cacheSidebarPreferences();
    }
    update();
    window.requestAnimationFrame(scrollToCurrent);
    search.addEventListener("input", update);
    search.addEventListener("compositionstart", () => { composing = true; });
    search.addEventListener("compositionend", () => { composing = false; update(); });
    search.addEventListener("keydown", (event) => {
      if (composing || event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") { event.preventDefault(); clearSearch(); }
      else if (event.key === "Enter" && queryTokens().length) {
        event.preventDefault();
        $("navSearchResults").querySelector("a[data-page]")?.click();
      }
    });
    document.addEventListener("keydown", (event) => {
      if (!composing && !event.isComposing && event.keyCode !== 229 && !event.altKey && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault(); expandSearch();
      }
    });
    sidebar.addEventListener("click", async (event) => {
      const favorite = event.target.closest("[data-nav-favorite]");
      if (favorite) {
        const id = favorite.dataset.navFavorite;
        const containerId = favorite.closest("#navFavoriteList, #navSearchResults, #navGroups").id;
        toggleFavorite(id);
        const nextFocus = $(containerId).querySelector(`[data-nav-favorite="${id}"]`);
        if (nextFocus?.getClientRects().length) nextFocus.focus({ preventScroll: true }); else search.focus();
        return;
      }
      const group = event.target.closest("[data-nav-group]");
      if (group) {
        const id = group.dataset.navGroup;
        const folded = sidebar.classList.contains("folded");
        if (folded && search.value) {
          search.value = "";
          update();
        }
        setCollapsed(false);
        const index = sidebarPreferences.expandedGroups.indexOf(id);
        if (folded && index >= 0) {
          sidebar.querySelector(`[data-nav-group="${id}"]`).focus();
          return;
        }
        if (index >= 0) sidebarPreferences.expandedGroups.splice(index, 1); else sidebarPreferences.expandedGroups.push(id);
        saveSidebarPreferences({ type: "group", id, enabled: index < 0 });
        update();
        sidebar.querySelector(`[data-nav-group="${id}"]`).focus({ preventScroll: !folded });
        return;
      }
      if (event.target.closest(".nav-search-clear")) { clearSearch(); return; }
      if (event.target.closest(".nav-collapse-all")) {
        sidebarPreferences.expandedGroups = [];
        saveSidebarPreferences({ type: "collapseAll" });
        update();
        sidebar.querySelector("[data-nav-group]").focus({ preventScroll: true });
        return;
      }
      const link = event.target.closest("a[href]");
      if (link && event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        const destination = SIDEBAR_MODULES.find((item) => item.id === link.dataset.page);
        if (destination && !sidebarPreferences.expandedGroups.includes(destination.group.id)) {
          sidebarPreferences.expandedGroups.push(destination.group.id);
          saveSidebarPreferences({ type: "group", id: destination.group.id, enabled: true });
        }
        await navigateTo(link.href);
      }
    });
  }


  function vendorAccounts(vendor) {
    return state.accounts.filter((account) => account.vendor === vendor);
  }

  function activeAccount(vendor) {
    const activeId = state.activeAccountIds[vendor] || "";
    return state.accounts.find((account) => account.vendor === vendor && account.id === activeId) || null;
  }

  function applyAccountState(accountState) {
    state.accounts = Array.isArray(accountState.accounts) ? accountState.accounts : [];
    state.activeAccountIds = accountState.active_account_ids || {};
    Object.keys(VENDOR_META).forEach((vendor) => {
      const account = activeAccount(vendor);
      const meta = vendorMeta(vendor);
      document.querySelectorAll(`[data-active-account-name][data-vendor="${vendor}"]`).forEach((element) => {
        if (!account) {
          element.textContent = meta.empty;
          return;
        }
        const company = vendor === "ziniao" && account.extra ? account.extra.company : "";
        element.textContent = `${company || account.name} · ${account.username}`;
      });
    });
    if (state.page && typeof state.page.onAccountsChanged === "function") {
      state.page.onAccountsChanged();
    }
  }

  function showToast(message) {
    const toast = $("toast");
    if (!toast) return;
    toast.textContent = message;
    toast.classList.remove("hidden");
    window.setTimeout(() => toast.classList.add("hidden"), 3200);
  }

  async function renderFeatureOwner(pageKey) {
    const module = SIDEBAR_MODULES.find((item) => item.id === pageKey);
    const header = document.querySelector(".page-header");
    if (!module || !header) return;
    if (!featureOwnersReady) {
      featureOwnersReady = new Promise((resolve) => {
        const script = document.createElement("script");
        script.src = commonScriptUrl
          ? new URL("feature-owners.generated.js", commonScriptUrl).href
          : "../assets/feature-owners.generated.js";
        script.onload = () => resolve(window.HQYL_FEATURE_OWNERS);
        script.onerror = () => resolve(null);
        document.head.append(script);
      });
    }
    const data = await featureOwnersReady;
    const employeeId = data?.schema === 1 ? data.owners?.[module.href] : null;
    if (!/^[A-Z][0-9]{4,8}$/.test(employeeId || "") || $("featureOwnerBadge")) return;
    const badge = document.createElement("div");
    badge.id = "featureOwnerBadge";
    badge.className = "feature-owner-badge";
    badge.title = "按该功能首次新增的 Git 作者确定负责人";
    const label = document.createElement("span");
    label.textContent = "负责人";
    const employee = document.createElement("strong");
    employee.textContent = `工号 ${employeeId}`;
    badge.append(label, employee);
    const taskBadge = header.querySelector("#taskBadge");
    if (taskBadge) {
      const meta = document.createElement("div");
      meta.className = "page-header-meta";
      taskBadge.before(meta);
      meta.append(badge, taskBadge);
    } else {
      header.append(badge);
    }
  }

  function setBadge(kind, text) {
    const badge = $("taskBadge");
    if (!badge) return;
    badge.className = `status-pill ${kind}`;
    badge.textContent = text;
  }

  function isLogPinnedToBottom(box) {
    return box.scrollHeight - box.scrollTop - box.clientHeight <= 24;
  }

  function copyTextFallback(text) {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.readOnly = true;
    textarea.style.position = "fixed";
    textarea.style.opacity = "0";
    textarea.style.pointerEvents = "none";
    document.body.appendChild(textarea);
    textarea.select();
    try {
      return document.execCommand("copy");
    } catch (_error) {
      return false;
    } finally {
      textarea.remove();
    }
  }

  async function copyLogs() {
    const box = $("logBox");
    const logs = box ? box.textContent : "";
    if (!logs.trim()) {
      showToast("暂无日志可复制");
      return;
    }

    let copied = false;
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(logs);
        copied = true;
      } catch (_error) {
        copied = false;
      }
    }
    if (!copied) copied = copyTextFallback(logs);
    showToast(copied ? "日志已复制" : "复制失败，请手动选中日志复制");
  }

  function initializeLogControls() {
    const copyButton = $("copyLogBtn");
    if (copyButton) copyButton.addEventListener("click", copyLogs);
  }

  function appendLog(message) {
    const box = $("logBox");
    if (!box) return;
    const pinnedToBottom = isLogPinnedToBottom(box);
    box.textContent += `${box.textContent ? "\n" : ""}${message}`;
    if (pinnedToBottom) box.scrollTop = box.scrollHeight;
  }

  function resetTaskView() {
    if ($("recordCount")) $("recordCount").textContent = "0";
    if ($("outputFile")) $("outputFile").textContent = "未生成";
    if ($("statusText")) $("statusText").textContent = "任务准备中";
    if ($("logBox")) $("logBox").textContent = "";
    state.outputFile = "";
    if (state.page && typeof state.page.resetResult === "function") state.page.resetResult();
  }

  function stopPolling() {
    if (state.pollTimer) window.clearInterval(state.pollTimer);
    state.pollTimer = 0;
  }

  function setRunning(running) {
    if (state.page && typeof state.page.setRunning === "function") state.page.setRunning(running);
  }

  function renderTask(task) {
    if (!task || !task.ok) return;
    if (typeof state.page?.taskContextFilter === "function" && !state.page.taskContextFilter(task.context || {})) return;
    renderGlobalTaskStatus(task);
    const box = $("logBox");
    if (box) {
      const pinnedToBottom = isLogPinnedToBottom(box);
      const previousScrollTop = box.scrollTop;
      box.textContent = (task.logs || []).join("\n");
      box.scrollTop = pinnedToBottom ? box.scrollHeight : previousScrollTop;
    }
    if (state.page && typeof state.page.onTaskUpdate === "function") state.page.onTaskUpdate(task);
    if (task.status === "running" || task.status === "pending") {
      if (task.stop_requested) {
        setBadge("pending", "停止中");
        if ($("statusText")) $("statusText").textContent = task.tool === "shopee_ads"
          ? "正在停止任务，未提交支付的店铺将立即跳过" : "正在停止任务";
      } else {
        setBadge("running", "运行中");
        if ($("statusText")) $("statusText").textContent = "任务运行中";
      }
      setRunning(true);
      return;
    }
    setRunning(false);
    if (task.status === "success") {
      const businessFailed = task.result && task.result.success === false;
      const hasPartialSuccess = businessFailed && Number(task.result.success_store_count || 0) > 0;
      setBadge(businessFailed ? "failed" : "success", hasPartialSuccess ? "部分完成" : (businessFailed ? "失败" : "已完成"));
      if ($("statusText")) {
        $("statusText").textContent = businessFailed
          ? (task.result.message || (hasPartialSuccess ? "任务部分完成" : "任务失败"))
          : "任务已完成";
      }
      if (state.page && typeof state.page.applyResult === "function") state.page.applyResult(task.result || {});
    } else if (task.status === "stopped") {
      if (task.result && state.page && typeof state.page.applyResult === "function") state.page.applyResult(task.result);
      setBadge("stopped", "已停止");
      if ($("statusText")) $("statusText").textContent = (task.result && task.result.message) || "任务已手动停止";
    } else if (task.status === "failed") {
      if (task.result && state.page && typeof state.page.applyResult === "function") state.page.applyResult(task.result);
      const incomplete = task.result && task.result.is_complete === false;
      setBadge("failed", incomplete ? "结果不完整" : "失败");
      if ($("statusText")) $("statusText").textContent = incomplete ? (task.result.completion_message || "结果不完整，请处理失败项后继续补查") : "任务失败";
      if (task.error && box && !box.textContent.includes(task.error)) appendLog(task.error);
    }
  }

  function renderGlobalTaskStatus(task) {
    const summary = $("updateSummary");
    if (!summary || !task || !task.ok) return;
    if (task.result?.preview) { summary.textContent = "界面演示 · 未处理真实文件"; return; }
    if (task.status === "running" || task.status === "pending") {
      summary.textContent = task.stop_requested
        ? `${task.name || "后台任务"}停止中`
        : `${task.name || "后台任务"}运行中`;
    } else if (task.status === "stopped") {
      summary.textContent = `${task.name || "最近任务"}已停止`;
    } else if (task.status === "success") {
      if (task.tool === "shopee_id_monthly_invoice" && task.result?.status === "complete_with_unavailable") {
        summary.textContent = `${task.name || "最近任务"}已完成，可补查税票`;
      } else {
        summary.textContent = task.result && task.result.success === false
          ? `${task.name || "最近任务"}完成但存在失败项`
          : `${task.name || "最近任务"}已完成`;
      }
    } else if (task.status === "failed") {
      summary.textContent = `${task.name || "最近任务"}${task.result && task.result.is_complete === false ? "结果不完整" : "执行失败"}`;
    }
  }

  async function pollTask() {
    if (!state.taskId) return;
    const requestedTaskId = state.taskId;
    try {
      const task = await api().get_task_status(requestedTaskId);
      if (state.taskId !== requestedTaskId) return;
      if (typeof state.page?.taskContextFilter === "function" && !state.page.taskContextFilter(task.context || {})) { stopPolling(); return; }
      renderTask(task);
      if (task.status === "success" || task.status === "failed" || task.status === "stopped") stopPolling();
    } catch (error) {
      if (state.taskId !== requestedTaskId) return;
      appendLog(error.message || String(error));
      stopPolling();
      setRunning(false);
    }
  }

  function startPolling() {
    stopPolling();
    state.pollTimer = window.setInterval(pollTask, 1000);
    pollTask();
  }

  async function startTask(taskFactory, isCurrentRequest = () => true) {
    resetTaskView();
    setRunning(true);
    setBadge("running", "启动中");
    try {
      const task = await taskFactory();
      if (!isCurrentRequest()) return null;
      if (!task.ok) throw new Error(task.error || "任务启动失败");
      if (typeof state.page?.taskContextFilter === "function" && !state.page.taskContextFilter(task.context || {})) return null;
      state.taskId = task.id;
      renderTask(task);
      startPolling();
      return task;
    } catch (error) {
      if (!isCurrentRequest()) return null;
      setRunning(false);
      setBadge("failed", "启动失败");
      appendLog(error.message || String(error));
      showToast(error.message || String(error));
      return null;
    }
  }

  async function restoreLatestTask(tool) {
    if (!tool || typeof api().get_latest_task_status !== "function") return;
    try {
      const task = await api().get_latest_task_status(tool);
      if (!task.ok || task.empty) return;
      state.taskId = task.id;
      renderTask(task);
      if (task.status === "running" || task.status === "pending") startPolling();
    } catch (_error) {
      // Older packaged bridges may not expose task restoration yet.
    }
  }

  async function restoreLatestTaskFromKeys(tools, contextFilter) {
    if (!Array.isArray(tools) || !tools.length || typeof api().get_latest_task_status !== "function") return null;
    const candidates = [];
    for (const tool of tools) {
      try {
        const task = await api().get_latest_task_status(tool);
        if (!task?.ok || task.empty) continue;
        if (typeof contextFilter === "function" && !contextFilter(task.context || {})) continue;
        candidates.push(task);
      } catch (_error) {
        // One unavailable tool (or an older bridge) must not prevent restoring the others.
      }
    }
    const timestamp = (task) => Date.parse(task.created_at || "") || 0;
    const live = candidates.filter((task) => task.status === "running" || task.status === "pending");
    const selected = (live.length ? live : candidates).sort((a, b) => timestamp(b) - timestamp(a))[0];
    if (!selected) return null;
    if (typeof contextFilter === "function" && !contextFilter(selected.context || {})) return null;
    state.taskId = selected.id;
    renderTask(selected);
    if (selected.status === "running" || selected.status === "pending") startPolling();
    if (state.page && typeof state.page.onTaskRestored === "function") state.page.onTaskRestored(selected);
    return selected;
  }

  async function openOutput(path = "") {
    const target = path || state.outputFile || state.outputDir;
    if (!target) return;
    const result = await api().reveal_path(target);
    if (!result.ok) showToast(result.error || "打开输出目录失败");
  }

  function ensureQuickAccountModal() {
    if ($("quickAccountModal")) return;
    document.body.insertAdjacentHTML("beforeend", `
      <div id="quickAccountModal" class="modal-backdrop hidden" role="dialog" aria-modal="true" aria-labelledby="quickAccountTitle">
        <form id="quickAccountForm" class="account-dialog">
          <div class="account-dialog-header">
            <div class="account-dialog-brand"><span id="quickAccountLogo" class="account-provider-logo large">M</span><div><div id="quickAccountEyebrow" class="section-eyebrow">ACCOUNT</div><h2 id="quickAccountTitle">绑定账号</h2></div></div>
            <button id="closeQuickAccountBtn" class="modal-close" type="button" aria-label="关闭账号窗口">×</button>
          </div>
          <div id="quickAccountNotice" class="account-required-notice"><strong></strong><span></span></div>
          <div class="account-dialog-body">
            <label id="quickCompanyField" hidden><span>紫鸟公司名</span><input id="quickCompany" /></label>
            <label><span>账号名称 <small>选填</small></span><input id="quickAccountName" maxlength="40" /></label>
            <label><span id="quickUsernameLabel">登录账号</span><input id="quickUsername" autocomplete="username" required /></label>
            <label><span id="quickPasswordLabel">登录密码</span><input id="quickPassword" type="password" autocomplete="new-password" required /></label>
            <label id="quickMailField" hidden><span>接收 KEC 验证码的邮箱</span><select id="quickMailAccount"></select></label>
            <div id="quickMailHint" class="credential-tip" hidden>请先在网易 163 邮箱开启 IMAP 服务，填写客户端授权码。登录 KEC 时会自动读取验证码。</div>
          </div>
          <div class="account-dialog-actions"><button id="cancelQuickAccountBtn" class="secondary" type="button">取消</button><button id="submitQuickAccountBtn" class="primary" type="submit">确认绑定</button></div>
        </form>
      </div>`);
    $("closeQuickAccountBtn").addEventListener("click", closeQuickAccountModal);
    $("cancelQuickAccountBtn").addEventListener("click", closeQuickAccountModal);
    $("quickAccountModal").addEventListener("click", (event) => {
      if (event.target === $("quickAccountModal")) closeQuickAccountModal();
    });
    $("quickAccountForm").addEventListener("submit", submitQuickAccount);
  }

  let quickAccountVendor = "mabang";
  let editingAccountId = "";

  function openAccountDialog(vendor, continuation = null, existing = null) {
    ensureQuickAccountModal();
    quickAccountVendor = vendor;
    state.accountContinuation = continuation;
    const ziniao = vendor === "ziniao";
    const mail = vendor === "mail";
    const kec = vendor === "kec";
    editingAccountId = (mail || kec) && existing?.vendor === vendor ? existing.id : "";
    const meta = vendorMeta(vendor);
    $("quickAccountForm").reset();
    const notice = $("quickAccountNotice");
    notice.hidden = typeof continuation !== "function";
    notice.querySelector("strong").textContent = mail ? "请先添加接收验证码的邮箱" : "运行前需要绑定账号";
    notice.querySelector("span").textContent = mail ? "保存邮箱后会继续绑定 KEC 账号。" : "添加成功后会自动继续当前操作。";
    $("quickCompanyField").hidden = !ziniao;
    $("quickCompany").required = ziniao;
    $("quickAccountLogo").textContent = meta.logo;
    $("quickAccountLogo").style.background = meta.color || "";
    $("quickAccountEyebrow").textContent = meta.eyebrow;
    $("quickAccountTitle").textContent = (editingAccountId ? "编辑" : "绑定") + (mail ? meta.title : `${meta.label}账号`);
    $("quickAccountName").value = editingAccountId ? existing.name : "";
    $("quickUsernameLabel").textContent = mail ? "邮箱地址" : `${meta.label}账号`;
    $("quickUsername").type = mail ? "email" : "text";
    $("quickUsername").placeholder = mail ? "用户名@163.com" : "";
    $("quickUsername").value = editingAccountId ? existing.username : "";
    $("quickUsername").readOnly = Boolean(editingAccountId);
    $("quickPasswordLabel").textContent = mail ? "邮箱授权码" : `${meta.label}密码`;
    $("quickPassword").required = !editingAccountId;
    $("quickPassword").placeholder = editingAccountId ? "留空保留原值" : "";
    $("quickMailHint").hidden = !mail;
    $("quickMailField").hidden = !kec;
    const selector = $("quickMailAccount");
    selector.required = kec;
    selector.replaceChildren();
    if (kec) {
      const mailboxes = vendorAccounts("mail");
      selector.add(new Option("请选择已添加的邮箱", ""));
      for (const mailbox of mailboxes) selector.add(new Option(mailbox.username, mailbox.id));
      const linked = editingAccountId ? existing.extra?.mail_account_id : "";
      selector.value = linked || (mailboxes.length === 1 ? mailboxes[0].id : "");
    }
    $("submitQuickAccountBtn").textContent = editingAccountId ? "保存修改" : "确认绑定";
    $("quickAccountModal").classList.remove("hidden");
    window.setTimeout(() => $(editingAccountId ? "quickAccountName" : ziniao ? "quickCompany" : "quickUsername").focus(), 0);
  }

  function closeQuickAccountModal() {
    if ($("submitQuickAccountBtn").disabled) return;
    if ($("quickAccountModal")) $("quickAccountModal").classList.add("hidden");
    $("quickPassword").value = "";
    editingAccountId = "";
    state.accountContinuation = null;
  }

  async function submitQuickAccount(event) {
    event.preventDefault();
    const button = $("submitQuickAccountBtn");
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "正在保存...";
    try {
      const isZiniao = quickAccountVendor === "ziniao";
      const company = isZiniao ? $("quickCompany").value.trim() : "";
      const payload = {
        vendor: quickAccountVendor,
        name: $("quickAccountName").value.trim() || company,
        username: $("quickUsername").value.trim(),
        password: $("quickPassword").value,
        extra: isZiniao ? { company } : quickAccountVendor === "kec" ? { mail_account_id: $("quickMailAccount").value } : {},
      };
      const editing = Boolean(editingAccountId);
      const result = editing ? await api().update_account({ ...payload, id: editingAccountId }) : await api().add_account(payload);
      if (!result.ok) return showToast(result.error || "账号保存失败");
      const continuation = state.accountContinuation;
      applyAccountState(result.account_state || {});
      button.disabled = false;
      closeQuickAccountModal();
      showToast(editing ? "账号已更新" : "账号绑定成功");
      if (typeof continuation === "function") await continuation();
    } catch (error) {
      showToast(["kec", "mail"].includes(quickAccountVendor) ? "账号保存失败，请检查客户端连接" : error.message || String(error));
    } finally {
      button.disabled = false;
      button.textContent = editingAccountId ? "保存修改" : "确认绑定";
    }
  }

  async function initialize(page) {
    state.page = page;
    renderSidebar(page.key);
    loadSidebarPreferences();
    try {
      const info = await api().get_app_info();
      if (!info.ok) throw new Error(info.error || "应用信息加载失败");
      state.info = info;
      sidebarController?.update();
      state.outputDir = (info.settings || {}).output_dir || "";
      document.title = `${page.title} - ${info.app.name}`;
      if ($("appVersion")) $("appVersion").textContent = info.app.version;
      if (info.app.build_profile?.name === "limited") {
        const channel = document.querySelector(".side-channel");
        if (channel) channel.textContent = "精简版";
        if ($("updateSummary")) $("updateSummary").textContent = "部分功能不可用，详见工作台";
      }
      applyAccountState(info.account_state || {});
      if (unavailableTool(page.key)) {
        const notice = document.createElement("section");
        notice.className = "surface limited-build-notice";
        const heading = document.createElement("h1");
        heading.textContent = `${page.title} · 精简版不可用`;
        const explanation = document.createElement("p");
        explanation.textContent = unavailableTool(page.key).unavailable_reason;
        const back = document.createElement("a");
        back.href = "dashboard.html";
        back.textContent = "返回工作台";
        notice.append(heading, explanation, back);
        document.querySelector("main")?.replaceChildren(notice);
        return;
      }
      if (SIDEBAR_MODULES.some((item) => item.id === page.key)) {
        const recent = workspaceIds("recent", true).filter((id) => id !== page.key);
        writePreference("recent", [page.key, ...recent].slice(0, 12), true);
      }
      if (typeof page.init === "function") await page.init(info);
      if (typeof api().get_latest_task_status === "function") {
        const latestGlobalTask = await api().get_latest_task_status();
        if (latestGlobalTask.ok) renderGlobalTaskStatus(latestGlobalTask);
      }
      if (Array.isArray(page.taskKeys) && page.taskKeys.length) {
        await restoreLatestTaskFromKeys(page.taskKeys, page.taskContextFilter);
      } else if (page.taskKey) {
        await restoreLatestTask(page.taskKey);
      }
    } catch (error) {
      showToast(error.message || String(error));
    }
  }

  function boot(page) {
    let started = false;
    const start = () => {
      if (started || !window.pywebview || !window.pywebview.api) return;
      started = true;
      initialize(page);
    };
    const domReady = () => {
      renderSidebar(page.key);
      initWorkspace(page.key);
      void renderFeatureOwner(page.key);
      initializeLogControls();
      const preview = isPreview();
      if (preview && (!window.pywebview || !window.pywebview.api)) {
        window.pywebview = { api: createPreviewApi() };
        document.querySelector(".side-channel").textContent = "预览";
        $("updateSummary").textContent = "界面预览 · 不执行真实任务";
      }
      start();
      if (!started) {
        window.addEventListener("pywebviewready", start, { once: true });
        const timer = window.setInterval(() => {
          start();
          if (started) window.clearInterval(timer);
        }, 100);
      }
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", domReady, { once: true });
    else domReady();
  }

  function createPreviewApi() {
    let accounts = [];
    let activeAccountIds = {};
    let previewVietnamManifest = null;
    let developerPermissionSnapshot = null;
    let developerPermissionSequence = 0;
    const previewParams = new URLSearchParams(location.search);
    const previewState = previewParams.get("state") || "empty";
    const beijingNow = new Date(Date.now() + 8 * 3600000);
    const previousMonthEnd = new Date(Date.UTC(beijingNow.getUTCFullYear(), beijingNow.getUTCMonth(), 0)).toISOString().slice(0, 10);
    if (previewParams.get("account") === "echotik") {
      accounts = [{ id: "preview-echotik", vendor: "echotik", name: "EchoTik 预览账号", username: "preview@example.com", extra: {} }];
      activeAccountIds = { echotik: "preview-echotik" };
    } else if (previewParams.get("account") === "kec") {
      accounts = [
        { id: "preview-mail", vendor: "mail", name: "账单邮箱", username: "demo@example.com", extra: {} },
        { id: "preview-kec", vendor: "kec", name: "KEC 演示账号", username: "demo", extra: { mail_account_id: "preview-mail" } },
      ];
      activeAccountIds = { kec: "preview-kec", mail: "preview-mail" };
    } else if (previewParams.get("account") === "mabang") {
      accounts = [{ id: "preview-mabang", vendor: "mabang", name: "马帮预览账号", username: "13800000000", extra: {} }];
      activeAccountIds = { mabang: "preview-mabang" };
    } else if (previewParams.get("account") === "bigseller") {
      accounts = [{ id: "preview-bigseller", vendor: "bigseller", name: "BigSeller 演示账号", username: "demo@example.com", extra: {} }];
      activeAccountIds = { bigseller: "preview-bigseller" };
    } else if (previewParams.get("account") === "ziniao") {
      accounts = [{ id: "preview-ziniao", vendor: "ziniao", name: "紫鸟演示账号", username: "preview@example.com", extra: { company: "演示公司" } }];
      activeAccountIds = { ziniao: "preview-ziniao" };
    }
    const previewManifestPath = "C:\\Preview\\越南收支核对\\2026-05\\vn_202605_preview\\manifest.json";
    if (previewState !== "empty") {
      const complete = previewState === "ready_to_generate" || previewState === "final_ready";
      const validationFailed = previewState === "validation_failed";
      previewVietnamManifest = {
        schema_version: 1,
        run_id: "vn_202605_preview",
        period: "2026-05",
        status: previewState === "final_ready" ? "final_ready" : complete ? "mabang_ready" : "running",
        stores: ["越南店铺 A", "越南店铺 B"].map((store_name) => ({ store_name, reports: Object.fromEntries(["income", "ads", "affiliate", "ads_credit"].map((key) => [key, { status: complete || validationFailed ? "success" : "running" }])) })),
        mabang: {
          reports: Object.fromEntries(["income_detail", "income_summary", "refund_part_01_10", "refund_part_11_20", "refund_part_21_end", "refunds_merged"].map((key) => [key, { status: complete ? "success" : "pending", row_count: complete ? 20 : 0 }])),
          validation: { status: validationFailed ? "failed" : complete ? "passed" : "pending", order_count_diff: validationFailed ? 2 : 0, receivable_diff: validationFailed ? "158.20" : "0" },
        },
        final: previewState === "final_ready" ? { status: "ready", output_file: "output\\越南Shopee收支报表.xlsx", unmatched_count: 1, finished_at: "2026-07-11 10:20:00" } : { status: "pending" },
        config: { profit_rates: {} },
      };
    }
    const tasks = {};
    const accountState = () => ({ accounts, active_account_ids: activeAccountIds });
    const startPreviewTask = (tool, result = {}) => {
      const task = { ok: true, id: `preview-${tool}`, tool, status: "success", logs: ["预览任务已完成"], result };
      tasks[tool] = task;
      return task;
    };
    const previewScopedDirs = (tool, country = "") => {
      const code = country || (tool === "lazada_ads_data" || tool === "lazada_bill_detail" ? "TH" : "");
      const name = { TH: "泰国", PH: "菲律宾", MY: "马来西亚", ID: "印尼", VN: "越南" }[code] || "泰国";
      const root = "C:\\Users\\Demo\\Desktop\\log";
      const folder = { kec_bill_download: "KEC账单数据下载", mabang_order_weight_export: "马帮出库订单重量核查", mabang_order_sku_export: "马帮订单SKU汇总", mabang_stock_label_sku_export: "马帮自定义分类SKU导出", ph_cancel_refund_sync: "菲律宾取消订单同步退款", lazada_ads_data: "lz泰国广告数据", temu_fee_refund_export: "TEMU面单费与退货退款", temu_activity_export: "TEMU活动报名导出", temu_financial_export: "TEMU财务报表导出", lz_warehouse_inventory: "lz各仓库存", warehouse_sales_export: "商品仓库报表导出", shopee_id_monthly_invoice: "Shopee印尼月度税票" }[tool] || "lz各仓库存";
      const defaults = tool === "lazada_bill_detail"
        ? { output_dir: `${root}\\Lazada${name}账单明细`, screenshot_root: `${root}\\Lazada${name}账单明细截图` }
        : { output_dir: `${root}\\${folder}` };
      let saved = {};
      try { saved = JSON.parse(window.localStorage.getItem("hqyl.preview.scopedOutputDirs") || "{}")[`${tool}:${code}`] || {}; } catch (_error) { /* Keep independent defaults. */ }
      return { ...defaults, ...saved };
    };
    return {
      async get_app_info() { return { ok: true, app: { name: "寰球云联自动化平台", version: "1.0.58" }, date_range: { start_date: "2026-06-01", end_date: "2026-06-23" }, settings: { output_dir: "C:\\Users\\Demo\\Desktop", vietnam_last_manifest_path: previewVietnamManifest ? previewManifestPath : "", rows_per_page: 500, update_manifest_url: "", captcha_username: "preview-user", captcha_password_configured: true, dingtalk: { app_key_configured: true, app_key_masked: "din****key", app_secret_configured: true, user_count: 1, operator_names: ["王小妹"] }, sales_group_ids: ["preview-group"], income_expense_category_ids: [], income_expense_warehouse_keys: [] }, account_state: accountState(), kec_bill_download: previewScopedDirs("kec_bill_download"), mabang_order_weight_export: { start_time: previousMonthEnd.slice(0, 7) + "-01 00:00:00", end_time: previousMonthEnd + " 23:59:59", output_dir: previewScopedDirs("mabang_order_weight_export").output_dir }, group_sales_report: { groups: [{ id: "preview-group", name: "示例小组" }] }, warehouse_sales_export: { month_range: { start_month: "2026-06", end_month: "2026-11" }, categories: [], warehouses: [], developers: [], salespeople: [], output_dir: previewScopedDirs("warehouse_sales_export").output_dir }, mabang_stock_label_sku_export: { labels: [], output_dir: previewScopedDirs("mabang_stock_label_sku_export").output_dir }, mabang_income_expense_report: { date_range: { start_date: "2026-07-01", end_date: "2026-07-31" }, categories: [{ id: "1038955", name: "lazada菲律宾", mabang_name: "lazada菲律宾" }], warehouses: [{ key: "1091307", name: "实速通", warehouse_ids: ["1091307"], mabang_names: ["莫斯科五号仓-实速通"], note: "" }, { key: "1100204", name: "印尼雅仓海外仓", warehouse_ids: ["1100204"], mabang_names: ["ID8803-雅仓海外仓"], note: "" }, { key: "1100500", name: "菲律宾雅仓海外仓", warehouse_ids: ["1100500"], mabang_names: ["PH8807-雅仓海外仓"], note: "" }, { key: "1096191", name: "马来雅仓海外仓", warehouse_ids: ["1096191"], mabang_names: ["MY8805-雅仓海外仓"], note: "" }] } }; },
      async get_latest_task_status(tool) { return tasks[tool] || { ok: false, empty: true }; },
      async get_task_status(id) { return Object.values(tasks).find((task) => task.id === id) || { ok: false, error: "任务不存在" }; },
      async get_lazada_campaign_download_info() {
        return { ok: true, output_dir: "C:\\Preview\\Lazada活动模板", timeout_minutes: 30, default_threshold: "0.95",
          site_aliases: { 菲律宾: "PH", 马来西亚: "MY", 马来: "MY", 泰国: "TH", 印度尼西亚: "ID", 印尼: "ID", 越南: "VN", 新加坡: "SG" } };
      },
      async start_lazada_campaign_download() { return { ok: false, error: "请在桌面应用中运行活动模板下载" }; },
      async get_lazada_campaign_workbook_info() { return { ok: true, preview: true, workflow: "local_excel", supports_reprice_equal_prices: true, supports_sku_price_filter: true, supports_removed_sku_export: true, default_threshold: "0.95", output_dir: "C:\\Preview\\Excel折扣筛选", max_files: 100 }; },
      async choose_lazada_campaign_files() { return { ok: true, paths: ["C:\\Preview\\商品表格.xlsx"] }; },
      async choose_lazada_campaign_sku_price_file() { return { ok: true, preview: true, path: "C:\\Preview\\SKU价格表.xlsx" }; },
      async inspect_lazada_campaign_files(payload = {}) { return { ok: true, preview: true, sku_reference: { enabled: Boolean(payload.sku_price_file), source_file: payload.sku_price_file || "", sku_count: payload.sku_price_file ? 8 : 0 }, files: (payload.source_files || []).map(path => ({ ok: true, name: path.split(/[\\/]/).pop(), mode: payload.mode === "auto" ? "plain" : payload.mode, total_rows: 20, unparseable_rows: 1, sku_removed_rows: payload.sku_price_file ? 2 : 0 })) }; },
      async export_lazada_campaign_template() { return { ok: true, preview: true, output_file: "", path: "" }; },
      async export_lazada_campaign_removed_skus() { return { ok: false, preview: true, error: "界面演示不支持真实导出" }; },
      async start_lazada_campaign_workbook(payload = {}) {
        if (!Array.isArray(payload.source_files) || !payload.source_files.length || payload.source_files.length > 100) return { ok: false, error: "请选择 1 至 100 个 Excel 文件" };
        const repriceEqualPrices = payload.reprice_equal_prices === true;
        const updatedRows = payload.mode === "invited" ? 20 : repriceEqualPrices && Number(payload.threshold) < 1 ? 5 : 0;
        const files = payload.source_files.map(path => ({ name: path.split(/[\\/]/).pop(), mode: payload.mode === "auto" ? "plain" : payload.mode, status: "preview", total_rows: 20, updated_rows: updatedRows, kept_rows: payload.sku_price_file ? 14 : 16, removed_rows: 3, sku_removed_rows: payload.sku_price_file ? 2 : 0, unparseable_rows: 1, source_file: path, processed_file: "", audit_file: "", removed_sku_file: "", removed_sku_preview: payload.sku_price_file ? [{ sku: "DEMO-001", worksheet: "商品", source_row: 3, activity_price: "95", reference_price: "96", reason: "活动价低于SKU参考价格" }, { sku: "DEMO-002", worksheet: "商品", source_row: 8, activity_price: "98", reference_price: "100", reason: "活动价低于SKU参考价格" }] : [] }));
        const result = { preview: true, workflow: "local_excel", is_complete: false, reprice_equal_prices: repriceEqualPrices, file_count: files.length, success_count: 0, failed_count: 0, output_dir: "", output_file: "", archive_file: "", output_files: [], sku_reference: { enabled: Boolean(payload.sku_price_file), source_file: payload.sku_price_file || "", sku_count: payload.sku_price_file ? 8 : 0 }, files };
        ["total_rows", "updated_rows", "kept_rows", "removed_rows", "sku_removed_rows", "unparseable_rows"].forEach(key => { result[key] = files.reduce((total, file) => total + Number(file[key] || 0), 0); });
        const task = startPreviewTask("lazada_campaign_workbook", result);
        task.context = { workflow: "local_excel", source_files: payload.source_files, sku_price_file: payload.sku_price_file || "", mode: payload.mode, threshold: payload.threshold, reprice_equal_prices: repriceEqualPrices, output_dir: payload.output_dir };
        task.logs = ["[界面演示] 仅展示表格筛选流程。", "[界面演示] 未读取真实 Excel，未生成结果文件。"];
        task.created_at = new Date().toISOString();
        return task;
      },
      async get_balance_statistics_info() {
        return { ok: true, preview: true };
      },
      async start_balance_statistics() {
        return { ok: false, error: "界面预览不连接店铺，请在桌面端执行统计" };
      },
      async open_ziniao_download() {
        return { ok: false, error: "界面预览不打开外部下载页" };
      },
      async get_temu_fee_refund_info() {
        return { ok: true, output_dir: previewScopedDirs("temu_fee_refund_export").output_dir };
      },
      async start_temu_fee_refund_export() {
        return { ok: false, error: "界面预览不连接店铺，请在桌面端执行导出" };
      },
      async get_temu_on_sale_export_info() {
        return { ok: true, client_path: "C:\\Program Files\\Ziniao\\ziniao.exe", webdriver_path: "C:\\ziniaodriver", latest: null };
      },
      async start_temu_on_sale_export() {
        return { ok: false, error: "界面预览不连接店铺，请在桌面端执行导出" };
      },
      async get_temu_activity_export_info() {
        return { ok: true, output_dir: previewScopedDirs("temu_activity_export").output_dir, business_date: "2026-11-03",
          sites: [{ code: "PH", name: "菲律宾" }, { code: "MY", name: "马来西亚" }, { code: "TH", name: "泰国" }],
          activity_types: ["限时秒杀", "官方大促", "专题活动"], latest: null };
      },
      async get_temu_financial_export_info() {
        return { ok: true, output_dir: previewScopedDirs("temu_financial_export").output_dir };
      },
      async start_temu_financial_export(payload = {}) {
        const stores = String(payload.store_names || "").split(/\r?\n/).map(name => name.trim()).filter(Boolean);
        const result = {
          preview: true, run_id: "TEMU财务报表_20261104_101500_preview", status: "complete",
          output_dir: previewScopedDirs("temu_financial_export").output_dir,
          store_count: stores.length, success_count: stores.length, failed_count: 0, pending_count: 0,
          row_count: stores.length * 120, is_complete: true, completion_message: `${stores.length} 个店铺已完成导出并生成合并财务报表`,
          merged: { status: "success", file: "", row_counts: { "财务明细": stores.length * 120 }, row_count: stores.length * 120, sheet_count: 1, store_count: stores.length },
          stores: stores.map((name, index) => ({ store_id: `preview-${index}`, store_name: name, status: "success", row_count: 120, sheet_count: 1, result_file: "", raw_file: "", error: "" })),
        };
        const task = startPreviewTask("temu_financial_export", result);
        task.context = { account_id: payload.account_id || activeAccountIds.ziniao || "", manifest_path: "C:\\Preview\\TEMU财务报表导出\\manifest.json" };
        task.logs = ["[界面演示] 展示全球财务明细导出与合并流程，不打开紫鸟、不访问 TEMU。"];
        task.created_at = new Date().toISOString();
        return task;
      },
      async get_temu_financial_export_progress() { return { ok: true, result: null }; },
      async get_shopee_id_monthly_invoice_info() {
        return { ok: true, default_month: "2026-10", output_dir: previewScopedDirs("shopee_id_monthly_invoice").output_dir, client_path: "C:\\Preview\\ziniao.exe", webdriver_path: "C:\\Preview\\drivers", profile: "preview-profile", account_id: activeAccountIds.ziniao || "", latest: null };
      },
      async preview_shopee_id_monthly_invoice_stores(payload = {}) {
        const names = payload.store_scope === "all_indonesia"
          ? ["预览-SP印尼001", "预览-SP印尼002", "预览-SP印尼003"]
          : String(payload.store_names || "").split(/\r?\n/).map(name => name.trim()).filter(Boolean);
        const stores = names.map((name, index) => ({ store_id: `preview-${index + 1}`, store_name: name, requested_name: name, platform_name: "Shopee" }));
        return { ok: true, stores, store_scope: payload.store_scope || "named", issues: [], can_start: stores.length > 0, month: payload.month || "2026-10", preview_token: "preview-token", profile: "preview-profile" };
      },
      async start_shopee_id_monthly_invoice(payload = {}) {
        const stores = payload.store_scope === "all_indonesia"
          ? ["预览-SP印尼001", "预览-SP印尼002", "预览-SP印尼003"]
          : String(payload.store_names || "").split(/\r?\n/).map(name => name.trim()).filter(Boolean);
        const result = {
          preview: true, run_id: "Shopee印尼税票_2026-10_preview", month: payload.month || "2026-10", status: "complete",
          store_scope: payload.store_scope || "named",
          profile: "preview-profile", manifest_path: "C:\\Preview\\Shopee印尼月度税票\\manifest.json",
          output_dir: previewScopedDirs("shopee_id_monthly_invoice").output_dir,
          store_count: stores.length, success_count: stores.length, no_data_count: 0, failed_count: 0, completed_count: stores.length,
          row_count: stores.length * 3, file_count: stores.length * 7, income_report_count: stores.length, pdf_count: stores.length * 6, master_invoice_count: stores.length * 3, tax_invoice_count: stores.length * 3,
          is_complete: true, can_retry: false, completion_message: `全部 ${stores.length} 个店铺已完成（收入 Excel ${stores.length} 份，PDF ${stores.length * 6} 份）`,
          stores: stores.map((name, index) => ({ store_id: `preview-${index + 1}`, store_name: name, requested_name: name, status: "success", row_count: 3, file_count: 7, income_report_count: 1, master_invoice_count: 3, tax_invoice_count: 3, store_output_dir: "", error: "" })),
        };
        const task = startPreviewTask("shopee_id_monthly_invoice", result);
        task.context = { account_id: payload.account_id || activeAccountIds.ziniao || "", manifest_path: "C:\\Preview\\Shopee印尼月度税票\\manifest.json", profile: "preview-profile", month: payload.month || "2026-10" };
        task.logs = ["[界面演示] 展示 Shopee 印尼月度收入 Excel、Master Invoice 与 Tax Invoice 下载流程，不启动真实浏览器。"];
        task.created_at = new Date().toISOString();
        return task;
      },
      async retry_shopee_id_monthly_invoice() { return startPreviewTask("shopee_id_monthly_invoice", { preview: true, status: "complete", is_complete: true, completion_message: "重试完成" }); },
      async get_shopee_id_monthly_invoice_progress() { return { ok: true, result: null }; },
      async start_temu_activity_export(payload = {}) {
        const stores = String(payload.store_names || "").split(/\r?\n/).map(name => name.trim()).filter(Boolean);
        const result = {
          preview: true, run_id: "TEMU活动报名导出_20261103_101500_preview", status: "complete", business_date: payload.business_date || "2026-11-03",
          sites: payload.sites || ["PH"], output_dir: previewScopedDirs("temu_activity_export").output_dir,
          store_count: stores.length, success_count: stores.length, failed_count: 0, pending_count: 0,
          quote_rows: stores.length * 2898, stock_rows: stores.length * 3350, site_rows: { "菲律宾站": stores.length * 2898 },
          is_complete: true, can_retry: false, completion_message: `${stores.length} 个店铺已导出，共 ${stores.length * 2898} 条报价行`,
          stores: stores.map((name, index) => ({ store_id: `preview-${index}`, store_name: name, status: "success", quote_rows: 2898, stock_rows: 3350,
            topic_count: 49, exported_sites: { "菲律宾站": 2898 }, result_file: "", error: "" })),
        };
        const task = startPreviewTask("temu_activity_export", result);
        task.context = { account_id: payload.account_id || activeAccountIds.ziniao || "", manifest_path: "C:\\Preview\\TEMU活动报名导出\\manifest.json" };
        task.logs = ["[界面演示] 展示逐店导出与范围核对，不打开紫鸟、不访问 TEMU。"];
        task.created_at = new Date().toISOString();
        return task;
      },
      async retry_temu_activity_export() { return startPreviewTask("temu_activity_export", { preview: true, status: "complete", completion_message: "失败店铺已重新导出" }); },
      async get_temu_activity_export_progress() { return { ok: true, result: null }; },
      async inspect_temu_activity_page(payload = {}) {
        return { ok: true, store_name: String(payload.store_names || "示例店铺").split(/\r?\n/)[0], title: "批量报名活动",
          url: "https://agentseller.temu.com/activity/enroll", labels: { "限时秒杀": 1, "官方大促": 1, "专题活动": 1, "选择商品": 1, "全选": 2, "下一页": 1, "导出": 1 },
          activity_types_found: ["限时秒杀", "官方大促", "专题活动"], counters: { total: 734, selected: 0 }, checkable_count: 43,
          body_sample: "[界面演示] 未访问真实页面，仅展示检查结果的呈现方式。" };
      },
      async get_group_sales_options() { return { ok: true, groups: [{ id: "preview-group", name: "菲S-示例小组" }, { id: "preview-tk", name: "tk菲律宾" }, { id: "preview-lazada", name: "lazada马来" }] }; },      async start_group_sales_report(payload) { return startPreviewTask("group_sales", { group_count: (payload.group_ids || []).length, record_count: 16, output_file: "C:\\Preview\\销量.xlsx", output_dir: "C:\\Preview" }); },
      async get_warehouse_export_options() { return { ok: true, categories: [{ id: "1042621", name: "泰国TK" }, { id: "1038954", name: "lazada泰国" }, { id: "1052174", name: "泰S-刘晓禹团队" }], warehouses: [{ id: "330978", name: "泰国新仓TH01" }, { id: "1101002", name: "泰国TH05仓" }, { id: "1102469", name: "泰国TH06仓" }], developers: [{ id: "101", name: "A0101-示例开发" }], salespeople: [{ id: "201", name: "A0201-示例销售" }], output_dir: previewScopedDirs("warehouse_sales_export").output_dir, month_range: { start_month: "2026-06", end_month: "2026-11" } }; },
      async start_warehouse_sales_export(payload) { return startPreviewTask("warehouse_sales_export", { month_count: 6, record_count: 612340, output_file: "C:\\Preview\\商品仓库报表导出\\商品仓库报表_202606_202611.xlsx", output_dir: "C:\\Preview\\商品仓库报表导出", failed_months: [], category_count: (payload.category_ids || []).length, warehouse_count: (payload.warehouse_ids || []).length, developer_count: (payload.developer_ids || []).length, salesperson_count: (payload.salesperson_ids || []).length, months: [] }); },
      async get_stock_label_export_options() { return { ok: true, label_count: 3, labels: [{ id: "1050520", name: "菲律宾4.5/kg" }, { id: "1056185", name: "菲律宾7.5/kg" }, { id: "1042303", name: "菲律宾猫砂2/kg" }], output_dir: previewScopedDirs("mabang_stock_label_sku_export").output_dir }; },
      async start_stock_label_sku_export(payload) { const ids = payload.label_ids || []; const labels = ids.map((id, i) => ({ label_id: id, label_name: `示例分类${i + 1}`, sheet_name: `示例分类${i + 1}`, sku_count: (i + 1) * 120 })); const total = labels.reduce((s, item) => s + item.sku_count, 0); return startPreviewTask("mabang_stock_label_sku_export", { label_count: labels.length, record_count: total, unique_sku_count: total, output_file: "C:\\Preview\\马帮自定义分类SKU导出\\自定义分类SKU导出_示例.xlsx", output_dir: "C:\\Preview\\马帮自定义分类SKU导出", labels, failed_labels: [], is_complete: true, completion_message: "" }); },
      async start_ph_cancel_refund_preview(payload) {
        const task = startPreviewTask("ph_cancel_refund_sync", {
          mode: "preview", preview: true, order_count: 2, shop_count: 1, preview_token: "demo", rows: [
            { order_id: "DEMO-PH-001", shop_name: "菲律宾示例店铺", status: "取消订单", reason: "买家取消" },
            { order_id: "DEMO-PH-002", shop_name: "菲律宾示例店铺", status: "取消订单", reason: "平台取消" },
          ],
        });
        task.context = { account_id: payload.account_id, mode: "preview" };
        return task;
      },
      async start_ph_cancel_refund_sync(payload) {
        if (payload.confirm_sync !== true || payload.preview_token !== "demo") return { ok: false, error: "请先完成预览并确认" };
        const task = startPreviewTask("ph_cancel_refund_sync", {
          mode: "sync", preview: true, order_count: 2, shop_count: 1, accepted_count: 2, remaining_count: 1, review_count: 0,
          rows: [{ order_id: "DEMO-PH-001", shop_name: "菲律宾示例店铺", status: "马帮已受理", reason: "已离开异常列表" },
                 { order_id: "DEMO-PH-002", shop_name: "菲律宾示例店铺", status: "马帮已受理", reason: "仍在异常列表" }],
        });
        task.context = { account_id: payload.account_id, mode: "sync" };
        return task;
      },
      async start_developer_sales_income_summary() { return startPreviewTask("developer_sales_income_summary", { developer_count: 2, salesperson_count: 4, source_row_count: 86, missing_developer_names: [], output_file: "C:\\Preview\\开发与销售收入汇总.xlsx", output_dir: "C:\\Preview" }); },
      async start_mabang_income_expense_report() { return startPreviewTask("mabang_income_expense_report", { target_count: 3, category_count: 0, warehouse_count: 3, csv_file_count: 3, record_count: 1286, output_files: ["C:\\Preview\\印尼雅仓海外仓_收支报表.csv", "C:\\Preview\\菲律宾雅仓海外仓_收支报表.csv", "C:\\Preview\\马来雅仓海外仓_收支报表.csv"], output_dir: "C:\\Preview\\马帮收支报表" }); },
      async start_purchase_log_query() { return startPreviewTask("purchase_log", { sku_count: 2, record_count: 8, output_file: "C:\\Preview\\采购.xlsx", output_dir: "C:\\Preview" }); },
      async get_mabang_order_weight_platforms(payload) {
        return { ok: true, account_id: payload.account_id, platforms: [
          { id: "7", name: "Lazada", shops: { TH: 3, PH: 2, MY: 1, ID: 1, VN: 2 } },
          { id: "17", name: "Shopee", shops: { TH: 1, PH: 3, MY: 2, ID: 2, VN: 1 } },
          { id: "104", name: "TikTokShop", shops: { TH: 2, PH: 1, MY: 1, ID: 2, VN: 2 } },
        ] };
      },
      async start_mabang_order_weight_export(payload) {
        const task = startPreviewTask("mabang_order_weight_export", {
          preview: true, order_count: 0, summary: [], output_file: "",
        });
        task.context = payload;
        task.logs = ["界面演示，请在桌面端导出真实订单。"];
        return task;
      },
      async get_mabang_order_sku_export_info() {
        const fields = [
          ["order_no", "订单编号", true], ["shop", "店铺", true], ["platform", "平台", true],
          ["order_status", "订单状态", true], ["pay_time", "付款时间", true], ["create_time", "创建时间", false],
          ["buyer", "客户姓名", false], ["sku", "SKU", true], ["product_name", "商品中文名称", true],
          ["quantity", "数量", true], ["unit_price", "商品单价", false], ["amount", "商品金额", false],
          ["order_weight", "订单重量(g)", false], ["ship_time", "发货时间", false], ["sales", "店长", false],
          ["mabang_order_id", "马帮订单ID", false],
        ];
        return {
          ok: true,
          fields: fields.map(([key, label, isDefault]) => ({ key, label, default: isDefault })),
          default_fields: fields.filter((item) => item[2]).map((item) => item[0]),
          output_dir: previewScopedDirs("mabang_order_sku_export").output_dir,
          max_batch: 2000,
          max_total: 50000,
        };
      },
      async choose_mabang_order_file() {
        return {
          ok: true,
          path: "C:\\Preview\\订单编号.xlsx",
          name: "订单编号.xlsx",
          sheet_name: "Sheet1",
          column_name: "订单编号",
          order_count: 128,
          raw_row_count: 133,
          duplicate_count: 3,
          invalid_count: 2,
          header_detected: true,
          preview: ["261105GEBJ0W71", "261105GE99KNYV", "261105GE97NM37"],
          preview_truncated: true,
        };
      },
      async start_mabang_order_sku_export() {
        const uniqueSkus = [
          { sku: "hqkmh0197B", product_name: "RD收纳包_小狗(400/箱)", order_count: 2, total_quantity: 2, order_numbers: "261105GE99KNYV / 261105GEHC0AGB" },
          { sku: "hqsI4353D", product_name: "JRH地垫-追梦海星", order_count: 1, total_quantity: 1, order_numbers: "261105GE97NM37" },
          { sku: "hqsI9032G", product_name: "LM圣诞地垫-0813圣诞爆款", order_count: 1, total_quantity: 3, order_numbers: "261105GEBJ0W71" },
        ];
        const task = startPreviewTask("mabang_order_sku_export", {
          input_order_count: 128,
          matched_order_count: 126,
          matched_order_numbers: ["261105GEBJ0W71", "261105GE99KNYV"],
          not_found_count: 2,
          not_found_orders: ["NOT-EXIST-9527", "NOT-EXIST-9528"],
          detail_row_count: 166,
          unique_sku_count: 163,
          unique_skus: uniqueSkus,
          unique_sku_truncated: true,
          preview_rows: uniqueSkus,
          output_file: "C:\\Preview\\马帮订单SKU汇总\\马帮订单SKU汇总_20261105_160000.xlsx",
          output_dir: "C:\\Preview\\马帮订单SKU汇总",
        });
        task.context = { account_id: activeAccountIds.mabang || "", order_count: 128, output_dir: "C:\\Preview\\马帮订单SKU汇总" };
        return task;
      },
      async start_mabang_arrival_query() { return startPreviewTask("mabang_arrival_query", { remark_count: 3, matched_remark_count: 2, matched_batch_count: 2, exported_batch_count: 2, unmatched_remarks: ["未命中示例备注"], output_file: "C:\\Preview\\到货查询\\到货查询_20260825_090000_第一车.xls", output_files: ["C:\\Preview\\到货查询\\到货查询_20260825_090000_第一车.xls", "C:\\Preview\\到货查询\\到货查询_20260825_090000_第二车.xls"], file_count: 2, output_dir: "C:\\Preview\\到货查询", output_root: "C:\\Preview", exports: [{ remark: "第一车", matched_batch_count: 1, output_file: "C:\\Preview\\到货查询\\到货查询_20260825_090000_第一车.xls" }, { remark: "第二车", matched_batch_count: 1, output_file: "C:\\Preview\\到货查询\\到货查询_20260825_090000_第二车.xls" }] }); },
      async get_lz_warehouse_inventory_info(payload = {}) {
        const id = payload.account_id || activeAccountIds.mabang;
        const account = accounts.find((item) => item.vendor === "mabang" && item.id === id);
        return account ? { ok: true, account_id: account.id, account_name: account.name, output_dir: previewScopedDirs("lz_warehouse_inventory").output_dir, warehouses: ["泰国TH04仓", "泰国TH05仓", "泰国TH06仓"] }
          : { ok: false, requires_account: true, vendor: "mabang", error: "请先绑定并选择马帮账号" };
      },
      async get_lz_warehouse_inventory_warehouses(payload = {}) {
        const id = payload.account_id || activeAccountIds.mabang;
        if (!accounts.some((item) => item.vendor === "mabang" && item.id === id)) return { ok: false, requires_account: true, vendor: "mabang", error: "请先绑定并选择马帮账号" };
        return { ok: true, account_id: id, warehouses: ["泰国TH04仓", "泰国TH05仓", "泰国TH06仓", "菲律宾PH01仓"].map((name, index) => ({ id: `preview-${index}`, name })) };
      },
      async start_lz_warehouse_inventory(payload = {}) {
        const columns = ["库存SKU", "仓库", "可用库存量"];
        const exports = (payload.warehouse_names || []).map((name, index) => ({ warehouse_name: name, output_file: `C:/Preview/lz各仓实时库存_${name}.xlsx`, record_count: 1, source_record_count: 1, export_page_count: 1, preview_columns: columns, rows: [{ "库存SKU": `SKU-${index + 1}`, "仓库": name, "可用库存量": (index + 1) * 10 }] }));
        const files = exports.map((item) => item.output_file);
        const task = startPreviewTask("lz_warehouse_inventory", { output_file: files[0] || "", output_files: files, output_dir: "C:/Preview", output_root: "C:/Preview", record_count: exports.length, source_record_count: exports.length, export_page_count: exports.length, warehouse_count: exports.length, selected_warehouse_count: exports.length, warehouse_counts: Object.fromEntries(exports.map((item) => [item.warehouse_name, item.record_count])), preview_columns: columns, rows: exports.flatMap((item) => item.rows), exports, failures: [], is_complete: true, completion_message: "所选仓库均已导出", preview_limit: 100, preview_truncated: false });
        task.context = { account_id: payload.account_id || activeAccountIds.mabang || "", warehouse_names: payload.warehouse_names || [] };
        return task;
      },
      async get_sku_inventory_developers() { return { ok: true, developer_count: 3, developers: [{ id: "101", name: "张三-开发" }, { id: "102", name: "李四-欧美开发" }, { id: "103", name: "王五-开发" }] }; },
      async start_sku_inventory_query(payload = {}) {
        if (payload.query_mode === "missing_warehouses") {
          const selected = new Set(payload.liveness_types || ["1", "2"]);
          const scope = [{ id: "TH01", name: "泰国TH01仓", country: "泰国" }, { id: "PH01", name: "菲律宾PH01仓", country: "菲律宾" }, { id: "MY01", name: "马来西亚MY01仓", country: "马来西亚" }];
          const rows = (payload.developer_ids || ["101"]).flatMap((id) => [
            { developer_name: ({ "101": "张三-开发", "102": "李四-欧美开发", "103": "王五-开发" })[id] || "示例开发员", sku: `DEMO-${id}-001`, product_name: "示例爆款商品", liveness_type: "1", liveness_name: "爆款", missing_warehouse_count: 2, covered_warehouse_count: 1, missing_warehouse_names: "菲律宾PH01仓、马来西亚MY01仓" },
            { developer_name: ({ "101": "张三-开发", "102": "李四-欧美开发", "103": "王五-开发" })[id] || "示例开发员", sku: `DEMO-${id}-002`, product_name: "示例旺款商品", liveness_type: "2", liveness_name: "旺款", missing_warehouse_count: 0, covered_warehouse_count: 3, missing_warehouse_names: "" },
          ]).filter((row) => selected.has(row.liveness_type));
          return startPreviewTask("sku_inventory_query", { query_mode: "missing_warehouses", developer_count: (payload.developer_ids || ["101"]).length, sku_count: rows.length, record_count: rows.length, warehouse_count: scope.length, scope_warehouses: scope, missing_sku_count: rows.filter((row) => row.missing_warehouse_count > 0).length, output_file: "C:/Preview/爆款旺款缺失仓库.xlsx", output_dir: "C:/Preview", preview_limit: 500, preview_truncated: false, rows });
        }
        return startPreviewTask("sku_inventory_query", { developer_count: 2, sku_count: 2, warehouse_count: 3, record_count: 3, output_file: "C:\\Preview\\SKU库存与可售天数.xlsx", output_dir: "C:\\Preview", preview_limit: 500, preview_truncated: false, rows: [{ developer_name: "张三-开发", sku: "SKU-001", product_name: "示例商品一", created_at: "2026-08-01 10:30:00", warehouse_name: "菲律宾PH01仓", warehouse_id: "1080816", available_inventory: 120, forecast_daily_sales: 6, current_sales_days: 20, unshipped_count: 0, transit_inventory: 0 }, { developer_name: "张三-开发", sku: "SKU-001", product_name: "示例商品一", created_at: "2026-08-01 10:30:00", warehouse_name: "泰国新仓TH01", warehouse_id: "330978", available_inventory: 0, forecast_daily_sales: 3, current_sales_days: 0, unshipped_count: 7, transit_inventory: 0 }, { developer_name: "李四-欧美开发", sku: "SKU-002", product_name: "示例商品二", created_at: "2026-08-08", warehouse_name: "马来西亚MY01仓", warehouse_id: "1070924", available_inventory: 0, forecast_daily_sales: "--", current_sales_days: 0, unshipped_count: 0, transit_inventory: 100 }] }); },
      async start_mabang_developer_permission_preview(payload) {
        const names = Array.isArray(payload.employee_names) ? [...payload.employee_names] : [];
        const rows = names.map((name, index) => {
          const status = ["ready", "unchanged", "not_found", "ambiguous"][index % 4];
          const matched = status === "ready" || status === "unchanged";
          return {
            input_name: name, employee_id: matched ? String(1117519 + index) : "", employee_name: matched ? name : "",
            mobile: matched ? `1380000${String(index).padStart(4, "0")}` : "", department: matched ? "演示运营部" : "",
            status, can_apply: status === "ready", has_developer: status === "unchanged",
            current_station_names: matched ? (status === "unchanged" ? ["销售员", "开发员"] : ["销售员"]) : [],
            product_view_mode: matched ? (status === "unchanged" ? "1" : "2") : "",
            message: `[演示数据] ${{ ready: "将添加开发员并设置按商品父目录查看", unchanged: "已有开发员岗位，且已按商品父目录查看", not_found: "未找到姓名完全匹配的员工", ambiguous: "存在同名员工，请核实后再处理" }[status]}`,
          };
        });
        const token = `preview-developer-${++developerPermissionSequence}`;
        developerPermissionSnapshot = { account_id: payload.account_id, employee_names: names, token, rows };
        const task = startPreviewTask("mabang_developer_permission_preview", {
          mode: "preview", preview_token: token, employee_count: rows.length,
          ready_count: rows.filter((row) => row.can_apply).length,
          skipped_count: rows.filter((row) => row.status === "unchanged").length,
          attention_count: rows.filter((row) => ["not_found", "ambiguous"].includes(row.status)).length, rows,
        });
        task.context = { account_id: payload.account_id, employee_names: names, mode: "preview" };
        task.created_at = new Date().toISOString();
        task.logs = ["[演示数据] 使用本地界面预览机制，未连接马帮。", ...rows.map((row) => `${row.input_name}：${row.message}`)];
        return task;
      },
      async start_mabang_developer_permission_batch(payload) {
        const snapshot = developerPermissionSnapshot;
        if (!snapshot || payload.preview_token !== snapshot.token || payload.account_id !== snapshot.account_id || JSON.stringify(payload.employee_names) !== JSON.stringify(snapshot.employee_names)) {
          return { ok: false, error: "演示预览已失效，请重新预览检查" };
        }
        developerPermissionSnapshot = null;
        const rows = snapshot.rows.filter((row) => row.can_apply).map((row) => ({
          ...row, status: "success", can_apply: false, has_developer: true,
          current_station_names: [...new Set([...row.current_station_names, "开发员"])], product_view_mode: "1",
          message: "[演示数据] 已模拟添加开发员并保存按商品父目录查看；原岗位、目录、仓库和其他权限保留",
        }));
        const task = startPreviewTask("mabang_developer_permission_batch", {
          mode: "batch", employee_count: rows.length, success_count: rows.filter((row) => row.status === "success").length,
          skipped_count: rows.filter((row) => row.status === "skipped").length, failed_count: 0, rows,
        });
        task.context = { account_id: payload.account_id, employee_names: [...snapshot.employee_names], mode: "batch" };
        task.created_at = new Date().toISOString();
        task.logs = ["[演示数据] 仅模拟批量保存，未修改马帮员工。", ...rows.map((row) => `${row.input_name}：${row.message}`)];
        return task;
      },
      async get_mabang_warehouse_options() { return { ok: true, warehouse_count: 8, warehouses: [{ id: "169813", name: "荆州海外仓中转仓" }, { id: "239944", name: "武汉仓" }, { id: "314510", name: "广州海外仓中转仓" }, { id: "330978", name: "泰国新仓TH01" }, { id: "390451", name: "菲律宾PH02中转仓" }, { id: "410001", name: "马来西亚MY01仓" }, { id: "410002", name: "越南河内仓-kerry" }, { id: "410003", name: "测试仓库" }] }; },
      async start_mabang_warehouse_permission_preview(payload) {
        const names = Array.isArray(payload.employee_names) ? payload.employee_names : [];
        const selected = Array.isArray(payload.warehouse_ids) ? payload.warehouse_ids : [];
        const permissionTypes = Array.isArray(payload.permission_types) ? payload.permission_types : ["product", "order", "warehouse"];
        const missingNames = selected.map((id) => `仓库 ${id}`);
        const rows = names.map((name, index) => index === 1 ? {
          input_name: name, employee_id: "", employee_name: "", mobile: "", department: "",
          status: "not_found", message: "未找到姓名完全匹配的员工", can_apply: false,
          missing_product_warehouse_ids: [], missing_product_warehouse_names: [],
          missing_order_warehouse_ids: [], missing_order_warehouse_names: [],
          missing_view_warehouse_ids: [], missing_view_warehouse_names: [], target_warehouse_count: selected.length,
        } : {
          input_name: name, employee_id: String(1117519 + index), employee_name: name,
          mobile: `1380000000${index}`, department: "运营部", status: "ready",
          message: permissionTypes.map((type) => `${{ product: "查看商品", order: "查看订单", warehouse: "查看仓库" }[type]}缺 ${selected.length} 个`).join("；"), can_apply: true,
          missing_product_warehouse_ids: permissionTypes.includes("product") ? selected : [], missing_product_warehouse_names: permissionTypes.includes("product") ? missingNames : [],
          missing_order_warehouse_ids: permissionTypes.includes("order") ? selected : [], missing_order_warehouse_names: permissionTypes.includes("order") ? missingNames : [],
          missing_view_warehouse_ids: permissionTypes.includes("warehouse") ? selected : [], missing_view_warehouse_names: permissionTypes.includes("warehouse") ? missingNames : [],
          target_warehouse_count: selected.length,
        });
        return startPreviewTask("mabang_warehouse_permission_preview", { mode: "preview", preview_token: "preview-token", employee_count: rows.length, ready_count: rows.filter((row) => row.can_apply).length, skipped_count: 0, attention_count: rows.filter((row) => !row.can_apply).length, permission_types: permissionTypes, rows });
      },
      async start_mabang_warehouse_permission_batch(payload) { const names = Array.isArray(payload.employee_names) ? payload.employee_names : []; const added = Array.isArray(payload.warehouse_ids) ? payload.warehouse_ids.length : 0; const permissionTypes = Array.isArray(payload.permission_types) ? payload.permission_types : ["product", "order", "warehouse"]; const labels = { product: "查看商品", order: "查看订单", warehouse: "查看仓库" }; const rows = names.slice(0, Math.max(1, names.length - 1)).map((name, index) => ({ input_name: name, employee_id: String(1117519 + index), employee_name: name, mobile: `1380000000${index}`, department: "运营部", status: "success", added_count: added, product_added_count: permissionTypes.includes("product") ? added : 0, order_added_count: permissionTypes.includes("order") ? added : 0, warehouse_added_count: permissionTypes.includes("warehouse") ? added : 0, message: permissionTypes.map((type) => `${labels[type]}补齐 ${added} 个`).join("；") })); return startPreviewTask("mabang_warehouse_permission_batch", { mode: "batch", employee_count: rows.length, success_count: rows.length, skipped_count: 0, failed_count: 0, permission_types: permissionTypes, rows }); },
      async list_shopee_ads_stores(payload) {
        const site = { id: "印尼", th: "泰国", ph: "菲律宾", vn: "越南", my: "马来" }[payload.site_code];
        return {
          ok: true,
          stores: ["仓发", "本土"].map((type, index) => ({
            store_id: String(index + 1),
            store_name: `示例${type}${site}00${index + 1}`,
            platform_name: "Shopee",
          })),
        };
      },
      async start_shopee_ads_recharge(payload) {
        const count = payload?.selected_stores?.length ?? 2;
        return startPreviewTask("shopee_ads", { matched_store_count: count, processed_store_count: count, output_dir: "C:\\Preview" });
      },
      async stop_shopee_ads_recharge(taskId = "") {
        const current = tasks.shopee_ads;
        if (!current || (taskId && current.id !== taskId) || (current.status !== "running" && current.status !== "pending")) {
          return { ok: false, error: "当前没有运行中的广告充值任务" };
        }
        current.stop_requested = true;
        current.status = "stopped";
        current.result = { ...(current.result || {}), stopped: true, message: "已手动停止运行" };
        current.logs = [...(current.logs || []), "已收到停止运行请求，任务已停止"];
        return current;
      },
      async get_lazada_ads_monthly_info() {
        return {
          ok: true,
          default_month: "2026-10",
          default_output_dir: "C:\\Users\\Preview\\Desktop\\log",
          countries: [
            { code: "AUTO", name: "自动识别" },
            { code: "PH", name: "菲律宾 (PHP)" },
            { code: "MY", name: "马来西亚 (MYR)" },
            { code: "TH", name: "泰国 (THB)" },
            { code: "ID", name: "印尼 (IDR)" },
            { code: "VN", name: "越南 (VND)" },
            { code: "SG", name: "新加坡 (SGD)" },
          ],
          runtime: "ziniaowebdriver", client_installed: true,
        };
      },
      async preview_lazada_ads_monthly(payload) {
        const inputStores = Array.isArray(payload.store_names) ? payload.store_names : String(payload.store_names || "").split(/\r?\n/);
        const stores = Array.from(new Set(inputStores.map((name) => name.trim()).filter(Boolean)));
        return {
          ok: true,
          matched_count: stores.length,
          matched: stores.map((s, idx) => ({ requested_name: s, store_id: `mock_${idx + 1}`, store_name: s, platform: "lazada", country: "TH" })),
          issues: [],
          profile: "preview-profile",
        };
      },
      async start_lazada_ads_monthly(payload) {
        return startPreviewTask("lazada_ads_monthly", { is_preview: true, success: true, message: "演示模式任务" });
      },
      async retry_lazada_ads_monthly(payload) {
        return startPreviewTask("lazada_ads_monthly", { is_preview: true, success: true, message: "演示模式重试" });
      },
      async get_lazada_monthly_report_info() { return { ok: true, countries: [{ code: "TH", name: "泰国" }, { code: "MY", name: "马来西亚" }, { code: "PH", name: "菲律宾" }], default_month: "2026-07", client_path: "C:\\Program Files\\Ziniao\\ziniao.exe", webdriver_path: "C:\\ziniaodriver" }; },
      async start_lazada_monthly_report(payload) {
        const countryNames = { TH: "泰国", MY: "马来西亚", PH: "菲律宾" };
        const stores = Array.from(new Set(String(payload.store_names || "").split(/\r?\n/).map((name) => name.trim()).filter(Boolean)));
        const outputRoot = payload.output_dir || "C:\\Preview";
        const outputDir = `${outputRoot}\\Lazada月度账单\\${payload.month || "2026-07"}`;
        return startPreviewTask("lazada_monthly_report", {
          country: payload.country,
          month: payload.month,
          input_store_count: stores.length,
          matched_store_count: stores.length,
          processed_store_count: stores.length,
          success_store_count: stores.length,
          failed_store_count: 0,
          partial_store_count: 0,
          output_dir: outputDir,
          stores: stores.map((storeName) => ({
            country: payload.country,
            country_name: countryNames[payload.country] || payload.country,
            store_name: storeName,
            month: payload.month,
            status: "success",
            output_file: `${outputDir}\\${storeName}.xlsx`,
            message: "月度账单已下载并按店铺命名",
          })),
        });
      },
      async get_lazada_ads_data_info() {
        const now = new Date();
        const yesterday = new Date(now.getTime() - 86400000);
        const pad = (value) => String(value).padStart(2, "0");
        let preferences = {};
        try { preferences = JSON.parse(window.localStorage.getItem("hqyl.preview.lazadaAdsPreferences") || "{}") || {}; } catch (_error) { /* Preview defaults remain available. */ }
        return {
          ok: true,
          default_sheet_name: `${String(yesterday.getFullYear()).slice(-2)}年${yesterday.getMonth() + 1}月`,
          default_target_date: `${yesterday.getFullYear()}-${pad(yesterday.getMonth() + 1)}-${pad(yesterday.getDate())}`,
          saved_preferences: { client_path: preferences.client_path || "", workbook_id: preferences.workbook_id || "" },
          workbook_id: preferences.workbook_id || "preview-lazada-workbook", operator_names: ["王小妹"], dingtalk_configured: true,
          client_path: preferences.client_path || "C:\\Program Files\\Ziniao\\ziniao.exe", webdriver_path: "C:\\ziniaodriver", ...previewScopedDirs("lazada_ads_data", "TH"),
        };
      },
      async save_lazada_ads_preferences(payload) {
        try {
          const stored = JSON.parse(window.localStorage.getItem("hqyl.preview.lazadaAdsPreferences") || "{}") || {};
          const preferences = Object.fromEntries(["client_path", "workbook_id"].filter((key) => typeof stored[key] === "string").map((key) => [key, stored[key]]));
          for (const key of ["client_path", "workbook_id"]) {
            if (!Object.prototype.hasOwnProperty.call(payload, key)) continue;
            let value = String(payload[key] || "").trim();
            if (key === "client_path") value = value.replace(/^"+|"+$/g, "");
            if (key === "workbook_id" && value) {
              if (/^https?:\/\//i.test(value)) {
                const url = new URL(value);
                const query = new Map(Array.from(url.searchParams, ([name, item]) => [name.toLowerCase(), item]));
                const path = url.pathname.match(/\/(?:spreadsheetv2|i\/nodes)\/([^/?#]+)/i);
                value = query.get("dockey") || (path && path[1]) || query.get("dentrykey") || "";
              }
              if (!/^[A-Za-z0-9_-]+$/.test(value)) return { ok: false, error: "钉钉工作簿 ID 格式无效" };
            }
            if (value) preferences[key] = value;
            else delete preferences[key];
          }
          window.localStorage.setItem("hqyl.preview.lazadaAdsPreferences", JSON.stringify(preferences));
          return { ok: true };
        } catch (error) {
          return { ok: false, error: error.message || "演示配置保存失败" };
        }
      },
      async start_lazada_ads_data(payload) {
        const now = new Date();
        const pad = (value) => String(value).padStart(2, "0");
        const sheetName = String(payload.sheet_name || "").trim() || `${String(now.getFullYear()).slice(-2)}年${now.getMonth() + 1}月`;
        const targetDate = String(payload.target_date || "").trim() || `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
        const inputStores = Array.isArray(payload.store_names) ? payload.store_names : String(payload.store_names || "").split(/\r?\n/);
        const stores = Array.from(new Set(inputStores.map((name) => name.trim()).filter(Boolean)));
        const task = startPreviewTask("lazada_ads_data", {
          is_preview: true, success: true, message: "演示数据：未连接 Lazada，未写入钉钉，未生成本地结果。",
          sheet_name: sheetName, target_date: targetDate,
          input_store_count: stores.length, matched_store_count: stores.length, success_store_count: stores.length,
          skipped_store_count: 0, failed_store_count: 0, output_dir: "", output_file: "",
          stores: stores.map((storeName, index) => ({
            store_name: storeName, target_date: targetDate, status: "success",
            advertising: (100 + index * 25.5).toFixed(2), performance: (1200 + index * 380.5).toFixed(2),
            message: `演示结果；目标 Sheet：${sheetName}，未实际写入`, written_cells: [],
          })),
        });
        task.logs = ["演示模式：未登录 Lazada，未读取真实广告数据，未写入钉钉。", `已展示 ${stores.length} 个店铺的演示结果。`];
        return task;
      },
      async get_lazada_bill_detail_info() {
        const now = new Date();
        const pad = (value) => String(value).padStart(2, "0");
        let preferences = {};
        try { preferences = JSON.parse(window.localStorage.getItem("hqyl.preview.lazadaBillPreferences") || "{}") || {}; } catch (_error) { /* Preview defaults remain available. */ }
        const previousMonthEnd = new Date(now.getFullYear(), now.getMonth(), 0);
        const previousMonthStart = new Date(previousMonthEnd.getFullYear(), previousMonthEnd.getMonth(), 1);
        const iso = (value) => `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
        return {
          ok: true,
          countries: [
            { code: "TH", name: "泰国", currency: "(?:฿|THB)", default_workbook_id: "14lgGw3P8vvv7b2gCgg3PkQr85daZ90D", default_dws_node: "" },
            { code: "PH", name: "菲律宾", currency: "(?:₱|PHP)", default_workbook_id: "np9zOoBVBYnBP2eXsnOjR5qaW1DK0g6l", default_dws_node: "" },
            { code: "MY", name: "马来西亚", currency: "(?:RM|MYR)", default_workbook_id: "np9zOoBVBYnBP2eXsnOjR5qaW1DK0g6l", default_dws_node: "" },
            { code: "ID", name: "印尼", currency: "(?:Rp|IDR)", default_workbook_id: "np9zOoBVBYnBP2eXsnOjR5qaW1DK0g6l", default_dws_node: "" },
            { code: "VN", name: "越南", currency: "(?:₫|VND)", default_workbook_id: "pLdn55X2E5o4yno8", default_dws_node: "np9zOoBVBYnBP2eXsnOjR5qaW1DK0g6l" },
          ].map((item) => ({ ...item, ...previewScopedDirs("lazada_bill_detail", item.code) })),
          default_sheet_name: `${String(now.getFullYear()).slice(-2)}年${now.getMonth() + 1}月`,
          date_range: { start_date: iso(previousMonthStart), end_date: iso(previousMonthEnd) },
          workbook_id: preferences.workbook_id || "np9zOoBVBYnBP2eXsnOjR5qaW1DK0g6l",
          dws_node: "", image_column: "F",
          ...previewScopedDirs("lazada_bill_detail", "TH"),
          // 预览模式：加 ?dws=0 可以演示「未安装 dws」的告警状态。
          ...(() => {
            const previewDws = new URLSearchParams(location.search).get("dws") !== "0";
            return {
              dws_available: previewDws,
              dws_path: previewDws ? "C:\\Users\\Demo\\.local\\bin\\dws.exe" : "",
              dws_hint: previewDws ? "" : "本机未安装 dws（PATH 中没有 dws 命令）：本次不会写入钉钉 F 列图片，截图仍会保存到「截图保存位置」。请把它所在目录加入系统 PATH 后重开应用。",
            };
          })(),
          operator_names: ["王小妹"], default_dingtalk_operator_name: "王小妹", dingtalk_configured: true,
          client_path: preferences.client_path || "C:\\Program Files\\Ziniao\\ziniao.exe", webdriver_path: "C:\\ziniaodriver",
        };
      },
      async list_lazada_bill_sheets(payload) {
        if (!payload || !payload.country) return { ok: false, error: "请选择国家" };
        const now = new Date();
        const countryNames = { TH: "泰国", PH: "菲律宾", MY: "马来", ID: "印尼", VN: "越南" };
        const currentMonthSheet = `${String(now.getFullYear()).slice(-2)}年${now.getMonth() + 1}月`;
        const sheetNames = [...Object.values(countryNames), currentMonthSheet];
        return {
          ok: true, workbook_id: payload.workbook_id || "preview-workbook",
          country: payload.country, country_name: countryNames[payload.country] || payload.country,
          default_sheet_name: currentMonthSheet, preferred_sheet_name: countryNames[payload.country] || "",
          sheet_names: sheetNames, sheets: sheetNames.map((name, index) => ({ name, id: `preview-sheet-${index + 1}` })),
        };
      },
      async save_lazada_bill_preferences(payload) {
        try {
          const stored = JSON.parse(window.localStorage.getItem("hqyl.preview.lazadaBillPreferences") || "{}") || {};
          const preferences = { client_path: stored.client_path || "", screenshot_root: stored.screenshot_root || "", workbook_id: stored.workbook_id || "", dws_node: stored.dws_node || "" };
          for (const key of ["client_path", "screenshot_root", "workbook_id", "dws_node"]) {
            if (Object.prototype.hasOwnProperty.call(payload, key)) preferences[key] = String(payload[key] || "").trim();
          }
          window.localStorage.setItem("hqyl.preview.lazadaBillPreferences", JSON.stringify(preferences));
          return { ok: true };
        } catch (error) {
          return { ok: false, error: error.message || "演示配置保存失败" };
        }
      },
      async start_lazada_bill_detail(payload) {
        const now = new Date();
        const sheetName = String(payload.sheet_name || "").trim() || `${String(now.getFullYear()).slice(-2)}年${now.getMonth() + 1}月`;
        const inputStores = Array.isArray(payload.store_names) ? payload.store_names : String(payload.store_names || "").split(/\r?\n/);
        const stores = Array.from(new Set(inputStores.map((name) => name.trim()).filter(Boolean)));
        const task = startPreviewTask("lazada_bill_detail", {
          is_preview: true, success: true, message: "演示数据：未连接 Lazada，未写入钉钉，未生成本地截图。",
          country: payload.country, country_name: { TH: "泰国", PH: "菲律宾", MY: "马来西亚", ID: "印尼", VN: "越南" }[payload.country] || payload.country,
          sheet_name: sheetName, start_date: payload.start_date, end_date: payload.end_date,
          workbook_id: payload.workbook_id || "np9zOoBVBYnBP2eXsnOjR5qaW1DK0g6l",
          screenshot_root: payload.screenshot_root || previewScopedDirs("lazada_bill_detail", payload.country).screenshot_root,
          screenshot_dir: `${payload.screenshot_root || previewScopedDirs("lazada_bill_detail", payload.country).screenshot_root}\\${payload.start_date}到${payload.end_date}`,
          image_sync_note: "演示模式：未上传钉钉 F 列图片，截图仅本地保存",
          input_store_count: stores.length, matched_store_count: stores.length, success_store_count: stores.length,
          skipped_store_count: 0, failed_store_count: 0, image_uploaded_count: 0, image_failed_count: 0, image_local_only_count: stores.length,
          output_dir: payload.output_root || "C:\\Preview", output_file: "",
          stores: stores.map((storeName, index) => ({
            store_name: storeName, country: payload.country, country_name: { TH: "泰国", PH: "菲律宾", MY: "马来西亚", ID: "印尼", VN: "越南" }[payload.country] || payload.country, sheet_name: sheetName,
            start_date: payload.start_date, end_date: payload.end_date, row: index + 2, status: "success",
            total_amount: (5000 + index * 1250.5).toFixed(2), revenue: (6800 + index * 980.5).toFixed(2), deductions: (120 + index * 40).toFixed(2),
            message: `演示结果；目标 Sheet：${sheetName}，未实际写入`, written_range: "", screenshot: "",
            image_status: "local_only", image_cell: `F${index + 2}`,
          })),
        });
        task.logs = ["演示模式：未登录 Lazada，未读取真实账单，未写入钉钉。", `已展示 ${stores.length} 个店铺的演示结果。`];
        return task;
      },
      async start_bigseller_sync() { return startPreviewTask("bigseller_sync", { processed_count: 300, success_count: 300, failed_count: 0, round_count: 1, output_file: "C:\\Preview\\BigSeller同步.xlsx", output_dir: "C:\\Preview" }); },
      async start_bigseller_item_id_query(payload) {
        const skus = Array.from(new Set(String(payload.sku_text || "").split(/[\r\n,，;；\t]+/).map((sku) => sku.trim()).filter(Boolean)));
        const rows = skus.map((sku, index) => ({ sku, item_id: index % 3 === 1 ? "" : `DEMO-ITEM-${String(index + 1).padStart(4, "0")}`, status: index % 3 === 1 ? "not_found" : "matched", message: "演示数据；未连接 BigSeller" }));
        const matched = rows.filter((row) => row.item_id).length;
        const task = startPreviewTask("bigseller_item_id_query", { is_preview: true, sku_count: rows.length, matched_count: matched, not_found_count: rows.length - matched, failed_count: 0, rows: rows.slice(0, 500), preview_limited: rows.length > 500, output_file: "", output_dir: "" });
        task.logs = ["演示模式：未登录 BigSeller，未进行真实查询，未生成 Excel。", `已展示 ${rows.length} 个 SKU 的演示结果。`];
        return task;
      },
      async choose_bigseller_benchmark_file() { return { ok: true, path: "C:\\Preview\\滞销SKU示例.xlsx", sheets: ["Sheet1", "滞销SKU"], sheet_name: "Sheet1" }; },
      async choose_bigseller_claim_file() { return { ok: true, path: "C:\\Preview\\新品认领示例.xlsx", sheets: ["新sku上架"], sheet_name: "新sku上架", warnings: [] }; },
      async inspect_bigseller_claim_file(sourceFile) { return sourceFile ? { ok: true, path: sourceFile, sheets: ["新sku上架"], sheet_name: "新sku上架", warnings: [] } : { ok: false, error: "请选择来源 Excel" }; },
      async choose_bigseller_claim_checkpoint() { return { ok: false, error: "演示模式不读取进度文件，请在桌面平台中恢复查询" }; },
      async start_bigseller_claim_query(payload) {
        if (payload.resume_checkpoint) return { ok: false, error: "演示模式不支持恢复查询" };
        const rows = [
          { sku: "DEMO-SKU-001", shop_name: "演示店铺 A", item_id: "DEMO-ITEM-001", created_time: "2026-01-03 09:00:00", listed_time: "2026-01-05 10:00:00", status: "matched", message: "演示数据：两个时间均来自创建最早的同一商品" },
          { sku: "DEMO-SKU-002", shop_name: "演示店铺 B", item_id: "DEMO-ITEM-002", created_time: "2026-02-06 11:00:00", listed_time: "", status: "matched", message: "演示数据：平台创建时间缺失，上架时间留空" },
          { sku: "DEMO-SKU-003", shop_name: "", item_id: "", created_time: "", listed_time: "", status: "not_found", message: "演示数据：所选站点在售商品未匹配主 SKU" },
          { sku: "DEMO-SKU-004", shop_name: "", item_id: "", created_time: "", listed_time: "", status: "failed", message: "演示数据：查询失败，可以在实际任务中续查" },
        ];
        const task = startPreviewTask("bigseller_claim_query", {
          is_preview: true, is_complete: false, completion_message: "演示结果包含 1 个失败项，未连接 BigSeller",
          source_file: payload.source_file, sheet_name: payload.sheet_name, site: payload.site || "all", listing_scope: "live",
          total_rows: 5, sku_count: 4, matched_count: 2, not_found_count: 1, failed_count: 1, confirmed_count: 3,
          rows, preview_limited: false, output_file: "", output_dir: "", checkpoint_file: "",
        });
        task.status = "failed";
        task.error = task.result.completion_message;
        task.context = { ...payload, sku_count: 4 };
        task.logs = ["演示模式未读取实际 Excel、未登录 BigSeller，也未生成文件。", "[BS认领进度 3/4] 演示结果已展示"];
        return task;
      },
      async choose_erp_sku_file() { return { ok: true, path: "C:\\Preview\\动销总表.xlsx", sheets: ["动销总表"], sheet_name: "动销总表", warnings: [] }; },
      async inspect_erp_sku_file(sourceFile) { return sourceFile ? { ok: true, path: sourceFile, sheets: ["动销总表"], sheet_name: "动销总表", warnings: [] } : { ok: false, error: "请选择来源 Excel" }; },
      async choose_erp_sku_checkpoint() { return { ok: false, error: "演示模式不读取进度文件，请在桌面平台中恢复查询" }; },
      async start_erp_sku_earliest_store(payload) {
        if (payload.resume_checkpoint) return { ok: false, error: "演示模式不支持恢复查询" };
        const metric = ["create_time", "views", "sales", "online_link_count"].includes(String(payload?.metric || "").trim())
          ? String(payload.metric).trim()
          : "create_time";
        const matchMode = ["exact_with_parent", "contains", "exact_model_only"].includes(String(payload?.match_mode || "").trim())
          ? String(payload.match_mode).trim()
          : "exact_with_parent";
        const blank = { candidate_shop_id: "", candidate_shop_name: "", region: "", item_id: "", create_time: "", item_views: null, item_sale: null, extra_clean_time: "", item_status: "", matched_shop_count: 0, normal_link_count: 0, sold_out_link_count: 0, online_link_count: 0 };
        const rows = metric === "online_link_count"
          ? [
              { ...blank, sku: "DEMO-SKU-001", status: "matched", region: "MY,PH", matched_shop_count: 4, normal_link_count: 3, sold_out_link_count: 1, online_link_count: 4, message: "演示数据：正常 3 条、已售完 1 条，合计 4 条在线链接（覆盖 4 家店铺，站点：MY,PH）" },
              { ...blank, sku: "DEMO-SKU-002", status: "not_found", message: "演示数据：授权与筛选范围内无正常或已售完的在线链接（0 条）" },
              { ...blank, sku: "DEMO-SKU-003", status: "failed", message: "演示数据：查询失败，可补查" },
            ]
          : [
              { ...blank, sku: "DEMO-SKU-001", status: "matched", candidate_shop_id: "100000001", candidate_shop_name: "演示店铺 A", region: "PH", item_id: "100000000001", create_time: "2026-01-03 09:00:00", item_views: 1405, item_sale: 7684, extra_clean_time: "2026-01-03 09:05:00", item_status: "正常", message: "演示数据" },
              { ...blank, sku: "DEMO-SKU-002", status: "not_found", message: "演示数据：ERP 留存范围内未找到" },
              { ...blank, sku: "DEMO-SKU-003", status: "incomplete", message: "演示数据：数据待核验，未回填 TOP1 店铺" },
              { ...blank, sku: "DEMO-SKU-004", status: "failed", message: "演示数据：查询失败，可补查" },
            ];
        const isOnline = metric === "online_link_count";
        const task = startPreviewTask("erp_sku_earliest_store", {
          is_preview: true, is_complete: false, completion_message: isOnline ? "演示结果包含失败项，未连接 ERP" : "演示结果包含待核验与失败项，未连接 ERP",
          metric, match_mode: matchMode, source_file: payload.source_file || "", sheet_name: payload.sheet_name || "", total_rows: rows.length, sku_count: rows.length,
          matched_count: 1, not_found_count: 1, incomplete_count: isOnline ? 0 : 1, failed_count: 1, not_run_count: 0, confirmed_count: isOnline ? 2 : 3,
          rows, preview_limited: false, output_file: "", output_dir: "", checkpoint_file: "",
        });
        task.status = "failed";
        task.error = task.result.completion_message;
        task.context = { ...payload, metric, match_mode: matchMode, sku_count: 4 };
        task.logs = ["演示模式未连接 ERP，也未生成文件。", "[ERP进度 3/4] 演示结果已展示"];
        return task;
      },
      async list_erp_shop_groups() {
        return {
          ok: true,
          groups: [
            { group_id: 338, group_name: "余瑶怡组", shop_count: 60, regions: ["PH"] },
            { group_id: 101, group_name: "演示店铺组", shop_count: 12, regions: ["PH", "MY"] },
          ],
        };
      },
      async choose_erp_promo_sku_file() { return { ok: true, path: "C:\\Preview\\SKU列表.xlsx", sheets: ["Sheet1"], sheet_name: "Sheet1", sku_count: 3, warnings: ["未检测到标准 SKU 表头，已按第 1 列（无表头）读取全部 SKU"] }; },
      async inspect_erp_promo_sku_file(sourceFile) { return sourceFile ? { ok: true, path: sourceFile, sheets: ["Sheet1"], sheet_name: "Sheet1", sku_count: 3, warnings: [] } : { ok: false, error: "请选择来源 Excel" }; },
      async start_erp_sku_promo_price(payload) {
        const rows = [
          { sku: "hqfw0124B", promo_price: 37.0, currency: "PHP", mode_count: 4, total_count: 4, is_tied: false, tied_detail: "", top5_dist: "37.00(4条)", has_fuzzy_extra: false, status: "matched", message: "演示数据" },
          { sku: "hqfw0215A", promo_price: 59.0, currency: "PHP", mode_count: 1, total_count: 2, is_tied: true, tied_detail: "59.00(1条)、89.00(1条)", top5_dist: "59.00(1条)，89.00(1条)", has_fuzzy_extra: false, status: "matched", message: "演示数据：并列取最低价" },
          { sku: "DEMO-NOT-FOUND", promo_price: null, currency: "", mode_count: 0, total_count: 0, is_tied: false, tied_detail: "", top5_dist: "", has_fuzzy_extra: false, status: "not_found", message: "演示数据：未命中变体" },
        ];
        const task = startPreviewTask("erp_sku_promo_price", {
          is_preview: true, is_complete: true, completion_message: "演示模式已完成，未连接 ERP",
          group_id: Number(payload?.group_id || 338), group_name: "余瑶怡组", shop_count: 60, regions: ["PH"],
          source_file: payload?.source_file || "", sheet_name: payload?.sheet_name || "", total_rows: 3, sku_count: 3,
          confirmed_count: 3, matched_count: 2, not_found_count: 1, no_price_count: 0, failed_count: 0, not_run_count: 0,
          tied_count: 1, detail_count: 6, rows, preview_limited: false, output_file: "", output_dir: "", run_dir: "",
        });
        task.context = { ...payload, sku_count: 3 };
        task.logs = ["演示模式未连接 ERP，也未生成文件。", "[ERP促销价进度 3/3] 演示结果已展示"];
        return task;
      },
      async start_bigseller_link_query(payload) {
        const siteNames = { PH: "菲律宾", ID: "印尼", MY: "马来西亚", VN: "越南", TH: "泰国", SG: "新加坡", TW: "台湾", BR: "巴西", MX: "墨西哥", CO: "哥伦比亚", CL: "智利" };
        const site = payload.site || "PH";
        if (!siteNames[site]) return { ok: false, error: "请选择有效的 Shopee 国家/地区" };
        const skus = Array.from(new Set(String(payload.sku_text || "").split(/[\r\n,，;；\t]+/).map((sku) => sku.trim()).filter(Boolean)));
        if (!skus.length || skus.length > 50000) return { ok: false, error: "请输入 1 至 50000 个不同 SKU" };
        const rows = skus.map((sku, index) => ({
          sku, shop_name: index % 3 === 2 ? "" : "示例店铺（演示）", product_url: "",
          listed_time: index % 3 === 2 ? "" : "2025-01-02 09:30:00", item_id: index % 3 === 2 ? "" : String(100001 + index),
          listing_scope: index % 3 === 2 ? "" : index % 3 === 1 ? "unlisted" : "live",
          status: index % 3 === 2 ? "not_found" : "matched", message: "演示数据，未查询 BigSeller",
        }));
        const matched = rows.filter((row) => row.status === "matched").length;
        const task = startPreviewTask("bigseller_link_query", {
          site, site_name: siteNames[site],
          is_preview: true, is_complete: true, completion_message: "界面演示已完成，未执行真实查询",
          sku_count: rows.length, confirmed_count: rows.length, matched_count: matched,
          live_matched_count: rows.filter((row) => row.listing_scope === "live").length,
          unlisted_matched_count: rows.filter((row) => row.listing_scope === "unlisted").length,
          not_found_count: rows.length - matched, failed_count: 0, failed_skus: [],
          rows: rows.slice(0, 500), preview_limited: rows.length > 500, output_file: "", output_dir: "",
        });
        task.context = { sku_count: skus.length, site };
        task.logs = ["演示模式未登录 BigSeller、未发送真实请求，也未生成 Excel。"];
        return task;
      },
      async choose_bigseller_benchmark_checkpoint() { return { ok: false, error: "演示模式不读取真实进度文件；请在桌面平台中恢复查询" }; },
      async inspect_bigseller_benchmark_file(sourceFile) { return sourceFile ? { ok: true, sheets: ["Sheet1", "滞销SKU"], sheet_name: "Sheet1" } : { ok: false, error: "请选择来源 Excel" }; },
      async start_bigseller_sku_benchmark(payload) {
        if (payload.resume_checkpoint) return { ok: false, error: "演示模式不支持恢复查询；请在桌面平台中使用真实进度文件" };
        const metric = payload.metric === "sales" ? "sales" : "views";
        const rows = [
          { sku: "DEMO-SKU-001", shop_name: "演示店铺 A", metric_value: metric === "sales" ? 128 : 12600, shop_count: 3, item_id: "DEMO-ITEM-001", status: "matched", message: "演示数据：每店取最高单商品指标后比较" },
          { sku: "DEMO-SKU-002", shop_name: "演示店铺 B", metric_value: 0, shop_count: 1, item_id: "DEMO-ITEM-002", status: "matched", message: "演示数据：指标为 0，仍属于已匹配商品" },
          { sku: "DEMO-SKU-003", shop_name: "", metric_value: null, shop_count: 0, item_id: "", status: "not_found", message: "演示数据：在售商品中没有匹配 SKU" },
          { sku: "DEMO-SKU-004", shop_name: "", metric_value: null, shop_count: 0, item_id: "", status: "failed", message: "演示数据：分页请求异常，不能视为没有商品" },
        ];
        const task = startPreviewTask("bigseller_sku_benchmark", { is_preview: true, is_complete: false, completion_message: "结果不完整：演示 1 个查询失败项；演示模式不支持补查", confirmed_count: 3, retry_rounds_used: 3, checkpoint_file: "", failed_skus: ["DEMO-SKU-004"], recovered_count: 0, resumed_count: 0, metric, metric_label: metric === "sales" ? "销量" : "浏览量", source_file: payload.source_file, sheet_name: payload.sheet_name, total_rows: 5, sku_count: rows.length, matched_count: 2, not_found_count: 1, failed_count: 1, rows, preview_limited: false, output_file: "", output_dir: "" });
        task.status = "failed";
        task.error = task.result.completion_message;
        task.context = { ...payload, sku_count: rows.length };
        task.logs = ["演示模式：未读取实际 Excel，未登录 BigSeller，未生成文件。", "[BS对标进度 3/4] 已展示匹配、零指标、未匹配与查询失败四类示例；失败项未计入已确认进度。"];
        return task;
      },
      async start_echotik_collection() { return startPreviewTask("echotik_collect", { product_candidate_count: 58, product_count: 21, creator_source_count: 1680, creator_count: 1280, creator_filtered_count: 400, creator_missing_metric_count: 12, failed_product_count: 0, output_file: "C:\\Preview\\EchoTik商品达人采集.xlsx", output_dir: "C:\\Preview", products_preview: [{ product_id: "1734400948172129805", product_title: "OUKEYA HOT KISS LIP MATTE", shop_name: "Oukeya Thailand Shop", creator_count: "2661" }], creators_preview: [{ creator_id: "pimrypie__tiktok", creator_name: "Pimrypie", creator_categories: "口红与唇彩 / 散粉", creator_sales: "20.35万", fans_count: "1657.05万", video_play_count: "14.76亿", product_gmv: "฿6810.53", video_count: "18" }] }); },
      async get_echotik_filter_options() { return { ok: true, categories: [{ id: "beauty", name: "美妆个护", children: [{ id: "beauty-lips", name: "唇部彩妆", children: [] }, { id: "beauty-face", name: "面部彩妆", children: [] }, { id: "beauty-skincare", name: "面部护理", children: [] }] }, { id: "home", name: "家居、家具和电器", children: [{ id: "home-kitchen", name: "厨房用品", children: [] }, { id: "home-storage", name: "家居收纳", children: [] }] }, { id: "fashion", name: "女装与女士内衣", children: [{ id: "fashion-dresses", name: "连衣裙", children: [] }, { id: "fashion-tops", name: "女士上衣", children: [] }] }, { id: "food", name: "食品饮料", children: [] }, { id: "health", name: "保健", children: [] }, { id: "sports", name: "运动与户外", children: [] }], presets: {}, cached: true }; },
      async add_account(payload) { const account = { id: `preview-${Date.now()}`, vendor: payload.vendor, name: payload.name || payload.username, username: payload.username, extra: payload.extra || {} }; accounts = [...accounts, account]; activeAccountIds = { ...activeAccountIds, [payload.vendor]: account.id }; return { ok: true, account_state: accountState() }; },
      async update_account({ id, name, extra }) {
        accounts = accounts.map(account => account.id === id ? { ...account, name: name || account.username, extra } : account);
        return { ok: true, account_state: accountState() };
      },
      async test_mail_connection() { return { ok: false, error: "界面预览不连接邮箱，请在桌面客户端测试" }; },
      async start_kec_bill_download(payload) {
        const task = startPreviewTask("kec_bill_download", {
          preview: true, message: "界面演示，未连接 KEC、读取邮件或生成文件。",
          inbound_count: payload.inbound ? 23 : 0, outbound_count: payload.outbound ? 156 : 0, excluded_count: 0,
        });
        task.context = { ...payload, account_id: activeAccountIds.kec };
        task.logs = [task.result.message];
        return task;
      },
      async select_account(vendor, id) { activeAccountIds = { ...activeAccountIds, [vendor]: id }; return { ok: true, account_state: accountState() }; },
      async delete_account(id) {
        const deleted = accounts.find(item => item.id === id);
        if (deleted?.vendor === "mail" && accounts.some(item => item.vendor === "kec" && item.extra?.mail_account_id === id)) {
          return { ok: false, error: "请先在 KEC 账号中更换邮箱或删除关联账号" };
        }
        accounts = accounts.filter(item => item.id !== id);
        if (deleted && activeAccountIds[deleted.vendor] === id) {
          const next = accounts.find(item => item.vendor === deleted.vendor);
          if (next) activeAccountIds[deleted.vendor] = next.id;
          else delete activeAccountIds[deleted.vendor];
        }
        return { ok: true, account_state: accountState() };
      },
      async save_settings(payload) { return { ok: true, settings: payload }; },
      async query_captcha_balance() { return { ok: true, data: { balance: "88.50" } }; },
      async choose_output_dir() { return { ok: true, path: "C:\\Users\\Demo\\Desktop" }; },
      async choose_scoped_output_dir(payload) { const paths = previewScopedDirs(payload.tool, payload.country); return { ok: true, path: payload.current_dir || (payload.kind === "screenshot" ? paths.screenshot_root : paths.output_dir) }; },
      async save_scoped_output_dirs(payload) {
        try {
          const stored = JSON.parse(window.localStorage.getItem("hqyl.preview.scopedOutputDirs") || "{}");
          const country = payload.country || (payload.tool === "lazada_ads_data" || payload.tool === "lazada_bill_detail" ? "TH" : "");
          const key = `${payload.tool}:${country}`;
          stored[key] = { ...(stored[key] || {}) };
          for (const field of ["output_dir", "screenshot_root"]) {
            if (!Object.prototype.hasOwnProperty.call(payload, field)) continue;
            const value = String(payload[field] || "").trim();
            if (value) stored[key][field] = value;
            else delete stored[key][field];
          }
          window.localStorage.setItem("hqyl.preview.scopedOutputDirs", JSON.stringify(stored));
          return { ok: true };
        } catch (error) { return { ok: false, error: error.message || "目录保存失败" }; }
      },
      async get_kec_reconciliation_info() { return { ok: true, settings: {}, account_state: accountState(), basis: "实际体积（长 × 宽 × 高 × 数量 × 0.000001）" }; },
      async get_tax_declaration_info() {
        const now = new Date();
        const previous = new Date(now.getFullYear(), now.getMonth() - 1, 1);
        const month = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
        return {
          ok: true, preview: true, workbook: "C:\\Preview\\0申报个税账密.xlsx",
          app_path: "D:\\software\\EPPortal_DS3.0\\EPEvenue_SH.exe",
          export_start_month: `${now.getFullYear()}-01`, export_end_month: month(now),
          declaration_month: month(previous), export_dir: `C:\\Preview\\财务报税\\${month(previous)}`,
        };
      },
      async choose_tax_declaration_file(payload) {
        const defaults = await this.get_tax_declaration_info();
        return { ok: true, path: payload?.kind === "app" ? defaults.app_path : defaults.workbook };
      },
      async start_tax_declaration(payload) {
        if (payload.mode === "declare" && payload.confirm_declaration !== true) {
          return { ok: false, error: "请确认正式申报模式" };
        }
        const { export_dir } = await this.get_tax_declaration_info();
        const task = startPreviewTask("tax_declaration", {
          preview: true, total: 3, successful: 3, failed: 0, skipped: 1, export_failed: 0,
          export_dir, output_file: `${export_dir}\\电子税务局申报结果.xlsx`, is_complete: true,
          completion_message: "演示：处理 3 家，跳过 1 家，未连接税务局",
        });
        task.logs = ["界面演示，未打开税务客户端或发送申报。"];
        return task;
      },
      async inspect_kec_reconciliation_source(payload) {
        if (!payload || !payload.input_file) return { ok: false, error: "请选择 KEC 账单 Excel" };
        return {
          ok: true,
          input_file: payload.input_file,
          sheet_titles: { storage: "仓储费", unloading: "卸货费", outbound: "出库+耗材", "return": "退件上架费", misc: "杂费" },
          columns: { "长(CM)": "长(CM)", "宽(CM)": "宽(CM)", "高(CM)": "高(CM)", "数量(PCS)": "数量(PCS)", "Total CBM": "Total CBM within period" },
          warnings: [],
        };
      },
      async choose_kec_reconciliation_file(payload) {
        if ((payload || {}).kind === "quote") return { ok: true, kind: "quote", path: "C:\\Preview\\KEC报价表.xlsx", name: "KEC报价表.xlsx" };
        return {
          ok: true, kind: "input", path: "C:\\Preview\\KEC对账账单.xlsx", name: "KEC对账账单.xlsx",
          input_file: "C:\\Preview\\KEC对账账单.xlsx",
          sheet_titles: { storage: "仓储费", unloading: "卸货费", outbound: "出库+耗材", "return": "退件上架费", misc: "杂费" },
          columns: {}, warnings: [],
        };
      },
      async start_kec_reconciliation(payload) {
        const summary = {
          "仓储费_账单金额": 21603.09, "仓储费_核对金额": 19694.02, "仓储费_异常数": 0,
          "仓储费_体积差额合计": 1487.521055, "仓储费_缺失尺寸行数": 0,
          "卸货费_账单金额": 1836.0, "卸货费_核对金额": 1836.0, "卸货费_异常数": 0,
          "出库+耗材_账单金额": 9210.5, "出库+耗材_核对金额": 9180.5, "出库+耗材_异常数": 2,
          "出库+耗材_未命中订单数": 2, "出库+耗材_数量不一致数": 0,
          "退件上架费_账单金额": 486.0, "退件上架费_核对金额": 486.0, "退件上架费_异常数": 0, "退件上架费_待确认数": 1,
          "杂费_账单金额": 320.0, "杂费_核对金额": 300.0, "杂费_异常数": 0, "杂费_待确认数": 3,
          "出库订单数": 4210, "出库月均日单量": 140,
        };
        const task = startPreviewTask("kec_reconciliation", {
          is_preview: true,
          success: true,
          output_file: "C:\\Preview\\KEC对账_2026-02_核对结果.xlsx",
          avg_daily_orders: 140, outbound_base_fee: 0.75,
          storage_billed_amount: 21603.09, storage_expected_amount: 19694.02, storage_difference: 1909.07,
          summary,
        });
        task.context = { ...payload };
        task.logs = ["演示模式：未读取真实账单，未登录马帮，未生成 Excel。", "仓租费核算基数：实际体积（长 × 宽 × 高 × 数量 × 0.000001）。"];
        return task;
      },
      async open_path() { return { ok: true }; },
      async reveal_path() { return { ok: true }; },
      async get_vietnam_collection_info() { return { ok: true, period: "2026-05", output_dir: "C:\\Users\\Demo\\Desktop", milestone: "A", real_collection_enabled: false }; },
      async create_vietnam_collection_run(payload) {
        const reportKeys = ["income", "ads", "affiliate", "ads_credit"];
        const stores = (payload.stores || []).map((store) => ({
          store_name: store.name,
          store_type: String(store.name || "").includes("仓发") ? "warehouse" : "normal",
          reports: Object.fromEntries(reportKeys.map((key) => [key, { status: "pending" }])),
        }));
        const runId = `vn_${String(payload.period || "").replace("-", "")}_preview`;
        previewVietnamManifest = { schema_version: 1, run_id: runId, period: payload.period, status: "created", stores };
        return {
          ok: true,
          run_id: runId,
          run_dir: `C:\\Preview\\越南收支报表\\${payload.period}\\${runId}`,
          manifest_path: `C:\\Preview\\越南收支报表\\${payload.period}\\${runId}\\manifest.json`,
          manifest: previewVietnamManifest,
        };
      },
      async get_vietnam_collection_run() { return previewVietnamManifest ? { ok: true, manifest: previewVietnamManifest } : { ok: false, error: "预览模式未写入清单" }; },
      async get_vietnam_report_dashboard() {
        const stateMap = { running: "running", validation_failed: "blocked", ready_to_generate: "ready_to_generate", final_ready: "ready_with_issues" };
        const state = stateMap[previewState] || (previewVietnamManifest?.status === "final_ready" ? "ready_with_issues" : previewVietnamManifest ? "draft" : "empty");
        const finalReady = state === "ready_with_issues";
        const stores = finalReady ? [
          { store_name: "越南店铺 A", order_count: 680, adjusted_receivable: "485220.35", total_expense: "301120.15", actual_refund: "18220.20", final_ads: "80520.10", actual_affiliate: "24500", profit: "184100.20", profit_rate: "0.3794", status: "normal" },
          { store_name: "越南店铺 B", order_count: 510, adjusted_receivable: "360001.02", total_expense: "332102.42", actual_refund: "22100", final_ads: "91520", actual_affiliate: "27800", profit: "27898.60", profit_rate: "0.0775", status: "exception" },
        ] : [];
        const totals = finalReady ? { order_count: 1190, adjusted_receivable: "845221.37", total_expense: "633222.57", actual_refund: "40320.20", final_ads: "172040.10", actual_affiliate: "52300", profit: "211998.80", profit_rate: "0.2508" } : {};
        const exceptions = state === "blocked" ? [{ id: "validation", severity: "blocking", category: "mabang_validation", source: "mabang", title: "马帮收支明细与汇总不一致", message: "订单数差异 2，应收货款差异 158.20 RMB。", suggestion: "请重新导出收支并校验。", store_name: "" }] : finalReady ? [{ id: "unmatched", severity: "attention", category: "unmatched_record", source: "unmatched", title: "未匹配退款", message: "有一条退款未匹配店铺。", suggestion: "请复核未匹配清单。", store_name: "越南店铺 B" }] : [];
        return { ok: true, manifest_path: previewManifestPath, run_dir: "C:\\Preview\\越南收支核对\\2026-05\\vn_202605_preview", period: "2026-05", state, generated_at: finalReady ? "2026-07-11 10:20:00" : "", data_progress: { completed: finalReady ? 14 : 4, total: 14, failed: state === "blocked" ? 1 : 0 }, totals, stores, exceptions, exception_summary: { total_count: exceptions.length, blocking_count: state === "blocked" ? 1 : 0, affected_store_count: finalReady ? 1 : 0, amount: "0" }, required_profit_rate_stores: [], config: previewVietnamManifest?.config || { profit_rates: {} }, summary: { average_exchange_rate: "0.00029", mabang_detail_row_count: 12000, refund_row_count: 18020 }, files: { output_file: finalReady ? "C:\\Preview\\越南Shopee收支报表.xlsx" : "", output_exists: finalReady, unmatched_file: finalReady ? "C:\\Preview\\unmatched.csv" : "", unmatched_exists: finalReady, processing_log: finalReady ? "C:\\Preview\\processing.json" : "", run_dir: "C:\\Preview" } };
      },
      async list_vietnam_report_runs() { return { ok: true, runs: previewVietnamManifest ? [{ run_id: previewVietnamManifest.run_id, period: "2026-05", manifest_path: previewManifestPath, status: previewVietnamManifest.status, store_count: 2, updated_at: "2026-07-11 10:20:00" }] : [] }; },
      async get_vietnam_report_anomalies() { const dashboard = await this.get_vietnam_report_dashboard(); return { ok: true, items: dashboard.exceptions, total: dashboard.exceptions.length }; },
      async save_vietnam_report_config(payload) { if (previewVietnamManifest) previewVietnamManifest.config = { profit_rates: payload.profit_rates || {} }; return { ok: true, config: previewVietnamManifest?.config || {} }; },
      async start_vietnam_subsidy_collection() {
        if (previewVietnamManifest) {
          previewVietnamManifest.stores.forEach((store) => { store.reports.income.status = "success"; store.reports.income.row_count = 40; store.reports.income.subsidy_count = 2; });
          previewVietnamManifest.status = "income_ready";
        }
        return startPreviewTask("vietnam_subsidy_collection", { success_count: 2, failed_count: 0, order_count: 120, subsidy_count: 8, manifest_path: "C:\\Preview\\manifest.json", run_dir: "C:\\Preview" });
      },
      async start_vietnam_ziniao_sources_collection() {
        if (previewVietnamManifest) {
          previewVietnamManifest.stores.forEach((store) => {
            store.reports.ads.status = "success";
            store.reports.ads.row_count = 30;
            store.reports.affiliate.status = "success";
            store.reports.affiliate.row_count = 18;
            store.reports.ads_credit.status = "success";
            store.reports.ads_credit.row_count = 3;
          });
          previewVietnamManifest.status = "sources_ready";
        }
        return startPreviewTask("vietnam_ziniao_sources_collection", { success_count: 6, failed_count: 0, file_count: 6, manifest_path: "C:\\Preview\\manifest.json", run_dir: "C:\\Preview" });
      },
      async start_vietnam_mabang_income_collection() {
        if (previewVietnamManifest) {
          previewVietnamManifest.mabang = {
            status: "income_ready",
            shop_count: 150,
            reports: {
              income_detail: { status: "success", row_count: 12000 },
              income_summary: { status: "success", row_count: 150 },
            },
            validation: {
              status: "passed",
              detail_order_count: 11980,
              summary_order_count: 11980,
              order_count_diff: 0,
              detail_receivable: "845221.37",
              summary_receivable: "845221.37",
              receivable_diff: "0",
            },
          };
          previewVietnamManifest.status = "mabang_income_ready";
        }
        return startPreviewTask("vietnam_mabang_income_collection", { validation_passed: true, detail_order_count: 11980, summary_order_count: 11980, manifest_path: "C:\\Preview\\manifest.json", run_dir: "C:\\Preview" });
      },
      async start_vietnam_mabang_refund_collection() {
        if (previewVietnamManifest?.mabang) {
          Object.assign(previewVietnamManifest.mabang.reports, {
            refund_part_01_10: { status: "success", row_count: 6282 },
            refund_part_11_20: { status: "success", row_count: 5710 },
            refund_part_21_end: { status: "success", row_count: 6034 },
            refunds_merged: { status: "success", row_count: 18020, duplicate_count: 6 },
          });
          previewVietnamManifest.mabang.status = "ready";
          previewVietnamManifest.status = "mabang_ready";
        }
        return startPreviewTask("vietnam_mabang_refund_collection", { merged_row_count: 18020, duplicate_count: 6, manifest_path: "C:\\Preview\\manifest.json", run_dir: "C:\\Preview" });
      },
      async start_vietnam_final_reconciliation() {
        if (previewVietnamManifest) {
          previewVietnamManifest.final = {
            status: "ready",
            output_file: "output\\final\\越南Shopee收支核对_2026-05_preview.xlsx",
            unmatched_count: 2,
            average_exchange_rate: "0.00029",
          };
          previewVietnamManifest.status = "final_ready";
        }
        return startPreviewTask("vietnam_final_reconciliation", { output_file: "C:\\Preview\\越南Shopee收支核对_2026-05_preview.xlsx", store_summary_count: 12, unmatched_count: 2, manifest_path: "C:\\Preview\\manifest.json", run_dir: "C:\\Preview" });
      },
      async get_lazada_withdrawal_statistics_info() {
        const now = new Date();
        const previous = new Date(now.getFullYear(), now.getMonth() - 1, 1);
        return {
          ok: true, preview: true,
          default_month: `${previous.getFullYear()}-${String(previous.getMonth() + 1).padStart(2, "0")}`,
          countries: [{ code: "PH", name: "菲律宾" }, { code: "MY", name: "马来西亚" }, { code: "TH", name: "泰国" }, { code: "VN", name: "越南" }],
          dingtalk_configured: true, operator_names: ["演示操作人"], default_dingtalk_operator_name: "演示操作人",
          client_path: "", webdriver_path: "",
        };
      },
      async get_lazada_withdrawal_catalog(payload) {
        const info = await this.get_lazada_withdrawal_statistics_info();
        const stores = info.countries.filter((country) => (payload.countries || []).includes(country.code)).map((country) => ({
          store_id: `preview-${country.code}`, store_name: `演示跨境${country.name}店铺`, country: country.code,
        }));
        return { ok: true, preview: true, stores, counts: Object.fromEntries(stores.map((store) => [store.country, 1])), pending: [{ store_name: "演示跨境待核对店铺", reason: "演示待核对项：国家标识冲突" }] };
      },
      async start_lazada_withdrawal_statistics(payload) {
        const catalog = await this.get_lazada_withdrawal_catalog(payload);
        const result = {
          preview: true, month: payload.month, account_id: payload.account_id,
          stores: catalog.stores.map((store) => ({ ...store, status: "preview", amount: "", usd_total: "", message: "界面演示，未查询 Lazada、未截图或登记在线表" })),
          matched_store_count: catalog.stores.length, success_store_count: 0, output_file: "", output_dir: "",
        };
        const task = startPreviewTask("lazada_withdrawal_statistics", result);
        task.context = { month: payload.month, account_id: payload.account_id, countries: payload.countries };
        task.logs = ["界面演示，未读取实际店铺、未修改在线表或生成来源凭证。"];
        return task;
      },
      async get_shopee_ads_info() { return { ok: true, sites: [{ code: "id", name: "印尼", label: "印尼" }, { code: "th", name: "泰国", label: "泰国" }, { code: "ph", name: "菲律宾", label: "菲律宾" }, { code: "vn", name: "越南", label: "越南" }, { code: "my", name: "马来", label: "马来" }], client_path: "C:\\Program Files\\Ziniao\\ziniao.exe", webdriver_path: "C:\\ziniaodriver" }; },
      async save_shopee_ads_config() { return { ok: true }; },
      async choose_client_path() { return { ok: true, path: "C:\\Program Files\\Ziniao\\ziniao.exe" }; },
      async choose_driver_path() { return { ok: true, path: "C:\\ziniaodriver" }; },
      async check_for_updates() { return { ok: true, configured: false }; },
      async get_sample_registration_config() { return { ok: true, config: { version: 1, target_doc_id: "", enable_target_update: false, dingtalk_operator_name: "", output_dir: "", groups: [] } }; },
      async save_sample_registration_config(payload) { return { ok: true, config: payload }; },
      async start_sample_store_match() { return startPreviewTask("sample_registration_match", { resolved_count: 5, unresolved_count: 1, resolved_rows: [], unresolved_rows: [] }); },
      async start_sample_registration() { return startPreviewTask("sample_registration", { processed_count: 120, online_append_count: 100, unmatched_store_count: 0, resolved_count: 10, group_count: 3, output_directory: "C:\\Preview\\寄样", output_files: [] }); },
    };
  }

  return {
    $,
    api,
    state,
    boot,
    icon,
    workspace: {
      byHref: (href) => SIDEBAR_MODULES.find((item) => item.href === href),
      favorites: () => [...sidebarPreferences.favorites],
      recent: () => workspaceIds("recent", true),
      toggleFavorite,
      readPreference,
      writePreference,
    },
    activeAccount,
    vendorAccounts,
    applyAccountState,
    showToast,
    appendLog,
    startTask,
    restoreLatestTaskFromKeys,
    openOutput,
    openAccountDialog,
  };
})();
