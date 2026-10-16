"""账号中心会保留旧步骤的 DOM；CSS 可见不代表该步骤仍在使用。"""


def active_elements(locator):
    """排除自身或祖先 aria-hidden=true 的节点，并保持可见性和唯一性核对。"""
    return locator.and_(locator.page.locator(
        ':not([aria-hidden="true"]):not([aria-hidden="true"] *)')).filter(visible=True)
