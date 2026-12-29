#!/usr/bin/python3
"""OV 近端转发（主机侧压缩代理，配合笔记本上的 ov_door.py）。

跑在常驻主机上，建议只监听私网 / Tailscale 地址。
这里只做两件事：按对方要求把搜索结果的摘要截短；回包压缩。密钥原样交给 OV 去验，自己不存任何东西。
它停了也不影响使用：客户端会自动退回直连 OV 的 1933 端口。
"""
import gzip, http.client, json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN = (os.environ.get('OV_NEAR_HOST', '127.0.0.1'), int(os.environ.get('OV_NEAR_PORT', '1943')))
OV = os.environ.get('OV_NEAR_OV', '127.0.0.1:1933')
HOP = {'connection', 'keep-alive', 'transfer-encoding', 'content-length', 'host', 'upgrade', 'te', 'trailer', 'date', 'server',
       'accept-encoding', 'x-ov-slim'}


def slim(data, chars):
    body = json.loads(data)
    for part in ('memories', 'resources', 'skills'):
        for x in (body.get('result') or {}).get(part) or []:
            for k in ('abstract', 'overview'):
                if isinstance(x.get(k), str) and len(x[k]) > chars:
                    x[k] = x[k][:chars] + '…'
    return json.dumps(body, ensure_ascii=False).encode()


class Near(BaseHTTPRequestHandler):
    protocol_version, server_version, timeout = 'HTTP/1.1', 'ov-near', 300

    def log_message(self, *a):
        pass

    def handle_any(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0)) or None
        head = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        conn = http.client.HTTPConnection(OV, timeout=120)
        try:
            conn.request(self.command, self.path, body=body, headers=head)
            r = conn.getresponse()
            code, headers, data = r.status, [(k, v) for k, v in r.getheaders() if k.lower() not in HOP], r.read()
        except (OSError, http.client.HTTPException) as e:
            code, headers, data = 502, [('Content-Type', 'application/json')], json.dumps({'error': type(e).__name__}).encode()
        finally:
            conn.close()
        want = self.headers.get('X-OV-Slim') or ''
        if code == 200 and want.isdigit() and self.path.startswith('/api/v1/search/'):
            try:
                data = slim(data, max(80, int(want)))
            except (ValueError, AttributeError, TypeError):
                pass
        if 'gzip' in (self.headers.get('Accept-Encoding') or '') and len(data) > 600:
            data = gzip.compress(data, 6)
            headers.append(('Content-Encoding', 'gzip'))
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = handle_any


if __name__ == '__main__':
    server = ThreadingHTTPServer(LISTEN, Near)
    server.daemon_threads = True
    server.serve_forever()
