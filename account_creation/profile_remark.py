"""仅向指定 AdsPower 环境备注追加设置密钥，单次写入并回读核对。"""
import requests

from account_creation import profiles
from account_creation.totp_setup import TotpSetupKey


class ProfileRemarkReviewRequired(RuntimeError):
    """备注未能确认；固定文字不携带备注、密钥或 API 原文。"""


class _RemarkWriteUncertain(ProfileRemarkReviewRequired):
    """写入可能已送达，只允许回读，不自动重发 POST。"""


def _environment_id(value):
    if not isinstance(value, str) or not value.strip():
        raise ProfileRemarkReviewRequired('缺少指定环境 ID，未更新备注')
    return value.strip()


def append_totp_key(remark, key):
    """保留原文；已在最后一段的相同密钥不再追加。"""
    if not isinstance(remark, str) or not isinstance(key, TotpSetupKey):
        raise ProfileRemarkReviewRequired('备注或设置密钥类型无效，未更新')
    value = key.reveal()
    if remark.rstrip('|').rsplit('|', 1)[-1] == value:
        result = remark if remark.endswith('|') else remark + '|'
    else:
        separator = '|' if remark and not remark.endswith('|') else ''
        result = remark + separator + value + '|'
    if len(result) > 20000:
        raise ProfileRemarkReviewRequired('备注内容过长，未更新')
    return result


class AdsPowerRemarkClient(profiles.AdsPowerProfileClient):
    """复用本模块 API 地址/鉴权校验，不修改原创建或打开接口。"""

    def _remark_request(self, method, path, **options):
        uncertain = _RemarkWriteUncertain if method == 'POST' else ProfileRemarkReviewRequired
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.request(
                    method, self.base_url + path, headers=self._headers,
                    timeout=(10, 30), allow_redirects=False, **options)
            if response.status_code != 200:
                raise uncertain('AdsPower 备注接口返回异常状态，请核查；不会自动重发写入')
            body = response.json()
        except (requests.RequestException, ValueError):
            raise uncertain('AdsPower 备注请求结果未能确认；不会自动重发写入') from None
        if not isinstance(body, dict) or type(body.get('code')) is not int:
            raise uncertain('AdsPower 备注响应无效；不会自动重发写入')
        if body['code'] != 0:
            raise ProfileRemarkReviewRequired('AdsPower 未确认备注操作成功，请手动核查')
        return body.get('data')

    def get_remark(self, environment_id):
        environment_id = _environment_id(environment_id)
        data = self._remark_request('GET', '/api/v1/user/list', params={
            'user_id': environment_id, 'page': 1, 'page_size': 100,
        })
        rows = data.get('list') if isinstance(data, dict) else None
        matches = [row for row in rows if isinstance(row, dict) and row.get('user_id') == environment_id] if isinstance(rows, list) else []
        if len(matches) != 1 or not isinstance(matches[0].get('remark'), str):
            raise ProfileRemarkReviewRequired('未返回指定环境唯一有效的备注，未继续更新')
        remark = matches[0]['remark']
        if len(remark) > 20000:
            raise ProfileRemarkReviewRequired('当前环境备注过长，未继续更新')
        return remark

    def set_remark(self, environment_id, remark):
        environment_id = _environment_id(environment_id)
        if not isinstance(remark, str) or len(remark) > 20000:
            raise ProfileRemarkReviewRequired('备注内容无效，未更新')
        self._remark_request('POST', '/api/v1/user/update', json={
            'user_id': environment_id, 'remark': remark,
        })


def save_totp_key_to_remark(environment_id, key, *, base_url=profiles.DEFAULT_BASE_URL, api_key=None, before_write=None):
    """调用方持有环境锁；写入前检查备注未变化，写入后须完整回读一致。"""
    environment_id = _environment_id(environment_id)
    if not isinstance(key, TotpSetupKey):
        raise ProfileRemarkReviewRequired('缺少有效设置密钥，未更新备注')
    client = AdsPowerRemarkClient(base_url, api_key=api_key)
    original = client.get_remark(environment_id)
    expected = append_totp_key(original, key)
    if client.get_remark(environment_id) != original:
        raise ProfileRemarkReviewRequired('备注在保存前已变化，未写入，请手动核查')
    if expected != original:
        if before_write:
            before_write(expected)
        try:
            client.set_remark(environment_id, expected)
        except _RemarkWriteUncertain:
            # 超时也可能已经写入；只做一次回读，不再次 POST。
            pass
        if client.get_remark(environment_id) != expected:
            raise ProfileRemarkReviewRequired('备注写入后未能完整核对，请查看指定环境；不会自动重发')
    return 'verified'
