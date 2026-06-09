#!/usr/bin/env python3
"""
DeepSeek Claude Code 兼容代理
修复: output_config.effort 与 thinking.type=disabled 冲突 → 400 错误

用法:
  python3 deepseek_proxy.py [--port 3459] [--target https://api.deepseek.com/anthropic] [--debug]

Claude Code settings.json:
  ANTHROPIC_BASE_URL = "http://127.0.0.1:3459"
"""

import http.server
import json
import os
import socketserver
import ssl
import sys
import urllib.request
import urllib.error
import argparse
import time
from datetime import datetime

TARGET = "https://api.deepseek.com/anthropic"
LOG_FILE = "/tmp/deepseek_proxy.log"
DEBUG = False


def log(msg):
    ts = datetime.now().strftime('%H:%M:%S')
    line = f"[{ts}] {msg}"
    if DEBUG:
        print(line, flush=True)
    try:
        with open(LOG_FILE, 'a') as f:
            f.write(line + '\n')
    except:
        pass


class FixupProxy(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if DEBUG:
            log(f"REQ: {args[0]}")

    def _forward(self, method):
        path = self.path
        body = None
        content_length = int(self.headers.get('Content-Length', 0))
        if content_length > 0:
            body = self.rfile.read(content_length)

        modified = False
        if body:
            try:
                data = json.loads(body)
                thinking = data.get('thinking', {})
                if isinstance(thinking, dict):
                    ttype = thinking.get('type', '')
                    # thinking=auto → enabled (DeepSeek 不支持 auto)
                    if ttype == 'auto':
                        thinking['type'] = 'enabled'
                        if 'budget_tokens' not in thinking:
                            thinking['budget_tokens'] = 512
                        modified = True
                        log(f"FIX: auto→enabled")
                    # thinking=disabled + output_config.effort → 移除 effort
                    if ttype == 'disabled':
                        if 'reasoning_effort' in data:
                            del data['reasoning_effort']
                            modified = True
                            log(f"FIX: stripped reasoning_effort")
                        output_cfg = data.get('output_config', {})
                        if isinstance(output_cfg, dict) and 'effort' in output_cfg:
                            del output_cfg['effort']
                            modified = True
                            log(f"FIX: stripped output_config.effort")
                if modified:
                    body = json.dumps(data).encode()
            except (json.JSONDecodeError, KeyError, TypeError):
                pass

        url = f"{TARGET}{path}"
        req = urllib.request.Request(url, data=body, method=method)
        for h in ['content-type', 'x-api-key', 'anthropic-version',
                   'anthropic-beta', 'anthropic-dangerous-direct-use', 'authorization']:
            val = self.headers.get(h)
            if val:
                req.add_header(h, val)

        try:
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=120, context=ctx) as resp:
                resp_body = resp.read()
                self.send_response(resp.status)
                self.send_header('Content-Type', resp.headers.get('Content-Type', 'application/json'))
                self.end_headers()
                self.wfile.write(resp_body)
        except urllib.error.HTTPError as e:
            err_body = e.read()
            log(f"ERR {e.code}: {method} {path}")
            if DEBUG:
                log(f"  → {err_body.decode()[:200]}")
            self.send_response(e.code)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(err_body)
        except Exception as e:
            log(f"ERR proxy: {e}")
            self.send_response(502)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())

    def do_GET(self):
        if self.path == '/health':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return
        self._forward('GET')

    do_POST   = lambda self: self._forward('POST')
    do_PUT    = lambda self: self._forward('PUT')
    do_DELETE = lambda self: self._forward('DELETE')
    do_PATCH  = lambda self: self._forward('PATCH')


if __name__ == '__main__':
    import socket
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=3459)
    parser.add_argument('--target', default=TARGET)
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args()
    TARGET = args.target.rstrip('/')
    DEBUG = args.debug

    # 多线程服务器，防止流式请求阻塞健康检查
    class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        allow_reuse_address = True
        daemon_threads = True
        def server_bind(self):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            super().server_bind()

    log(f"START: 127.0.0.1:{args.port} → {TARGET}")
    while True:
        try:
            server = ThreadingServer(('127.0.0.1', args.port), FixupProxy)
            server.serve_forever()
        except KeyboardInterrupt:
            log("STOP")
            break
        except Exception as e:
            log(f"CRASH: {e} — restarting in 2s")
            try:
                server.server_close()
            except:
                pass
            time.sleep(2)
