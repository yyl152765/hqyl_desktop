"""Exercise the KEC pages with an isolated in-memory bridge and synthetic accounts."""
from __future__ import annotations

import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
DOWNLOAD = "kec-bill-download.html"
BRIDGE = """
const accounts = [
  {id: "m1", vendor: "mail", username: "linked@example.com", name: "关联邮箱"},
  {id: "m2", vendor: "mail", username: "other@example.com", name: "其他邮箱"},
  {id: "k1", vendor: "kec", username: "demo", name: "仓库", extra: {mail_account_id: "m1"}}
];
const state = {accounts, active_account_ids: {mail: "m2", kec: "k1"}};
window.calls = [];
window.task = null;
window.pywebview = {api: {
  async get_app_info() { return {ok:true, app:{name:"离线测试"}, settings:{output_dir:"C:/Default"},
    kec_bill_download:{output_dir:"C:/KEC"}, account_state:state}; },
  async get_latest_task_status(tool) { return tool && task ? {...task} : {ok:true, empty:true}; },
  async get_task_status() { return {...task}; },
  async choose_scoped_output_dir(payload) { calls.push(payload); return {ok:true,path:"C:/Selected"}; },
  async start_kec_bill_download(payload) {
    calls.push(payload);
    task = {ok:true,id:"T1",tool:"kec_bill_download",context:{...payload,account_id:"k1"},
      status:"running",cancellable:true,logs:["正在登录"],waiting_for_code:true};
    return {...task};
  },
  async submit_kec_mail_code(id, code) {
    calls.push([id, code === "012345"]);
    Object.assign(task, {waiting_for_code:false, status:"success",
      result:{output_file:"C:/Selected/bill.xlsx",inbound_count:4,outbound_count:0,excluded_count:5}});
    return {ok:true};
  },
  async stop_kec_bill_download(id) {
    calls.push(id);
    Object.assign(task, {stop_requested:true,waiting_for_code:false});
    return {...task};
  },
  async update_account(payload) {
    calls.push(payload);
    accounts.find(a=>a.id===payload.id).extra = payload.extra;
    return {ok:true, account_state:state};
  },
  async test_mail_connection(id) { calls.push(id); return {ok:true}; },
}};
"""


class KecDownloadFrontend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("Playwright is not installed")
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        for options in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
            try:
                cls.browser = playwright.chromium.launch(headless=True, **options)
                break
            except PlaywrightError:
                continue
        else:
            raise unittest.SkipTest("No local Chromium browser")
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1180, "height": 780})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(4000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.route("**/*", self.local_asset)
        self.node = self.page.locator

    def tearDown(self):
        self.assertEqual(self.errors, [])

    @staticmethod
    def local_asset(route):
        path = urlsplit(route.request.url).path.lstrip("/")
        if path == "assets/feature-owners.generated.js":
            return route.fulfill(content_type="application/javascript", body="window.HQYL_FEATURE_OWNERS = {};")
        asset = (FRONTEND / path).resolve()
        if asset.is_relative_to(FRONTEND) and asset.is_file():
            return route.fulfill(path=asset)
        return route.abort()

    def open(self, path=DOWNLOAD, setup="", preview=False):
        if not preview:
            self.page.add_init_script(BRIDGE + setup)
        self.page.goto("http://127.0.0.1/pages/" + path)

    def test_account_setup_requires_link_and_keeps_secrets_out_of_the_page(self):
        self.open("settings.html?preview=1", preview=True)
        self.node("#addKecAccountBtn").click()
        expect(self.node("#quickMailHint")).to_be_visible()
        self.node("#quickUsername").fill("synthetic@example.com")
        self.node("#quickPassword").fill("sample-authorization")
        self.node("#submitQuickAccountBtn").click()
        expect(self.node("#quickMailAccount")).to_be_visible()
        expect(self.node("#quickPassword")).to_have_value("")
        self.node("#quickUsername").fill("demo")
        self.node("#quickPassword").fill("sample-password")
        self.node("#submitQuickAccountBtn").click()
        expect(self.node("#kecLinkedMailbox")).to_contain_text("synthetic@example.com")
        self.assertTrue(self.page.evaluate("""() => {
          const account = HQYL.activeAccount('kec');
          return account.extra.mail_account_id === HQYL.activeAccount('mail').id
            && !JSON.stringify(HQYL.state.accounts).includes('sample-');
        }"""))
        self.node("#editMailAccountBtn").click()
        expect(self.node("#quickPassword")).to_have_value("")
        self.node("#cancelQuickAccountBtn").click()
        self.node("#addZiniaoAccountBtn").click()
        expect(self.node("#quickCompany")).to_be_visible()
        expect(self.node("#quickMailField")).to_be_hidden()
        expect(self.node("#quickUsername")).to_be_editable()
        self.assertTrue(self.node("#quickPassword").evaluate("e=>e.required"))

    def test_mail_selection_and_deletion_do_not_reassign_a_kec_login(self):
        self.open("settings.html?preview=1&account=kec&focus=mail", preview=True)
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.node("#addMailAccountBtn").click()
        self.node("#quickUsername").fill("second@example.com")
        self.node("#quickPassword").fill("synthetic")
        self.node("#submitQuickAccountBtn").click()
        expect(self.node("#selectedMailAccountUsername")).to_have_text("second@example.com")
        expect(self.node("#kecLinkedMailbox")).to_contain_text("demo@example.com")
        self.node("#mailAccountSelect").select_option("preview-mail")
        self.node("#deleteMailAccountBtn").click()
        expect(self.node("#toast")).to_contain_text("更换邮箱")
        expect(self.node("#mailAccountSelect option")).to_have_count(2)
        self.node("#deleteKecAccountBtn").click()
        expect(self.node("#kecAccountSelect")).to_be_disabled()
        self.node("#deleteMailAccountBtn").click()
        expect(self.node("#selectedMailAccountUsername")).to_have_text("second@example.com")

    def test_mail_connection_and_relinking_preserve_saved_password(self):
        self.open("settings.html?focus=kec")
        self.node("#testMailConnectionBtn").click()
        expect(self.node("#mailConnectionStatus")).to_have_text("邮箱连接成功")
        self.node("#editKecAccountBtn").click()
        expect(self.node("#quickPassword")).to_have_value("")
        expect(self.node("#quickUsername")).not_to_be_editable()
        expect(self.node("#quickMailAccount")).to_have_value("m1")
        self.node("#quickMailAccount").select_option("m2")
        self.node("#submitQuickAccountBtn").click()
        expect(self.node("#kecLinkedMailbox")).to_contain_text("other@example.com")
        self.assertEqual(self.page.evaluate("calls"), ["m2", {
            "id": "k1", "name": "仓库", "vendor": "kec", "username": "demo", "password": "",
            "extra": {"mail_account_id": "m2"},
        }])

    def test_missing_link_never_uses_unrelated_active_mailbox(self):
        self.open(setup="accounts[2].extra.mail_account_id='missing';")
        expect(self.node("#downloadBtn")).to_be_disabled()
        expect(self.node("#manageAccount")).to_have_attribute("href", "settings.html?focus=kec")
        expect(self.node("#linkedMail")).not_to_contain_text("other@example.com")
        self.page.evaluate("HQYL.applyAccountState({accounts:[],active_account_ids:{}})")
        expect(self.node("#manageAccount")).to_have_attribute("href", "settings.html?focus=mail")

    def test_ranges_selection_and_manual_code(self):
        self.open(setup="Date.now=()=>Date.UTC(2026,11,31,16,5);")
        expect(self.node("#month")).to_have_value("2026-12")
        expect(self.node("#outboundRange")).to_have_text("2026-11-28 至 2027-01-03")
        expect(self.node("#linkedMail")).to_contain_text("linked@example.com")
        expect(self.node("#reuseReports")).not_to_be_checked()
        self.node("#month").fill("2024-02")
        expect(self.node("#inboundRange")).to_have_text("2024-02-01 至 2024-02-29")
        self.node("#beforeDays").fill("0")
        self.node("#afterDays").fill("32")
        expect(self.node("#downloadBtn")).to_be_disabled()
        self.node("#afterDays").fill("5")
        expect(self.node("#outboundRange")).to_have_text("2024-02-01 至 2024-03-05")
        self.node("#outbound").uncheck()
        expect(self.node("#afterDays")).to_be_disabled()
        expect(self.node("#reuseSection")).to_be_hidden()
        self.node("#inbound").uncheck()
        expect(self.node("#downloadBtn")).to_be_disabled()
        self.node("#inbound").check()
        self.node("#outbound").check()
        self.node("#reuseReports").check()
        expect(self.node("#columnHint")).to_be_hidden()
        self.node("#columns").select_option("full")
        expect(self.node("#columnHint")).to_be_visible()
        self.node("#chooseDirBtn").click()
        self.node("#downloadBtn").click()
        expect(self.node("#month")).to_be_disabled()
        self.node("#mailCode").fill("012345")
        self.node("#submitCodeBtn").click()
        expect(self.node("#mailCode")).to_have_value("")
        expect(self.node("#mailCodeForm")).to_be_hidden()
        expect(self.node("#openFileBtn")).to_be_enabled()
        self.assertEqual(self.page.evaluate("calls"), [
            {"tool": "kec_bill_download", "current_dir": "C:/KEC"},
            {"month": "2024-02", "inbound": True, "outbound": True, "before_days": 0, "after_days": 5,
             "full_columns": True, "reuse_reports": True, "output_dir": "C:/Selected"}, ["T1", True],
        ])
        expect(self.node("#logBox")).not_to_contain_text("012345")
        expect(self.node("#inboundCount")).to_have_text("4")
        expect(self.node("#outboundCount")).to_have_text("0")
        expect(self.node("#excludedCount")).to_have_text("5")

    def test_restore_pending_and_cancel(self):
        self.open(setup="""task={ok:true,id:"T2",tool:"kec_bill_download",status:"running",cancellable:true,
          waiting_for_code:true,context:{account_id:"k1",month:"2024-01",inbound:false,outbound:true,
          before_days:2,after_days:0,full_columns:false,reuse_reports:true,output_dir:"C:/Previous"}};""")
        expect(self.node("#outboundRange")).to_have_text("2023-12-30 至 2024-01-31")
        expect(self.node("#outputDir")).to_have_value("C:/Previous")
        expect(self.node("#reuseReports")).to_be_checked()
        self.node("#mailCode").fill("123")
        self.node("#stopBtn").click()
        expect(self.node("#mailCode")).to_have_value("")
        expect(self.node("#statusText")).to_have_text("正在停止任务")
        self.assertEqual(self.page.evaluate("calls"), ["T2"])
        self.page.evaluate("Object.assign(task,{status:'stopped',result:{stopped:true}})")
        expect(self.node("#downloadBtn")).to_be_enabled()
        expect(self.node("#openFileBtn")).to_be_disabled()

    def test_navigation_and_preview(self):
        self.open("dashboard.html?preview=1&account=kec", preview=True)
        self.node('#vendorTabs [data-vendor="kec"]').click()
        self.node('[data-tool-favorite="kec_bill_download"]').click()
        expect(self.node('#navFavoriteList [data-nav-favorite="kec_bill_download"]')).to_be_visible()
        self.node('.dashboard-tool[href="kec-bill-download.html"]').click()
        expect(self.node('#navGroup-finance [data-page="kec_bill_download"]')).to_have_attribute("aria-current", "page")
        expect(self.node('#navFavoriteList [data-nav-favorite="kec_bill_download"]')).to_be_visible()
        self.node("#downloadBtn").click()
        expect(self.node("#resultMessage")).to_contain_text("界面演示")
        expect(self.node("#openFileBtn")).to_be_disabled()
        for width in [1180, 1366, 850, 460]:
            self.page.set_viewport_size({"width": width, "height": 780})
            self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width)
