"""为没有公开超时参数的 Playwright 控制调用设置截止时间。"""

import asyncio

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright._impl._sync_base import mapping


def bounded_browser_call(target, method, *args, timeout=3, **kwargs):
    # 项目固定 Playwright 版本；在其原有事件循环中等待，不能另开线程调用同步 API。
    async def invoke():
        try:
            return await asyncio.wait_for(
                getattr(target._impl_obj, method)(*args, **kwargs), timeout=timeout)
        except asyncio.TimeoutError:
            # 不附带参数或原始异常，避免日志暴露验证码和备注密钥。
            raise PlaywrightTimeout("浏览器控制操作超过等待期限") from None

    # 与 Playwright 同步 API 一致：等待内部调用后，转换 Page/Handle 等返回对象。
    # evaluate 的普通 JSON 数据及 close/bring_to_front 的 None 保持原有值。
    return mapping.from_maybe_impl(target._sync(invoke()))
