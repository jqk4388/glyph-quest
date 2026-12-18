"""字体构建：关卡损坏字体 + 最终修复字体打包。"""
import os
import re
import shutil
import subprocess
import sys
import threading

from fontTools.ttLib import TTFont

from .outline import build_charstring, mirror_x, rotate, sub_bbox, sub_weight, split_subpaths, translate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSEMBLE = os.path.join(ROOT, 'vendor', 'assemble_font.py')

DAMAGE_KINDS = ('missing', 'shift', 'mirror')
DAMAGE_LABEL = {
    'missing': '缺部件',
    'swap': '部件颠倒',
    'shift': '部件错位',
    'mirror': '部件镜像',
    'rotate': '部件歪斜',
    'existing': '原有错字',
}

_lock = threading.Lock()

# 单个部件最多占整字墨量的比例：超过就换一个部件，避免整字被抹成空白
MAX_COMPONENT_SHARE = 0.45


def glyph_subpath_count(font, cp):
    td = font['CFF '].cff.topDictIndex[0]
    name = font.getBestCmap().get(cp)
    if not name:
        return 0
    return len(split_subpaths(td.CharStrings[name]))


def _pick_component(subs):
    """挑一个"显眼但不会把字抹平"的部件，返回下标。"""
    weights = [sub_weight(s) for s in subs]
    total = sum(weights) or 1.0
    order = sorted(range(len(subs)), key=lambda i: weights[i], reverse=True)
    for i in order:
        if weights[i] / total <= MAX_COMPONENT_SHARE:
            return i
    return order[0]


def _damage(subpaths, kind):
    subs = list(subpaths)
    main = _pick_component(subs)
    b = sub_bbox(subs[main])
    if kind == 'missing' and len(subs) > 2:
        subs.pop(main)
    elif kind == 'shift' and b:
        cx = (b[0] + b[2]) / 2
        subs[main] = translate(subs[main], -80 if cx > 500 else 80, 70)
    elif kind == 'mirror' and b:
        subs[main] = mirror_x(subs[main], (b[0] + b[2]) / 2)
    elif kind == 'rotate' and b:
        subs[main] = rotate(subs[main], 16 if b[0] < 500 else -16,
                            (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    return subs


def _apply(font, cp, kind, gid=None):
    """在已打开的 TTFont 上把某个字改成指定损坏类型，返回是否成功。"""
    td = font['CFF '].cff.topDictIndex[0]
    name = font.getBestCmap().get(int(cp))
    if not name:
        return False
    cs = td.CharStrings
    try:
        subs = split_subpaths(cs[name])
        if not subs:
            return False
        if gid is None:
            gid = {n: i for i, n in enumerate(font.getGlyphOrder())}
        priv = td.FDArray[td.FDSelect.gidArray[gid[name]]].Private
        new_subs = _damage(subs, kind)
        if new_subs == subs:
            return False
        cs[name] = build_charstring(new_subs, font['hmtx'][name][0], priv, td.GlobalSubrs)
        return True
    except Exception as e:
        print('[buildfont] damage %04X %s failed: %r' % (int(cp), kind, e), flush=True)
        return False


def build_damaged_font(base_path, out_path, defects):
    """defects: {cp: kind}；把损坏直接写进字体轮廓，浏览器渲染即为"错字"。"""
    with _lock:
        f = TTFont(base_path)
        gid = {n: i for i, n in enumerate(f.getGlyphOrder())}
        applied = {}
        for cp, kind in defects.items():
            if _apply(f, cp, kind, gid):
                applied[int(cp)] = kind
        f.recalcBBoxes = False
        f.save(out_path)
        return applied


def choose_damage(base_path, cps, tmp_dir):
    """挑"看得见"的损坏方式：逐种方式各生成一份字体，按小字号渲染差异打分。

    镜像/旋转对对称部件几乎无变化，靠人眼质检不可靠，所以这里用位图差异兜底，
    保证每个错字在手机字号下都明显不对。结果按字缓存，同一台机器再开局不用重算。
    """
    import json
    import numpy as np
    from .render import GlyphRenderer

    os.makedirs(tmp_dir, exist_ok=True)
    cache_path = os.path.join(tmp_dir, 'damage_cache.json')
    st = os.stat(base_path)
    stamp = [int(st.st_mtime), st.st_size]
    cache = {}
    if os.path.exists(cache_path):
        try:
            cache = json.load(open(cache_path, encoding='utf-8'))
        except Exception:
            cache = {}
    if cache.get('_stamp') != stamp:
        cache = {'_stamp': stamp}

    todo = [int(cp) for cp in cps if str(int(cp)) not in cache]
    if not todo:
        return {int(cp): cache[str(int(cp))] for cp in cps if str(int(cp)) in cache}

    small = 24
    base_r = GlyphRenderer(base_path, small)
    origin = {}
    for cp in todo:
        img = base_r.render(cp)
        if img is not None:
            origin[cp] = np.asarray(img.convert('L')) < 170
    scores = {cp: {} for cp in todo}
    for kind in DAMAGE_KINDS + ('rotate',):
        tmp = os.path.join(tmp_dir, '_probe_%s.otf' % kind)
        f = None
        r = None
        try:
            f = TTFont(base_path)
            gid = {n: i for i, n in enumerate(f.getGlyphOrder())}
            n = sum(1 for cp in todo if _apply(f, cp, kind, gid))
            if not n:
                continue
            f.recalcBBoxes = False
            f.save(tmp)
            f.close()
            f = None
            # 临时字体不进渲染缓存，否则 Windows 下文件句柄会一直占到进程退出。
            r = GlyphRenderer(tmp, small)
            for cp, mask in origin.items():
                img = r.render(cp)
                if img is None:
                    continue
                m = np.asarray(img.convert('L')) < 170
                diff = float((m ^ mask).sum()) / max(1, int(mask.sum()))
                # 墨量保留率：太干净或太糊都会破坏正文观感，压低分数
                keep = float(m.sum()) / max(1, int(mask.sum()))
                quality = 1.0 if 0.62 <= keep <= 1.4 else 0.55
                scores[cp][kind] = diff * quality
        except Exception as e:
            print('[buildfont] probe %s failed: %r' % (kind, e), flush=True)
        finally:
            if r is not None:
                r.close()
            if f is not None:
                f.close()
            if os.path.exists(tmp):
                os.remove(tmp)
    base_r.close()

    for cp in todo:
        sc = scores.get(cp) or {}
        if not sc:
            cache[str(cp)] = {'kind': 'missing', 'score': 0.0}
            continue
        # 缺部件最像"字形错误"，同分时优先
        kind, score = max(sc.items(), key=lambda kv: kv[1] + (0.04 if kv[0] == 'missing' else 0))
        cache[str(cp)] = {'kind': kind, 'score': round(score, 4)}
    try:
        tmp = cache_path + '.tmp'
        json.dump(cache, open(tmp, 'w', encoding='utf-8'))
        os.replace(tmp, cache_path)
    except Exception:
        pass
    return {int(cp): cache[str(int(cp))] for cp in cps if str(int(cp)) in cache}



def stage_bitmaps(png_by_cp, stage_dir):
    """把位图写成 assemble_font 约定的 `<任意前缀>_U+XXXX.png`。"""
    os.makedirs(stage_dir, exist_ok=True)
    for f in os.listdir(stage_dir):
        os.remove(os.path.join(stage_dir, f))
    for cp, data in png_by_cp.items():
        with open(os.path.join(stage_dir, 'game_U+%04X.png' % int(cp)), 'wb') as fh:
            fh.write(data)
    return len(png_by_cp)


def assemble(base_path, stage_dir, out_path):
    """调用工作台同款 assemble_font：potrace 矢量化 + CFF 合并（--overwrite 替换已有字形）。"""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if os.path.exists(out_path):
        os.remove(out_path)
    r = subprocess.run([sys.executable, '-u', ASSEMBLE,
                        '--font', base_path,
                        '--generated-dir', stage_dir,
                        '--output', out_path,
                        '--overwrite'],
                       cwd=ROOT, capture_output=True, text=True, timeout=1800)
    log = (r.stdout or '') + (r.stderr or '')
    if r.returncode != 0:
        raise RuntimeError('assemble_font 失败：' + log[-600:])
    m = re.search(r'Prepared (\d+) new \+ (\d+) replaced', log)
    stats = {'new': int(m.group(1)) if m else 0,
             'replaced': int(m.group(2)) if m else 0}
    stats['log'] = log[-800:]
    return stats


def rename_family(path, family):
    """同步修改 OpenType name 与 CFF 字体名，避免安装时覆盖原字体。"""
    f = TTFont(path, lazy=False)
    try:
        ascii_name = re.sub(r'[^A-Za-z0-9_.-]+', '', family.replace(' ', ''))
        ps_name = (ascii_name or 'GlyphQuest')[:63]
        for rec in f['name'].names:
            if rec.nameID == 6:
                value = ps_name
            elif rec.nameID == 3:
                value = ps_name + ';GlyphQuest'
            elif rec.nameID in (1, 4, 16):
                value = family
            else:
                continue
            rec.string = value.encode(rec.getEncoding(), errors='replace')
        cff = f['CFF '].cff
        cff.fontNames[0] = ps_name
        top = cff.topDictIndex[0]
        top.FamilyName = family
        top.FullName = family
        f.recalcBBoxes = False
        tmp = path + '.rename'
        f.save(tmp)
    finally:
        f.close()
    os.replace(tmp, path)


def font_info(path):
    f = TTFont(path, lazy=True)
    try:
        fam = ''
        for rec in f['name'].names:
            if rec.nameID == 1:
                try:
                    fam = rec.toUnicode()
                    break
                except Exception:
                    pass
        return {'family': fam, 'glyphs': len(f.getGlyphOrder()),
                'cmap': len(f.getBestCmap() or {})}
    finally:
        f.close()
