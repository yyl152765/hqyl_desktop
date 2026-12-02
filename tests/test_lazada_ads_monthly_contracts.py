import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from unittest.mock import MagicMock

from PIL import Image
from backend.core.ziniao_cli import ZiniaoCliError
from backend.core.ziniao_browser import ZiniaoBrowserError, ZiniaoPageNavigatingError
from backend.services.lazada_ads_monthly_cli import ZiniaoMonthlyCli
from backend.services.lazada_ads_monthly_page import LazadaMonthlyPageAdapter


class CliContractTests(unittest.TestCase):
    def cli(self):
        cli=ZiniaoMonthlyCli.__new__(ZiniaoMonthlyCli)
        cli.auth_failed=False
        cli.targets={'store':'target'}
        cli.owned_windows=set()
        cli.assert_profile=lambda:None
        return cli

    def test_native_input_and_close_plain_ack(self):
        cli=self.cli()
        for args, ack in ((['page','input'],'✓ 已输入'),(['store','close'],'✓ 店铺已关闭')):
            with self.subTest(args=args), patch.object(cli,'_process',return_value=subprocess.CompletedProcess([],0,ack,'')):
                self.assertTrue(cli.run(args)['sent'])

    def test_nested_error_not_success(self):
        cli=self.cli()
        result={'ok':True,'data':{'ok':False,'error':{'type':'zclaw','message':'failed'}}}
        with patch.object(cli,'_process',return_value=subprocess.CompletedProcess([],0,json.dumps(result),'')):
            with self.assertRaises(ZiniaoCliError):cli.run(['page','exec'])

    def test_click_not_replayed_on_stale_target(self):
        cli=self.cli()
        with patch.object(cli,'run',side_effect=ZiniaoCliError('stale')) as call:
            with self.assertRaises(ZiniaoCliError):cli.click('store','#download')
        self.assertEqual(call.call_count,1)
        self.assertEqual(cli.targets['store'],'target')

    def test_runtime_logout_login_then_exact_command_retry(self):
        cli=self.cli()
        responses=[subprocess.CompletedProcess([],1,'','Ziniao user is not logged in'),
                   subprocess.CompletedProcess([],0,'登录成功',''),
                   subprocess.CompletedProcess([],0,json.dumps({'ok':True,'data':{'items':[]}}),'')]
        args=['store','list','--all','--format','json']
        with patch.object(cli,'_process',side_effect=responses) as call:
            cli.run(args)
        self.assertEqual([c.args[0] for c in call.call_args_list],[args,['zclaw','login'],args])

    def test_failed_login_does_not_retry_business(self):
        cli=self.cli()
        responses=[subprocess.CompletedProcess([],1,'','Ziniao user is not logged in'),subprocess.CompletedProcess([],1,'失败','')]
        with patch.object(cli,'_process',side_effect=responses) as call:
            with self.assertRaises(ZiniaoCliError):cli.run(['store','list'])
        self.assertEqual(call.call_count,2)
        self.assertTrue(cli.auth_failed)

    def test_screenshot_copies_real_bridge_file(self):
        cli=self.cli()
        with tempfile.TemporaryDirectory() as tmp:
            source,target=Path(tmp)/'bridge.png',Path(tmp)/'report.png'
            Image.new('RGB',(45,30),'white').save(source)
            with patch.object(cli,'_execute_page_command',return_value={'data':{'filePath':str(source)}}):
                cli.screenshot('store',target)
            self.assertEqual(source.read_bytes(),target.read_bytes())

    def test_read_retries_redirect_context_only(self):
        cli=self.cli()
        error=ZiniaoPageNavigatingError('redirect')
        with patch.object(cli,'evaluate',side_effect=[error,'complete']) as call,patch('backend.services.lazada_ads_monthly_page.time.sleep'):
            self.assertEqual(LazadaMonthlyPageAdapter(cli,'store','TH').read('document.readyState'),'complete')
        self.assertEqual(call.call_count,2)

    def test_dom_write_is_not_replayed(self):
        cli=self.cli()
        error=ZiniaoPageNavigatingError('redirect')
        with patch.object(cli,'evaluate',side_effect=error) as call:
            with self.assertRaises(ZiniaoPageNavigatingError):LazadaMonthlyPageAdapter(cli,'store','TH').read('hook()',retry=False)
        self.assertEqual(call.call_count,1)

    def test_registration_login_opens_and_selects_new_tab(self):
        cli=self.cli();cli.expected_urls={'store':'https://sellercenter.lazada.co.th/sponsor/solutions/ads/report/'}
        page=LazadaMonthlyPageAdapter(cli,'store','TH')
        login='https://sellercenter.lazada.co.th/apps/seller/login?login=1'
        states=[{'path':'/apps/register/index','host':'sellercenter.lazada.co.th'},'sellercenter.lazada.co.th',login,
                {'path':'/apps/seller/login','host':'sellercenter.lazada.co.th'},
                {'path':'/apps/seller/login','challenge':False},'/sponsor/solutions/ads/report/','sellercenter.lazada.co.th']
        content={'data':{'content':{'forms':[{'name':'account','value':'masked'},{'type':'password','value':'***'}]}}}
        with patch.object(page,'read',side_effect=states),patch.object(page,'click') as click,patch.object(page,'wait_for_page_ready'),patch.object(cli,'rebind_store_page',return_value='new-target') as bind,patch.object(cli,'login_prefilled',return_value=True,create=True):
            page.ensure_logged_in()
        self.assertEqual([c.args[0] for c in click.call_args_list],['a.to-login-link','button.login-button'])
        bind.assert_called_once_with('store',require_path=True)
        self.assertEqual(cli.expected_urls['store'],login)

    def test_changed_config_stops_even_with_cached_profile(self):
        cli=self.cli();del cli.assert_profile
        cli._identity='old';cli._profile_verified=True
        with patch.object(cli,'identity_fingerprint',return_value='changed'):
            with self.assertRaises(ZiniaoCliError):cli.assert_profile()
        self.assertTrue(cli.auth_failed)


class DateRangeContractTests(unittest.TestCase):
    def make_page(self, checked, clear_results, *, container='.lzd-main-range-picker', actual_dates=None):
        browser = MagicMock()
        page = LazadaMonthlyPageAdapter(browser, 'store', 'TH')
        elapsed = [0.0]
        clock = MagicMock()
        clock.monotonic.side_effect = lambda: elapsed[0]
        clock.sleep.side_effect = lambda duration: elapsed.__setitem__(0, elapsed[0] + duration)
        timer = patch('backend.services.lazada_ads_monthly_page.time', clock)
        timer.start()
        self.addCleanup(timer.stop)
        confirmations = iter(clear_results)
        state = {'cleared': not checked, 'verification_reads': 0}
        def read(expression):
            if "return '.lzd-main-range-picker'" in expression:
                return container
            if expression == "!!document.querySelector('.lzd-compare-checkbox input')?.checked":
                return checked
            if expression == "document.querySelector('label.lzd-compare-checkbox input')?.checked === false":
                state['verification_reads'] += 1
                result = next(confirmations, False)
                state['cleared'] = result is True
                return result
            if 'map(e=>e.placeholder)' in expression:
                self.assertTrue(state['cleared'], 'Date input must wait for comparison to be verified off')
                return ['Start date', 'End date']
            if 'map(e=>e.value)' in expression:
                return actual_dates if actual_dates is not None else ['2026-11-01', '2026-11-30']
            if 'document.querySelector(' in expression and '?.value' in expression:
                # Individual input commits succeed; actual_dates can model a
                # later controlled-range rollback at the final readback.
                return '2026-11-01' if 'Start date' in expression else '2026-11-30'
            if '.ant-spin-spinning' in expression:
                return False
            self.fail('Unexpected page read')
        page.read = MagicMock(side_effect=read)
        page.element = MagicMock(side_effect=lambda selector, *_args, **kwargs: None if kwargs.get('optional') else selector)
        browser.input_text.side_effect = lambda *_args, **_kwargs: self.assertTrue(state['cleared'])
        return page, browser, state

    def test_checked_comparison_clicks_visible_label_once_then_waits_for_unchecked(self):
        page, browser, state = self.make_page(True, [None, False, True])
        self.assertEqual(page.select_date_range_ant('2026-11-01', '2026-11-30'), '.lzd-main-range-picker')
        browser.click.assert_called_once_with('store', 'label.lzd-compare-checkbox')
        self.assertEqual(state['verification_reads'], 3)
        self.assertEqual([call.args[2] for call in browser.input_text.call_args_list],
                         ['2026-11-01', '2026-11-30'])

    def test_unchecked_comparison_does_not_toggle(self):
        page, browser, state = self.make_page(False, [])
        page.select_date_range_ant('2026-11-01', '2026-11-30')
        browser.click.assert_not_called()
        self.assertEqual(state['verification_reads'], 0)
        self.assertEqual(browser.input_text.call_count, 2)

    def test_comparison_not_cleared_stops_before_any_date_input_without_retrying_click(self):
        page, browser, state = self.make_page(True, [False])
        with self.assertRaisesRegex(ZiniaoBrowserError, 'VS 对比未关闭'):
            page.select_date_range_ant('2026-11-01', '2026-11-30')
        browser.click.assert_called_once_with('store', 'label.lzd-compare-checkbox')
        browser.input_text.assert_not_called()
        page.element.assert_called_once_with('label.lzd-compare-checkbox', None)
        self.assertGreater(state['verification_reads'], 1)

    def test_late_whitelisted_overlay_closes_before_next_date_input(self):
        page, browser, _state = self.make_page(False, [], container='.affiliate-performance__picker')
        overlay = {'visible': False}
        events = []
        close_selector = '.next-dialog .next-dialog-close'
        def element(selector, *_args, **kwargs):
            if kwargs.get('optional'):
                return selector if selector == close_selector and overlay['visible'] else None
            return selector
        def click(_store, selector):
            self.assertEqual(selector, close_selector)
            events.append(('close', selector))
            overlay['visible'] = False
        def input_text(_store, _selector, value, **_kwargs):
            self.assertFalse(overlay['visible'], 'Late overlay must be dismissed before the next input')
            events.append(('input', value))
            if value == '2026-11-01':
                overlay['visible'] = True
        page.element.side_effect = element
        browser.click.side_effect = click
        browser.input_text.side_effect = input_text
        page.select_date_range_ant('2026-11-01', '2026-11-30')
        self.assertEqual(events, [('input', '2026-11-01'), ('close', close_selector), ('input', '2026-11-30')])
        browser.click.assert_called_once_with('store', close_selector)
        self.assertEqual(browser.input_text.call_count, 2)

    def test_wrong_date_readback_reports_both_ranges_without_downgrading_request(self):
        page, browser, _state = self.make_page(False, [], container='.affiliate-performance__picker',
                                              actual_dates=['2026-11-01', '2026-11-29'])
        with self.assertRaises(ZiniaoBrowserError) as caught:
            page.select_date_range_ant('2026-11-01', '2026-11-30')
        self.assertIn('请求 2026-11-01 至 2026-11-30', str(caught.exception))
        self.assertIn('实际 2026-11-01 至 2026-11-29', str(caught.exception))
        self.assertEqual([call.args[2] for call in browser.input_text.call_args_list],
                         ['2026-11-01', '2026-11-30'])
        browser.click.assert_not_called()
        browser.screenshot.assert_not_called()

    def test_invalid_date_readback_does_not_echo_arbitrary_page_data(self):
        page, browser, _state = self.make_page(False, [], actual_dates=['2026-11-01', 'private-page-value'])
        with self.assertRaises(ZiniaoBrowserError) as caught:
            page.select_date_range_ant('2026-11-01', '2026-11-30')
        self.assertIn('实际 2026-11-01 至 未识别', str(caught.exception))
        self.assertNotIn('private-page-value', str(caught.exception))
        self.assertEqual(browser.input_text.call_count, 2)


class FrontendContractTests(unittest.TestCase):
    def test_choose_open_preview_and_retry(self):
        node=shutil.which('node')
        if not node:self.skipTest('Node required')
        script=r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const nodes={},logs=[],toasts=[],calls=[];
function node(id){return nodes[id] ||= {value:'',textContent:'',style:{},events:{},children:[],addEventListener(n,f){this.events[n]=f},replaceChildren(){this.children=[]},appendChild(e){this.children.push(e)}};}
const api={get_lazada_ads_monthly_info:async()=>({ok:true,default_month:'2026-10',default_output_dir:'C:/out',runtime:'ziniaowebdriver',client_installed:true}),
choose_output_dir:async()=>({ok:true,path:'D:/new'}),open_path:async p=>{calls.push(['open',p]);return {ok:true}},
preview_lazada_ads_monthly:async()=>({ok:false,matched_count:1,issues:[{requested_name:'missing',error:'not found'}]}),
retry_lazada_ads_monthly:async p=>{assert.equal(p.account_id,'test-account');assert.equal(p.start_date,'2026-10-01');assert.equal(p.end_date,'2026-10-29');calls.push(['retry',p.manifest_path]);return {ok:true}},start_lazada_ads_monthly:async()=>({ok:true})};
let page;const HQYL={$:node,api:()=>api,activeAccount:()=>({id:'test-account'}),openAccountDialog:()=>{},appendLog:v=>logs.push(v),showToast:v=>toasts.push(v),boot:p=>page=p,
startTask:async f=>{page.resetResult();return f()}};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),{HQYL,document:{createElement:()=>node(Math.random())}});
(async()=>{await page.init();
page.setRunning(true); assert.equal(node('previewBtn').disabled,true); assert.equal(node('startDateInput').disabled,true);
await node('previewBtn').events.click(); assert.equal(calls.length,0);
page.setRunning(false); assert.equal(node('previewBtn').disabled,false);
await node('chooseOutputBtn').events.click();assert.equal(node('outputDirInput').value,'D:/new');
node('storesInput').value='one\nmissing';await node('previewBtn').events.click();assert(logs.some(s=>s.includes('not found')));
page.onTaskUpdate({result:{start_date:'2026-10-01',end_date:'2026-10-29',workbook_path:'C:/out/book.xlsx',batch_dir:'C:/out',manifest_path:'C:/out/manifest.json',stores:[{status:'failed',store_name:'<img>',note:'bad'}]}});
node('endDateInput').value='2026-10-31';node('endDateInput').events.input();
await node('openOutputBtn').events.click();assert.deepEqual(calls[0],['open','C:/out']);
assert(node('resultBody').children[0].innerHTML.includes('&lt;img&gt;'));
await node('retryBtn').events.click();assert.deepEqual(calls[1],['retry','C:/out/manifest.json']);
assert.equal(node('retryBtn').style.display,'none');assert.equal(node('openOutputBtn').disabled,true);
console.log('frontend contracts passed');})().catch(e=>{console.error(e);process.exitCode=1});
'''
        path=Path(__file__).resolve().parents[1]/'frontend/assets/pages/lazada-ads-monthly.js'
        result=subprocess.run([node,'-e',script,str(path)],capture_output=True,text=True,encoding='utf8')
        self.assertEqual(result.returncode,0,result.stderr)

    def test_custom_ranges_validation_and_restored_retry(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node required')
        script = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const nodes={},toasts=[],calls=[];
function node(id){return nodes[id] ||= {value:'',textContent:'',style:{},events:{},children:[],addEventListener(n,f){this.events[n]=f},replaceChildren(){this.children=[]},appendChild(e){this.children.push(e)}};}
class FixedDate extends Date {constructor(...args){super(...(args.length?args:[2026,11,1,12]));}}
const api={get_lazada_ads_monthly_info:async()=>({ok:true,default_month:'2026-11',client_installed:true}),
preview_lazada_ads_monthly:async p=>{calls.push(['preview',p]);return {ok:true,matched_count:1}},
start_lazada_ads_monthly:async p=>{calls.push(['start',p]);return {ok:true}},
retry_lazada_ads_monthly:async p=>{calls.push(['retry',p]);return {ok:true}}};
let page;
const HQYL={$:node,api:()=>api,activeAccount:()=>({id:'bound-account'}),appendLog:()=>{},showToast:v=>toasts.push(v),boot:p=>page=p,
startTask:async f=>{page.resetResult();node('endDateInput').value='2026-11-30';return f()}};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),{HQYL,Date:FixedDate,document:{createElement:()=>node(Math.random())}});
const submit=()=>node('adsMonthlyForm').events.submit({preventDefault(){}});
function range(start,end){node('startDateInput').value=start;node('endDateInput').value=end;node('endDateInput').events.input();}
(async()=>{await page.init();node('storesInput').value='one';
assert.equal(node('startDateInput').value,'2026-11-01');assert.equal(node('endDateInput').value,'2026-11-30');
assert.equal(node('startDateInput').max,'2026-11-30');assert.equal(node('endDateInput').max,'2026-11-30');
range('2026-11-01','2026-11-29');assert.equal(node('monthInput').value,'');
await node('previewBtn').events.click();assert.equal(calls.at(-1)[1].end_date,'2026-11-29');
await submit();assert.equal(calls.at(-1)[0],'start');assert.equal(calls.at(-1)[1].end_date,'2026-11-29');
assert(node('resultPeriod').textContent.includes('2026-11-01 至 2026-11-29'));
range('2026-10-29','2026-11-02');await submit();assert.equal(calls.at(-1)[1].start_date,'2026-10-29');assert.equal(calls.at(-1)[1].end_date,'2026-11-02');
const beforeInvalid=calls.length;
for (const [start,end,error] of [['','2026-11-29','请选择开始日期和结束日期'],['2026-11-29','','请选择开始日期和结束日期'],['2026-11-30','2026-11-29','开始日期不能晚于结束日期'],['2026-11-01','2026-12-01','结束日期最晚可选择昨天'],['2026-02-30','2026-03-01','请选择有效的日期']]) {
  range(start,end);await submit();assert.equal(toasts.at(-1),error);await node('previewBtn').events.click();assert.equal(toasts.at(-1),error);
}
assert.equal(calls.length,beforeInvalid);
node('monthInput').value='2026-12';node('monthInput').events.change();
assert.equal(node('startDateInput').value,'2026-12-01');assert.equal(node('endDateInput').value,'2026-12-31');
await submit();assert.equal(toasts.at(-1),'结束日期最晚可选择昨天');assert.equal(calls.length,beforeInvalid);
node('monthInput').value='2024-02';node('monthInput').events.change();assert.equal(node('endDateInput').value,'2024-02-29');
page.onTaskUpdate({context:{start_date:'2026-10-29',end_date:'2026-11-02'},result:{manifest_path:'C:/original.json',stores:[{status:'failed'}]}});
range('2026-11-01','2026-11-29');await node('retryBtn').events.click();
assert.equal(calls.at(-1)[0],'retry');assert.equal(calls.at(-1)[1].start_date,'2026-10-29');assert.equal(calls.at(-1)[1].end_date,'2026-11-02');
assert.equal(calls.at(-1)[1].manifest_path,'C:/original.json');assert.equal(calls.at(-1)[1].account_id,'bound-account');
assert(node('resultPeriod').textContent.includes('2026-10-29 至 2026-11-02'));
console.log('custom date contracts passed');})().catch(e=>{console.error(e);process.exitCode=1});
'''
        path = Path(__file__).resolve().parents[1] / 'frontend/assets/pages/lazada-ads-monthly.js'
        result = subprocess.run([node, '-e', script, str(path)], capture_output=True, text=True, encoding='utf8')
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__=='__main__':unittest.main()
