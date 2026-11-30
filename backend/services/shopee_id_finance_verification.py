"""Shared, read-only observation of Shopee Indonesia finance verification controls."""

FINANCE_PASSWORD_STATE_JS = r"""
function readFinanceVerification(selectorFor) {
  const visible = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const modalSelector = '[role="dialog"],[aria-modal="true"],dialog,.eds-modal,.eds-dialog';
  const inputs = [...document.querySelectorAll('input[type="password"]')].filter(visible);
  const input = inputs.length === 1 ? inputs[0] : null;
  const prompt = 'To protect your account safety, please enter your Login Password for verification.';
  const pageRegions = 'nav,main,[role="navigation"],[role="main"],[role="banner"],table,[role="grid"]';
  const securityForm = input?.form?.closest('.shopee-security-session') ? input.form : null;
  let scopeFound = false;
  let financePromptFound = false;
  const exactLabel = label => /^(verify|verifikasi)$/i.test(norm(label));
  const isVerify = el => {
    if (!visible(el)) return false;
    const ownLabel = el.matches('input[type="submit"]') ? el.value : el.innerText;
    if (norm(ownLabel)) return exactLabel(ownLabel);
    const namedBy = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
      .map(id => document.getElementById(id)?.textContent || '').join(' ');
    return exactLabel(namedBy || el.getAttribute('aria-label'));
  };
  let buttons = [];
  // A portal can put its footer next to the password form without dialog roles.
  // In that case require the observed finance prompt inside the same local subtree.
  for (let scope = input?.parentElement; scope && scope !== document.body && scope !== document.documentElement;
       scope = scope.parentElement) {
    if (scope.matches(pageRegions) || [...scope.querySelectorAll(pageRegions)].some(visible)) break;
    const hasPrompt = norm(scope.innerText).includes(prompt);
    if (scope !== securityForm && !scope.matches(modalSelector) && !hasPrompt) continue;
    scopeFound = true;
    buttons = [...scope.querySelectorAll('button,[role="button"],input[type="submit"]')].filter(el => {
      const owner = el.closest(modalSelector);
      return (!owner || owner.contains(input)) && isVerify(el);
    });
    if (buttons.length) {
      financePromptFound = hasPrompt || scope === securityForm;
      break;
    }
  }
  const button = buttons.length === 1 ? buttons[0] : null;
  const disabled = !button || Boolean(button.closest(
    ':disabled,[disabled],[aria-disabled="true"],[inert],.disabled,.is-disabled,.eds-button--disabled'));
  const dialogs = [...document.querySelectorAll(modalSelector)].filter(visible);
  const challenge = [...document.querySelectorAll('iframe[src*="captcha"],input[autocomplete="one-time-code"]')]
    .some(visible) || dialogs.some(el => !el.querySelector('input[type="password"]') &&
      /captcha|验证码|安全验证|滑块|\botp\b|verification\s*code|kode\s*verifikasi|verifikasi\s*keamanan/i.test(el.innerText));
  // Autofill implementations may mark the field before exposing a nonempty value.
  // Only the boolean state leaves this DOM evaluation.
  const autofilled = input && [':autofill', ':-webkit-autofill'].some(selector => {
    try { return input.matches(selector); } catch { return false; }
  });
  // ZiNiao can hide the native placeholder without matching :autofill. With
  // no actual placeholder, :placeholder-shown is false even for an empty input.
  let placeholderFilled;
  if (button && financePromptFound && input.placeholder.trim()) {
    try { placeholderFilled = !input.matches(':placeholder-shown'); } catch { /* unsupported */ }
  }
  return {button, challenge, snapshot: {
    password_visible: inputs.length > 0, password_count: inputs.length,
    password_filled: Boolean(input && (autofilled || (placeholderFilled ?? Boolean(input.value.length)))),
    scope_found: scopeFound,
    verify_count: buttons.length, verify_disabled: disabled,
    verify_selector: button && selectorFor ? selectorFor(button) : '',
  }};
}
"""

VERIFY_CLICK_GUARD_JS = FINANCE_PASSWORD_STATE_JS + r"""
if (location.origin !== 'https://seller.shopee.co.id') return false;
const path = location.pathname.replace(/\/$/, '');
const onReportsPage = path === '/portal/settings/shop/reports' &&
  new URLSearchParams(location.search).getAll('type').join(',') === 'ps_reports_income';
if (!onReportsPage && !['/portal/settings/shop/reports/income','/portal/finance/income',
  '/portal/finance/income/invoice'].includes(path)) return false;
const verification = readFinanceVerification();
return !verification.challenge && verification.button === arguments[0] &&
  verification.snapshot.password_filled && !verification.snapshot.verify_disabled;
"""
