"""Dismiss the observed TEMU message panel using its own native close control."""
from __future__ import annotations

import time

from selenium.common.exceptions import ElementClickInterceptedException

from backend.services.temu_overlays import GENERIC_MODAL_HELPERS_JS, MODAL_UTILS_JS


MESSAGE_PANEL_STATE = r"""return (() => {
  """ + MODAL_UTILS_JS + r"""
  """ + GENERIC_MODAL_HELPERS_JS + r"""
  const modals=findDismissibleModals(null,[]);
  if(modals.length){
    return {
      present:true,
      kind:'modal',
      close:modals[0].close||null,
      waiting:Boolean(modals[0].waiting),
      wait_seconds:modals[0].wait_seconds||0,
      method:modals[0].method,
      signature:modals[0].signature,
      modal_count:modals.length
    };
  }
  const headers=[...document.querySelectorAll('[class*="new-bell_header__"]')].filter(visible)
    .filter(e=>[...e.querySelectorAll('div')].some(label=>visible(label) && label.textContent.trim()==='全部消息'));
  if(!headers.length) return {present:false,modal_count:0};
  if(headers.length!==1) return {present:true,error:'TEMU 消息面板无法唯一确认'};
  const closes=[...headers[0].querySelectorAll(':scope > svg[data-testid="beast-core-icon-close"]')].filter(visible);
  if(closes.length!==1) return {present:true,error:'TEMU 消息面板关闭按钮无法唯一确认'};
  return {present:true,kind:'message_panel',close:closes[0],modal_count:0};
})();"""


def _overlay_cleared(current: dict, target: dict) -> bool:
    if not current.get('present'):
        return True
    if target.get('kind') == 'modal':
        return (
            current.get('kind') != 'modal'
            or current.get('modal_count', 0) < target.get('modal_count', 0)
            or current.get('signature') != target.get('signature')
        )
    return False


def dismiss_temu_message_panel(
    driver,
    *,
    timeout: float = 3,
    max_rounds: int = 12,
    countdown_timeout: float = 15.0,
) -> bool:
    """Close known TEMU popups and 全部消息; never click message actions or unrelated X icons."""
    dismissed = False
    for _ in range(max_rounds):
        state = driver.execute_script(MESSAGE_PANEL_STATE)
        if state.get('error'):
            raise ValueError(state['error'])
        if not state.get('present'):
            return dismissed
        if state.get('waiting'):
            wait_budget = min(countdown_timeout, max(timeout, float(state.get('wait_seconds') or 0) + 4.0))
            deadline = time.monotonic() + wait_budget
            while state.get('waiting'):
                if time.monotonic() >= deadline:
                    raise ValueError('TEMU 倒计时弹窗按钮未就绪，已停止操作')
                time.sleep(.15)
                state = driver.execute_script(MESSAGE_PANEL_STATE)
                if state.get('error'):
                    raise ValueError(state['error'])
                if not state.get('present'):
                    return True
        close = state['close']
        if not close.is_displayed() or not close.is_enabled():
            raise ValueError('TEMU 遮挡弹窗关闭按钮尚不可操作' if state.get('kind') == 'modal' else 'TEMU 消息面板关闭按钮尚不可操作')
        close.click()
        deadline = time.monotonic() + timeout
        while True:
            current = driver.execute_script(MESSAGE_PANEL_STATE)
            if current.get('error'):
                raise ValueError(current['error'])
            if _overlay_cleared(current, state):
                if state.get('method') == 'modal_passive' and current.get('present'):
                    time.sleep(.25)
                break
            if time.monotonic() >= deadline:
                raise ValueError('TEMU 遮挡弹窗未关闭，已停止操作' if state.get('kind') == 'modal' else 'TEMU 消息面板未关闭，已停止操作')
            time.sleep(.1)
        dismissed = True
    state = driver.execute_script(MESSAGE_PANEL_STATE)
    if state.get('error'):
        raise ValueError(state['error'])
    if state.get('present'):
        raise ValueError('TEMU 页面连续弹出过多弹窗，已停止操作')
    return dismissed


def click_with_message_panel_retry(driver, action):
    """Retry once only when Selenium proves the first click was intercepted."""
    dismiss_temu_message_panel(driver)
    try:
        return action()
    except ElementClickInterceptedException:
        if not dismiss_temu_message_panel(driver):
            raise
        return action()
