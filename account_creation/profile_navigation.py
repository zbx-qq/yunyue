"""Known Facebook account button labels and strictly validated own-profile links."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from account_creation.two_factor_dom import active_elements

PROFILE_BUTTON_NAME = re.compile(r'^(?:Your profile|Account, your profile)$')
LEGACY_LINKS = ('a[href="/me/"],a[href="https://www.facebook.com/me/"],'
                'a[href="https://facebook.com/me/"]')
PROFILE_LINKS = (LEGACY_LINKS + ',a[href^="/profile.php?"],'
                 'a[href^="https://www.facebook.com/profile.php?"],'
                 'a[href^="https://facebook.com/profile.php?"]')


def profile_button(page):
    # Do not match the nested SVG/image labelled Your profile or unrelated account buttons.
    return active_elements(page.get_by_role('button', name=PROFILE_BUTTON_NAME))


def profile_menu(page):
    legacy = page.get_by_role('dialog', name='Your profile', exact=True)
    # New menu labels may inherit Account. Require the actual account-menu controls
    # and a local profile link rather than accepting arbitrary visible dialogs.
    name = re.compile(r'^(?:Account|Account, your profile)$')
    menus = page.get_by_role('dialog', name=name).or_(page.get_by_role('menu', name=name))
    known = menus.filter(has=active_elements(page.locator(PROFILE_LINKS))).filter(
        has=active_elements(page.get_by_role('button', name=re.compile(r'^(?:Settings & privacy|See all profiles)$'))))
    return active_elements(legacy.or_(known))


def shortcuts_profile_links(page):
    return active_elements(page.get_by_role('navigation', name='Shortcuts', exact=True).locator(PROFILE_LINKS))


def own_profile_links(page, *, scope=None):
    """New numeric profile links are accepted only in a known menu or own Shortcuts nav."""
    if scope is not None:
        return active_elements(scope.locator(PROFILE_LINKS))
    menu = profile_menu(page)
    if menu.count() > 1:
        raise ValueError('Multiple active account menus')
    if menu.count() == 1:
        return active_elements(menu.locator(PROFILE_LINKS))
    legacy = active_elements(page.locator(LEGACY_LINKS))
    if legacy.count():
        return legacy
    # An unscoped feed/profile.php link must never establish the current account's identity.
    # Keep the legacy locator live while hidden/missing, so a delayed /me/ link
    # can satisfy the caller's existing wait without widening numeric-link scope.
    return legacy.or_(shortcuts_profile_links(page))


def valid_own_profile_link(page, link):
    try:
        href = link.get_attribute('href')
        parsed = urlsplit(urljoin(page.url, href or ''))
        if (not href or parsed.scheme != 'https' or parsed.hostname not in {'facebook.com','www.facebook.com'}
                or parsed.port not in (None,443) or parsed.username or parsed.password or parsed.fragment
                or link.get_attribute('target') not in (None,'','_self')):
            return False
        if parsed.path == '/me/' and not parsed.query:
            return True
        values = parse_qs(parsed.query, keep_blank_values=True)
        return (parsed.path == '/profile.php' and set(values) == {'id'} and len(values['id']) == 1
                and re.fullmatch(r'[1-9][0-9]{0,29}', values['id'][0]) is not None)
    except (ValueError, TypeError):
        return False
