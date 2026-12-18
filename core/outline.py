"""CFF charstring 子路径的拆解 / 变换 / 重组。

用于两条链路：
  1. 关卡缺陷注入（矢量级损坏，直接写进本局游戏字体）
  2. 候选字形的失真（位图级，见 candidates.py）
"""
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen

PathOp = tuple


def split_subpaths(charstring):
    """把 charstring 拆成子路径列表，每条子路径是 (op, args) 的序列。"""
    pen = RecordingPen()
    charstring.draw(pen)
    subs, cur = [], []
    for op, args in pen.value:
        if op in ('moveTo', 'endPath'):
            if cur:
                subs.append(cur)
            cur = [('moveTo', args)] if op == 'moveTo' else []
        elif op in ('lineTo', 'curveTo', 'qCurveTo', 'closePath'):
            cur.append((op, args))
    if cur:
        subs.append(cur)
    return subs


def _points(sub):
    pts = []
    for op, args in sub:
        if op == 'closePath':
            continue
        for p in args:
            if isinstance(p, (tuple, list)) and len(p) == 2:
                pts.append(p)
    return pts


def sub_bbox(sub):
    pts = _points(sub)
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def sub_weight(sub):
    """子路径重要度：外接框面积（用于挑"最显眼"的部件来损坏）。"""
    b = sub_bbox(sub)
    if b is None:
        return 0.0
    return max(1.0, (b[2] - b[0]) * (b[3] - b[1]))


def transform_subpath(sub, fn):
    """fn(x, y) -> (x, y)"""
    out = []
    for op, args in sub:
        if op == 'closePath':
            out.append((op, ()))
        else:
            out.append((op, tuple(fn(p[0], p[1]) for p in args)))
    return out


def mirror_x(sub, axis):
    return transform_subpath(sub, lambda x, y: (2 * axis - x, y))


def translate(sub, dx, dy):
    return transform_subpath(sub, lambda x, y: (x + dx, y + dy))


def rotate(sub, deg, cx, cy):
    import math
    a = math.radians(deg)
    ca, sa = math.cos(a), math.sin(a)

    def fn(x, y):
        dx, dy = x - cx, y - cy
        return (cx + dx * ca - dy * sa, cy + dx * sa + dy * ca)

    return transform_subpath(sub, fn)


def build_charstring(subpaths, width, private=None, global_subrs=None):
    pen = T2CharStringPen(width, None)
    for sub in subpaths:
        for op, args in sub:
            if op == 'moveTo':
                pen.moveTo(args[0])
            elif op == 'lineTo':
                pen.lineTo(args[0])
            elif op == 'curveTo':
                pen.curveTo(*args)
            elif op in ('qCurveTo', 'closePath'):
                pass
        pen.closePath()
    cs = pen.getCharString(private=private, globalSubrs=global_subrs)
    return cs
