"""Synthetic VN contracts; no production files or merchant identifiers."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock
from zipfile import ZipFile

from openpyxl import Workbook
import pytest

from backend.services import shopee_id_income_report as income
from backend.services.shopee_id_invoice_gateway import ShopeeIdInvoiceGateway, VN_PAGE_STATE, VN_INVOICE_HEADERS, finance_verify_guard
from backend.services.shopee_invoice_site import get_site, use_site


def vn_workbook(folder: Path, component="main", month="2026-10") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    bounds = income.month_date_bounds(month, country="VN")
    path = folder / (("shopee_xi_" if component == "shopee_xi" else "") + bounds["expected_filename"])
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    for cell, value in {
        "A1": "Income Report", "A5": "Report Details", "A6": "Username (Seller)",
        "B6": "synthetic", "A7": "Bank Account Name", "A8": "Bank Account",
        "A10": "From", "B10": bounds["start_iso"], "A11": "to", "B11": bounds["end_iso"],
        "D13": "₫",
    }.items():
        ws[cell] = value
    fees = wb.create_sheet("Service Fee Details")
    fees.append([None, None, "Service Fee"])
    fees.append(["Sequence No.", "Order ID", "Phí Hạ Tầng"])
    detail = wb.create_sheet("Income")
    detail.append(["Order Info", None, "Released Amount Details"])
    if component == "main":
        adj = wb.create_sheet("Adjustment")
        for cell, value in {"A3": "From", "B3": bounds["start_iso"], "C3": "to",
                            "D3": bounds["end_iso"], "A4": "₫"}.items():
            adj[cell] = value
    wb.save(path)
    wb.close()
    return path


def vn_bundle(root: Path) -> dict:
    raw = root / "invoices" / "synthetic" / "attempt_1"
    main, xi = vn_workbook(raw), vn_workbook(raw, "shopee_xi")
    archive = raw / main.with_suffix(".zip").name
    with ZipFile(archive, "w") as z:
        z.write(main, main.name)
        z.write(xi, xi.name)
    unpacked = income.unpack_income_archive(archive, "2026-10")
    components = [{**c, "component": c["income_component"]} for c in unpacked["components"]]
    info = next(c for c in components if c["component"] == "main")
    return {**info, "income_components": components,
            "source_archive": {**unpacked["archive"], "members": [c["filename"] for c in components]}}


def test_vn_calendar_filename_and_workbook_contract(tmp_path):
    path = vn_workbook(tmp_path)
    info = income.validate_income_xlsx(path, "2026-10", country="VN")
    assert info["currency"] == "₫" and info["income_component"] == "main"
    with pytest.raises(ValueError, match="站点"):
        income.validate_income_xlsx(path, "2026-10")
    for extension in ("zip", "xlsx"):
        name = path.with_suffix("." + extension).name
        assert income.is_matching_monthly_income_filename(name, "2026-10", country="VN")
        assert not income.is_matching_monthly_income_filename(name, "2026-10", country="ID")
    assert not income.is_matching_monthly_income_filename("shopee_xi_" + path.name, "2026-10", country="VN")
    assert income.parse_income_report_filename("Income.đã phát hành.vn.20261001_20261031.xlsx")["country"] == "vn"


def test_income_bundle_revalidates_every_component_and_archive(tmp_path):
    entry = vn_bundle(tmp_path)
    checked = income.validate_income_bundle(entry, "2026-10", "VN", tmp_path)
    assert {c["component"] for c in checked["income_components"]} == {"main", "shopee_xi"}
    broken = copy.deepcopy(entry)
    broken["income_components"] = broken["income_components"][:1]
    with pytest.raises(ValueError, match="成员"):
        income.validate_income_bundle(broken, "2026-10", "VN", tmp_path)
    xi = next(c for c in entry["income_components"] if c["component"] == "shopee_xi")
    Path(xi["path"]).write_bytes(b"damaged")
    with pytest.raises(ValueError):
        income.validate_income_bundle(entry, "2026-10", "VN", tmp_path)


def test_bundle_rejects_cross_root_paths_and_changed_archive(tmp_path):
    root = tmp_path / "batch"
    entry = vn_bundle(root)
    outside = tmp_path / "outside.xlsx"
    outside.write_bytes(Path(entry["path"]).read_bytes())
    broken = copy.deepcopy(entry)
    broken["income_components"][0]["path"] = str(outside)
    with pytest.raises(ValueError, match="范围"):
        income.validate_income_bundle(broken, "2026-10", "VN", root)
    archive = Path(entry["source_archive"]["path"])
    with ZipFile(archive, "a") as z:
        z.writestr("forgotten.xlsx", b"extra")
    entry["source_archive"].update(size=archive.stat().st_size, sha256=hashlib.sha256(archive.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="未登记"):
        income.validate_income_bundle(entry, "2026-10", "VN", root)


@pytest.mark.parametrize("member", ["../escape.xlsx", "unknown.xlsx", "sub/Income.released.vn.20261001_20261031.xlsx"])
def test_income_archive_rejects_unknown_or_traversing_members(tmp_path, member):
    path = vn_workbook(tmp_path)
    archive = path.with_suffix(".zip")
    with ZipFile(archive, "w") as z:
        z.write(path, member)
    with pytest.raises(ValueError):
        income.unpack_income_archive(archive, "2026-10")
    assert not (tmp_path / "unpacked").exists()


def test_country_context_is_isolated_across_parallel_workers():
    barrier = Barrier(2)
    def read(country):
        with use_site(country):
            barrier.wait(timeout=5)
            return get_site().country, income.month_date_bounds("2026-10")["income_url"]
    with ThreadPoolExecutor(2) as pool:
        id_job, vn_job = pool.submit(read, "ID"), pool.submit(read, "VN")
        assert id_job.result()[1].startswith("https://seller.shopee.co.id/")
        assert vn_job.result()[1].startswith("https://banhang.shopee.vn/")
    assert get_site().country == "ID"


def test_vn_dom_contract_excludes_total_and_downloads_only_master():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, channel="msedge")
        try:
            page = browser.new_page()
            headings = "".join(f"<th>{h}</th>" for h in VN_INVOICE_HEADERS)
            page.set_content(f"""
              <div class='eds-select'><div class='eds-selector'>October 2026</div></div>
              <div class='eds-table'><table class='eds-table__header'><thead><tr>{headings}</tr></thead></table>
                <table><tbody>
                  <tr class='eds-table__row'><td>Shopee - Platform Fee</td><td>Fees</td>
                    <td>1 Oct - 31 Oct 2026</td><td>₫100</td><td>₫8</td><td><div class='download-row'>
                      <div class='eds-popover'><div class='eds-popover__ref'><button>Master Invoice</button></div>
                        <div class='eds-popover__content' style='display:none'>PDF Format</div></div>
                      <div class='eds-popover'><div class='eds-popover__ref'><button>Itemised Billing</button></div></div>
                    </div></td></tr>
                  <tr class='eds-table__row invoice-row-total'><td>Grand Total</td><td></td><td></td><td>₫100</td><td>₫8</td><td></td></tr>
                </tbody></table></div>
            """)
            state = json.loads(page.evaluate(VN_PAGE_STATE))
            assert len(state["rows"]) == 1
            row = state["rows"][0]
            assert row["amount"] == "₫100" and row["cell_count"] == 6
            with use_site("VN"):
                ShopeeIdInvoiceGateway._validate_layout_guards(state)
                actions = ShopeeIdInvoiceGateway._validate_row_actions_and_month(row, "2026-10")
                assert list(actions) == ["master_invoice"]
                assert page.locator(actions["master_invoice"]["selector"]).inner_text() == "Master Invoice"
                row["actions"].append({"text": "Tax Invoice", "selector": "#tax"})
                with pytest.raises(ValueError, match="未验收"):
                    ShopeeIdInvoiceGateway._validate_row_actions_and_month(row, "2026-10")
        finally:
            browser.close()


def test_vn_empty_initial_month_can_select_populated_month_without_accepting_stale_empty():
    browser = Mock(profile="synthetic")
    gateway = ShopeeIdInvoiceGateway("synthetic", browser=browser, timeout=.2, poll_interval=.01)
    initial = {
        "url": "https://banhang.shopee.vn/portal/finance/income/invoice",
        "month_selector": {"count": 1, "selected_text": "December 2026", "selector": "#month"},
        "header_columns": [], "rows": [], "no_receipt_found": True,
        "table_count": 0, "pagination_count": 0, "busy": False,
    }
    option = {"text": "June 2026", "selector": "#june", "is_empty_month": False}
    menu = {**initial, "month_options": {"popper_count": 1, "interactable": True, "options": [option]}}
    selected = {**initial, "month_selector": {"count": 1, "selected_text": "June 2026", "selector": "#month"}}
    loading = {**selected, "busy": True, "no_receipt_found": False}
    populated = {**selected, "header_columns": list(VN_INVOICE_HEADERS), "table_count": 1,
                 "no_receipt_found": False, "rows": [{"row_index": 1, "description": "Shopee - Platform Fee",
                                                       "date": "1 Jun - 30 Jun 2026", "actions": []}]}
    gateway._raw_state = Mock(side_effect=[initial, initial, menu, menu, loading, selected, populated, populated])
    with use_site("VN"):
        state, chosen = gateway._select_month_once("synthetic", "2026-06")
    assert state["rows"] and state["no_receipt_found"] is False
    assert chosen == option
    assert gateway._raw_state.call_count == 8
    assert [call.args[1] for call in browser.click.call_args_list] == ["#month", "#june"]


def test_vn_missing_headers_are_allowed_only_with_explicit_empty_evidence():
    state = {"month_selector": {"count": 1}, "header_columns": [], "rows": [], "no_receipt_found": True}
    with use_site("VN"):
        ShopeeIdInvoiceGateway._validate_layout_guards(state)
        for malformed in (
            {**state, "no_receipt_found": False},
            {**state, "rows": [{"description": "populated"}]},
            {**state, "header_columns": ["unexpected"]},
        ):
            with pytest.raises(ValueError, match="列头"):
                ShopeeIdInvoiceGateway._validate_layout_guards(malformed)


def test_finance_verify_guard_is_bound_to_the_active_site():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, channel="msedge")
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
              <div role='dialog'><input type='password' value='synthetic-autofill'/><button>Verify</button></div>
            """))
            for actual_country in ("ID", "VN"):
                page.goto(get_site(actual_country).income_url)
                for selected_country in ("ID", "VN"):
                    with use_site(selected_country):
                        result = page.locator("button").evaluate(
                            "el => (function(){" + finance_verify_guard() + "}).call(null, el)"
                        )
                    assert result is (selected_country == actual_country)
        finally:
            browser.close()


def test_invoice_revalidation_rejects_changed_amount_and_ambiguous_duplicates():
    row = {"row_index": 1, "cell_count": 6, "description": "Shopee - Platform Fee", "amount": "100",
           "date": "1 Oct - 31 Oct 2026", "download_row_present": True,
           "actions": [{"text": "Master Invoice", "format": "PDF Format", "selector": "#master"}]}
    state = {"month_selector": {"count": 1, "selected_text": "October 2026"},
             "header_columns": list(VN_INVOICE_HEADERS), "table_count": 1, "rows": [{**row, "amount": "200"}]}
    gateway = ShopeeIdInvoiceGateway("synthetic", browser=Mock(profile="synthetic"))
    gateway._raw_state = Mock(return_value=state)
    with use_site("VN"):
        with pytest.raises(ValueError, match="金额"):
            gateway._revalidate_before_click_once("synthetic", "2026-10", 1, row, "master_invoice")
        state["rows"] = [row, {**row, "row_index": 2}]
        with pytest.raises(ValueError, match="重复票据"):
            gateway._revalidate_before_click_once("synthetic", "2026-10", 2, row, "master_invoice")


def test_vn_history_scans_all_pages_for_container_conflicts_and_restores_selected_page():
    from tests.test_shopee_id_income_report import ReportBrowser, history_row

    class VNReportBrowser(ReportBrowser):
        def __init__(self, pages):
            super().__init__(pages)
            self.url = get_site("VN").reports_url

        def navigate(self, url):
            self.navigations.append(url)
            self.url, self.page = url, 1

    options = dict(timeout=.15, poll_interval=.01, max_history_pages=10, verify_password=None)
    with use_site("VN"):
        xlsx = history_row("2026-10")
        archive = {**xlsx, "report_name": xlsx["report_name"].replace(".xlsx", ".zip")}
        browser = VNReportBrowser([[xlsx], [archive]])
        with pytest.raises(ValueError, match="同时存在 XLSX 与 ZIP"):
            income._find_history_report(browser, "synthetic", "2026-10", **options)
        assert browser.clicks == ["#next"]
        browser = VNReportBrowser([[archive], [history_row("2026-09")], [history_row("2026-08")]])
        found, page = income._find_history_report(browser, "synthetic", "2026-10", **options)
        assert found["report_name"].endswith(".zip") and page == browser.page == 1
        assert browser.clicks == ["#next", "#next"]
        assert browser.navigations == [get_site().reports_url]
        # If the chosen ZIP changes into a plain XLSX during restoration, do
        # not fall back to another same-month file and silently lose XI.
        browser.pages[0] = [xlsx]
        with pytest.raises(ValueError, match="身份或格式已变化"):
            income._revalidate_history_download_before_click(browser, "synthetic", "2026-10", 1, found, None)



def month_navigation_state():
    return {
        "url": "https://banhang.shopee.vn/portal/finance/income/invoice",
        "month_selector": {"count": 1, "selected_text": "December 2026", "selector": "#month"},
        "month_options": {"popper_count": 0, "options": []},
        "header_columns": [], "rows": [], "no_receipt_found": True,
        "table_count": 0, "pagination_count": 0, "busy": False,
    }


def test_invoice_page_requires_two_consecutive_ready_observations():
    state = month_navigation_state()
    gateway = ShopeeIdInvoiceGateway("synthetic", browser=Mock(profile="synthetic"), timeout=.2, poll_interval=.001)
    gateway._raw_state = Mock(side_effect=[state, {**state, "busy": True}, state, state])
    with use_site("VN"):
        assert gateway._ensure_invoice_page("synthetic") == state
    assert gateway._raw_state.call_count == 4


@pytest.mark.parametrize("initially_open,first_click_lost", [(True, False), (False, True)])
def test_month_menu_uses_existing_menu_or_retries_only_its_opening(initially_open, first_click_lost):
    initial = month_navigation_state()
    option = {"text": "June 2026", "selector": "#june", "is_empty_month": False}
    opened = {**initial, "month_options": {"popper_count": 1, "interactable": True, "options": [option]}}
    current = {"state": opened if initially_open else initial}
    browser = Mock(profile="synthetic")
    def click(_store, selector):
        if selector == "#month" and not first_click_lost:
            current["state"] = opened
    def reopen(_store, selector, guard):
        assert selector == "#month" and "menu.popper_count === 0" in guard
        current["state"] = opened
    browser.click.side_effect = click
    browser.click_verified.side_effect = reopen
    gateway = ShopeeIdInvoiceGateway("synthetic", browser=browser, timeout=.06, poll_interval=.001)
    gateway._ensure_invoice_page = Mock(return_value=current["state"])
    gateway._raw_state = Mock(side_effect=lambda _: current["state"])
    gateway._wait_settled_month_state = Mock(return_value={"selected": "June 2026"})
    with use_site("VN"):
        result, chosen = gateway._select_month_once("synthetic", "2026-06")
    assert chosen == option and result == {"selected": "June 2026"}
    assert [call.args[1] for call in browser.click.call_args_list] == (
        ["#june"] if initially_open else ["#month", "#june"])
    assert browser.click_verified.call_count == int(first_click_lost)
    gateway._wait_settled_month_state.assert_called_once()


@pytest.mark.parametrize("changed", [None, "busy", "month", "layout", "password"])
def test_month_open_retry_is_bounded_and_requires_unchanged_closed_page(changed):
    initial = month_navigation_state()
    state = copy.deepcopy(initial)
    if changed == "busy":
        state["busy"] = True
    elif changed == "month":
        state["month_selector"]["selected_text"] = "November 2026"
    elif changed == "layout":
        state["header_columns"] = ["unrecognized"]
    elif changed == "password":
        state["password_dialog"] = {"password_visible": True}
    browser = Mock(profile="synthetic")
    gateway = ShopeeIdInvoiceGateway("synthetic", browser=browser, timeout=.04, poll_interval=.001)
    gateway._ensure_invoice_page = Mock(return_value=initial)
    gateway._raw_state = Mock(return_value=state)
    with use_site("VN"), pytest.raises(ValueError, match="未弹出"):
        gateway._select_month_once("synthetic", "2026-06")
    assert [call.args[1] for call in browser.click.call_args_list] == ["#month"]
    assert browser.click_verified.call_count == int(changed is None)


def test_month_reopen_guard_rejects_menu_that_opened_after_read():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, channel="msedge")
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
                <div class='eds-select'><div class='eds-selector' id='month'>December 2026</div></div>
                <div id='popup' style='display:none' class='eds-popper'><div class='eds-select__options'>
                <div class='eds-option'>June 2026</div></div></div><p>No receipt found</p>
            """))
            page.goto(get_site("VN").invoice_url)
            with use_site("VN"):
                guard = ShopeeIdInvoiceGateway._month_reopen_guard(month_navigation_state()["month_selector"])
            predicate = "el => (function(){" + guard + "}).call(null, el)"
            assert page.locator("#month").evaluate(predicate) is True
            page.locator("#popup").evaluate("el => el.style.display = 'block'")
            assert page.locator("#month").evaluate(predicate) is False
            page.locator("#popup").evaluate("el => el.style.display = 'none'")
            page.locator("#month").evaluate("el => el.textContent = 'November 2026'")
            assert page.locator("#month").evaluate(predicate) is False
        finally:
            browser.close()



@pytest.mark.parametrize("country", ["ID", "VN"])
def test_invoice_menu_dom_waits_for_enter_leave_and_ancestor_opacity(country):
    from backend.services.shopee_id_invoice_gateway import PAGE_STATE
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, channel="msedge")
        try:
            page = browser.new_page()
            page.set_content("""
                <div class='eds-select'><div class='eds-selector'>December 2026</div></div>
                <div class='eds-popper slide-fast-enter-active slide-fast-enter-to' style='opacity:.973'>
                  <div class='eds-scrollbar__content'><div class='eds-select__options'>
                    <div class='eds-option'>October 2026</div></div></div>
                </div>
            """)
            script = VN_PAGE_STATE if country == "VN" else PAGE_STATE
            menu = json.loads(page.evaluate(script))["month_options"]
            assert menu["popper_count"] == 1 and menu["interactable"] is False
            page.locator('.eds-popper').evaluate("el => {el.className='eds-popper';el.style.opacity='.973'}")
            assert json.loads(page.evaluate(script))["month_options"]["interactable"] is False
            page.locator('.eds-popper').evaluate("el => el.style.opacity='1'")
            ready = json.loads(page.evaluate(script))["month_options"]
            assert ready["interactable"] is True
            assert ready["rect"]["height"] > 0 and ready["options"][0]["rect"]["height"] > 0
            page.locator('.eds-popper').evaluate("el => {el.className='eds-popper slide-fast-leave-active slide-fast-leave-to';el.style.opacity='0.000001'}")
            leaving = json.loads(page.evaluate(script))["month_options"]
            assert leaving["popper_count"] == 1 and leaving["interactable"] is False
            page.locator('.eds-popper').evaluate("el => el.style.display='none'")
            assert json.loads(page.evaluate(script))["month_options"]["popper_count"] == 0
        finally:
            browser.close()


def test_month_selection_waits_for_stable_menu_geometry_and_option_identity():
    initial = month_navigation_state()
    option = {"text": "June 2026", "selector": "#june", "rect": {"x": 10, "y": 30, "width": 240, "height": 32}}
    menu = {"popper_count": 1, "interactable": True, "rect": {"x": 10, "y": 20, "width": 240, "height": 260}, "options": [option]}
    entering = {**initial, "month_options": {**menu, "interactable": False}}
    first_position = {**initial, "month_options": {**menu, "rect": {**menu["rect"], "y": 19}}}
    changed_option = {**initial, "month_options": {**menu, "options": [{**option, "selector": "#replacement"}]}}
    settled = {**initial, "month_options": menu}
    browser = Mock(profile="synthetic")
    gateway = ShopeeIdInvoiceGateway("synthetic", browser=browser, timeout=.2, poll_interval=.001)
    gateway._ensure_invoice_page = Mock(return_value=initial)
    gateway._raw_state = Mock(side_effect=[entering, first_position, settled, changed_option, settled, settled])
    gateway._wait_settled_month_state = Mock(return_value={"selected": "June 2026"})
    with use_site("VN"):
        _, chosen = gateway._select_month_once("synthetic", "2026-06")
    assert chosen == option and gateway._raw_state.call_count == 6
    assert [call.args[1] for call in browser.click.call_args_list] == ["#month", "#june"]
    browser.click_verified.assert_not_called()


def test_visible_animation_never_triggers_option_click_or_menu_reopen():
    initial = month_navigation_state()
    state = {**initial, "month_options": {"popper_count": 1, "interactable": False,
                                         "options": [{"text": "June 2026", "selector": "#june"}]}}
    browser = Mock(profile="synthetic")
    gateway = ShopeeIdInvoiceGateway("synthetic", browser=browser, timeout=.03, poll_interval=.001)
    gateway._ensure_invoice_page = Mock(return_value=initial)
    gateway._raw_state = Mock(return_value=state)
    with use_site("VN"), pytest.raises(ValueError, match="尚未稳定"):
        gateway._select_month_once("synthetic", "2026-06")
    assert [call.args[1] for call in browser.click.call_args_list] == ["#month"]
    browser.click_verified.assert_not_called()
