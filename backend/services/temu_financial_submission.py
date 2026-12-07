"""Observe only this submission's explicit duplicate-task notification."""
from uuid import uuid4

from backend.services.temu_fee_refund_controls import _evaluate, _script


INSTALL = r'''
const key=arguments[0];
const state={duplicate:false};
const notice='当前筛选条件的导出任务已创建,请勿重复创建';
const normalized=e=>clean(e.textContent||'').replace(/，/g,',');
state.observer=new MutationObserver(records=>{
  for(const record of records){
    const nodes=record.type==='characterData'?[record.target.parentElement]:[...record.addedNodes];
    for(const node of nodes){
      if(node?.nodeType!==1)continue;
      for(const e of [node,...node.querySelectorAll('*')]){
        if(visible(e)&&normalized(e)===notice)state.duplicate=true;
      }
    }
  }
});
state.observer.observe(document.body,{childList:true,subtree:true,characterData:true});
window[key]=state;return key;
'''


def begin_submission(browser, identity):
    key = '__hqyl_financial_submit_' + uuid4().hex
    result = _evaluate(browser, identity, _script(INSTALL, key))
    if result != key:
        raise ValueError('无法开始确认本次财务导出提交结果')
    return key


def duplicate_seen(browser, identity, key):
    if not isinstance(key, str):
        return False
    return _evaluate(browser, identity, _script(
        'return window[arguments[0]]?.duplicate === true;', key,
    )) is True


def end_submission(browser, identity, key):
    if isinstance(key, str):
        _evaluate(browser, identity, _script(
            'const key=arguments[0];window[key]?.observer.disconnect();delete window[key];return true;', key,
        ))
