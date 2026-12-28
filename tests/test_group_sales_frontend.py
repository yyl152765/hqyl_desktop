"""Period and category selection in a real browser, with an offline desktop bridge."""

from __future__ import annotations

import re
import unittest
from datetime import datetime, timezone
from pathlib import Path

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright, expect
except ImportError:
    sync_playwright = None


FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
GROUPS = [
    {"id": "1057656", "name": "菲S-雷莹莹团队"},
    {"id": "1061048", "name": "泰国S-郭乐组"},
    {"id": "1042622", "name": "tk菲律宾"},
    {"id": "1038956", "name": "lazada马来"},
    {"id": "new", "name": '<新增分类 & "分组">'},
]


class GroupSalesFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if sync_playwright is None:
            raise unittest.SkipTest("Playwright is required for category browser checks")
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        for options in ({"channel": "msedge"}, {}):
            try:
                cls.browser = cls.playwright.chromium.launch(headless=True, **options)
                break
            except PlaywrightError:
                continue
        else:
            raise unittest.SkipTest("Chromium/Edge is required for category browser checks")
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900}, timezone_id="UTC")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.clock.set_fixed_time(datetime(2026, 12, 31, tzinfo=timezone.utc))
        self.page.set_default_timeout(5000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def open_page(self, saved_ids=None, groups=None, output_dir="C:/Exports", latest_task=None) -> None:
        html = (FRONTEND / "pages/group-sales.html").read_text(encoding="utf-8")
        html = re.sub(r'<script src="[^"]+"></script>', "", html)
        html = re.sub(r'<link[^>]+>', "", html)
        self.page.set_content(html)
        self.page.add_style_tag(path=str(FRONTEND / "assets/app.css"))
        self.page.add_style_tag(path=str(FRONTEND / "assets/pages/group-sales.css"))
        self.page.evaluate("""({groups, savedIds, outputDir, latestTask}) => {
          window.fixtureGroups = groups;
          window.submitted = [];
          window.pendingLoads = [];
          window.deferLoads = false;
          window.loadFailure = '';
          window.acceptExports = false;
          window.lastExportTask = latestTask;
          window.openedOutputs = [];
          window.chooserInputs = [];
          window.chooserResult = {ok: true, path: 'D:/Chosen'};
          window.pywebview = {api: {
            async get_app_info() { return {
              ok: true, app: {name: '测试', version: 'test'},
              date_range: {start_date: '2026-09-01', end_date: '2026-09-20'},
              settings: {sales_group_ids: savedIds, output_dir: outputDir},
              account_state: {accounts: [{id: 'a', vendor: 'mabang', name: '测试账号', username: 'test'}], active_account_ids: {mabang: 'a'}},
            }; },
            async get_sidebar_preferences() { return {ok: true, preferences: {}}; },
            async get_latest_task_status(tool) { return tool === 'group_sales' && latestTask ? latestTask : {ok: true, empty: true}; },
            async get_task_status() { return window.lastExportTask || {ok: true, empty: true}; },
            async choose_output_dir(initial) { window.chooserInputs.push(initial); return window.chooserResult; },
            async reveal_path(path) { window.openedOutputs.push(path); return {ok: true}; },
            async get_group_sales_options(payload) {
              if (window.deferLoads) return new Promise(resolve => pendingLoads.push({accountId: payload.account_id, resolve}));
              if (window.loadFailure) return {ok: false, error: window.loadFailure};
              return {ok: true, groups: window.fixtureGroups};
            },
            async start_group_sales_report(payload) {
              window.submitted.push(payload);
              if (!window.acceptExports) return {ok: false, error: '仅验证提交参数'};
              const runDir = `${payload.output_dir}/菲律宾各组商品销量报表_20260901_20260920_12000${submitted.length}`;
              window.lastExportTask = {
                ok: true, id: `run-${submitted.length}`, tool: 'group_sales', status: 'success', logs: [],
                context: {output_root: payload.output_dir},
                result: {group_count: 1, record_count: 1, output_dir: runDir, output_root: payload.output_dir, output_file: `${runDir}/summary.xlsx`},
              };
              return window.lastExportTask;
            },
          }};
        }""", {
            "groups": GROUPS if groups is None else groups,
            "savedIds": ["1057656"] if saved_ids is None else saved_ids,
            "outputDir": output_dir, "latestTask": latest_task,
        })
        self.page.add_script_tag(path=str(FRONTEND / "assets/common.js"))
        self.page.add_script_tag(path=str(FRONTEND / "assets/pages/group-sales.js"))
        expect(self.page.locator("#reloadGroupsBtn")).to_have_text("重新加载")
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(len(GROUPS if groups is None else groups))

    def selected(self):
        return self.page.locator('#salesGroupSelect input:checked').evaluate_all("nodes => nodes.map(n => n.value)")

    def test_full_year_leap_day_and_non_consecutive_months(self) -> None:
        self.open_page()
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#salesGroupSelect input").last.check()
        self.page.locator("#groupMonthMode").click()
        expect(self.page.locator("#groupStartDate")).to_be_hidden()
        expect(self.page.locator("#groupYear")).to_have_value("2026")
        self.page.locator("#groupRunBtn").click()
        expect(self.page.locator("#toast")).to_have_text("请至少选择一个月份")
        self.page.locator("#groupYear").fill("2024")
        self.page.locator("#groupFullYear").click()
        expect(self.page.locator("#groupMonths input:checked")).to_have_count(12)
        expect(self.page.locator("#groupPeriodSummary")).to_contain_text("24 份 CSV")
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 1")
        payload = self.page.evaluate("submitted[0]")
        self.assertNotIn("start_date", payload)
        self.assertNotIn("end_date", payload)
        self.assertEqual(payload["period_mode"], "monthly")
        self.assertEqual(payload["group_ids"], ["1057656", "new"])
        self.assertEqual(payload["periods"], [
            {"start_date": f"2024-{month:02d}-01", "end_date": f"2024-{month:02d}-{days}"}
            for month, days in enumerate([31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], 1)
        ])
        self.page.locator("#groupClearMonths").click()
        expect(self.page.locator("#groupMonths input:checked")).to_have_count(0)
        self.page.locator("#groupYear").fill("2026")
        self.page.locator('#groupMonths input[value="12"]').check()
        self.page.locator('#groupMonths input[value="02"]').check()
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 2")
        self.assertEqual(self.page.evaluate("submitted[1].periods"), [
            {"start_date": "2026-02-01", "end_date": "2026-02-28"},
            {"start_date": "2026-12-01", "end_date": "2026-12-31"},
        ])
        self.assertEqual(self.errors, [])

    def test_full_year_uses_beijing_cutoff_and_refreshes_at_submit(self) -> None:
        self.page.clock.set_fixed_time(datetime(2026, 12, 27, 16, tzinfo=timezone.utc))
        self.open_page()
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupMonthMode").click()
        self.page.locator("#groupFullYear").click()
        note = self.page.locator("#groupMonthNote")
        expect(note).to_be_visible()
        expect(note).to_contain_text("2026-12-28")
        expect(note).to_contain_text("日均销量按 28 天计算")
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 1")
        periods = self.page.evaluate("submitted[0].periods")
        self.assertEqual(len(periods), 12)
        self.assertEqual(periods[-2]["end_date"], "2026-11-30")
        self.assertEqual(periods[-1], {"start_date": "2026-12-01", "end_date": "2026-12-28"})
        self.page.clock.set_fixed_time(datetime(2026, 12, 28, 16, tzinfo=timezone.utc))
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 2")
        self.assertEqual(self.page.evaluate("submitted[1].periods.at(-1).end_date"), "2026-12-29")
        expect(note).to_contain_text("日均销量按 29 天计算")
        self.assertEqual(self.errors, [])

    def test_midyear_full_year_follows_year_changes_until_month_is_toggled(self) -> None:
        self.page.clock.set_fixed_time(datetime(2026, 6, 18, tzinfo=timezone.utc))
        self.open_page()
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupMonthMode").click()
        self.page.locator("#groupFullYear").click()
        selected = self.page.locator("#groupMonths input:checked")
        year = self.page.locator("#groupYear")
        expect(selected).to_have_count(6)
        expect(self.page.locator("#groupMonths input:disabled")).to_have_count(6)
        expect(self.page.locator("#groupPeriodSummary")).to_contain_text("6 份 CSV")
        year.fill("2025")
        expect(selected).to_have_count(12)
        expect(self.page.locator("#groupMonthNote")).to_be_hidden()
        year.fill("2026")
        expect(selected).to_have_count(6)
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 1")
        periods = self.page.evaluate("submitted[0].periods")
        self.assertEqual(len(periods), 6)
        self.assertEqual(periods[-1]["end_date"], "2026-06-18")
        self.page.locator("#groupMonths input").first.uncheck()
        year.fill("2025")
        expect(selected).to_have_count(5)
        year.fill("2027")
        expect(self.page.locator("#groupFullYear")).to_be_disabled()
        expect(self.page.locator("#groupMonths input:disabled")).to_have_count(12)
        self.page.locator("#groupRunBtn").click()
        expect(self.page.locator("#toast")).to_contain_text("未来年份")
        self.assertEqual(self.page.evaluate("submitted.length"), 1)
        self.assertEqual(self.errors, [])

    def test_beijing_new_year_defaults_to_current_year_and_single_day(self) -> None:
        self.page.clock.set_fixed_time(datetime(2026, 12, 31, 16, tzinfo=timezone.utc))
        self.open_page()
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupMonthMode").click()
        expect(self.page.locator("#groupYear")).to_have_value("2027")
        expect(self.page.locator("#groupMonths input:disabled")).to_have_count(11)
        self.page.locator("#groupMonths input").first.check()
        expect(self.page.locator("#groupMonthNote")).to_contain_text("日均销量按 1 天计算")
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 1")
        payload = self.page.evaluate("submitted[0]")
        self.assertEqual(payload["period_mode"], "monthly")
        self.assertEqual(payload["periods"], [{"start_date": "2027-01-01", "end_date": "2027-01-01"}])
        self.page.locator("#groupFullYear").click()
        self.page.clock.set_fixed_time(datetime(2027, 1, 31, 16, tzinfo=timezone.utc))
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 2")
        self.assertEqual(self.page.evaluate("submitted[1].periods"), [
            {"start_date": "2027-01-01", "end_date": "2027-01-31"},
            {"start_date": "2027-02-01", "end_date": "2027-02-01"},
        ])
        self.assertEqual(self.errors, [])

    def test_custom_ranges_validate_inclusive_dates_and_keep_single_contract(self) -> None:
        self.open_page()
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupAddPeriod").click()
        other = self.page.locator(".period-row").last
        self.page.locator("#groupRunBtn").click()
        expect(self.page.locator("#toast")).to_contain_text("请填写第 2 个时段")
        other.locator("input").first.fill("2026-09-20")
        other.locator("input").last.fill("2026-09-19")
        self.page.locator("#groupRunBtn").click()
        expect(self.page.locator("#toast")).to_contain_text("开始日期不能晚于结束日期")
        other.locator("input").last.fill("2026-09-22")
        self.page.locator("#groupRunBtn").click()
        expect(self.page.locator("#toast")).to_contain_text("不能重叠")
        self.assertEqual(self.page.evaluate("submitted.length"), 0)
        other.locator("input").first.fill("2025-12-31")
        other.locator("input").last.fill("2026-01-01")
        self.page.locator("#groupMonthMode").click()
        self.page.locator("#groupYear").fill("2")
        self.page.locator("#groupDateMode").click()
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 1")
        self.assertNotIn("period_mode", self.page.evaluate("submitted[0]"))
        self.assertEqual(self.page.evaluate("submitted[0].periods"), [
            {"start_date": "2025-12-31", "end_date": "2026-01-01"},
            {"start_date": "2026-09-01", "end_date": "2026-09-20"},
        ])
        self.page.locator(".period-row button").first.click()
        expect(self.page.locator("#groupStartDate")).to_have_value("2025-12-31")
        expect(self.page.locator(".period-row button")).to_be_hidden()
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 2")
        payload = self.page.evaluate("submitted[1]")
        self.assertNotIn("periods", payload)
        self.assertNotIn("period_mode", payload)
        self.assertEqual(payload["start_date"], "2025-12-31")
        self.assertEqual(payload["end_date"], "2026-01-01")
        self.assertEqual(self.errors, [])

    def test_start_and_running_lock_dates_and_results_show_warnings(self) -> None:
        self.open_page()
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupMonthMode").click()
        self.page.locator("#groupFullYear").click()
        self.page.evaluate("""() => {
          pywebview.api.start_group_sales_report = () => new Promise(resolve => { window.finishStart = resolve; });
          window.lastExportTask = {ok: true, id: 'r1', tool: 'group_sales', status: 'running', logs: []};
        }""")
        self.page.locator("#groupRunBtn").click()
        expect(self.page.locator("#groupYear")).to_be_disabled()
        expect(self.page.locator("#groupDateMode")).to_be_disabled()
        self.page.evaluate("finishStart(lastExportTask)")
        expect(self.page.locator("#taskBadge")).to_have_text("运行中")
        expect(self.page.locator("#groupMonths input").first).to_be_disabled()
        expect(self.page.locator("#groupFullYear")).to_be_disabled()
        self.page.evaluate("""() => {
          Object.assign(lastExportTask, {status: 'failed', result: {
            is_complete: false, completion_message: '1 项导出失败', failed_count: 1, warning_count: 3,
            output_file: 'D:/summary.xlsx', csv_file_count: 11, period_count: 12,
          }});
        }""")
        expect(self.page.locator("#statusText")).to_have_text("1 项导出失败")
        expect(self.page.locator("#groupSalesWarning")).to_contain_text("时段汇总")
        expect(self.page.locator("#groupSalesWarning")).to_contain_text("3 行商品")
        expect(self.page.locator("#groupSalesWarning")).to_contain_text("商品资料待核对")
        expect(self.page.locator("#groupOpenOutputBtn")).to_be_enabled()
        expect(self.page.locator("#groupYear")).to_be_enabled()
        self.page.evaluate("""HQYL.state.page.applyResult({
            output_file: 'D:/full.xlsx', csv_file_count: 12, period_count: 12, warning_count: 0
        })""")
        expect(self.page.locator("#groupSalesWarning")).to_be_hidden()
        expect(self.page.locator("#statusText")).to_contain_text("12 份 CSV")
        self.page.locator("#groupDateMode").click()
        self.page.evaluate("HQYL.state.page.setRunning(true)")
        expect(self.page.locator("#groupStartDate")).to_be_disabled()
        expect(self.page.locator("#groupEndDate")).to_be_disabled()
        expect(self.page.locator("#groupAddPeriod")).to_be_disabled()
        self.assertEqual(self.errors, [])

    def test_search_preserves_selection_and_submits_hidden_selected_categories(self) -> None:
        self.open_page()
        self.assertEqual(self.selected(), [])
        expect(self.page.locator("#skuCount")).to_have_text("0")
        self.page.locator("#salesGroupSearch").fill("菲S")
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(1)
        self.page.locator("#salesGroupSelect input").check()
        expect(self.page.locator("#skuCount")).to_have_text("1")
        self.page.locator("#salesGroupSearch").fill("  TK  ")
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(1)
        self.page.locator("#selectAllGroupsBtn").click()
        expect(self.page.locator("#skuCount")).to_have_text("2")
        self.page.locator("#salesGroupSearch").fill("1038956")
        self.page.locator("#salesGroupSelect input").check()
        self.page.locator("#salesGroupSearch").press("Enter")
        self.assertEqual(self.page.evaluate("submitted.length"), 0)
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 1")
        payload = self.page.evaluate("submitted[0]")
        self.assertEqual(payload["group_ids"], ["1057656", "1042622", "1038956"])
        self.assertEqual(payload["account_id"], "a")
        self.page.locator("#salesGroupSearch").fill("")
        self.assertEqual(self.selected(), payload["group_ids"])
        self.page.locator("#salesGroupSearch").fill("没有此分类")
        expect(self.page.locator("#salesGroupSelect")).to_contain_text("没有匹配")
        expect(self.page.locator("#selectAllGroupsBtn")).to_be_disabled()
        expect(self.page.locator("#skuCount")).to_have_text("3")
        self.page.locator("#clearGroupsBtn").click()
        self.page.locator("#salesGroupSearch").fill("")
        self.assertEqual(self.selected(), [])
        self.page.locator("#reloadGroupsBtn").click()
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(5)
        self.assertEqual(self.selected(), [])
        self.page.locator("#selectAllGroupsBtn").click()
        self.assertEqual(len(self.selected()), 5)
        self.assertEqual(self.errors, [])

    def test_account_change_discards_stale_load_and_failure_allows_retry(self) -> None:
        self.open_page()
        self.page.evaluate("deferLoads = true")
        self.page.locator("#reloadGroupsBtn").click()
        self.page.evaluate("""() => {
          HQYL.state.accounts.push({id: 'b', vendor: 'mabang', name: '另一账号'});
          HQYL.state.activeAccountIds.mabang = 'b';
          HQYL.state.page.onAccountsChanged();
          pendingLoads[1].resolve({ok: true, groups: [{id: 'only-b', name: '账号B分类'}]});
        }""")
        expect(self.page.locator("#salesGroupSelect")).to_contain_text("账号B分类")
        self.page.evaluate("pendingLoads[0].resolve({ok: true, groups: fixtureGroups})")
        self.assertEqual(self.selected(), [])
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(1)
        self.page.evaluate("deferLoads = false; loadFailure = '权限不足'")
        self.page.locator("#reloadGroupsBtn").click()
        expect(self.page.locator("#salesGroupSelect")).to_contain_text("权限不足")
        expect(self.page.locator("#groupRunBtn")).to_be_disabled()
        self.page.evaluate("loadFailure = ''; fixtureGroups = [{id: 'only-b', name: '账号B分类'}]")
        self.page.locator("#reloadGroupsBtn").click()
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(1)
        self.assertEqual(self.selected(), [])
        self.assertEqual(self.errors, [])

    def test_all_categories_start_unselected_without_restoring_saved_selection(self) -> None:
        groups = GROUPS + [{"id": str(2000000 + i), "name": f"自定义分类{i}"} for i in range(212)]
        self.open_page(saved_ids=["new", "1042622", "deleted"], groups=groups)
        expect(self.page.locator("#groupSelectionSummary")).to_have_text("共 217 个分类 · 当前显示 217 个 · 已选 0 个")
        self.assertEqual(self.selected(), [])
        self.page.locator("#salesGroupSearch").fill('<新增分类 & "分组">')
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(1)
        expect(self.page.locator("#salesGroupSelect label span")).to_have_text('<新增分类 & "分组">')
        self.page.locator("#salesGroupSelect input").check()
        self.page.locator("#salesGroupSearch").fill("")
        expect(self.page.locator("#groupSelectionSummary")).to_have_text("共 217 个分类 · 当前显示 217 个 · 已选 1 个")
        self.assertEqual(self.selected(), ["new"])
        self.page.locator("#reloadGroupsBtn").click()
        expect(self.page.locator("#salesGroupSelect input")).to_have_count(217)
        self.assertEqual(self.selected(), ["new"])
        self.page.evaluate("HQYL.state.page.setRunning(true)")
        expect(self.page.locator("#salesGroupSearch")).to_be_disabled()
        expect(self.page.locator("#salesGroupSelect input").first).to_be_disabled()
        self.page.evaluate("HQYL.state.page.setRunning(false)")
        expect(self.page.locator("#salesGroupSelect input").first).to_be_enabled()
        self.assertEqual(self.errors, [])

    def test_manual_directory_stays_at_root_across_exports_and_opens_latest_result(self) -> None:
        self.open_page()
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupOutputDir").fill("D:/自定义/新报表")
        self.page.evaluate("acceptExports = true")
        for count in (1, 2):
            self.page.locator("#groupRunBtn").click()
            self.page.wait_for_function("count => submitted.length === count", arg=count)
            expect(self.page.locator("#groupOutputDir")).to_have_value("D:/自定义/新报表")
            expect(self.page.locator("#groupOpenOutputBtn")).to_be_enabled()
        self.assertEqual(self.page.evaluate("submitted.map(p => p.output_dir)"), ["D:/自定义/新报表"] * 2)
        self.page.locator("#groupOpenOutputBtn").click()
        self.page.wait_for_function("openedOutputs.length === 1")
        self.assertEqual(self.page.evaluate("openedOutputs[0]"), self.page.evaluate("lastExportTask.result.output_file"))
        self.page.locator("#groupOutputDir").fill("E:/另一目录")
        self.page.evaluate("HQYL.state.page.applyResult(lastExportTask.result)")
        expect(self.page.locator("#groupOutputDir")).to_have_value("E:/另一目录")
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 3")
        self.assertEqual(self.page.evaluate("submitted[2].output_dir"), "E:/另一目录")
        self.assertEqual(self.errors, [])

    def test_restored_legacy_result_does_not_change_saved_root(self) -> None:
        legacy = {
            "ok": True, "id": "old-run", "tool": "group_sales", "status": "success", "logs": [],
            "result": {"output_dir": "C:/Old/run/run", "output_file": "C:/Old/run/run/summary.xlsx", "record_count": 1},
        }
        self.open_page(output_dir="D:/报表", latest_task=legacy)
        expect(self.page.locator("#outputFile")).to_have_text(legacy["result"]["output_file"])
        expect(self.page.locator("#groupOutputDir")).to_have_value("D:/报表")
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupRunBtn").click()
        self.page.wait_for_function("submitted.length === 1")
        self.assertEqual(self.page.evaluate("submitted[0].output_dir"), "D:/报表")
        self.assertEqual(self.errors, [])

    def test_default_picker_cancel_and_empty_input(self) -> None:
        self.open_page(output_dir=None)
        expect(self.page.locator("#groupOutputDir")).to_have_value("D:\\报表\\")
        self.page.locator("#groupChooseOutputBtn").click()
        expect(self.page.locator("#groupOutputDir")).to_have_value("D:/Chosen")
        self.assertEqual(self.page.evaluate("chooserInputs[0]"), "D:\\报表\\")
        self.page.evaluate("chooserResult = {ok: false, cancelled: true}")
        self.page.locator("#groupChooseOutputBtn").click()
        expect(self.page.locator("#groupOutputDir")).to_have_value("D:/Chosen")
        self.page.locator("#salesGroupSelect input").first.check()
        self.page.locator("#groupOutputDir").fill("   ")
        self.page.locator("#groupRunBtn").click()
        expect(self.page.locator("#toast")).to_have_text("请输入输出目录")
        self.assertEqual(self.page.evaluate("submitted.length"), 0)
        self.page.evaluate("HQYL.state.page.setRunning(true)")
        expect(self.page.locator("#groupOutputDir")).to_be_disabled()
        expect(self.page.locator("#groupChooseOutputBtn")).to_be_disabled()
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
