from __future__ import annotations

import json
import unittest

from backend.core.ziniao_browser import ZiniaoClickInterceptedError
from backend.services import temu_fee_refund_controls as controls
from backend.services.temu_activity_page import TemuActivityGateway
from backend.services.temu_on_sale_gateway import TemuOnSaleGateway
from backend.services.temu_overlays import dismiss_temu_overlays

try:
    from playwright.sync_api import Error, sync_playwright
except ImportError:
    sync_playwright = None


class BrowserFixture:
    profile = 'profile'
    auth_failed = False
    cleanup_failed = False

    def __init__(self, page, *, on_before_click=None):
        self.page = page
        self.on_before_click = on_before_click

    def evaluate(self, store_id, script):
        return json.loads(self.page.evaluate(script))

    def click(self, store_id, selector):
        if self.on_before_click is not None:
            self.on_before_click(selector)
        locator = self.page.locator(selector)
        if locator.count() != 1:
            raise AssertionError(f'Expected 1 element for {selector}, got {locator.count()}')
        blocked = locator.evaluate("""element => {
          const r = element.getBoundingClientRect();
          const cx = Math.max(0, r.left) + Math.max(0, Math.min(innerWidth, r.right) - Math.max(0, r.left)) / 2;
          const cy = Math.max(0, r.top) + Math.max(0, Math.min(innerHeight, r.bottom) - Math.max(0, r.top)) / 2;
          const hit = document.elementFromPoint(cx, cy);
          return !hit || !(hit === element || element.contains(hit));
        }""")
        if blocked:
            raise ZiniaoClickInterceptedError('页面控件被遮挡，尚未执行点击')
        locator.click()


class SeleniumDriverFixture:
    def __init__(self, page):
        self.page = page

    def execute_script(self, script, *args):
        value = self.page.evaluate(r"""payload => {
          const result = Function(payload.script).apply(null, payload.args);
          const pack = v => {
            if (v instanceof Element) {
              if (!v.dataset.fixtureRef) v.dataset.fixtureRef = 'r' + (window.fixtureSeq = (window.fixtureSeq || 0) + 1);
              return { __el: v.dataset.fixtureRef };
            }
            if (Array.isArray(v)) return v.map(pack);
            if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, pack(x)]));
            return v;
          };
          return pack(result);
        }""", {"script": script, "args": list(args)})

        def unpack(v):
            if isinstance(v, dict) and "__el" in v:
                locator = self.page.locator(f'[data-fixture-ref="{v["__el"]}"]')

                class _El:
                    def is_displayed(self): return locator.is_visible()
                    def is_enabled(self): return locator.is_enabled()
                    def click(self): locator.click()

                return _El()
            if isinstance(v, dict):
                return {k: unpack(x) for k, x in v.items()}
            if isinstance(v, list):
                return [unpack(x) for x in v]
            return v

        return unpack(value)


class TemuOverlaysTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest('Playwright unavailable')
        cls.runtime = sync_playwright().start()
        cls.addClassCleanup(cls.runtime.stop)
        try:
            cls.browser = cls.runtime.chromium.launch(headless=True, channel='msedge')
        except Error:
            cls.browser = cls.runtime.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(viewport={'width': 1600, 'height': 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(1500)
        self.transport = BrowserFixture(self.page)

    def test_mdl_no_header_with_close_icon_button_and_svg_are_dismissed(self):
        for markup in (
            '''<div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)">
                 <div class="MDL_body_123 MDL_noHeader_123" style="position:relative;width:420px;height:220px;margin:100px auto;background:#fff">
                   <div>平台新功能提醒</div>
                   <button id="x-btn" data-testid="beast-core-modal-icon-close" style="position:absolute;right:12px;top:12px"
                     onclick="this.closest('.MDL_outerWrapper_123').remove()">×</button>
                 </div>
               </div>''',
            '''<div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)">
                 <div class="MDL_body_123 MDL_noHeader_123" style="position:relative;width:420px;height:220px;margin:100px auto;background:#fff">
                   <div>通知公告</div>
                   <svg id="x-svg" data-testid="beast-core-modal-icon-close" viewBox="0 0 24 24"
                     style="position:absolute;right:12px;top:12px;width:24px;height:24px"
                     onclick="this.closest('.MDL_outerWrapper_123').remove()"><path d="M4 4L20 20"/></svg>
                 </div>
               </div>''',
        ):
            with self.subTest(has_svg='x-svg' in markup):
                self.page.set_content(markup + '<button id="target">售后单导出</button>')
                self.assertTrue(dismiss_temu_overlays(self.transport, 'store', timeout=.5))
                self.assertEqual(self.page.locator('.MDL_body_123').count(), 0)
                self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.5))

    def test_mdl_no_header_with_passive_button_is_dismissed(self):
        for label in ('我知道了', '暂不处理', '稍后再说'):
            with self.subTest(label=label):
                self.page.set_content(f'''
                  <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000">
                    <div class="MDL_body_123 MDL_noHeader_123" style="width:420px;height:200px;background:#fff">
                      <div>活动规则调整通知</div>
                      <button id="action" onclick="window.bad=true">去查看</button>
                      <button id="passive" onclick="this.closest('.MDL_outerWrapper_123').remove()">{label}</button>
                    </div>
                  </div>
                ''')
                self.assertTrue(dismiss_temu_overlays(self.transport, 'store', timeout=.5))
                self.assertEqual(self.page.locator('.MDL_body_123').count(), 0)
                self.assertIsNone(self.page.evaluate('window.bad'))

    def test_mdl_no_header_with_only_action_buttons_is_untouched(self):
        self.page.set_content('''
          <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:420px;height:200px;background:#fff">
              <div>请确认以下操作</div>
              <button onclick="window.bad=true">去处理</button>
              <button onclick="window.bad=true">确定</button>
              <button onclick="window.bad=true">同意并继续</button>
            </div>
          </div>
        ''')
        self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.3))
        self.assertEqual(self.page.locator('.MDL_body_123').count(), 1)
        self.assertIsNone(self.page.evaluate('window.bad'))

    def test_stacked_modals_and_message_drawer_dismissed_top_to_bottom(self):
        self.page.set_content('''
          <div id="bell" style="position:fixed;right:0;top:0;width:400px;height:500px;z-index:900;background:#fff">
            <div class="new-bell_header__x">
              <div>全部消息</div>
              <svg data-testid="beast-core-icon-close" style="width:24px;height:24px"
                onclick="window.order.push('bell');this.closest('#bell').remove()"></svg>
            </div>
          </div>
          <div id="m1" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.2)">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:220px;margin:80px auto;background:#fff">
              <div>第一个提示弹窗</div>
              <button onclick="window.order.push('m1');this.closest('#m1').remove()">我知道了</button>
            </div>
          </div>
          <div id="m2" data-testid="beast-core-modal-container" style="position:fixed;inset:0;z-index:1100;background:rgba(0,0,0,.2)">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:220px;margin:80px auto;background:#fff">
              <div>第二个置顶弹窗</div>
              <button data-testid="beast-core-modal-icon-close" onclick="window.order.push('m2');this.closest('#m2').remove()">×</button>
            </div>
          </div>
          <script>window.order = [];</script>
        ''')
        self.assertTrue(dismiss_temu_overlays(self.transport, 'store', timeout=.5))
        self.assertEqual(self.page.evaluate('window.order'), ['m2', 'm1', 'bell'])
        self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.3))

    def test_security_and_auth_modals_are_never_dismissed(self):
        cases = (
            '<div>请输入验证码完成安全验证</div><button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>',
            '<div>请完成滑块验证</div><button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>',
            '<div>安全验证</div><button onclick="window.bad=true">我知道了</button>',
            '<div>店铺授权</div><button>确认授权并前往</button><button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>',
            '<input type="password"><button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>',
            '<iframe src="https://example.com/captcha.html"></iframe><button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>',
        )
        for inner in cases:
            with self.subTest(inner=inner[:30]):
                self.page.set_content(f'''
                  <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000">
                    <div class="MDL_body_123 MDL_noHeader_123" style="width:420px;height:220px;background:#fff">{inner}</div>
                  </div>
                ''')
                self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.3))
                self.assertEqual(self.page.locator('.MDL_body_123').count(), 1)
                self.assertIsNone(self.page.evaluate('window.bad'))

    def test_business_modals_drawers_and_protected_selectors_are_untouched(self):
        cases = (
            ('<div data-testid="beast-core-modal" style="position:fixed;inset:0;z-index:1000">'
             '<div>导出内容</div><button>确认</button>'
             '<button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button></div>', None),
            ('<div data-testid="beast-core-modal" style="position:fixed;inset:0;z-index:1000">'
             '<div>下载查询结果</div><button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button></div>', None),
            ('<div data-testid="beast-core-modal" style="position:fixed;inset:0;z-index:1000">'
             '<div>选择商品 共 20 个商品</div><button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button></div>', None),
            ('<div data-testid="beast-core-modal" style="position:fixed;inset:0;z-index:1000">'
             '<button id="keep-btn">目标按钮</button>'
             '<button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button></div>', '#keep-btn'),
            ('<div data-testid="beast-core-drawer-content" style="position:fixed;right:0;top:0;width:400px;height:500px;z-index:1000">'
             '<div>售后单创建日期</div>'
             '<button data-testid="beast-core-icon-close" onclick="window.bad=true">×</button></div>', None),
        )
        for html, protect in cases:
            with self.subTest(protect=protect, snippet=html[:60]):
                self.page.set_content(html)
                self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.3, protect_selector=protect))
                self.assertIsNone(self.page.evaluate('window.bad'))

    def test_hidden_offscreen_and_transparent_modals_are_ignored(self):
        for style in (
            'display:none',
            'opacity:0',
            'position:fixed;left:-2000px;top:0;width:300px;height:200px',
            'visibility:hidden',
        ):
            with self.subTest(style=style):
                self.page.set_content(f'''
                  <div class="MDL_body_123 MDL_noHeader_123" style="{style}">
                    <div>隐藏弹窗</div>
                    <button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>
                  </div>
                ''')
                self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.3))
                self.assertIsNone(self.page.evaluate('window.bad'))
        self.page.set_content('''
          <div aria-hidden="true">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:300px;height:200px">
              <button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>
            </div>
          </div>
        ''')
        self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.3))
        self.assertIsNone(self.page.evaluate('window.bad'))

    def test_stubborn_modal_raises_clear_error(self):
        self.page.set_content('''
          <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:200px;background:#fff">
              <div>顽固弹窗</div>
              <button data-testid="beast-core-modal-icon-close">×</button>
            </div>
          </div>
        ''')
        with self.assertRaisesRegex(ValueError, 'TEMU 遮挡弹窗未关闭'):
            dismiss_temu_overlays(self.transport, 'store', timeout=.3)

    def test_driver_popover_tour_is_dismissed(self):
        self.page.set_content('''
          <div class="driver-popover" style="position:fixed;left:40px;top:40px;width:300px;height:150px;z-index:1000;background:#fff">
            <div>新手指引</div>
            <button class="driver-popover-close-btn" onclick="this.closest('.driver-popover').remove()">×</button>
          </div>
        ''')
        self.assertTrue(dismiss_temu_overlays(self.transport, 'store', timeout=.5))
        self.assertEqual(self.page.locator('.driver-popover').count(), 0)

    def test_click_control_recovers_when_late_mdl_modal_blocks_click(self):
        self.page.set_content('''
          <button id="export-btn" style="position:fixed;left:100px;top:100px;width:140px;height:40px"
            onclick="window.exported=(window.exported||0)+1">售后单导出</button>
        ''')
        injected = {'done': False}

        def inject_late_modal(selector):
            if selector == '#export-btn' and not injected['done']:
                injected['done'] = True
                self.page.evaluate('''() => {
                  document.body.insertAdjacentHTML('beforeend', `
                    <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)">
                      <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:200px;margin:60px auto;background:#fff">
                        <div>系统通知</div>
                        <button data-testid="beast-core-modal-icon-close" onclick="this.closest('.MDL_outerWrapper_123').remove()">×</button>
                      </div>
                    </div>`);
                }''')

        browser = BrowserFixture(self.page, on_before_click=inject_late_modal)
        controls.click_control(browser, 'store', '#export-btn')
        self.assertEqual(self.page.evaluate('window.exported'), 1)
        self.assertEqual(self.page.locator('.MDL_body_123').count(), 0)

    def test_on_sale_dismiss_notices_closes_generic_mdl_and_keeps_export_dialog(self):
        self.page.set_content('''
          <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:200px;margin:60px auto;background:#fff">
              <div>通用公告</div>
              <button data-testid="beast-core-modal-icon-close" onclick="this.closest('.MDL_outerWrapper_123').remove()">×</button>
            </div>
          </div>
          <div data-testid="beast-core-modal" style="position:fixed;left:40px;top:40px;width:300px;height:180px;background:#fff">
            <div>下载查询结果</div>
            <button data-testid="beast-core-modal-icon-close" onclick="window.bad=true">×</button>
          </div>
        ''')
        gateway = TemuOnSaleGateway(self.transport.profile, browser=self.transport)
        self.assertTrue(gateway.dismiss_notices('store'))
        self.assertEqual(self.page.locator('.MDL_body_123').count(), 0)
        self.assertEqual(self.page.locator('[data-testid="beast-core-modal"]').count(), 1)
        self.assertIsNone(self.page.evaluate('window.bad'))

    def test_activity_page_click_dismisses_mdl_modal_and_preserves_product_dialog(self):
        html = '''
          <!doctype html><html><body>
          <div data-testid="beast-core-modal" style="position:fixed;left:40px;top:40px;width:500px;height:300px;z-index:500;background:#fff">
            <div>选择商品 共 20 个商品</div>
            <button id="select-all" onclick="window.picked=(window.picked||0)+1">全选</button>
          </div>
          <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1200;background:rgba(0,0,0,.3)">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:200px;margin:60px auto;background:#fff">
              <div>活动提醒</div>
              <button data-testid="beast-core-modal-icon-close" onclick="this.closest('.MDL_outerWrapper_123').remove()">×</button>
            </div>
          </div>
          </body></html>
        '''
        self.page.route(
            'https://agentseller.temu.com/activity',
            lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=html),
        )
        self.page.goto('https://agentseller.temu.com/activity')
        page_client = TemuActivityGateway(self.transport.profile, browser=self.transport)
        page_client.click('store', ['全选'], '全选按钮')
        self.assertEqual(self.page.evaluate('window.picked'), 1)
        self.assertEqual(self.page.locator('.MDL_body_123').count(), 0)
        self.assertEqual(self.page.locator('[data-testid="beast-core-modal"]').count(), 1)

    def test_balance_overlays_driver_dismisses_mdl_modal_above_message_panel(self):
        from backend.services.temu_balance_overlays import dismiss_temu_message_panel

        self.page.set_content('''
          <div id="bell" style="position:fixed;right:0;top:0;width:400px;height:400px;z-index:900;background:#fff">
            <div class="new-bell_header__x">
              <div>全部消息</div>
              <svg data-testid="beast-core-icon-close" style="width:24px;height:24px"
                onclick="window.closedOrder.push('bell');this.closest('#bell').remove()"></svg>
            </div>
          </div>
          <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1100;background:rgba(0,0,0,.3)">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:200px;margin:60px auto;background:#fff">
              <div>余额页面通知</div>
              <button data-testid="beast-core-modal-icon-close" onclick="window.closedOrder.push('mdl');this.closest('.MDL_outerWrapper_123').remove()">×</button>
            </div>
          </div>
          <script>window.closedOrder = [];</script>
        ''')
        driver = SeleniumDriverFixture(self.page)
        self.assertTrue(dismiss_temu_message_panel(driver, timeout=.5))
        self.assertEqual(self.page.evaluate('window.closedOrder'), ['mdl', 'bell'])
        self.assertFalse(dismiss_temu_message_panel(driver, timeout=.2))

    def test_two_step_promo_modal_closes_via_secondary_abandon_confirm(self):
        self.page.set_content('''
          <div id="promo-modal" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)">
            <div class="MDL_body_123" style="position:relative;width:720px;height:400px;margin:40px auto;background:#fff">
              <div>商品提效，预计最高带来100%+流量增长</div>
              <button data-testid="beast-core-modal-icon-close" style="position:absolute;right:12px;top:12px"
                onclick="window.promoX=(window.promoX||0)+1;window.openConfirm()">×</button>
              <button onclick="window.bad=true">确认提交本页</button>
            </div>
          </div>
          <script>
            window.openConfirm = () => {
              if (document.querySelector('#confirm-modal')) return;
              document.body.insertAdjacentHTML('beforeend', `
                <div id="confirm-modal" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1200;background:rgba(0,0,0,.35)">
                  <div class="MDL_body_123 MDL_noHeader_123" style="width:420px;height:180px;margin:140px auto;background:#fff">
                    <div>放弃将可能影响商品流量，确定放弃调整价格？</div>
                    <button onclick="window.bad=true">继续调整</button>
                    <button id="abandon-btn" onclick="this.closest('#confirm-modal').remove();setTimeout(()=>document.querySelector('#promo-modal')?.remove(),100)">放弃调整</button>
                  </div>
                </div>
              `);
            };
          </script>
        ''')
        self.assertTrue(dismiss_temu_overlays(self.transport, 'store', timeout=.8))
        self.assertEqual(self.page.locator('.MDL_body_123').count(), 0)
        self.assertEqual(self.page.evaluate('window.promoX'), 1)
        self.assertIsNone(self.page.evaluate('window.bad'))

    def test_countdown_disabled_refund_overdue_modal_waits_then_clicks_defer(self):
        self.page.set_content('''
          <div id="overdue-modal" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.35)">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:520px;height:200px;margin:120px auto;background:#fff">
              <div>您有2笔仅退款/退货退款订单请求，将在12h内逾期，请及时处理</div>
              <div>其中2笔即将逾期，逾期可能导致自动退款</div>
              <button id="handle-now" class="BTN_disabled_123" disabled style="pointer-events:none"
                onclick="window.bad=true">立即处理(2s)</button>
              <button id="defer-btn" class="BTN_disabled_123" disabled style="pointer-events:none"
                onclick="window.deferred=(window.deferred||0)+1;this.closest('#overdue-modal').remove()">暂不处理(2s)</button>
            </div>
          </div>
          <script>
            setTimeout(() => {
              const h = document.querySelector('#handle-now');
              const d = document.querySelector('#defer-btn');
              if (h) { h.textContent = '立即处理'; h.disabled = false; h.classList.remove('BTN_disabled_123'); h.style.pointerEvents = ''; }
              if (d) { d.textContent = '暂不处理'; d.disabled = false; d.classList.remove('BTN_disabled_123'); d.style.pointerEvents = ''; }
            }, 350);
          </script>
        ''')
        self.assertTrue(dismiss_temu_overlays(self.transport, 'store', timeout=.5, countdown_timeout=5.0))
        self.assertEqual(self.page.locator('#overdue-modal').count(), 0)
        self.assertEqual(self.page.evaluate('window.deferred'), 1)
        self.assertIsNone(self.page.evaluate('window.bad'))

    def test_countdown_modal_timeout_raises_clear_error(self):
        self.page.set_content('''
          <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:500px;height:200px;background:#fff">
              <div>您有2笔仅退款/退货退款订单请求</div>
              <button disabled style="pointer-events:none">立即处理(5s)</button>
              <button disabled style="pointer-events:none">暂不处理(5s)</button>
            </div>
          </div>
        ''')
        with self.assertRaisesRegex(ValueError, 'TEMU 倒计时弹窗按钮未就绪'):
            dismiss_temu_overlays(self.transport, 'store', timeout=.2, countdown_timeout=.3)

    def test_destructive_business_confirm_modal_is_never_dismissed(self):
        self.page.set_content('''
          <div class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:420px;height:200px;background:#fff">
              <div>确认删除商品？删除后不可恢复</div>
              <button onclick="window.bad=true">确认关闭</button>
              <button onclick="window.bad=true">确定放弃</button>
            </div>
          </div>
        ''')
        self.assertFalse(dismiss_temu_overlays(self.transport, 'store', timeout=.3))
        self.assertEqual(self.page.locator('.MDL_body_123').count(), 1)
        self.assertIsNone(self.page.evaluate('window.bad'))

    def test_on_sale_and_balance_handle_two_step_and_countdown_modals(self):
        from backend.services.temu_balance_overlays import dismiss_temu_message_panel

        self.page.set_content('''
          <div id="promo-modal" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)">
            <div class="MDL_body_123" style="position:relative;width:620px;height:320px;margin:40px auto;background:#fff">
              <div>商品提效</div>
              <button data-testid="beast-core-modal-icon-close" style="position:absolute;right:12px;top:12px"
                onclick="window.promoX=(window.promoX||0)+1;window.openStep2()">×</button>
            </div>
          </div>
          <div id="countdown-modal" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:900;background:rgba(0,0,0,.3)">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:500px;height:200px;margin:120px auto;background:#fff">
              <div>您有2笔仅退款订单请求</div>
              <button id="c-defer" class="BTN_disabled_123" disabled style="pointer-events:none"
                onclick="window.deferred=(window.deferred||0)+1;this.closest('#countdown-modal').remove()">暂不处理(1s)</button>
            </div>
          </div>
          <script>
            window.openStep2 = () => {
              document.body.insertAdjacentHTML('beforeend', `
                <div id="step2" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1200">
                  <div class="MDL_body_123 MDL_noHeader_123" style="width:400px;height:160px;margin:140px auto;background:#fff">
                    <div>确定放弃调整价格？</div>
                    <button onclick="this.closest('#step2').remove();document.querySelector('#promo-modal')?.remove()">放弃调整</button>
                  </div>
                </div>
              `);
            };
            setTimeout(() => {
              const d = document.querySelector('#c-defer');
              if (d) { d.textContent = '暂不处理'; d.disabled = false; d.classList.remove('BTN_disabled_123'); d.style.pointerEvents = ''; }
            }, 300);
          </script>
        ''')
        gateway = TemuOnSaleGateway(self.transport.profile, browser=self.transport)
        self.assertTrue(gateway.dismiss_notices('store'))
        self.assertEqual(self.page.locator('.MDL_body_123').count(), 0)
        self.assertEqual(self.page.evaluate('window.promoX'), 1)
        self.assertEqual(self.page.evaluate('window.deferred'), 1)

        self.page.set_content('''
          <div id="bal-cd" class="MDL_outerWrapper_123" style="position:fixed;inset:0;z-index:1000">
            <div class="MDL_body_123 MDL_noHeader_123" style="width:480px;height:180px;margin:120px auto;background:#fff">
              <div>您有2笔仅退款订单请求</div>
              <button id="b-defer" class="BTN_disabled_123" disabled style="pointer-events:none"
                onclick="window.balDone=true;this.closest('#bal-cd').remove()">暂不处理(1s)</button>
            </div>
          </div>
          <script>
            setTimeout(() => {
              const d = document.querySelector('#b-defer');
              if (d) { d.textContent = '暂不处理'; d.disabled = false; d.classList.remove('BTN_disabled_123'); d.style.pointerEvents = ''; }
            }, 300);
          </script>
        ''')
        driver = SeleniumDriverFixture(self.page)
        self.assertTrue(dismiss_temu_message_panel(driver, timeout=.5, countdown_timeout=5.0))
        self.assertTrue(self.page.evaluate('window.balDone'))
        self.assertEqual(self.page.locator('#bal-cd').count(), 0)


if __name__ == '__main__':
    unittest.main()
