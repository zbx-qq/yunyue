"""Capture known creation refusals and the associated inline name rejection."""
from contextlib import contextmanager
from uuid import uuid4

from account_creation.profile_home import _facebook_page
from urllib.parse import urlsplit
from account_creation.page_submit_fallback import EXHAUSTED_REASON


NAME_RESTRICTION = 'generic_location_name'
DUPLICATE_NAME_RESTRICTION = 'already_managed_page_name'
NAME_RESTRICTIONS = {NAME_RESTRICTION, DUPLICATE_NAME_RESTRICTION}
PLATFORM_RESTRICTIONS = {'account_too_new', 'too_many_pages'} | NAME_RESTRICTIONS
RESTRICTIONS = PLATFORM_RESTRICTIONS | {EXHAUSTED_REASON}
UNAVAILABLE = '无法创建主页'

_INSTALL = r'''({key, initial}) => {
    const messages = new Map([
      ['Your account is too new to create a Page. Please try again in one hour.', 'account_too_new'],
      ['Account too new to create a Page: Your account is too new to create a Page. Please try again in one hour.', 'account_too_new'],
      ['Cannot Create Page: You have attempted to create too many Pages recently. Please try again in a few minutes.', 'too_many_pages'],
      ['Cannot create Page: You have made too many attempts to create a Page recently. Please try again later.', 'too_many_pages']
    ]);
    const state = {reason: null, error: null, clicked: false, armed: initial};
    state.onClick = event => {
      if (!state.armed || !event.isTrusted) return;
      const button = event.target.closest?.('button,[role="button"]');
      if (button?.closest('[role="main"][aria-label="Page creation form"]') &&
          ['Create Page','Create a Page'].includes(
            (button.getAttribute('aria-label') || button.textContent).replace(/\s+/g,' ').trim())) {
        state.clicked = true;
      }
    };
    document.addEventListener('click',state.onClick,true);
    const scan = (root = document) => {
      if (state.reason) return;
      // This validation can disable Create Page before a submit is possible.
      // Require the error to describe the invalid name input in the actual form.
      const visible = e => e && !e.closest('[aria-hidden="true"],[hidden]') &&
        e.getClientRects().length && getComputedStyle(e).visibility === 'visible';
      const forms = [...document.querySelectorAll('[role="main"][aria-label="Page creation form"]')].filter(visible);
      if (forms.length === 1) {
        const inputs = [...forms[0].querySelectorAll('input[type="text"][aria-invalid="true"]')]
          .filter(e => visible(e) && /^Page name(?: \(required\))?$/.test(
            (e.closest('label')?.textContent || '').replace(/\s+/g,' ').trim()));
        if (inputs.length === 1) {
          const ids = (inputs[0].getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
          const descriptions = ids.map(id => document.getElementById(id)).filter(e =>
            visible(e) && forms[0].contains(e));
          for (const description of descriptions) {
            const text = description.textContent.replace(/\s+/g,' ').trim();
            let reason = null;
            if (/^Pages with generic location names are not allowed\. The name you have chosen is too similar to .+\.$/.test(text)) {
              reason = 'generic_location_name';
            } else {
              const duplicate = /^It looks like you already manage a Page named (.+)\. Please choose a different name\.$/.exec(text);
              if (duplicate && duplicate[1] === inputs[0].value.replace(/\s+/g,' ').trim()) {
                reason = 'already_managed_page_name';
              }
            }
            if (reason) {
              state.reason = state.error = reason;
              return;
            }
          }
        }
      }
      if (!state.armed) return;
      const candidates = [...(root.matches?.('span,[role="alert"]') ? [root] : []),
        ...root.querySelectorAll('span,[role="alert"]')];
      for (const node of candidates) {
        if (node.closest('[aria-hidden="true"],[hidden]') || !node.getClientRects().length) continue;
        const style = getComputedStyle(node);
        if (style.visibility !== 'visible' || style.display === 'none') continue;
        const text = node.textContent.replace(/\s+/g, ' ').trim();
        const reason = messages.get(text);
        if (reason) { state.reason = reason; state.error ||= reason; break; }
        if (/^(?:Cannot Create Page|Error creating (?:your )?Page)\s*:/i.test(text) ||
            /^(?:There was an error|An error occurred).*creat.*Page/i.test(text) ||
            /^Something went wrong(?:[.!:\s]|$)/i.test(text)) {
          state.error ||= 'creation_error';
        }
      }
    };
    state.scan = scan;
    state.observer = new MutationObserver(records => {
      for (const record of records) {
        if (record.type === 'childList') {
          for (const node of record.addedNodes) if (node.nodeType === 1) scan(node);
          if (record.target.nodeType === 1 && record.target.matches('span,[role="alert"]')) scan(record.target);
        } else {
          const root = record.target.nodeType === 1 ? record.target : record.target.parentElement;
          if (root) scan(root);
        }
      }
    });
    state.observer.observe(document.documentElement, {subtree:true,childList:true,characterData:true,
      attributes:true,attributeFilter:['hidden','aria-hidden','style','class','aria-invalid','aria-describedby']});
    window[key] = state;
    scan();
}'''


class RefusalWatch:
    def __init__(self, page, *, recovering):
        self.page, self.key = page, '_yunyue_page_refusal_' + uuid4().hex
        page.evaluate(_INSTALL, {'key': self.key, 'initial': recovering})

    def arm(self):
        self.page.evaluate('key=>{const s=window[key];s.armed=true;s.scan()}', self.key)

    def reason(self):
        if not _facebook_page(self.page.url) or urlsplit(self.page.url).path.rstrip('/') != '/pages/creation':
            return None
        reason = self.page.evaluate('key=>window[key]?.reason || null', self.key)
        return reason if reason in PLATFORM_RESTRICTIONS else None

    def snapshot(self):
        """不返回文本；导航或控制丢失必须标为unknown，不能推断未点击。"""
        try:
            data = self.page.evaluate('''key=>{
                const s=window[key];return s?{delivery:s.clicked?'observed':'not_observed',error:s.error,restriction:s.reason}:null;
            }''', self.key)
            if isinstance(data, dict) and data.get('delivery') in {'observed', 'not_observed'}:
                error = data.get('error')
                on_form = (_facebook_page(self.page.url)
                           and urlsplit(self.page.url).path.rstrip('/') == '/pages/creation')
                return {'delivery': data['delivery'],
                        'error': error if on_form and error in PLATFORM_RESTRICTIONS | {'creation_error'} else None,
                        'restriction': data.get('restriction') if on_form and data.get('restriction') in PLATFORM_RESTRICTIONS else None}
        except Exception:
            pass
        return {'delivery': 'unknown', 'error': None, 'restriction': None}

    def wait(self, timeout_ms):
        self.page.wait_for_function('''key => window[key]?.reason ||
            Array.from(document.querySelectorAll('[role="main"][aria-label="Page creation form"] *'))
              .some(e=>e.getClientRects().length && e.textContent.trim()==='Step 1 of 5')''',
            arg=self.key, timeout=timeout_ms)

    def close(self):
        try:
            self.page.evaluate('''key=>{
                const s=window[key];s?.observer.disconnect();
                if(s)document.removeEventListener('click',s.onClick,true);delete window[key];
            }''', self.key)
        except Exception:
            pass  # A lost page never permits another submit.


@contextmanager
def watch_refusal(page, *, recovering=False):
    watch = RefusalWatch(page, recovering=recovering)
    try:
        yield watch
    finally:
        watch.close()
