"""字形渲染器。

几何参数与 zi2zi-JiT `data_processing/font_utils.py::GlyphRenderer` 完全一致，
这样 `vendor/assemble_font.py` 的像素→字体单位映射可以原样复用：
候选图按本渲染器的 (global_offset, baseline) 绘制，矢量化时再按同一组参数反算。
"""
import io
import os
import threading

from PIL import Image, ImageDraw, ImageFont

_lock = threading.RLock()
_cache = {}

SAMPLE_CHARS = list("中国人大 一小一二三四五日月水木口田目耳手上 下左右前東西南北道 的是不了在有和这为我 龍龜鬱靈響 永風雲雨雪")
CJK_RANGES = ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF))


def is_cjk(cp):
    return any(a <= cp <= b for a, b in CJK_RANGES)


class GlyphRenderer:
    """把一个码位渲染到 resolution×resolution 的白底黑字画布。"""

    def __init__(self, font_path, resolution=256, index=0):
        from fontTools.ttLib import TTFont

        self.font_path = str(font_path)
        self.resolution = int(resolution)
        self.index = int(index)
        self.font_size = int(self.resolution * 0.8)
        self.pil_font = ImageFont.truetype(self.font_path, self.font_size, index=self.index)
        self.tf = TTFont(self.font_path, lazy=True, fontNumber=self.index)
        self.cmap = self.tf.getBestCmap() or {}
        self._global_offset = self._calc_offset()
        self.ascent, self.descent = self.pil_font.getmetrics()

    def _calc_offset(self):
        img = Image.new('RGB', (self.resolution, self.resolution), 'white')
        d = ImageDraw.Draw(img)
        xs, ys = [], []
        for ch in SAMPLE_CHARS:
            if ord(ch) not in self.cmap:
                continue
            bbox = d.textbbox((0, 0), ch, font=self.pil_font)
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            if w <= 0 or h <= 0:
                continue
            xs.append((self.resolution - w) // 2 - bbox[0])
            ys.append((self.resolution - h) // 2 - bbox[1])
        if not xs:
            return (self.resolution // 2, self.resolution // 2)
        return (int(sum(xs) / len(xs)), int(sum(ys) / len(ys)))

    @property
    def global_offset(self):
        return self._global_offset

    @property
    def baseline(self):
        return self._global_offset[1] + self.ascent

    def render(self, cp):
        if cp not in self.cmap:
            return None
        img = Image.new('RGB', (self.resolution, self.resolution), 'white')
        ImageDraw.Draw(img).text(self._global_offset, chr(cp),
                                 font=self.pil_font, fill=(0, 0, 0))
        return img

    def render_png(self, cp):
        img = self.render(cp)
        if img is None:
            return None
        buf = io.BytesIO()
        img.save(buf, 'PNG')
        return buf.getvalue()

    def close(self):
        self.tf.close()
        # Pillow 的 FreeTypeFont 也会占用字体文件，置空后立即释放。
        self.pil_font = None


def renderer(font_path, resolution=256, index=0):
    key = (os.path.abspath(str(font_path)), int(resolution), int(index))
    with _lock:
        r = _cache.get(key)
        if r is None:
            r = GlyphRenderer(font_path, resolution, index)
            _cache[key] = r
        return r


def ink_bbox(img, threshold=200):
    import numpy as np
    a = np.asarray(img.convert('L'))
    mask = a < threshold
    if not mask.any():
        return None
    ys, xs = mask.nonzero()
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def ink_ratio(img, threshold=200):
    import numpy as np
    a = np.asarray(img.convert('L'))
    return float((a < threshold).mean())
