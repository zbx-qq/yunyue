"""AdsPower V1 环境创建与独立 SOCKS5 检测；不打开或修改现有环境。"""
import os
import json
import ipaddress
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

import requests

from account_creation.api_rate_limit import ApiRateLimitError, api_slot


DEFAULT_BASE_URL = "http://local.adspower.net:50325"
CREATE_PATH = "/api/v1/user/create"
IP_LOOKUP_URL = "https://ipwho.is/"


# 临时测试只改下面这一块；这里是 Python 字典，写法类似 JSON，允许中文注释。
# 以后从 Google Sheets 或其他共享表格 API 读取相同字段，交给同一个创建入口。
# 仓库中只保留空值或虚构资料；本机临时填入的真实备注和密码不能提交 Git。
PROFILE_CONFIG = {
    "name": "test",       # 环境名称，在 AdsPower 环境列表里显示
    "group_id": "",     # 分组 ID，填字符串；"0" 表示未分组，不是分组名称
    "remark": "",        # 环境备注，可以暂时填写邮箱资料
    "email_password": "",  # 邮箱登录密码；填写后备注自动组合为 邮箱|邮箱密码，remark 只填邮箱
    "full_name": " ",  # 新账号完整姓名，例如 Vivian Sutherland；英文名在前、姓在后，两个词
    "proxy": {
        "host": "",      # SOCKS5 代理 IP 或域名，只填主机，不带协议和端口
        "port": 443,    # 代理端口，填数字，范围 1 到 65535
        "username": "",  # 代理账号；无需账号密码的代理，两项都留空
        "password": "",  # 代理密码；需要认证时，账号和密码都要填写
    },
}


class ProfileValidationError(ValueError):
    """参数尚未发送，可以修正后重新提交。"""


class ProfileCreationError(RuntimeError):
    """AdsPower 明确返回创建失败。"""


class ProfileCreationUncertain(RuntimeError):
    """请求已发送，不能确认是否创建；调用方不得自动重试。"""


class EnvironmentOpenError(RuntimeError):
    """打开指定环境失败或控制地址不完整；不重启、创建或切换其他环境。"""


class ProxyCheckError(RuntimeError):
    """代理检测未取得有效结果；不触发创建或直连回退。"""


def _text(value, field_name, *, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ProfileValidationError(f"{field_name} 必须为{'可为空的' if allow_empty else '非空'}字符串")
    return value


@dataclass(frozen=True)
class Socks5Proxy:
    host: str
    port: int
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)

    def to_payload(self):
        host = _text(self.host, "代理主机").strip()
        # 接收独立主机字段；完整代理 URL 需由上游解析，避免误填凭据。
        if any(char.isspace() for char in host) or any(char in host for char in "/@?#"):
            raise ProfileValidationError("代理主机格式无效，请单独提供主机和端口")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ProfileValidationError("代理端口必须为 1 到 65535 的整数")
        username = _text(self.username, "代理账号", allow_empty=True)
        password = _text(self.password, "代理密码", allow_empty=True)
        if bool(username) != bool(password):
            raise ProfileValidationError("代理账号和密码须同时提供或同时留空")
        return {
            "proxy_soft": "other", "proxy_type": "socks5",
            "proxy_host": host, "proxy_port": str(self.port),
            "proxy_user": username, "proxy_password": password,
        }


PROFILE_SCREEN_RESOLUTION = "1920_1080"
STARTUP_LAUNCH_ARGS = ("--window-size=1920,1080",)


def _fingerprint_defaults():
    return {
        "automatic_timezone": "1", "language_switch": "1", "webrtc": "disabled",
        "browser_kernel_config": {"type": "chrome", "version": "ua_auto"},
        "random_ua": {"ua_browser": ["chrome"], "ua_system_version": ["Windows 10"]},
        "screen_resolution": PROFILE_SCREEN_RESOLUTION,
    }


@dataclass(frozen=True)
class ProfileSpec:
    proxy: Socks5Proxy = field(repr=False)
    name: str = "new"
    group_id: str = "0"
    remark: str = field(default="", repr=False)

    def to_payload(self):
        name = _text(self.name, "环境名称").strip()
        if len(name) > 100:
            raise ProfileValidationError("环境名称不能超过 100 个字符")
        group_id = _text(self.group_id, "分组 ID").strip()
        if not group_id.isascii() or not group_id.isdecimal():
            raise ProfileValidationError("分组 ID 必须为数字字符串")
        remark = _text(self.remark, "备注", allow_empty=True)
        if not isinstance(self.proxy, Socks5Proxy):
            raise ProfileValidationError("必须提供 SOCKS5 代理配置")
        return {
            "name": name, "group_id": group_id, "remark": remark,
            "user_proxy_config": self.proxy.to_payload(),
            "fingerprint_config": _fingerprint_defaults(),
            # 目前仅创建浏览器环境，尚无平台账号；不导入 cookie 或账号登录信息。
            "repeat_config": [0],
        }


@dataclass(frozen=True)
class CreatedProfile:
    environment_id: str


@dataclass(frozen=True)
class ProxyNetworkResult:
    exit_ip: str
    country: str
    region: str
    city: str
    postal: str
    latitude: float | None
    longitude: float | None
    elapsed_ms: int


def socks5_proxy_from_mapping(proxy):
    if not isinstance(proxy, Mapping):
        raise ProfileValidationError("proxy 必须为代理配置字典")
    if set(proxy) - {"host", "port", "username", "password"}:
        raise ProfileValidationError("代理配置包含不支持的字段，请核对字段名称")
    result = Socks5Proxy(
        host=proxy.get("host", ""), port=proxy.get("port"),
        username=proxy.get("username", ""), password=proxy.get("password", ""),
    )
    result.to_payload()
    return result


def profile_spec_from_mapping(config):
    """将本机配置或表格适配器的标准字段转为已校验的创建参数，不联网。"""
    if not isinstance(config, Mapping):
        raise ProfileValidationError("环境配置必须为字典")
    if set(config) - {"name", "group_id", "remark", "email_password", "full_name", "proxy"}:
        raise ProfileValidationError("环境配置包含不支持的字段，请核对字段名称")
    remark = _text(config.get("remark", ""), "备注", allow_empty=True)
    if "email_password" in config:
        email_password = _text(config["email_password"], "邮箱密码 email_password")
        if not remark.strip() or "|" in remark:
            raise ProfileValidationError("填写 email_password 时，remark 只填邮箱，不能留空或包含 |")
        remark = f"{remark.strip()}|{email_password}"
    spec = ProfileSpec(
        name=config.get("name", "new"), group_id=config.get("group_id", "0"),
        remark=remark,
        proxy=socks5_proxy_from_mapping(config.get("proxy")),
    )
    spec.to_payload()
    return spec


def _proxy_url(proxy):
    if not isinstance(proxy, Socks5Proxy):
        raise ProfileValidationError("必须提供 SOCKS5 代理配置")
    payload = proxy.to_payload()
    host = payload["proxy_host"]
    if ":" in host:
        try:
            host = f"[{ipaddress.IPv6Address(host.strip('[]'))}]"
        except ValueError:
            raise ProfileValidationError("代理主机格式无效，主机和端口须分开填写") from None
    auth = ""
    if proxy.username:
        auth = f"{quote(proxy.username, safe='')}:{quote(proxy.password, safe='')}@"
    # socks5h 在代理端解析目标域名，避免使用本机 DNS；不回退为本机直连。
    return f"socks5h://{auth}{host}:{proxy.port}"


def _location_text(value):
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value if char.isprintable())[:120]


def _coordinate(value, limit):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not -limit <= value <= limit:
        return None
    return float(value)


def check_proxy_network(proxy):
    """通过 SOCKS5 发出一次 HTTPS 查询，返回出口信息；不连接 AdsPower。"""
    proxy_url = _proxy_url(proxy)
    started = time.monotonic()
    try:
        with requests.Session() as session:
            # 屏蔽系统代理、NO_PROXY 和 netrc；整个检测只使用指定代理。
            session.trust_env = False
            response = session.get(
                IP_LOOKUP_URL, proxies={"http": proxy_url, "https": proxy_url},
                timeout=(10, 20), allow_redirects=False, verify=True,
            )
    except requests.exceptions.InvalidSchema:
        raise ProxyCheckError("缺少 SOCKS 支持，请安装 requirements-webhook.txt 中的依赖") from None
    except requests.Timeout:
        raise ProxyCheckError("代理检测超时，可能是代理或查询服务暂时不可用") from None
    except requests.RequestException:
        raise ProxyCheckError("代理检测请求失败，请核对代理地址、端口、认证信息及网络") from None
    if response.status_code == 429:
        raise ProxyCheckError("IP 查询服务限流，请稍后重新检测")
    if response.status_code != 200:
        raise ProxyCheckError("IP 查询服务未返回成功响应，本次未取得检测结果")
    try:
        body = response.json()
    except ValueError:
        raise ProxyCheckError("IP 查询服务响应无法解析，本次未取得检测结果") from None
    if not isinstance(body, dict) or body.get("success") is not True:
        raise ProxyCheckError("IP 查询服务报告查询失败，本次未取得检测结果")
    try:
        exit_ip = str(ipaddress.ip_address(body.get("ip"))) if isinstance(body.get("ip"), str) else ""
        if not exit_ip:
            raise ValueError
    except ValueError:
        raise ProxyCheckError("IP 查询服务未返回有效出口 IP，本次未取得检测结果") from None
    return ProxyNetworkResult(
        exit_ip=exit_ip, country=_location_text(body.get("country")),
        region=_location_text(body.get("region")), city=_location_text(body.get("city")),
        postal=_location_text(body.get("postal")),
        latitude=_coordinate(body.get("latitude"), 90), longitude=_coordinate(body.get("longitude"), 180),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )


def check_network_from_config(config=None):
    """只读取代理字段；与创建参数和 AdsPower 服务状态无关。"""
    config = PROFILE_CONFIG if config is None else config
    if not isinstance(config, Mapping):
        raise ProfileValidationError("环境配置必须为字典")
    return check_proxy_network(socks5_proxy_from_mapping(config.get("proxy")))


class AdsPowerProfileClient:
    def __init__(self, base_url=DEFAULT_BASE_URL, *, api_key=None):
        base_url = _text(base_url, "AdsPower 地址").strip().rstrip("/")
        try:
            parts = urlsplit(base_url)
            port = parts.port
        except ValueError:
            raise ProfileValidationError("AdsPower 地址格式无效") from None
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.path):
            raise ProfileValidationError("AdsPower 地址须为不含凭据和路径的 HTTP 或 HTTPS 地址")
        if port is not None and not 1 <= port <= 65535:
            raise ProfileValidationError("AdsPower 地址端口无效")
        api_key = os.getenv("ADSPOWER_API_KEY", "") if api_key is None else api_key
        _text(api_key, "API 密钥", allow_empty=True)
        if any(char in api_key for char in "\r\n"):
            raise ProfileValidationError("API 密钥格式无效")
        self.base_url = base_url
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def api_slot(self):
        return api_slot(self.base_url)

    def create_profile(self, spec):
        """单次 POST。返回新 ID；含糊结果交由调用方核查，不自动切换 API 版本。"""
        if not isinstance(spec, ProfileSpec):
            raise ProfileValidationError("创建环境须提供 ProfileSpec")
        payload = spec.to_payload()
        try:
            with self.api_slot():
                response = requests.post(
                    self.base_url + CREATE_PATH, json=payload,
                    headers=self._headers, timeout=(10, 60), allow_redirects=False,
                )
        except ApiRateLimitError as exc:
            # 限速槽只在发请求前失败，明确没有创建；允许下次再尝试。
            error = ProfileCreationError(str(exc))
            error.diagnostic = exc.diagnostic
            raise error from None
        except requests.RequestException:
            # 底层异常可能包含凭据；不向上透传异常原文。
            raise ProfileCreationUncertain("创建请求未得到有效响应，请核查 AdsPower 是否已创建环境") from None
        if not 200 <= response.status_code < 300:
            raise ProfileCreationUncertain("创建接口返回异常 HTTP 状态，请核查是否已创建环境")
        try:
            body = response.json()
        except ValueError:
            raise ProfileCreationUncertain("创建接口响应无法解析，请核查是否已创建环境") from None
        if not isinstance(body, dict) or type(body.get("code")) is not int:
            raise ProfileCreationUncertain("创建接口响应格式不完整，请核查是否已创建环境")
        if body["code"] != 0:
            # API 原始 msg 可能回显账号资料，使用固定原因及数值码。
            raise ProfileCreationError(f"AdsPower 拒绝创建环境（code={body['code']}）")
        data = body.get("data")
        environment_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(environment_id, str) or not environment_id.strip():
            raise ProfileCreationUncertain("接口报告创建成功但未返回环境 ID，请核查已创建环境")
        return CreatedProfile(environment_id.strip())

    def start_environment(self, environment_id):
        """调用一次 V1 打开接口并返回 CDP 地址，不打印 API 原文或关闭环境。"""
        if not isinstance(environment_id, str) or not environment_id.strip():
            raise ProfileValidationError("请提供已创建环境的 ID")
        from account_creation.api_diagnostics import ApiDiagnostic
        def failure(reason, *, http=None, code=None):
            diagnostic = ApiDiagnostic('browser_start', reason, http_status=http, api_code=code)
            error = EnvironmentOpenError(diagnostic.describe())
            error.diagnostic = diagnostic
            return error
        try:
            with self.api_slot(), requests.Session() as session:
                session.trust_env = False
                response = session.get(
                    self.base_url + "/api/v1/browser/start",
                    params={"user_id": environment_id.strip(), "ip_tab": 1, "headless": 0,
                            "launch_args": json.dumps(STARTUP_LAUNCH_ARGS)},
                    headers=self._headers, timeout=(10, 60), allow_redirects=False,
                )
            if response.status_code != 200:
                raise failure('authentication' if response.status_code in (401, 403) else 'http_error', http=response.status_code)
            body = response.json()
        except ApiRateLimitError as exc:
            error = EnvironmentOpenError(str(exc))
            error.diagnostic = exc.diagnostic
            raise error from None
        except requests.Timeout:
            raise failure('timeout') from None
        except requests.ConnectionError:
            raise failure('connection') from None
        except requests.RequestException:
            raise failure('transport') from None
        except ValueError:
            raise failure('invalid_json') from None
        if not isinstance(body, dict) or type(body.get("code")) is not int:
            raise failure('invalid_response')
        if body['code'] != 0:
            error = failure('api_rejected', code=body['code'] if abs(body['code']) <= 10**9 else None)
            # Keep the remote response private; classify common startup blockers only.
            message = str(body.get('msg', '')).casefold()
            hints = {
                'kernel': ('kernel', '内核', 'browser core'),
                'download': ('download', '下载'),
                'permission': ('permission', '权限', '授权', 'access denied'),
                'already_open': ('already open', '已打开', '正在使用', 'being used'),
                'parameters': ('parameter', '参数'),
                'synchronization': ('synchron', '同步'),
                'not_found': ('not exist', 'not found', '不存在'),
                'upgrade': ('upgrade', 'update', '升级', '更新'),
                'network': ('network', '网络', 'proxy', '代理'),
                'login': ('login', '登录'),
            }
            error.startup_hints = [kind for kind, terms in hints.items() if any(term in message for term in terms)]
            raise error
        data = body.get("data")
        ws = data.get("ws") if isinstance(data, dict) else None
        endpoint = ws.get("puppeteer") if isinstance(ws, dict) else None
        if not isinstance(endpoint, str):
            raise failure('invalid_response')
        try:
            parsed = urlsplit(endpoint)
            valid = parsed.scheme in {"ws", "wss", "http", "https"} and bool(parsed.hostname)
            parsed.port
        except ValueError:
            valid = False
        if not valid:
            raise failure('invalid_response')
        return endpoint


def create_profile_from_config(config=None, *, base_url=DEFAULT_BASE_URL, api_key=None):
    """明确调用时创建一次；省略 config 使用顶部配置，传入字典供未来表格适配。"""
    spec = profile_spec_from_mapping(PROFILE_CONFIG if config is None else config)
    return AdsPowerProfileClient(base_url, api_key=api_key).create_profile(spec)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description="读取顶部临时配置，校验配置、检测代理或创建 AdsPower 环境")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--create", action="store_true", help="发送一次请求，实际创建环境")
    mode.add_argument("--check-network", action="store_true", help="只检测 SOCKS5 代理和出口 IP，不创建环境")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="AdsPower 本地 API 地址")
    args = parser.parse_args(argv)
    try:
        if args.check_network:
            result = check_network_from_config()
            print("代理连接测试成功")
            print(f"出口 IP：{result.exit_ip}")
            print(f"位置：{result.country or '未知'} / {result.region or '未知'} / {result.city or '未知'}")
            print(f"经纬度：{result.longitude if result.longitude is not None else '未知'}, "
                  f"{result.latitude if result.latitude is not None else '未知'}")
            print(f"邮编：{result.postal or '未知'}")
            print(f"检测耗时：{result.elapsed_ms} 毫秒")
        elif args.create:
            result = create_profile_from_config(base_url=args.base_url)
            print(f"环境创建成功，environment_id={result.environment_id}")
        else:
            profile_spec_from_mapping(PROFILE_CONFIG)
            AdsPowerProfileClient(args.base_url)
            print("配置校验通过。实际创建请加 --create 参数。")
    except ProfileValidationError as exc:
        print(f"配置校验失败：{exc}")
        return 2
    except ProxyCheckError as exc:
        print(f"代理检测未完成：{exc}")
        return 4
    except ProfileCreationUncertain as exc:
        print(f"创建结果需要核查：{exc}。请先核查，避免重复创建。")
        return 3
    except ProfileCreationError as exc:
        print(f"创建失败：{exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
