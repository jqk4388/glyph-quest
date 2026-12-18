"""无限阅读修复流程：玩家标记 → 后台生成 → 人工取舍 → 原生字体替换 → 退出打包。"""
import datetime
import base64
import json
import os
import random
import re
import shutil
import threading
import time
import uuid

from fontTools.ttLib import TTFont

from . import articles, buildfont, candidates, config, ebooks

_lock = threading.RLock()
_sessions = {}
_gen_thread = None
_gen_wake = threading.Event()
_font_build_lock = threading.Lock()
_cmap_cache = None
_fonts_cache = None


def _fonts():
    """读取当前配置的 (base, ref, ref_index)，按值缓存避免重复解析。"""
    global _fonts_cache
    key = (config.base_font(), config.ref_font(), config.ref_index())
    if _fonts_cache != key:
        _fonts_cache = key
    return _fonts_cache


def _session_fonts(sess):
    """会话优先用创建时快照的字体；老存档缺字段时回退到当前配置。"""
    base, ref, index = _fonts()
    return (sess.get('base_font') or base,
            sess.get('ref_font') or ref,
            sess.get('ref_index') if sess.get('ref_index') is not None else index)


def _session_dir(sid):
    return os.path.join(config.SESSIONS, sid)


def _save(sess):
    path = os.path.join(_session_dir(sess['id']), 'session.json')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with _lock:
        sess['updated'] = time.time()
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(sess, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


def _load(sid):
    path = os.path.join(_session_dir(sid), 'session.json')
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _cmap():
    global _cmap_cache
    base = _fonts()[0]
    if _cmap_cache is not None and _cmap_cache[0] == base:
        return _cmap_cache[1]
    font = TTFont(base, lazy=True)
    try:
        cmap = set(font.getBestCmap() or {})
    finally:
        font.close()
    _cmap_cache = (base, cmap)
    return cmap


def _working_font(sess):
    return os.path.join(_session_dir(sess['id']), 'working.otf')


def _book_data(sess):
    path = os.path.join(_session_dir(sess['id']), 'book.json')
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _next_book_chapter(sess):
    meta = sess.get('book')
    if not meta or int(meta.get('cursor') or 0) >= int(meta.get('total') or 0):
        return None
    book = _book_data(sess)
    index = int(meta['cursor'])
    chapter = book['chapters'][index]
    meta['cursor'] = index + 1
    return {'title': chapter['title'], 'text': chapter['text'],
            'source': 'book', 'book_index': index}


def _new_round(sess):
    settings = config.get_settings()
    article = _next_book_chapter(sess)
    article_error = ''
    if article is None and settings.get('ai_enabled'):
        try:
            article = articles.generate_ai_article(settings, _cmap())
        except Exception as e:
            article_error = str(e)
            print('[article] AI 生成失败，使用内置文章：%s' % e, flush=True)
    if article is None:
        base = random.choice(articles.ARTICLES)
        article = dict(base)
        article['source'] = 'builtin'
        article['text'] = ''.join(ch for ch in article['text'] if ord(ch) in _cmap() or ch.isspace())
    idx = len(sess['rounds'])
    round_state = {
        'idx': idx, 'title': article['title'], 'text': article['text'],
        'source': article.get('source', 'builtin'), 'marked': [],
    }
    if article.get('book_index') is not None:
        round_state['book_index'] = int(article['book_index'])
    sess['rounds'].append(round_state)
    sess['article_error'] = article_error


def create_session(seed=None):
    config.validate_fonts()
    base, ref, ref_index = _fonts()
    sid = uuid.uuid4().hex[:8]
    sess = {
        'id': sid, 'seed': seed, 'created': time.time(), 'rounds': [], 'cursor': 0,
        'jobs': {}, 'replacements': {}, 'finished': False, 'packed': None,
        'font_version': 0, 'font_building': False, 'font_dirty': False, 'font_error': '',
        'article_error': '', 'saved': False, 'save_name': '', 'saved_at': 0, 'book': None,
        'base_font': base, 'ref_font': ref, 'ref_index': ref_index,
    }
    os.makedirs(_session_dir(sid), exist_ok=True)
    shutil.copyfile(base, _working_font(sess))
    _new_round(sess)
    _save(sess)
    with _lock:
        _sessions[sid] = sess
    return sess


def _upgrade_session(sess):
    """兼容自动错字版本留下的 session.json，并补齐中断后的默认字段。"""
    changed = False
    defaults = {
        'jobs': {}, 'replacements': {}, 'finished': False, 'packed': None,
        'font_version': 0, 'font_building': False, 'font_dirty': False,
        'font_error': '', 'article_error': '', 'saved': False, 'save_name': '', 'saved_at': 0,
        'book': None,
    }
    for key, value in defaults.items():
        if key not in sess:
            sess[key] = value.copy() if isinstance(value, dict) else value
            changed = True
    for round_state in sess.get('rounds', []):
        if 'marked' not in round_state:
            round_state['marked'] = []
            changed = True
    needs_book_index = any(r.get('source') == 'book' and r.get('book_index') is None
                           for r in sess.get('rounds', []))
    book_path = os.path.join(_session_dir(sess['id']), 'book.json')
    if needs_book_index and os.path.isfile(book_path):
        try:
            with open(book_path, encoding='utf-8') as f:
                chapters = json.load(f).get('chapters', [])
            indexes = {}
            for index, chapter in enumerate(chapters):
                indexes.setdefault((chapter.get('title'), chapter.get('text')), index)
            for round_state in sess.get('rounds', []):
                if round_state.get('source') != 'book' or round_state.get('book_index') is not None:
                    continue
                key = (round_state.get('title'), round_state.get('text'))
                if key in indexes:
                    round_state['book_index'] = indexes[key]
                    changed = True
        except (OSError, ValueError, TypeError):
            pass
    return changed


def get_session(sid):
    with _lock:
        if sid in _sessions:
            sess = _sessions[sid]
            if _upgrade_session(sess):
                _save(sess)
            return sess
    sess = _load(sid)
    if sess:
        upgraded = _upgrade_session(sess)
        resumed = False
        for job in sess.get('jobs', {}).values():
            if job.get('status') in ('pending', 'generating'):
                job['status'] = 'pending'
                job['phase'] = '已恢复排队'
                job['done'] = 0
                resumed = True
        if not os.path.exists(_working_font(sess)):
            shutil.copyfile(_session_fonts(sess)[0], _working_font(sess))
        with _lock:
            _sessions[sid] = sess
        if upgraded or resumed:
            _save(sess)
        if resumed:
            _ensure_generator()
            _gen_wake.set()
    return sess


def round_font_path(sess, idx=None):
    """所有文章都使用会话工作字体， replaced 字形也以原生字体轮廓渲染。"""
    return _working_font(sess)


def _round(sess):
    return sess['rounds'][sess['cursor']]


def _public_job(sess, job):
    cp = int(job['cp'])
    attempt = int(job.get('attempt', 1))
    status = job['status']
    total = int(job.get('total') or config.CANDIDATES_PER_GLYPH)
    done = total if status in ('ready', 'applied') else int(job.get('done') or 0)
    phase = job.get('phase') or {
        'pending': '排队中', 'generating': '准备生成', 'ready': '候选就绪',
        'applied': '已采用', 'error': '生成失败',
    }.get(status, status)
    return {
        'cp': cp, 'char': chr(cp), 'status': status, 'attempt': attempt,
        'model': os.path.basename(job.get('checkpoint') or ''),
        'checkpoint': job.get('checkpoint'), 'phase': phase, 'done': done, 'total': total,
        'error': job.get('error') or '', 'updated': job.get('updated', 0),
        'candidates': [{
            'id': c['id'], 'note': c.get('note') or '',
            'url': '/api/candidate/%s/%d/%s.png?variant=trace&v=%d'
                   % (sess['id'], cp, c['id'], attempt),
        } for c in job.get('candidates', [])] if job['status'] in ('ready', 'applied') else [],
    }


def public_state(sess):
    r = _round(sess)
    jobs = [_public_job(sess, job) for job in sess.get('jobs', {}).values()]
    jobs.sort(key=lambda j: (j['updated'], j['cp']))
    replaced = sorted(int(cp) for cp in sess.get('replacements', {}))
    book = dict(sess.get('book') or {}) or None
    if book:
        book['position'] = int(r['book_index']) + 1 if r.get('book_index') is not None else 0
    return {
        'id': sess['id'], 'round_index': sess['cursor'] + 1,
        'has_previous': sess['cursor'] > 0,
        'has_next_round': sess['cursor'] < len(sess['rounds']) - 1,
        'title': r['title'], 'text': r['text'], 'article_source': r.get('source', 'builtin'),
        'article_error': sess.get('article_error') or '',
        'selected': sorted(int(cp) for cp in r.get('marked', [])),
        'jobs': jobs,
        'ready_count': sum(j['status'] == 'ready' for j in jobs),
        'active_count': sum(j['status'] in ('pending', 'generating') for j in jobs),
        'replaced': replaced, 'replaced_count': len(replaced),
        'finished': sess.get('finished', False), 'packed': sess.get('packed'),
        'save_name': sess.get('save_name') or '', 'saved_at': sess.get('saved_at') or 0,
        'book': book,
        'created': sess['created'], 'elapsed': int(time.time() - sess['created']),
        'font_url': '/font/round/%s/working.otf?v=%d' % (sess['id'], sess.get('font_version', 0)),
        'font_family': 'InaSession_%s_%d' % (sess['id'], sess.get('font_version', 0)),
        'font_building': sess.get('font_building', False),
        'font_error': sess.get('font_error') or '',
        'generator': 'zi2zi',
    }


def tap(sess, cp):
    """只切换玩家自己的标记，不判定对错、不扣分。"""
    cp = int(cp)
    if cp not in _cmap() or chr(cp) not in _round(sess)['text']:
        return {'error': '这个字不在当前文章或字体中'}
    with _lock:
        marked = _round(sess).setdefault('marked', [])
        if cp in marked:
            marked.remove(cp)
            selected = False
        else:
            marked.append(cp)
            selected = True
        _save(sess)
    return {'result': 'selected' if selected else 'unselected', 'cp': cp,
            'state': public_state(sess)}


def _checkpoint(value=None):
    path = value or config.get_settings()['checkpoint']
    if not path or not os.path.isfile(path):
        raise ValueError('checkpoint 不存在，请在设置中选择模型')
    return os.path.abspath(path)


def submit(sess, cps=None, checkpoint=None):
    """把一批标记字加入后台队列；已有就绪候选不重复生成。"""
    cps = _round(sess).get('marked', []) if cps is None else cps
    checkpoint = _checkpoint(checkpoint)
    now = time.time()
    changed = []
    with _lock:
        for raw in dict.fromkeys(int(cp) for cp in cps):
            cp = int(raw)
            if cp not in _cmap():
                continue
            job = sess['jobs'].get(str(cp))
            if job and job['status'] in ('pending', 'generating', 'ready'):
                continue
            attempt = int(job.get('attempt', 0)) + 1 if job else 1
            sess['jobs'][str(cp)] = {
                'cp': cp, 'status': 'pending', 'attempt': attempt,
                'checkpoint': checkpoint, 'candidates': [], 'error': '',
                'phase': '排队中', 'done': 0, 'total': config.CANDIDATES_PER_GLYPH,
                'created': now, 'updated': now,
            }
            changed.append(cp)
        marked = _round(sess).setdefault('marked', [])
        _round(sess)['marked'] = [cp for cp in marked if cp not in changed]
        _save(sess)
    if changed:
        _ensure_generator()
        _gen_wake.set()
    return {'submitted': changed, 'state': public_state(sess)}


def requeue(sess, cp, checkpoint=None):
    """玩家认为候选不对时，用新 seed 进入下一批；可切换 checkpoint。"""
    cp = int(cp)
    job = sess['jobs'].get(str(cp))
    if not job:
        raise ValueError('这个字尚未提交过')
    if job['status'] == 'generating':
        return {'error': '当前批次正在生成，完成后才能换模型重试'}
    with _lock:
        job['attempt'] = int(job.get('attempt', 0)) + 1
        job['status'] = 'pending'
        job['checkpoint'] = _checkpoint(checkpoint)
        job['candidates'] = []
        job['error'] = ''
        job['phase'] = '排队中'
        job['done'] = 0
        job['total'] = config.CANDIDATES_PER_GLYPH
        job['updated'] = time.time()
        _save(sess)
    _ensure_generator()
    _gen_wake.set()
    return {'result': 'queued', 'state': public_state(sess)}


def candidates_for(sess, cp):
    job = sess['jobs'].get(str(int(cp)))
    if not job:
        return []
    return _public_job(sess, job)['candidates']


def candidate_png(sess, cp, cand_id, variant='trace'):
    job = sess['jobs'].get(str(int(cp)))
    if not job or not any(c['id'] == cand_id for c in job.get('candidates', [])):
        return None
    name = ('preview_' if variant == 'preview' else '') + cand_id + '.png'
    path = os.path.join(_session_dir(sess['id']), 'candidates', str(int(cp)),
                        str(job['attempt']), name)
    if not os.path.isfile(path):
        return None
    with open(path, 'rb') as f:
        return f.read()


def previous_round(sess):
    """按阅读历史返回上一篇，不重新生成文章。"""
    if sess['cursor'] <= 0:
        return {'error': '已经是第一篇'}
    sess['cursor'] -= 1
    _save(sess)
    return {'state': public_state(sess)}


def next_round(sess):
    """优先前进到已读历史，到达末尾后才追加新书章节或 AI 文章。"""
    if sess['cursor'] < len(sess['rounds']) - 1:
        sess['cursor'] += 1
    else:
        _new_round(sess)
        sess['cursor'] += 1
    _save(sess)
    return {'state': public_state(sess)}


def open_book(sess, filename, encoded):
    """解析并分段保存电子书，当前文章立即切换到第一段。"""
    filename = os.path.basename(str(filename or ''))[:120]
    if not filename.lower().endswith(('.txt', '.epub')):
        raise ValueError('只支持 TXT 或 EPUB 电子书')
    if not encoded or len(encoded) > 60_000_000:
        raise ValueError('电子书为空或超过 40 MB')
    try:
        data = base64.b64decode(encoded, validate=True)
    except Exception:
        raise ValueError('电子书传输数据无效')
    if not data or len(data) > 40 * 1024 * 1024:
        raise ValueError('电子书为空或超过 40 MB')
    parsed = ebooks.parse_book(filename, data)
    chapters = []
    cmap = _cmap()
    for chapter in parsed['chapters']:
        text = ''.join(ch for ch in chapter['text'] if ord(ch) in cmap or ch.isspace())
        text = re.sub(r'\n{3,}', '\n\n', text).strip()
        if len(re.sub(r'\s+', '', text)) >= 20:
            chapters.append({'title': chapter.get('title') or parsed['title'], 'text': text})
    if not chapters:
        raise ValueError('电子书中没有足够的当前字体可渲染文字')
    book = {'title': parsed['title'], 'chapters': chapters}
    path = os.path.join(_session_dir(sess['id']), 'book.json')
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(book, f, ensure_ascii=False)
    os.replace(tmp, path)
    first = chapters[0]
    with _lock:
        sess['book'] = {'filename': filename, 'title': parsed['title'],
                        'cursor': 1, 'total': len(chapters)}
        current = _round(sess)
        sess['rounds'] = sess['rounds'][:sess['cursor'] + 1]
        sess['rounds'][sess['cursor']] = {
            'idx': current['idx'], 'title': first['title'], 'text': first['text'],
            'source': 'book', 'marked': [], 'book_index': 0,
        }
        sess['article_error'] = ''
        _save(sess)
    print('[book] %s 打开 %s：%d 段' % (sess['id'], filename, len(chapters)), flush=True)
    return {'state': public_state(sess)}


def book_toc(sess):
    if not sess.get('book'):
        raise ValueError('当前还没有打开电子书')
    book = _book_data(sess)
    current = _round(sess).get('book_index')
    chapters = [{'index': index, 'title': chapter['title'], 'current': index == current}
                for index, chapter in enumerate(book['chapters'])]
    return {'title': book['title'], 'chapters': chapters,
            'position': int(current) + 1 if current is not None else 0}


def open_book_chapter(sess, index):
    """跳到目录中的任意片段，同时保留下一跳和前后翻页历史。"""
    if not sess.get('book'):
        raise ValueError('当前还没有打开电子书')
    book = _book_data(sess)
    index = int(index)
    if index < 0 or index >= len(book['chapters']):
        raise ValueError('目录序号超出范围')
    current = _round(sess)
    if current.get('source') == 'book' and current.get('book_index') == index:
        return {'state': public_state(sess)}
    chapter = book['chapters'][index]
    with _lock:
        sess['rounds'] = sess['rounds'][:sess['cursor'] + 1]
        idx = len(sess['rounds'])
        sess['rounds'].append({
            'idx': idx, 'title': chapter['title'], 'text': chapter['text'],
            'source': 'book', 'marked': [], 'book_index': index,
        })
        sess['cursor'] = idx
        sess['book']['cursor'] = index + 1
        sess['article_error'] = ''
        _save(sess)
    return {'state': public_state(sess)}


def _save_name(sess, name=None):
    name = re.sub(r'[\x00-\x1f<>\\/:*?"|]+', '', str(name or '')).strip()[:40]
    if name:
        return name
    stamp = datetime.datetime.now().strftime('%m-%d %H:%M')
    return '%s · %s' % (_round(sess)['title'], stamp)


def save_game(sess, name=None):
    with _lock:
        sess['saved'] = True
        sess['save_name'] = _save_name(sess, name)
        sess['saved_at'] = time.time()
        _save(sess)
    return {'saved': True, 'name': sess['save_name'], 'state': public_state(sess)}


def list_saves():
    items = []
    for name in os.listdir(config.SESSIONS):
        if not re.fullmatch(r'[0-9a-f]{8}', name):
            continue
        try:
            sess = _load(name)
        except (OSError, ValueError):
            continue
        if not sess or not sess.get('saved') or sess.get('packed'):
            continue
        cursor = min(int(sess.get('cursor') or 0), max(0, len(sess.get('rounds') or []) - 1))
        rounds = sess.get('rounds') or []
        current = rounds[cursor] if rounds else {}
        jobs = list((sess.get('jobs') or {}).values())
        items.append({
            'id': name, 'name': sess.get('save_name') or '未命名存档',
            'saved_at': sess.get('saved_at') or sess.get('updated') or sess.get('created') or 0,
            'title': current.get('title') or '无标题', 'round': cursor + 1,
            'replaced': len(sess.get('replacements') or {}),
            'active': sum(j.get('status') in ('pending', 'generating') for j in jobs),
            'finished': bool(sess.get('finished')),
            'book': (sess.get('book') or {}).get('filename') or '',
        })
    return sorted(items, key=lambda item: -item['saved_at'])


def open_save(sid):
    sess = get_session(sid)
    if not sess or not sess.get('saved'):
        raise ValueError('存档不存在')
    if sess.get('packed'):
        raise ValueError('这个存档已经导出字体，不能继续修改')
    with _lock:
        sess['finished'] = False
        _save(sess)
    return sess


def quit_without_export(sess):
    """退出阅读但保留服务器存档，不执行矢量化或字体导出。"""
    with _lock:
        sess['saved'] = True
        sess['save_name'] = _save_name(sess, sess.get('save_name'))
        sess['saved_at'] = time.time()
        sess['finished'] = True
        _save(sess)
    return {'quit': True, 'state': public_state(sess)}


def pick(sess, cp, cand_id):
    """采用候选只代表玩家选择，不做隐藏答案判定。"""
    cp = int(cp)
    job = sess['jobs'].get(str(cp))
    if not job or job['status'] != 'ready':
        return {'error': '候选尚未生成完成'}
    cand = next((c for c in job.get('candidates', []) if c['id'] == cand_id), None)
    if not cand:
        return {'error': '候选不存在'}
    data = candidate_png(sess, cp, cand_id, 'trace')
    if not data:
        return {'error': '候选位图不存在'}
    stage = os.path.join(_session_dir(sess['id']), 'staged')
    os.makedirs(stage, exist_ok=True)
    trace_path = os.path.join(stage, '0000_U+%04X.png' % cp)
    tmp = trace_path + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(data)
    os.replace(tmp, trace_path)
    with _lock:
        sess['replacements'][str(cp)] = {
            'candidate': cand_id, 'checkpoint': job['checkpoint'], 'attempt': job['attempt'],
        }
        job['status'] = 'applied'
        job['phase'] = '已采用'
        job['updated'] = time.time()
        _save(sess)
    _schedule_font_build(sess)
    return {'applied': True, 'cp': cp, 'state': public_state(sess)}


def unpick(sess, cp):
    """撤销采用：删除该字的暂存轮廓，保留候选供玩家重新选择。"""
    cp = int(cp)
    with _lock:
        job = sess['jobs'].get(str(cp))
        if not job or job['status'] != 'applied' or str(cp) not in sess['replacements']:
            return {'error': '这个字当前没有可撤销的采用记录'}
        del sess['replacements'][str(cp)]
        job['status'] = 'ready'
        job['phase'] = '候选就绪'
        job['updated'] = time.time()
        trace_path = os.path.join(_session_dir(sess['id']), 'staged', '0000_U+%04X.png' % cp)
        if os.path.exists(trace_path):
            os.remove(trace_path)
        _save(sess)
    _schedule_font_build(sess)
    return {'undone': True, 'cp': cp, 'state': public_state(sess)}


def _make_generator(settings, sess):
    base, ref, ref_index = _session_fonts(sess)
    return candidates.build_generator(
        'zi2zi', base, ref, ref_index,
        repo=settings['zi2zi_repo'], style_dir=settings['style_dir'],
        device=settings['device'])


def _next_gen_batch():
    with _lock:
        for sess in _sessions.values():
            pending = [j for j in sess.get('jobs', {}).values() if j.get('status') == 'pending']
            if not pending:
                continue
            pending.sort(key=lambda j: (j.get('created', 0), int(j['cp'])))
            checkpoint = pending[0]['checkpoint']
            batch = [j for j in pending if j['checkpoint'] == checkpoint]
            for job in batch:
                job['status'] = 'generating'
                job['phase'] = '等待生成进程'
                job['done'] = 0
                job['total'] = config.CANDIDATES_PER_GLYPH
                job['updated'] = time.time()
            _save(sess)
            return sess, checkpoint, [(int(j['cp']), int(j['attempt'])) for j in batch]
    return None


def _store_generated(sess, checkpoint, batch, grouped=None, error=None):
    with _lock:
        for cp, attempt in batch:
            job = sess['jobs'].get(str(cp))
            if not job or int(job['attempt']) != attempt:
                continue
            try:
                if error:
                    raise RuntimeError(error)
                cands = (grouped or {}).get(cp) or []
                if len(cands) < config.CANDIDATES_PER_GLYPH:
                    raise RuntimeError('模型只返回 %d 个候选，请重试' % len(cands))
                out_dir = os.path.join(_session_dir(sess['id']), 'candidates', str(cp), str(attempt))
                os.makedirs(out_dir, exist_ok=True)
                records = []
                for i, cand in enumerate(cands[:config.CANDIDATES_PER_GLYPH]):
                    cid = 'a%d_%d' % (attempt, i)
                    with open(os.path.join(out_dir, cid + '.png'), 'wb') as f:
                        f.write(cand.trace_png)
                    with open(os.path.join(out_dir, 'preview_' + cid + '.png'), 'wb') as f:
                        f.write(cand.preview_png)
                    records.append({'id': cid, 'note': '采样 %d' % (i + 1)})
                job['candidates'] = records
                job['status'] = 'ready'
                job['phase'] = '候选就绪'
                job['done'] = len(records)
                job['total'] = config.CANDIDATES_PER_GLYPH
                job['error'] = ''
            except Exception as e:
                job['status'] = 'error'
                job['phase'] = '生成失败'
                job['error'] = str(e)
                job['candidates'] = []
            job['updated'] = time.time()
        _save(sess)


def _generation_progress(sess, checkpoint, batch, event):
    kind = event.get('event') or ('error' if event.get('error') else '')
    event_cp = event.get('cp')
    changed = False
    with _lock:
        for cp, attempt in batch:
            if event_cp is not None and int(event_cp) != cp:
                continue
            job = sess['jobs'].get(str(cp))
            if (not job or int(job['attempt']) != attempt or
                    job.get('checkpoint') != checkpoint or job['status'] != 'generating'):
                continue
            if kind == 'process_start':
                job['phase'] = '正在启动生成进程'
            elif kind == 'loading_model':
                job['phase'] = '正在加载模型（仅每批一次）'
            elif kind == 'model_ready':
                job['phase'] = '模型已加载，准备采样'
            elif kind == 'glyph_start':
                job['phase'] = '准备内容图与风格参考'
            elif kind == 'sample_start':
                job['done'] = max(0, int(event.get('sample') or 1) - 1)
                job['total'] = int(event.get('total') or config.CANDIDATES_PER_GLYPH)
                job['phase'] = '正在生成候选 %d/%d' % (job['done'] + 1, job['total'])
            elif kind == 'sample_step':
                sample = int(event.get('sample') or 1)
                job['done'] = max(0, sample - 1)
                job['total'] = int(event.get('total') or config.CANDIDATES_PER_GLYPH)
                job['phase'] = '候选 %d/%d · 采样 %d/%d 步' % (
                    sample, job['total'], int(event.get('step') or 0),
                    int(event.get('steps') or 0))
            elif kind == 'candidate':
                job['done'] = int(event.get('sample') or job.get('done') or 0)
                job['total'] = int(event.get('total') or config.CANDIDATES_PER_GLYPH)
                job['phase'] = '已完成候选 %d/%d' % (job['done'], job['total'])
            elif kind == 'error':
                job['phase'] = '生成进程报错'
            else:
                continue
            job['updated'] = time.time()
            changed = True
        if changed:
            _save(sess)


def _generation_loop():
    while True:
        try:
            batch = _next_gen_batch()
        except Exception as e:
            # 单个旧会话或损坏记录不能永久杀死整个后台生成服务。
            print('[queue] 读取队列失败，2 秒后重试：%r' % e, flush=True)
            _gen_wake.wait(2)
            _gen_wake.clear()
            continue
        if batch is None:
            _gen_wake.wait(2)
            _gen_wake.clear()
            continue
        sess, checkpoint, items = batch
        print('[queue] %s: %d 字 × 3 候选，模型 %s' %
              (sess['id'], len(items), os.path.basename(checkpoint)), flush=True)
        started = time.monotonic()
        try:
            settings = config.get_settings()
            generator = _make_generator(settings, sess)

            def on_progress(event):
                _generation_progress(sess, checkpoint, items, event)
                kind = event.get('event') or 'error'
                cp = event.get('cp')
                target = ' U+%04X' % int(cp) if cp is not None else ''
                details = []
                if event.get('glyph'):
                    details.append('字=%s/%s' % (event['glyph'], event.get('glyph_total')))
                if event.get('sample'):
                    details.append('候选=%s/%s' % (event['sample'], event.get('total')))
                if event.get('step'):
                    details.append('步=%s/%s' % (event['step'], event.get('steps')))
                if kind == 'model_ready':
                    details.extend([
                        '设备=' + str(event.get('device')),
                        '采样器=' + str(event.get('method')),
                        '总步数=' + str(event.get('steps')),
                        'CFG=' + str(event.get('cfg')),
                        'font_idx=' + str(event.get('font_idx')),
                    ])
                if event.get('seconds') is not None:
                    details.append('阶段耗时=%.2fs' % float(event['seconds']))
                if event.get('error'):
                    details.append(str(event['error']))
                print('[gen] %s +%.1fs %s%s %s' %
                      (sess['id'], time.monotonic() - started, kind, target,
                       ' '.join(details)), flush=True)

            grouped = generator.generate_batch(
                [{'cp': cp, 'seed': int(time.time_ns() & 0x7FFFFFFF) + attempt}
                 for cp, attempt in items],
                config.CANDIDATES_PER_GLYPH, checkpoint, progress=on_progress)
            _store_generated(sess, checkpoint, items, grouped=grouped)
            results = []
            for cp, _attempt in items:
                job = sess['jobs'].get(str(cp)) or {}
                result = 'U+%04X=%s' % (cp, job.get('status', 'missing'))
                if job.get('error'):
                    result += '（%s）' % job['error']
                results.append(result)
            print('[queue] %s 批次结束，总耗时 %.1fs｜%s' %
                  (sess['id'], time.monotonic() - started, '；'.join(results)), flush=True)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print('[queue] %s 生成失败，已用 %.1fs：%r' %
                  (sess['id'], time.monotonic() - started, e), flush=True)
            _store_generated(sess, checkpoint, items, error=str(e))


def _ensure_generator():
    global _gen_thread
    with _lock:
        if _gen_thread is None or not _gen_thread.is_alive():
            _gen_thread = threading.Thread(target=_generation_loop, daemon=True,
                                           name='glyph-generator')
            _gen_thread.start()


def _schedule_font_build(sess):
    with _lock:
        if sess.get('font_building'):
            sess['font_dirty'] = True
            _save(sess)
            return
        sess['font_building'] = True
        sess['font_dirty'] = False
        _save(sess)
    threading.Thread(target=_font_build_loop, args=(sess['id'],), daemon=True,
                     name='font-builder-' + sess['id']).start()


def _font_build_loop(sid):
    while True:
        sess = get_session(sid)
        if not sess:
            return
        stage = os.path.join(_session_dir(sid), 'staged')
        snapshot = os.path.join(_session_dir(sid), 'font_stage')
        with _lock:
            shutil.rmtree(snapshot, ignore_errors=True)
            shutil.copytree(stage, snapshot)
        tmp = os.path.join(_session_dir(sid), 'working.next.otf')
        try:
            with _font_build_lock:
                if os.listdir(snapshot):
                    buildfont.assemble(_session_fonts(sess)[0], snapshot, tmp)
                else:
                    shutil.copyfile(_session_fonts(sess)[0], tmp)
            os.replace(tmp, _working_font(sess))
            with _lock:
                sess['font_version'] = int(sess.get('font_version', 0)) + 1
                sess['font_error'] = ''
        except Exception as e:
            print('[font] 工作字体更新失败：%r' % e, flush=True)
            with _lock:
                sess['font_error'] = str(e)
        with _lock:
            if sess.get('font_dirty'):
                sess['font_dirty'] = False
                _save(sess)
                continue
            sess['font_building'] = False
            _save(sess)
            return


def package(sess):
    """随时退出并打包全部已采用候选；文件名和内部家族名都带游戏退出时间。"""
    if sess.get('packed'):
        return {'packed': sess['packed'], 'state': public_state(sess)}
    png_by_cp = {}
    for raw in sess.get('replacements', {}):
        cp = int(raw)
        path = os.path.join(_session_dir(sess['id']), 'staged', '0000_U+%04X.png' % cp)
        if os.path.isfile(path):
            with open(path, 'rb') as f:
                png_by_cp[cp] = f.read()
    if not png_by_cp:
        return {'error': '还没有采用任何候选字形，无需打包'}
    with _font_build_lock:
        base_font = _session_fonts(sess)[0]
        stage = os.path.join(_session_dir(sess['id']), 'package', 'stage')
        buildfont.stage_bitmaps(png_by_cp, stage)
        info = buildfont.font_info(base_font)
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        family = (info['family'] or 'GlyphQuest') + '-' + stamp
        safe_name = re.sub(r'[\\/:*?"<>|]+', '_', family)
        out = os.path.join(_session_dir(sess['id']), 'package', safe_name + '.otf')
        stats = buildfont.assemble(base_font, stage, out)
        buildfont.rename_family(out, family)

    base_f = TTFont(base_font, lazy=False)
    out_f = TTFont(out, lazy=False)
    try:
        changed = 0
        for cp in png_by_cp:
            n = base_f.getBestCmap().get(cp)
            m = out_f.getBestCmap().get(cp)
            if not n or not m:
                continue

            def program(font, name):
                charstring = font['CFF '].cff.topDictIndex[0].CharStrings[name]
                charstring.decompile()
                return list(charstring.program)

            if program(base_f, n) != program(out_f, m):
                changed += 1
    finally:
        base_f.close()
        out_f.close()
    sess['packed'] = {
        'file': os.path.basename(out), 'url': '/api/download/%s' % sess['id'],
        'bytes': os.path.getsize(out), 'family': family,
        'glyphs': buildfont.font_info(out)['glyphs'],
        'replaced': stats['replaced'], 'changed': changed, 'requested': len(png_by_cp),
        'log': stats['log'],
    }
    sess['finished'] = True
    _save(sess)
    return {'packed': sess['packed'], 'state': public_state(sess)}


def reset_caches():
    with _lock:
        _sessions.clear()
