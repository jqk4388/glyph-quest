#!/usr/bin/env python3
"""字形修复局 · 后端。

    python server.py                 # 0.0.0.0:8788
    python server.py --port 9000

前端是纯静态页面（web/），手机与电脑共用同一套接口。
"""
import argparse
import io
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import buildfont, config, game  # noqa: E402

STATIC = config.WEB
_started = time.time()
STATS = {'sessions': 0, 'rounds': 0}
SID_RE = re.compile(r'^[0-9a-f]{8}$')


def _sess(sid):
    """只接受 8 位十六进制会话号，避免路径穿越。"""
    if not sid or not SID_RE.match(sid):
        return None
    return game.get_session(sid)


def _lan_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith('127.'):
                ips.append(ip)
    except Exception:
        pass
    return ips


def _lan_url(port):
    ips = _lan_ips()
    if not ips:
        return ''
    host = '[%s]' % ips[0] if ':' in ips[0] else ips[0]
    return 'http://%s:%d/' % (host, int(port))


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'GlyphQuest/1.0'

    def log_message(self, fmt, *args):
        pass

    # ------------------------------------------------------------- helpers
    def _send(self, code, body, ctype='application/json; charset=utf-8', cache='no-store', extra=None):
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('Access-Control-Allow-Origin', '*')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _err(self, msg, code=400):
        self._json({'error': msg}, code)

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode('utf-8'))
        except Exception:
            return {}

    def _file(self, path, ctype=None, cache='no-store', extra=None):
        if not os.path.isfile(path):
            self._err('not found', 404)
            return
        ctype = ctype or mimetypes.guess_type(path)[0] or 'application/octet-stream'
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(size))
        self.send_header('Cache-Control', cache)
        self.send_header('Access-Control-Allow-Origin', '*')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        with open(path, 'rb') as f:
            while True:
                chunk = f.read(262144)
                if not chunk:
                    break
                self.wfile.write(chunk)

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = unquote(u.path)
        try:
            if p in ('/', '/index.html'):
                return self._file(os.path.join(STATIC, 'index.html'), 'text/html; charset=utf-8')
            if p == '/style.css':
                return self._file(os.path.join(STATIC, 'style.css'), 'text/css; charset=utf-8')
            if p == '/app.js':
                return self._file(os.path.join(STATIC, 'app.js'), 'application/javascript; charset=utf-8')
            if p == '/api/meta':
                base = config.base_font()
                if not base or not os.path.isfile(base):
                    return self._err('尚未配置 Base 工作字体，请先到设置页指定', 400)
                info = buildfont.font_info(base)
                settings = config.get_settings()
                ref = config.ref_font() or ''
                return self._json({
                    'family': info['family'], 'glyphs': info['glyphs'],
                    'candidates': config.CANDIDATES_PER_GLYPH,
                    'generator': 'zi2zi', 'model_dir': settings['model_dir'],
                    'base_font': base,
                    'ref_font': os.path.basename(ref) if ref else None,
                    'ref_url': '/font/ref.otf' if ref and os.path.isfile(ref) else None,
                    'ref_is_fallback': not ref or ref == base,
                    'ai_enabled': settings['ai_enabled'],
                    'uptime': int(time.time() - _started),
                    'font_url': '/font/base.otf',
                    'lan_url': _lan_url(self.server.server_address[1]),
                })
            if p == '/api/settings':
                return self._json({'settings': config.public_settings()})
            if p == '/api/health':
                return self._json({'ok': True})
            if p == '/api/saves':
                return self._json({'saves': game.list_saves()})
            if p == '/api/book/toc':
                sess = _sess(q.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.book_toc(sess))
            if p == '/api/qr.svg':
                import qrcode
                import qrcode.image.svg
                url = _lan_url(self.server.server_address[1])
                if not url:
                    return self._err('未检测到局域网地址', 404)
                qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M,
                                   box_size=8, border=2)
                qr.add_data(url); qr.make(fit=True)
                image = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
                buf = io.BytesIO(); image.save(buf)
                return self._send(200, buf.getvalue(), 'image/svg+xml')
            if p.startswith('/api/session/'):
                sid = p.rsplit('/', 1)[-1]
                sess = _sess(sid)
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json({'state': game.public_state(sess)})
            if p == '/api/candidates':
                sess = _sess(q.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                cp = int(q['cp'])
                job = sess.get('jobs', {}).get(str(cp))
                return self._json({'cp': cp, 'status': job['status'] if job else 'none',
                                   'candidates': game.candidates_for(sess, cp)})
            if p.startswith('/api/candidate/'):
                parts = p.split('/')
                # /api/candidate/<sid>/<cp>/<cid>.png
                if len(parts) < 6:
                    return self._err('bad path', 400)
                sid, cp, cid = parts[3], parts[4], parts[5].replace('.png', '')
                sess = _sess(sid)
                if not sess:
                    return self._err('会话不存在', 404)
                data = game.candidate_png(sess, int(cp), cid, q.get('variant', 'trace'))
                if data is None:
                    return self._err('候选不存在', 404)
                return self._send(200, data, 'image/png')
            if p.startswith('/font/round/'):
                parts = p.split('/')
                sid = parts[3]
                idx = parts[4].split('.')[0]
                sess = _sess(sid)
                if not sess:
                    return self._err('会话不存在', 404)
                path = game.round_font_path(sess, idx)
                return self._file(path, 'font/otf')
            if p == '/font/base.otf':
                base = config.base_font()
                if not base or not os.path.isfile(base):
                    return self._err('Base 字体不存在', 404)
                return self._file(base, 'font/otf', 'max-age=86400')
            if p == '/font/ref.otf':
                ref = config.ref_font()
                if not ref or not os.path.isfile(ref):
                    return self._err('参考字体不存在', 404)
                return self._file(ref, 'font/otf', 'max-age=86400')
            if p.startswith('/api/download/'):
                sid = p.rsplit('/', 1)[-1].replace('.otf', '')
                sess = _sess(sid)
                if not sess or not sess.get('packed'):
                    return self._err('还没有打包结果', 404)
                path = os.path.join(config.SESSIONS, sess['id'], 'package', sess['packed']['file'])
                return self._file(path, 'font/otf', 'no-store',
                                  extra={'Content-Disposition':
                                         "attachment; filename=glyphquest.otf; filename*=UTF-8''%s"
                                         % quote(sess['packed']['file'])})
            return self._err('not found', 404)
        except BrokenPipeError:
            pass
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json({'error': str(e)}, 500)

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        p = unquote(urlparse(self.path).path)
        body = self._body()
        try:
            if p == '/api/session':
                sess = game.create_session(body.get('seed'))
                STATS['sessions'] += 1
                print('[game] new session %s (infinite reading, neutral candidates)' % sess['id'],
                      flush=True)
                return self._json({'state': game.public_state(sess)})
            if p == '/api/save':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.save_game(sess, body.get('name')))
            if p == '/api/save/open':
                sess = game.open_save(body.get('sid', ''))
                return self._json({'state': game.public_state(sess)})
            if p == '/api/quit':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.quit_without_export(sess))
            if p == '/api/book':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.open_book(sess, body.get('filename'), body.get('data')))
            if p == '/api/book/chapter':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.open_book_chapter(sess, body.get('index')))
            if p == '/api/round/previous':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.previous_round(sess))
            if p == '/api/tap':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.tap(sess, body['cp']))
            if p == '/api/submit':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.submit(sess, body.get('cps'), body.get('checkpoint')))
            if p == '/api/requeue':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.requeue(sess, body['cp'], body.get('checkpoint')))
            if p == '/api/pick':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.pick(sess, body['cp'], body['cand']))
            if p == '/api/unpick':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.unpick(sess, body['cp']))
            if p == '/api/round/next':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                return self._json(game.next_round(sess))
            if p == '/api/package':
                sess = _sess(body.get('sid', ''))
                if not sess:
                    return self._err('会话不存在', 404)
                t0 = time.time()
                out = game.package(sess)
                print('[game] exit package %s -> %s (%.2fs)' % (sess['id'],
                      (out.get('packed') or {}).get('file'), time.time() - t0), flush=True)
                return self._json(out)
            if p == '/api/settings':
                config.update_settings(body)
                return self._json({'settings': config.public_settings()})
            if p == '/api/ai/models':
                from core import articles
                settings = config.get_settings()
                base_changed = (body.get('ai_base_url') is not None and
                                str(body['ai_base_url']).strip() != settings['ai_base_url'])
                if body.get('ai_base_url') is not None:
                    settings['ai_base_url'] = str(body['ai_base_url']).strip()
                if body.get('api_key'):
                    settings['ai_api_key'] = str(body['api_key']).strip()
                elif base_changed:
                    settings['ai_api_key'] = ''
                return self._json({'models': articles.list_ai_models(settings)})
            return self._err('not found', 404)
        except BrokenPipeError:
            pass
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._json({'error': str(e)}, 500)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=config.PORT)
    ap.add_argument('--host', default='0.0.0.0')
    a = ap.parse_args()

    print('=' * 62, flush=True)
    print('  字形修复局 Glyph Quest', flush=True)
    try:
        base, ref, _idx = config.validate_fonts()
        info = buildfont.font_info(base)
        print('  字体    : %s (%d 字形)' % (info['family'], info['glyphs']), flush=True)
        print('  参考字体: %s' % ref, flush=True)
    except ValueError as e:
        print('  ! %s' % e, flush=True)
        print('  ! 可到设置页指定字体，或通过环境变量 GLQ_FONT / GLQ_REF_FONT 配置。', flush=True)
    print('  生成器  : zi2zi（后台队列，3 个中性候选）', flush=True)
    print('  本机    : http://127.0.0.1:%d' % a.port, flush=True)
    for ip in _lan_ips():
        print('  手机    : http://%s:%d' % (ip, a.port), flush=True)
    print('=' * 62, flush=True)

    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n[server] bye', flush=True)
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
