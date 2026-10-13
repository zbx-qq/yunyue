"""透传邀请请求到本机 SSH 转发端口；不解析密文、不回退到旧库。"""
import json
from urllib.parse import quote, urlsplit

import requests

from shared.webhook_access import MAX_BODY_BYTES


HOP_HEADERS = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
               'te', 'trailer', 'transfer-encoding', 'upgrade'}


class RemoteApproval:
    def __init__(self, upstream):
        parsed = urlsplit(upstream)
        if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or
                not parsed.port or parsed.username or parsed.password or
                parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError('approval upstream must be an HTTP loopback SSH endpoint')
        self.upstream = upstream.rstrip('/')

    @staticmethod
    def error(start_response, status, code, message):
        body = json.dumps(dict(success=False, code=code, message=message), ensure_ascii=False).encode()
        start_response(status, [('Content-Type', 'application/json; charset=utf-8'),
                                ('Content-Length', str(len(body)))])
        return [body]

    def __call__(self, environ, start_response):
        try:
            length = int(environ.get('CONTENT_LENGTH') or 0)
        except ValueError:
            return self.error(start_response, '400 Bad Request', 'invalid_length', '请求长度无效')
        if length < 0 or length > MAX_BODY_BYTES:
            return self.error(start_response, '413 Payload Too Large', 'payload_too_large', '请求体不能超过 1 MiB')
        body = environ['wsgi.input'].read(length) if length else b''
        headers = {key[5:].replace('_', '-'): value for key, value in environ.items()
                   if key.startswith('HTTP_')}
        blocked = HOP_HEADERS | {part.strip().lower() for part in headers.get('CONNECTION', '').split(',')}
        headers = {key: value for key, value in headers.items() if key.lower() not in blocked}
        if environ.get('CONTENT_TYPE'):
            headers['Content-Type'] = environ['CONTENT_TYPE']
        # PATH_INFO is a WSGI latin-1 representation of URL bytes. Keep query bytes unchanged.
        path = quote(environ.get('PATH_INFO', '/').encode('latin-1'), safe='/')
        url = self.upstream + path
        if environ.get('QUERY_STRING'):
            url += '?' + environ['QUERY_STRING']
        with requests.Session() as session:
            session.trust_env = False
            try:
                response = session.request(environ.get('REQUEST_METHOD', 'GET'), url, headers=headers,
                                           data=body, timeout=(5, 30), allow_redirects=False)
                # requests has decoded content; don't retain the original compression/length headers.
                result = response.content
                blocked_response = HOP_HEADERS | {'content-encoding', 'content-length'}
                blocked_response |= {part.strip().lower() for part in response.headers.get('Connection', '').split(',')}
                response_headers = [(key, value) for key, value in response.headers.items()
                                    if key.lower() not in blocked_response]
                response_headers.append(('Content-Length', str(len(result))))
                start_response(f'{response.status_code} {response.reason}', response_headers)
                return [result]
            except requests.RequestException:
                return self.error(start_response, '503 Service Unavailable', 'invitation_unavailable',
                                  '邀请服务暂不可用，请稍后使用原 request_id 重试')
