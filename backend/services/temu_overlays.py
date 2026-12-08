"""Safe generic dismissal for TEMU Seller Center overlays and popups."""
from __future__ import annotations

import json
import time

from backend.core.ziniao_browser import ZiniaoBrowserError


MODAL_UTILS_JS = r'''
const visible=e=>Boolean(e && e.getClientRects().length && getComputedStyle(e).visibility!=='hidden');
const shown=e=>{
  if(!visible(e))return false;
  const r=e.getBoundingClientRect();
  if(r.right<=0||r.bottom<=0||r.left>=innerWidth||r.top>=innerHeight)return false;
  for(let node=e;node;node=node.parentElement){
    if(node.getAttribute('aria-hidden')==='true'||node.hasAttribute('inert')||getComputedStyle(node).opacity==='0')return false;
  }
  return true;
};
const clean=s=>String(s||'').replace(/\s+/g,'').replace(/^\*/, '');
const disabled=e=>Boolean(e.matches(':disabled') || e.closest('[disabled],[aria-disabled="true"]'));
const reachable=e=>{
  if(!shown(e))return false;
  const r=e.getBoundingClientRect(),l=Math.max(0,r.left),t=Math.max(0,r.top),
    right=Math.min(innerWidth,r.right),bottom=Math.min(innerHeight,r.bottom);
  if(right<=l||bottom<=t)return false;
  const hit=document.elementFromPoint((l+right)/2,(t+bottom)/2);
  return Boolean(hit&&(hit===e||e.contains(hit)));
};
const effectiveZIndex=e=>{
  let best=0;
  for(let node=e;node&&node.nodeType===1;node=node.parentElement){
    const z=Number.parseInt(getComputedStyle(node).zIndex,10);
    if(Number.isFinite(z)&&z>best)best=z;
  }
  return best;
};
'''

_COMMON = MODAL_UTILS_JS + r'''
const path=e=>{const parts=[];while(e && e.nodeType===1){
  for(const attr of ['id','data-testid']){const value=e.getAttribute(attr);
    if(value){const anchor='['+attr+'='+JSON.stringify(value)+']';
      if(document.querySelectorAll(anchor).length===1){parts.unshift(anchor);return parts.join(' > ');}}}
  const peers=e.parentElement?[...e.parentElement.children].filter(x=>x.tagName===e.tagName):[e];
  parts.unshift(e.tagName.toLowerCase()+':nth-of-type('+(peers.indexOf(e)+1)+')');e=e.parentElement;
}return parts.join(' > ');};
const pack=v=>v instanceof Element?path(v):Array.isArray(v)?v.map(pack):v&&typeof v==='object'?Object.fromEntries(Object.entries(v).map(([k,x])=>[k,pack(x)])):v;
'''

# Shared modal/tour detector returning live DOM Element handles (usable both by
# serialized CDP/WebDriver evaluation and Selenium element returns).
GENERIC_MODAL_HELPERS_JS = r'''
const MODAL_ROOT_SELECTOR='[data-testid="beast-core-modal-container"],[data-testid="beast-core-modal"],[data-testid="beast-core-modal-inner"],[class*="MDL_outerWrapper_"],[class*="MDL_innerWrapper_"],[class*="MDL_contentWrapper_"],[class*="MDL_body_"],[role="dialog"],.ant-modal-wrap,.ant-modal,.el-dialog__wrapper,.el-dialog';
const DRAWER_OR_BELL_SELECTOR='[data-testid="beast-core-drawer"],[data-testid="beast-core-drawer-content"],.ant-drawer,[class*="new-bell_"]';
const SECURITY_AUTH_RE=/验证码|安全验证|滑块验证|滑动验证|拼图验证|验证身份|二次验证|短信验证|手机验证|谷歌验证|身份核验|确认授权并前往|授权登录|重新登录|登录已过期|登录失效/;
const CLOSE_ICON_SELECTOR=[
  '[data-testid="beast-core-modal-icon-close"]',
  '[data-testid="beast-core-modal-close-button"]',
  '[data-testid="beast-core-modal-close"]',
  '[data-testid="beast-core-icon-close-mms-home-modal"]',
  '[data-testid="beast-core-icon-close"]',
  '[class*="MDL_close"]',
  '[class*="MDL_iconClose"]',
  '.ant-modal-close',
  '.el-dialog__headerbtn',
  'button[aria-label="Close"]',
  'button[aria-label="close"]',
  'button[aria-label*="关闭"]',
  '[role="button"][aria-label="Close"]',
  '[role="button"][aria-label*="关闭"]'
].join(',');
const SAFE_PASSIVE_LABELS=[
  '我知道了','知道了','好的，我知道了','好的我知道了','已知晓','我已知晓','我已了解',
  '暂不处理','稍后处理','稍后再说','下次再说','以后再说',
  '暂不参加','暂不参与','暂不开启','暂不需要','暂不',
  '不了，谢谢','不了谢谢','不再提示','今日不再提示','跳过','关闭弹窗','关闭'
];
const isProtectedModal=(root,protectEl,preserveTexts)=>{
  if(root.querySelector('input[type="password"],iframe[src*="captcha"]'))return true;
  if(protectEl&&root.contains(protectEl))return true;
  const text=root.innerText||root.textContent||'';
  if(SECURITY_AUTH_RE.test(text))return true;
  if(/导出内容|导出列表/.test(text))return true;
  if(/下载查询结果/.test(text))return true;
  if(/选择商品/.test(text)&&(/共\s*[\d,]+\s*(?:个|条)?\s*(?:商品|SPU|SKU)|全选/.test(text)))return true;
  for(const item of (preserveTexts||[])){
    if(item&&text.includes(item))return true;
  }
  return false;
};
const outermostModalRoots=()=>{
  const candidates=[...document.querySelectorAll(MODAL_ROOT_SELECTOR)]
    .filter(e=>shown(e)&&!e.closest(DRAWER_OR_BELL_SELECTOR));
  return candidates.filter(e=>!candidates.some(other=>other!==e&&other.contains(e)));
};
const normalizeCloseControl=(el,scope)=>{
  const host=el.closest('button,[role="button"],a');
  if(host&&scope.contains(host)&&!host.querySelector('input,select,textarea')
     &&![...host.querySelectorAll('button,a,[role="button"]')].some(other=>other!==host)){
    return host;
  }
  return el;
};
const resolveModalClose=(root,allRoots)=>{
  const scopes=[root];
  const portal=root.closest('[data-testid="beast-core-portal"]');
  if(portal&&allRoots.filter(r=>portal.contains(r)).length===1&&portal!==root){
    scopes.push(portal);
  }
  for(const scope of scopes){
    const raw=[...scope.querySelectorAll(CLOSE_ICON_SELECTOR)];
    const controls=[...new Set(raw.map(e=>normalizeCloseControl(e,scope)))]
      .filter(e=>visible(e)&&!disabled(e)&&reachable(e));
    if(controls.length===1)return {close:controls[0],method:'modal_icon'};
    if(controls.length>1){
      const preferred=controls.filter(e=>e.matches('[data-testid*="modal-icon-close"],[data-testid*="modal-close"]')
        ||e.querySelector('[data-testid*="modal-icon-close"],[data-testid*="modal-close"]'));
      if(preferred.length===1)return {close:preferred[0],method:'modal_icon'};
    }
  }
  const leaves=[...root.querySelectorAll('button,a,span,div,[role="button"]')].filter(e=>visible(e));
  for(const label of SAFE_PASSIVE_LABELS){
    const target=clean(label);
    const matching=leaves.filter(e=>clean(e.innerText||e.textContent)===target
      &&![...e.children].some(c=>visible(c)&&clean(c.innerText||c.textContent)===target));
    const controls=[...new Set(matching.map(e=>e.closest('button,[role="button"],a')||e))]
      .filter(e=>root.contains(e)&&visible(e)&&!disabled(e)&&reachable(e));
    if(controls.length===1)return {close:controls[0],method:'modal_passive'};
  }
  return null;
};
const findDismissibleModals=(protectSelector,preserveTexts)=>{
  const protectEl=protectSelector?document.querySelector(protectSelector):null;
  const allRoots=outermostModalRoots();
  const items=[];
  allRoots.forEach((root,domOrder)=>{
    if(isProtectedModal(root,protectEl,preserveTexts))return;
    const resolved=resolveModalClose(root,allRoots);
    if(!resolved)return;
    items.push({
      kind:'modal',
      root,
      close:resolved.close,
      method:resolved.method,
      signature:clean(root.innerText||root.textContent||'').slice(0,120),
      z:effectiveZIndex(root),
      domOrder
    });
  });
  items.sort((a,b)=>(b.z-a.z)||(b.domOrder-a.domOrder));
  return items;
};
const findDismissibleTour=()=>{
  const popovers=[...document.querySelectorAll('.driver-popover')].filter(shown);
  if(!popovers.length)return null;
  const root=popovers[popovers.length-1];
  const close=[...root.querySelectorAll('.driver-popover-close-btn')].filter(e=>visible(e)&&!disabled(e)&&reachable(e));
  if(close.length===1){
    return {kind:'tour',root,close:close[0],method:'tour_close',signature:clean(root.innerText||'').slice(0,120),z:effectiveZIndex(root)};
  }
  const next=[...root.querySelectorAll('.driver-popover-next-btn')].filter(e=>visible(e)&&!disabled(e)&&reachable(e));
  if(next.length===1){
    return {kind:'tour',root,close:next[0],method:'tour_next',signature:clean(root.innerText||'').slice(0,120),z:effectiveZIndex(root)};
  }
  return null;
};
'''

OVERLAY_STATE = GENERIC_MODAL_HELPERS_JS + r'''
const [protectSelector,preserveTexts]=arguments;
const headers=[...document.querySelectorAll('[class*="new-bell_header__"]')].filter(shown)
  .filter(e=>[...e.querySelectorAll('div')].some(label=>visible(label)&&clean(label.textContent)==='全部消息'));
const messagePresent=headers.length>0;
const modals=findDismissibleModals(protectSelector,preserveTexts);
const tour=findDismissibleTour();
const topGeneric=(modals.length&&tour)?((tour.z>modals[0].z)?tour:modals[0]):(modals[0]||tour);
if(topGeneric){
  return {
    present:true,
    kind:topGeneric.kind,
    close:topGeneric.close,
    root:topGeneric.root,
    signature:topGeneric.signature,
    method:topGeneric.method,
    modal_count:modals.length,
    message_present:messagePresent
  };
}
if(!messagePresent)return {present:false,modal_count:0,message_present:false};
if(headers.length!==1)return {present:true,error:'TEMU 消息面板无法唯一确认',modal_count:0,message_present:true};
const labels=[...document.querySelectorAll('a,button,span,div')].filter(e=>visible(e)&&clean(e.innerText||e.textContent)==='消息'
  && !headers[0].contains(e) && ![...e.children].some(c=>visible(c)&&clean(c.innerText||c.textContent)==='消息'));
const toggles=[...new Set(labels.map(e=>e.closest('button,a,[role="button"]')||e))].filter(e=>!disabled(e));
if(toggles.length===1&&reachable(toggles[0])){
  return {present:true,kind:'message_panel',close:toggles[0],method:'toggle',modal_count:0,message_present:true};
}
const closes=[...headers[0].querySelectorAll(':scope > svg[data-testid="beast-core-icon-close"]')].filter(visible);
if(closes.length!==1)return {present:true,error:'TEMU 消息面板关闭按钮无法唯一确认',modal_count:0,message_present:true};
if(!reachable(closes[0]))return {present:true,kind:'message_panel',blocked:true,modal_count:0,message_present:true};
return {present:true,kind:'message_panel',close:closes[0],method:'close',modal_count:0,message_present:true};
'''


def _script(body: str, *args) -> str:
    return '(() => {' + _COMMON + 'return JSON.stringify(pack((function(){' + body + '}).apply(null,' + json.dumps(args, ensure_ascii=False) + ')));})()'


def overlay_script(protect_selector: str | None = None, preserve_texts: tuple[str, ...] = ()) -> str:
    return _script(OVERLAY_STATE, protect_selector, [str(item) for item in preserve_texts if item])


OVERLAY_SCRIPT = overlay_script()


def _wait(check, timeout, message):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise ValueError(message)
        time.sleep(min(.15, max(0, deadline - time.monotonic())))


def _evaluate_overlay(browser, store_id, script):
    value = browser.evaluate(store_id, script)
    if not isinstance(value, dict) or 'present' not in value:
        return None
    if value.get('error'):
        raise ValueError(value['error'])
    return value


def _overlay_cleared(current, target):
    if current is None or not current.get('present'):
        return True
    if target.get('kind') == 'message_panel':
        return not current.get('message_present')
    return (
        current.get('kind') != target.get('kind')
        or current.get('root') != target.get('root')
        or current.get('signature') != target.get('signature')
        or current.get('modal_count', 0) < target.get('modal_count', 0)
    )


def dismiss_temu_overlays(
    browser,
    store_id,
    *,
    timeout: float = 5,
    max_rounds: int = 8,
    protect_selector: str | None = None,
    preserve_texts: tuple[str, ...] = (),
) -> bool:
    """Safely dismiss known TEMU popups, tours, and the 全部消息 drawer."""
    script = overlay_script(protect_selector=protect_selector, preserve_texts=preserve_texts)
    dismissed = False
    for _ in range(max_rounds):
        state = _evaluate_overlay(browser, store_id, script)
        if state is None or not state.get('present'):
            return dismissed
        if state.get('blocked'):
            state = _wait(
                lambda: (s if (s := _evaluate_overlay(browser, store_id, script)) is None
                         or not s.get('blocked') else None),
                timeout,
                'TEMU 消息面板关闭按钮被遮挡',
            )
            if state is None or not state.get('present'):
                return True
        try:
            browser.click(store_id, state['close'])
        except ZiniaoBrowserError as error:
            if getattr(error, 'auth', False):
                raise
            current = _evaluate_overlay(browser, store_id, script)
            if _overlay_cleared(current, state):
                dismissed = True
                continue
            raise
        if state.get('kind') == 'message_panel':
            _wait(
                lambda: ((s := _evaluate_overlay(browser, store_id, script)) is None
                         or not s.get('message_present')),
                timeout,
                'TEMU 消息面板未关闭',
            )
        else:
            _wait(
                lambda: _overlay_cleared(_evaluate_overlay(browser, store_id, script), state),
                timeout,
                'TEMU 遮挡弹窗未关闭，请检查页面后重试',
            )
        dismissed = True
    state = _evaluate_overlay(browser, store_id, script)
    if state is not None and state.get('present'):
        raise ValueError('TEMU 页面连续弹出过多弹窗，请检查页面后重试')
    return dismissed
