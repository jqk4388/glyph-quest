"""zi2zi-JiT 候选字形生成。

候选只有图像和采样编号，不包含“正确答案”标记；是否采用完全由玩家判断。
一批同 checkpoint 的字共用一次模型加载，后台队列不必为每个字重复初始化 GPU。
"""
import base64
import io
import json
import os
import subprocess
import sys
import threading

import numpy as np
from PIL import Image

RES = 256
TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    'tools', 'zi2zi_glyphgen.py')


class Candidate:
    __slots__ = ('id', 'kind', 'trace_png', 'preview_png', 'note')

    def __init__(self, cid, kind, trace_png, preview_png, note=''):
        self.id = cid
        self.kind = kind
        self.trace_png = trace_png
        self.preview_png = preview_png
        self.note = note

    def public(self):
        return {'id': self.id, 'note': self.note}


def _png(img):
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    return buf.getvalue()


def _preview(img):
    g = np.asarray(img.convert('L')).astype(np.float32)
    alpha = np.clip((255.0 - g) / 235.0, 0, 1)
    rgba = np.zeros((g.shape[0], g.shape[1], 4), dtype=np.uint8)
    rgba[..., 0:3] = 22
    rgba[..., 3] = (alpha * 255).astype(np.uint8)
    return Image.fromarray(rgba, 'RGBA')


class Zi2ZiGenerator:
    name = 'zi2zi'

    def __init__(self, base_font, ref_font=None, ref_index=0, repo=None,
                 style_dir=None, device='auto', cmd=None):
        self.base_font = base_font
        self.ref_font = ref_font or base_font
        self.ref_index = ref_index
        self.repo = repo
        self.style_dir = style_dir
        self.device = device
        self.cmd = cmd or os.environ.get('GLYPHGEN_CMD')

    def generate_batch(self, items, n=3, checkpoint=None, progress=None):
        if not checkpoint or not os.path.isfile(checkpoint):
            raise RuntimeError('请选择有效的 zi2zi checkpoint：%s' % checkpoint)
        if not self.repo or not os.path.isdir(self.repo):
            raise RuntimeError('zi2zi-JiT 仓库目录不存在：%s' % self.repo)
        if not os.path.isfile(self.ref_font):
            raise RuntimeError('内容参考字体不存在：%s' % self.ref_font)
        payload = {
            'items': [{'cp': int(item['cp']), 'seed': item.get('seed')} for item in items],
            'n': int(n),
            'font': self.base_font,
            'content_font': self.ref_font,
            'style_dir': self.style_dir or None,
        }
        if self.cmd:
            command = self.cmd
            shell = True
        else:
            command = [sys.executable, '-u', TOOL, '--repo', self.repo,
                       '--checkpoint', checkpoint, '--device', self.device]
            shell = False

        grouped = {int(item['cp']): [] for item in items}
        errors = []
        log_lines = []
        if progress:
            progress({'event': 'process_start'})
        print('[glyphgen] 启动子进程：%d 字 × %d 候选，模型 %s，设备 %s' %
              (len(items), n, os.path.basename(checkpoint), self.device), flush=True)
        try:
            proc = subprocess.Popen(
                command, shell=shell, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                bufsize=1, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
            proc.stdin.write(json.dumps(payload, ensure_ascii=False))
            proc.stdin.close()
        except Exception as e:
            raise RuntimeError('字形生成进程启动失败：%s' % e)

        expired = threading.Event()

        def expire():
            expired.set()
            try:
                proc.kill()
            except OSError:
                pass

        timer = threading.Timer(3600, expire)
        timer.start()
        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line.startswith('{'):
                    log_lines.append(raw_line)
                    print('[glyphgen-worker] ' + raw_line.rstrip(), flush=True)
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    log_lines.append(raw_line)
                    continue
                if 'png_base64' not in obj:
                    if progress:
                        progress(obj)
                    if obj.get('error'):
                        errors.append(str(obj['error']))
                    continue
                cp = int(obj.get('cp', items[0]['cp'] if len(items) == 1 else -1))
                if cp not in grouped:
                    continue
                try:
                    raw = base64.b64decode(obj['png_base64'])
                    img = Image.open(io.BytesIO(raw)).convert('L')
                except Exception:
                    continue
                if img.size != (RES, RES):
                    img = img.resize((RES, RES), Image.LANCZOS)
                index = len(grouped[cp])
                grouped[cp].append(Candidate(
                    'c%d' % index, 'model', _png(img), _png(_preview(img)),
                    '采样 %d' % (index + 1)))
                if progress:
                    progress(obj)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        finally:
            timer.cancel()
            proc.stdout.close()
        proc.wait()
        if expired.is_set():
            raise RuntimeError('字形生成超时（1 小时）')
        if not any(grouped.values()):
            if errors:
                raise RuntimeError('zi2zi 生成失败：' + '；'.join(errors))
            detail = ''.join(log_lines).strip()[-1200:]
            if proc.returncode != 0 or detail:
                raise RuntimeError('zi2zi 生成失败：' +
                                   (detail or ('退出码 %d' % proc.returncode)))
        return grouped

    def generate(self, cp, n=3, seed=None, checkpoint=None):
        return self.generate_batch([{'cp': int(cp), 'seed': seed}], n, checkpoint)[int(cp)]


def build_generator(kind, base_font, ref_font=None, ref_index=0, **kwargs):
    if kind != 'zi2zi':
        raise RuntimeError('游戏只使用 zi2zi 模型生成中性候选，不再预置正确/错误答案')
    return Zi2ZiGenerator(base_font, ref_font, ref_index, **kwargs)
