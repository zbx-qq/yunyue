"""仅向指定 AdsPower 环境备注追加设置密钥，单次写入并回读核对。"""
import hmac
import requests

from account_creation import profiles
from account_creation.api_diagnostics import ApiDiagnostic, ApiDiagnosticError, at_stage
from account_creation.api_rate_limit import ApiRateLimitError
from account_creation.totp_setup import TotpKeyReviewRequired, TotpSetupKey


class ProfileRemarkReviewRequired(ApiDiagnosticError):
    """备注未能确认；固定文字不携带备注、密钥或 API 原文。"""


class _RemarkWriteUncertain(ProfileRemarkReviewRequired):
    """写入可能已送达，只允许回读，不自动重发 POST。"""


def _error(stage, reason, *, http_status=None, api_code=None, uncertain=False):
    error = _RemarkWriteUncertain if uncertain else ProfileRemarkReviewRequired
    return error(diagnostic=ApiDiagnostic(stage, reason, http_status, api_code))


def _environment_id(value, stage='remark_read'):
    if not isinstance(value, str) or not value.strip():
        raise _error(stage, 'invalid_input')
    return value.strip()


def _matches_key(text, key):
    try:
        return hmac.compare_digest(TotpSetupKey(text).reveal(), key.reveal())
    except TotpKeyReviewRequired:
        return False


def append_totp_key(remark, key):
    """保留原文；已在最后一段的相同密钥不再追加。"""
    if not isinstance(remark, str) or not isinstance(key, TotpSetupKey):
        raise _error('remark_write', 'invalid_input')
    value = key.reveal()
    if _matches_key(remark.rstrip('|').rsplit('|', 1)[-1], key):
        result = remark if remark.endswith('|') else remark + '|'
    else:
        if any(_matches_key(part, key) for part in remark.split('|')):
            raise _error('remark_write', 'content_mismatch')
        separator = '|' if remark and not remark.endswith('|') else ''
        result = remark + separator + value + '|'
    if len(result) > 20000:
        raise _error('remark_write', 'too_long')
    return result


class AdsPowerRemarkClient(profiles.AdsPowerProfileClient):
    """复用本模块 API 地址/鉴权校验，不修改原创建或打开接口。"""

    def _remark_request(self, method, path, **options):
        stage = {'/api/v1/browser/active': 'browser_active', '/api/v1/browser/stop': 'browser_stop'}.get(
            path, 'remark_write' if method == 'POST' else 'remark_read')
        uncertain = method == 'POST'
        try:
            with self.api_slot(), requests.Session() as session:
                session.trust_env = False
                response = session.request(
                    method, self.base_url + path, headers=self._headers,
                    timeout=(10, 30), allow_redirects=False, **options)
        except ApiRateLimitError as exc:
            raise ProfileRemarkReviewRequired(diagnostic=ApiDiagnostic(stage, exc.diagnostic.reason)) from None
        except requests.Timeout:
            raise _error(stage, 'timeout', uncertain=uncertain) from None
        except requests.ConnectionError:
            raise _error(stage, 'connection', uncertain=uncertain) from None
        except requests.RequestException:
            raise _error(stage, 'transport', uncertain=uncertain) from None
        status = response.status_code
        if status != 200:
            reason = 'rate_limited' if status == 429 else 'authentication' if status in (401, 403) else 'http_error'
            raise _error(stage, reason, http_status=status, uncertain=uncertain)
        try:
            body = response.json()
        except ValueError:
            raise _error(stage, 'invalid_json', http_status=status, uncertain=uncertain) from None
        if not isinstance(body, dict) or type(body.get('code')) is not int:
            raise _error(stage, 'invalid_response', http_status=status, uncertain=uncertain)
        if body['code'] != 0:
            message = body.get('msg', '')
            text = message.casefold() if isinstance(message, str) else ''
            limited = any(token in text for token in ('too many', 'rate limit', 'frequen', '频繁', '频率', '限流'))
            code = body['code'] if abs(body['code']) <= 10**9 else None
            raise _error(stage, 'rate_limited' if limited else 'api_rejected', http_status=status, api_code=code)
        return body.get('data')

    def get_remark(self, environment_id):
        environment_id = _environment_id(environment_id)
        data = self._remark_request('GET', '/api/v1/user/list', params={
            'user_id': environment_id, 'page': 1, 'page_size': 100,
        })
        rows = data.get('list') if isinstance(data, dict) else None
        matches = [row for row in rows if isinstance(row, dict) and row.get('user_id') == environment_id] if isinstance(rows, list) else []
        if len(matches) != 1 or not isinstance(matches[0].get('remark'), str):
            raise _error('remark_read', 'not_unique')
        remark = matches[0]['remark']
        if len(remark) > 20000:
            raise _error('remark_read', 'too_long')
        return remark

    def set_remark(self, environment_id, remark):
        environment_id = _environment_id(environment_id, 'remark_write')
        if not isinstance(remark, str) or len(remark) > 20000:
            raise _error('remark_write', 'invalid_input')
        self._remark_request('POST', '/api/v1/user/update', json={
            'user_id': environment_id, 'remark': remark,
        })


def save_totp_key_to_remark(environment_id, key, *, base_url=profiles.DEFAULT_BASE_URL, api_key=None, before_write=None):
    """调用方持有环境锁；写入前检查备注未变化，写入后须完整回读一致。"""
    environment_id = _environment_id(environment_id)
    if not isinstance(key, TotpSetupKey):
        raise _error('remark_write', 'invalid_input')
    client = AdsPowerRemarkClient(base_url, api_key=api_key)
    original = at_stage('remark_read', lambda: client.get_remark(environment_id))
    expected = append_totp_key(original, key)
    if _matches_key(original.rstrip('|').rsplit('|', 1)[-1], key) and not original.endswith('|'):
        # 已有密钥只读确认；格式不符也不为了补分隔符重新POST。
        raise _error('remark_verify', 'separator_missing')
    if at_stage('remark_recheck', lambda: client.get_remark(environment_id)) != original:
        raise _error('remark_recheck', 'remark_changed')
    if expected != original:
        if before_write:
            before_write(expected)
        try:
            at_stage('remark_write', lambda: client.set_remark(environment_id, expected))
        except _RemarkWriteUncertain:
            # 超时也可能已经写入；只做一次回读，不再次 POST。
            pass
        if at_stage('remark_verify', lambda: client.get_remark(environment_id)) != expected:
            raise _error('remark_verify', 'content_mismatch')
    return 'verified'
