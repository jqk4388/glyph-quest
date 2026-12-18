#!/usr/bin/env python3
"""zi2zi-JiT 批量候选采样 worker。

stdin 接收一行 JSON：
  {"items": [{"cp": 27721, "seed": 1}], "n": 3,
   "font": "base.otf", "content_font": "SourceHanSerif.otf"}
stdout 每个候选一行 JSON：
  {"cp": 27721, "png_base64": "...", "kind": "model"}

这里不做 OCR 对错判定，也不指定正确答案；同一批字只加载一次 checkpoint。
"""
import argparse
import base64
import io
import json
import os
import random
import sys
import time


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument('--repo', default=os.environ.get('ZI2ZI_ROOT', '.'))
    p.add_argument('--checkpoint', required=True)
    p.add_argument('--style-dir', default=None, help='训练集目录（取风格参考图）')
    p.add_argument('--device', default='auto')
    p.add_argument('--resolution', type=int, default=256)
    return p.parse_args()


def emit(payload):
    print(json.dumps(payload), flush=True)


def main():
    args = parse_args()
    repo = os.path.abspath(args.repo)
    sys.path.insert(0, repo)

    import numpy as np
    import torch
    from fontTools.ttLib import TTFont
    from PIL import Image

    from data_processing.font_utils import GlyphRenderer
    from denoiser import Denoiser
    from util.lora_utils import _is_lora_state_dict, inject_lora

    payload = json.loads(sys.stdin.read() or '{}')
    items = payload.get('items')
    if not items:
        items = [{'cp': int(payload['cp']), 'seed': payload.get('seed')}]
    items = [{'cp': int(item['cp']), 'seed': item.get('seed')} for item in items]
    n = max(1, min(16, int(payload.get('n') or 3)))
    content_font = payload.get('content_font')
    style_dir = payload.get('style_dir') or args.style_dir

    if args.device == 'auto':
        device = 'cuda' if torch.cuda.is_available() else ('mps' if torch.backends.mps.is_available() else 'cpu')
    else:
        device = args.device

    load_started = time.monotonic()
    emit({'event': 'loading_model'})
    checkpoint = torch.load(args.checkpoint, map_location='cpu', weights_only=False)
    ckpt_args = checkpoint['args']
    model = Denoiser(ckpt_args)
    state = checkpoint.get('model_ema1') or checkpoint.get('model') or checkpoint
    if _is_lora_state_dict(state):
        targets = [t.strip() for t in getattr(ckpt_args, 'lora_targets', 'qkv,proj,w12,w3').split(',') if t.strip()]
        inject_lora(model.net, targets,
                    r=getattr(ckpt_args, 'lora_r', 32),
                    alpha=getattr(ckpt_args, 'lora_alpha', 32),
                    dropout=0.0)
    missing, unexpected = model.load_state_dict(state, strict=False)
    if _is_lora_state_dict(state) and (missing or unexpected):
        raise RuntimeError('LoRA load mismatch: missing=%d unexpected=%d' % (len(missing), len(unexpected)))
    model.to(device).eval()
    model.cfg_scale = getattr(ckpt_args, 'cfg', 4.0)
    model.steps = getattr(ckpt_args, 'num_sampling_steps', 50)
    model.method = getattr(ckpt_args, 'sampling_method', 'heun')
    model.cfg_interval = (getattr(ckpt_args, 'interval_min', 0.0),
                          getattr(ckpt_args, 'interval_max', 1.0))

    res = args.resolution
    content_renderer = GlyphRenderer(content_font, res)
    refs = []
    font_idx = 0
    if style_dir and os.path.isdir(style_dir):
        for name in sorted(os.listdir(style_dir)):
            path = os.path.join(style_dir, name)
            if not os.path.isdir(path) or name.startswith('.'):
                continue
            imgs = [os.path.join(path, f) for f in sorted(os.listdir(path))
                    if f.lower().endswith(('.png', '.jpg', '.jpeg')) and '_U+' in f]
            if imgs:
                # 与 workbench.load_style_refs 一致：目录 0001_* 对应 font_idx 0。
                font_idx = int(name.split('_')[0]) - 1
                refs = imgs
                break

    # 无训练集时与原工作台相同，font_idx=0，并用原字体其他汉字作风格参考。
    style_renderer = None
    ref_pool = []
    if not refs:
        style_renderer = GlyphRenderer(payload['font'], res)
        font = TTFont(payload['font'], lazy=True)
        try:
            ref_pool = sorted(cp for cp in (font.getBestCmap() or {})
                              if 0x3400 <= cp <= 0x9FFF)
        finally:
            font.close()
        if not ref_pool:
            raise RuntimeError('工作字体没有可用的风格参考字')

    emit({'event': 'model_ready', 'font_idx': font_idx,
          'style_mode': 'dataset' if refs else 'font', 'device': str(device),
          'method': model.method, 'steps': model.steps, 'cfg': model.cfg_scale,
          'seconds': round(time.monotonic() - load_started, 2)})
    font_labels = torch.tensor([font_idx], dtype=torch.long, device=device)
    char_labels = torch.tensor([0], dtype=torch.long, device=device)
    device_type = 'cuda' if str(device).startswith('cuda') else str(device).split(':')[0]

    for item_index, item in enumerate(items):
        cp = item['cp']
        emit({'event': 'glyph_start', 'cp': cp,
              'glyph': item_index + 1, 'glyph_total': len(items)})
        content = content_renderer.render(cp)
        if content is None:
            emit({'cp': cp, 'error': 'content font cannot render U+%04X' % cp})
            continue
        content_t = torch.from_numpy(np.array(content).transpose(2, 0, 1)[None].copy()) \
            .float().to(device) / 255.0 * 2.0 - 1.0
        seed = item.get('seed')
        rng = random.Random((int(seed) if seed is not None else time.time_ns()) ^ cp)

        for sample_idx in range(n):
            sample_started = time.monotonic()
            emit({'event': 'sample_start', 'cp': cp,
                  'sample': sample_idx + 1, 'total': n})
            if refs:
                ref_img = Image.open(rng.choice(refs)).convert('RGB')
                ref = ref_img.crop((512, 0, 640, 128)).resize((128, 128), Image.LANCZOS)
            else:
                ref = None
                for _attempt in range(30):
                    rcp = rng.choice(ref_pool)
                    if rcp == cp and len(ref_pool) > 1:
                        continue
                    img = style_renderer.render(rcp)
                    if img is not None:
                        ref = img.resize((128, 128), Image.LANCZOS)
                        break
                if ref is None:
                    raise RuntimeError('风格参考渲染失败')
            style_t = torch.from_numpy(np.array(ref).transpose(2, 0, 1)[None].copy()) \
                .float().to(device) / 255.0 * 2.0 - 1.0
            def report_step(step, steps):
                if step == 1 or step % 5 == 0 or step == steps:
                    emit({'event': 'sample_step', 'cp': cp, 'sample': sample_idx + 1,
                          'total': n, 'step': step, 'steps': steps,
                          'seconds': round(time.monotonic() - sample_started, 2)})

            with torch.no_grad(), torch.amp.autocast(device_type, dtype=torch.bfloat16,
                                                      enabled=device_type == 'cuda'):
                gen = model.generate((font_labels, char_labels, style_t, content_t),
                                     progress=report_step)
            gen = ((gen + 1) / 2).detach().cpu().numpy()[0].transpose(1, 2, 0)
            arr = np.round(np.clip(gen * 255, 0, 255)).astype(np.uint8)
            img = Image.fromarray(arr)
            if img.size != (res, res):
                img = img.resize((res, res), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, 'PNG')
            emit({'event': 'candidate', 'cp': cp, 'kind': 'model',
                  'sample': sample_idx + 1, 'total': n,
                  'seconds': round(time.monotonic() - sample_started, 2),
                  'png_base64': base64.b64encode(buf.getvalue()).decode()})


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(json.dumps({'error': str(e)}), flush=True)
