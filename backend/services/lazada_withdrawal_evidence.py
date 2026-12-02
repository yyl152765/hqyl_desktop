"""Original-page evidence for monthly Withdrawal collection (no online writes).

The collector calls the recorder before leaving each DOM window. Each field is
only covered when its rendered text is inside the viewport and every clipping
ancestor. DOM presence alone never establishes photographic coverage.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image


class EvidenceCaptureError(RuntimeError):
    """Source evidence is missing, changed, unreadable or incomplete."""


REQUIRED_FIELDS = ("transaction_number", "time", "raw_amount", "raw_remark")
CURRENCIES = {"PH": "PHP", "MY": "MYR", "TH": "THB", "VN": "VND"}


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def record_identity(record: dict[str, Any]) -> str:
    """Bind all source fields, not just a potentially repeated transaction ID."""
    fields = {name: _text(record.get(name)) for name in REQUIRED_FIELDS}
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _required_fields(record):
    # Some legitimate source rows identify the transfer by Bank Ref. in the
    # remark, with a blank transaction-number cell. The owning collector proves
    # that identity independently; a blank cell has no text to photograph.
    return tuple(name for name in REQUIRED_FIELDS if name != "transaction_number" or _text(record.get(name)))


def _png_info(path: Path) -> dict[str, Any]:
    if not path.is_file() or not path.stat().st_size:
        raise EvidenceCaptureError("来源截图不存在或为空")
    try:
        with Image.open(path) as picture:
            if picture.format != "PNG":
                raise EvidenceCaptureError("来源截图不是 PNG")
            picture.verify()
        with Image.open(path) as picture:
            picture.load()
            width, height = picture.size
            if width <= 0 or height <= 0:
                raise EvidenceCaptureError("来源截图尺寸无效")
    except (OSError, ValueError, SyntaxError) as exc:
        raise EvidenceCaptureError("来源截图不能完整读取") from exc
    return {"size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "width": width, "height": height}


# This script only scrolls existing elements. It never changes source text,
# styles, table rows or amounts, and does not fabricate a composite screenshot.
_VIEW_SCRIPT = r"""
/* hqyl_withdrawal_evidence */
const [operation, token, sourceKey, field, start, end] = arguments;
const norm = v => String(v || '').replace(/\s+/g,' ').trim();
const text = el => norm(el && (el.innerText || el.textContent));
const displayed = el => { if(!el) return false; const r=el.getBoundingClientRect(),s=getComputedStyle(el);
 return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden' && Number(s.opacity)!==0; };
const nodes=Array.from(document.querySelectorAll('*')).filter(displayed);
const heading=nodes.find(el=>/^(balance\s+transactions|余额交易|余额流水)$/i.test(text(el)));
const headingY=heading?heading.getBoundingClientRect().top+scrollY:null;
const stateKey='__hqylEvidence_'+token;
if(operation==='begin') {
 if(window[stateKey]) return {error:'nested evidence scroll session'};
 window[stateKey]={x:window.scrollX,y:window.scrollY,scrolls:nodes.filter(el=>
  el.scrollHeight>el.clientHeight+1||el.scrollWidth>el.clientWidth+1).map(el=>[el,el.scrollLeft,el.scrollTop])};
}
if(operation==='restore') {
 const saved=window[stateKey]; if(!saved) return {error:'missing scroll session'};
 for(const [el,x,y] of saved.scrolls) {if(el.isConnected){el.scrollLeft=x;el.scrollTop=y;}}
 window.scrollTo({left:saved.x,top:saved.y,behavior:'instant'}); delete window[stateKey];
 return {restored:true};
}
const cellSel='th,td,[role="columnheader"],[role="cell"],.next-table-cell,.ant-table-cell,[class*="table-cell" i],[class*="TableCell"]';
const logical=el=>{const all=Array.from(el.querySelectorAll(cellSel)).filter(displayed);
 return all.filter(a=>!all.some(b=>a!==b&&b.contains(a)));};
const roots=nodes.filter(el=>el.matches('table,[role="table"],.next-table,.ant-table,[class*="table-wrapper" i],[class*="table-container" i]')).filter(el=>{
 // The table itself moves above its heading inside an overflow container.
 // DOM order, unlike its scrolled top edge, remains a valid scope boundary.
 if(headingY===null||!(heading.compareDocumentPosition(el)&Node.DOCUMENT_POSITION_FOLLOWING))return false;
 const h=Array.from(el.querySelectorAll('th,[role="columnheader"]')).map(text);
 return h.some(t=>/^(type|类型)$/i.test(t))&&h.some(t=>/^(amount|金额)$/i.test(t))&&h.some(t=>/^(transaction\s*(number|no\.?|id|time)|交易号|交易时间|流水编号)$/i.test(t));});
const canonical=roots.filter(a=>!roots.some(b=>a!==b&&a.contains(b)));
const root=canonical.length===1?canonical[0]:null;
const headers=root?Array.from(root.querySelectorAll('th,[role="columnheader"]')).map(text):[];
const index={transaction_number:headers.findIndex(t=>/^(transaction\s*(number|no\.?|id)|交易号|流水编号)$/i.test(t)),
 time:headers.findIndex(t=>/^(transaction\s*time|交易时间)$/i.test(t)),raw_amount:headers.findIndex(t=>/^(amount|金额)$/i.test(t)),
 raw_remark:headers.findIndex(t=>/^(remarks?|备注)$/i.test(t))};
const rows=root?Array.from(root.querySelectorAll('tr,[role="row"],.next-table-row,.ant-table-row,[class*="table-row" i],[class*="TableRow"]'))
 .filter(displayed).map(el=>({el,cells:logical(el)})).filter(row=>row.cells.some(cell=>/^(withdrawal|提现)$/i.test(text(cell)))):[];
for(const row of rows){row.key=row.cells.map(text).join(' | ').toLowerCase();}
const clipRect=el=>{let r={left:0,top:0,right:innerWidth,bottom:innerHeight};
 for(let a=el.parentElement;a;a=a.parentElement){const s=getComputedStyle(a),b=a.getBoundingClientRect();
  if(/hidden|clip|auto|scroll/.test(s.overflowX)){r.left=Math.max(r.left,b.left);r.right=Math.min(r.right,b.right);}
  if(/hidden|clip|auto|scroll/.test(s.overflowY)){r.top=Math.max(r.top,b.top);r.bottom=Math.min(r.bottom,b.bottom);}}
 return r;};
const fullyShown=el=>{
 if(!displayed(el))return false; const clip=clipRect(el); let pieces=[];
 const walker=document.createTreeWalker(el,NodeFilter.SHOW_TEXT); let node;
 while(node=walker.nextNode()){if(!norm(node.nodeValue)||!displayed(node.parentElement))continue;
  const range=document.createRange();range.selectNodeContents(node);pieces.push(...Array.from(range.getClientRects()).map(r=>({r,owner:node.parentElement})));}
 if(!pieces.length){
  // A pagination control may be an icon with only an accessible label.
  if(!el.matches('button,a,[role="button"]')||!(el.getAttribute('aria-label')||el.getAttribute('title')))return false;
  const r=el.getBoundingClientRect(),hit=document.elementFromPoint((r.left+r.right)/2,(r.top+r.bottom)/2);
  return r.left>=clip.left&&r.right<=clip.right&&r.top>=clip.top&&r.bottom<=clip.bottom&&!!hit&&(el.contains(hit)||hit.contains(el));
 }
 return pieces.every(({r,owner})=>{if(r.width<=0||r.height<=0)return false;
  const own=clipRect(owner);const c={left:Math.max(clip.left,own.left),top:Math.max(clip.top,own.top),right:Math.min(clip.right,own.right),bottom:Math.min(clip.bottom,own.bottom)};
  if(r.left<c.left-0.5||r.right>c.right+0.5||r.top<c.top-0.5||r.bottom>c.bottom+0.5)return false;
  for(const [x,y] of [[(r.left+r.right)/2,(r.top+r.bottom)/2],[r.left+Math.min(2,r.width/2),r.top+r.height/2],[r.right-Math.min(2,r.width/2),r.top+r.height/2]]){
   const hit=document.elementFromPoint(x,y);if(!hit||!(owner.contains(hit)||hit.contains(owner)))return false;}
  const s=getComputedStyle(owner);if((s.textOverflow==='ellipsis'||Number(s.webkitLineClamp)>0)&&(owner.scrollWidth>owner.clientWidth+1||owner.scrollHeight>owner.clientHeight+1))return false;
  return true;});};
const matching=rows.filter(row=>row.key===sourceKey);
const targetRow=matching.length===1?matching[0]:null;
let target=null;
if(operation==='position') target=targetRow&&targetRow.cells[index[field]];
if(operation==='query-date'){
 target=nodes.filter(el=>(el.tagName==='INPUT'&&norm(el.value)===field)||
  (text(el).includes(start)&&text(el).includes(end))).sort((a,b)=>text(a).length-text(b).length)[0];
}
if(operation==='query-filter') {
 const candidates=nodes.filter(el=>/^(withdrawal|提现)$/i.test(text(el))&&!el.closest('tr,[role="row"],table,.next-table-row,.ant-table-row,[class*="table-row" i]'));
 target=candidates.map(el=>el.closest('label,button,a,[role="tab"],[class*="tab" i]')||el).find(el=>{
  for(let node=el,depth=0;node&&node!==document.body&&depth<5;node=node.parentElement,depth++){
   const input=node.matches('input')?node:node.querySelector('input');
   const selected=['aria-selected','aria-checked','data-selected'].some(key=>node.getAttribute(key)==='true');
   const cls=String(node.className||'');
   if((input&&input.checked)||selected||/(^|[\s_-])(active|selected|checked)([\s_-]|$)/i.test(cls)||
      (node.tagName==='BUTTON'&&/(^|\s)next-btn-primary(\s|$)/i.test(cls)&&/(^|\s)button-groups(\s|$)/i.test(cls)))return true;}
  return false;});
}
if(operation==='empty') target=root&&Array.from(root.querySelectorAll('*')).filter(displayed).filter(el=>/^(no\s+(data|records?|results?)(\s+found)?|暂无数据|没有数据)$/i.test(text(el))).sort((a,b)=>text(a).length-text(b).length)[0];
if(operation==='final') {
 const area=root&&root.parentElement;
 const pager=area&&Array.from(area.querySelectorAll('button,a,[role="button"]')).filter(displayed).find(el=>
  /next|下一页/i.test((el.getAttribute('aria-label')||'')+' '+(el.getAttribute('title')||'')+' '+text(el)));
 target=pager||(rows.length&&rows[rows.length-1].cells[index.raw_amount])||
  (root&&Array.from(root.querySelectorAll('*')).filter(displayed).find(el=>/^(no\s+(data|records?|results?)(\s+found)?|暂无数据|没有数据)$/i.test(text(el))));
}
if(target)target.scrollIntoView({block:'center',inline:'center',behavior:'instant'});
const visibleFields={};if(targetRow)for(const [name,i] of Object.entries(index)){
 const cell=targetRow.cells[i];if(cell&&fullyShown(cell))visibleFields[name]=text(cell);}
let targetVisible=target&&fullyShown(target);
if(target&&target.tagName==='INPUT'){
 const r=target.getBoundingClientRect(),c=clipRect(target),hit=document.elementFromPoint((r.left+r.right)/2,(r.top+r.bottom)/2);
 targetVisible=r.left>=c.left&&r.right<=c.right&&r.top>=c.top&&r.bottom<=c.bottom&&(hit===target||target.contains(hit));
}
return {root_found:!!root,keys:rows.map(row=>row.key),window_signature:rows.map(row=>text(row.el)).join('||'),
 page_signature:JSON.stringify({table:root?text(root):'',dates:nodes.filter(el=>el.tagName==='INPUT'&&/^\d{4}-\d{2}-\d{2}$/.test(norm(el.value))).map(el=>el.value),
  selected:nodes.filter(el=>el.matches('input:checked,[aria-checked="true"],[aria-selected="true"]')).map(el=>[text(el),el.getAttribute('aria-label')||'',el.getAttribute('value')||''])}),
 visible_fields:visibleFields,target_found:!!target,target_visible:!!targetVisible,
 password_visible:nodes.some(el=>el.matches('input[type="password"]')&&el.value),
 selected_row_count:matching.length,location:location.origin+location.pathname};
"""


class WithdrawalEvidenceRecorder:
    def __init__(self, driver: Any, store_dir: str | Path, *, store_id: str,
                 store_name: str, country: str, start_date: str, end_date: str):
        self.driver = driver
        self.store_dir = Path(store_dir)
        self.directory = self.store_dir / "screenshots"
        self.directory.mkdir(parents=True, exist_ok=True)
        if country not in CURRENCIES or not str(store_id).strip():
            raise EvidenceCaptureError("截图证据缺少稳定店铺身份或国家")
        self.scope = {"store_id": str(store_id), "store_name": store_name, "country": country,
                      "start_date": start_date, "end_date": end_date,
                      "month": start_date[:7], "currency": CURRENCIES[country]}
        self.token = uuid.uuid4().hex
        self.screenshots: list[dict[str, Any]] = []
        self.coverage: dict[str, set[str]] = {}
        self.failures: list[str] = []
        self.phases: set[str] = set()
        self.manifest_path = self.store_dir / "evidence-manifest.json"
        self._checkpoint()

    def _checkpoint(self):
        """Persist partial evidence too, so interruption cannot imply success."""
        payload = {"schema_version": 1, "scope": self.scope, "complete": False,
                   "screenshots": self.screenshots, "failures": self.failures,
                   "phases": sorted(self.phases)}
        self.manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _view(self, operation="state", source_key="", field=""):
        state = self.driver.execute_script(_VIEW_SCRIPT, operation, self.token, source_key, field,
                                           self.scope["start_date"], self.scope["end_date"])
        if not isinstance(state, dict) or state.get("error"):
            raise EvidenceCaptureError("无法核验来源页面截图视口")
        if state.get("password_visible"):
            raise EvidenceCaptureError("页面含已填写密码，未保存敏感画面")
        return state

    def _save(self, label: str, *, source_key="", identity="", page_index=0,
              segment_index=0, fields: dict[str, str] | None = None, phase=""):
        before = self._view(source_key=source_key)
        path = self.directory / f"{len(self.screenshots) + 1:04d}-{label}.png"
        if self.driver.save_screenshot(str(path)) is False:
            raise EvidenceCaptureError("WebDriver 未能保存来源截图")
        info = _png_info(path)
        after = self._view(source_key=source_key)
        if (before.get("window_signature"), before.get("page_signature"), before.get("location"), before.get("visible_fields")) != (
            after.get("window_signature"), after.get("page_signature"), after.get("location"), after.get("visible_fields")
        ):
            raise EvidenceCaptureError("来源截图前后窗口发生变化，已停止登记")
        actual = before.get("visible_fields") or {}
        if fields and any(actual.get(name) != value for name, value in fields.items()):
            raise EvidenceCaptureError("来源截图字段未在真实视口完整显示")
        entry = {"path": path.relative_to(self.store_dir).as_posix(), **info,
                 "captured_at": datetime.now(timezone.utc).isoformat(), "phase": phase,
                 "page_index": page_index, "segment_index": segment_index,
                 "window_sha256": hashlib.sha256(str(before.get("window_signature", "")).encode()).hexdigest(),
                 "source_url": before.get("location", ""), "record_identity": identity,
                 "fields": sorted(fields or {})}
        self.screenshots.append(entry)
        if identity and fields:
            self.coverage.setdefault(identity, set()).update(fields)
        self._checkpoint()
        return entry

    def _settled_row(self, source_key, field, expected):
        """Scrolling may schedule virtual rendering after execute_script returns."""
        stop = time.monotonic() + 3
        previous = None
        while True:
            state = self._view(source_key=source_key)
            signature = (state.get("page_signature"), state.get("window_signature"),
                         state.get("visible_fields"))
            if (state.get("selected_row_count") == 1
                    and (state.get("visible_fields") or {}).get(field) == expected
                    and signature == previous):
                return state
            if time.monotonic() >= stop:
                raise EvidenceCaptureError(f"流水 {field} 被截断或不在稳定视口，需展开后重新采集")
            previous = signature
            time.sleep(0.05)

    def __call__(self, *, phase: str, driver: Any, country: str, snapshot=None,
                 page_index=0, segment_index=0, metadata=None):
        try:
            if driver is not self.driver or country != self.scope["country"]:
                raise EvidenceCaptureError("截图与采集的店铺会话或国家不一致")
            if phase == "window":
                self._capture_window(snapshot or {}, page_index, segment_index)
            elif phase == "query":
                self._capture_query()
            elif phase == "empty":
                state = self._view("empty")
                if not state.get("target_visible"):
                    raise EvidenceCaptureError("未能在截图视口确认空数据提示")
                self._save("empty", phase="empty")
                self.phases.add("empty")
            elif phase == "final":
                if not (metadata or {}).get("complete"):
                    raise EvidenceCaptureError("采集尚未完整，不能保存完成凭证")
                if not self._view("final").get("target_visible"):
                    raise EvidenceCaptureError("最终结果区域未完整显示")
                self._save("final", page_index=page_index, phase="final")
                self.phases.add("final")
            else:
                self.capture_diagnostic("采集未完成")
        except Exception as exc:
            reason = str(exc) if isinstance(exc, EvidenceCaptureError) else f"截图留证失败：{type(exc).__name__}"
            self.failures.append(reason)
            self._checkpoint()
            raise EvidenceCaptureError(reason) from exc

    def _capture_query(self):
        # Use the owning runtime's independent selected-state and submitted-date
        # checks, then additionally prove these controls are in the image.
        from implement.lazada import lazada_balance_withdrawal as withdrawal
        if not withdrawal._is_expected_lazada_country_page(self.driver, "提现截图"):
            raise EvidenceCaptureError("来源截图站点不符")
        if not withdrawal._is_withdrawal_filter_selected(self.driver):
            raise EvidenceCaptureError("来源截图未确认 Withdrawal 筛选")
        if not withdrawal._verify_balance_date_range(self.driver, self.scope["start_date"], self.scope["end_date"]):
            raise EvidenceCaptureError("来源截图统计日期不符")
        withdrawal.position_balance_transactions_for_evidence_screenshot(self.driver)
        for value in (self.scope["start_date"], self.scope["end_date"]):
            if not self._view("query-date", field=value).get("target_visible"):
                raise EvidenceCaptureError("来源截图中统计日期未完整显示")
            self._save("query-date", phase="query")
        if not self._view("query-filter").get("target_visible"):
            raise EvidenceCaptureError("来源截图中 Withdrawal 筛选未显示")
        self._save("query-filter", phase="query")
        if not withdrawal._is_withdrawal_filter_selected(self.driver) or not withdrawal._verify_balance_date_range(
            self.driver, self.scope["start_date"], self.scope["end_date"]
        ):
            raise EvidenceCaptureError("查询截图期间筛选条件发生变化")
        self.phases.add("query")

    def _capture_window(self, snapshot, page_index, segment_index):
        records = snapshot.get("records") or []
        if not records:
            return
        before = self._view("begin")
        try:
            if sorted(before.get("keys", [])) != sorted(snapshot.get("candidate_keys", [])):
                raise EvidenceCaptureError("截图窗口与已解析流水不一致")
            for record in records:
                identity = record_identity(record)
                source_key = str(record.get("_source_key") or "")
                if not source_key:
                    raise EvidenceCaptureError("流水缺少可追溯的页面来源标识")
                for field in _required_fields(record):
                    if field in self.coverage.get(identity, set()):
                        continue
                    self._view("position", source_key, field)
                    expected = _text(record.get(field))
                    state = self._settled_row(source_key, field, expected)
                    # A scroll can replace virtual DOM rows. We only associate
                    # this image with a uniquely matching live source row.
                    if state.get("selected_row_count") != 1:
                        raise EvidenceCaptureError("滚动后未找到唯一对应流水，不能关联截图")
                    visible = state.get("visible_fields") or {}
                    if not expected or visible.get(field) != expected:
                        raise EvidenceCaptureError(f"流水 {field} 被截断或不在视口，需展开后重新采集")
                    covered = {name: _text(record.get(name)) for name in REQUIRED_FIELDS
                               if _text(record.get(name)) and visible.get(name) == _text(record.get(name))}
                    self._save(f"page-{page_index:03d}-segment-{segment_index:03d}",
                               source_key=source_key, identity=identity, fields=covered,
                               page_index=page_index, segment_index=segment_index, phase="window")
        finally:
            self._view("restore")
            stop = time.monotonic() + 3
            while True:
                restored = self._view()
                if (restored.get("keys"), restored.get("window_signature")) == (
                    before.get("keys"), before.get("window_signature")
                ):
                    break
                if time.monotonic() >= stop:
                    raise EvidenceCaptureError("截图后未能恢复原流水窗口，已停止采集")
                time.sleep(0.1)

    def capture_diagnostic(self, reason: str):
        self.failures.append(_text(reason))
        self._checkpoint()
        try:
            return self._save("diagnostic", phase="diagnostic")
        except Exception:
            # Diagnostic capture cannot upgrade failure to success or expose a
            # filled login form just to manufacture an error screenshot.
            return None

    def capture_page_context(self):
        """Keep the original page header in addition to scrolled transaction rows.

        The verified merchant ID remains in scope: some seller pages do not
        display an ID or the Ziniao configuration name in the page itself.
        """
        self.driver.execute_script("window.scrollTo({top:0,left:0,behavior:'instant'});")
        self._view()
        return self._save("page-context", phase="context")

    def finalize(self, collection: dict[str, Any]) -> dict[str, Any]:
        records = list(collection.get("transaction_records") or collection.get("records") or [])
        payload = {"schema_version": 1, "scope": self.scope, "complete": False,
                   "collection_outcome": collection.get("outcome") or collection.get("collection_outcome"),
                   "collection_complete": bool(collection.get("collection_complete")),
                   "empty_confirmed": bool(collection.get("empty_confirmed")),
                   "amount": str(collection.get("amount", "")), "currency": collection.get("currency"),
                   "record_count": collection.get("record_count"), "records": records,
                   "screenshots": self.screenshots, "phases": sorted(self.phases),
                   "failures": self.failures, "created_at": datetime.now(timezone.utc).isoformat()}
        self.manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        _validate(payload, self.store_dir, require_complete=False)
        payload["complete"] = True
        self.manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {**payload, "manifest_path": str(self.manifest_path), "evidence_dir": str(self.directory)}


def _validate(payload: dict[str, Any], root: Path, *, require_complete=True):
    if payload.get("failures") or not payload.get("collection_complete"):
        raise EvidenceCaptureError("采集或截图证据未完整")
    if require_complete and payload.get("complete") is not True:
        raise EvidenceCaptureError("来源凭证尚未完成校验")
    scope = payload.get("scope") or {}
    if not scope.get("store_id") or payload.get("currency") != CURRENCIES.get(scope.get("country")):
        raise EvidenceCaptureError("来源凭证身份或币种不一致")
    entries = payload.get("screenshots") or []
    phases = {entry.get("phase") for entry in entries}
    if not {"query", "final"}.issubset(phases):
        raise EvidenceCaptureError("缺少查询条件或最终状态截图")
    coverage: dict[str, set[str]] = {}
    for entry in entries:
        path = (root / str(entry.get("path", ""))).resolve()
        if not path.is_relative_to(root.resolve()):
            raise EvidenceCaptureError("来源截图路径越界")
        actual = _png_info(path)
        if any(entry.get(key) != actual[key] for key in ("size", "sha256", "width", "height")):
            raise EvidenceCaptureError("来源截图被改动或哈希不一致")
        if entry.get("phase") == "window":
            coverage.setdefault(str(entry.get("record_identity", "")), set()).update(entry.get("fields") or [])
    records = payload.get("records") or []
    if len(records) != payload.get("record_count"):
        raise EvidenceCaptureError("来源凭证流水数量不一致")
    identities = [record_identity(record) for record in records]
    if len(set(identities)) != len(identities):
        raise EvidenceCaptureError("来源凭证出现重复流水身份")
    for record, identity in zip(records, identities):
        if not set(_required_fields(record)).issubset(coverage.get(identity, set())):
            raise EvidenceCaptureError("存在没有完整截图覆盖的流水")
    try:
        total = sum((Decimal(str(record["amount_abs"]).replace(",", "")) for record in records), Decimal(0))
        amount = Decimal(str(payload.get("amount", "")).replace(",", ""))
    except (KeyError, InvalidOperation, ValueError) as exc:
        raise EvidenceCaptureError("来源凭证金额无效") from exc
    if not total.is_finite() or not amount.is_finite() or total != amount:
        raise EvidenceCaptureError("来源凭证逐笔合计与登记金额不一致")
    outcome = payload.get("collection_outcome")
    if outcome == "confirmed_empty":
        if records or amount != 0 or not payload.get("empty_confirmed") or "empty" not in phases:
            raise EvidenceCaptureError("零金额缺少已确认空态截图")
    elif outcome != "complete" or not records or amount <= 0:
        raise EvidenceCaptureError("来源凭证没有完整提现结果")
    return payload


def validate_evidence_manifest(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    return _validate(payload, source.parent)
