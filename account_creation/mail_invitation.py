"""按主题查找邀请邮件，验证正文入口后打开个人资料创建页。"""
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout
from shared.browser_control import bounded_browser_call


class InvitationMailError(RuntimeError):
    """脱敏原因，不附带邮件内容、地址或邀请 token。"""


SUBJECT_PATTERN = re.compile(r"\binvited to create (?:a |a new )?user profile\b", re.I)
MAIL_LIST = r"""() => {
    const env = window.rcmail && window.rcmail.env || {};
    return {current:Number(env.current_page)||1, pages:Math.max(1,Number(env.pagecount)||1),
        busy:!!(window.rcmail && window.rcmail.busy), mailbox:env.mailbox||'INBOX',
        rows:[...document.querySelectorAll('#messagelist tbody tr.message')].map(row => {
            const a=row.querySelector('span.subject a[href], td.subject a[href]');
            return {subject:a ? (a.getAttribute('title')||a.textContent) : '', href:a ? a.href : ''};
        })};
}"""


def _normalize(text):
    return ' '.join(text.split()).casefold()


def _is_mail_url(url):
    try:
        p = urlsplit(url)
        return p.scheme == 'https' and p.hostname == 'webmail.fatjie.com' and p.port in (None, 443)
    except ValueError:
        return False


def _invitation_url(url):
    try:
        p = urlsplit(url)
        query = parse_qs(p.query)
        return (p.scheme == 'https' and p.hostname in {'www.facebook.com', 'facebook.com'}
                and p.port in (None, 443) and p.username is None and p.password is None
                and p.path.rstrip('/') == '/chinabusinesses/userprofile'
                and len(query.get('token', [])) == 1 and bool(query['token'][0].strip())
                and len(query.get('id', [])) == 1 and bool(query['id'][0].strip()))
    except ValueError:
        return False


def _list_page(page, number, timeout_ms):
    meta = page.evaluate(MAIL_LIST)
    if meta['current'] != number or meta['mailbox'] != 'INBOX':
        available = page.evaluate("""n => {
            const rc=window.rcmail;
            if (!rc || typeof rc.list_mailbox !== 'function') return false;
            rc.env.current_page=n; rc.list_mailbox('INBOX',n); return true;
        }""", number)
        if not available:
            raise InvitationMailError('无法切换收件箱分页，请手动核对邮箱页面')
    page.wait_for_function("""n => {
        const rc=window.rcmail;
        return document.querySelector('#messagelist') && (!rc || !rc.busy) &&
            (!rc || !rc.env.current_page || Number(rc.env.current_page)===n) &&
            (!rc || !rc.env.mailbox || rc.env.mailbox==='INBOX');
    }""", arg=number, timeout=timeout_ms)
    return page.evaluate(MAIL_LIST)


def _choose_mail(page, target_business, timeout_ms, max_pages):
    page.locator('#messagelist').wait_for(state='visible', timeout=timeout_ms)
    first = _list_page(page, 1, timeout_ms)
    total = first['pages']
    if total > max_pages:
        raise InvitationMailError('收件箱页数超过扫描上限，请缩小范围后再核对')
    candidates, seen = [], set()
    for number in range(1, total + 1):
        meta = first if number == 1 else _list_page(page, number, timeout_ms)
        if meta['pages'] != total:
            raise InvitationMailError('扫描期间邮件分页发生变化，请重新核对')
        for row in meta['rows']:
            subject = _normalize(row['subject'])
            match = SUBJECT_PATTERN.search(subject)
            if not match:
                continue
            if target_business is not None and subject[match.end():].strip() != 'by ' + _normalize(target_business):
                continue
            if not _is_mail_url(row['href']):
                raise InvitationMailError('邀请邮件的打开地址不是指定邮箱网站')
            params = parse_qs(urlsplit(row['href']).query)
            uid = params.get('_uid', [''])[0]
            if not uid or params.get('_task') != ['mail']:
                raise InvitationMailError('邀请邮件没有有效的动态标识，请手动核对')
            if uid not in seen:
                candidates.append({**row, 'page':number, 'uid':uid})
                seen.add(uid)
    if not candidates:
        raise InvitationMailError('收件箱中未找到符合主题条件的个人资料创建邀请')
    if len(candidates) != 1:
        raise InvitationMailError('找到多封符合条件的邀请，请指定业务名称或手动核对')
    candidate = candidates[0]
    _list_page(page, candidate['page'], timeout_ms)
    rows = page.locator('#messagelist tbody tr.message')
    for index in range(rows.count()):
        row = rows.nth(index)
        href = row.locator('span.subject a[href], td.subject a[href]').first.get_attribute('href') or ''
        if parse_qs(urlsplit(href).query).get('_uid') == [candidate['uid']]:
            row.locator('td.subject').first.click(timeout=timeout_ms)
            return candidate['uid']
    raise InvitationMailError('邮件列表已变化，未点击邀请，请重新核对')


BODY_LINKS = r"""uid => {
    const env=window.rcmail && window.rcmail.env || {};
    const urlUid=new URL(location.href).searchParams.get('_uid');
    const current=urlUid||String(env.uid||'');
    if (current!==uid) return null;
    const container=document.querySelector('#messagebody');
    if (!container && !urlUid) return null;
    const body=container||document.body;
    const text=body.textContent.replace(/\s+/g,' ').toLowerCase();
    if (!/create (?:a |a new )?user profile/.test(text)) return null;
    return [...body.querySelectorAll('a[href]')].map((a,index) => ({index,href:a.href,
        text:a.textContent.replace(/\s+/g,' ').trim(),visible:!!a.getClientRects().length,
        inBody:!!document.querySelector('#messagebody')}));
}"""


def _get_started_link(page, uid, timeout_ms):
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        matches = []
        for frame in page.frames:
            if not _is_mail_url(frame.url):
                continue
            try:
                links = bounded_browser_call(frame, 'evaluate', BODY_LINKS, uid, timeout=3)
            except PlaywrightError:
                continue
            for link in links or []:
                if link['visible'] and _normalize(link['text']) == 'get started' and _invitation_url(link['href']):
                    scope = frame.locator('#messagebody' if link['inBody'] else 'body')
                    matches.append((link['href'],scope.locator('a[href]').nth(link['index'])))
        targets = {href for href,_ in matches}
        if len(targets) > 1:
            raise InvitationMailError('正文包含多个不同的创建入口，请手动核对')
        if len(targets) == 1:
            return matches[0][1]
        page.wait_for_timeout(100)
    raise InvitationMailError('未找到匹配本封邮件的有效 Get started 入口，请核对正文')


def open_profile_invitation(page, *, target_business=None, timeout_ms=30000, max_pages=20):
    """打开唯一邀请并点击一次入口，保留新页；不填写或提交注册。"""
    if target_business is not None and (not isinstance(target_business,str) or not target_business.strip()):
        raise InvitationMailError('业务名称必须为非空字符串')
    try:
        if not _is_mail_url(page.url):
            raise InvitationMailError('当前页面不是指定邮箱网站')
        uid = _choose_mail(page,target_business,timeout_ms,max_pages)
        link = _get_started_link(page,uid,timeout_ms)
        opened = []
        capture = lambda new_page: opened.append(new_page)
        page.context.on('page',capture)
        try:
            link.click(timeout=timeout_ms)
            deadline = time.monotonic() + timeout_ms / 1000
            while not opened and not _invitation_url(page.url) and time.monotonic() < deadline:
                page.wait_for_timeout(100)
            target = opened[0] if opened else page
            target.wait_for_load_state('domcontentloaded',timeout=timeout_ms)
            if not _invitation_url(target.url):
                raise InvitationMailError('创建入口未到达预期页面，可能已失效或需要额外登录，请手动核对')
            target.wait_for_function("""() => {
                const text=document.body.innerText;
                return /create (?:new |a new )?user profile|创建.{0,12}个人资料/i.test(text) &&
                    [...document.querySelectorAll('input[type=password]')].some(e=>!!e.getClientRects().length);
            }""",timeout=timeout_ms)
            bounded_browser_call(target,'bring_to_front',timeout=5)
            return target
        finally:
            page.context.remove_listener('page',capture)
    except PlaywrightTimeout:
        raise InvitationMailError('邮件或创建页面加载超时，页面已保留，请核对后手动继续') from None
    except PlaywrightError:
        raise InvitationMailError('邮件页面操作失败，页面已保留，请手动核对') from None
