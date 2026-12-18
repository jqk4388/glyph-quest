#!/usr/bin/env python3
"""Merge generated glyph bitmaps into the original font, adding glyphs only.

本文件是工作台 scripts/assemble_font.py 的副本，只改了两处：
  1. GlyphRenderer 优先从 data_processing 导入，独立运行时回退到 core.render（几何一致）
  2. 保存时 recalcBBoxes=False：新字形都被限制在原 FontBBox 内，无需全局重算，
     保存耗时从 ~16s 降到 ~0.3s，head/hhea 指标保持逐字节不变

Design goals (per user requirement):
  * The output keeps the ORIGINAL OpenType/CFF file structure: every existing
    table (hhea, OS/2, vhea, VORG, GSUB, GPOS, BASE, name, post, head metrics,
    FDArray/Private dicts, hint zones ...) is preserved byte-for-byte in
    semantics. Only cmap / CFF charset / CharStrings / FDSelect / hmtx / vmtx
    gain entries for the new glyphs.
  * No CFF -> glyf conversion, so line spacing, advance widths, vertical
    metrics and vertical layout behaviour stay identical.
  * New glyphs join the "Kanji" FontDict (FD) with the same default advance
    (full-em 1000) as the existing CJK glyphs, and get vmtx tsb = vertOriginY
    (VORG default) - yMax, exactly matching how the original CJK glyphs are
    described.

Usage:
  python scripts/assemble_font.py \
      --font "A-SK イナクズレ Min2 E.otf" \
      --generated-dir data/inakuzure/generated/.../generated \
      --generated-dir data/inakuzure/retry/gen/.../generated \
      --output "A-SK イナクズレ Min2 E GB2312.otf"
"""

import argparse
import math
import os
import sys
import time

import numpy as np
import potrace
from PIL import Image, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from fontTools.ttLib import TTFont
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.misc.transform import Transform

try:
    # 在 zi2zi-JiT 仓库内运行时走原路径
    from data_processing.font_utils import GlyphRenderer
except ImportError:
    # 独立运行（游戏项目自带一份几何完全一致的渲染器）
    from core.render import GlyphRenderer

RENDER_FONT_SIZE_RATIO = 0.8
KANJI_FD_HINT = 'Kanji'


def parse_args():
    p = argparse.ArgumentParser(description="Add generated glyphs into the original CFF font (attributes untouched).")
    p.add_argument("--font", required=True, help="Original OTF font path.")
    p.add_argument("--generated-dir", required=True, action="append",
                   help="Directory with generated PNGs named *_U+XXXX.png (repeatable).")
    p.add_argument("--output", required=True, help="Output OTF path.")
    p.add_argument("--resolution", type=int, default=256, help="Render canvas resolution used for generation.")
    p.add_argument("--limit", type=int, default=0, help="Only process first N generated glyphs (0 = all).")
    p.add_argument("--overwrite", action="store_true",
                   help="Replace outlines of codepoints already present in the font "
                        "(used to fix wrong glyphs / Japanese-style components). "
                        "Advances and FD assignment of those glyphs are kept.")
    return p.parse_args()


# ---------------------------------------------------------------------------
# Bitmap tracing (potrace -> cubic contours, pixel coords with y down)
# ---------------------------------------------------------------------------

def trace_contours(img_l, threshold=128, turdsize=2, alphamax=1.0, opttolerance=0.2):
    arr = np.asarray(img_l)
    # potracer's Bitmap inverts the input internally (foreground = ~data),
    # so pass white=True to trace the ink strokes.
    bmp = potrace.Bitmap(arr >= threshold)
    path = bmp.trace(turdsize=turdsize, alphamax=alphamax, opticurve=1, opttolerance=opttolerance)

    contours = []
    for curve in path:
        ops = [("move", (curve.start_point.x, curve.start_point.y))]
        for seg in curve.segments:
            if seg.is_corner:
                ops.append(("line", (seg.c.x, seg.c.y)))
                ops.append(("line", (seg.end_point.x, seg.end_point.y)))
            else:
                ops.append(("curve", (seg.c1.x, seg.c1.y), (seg.c2.x, seg.c2.y),
                            (seg.end_point.x, seg.end_point.y)))
        ops.append(("close",))
        contours.append(ops)
    return contours


def transform_contours(contours, m, offset=(0, 0)):
    """Map contour ops from pixel coords to font units via affine Transform m.

    Coordinates are rounded to integers: the original font stores integer
    outlines in its CFF charstrings, and integer output also keeps xMin/yMax
    (hence hmtx lsb / vmtx tsb) exactly equal to the real outline bounds.
    """
    dx, dy = offset

    def tx(pt):
        x, y = m.transformPoint(pt)
        return (int(round(x)) + dx, int(round(y)) + dy)

    out = []
    for contour in contours:
        mapped = []
        for op in contour:
            if op[0] == "close":
                mapped.append(("close",))
            elif op[0] == "curve":
                mapped.append(("curve", tx(op[1]), tx(op[2]), tx(op[3])))
            else:
                mapped.append((op[0], tx(op[1])))
        out.append(mapped)
    return out


def clamp_shift(bounds, bbox):
    """Offset keeping the outline inside the font's original bounding box.

    The original font keeps every glyph inside its FontBBox, and that box drives
    head/hhea extremes (minLeftSideBearing, xMaxExtent ...). Generated glyphs are
    shifted by a few units when they overshoot, so adding them never widens the
    box and the original metrics stay untouched.
    """
    if bounds is None:
        return (0, 0)
    x0, y0, x1, y1 = bounds
    bx0, by0, bx1, by1 = bbox
    # Bezier extrema may sit between control points at fractional coordinates,
    # so round outwards (ceil / floor) instead of truncating.
    dx = dy = 0
    if x0 + dx < bx0:
        dx = int(math.ceil(bx0 - x0))
    elif x1 + dx > bx1:
        dx = int(math.floor(bx1 - x1))
    if y0 + dy < by0:
        dy = int(math.ceil(by0 - y0))
    elif y1 + dy > by1:
        dy = int(math.floor(by1 - y1))
    return (dx, dy)


def draw_to_charstring(contours, width, private, global_subrs):
    """Build a CFF T2 charstring from cubic contours (already in font units)."""
    pen = T2CharStringPen(width, None)
    for ops in contours:
        for op in ops:
            if op[0] == "move":
                pen.moveTo(op[1])
            elif op[0] == "line":
                pen.lineTo(op[1])
            elif op[0] == "curve":
                pen.curveTo(op[1], op[2], op[3])
            elif op[0] == "close":
                pen.closePath()
    return pen.getCharString(private=private, globalSubrs=global_subrs)


def charstring_bounds(charstring):
    """Exact outline bounds of a charstring (bezier extrema, not control points)."""
    from fontTools.pens.boundsPen import BoundsPen
    pen = BoundsPen(None)
    charstring.draw(pen)
    return pen.bounds


def render_layout_info(font_path, resolution):
    """Replicate GlyphRenderer geometry: global offset + baseline in pixels."""
    renderer = GlyphRenderer(str(font_path), resolution)
    ox, oy = renderer._global_offset
    probe = ImageFont.truetype(str(font_path), int(resolution * RENDER_FONT_SIZE_RATIO))
    ascent, _ = probe.getmetrics()
    return ox, oy, oy + ascent


def collect_generated(dirs, limit=0):
    """Collect PNG paths per codepoint, keeping every candidate in order.

    Later directories act as fallbacks: if a glyph traced from an earlier
    file comes out blank (the diffusion model occasionally draws nothing),
    the next candidate for that codepoint is tried.
    """
    entries = {}
    for d in dirs:
        for filename in sorted(os.listdir(d)):
            if not filename.lower().endswith(".png") or "_U+" not in filename:
                continue
            try:
                cp = int(os.path.splitext(filename)[0].split("_U+")[-1], 16)
            except ValueError:
                continue
            entries.setdefault(cp, []).append(os.path.join(d, filename))
    out = sorted(entries.items())
    return out[:limit] if limit > 0 else out


def find_kanji_fd(td):
    for i, fd in enumerate(td.FDArray):
        if KANJI_FD_HINT in str(fd.rawDict.get('FontName', '')):
            return i
    raise RuntimeError("Kanji FontDict not found in CFF FDArray")


def unindex_charstrings(cs):
    """Switch CharStrings from lazy INDEX mode to plain dict mode (name -> T2CharString)."""
    if not cs.charStringsAreIndexed:
        return
    objs = {}
    for name, idx in cs.charStrings.items():
        objs[name] = cs.charStringsIndex[idx]
    cs.charStrings = objs
    cs.charStringsAreIndexed = False


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    args = parse_args()

    print(f"Loading original font: {args.font}")
    # recalcTimestamp=False keeps head.modified untouched.
    font = TTFont(args.font, recalcTimestamp=False)
    # 新增/替换字形都限制在原 FontBBox 内，无需重算全局 bbox；
    # 关掉 recalcBBoxes 后 CFF 保存从 ~16s 降到 0.3s，且原有 head/hhea 指标逐字节保持不变。
    font.recalcBBoxes = False
    if font.sfntVersion != "OTTO":
        raise RuntimeError("This script only supports CFF-flavoured OpenType fonts (sfntVersion=OTTO).")

    upm = font["head"].unitsPerEm
    td = font["CFF "].cff.topDictIndex[0]
    hmtx, vmtx, cmap_table = font["hmtx"], font["vmtx"], font["cmap"]
    best_cmap = font.getBestCmap()
    # Snapshot the glyph order BEFORE touching the CFF charset. getGlyphOrder()
    # returns the very same list object as CFFTopDict.charset, so it must be
    # copied: appending to the charset would otherwise mutate the snapshot too.
    old_order = list(font.getGlyphOrder())
    vorigin = font["VORG"].defaultVertOriginY if "VORG" in font else font["vhea"].ascent
    orig_bbox = (font["head"].xMin, font["head"].yMin, font["head"].xMax, font["head"].yMax)
    print(f"  upm={upm} glyphs={font['maxp'].numGlyphs} vertOriginY={vorigin} "
          f"isCID={'ROS' in td.rawDict}")

    kanji_fd = find_kanji_fd(td)
    private = td.FDArray[kanji_fd].Private
    print(f"  Kanji FD index={kanji_fd} defaultWidthX={getattr(private, 'defaultWidthX', None)}")

    # default full-em advance taken from an existing CJK glyph
    ref_glyph = best_cmap.get(0x4E2D) or best_cmap.get(0x4E00)
    default_adv = hmtx[ref_glyph][0]
    print(f"  default full-em advance={default_adv}")

    # ---- layout mapping (pixel -> font units) ------------------------------
    ox, oy, baseline_px = render_layout_info(args.font, args.resolution)
    fs_px = int(args.resolution * RENDER_FONT_SIZE_RATIO)
    scale = upm / fs_px
    m = Transform(scale, 0, 0, -scale, -ox * scale, baseline_px * scale)
    print(f"  mapping offset=({ox},{oy}) baseline_px={baseline_px} scale={scale:.4f}")

    # ---- collect and trace --------------------------------------------------
    entries = collect_generated(args.generated_dir, args.limit)
    print(f"Generated PNGs found: {len(entries)}")

    cs = td.CharStrings
    unindex_charstrings(cs)
    global_subrs = getattr(td, "GlobalSubrs", None)

    next_cid = font["maxp"].numGlyphs
    added, skipped_existing, skipped_blank, shifted, replaced = [], 0, [], [], []
    gid_map = {name: idx for idx, name in enumerate(old_order)}
    fd_select = td.FDSelect.gidArray
    privates = [fd.Private for fd in td.FDArray]

    t0 = time.time()
    for i, (cp, paths) in enumerate(entries):
        existing = best_cmap.get(cp)
        if existing and not args.overwrite:
            skipped_existing += 1
            continue

        # keep the glyph's original FontDict (and therefore its private dict /
        # advance is compatible) when replacing an existing glyph
        if existing:
            fd_idx = fd_select[gid_map[existing]]
            priv = privates[fd_idx]
            adv = hmtx[existing][0]
            vadv = vmtx[existing][0]
        else:
            fd_idx = kanji_fd
            priv = private
            adv = vadv = default_adv

        charstring = bounds = None
        for path in paths:  # try candidates until one yields real outlines
            contours = trace_contours(Image.open(path).convert("L"))
            if not contours:
                continue
            candidate = draw_to_charstring(transform_contours(contours, m), adv, priv, global_subrs)
            b = charstring_bounds(candidate)
            if b is None:
                continue
            shift = clamp_shift(b, orig_bbox)
            if shift != (0, 0):
                shifted.append((cp, b, shift))
                candidate = draw_to_charstring(transform_contours(contours, m, shift), adv, priv,
                                               global_subrs)
                b = charstring_bounds(candidate)
            charstring, bounds = candidate, b
            break
        if charstring is None:
            skipped_blank.append(cp)
            continue

        xmin, ymin, xmax, ymax = bounds

        if existing:
            charstring.fdSelectIndex = fd_idx
            cs.charStrings[existing] = charstring
            hmtx[existing] = (adv, int(round(xmin)))
            vmtx[existing] = (vadv, int(round(vorigin - ymax)))
            replaced.append(cp)
        else:
            name = f"cid{next_cid:05d}"
            charstring.fdSelectIndex = fd_idx
            cs.charStrings[name] = charstring
            added.append({
                "cp": cp,
                "name": name,
                "cid": next_cid,
                "xmin": xmin,
                "ymax": ymax,
                "adv": adv,
                "vadv": vadv,
            })
            next_cid += 1

        if (i + 1) % 500 == 0:
            print(f"  traced {i + 1}/{len(entries)} ({time.time() - t0:.0f}s)")

    print(f"Prepared {len(added)} new + {len(replaced)} replaced glyphs in {time.time() - t0:.1f}s "
          f"(already-in-font={skipped_existing}, blank={len(skipped_blank)})")
    if replaced:
        print(f"  replaced: {''.join(chr(c) for c in replaced[:80])}"
              + (' ...' if len(replaced) > 80 else ''))
    if shifted:
        print(f"  shifted {len(shifted)} glyph(s) to stay inside the original bbox "
              f"{orig_bbox}: " + ", ".join(f"{chr(cp)}{sh}" for cp, _, sh in shifted[:10]))
    if skipped_blank:
        print("  blank glyphs skipped:", "".join(chr(c) for c in skipped_blank))

    if not added and not replaced:
        print("Nothing to do, aborting.")
        return

    # ---- register NEW glyphs in charset / FDSelect / metrics / cmap --------
    for item in added:
        td.charset.append(item["name"])
        td.FDSelect.gidArray.append(kanji_fd)
        # hmtx lsb must equal the glyph xMin; vmtx tsb = vertOriginY - yMax
        hmtx[item["name"]] = (item["adv"], int(round(item["xmin"])))
        vmtx[item["name"]] = (item["vadv"], int(round(vorigin - item["ymax"])))

    td.rawDict["CIDCount"] = next_cid

    for table in cmap_table.tables:
        if table.isUnicode():
            for item in added:
                table.cmap[item["cp"]] = item["name"]

    if added:
        font.setGlyphOrder(old_order + [item["name"] for item in added])

    font.save(args.output)
    print(f"Saved font: {args.output}")
    print(f"Total glyphs: {font['maxp'].numGlyphs}  (new {len(added)}, replaced {len(replaced)})")


if __name__ == "__main__":
    main()
