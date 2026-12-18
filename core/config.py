"""运行配置：字体、模型和文章 AI 均由用户目录配置或环境变量提供。"""
import copy
import glob
import json
import os
import re
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.abspath(os.path.expanduser(
    os.environ.get('GLQ_DATA_DIR') or os.path.join(os.path.expanduser('~'), '.glyph-quest')))
SESSIONS = os.path.join(DATA, 'sessions')
WEB = os.path.join(ROOT, 'web')
PORT = int(os.environ.get('GLQ_PORT') or 8788)
SETTINGS_FILE = os.path.abspath(os.path.expanduser(
    os.environ.get('GLQ_CONFIG') or os.path.join(DATA, 'settings.json')))
CANDIDATES_PER_GLYPH = 3

AI_PRESETS = {
    'deepseek': {'name': 'DeepSeek', 'base_url': 'https://api.deepseek.com/v1',
                 'model': 'deepseek-chat'},
    'openai': {'name': 'OpenAI', 'base_url': 'https://api.openai.com/v1',
               'model': 'gpt-4o-mini'},
    'lmstudio': {'name': 'LM Studio', 'base_url': 'http://127.0.0.1:1234/v1',
                 'model': ''},
    'custom': {'name': '自定义 OpenAI 兼容接口', 'base_url': '', 'model': ''},
}

DEFAULT_SETTINGS = {
    'base_font': os.environ.get('GLQ_FONT', ''),
    'ref_font': os.environ.get('GLQ_REF_FONT', ''),
    'ref_index': int(os.environ.get('GLQ_REF_INDEX') or 0),
    'generator': 'zi2zi',
    'zi2zi_repo': os.environ.get('ZI2ZI_ROOT', ''),
    'model_dir': os.environ.get('GLQ_MODEL_DIR', ''),
    'checkpoint': os.environ.get('GLQ_CHECKPOINT', ''),
    'style_dir': '',
    'device': 'auto',
    'ai_enabled': False,
    'ai_provider': 'deepseek',
    'ai_base_url': AI_PRESETS['deepseek']['base_url'],
    'ai_model': AI_PRESETS['deepseek']['model'],
    'ai_api_key': '',
}

_lock = threading.RLock()


def _load():
    saved = {}
    try:
        with open(SETTINGS_FILE, encoding='utf-8') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        pass
    merged = copy.deepcopy(DEFAULT_SETTINGS)
    for key in merged:
        if key in saved:
            merged[key] = saved[key]
    return merged


_settings = _load()


def get_settings():
    with _lock:
        return copy.deepcopy(_settings)


def base_font():
    return os.path.abspath(os.path.expanduser(get_settings().get('base_font') or '')) \
        if get_settings().get('base_font') else ''


def ref_font():
    settings = get_settings()
    path = settings.get('ref_font') or settings.get('base_font') or ''
    return os.path.abspath(os.path.expanduser(path)) if path else ''


def ref_index():
    return int(get_settings().get('ref_index') or 0)


def validate_fonts():
    base = base_font()
    ref = ref_font()
    if not base:
        raise ValueError('请先在设置页指定 Base 工作字体')
    if not os.path.isfile(base):
        raise ValueError('Base 工作字体不存在：%s' % base)
    if not ref:
        raise ValueError('请指定 Ref 内容参考字体')
    if not os.path.isfile(ref):
        raise ValueError('Ref 内容参考字体不存在：%s' % ref)
    return base, ref, ref_index()


def public_settings():
    data = get_settings()
    key = data.pop('ai_api_key', '')
    data['has_api_key'] = bool(key)
    data['ai_api_key_masked'] = ('••••••••' + key[-4:]) if key else ''
    data['ai_presets'] = AI_PRESETS
    data['checkpoints'] = list_checkpoints(data['model_dir'])
    data['fonts_configured'] = os.path.isfile(base_font()) and os.path.isfile(ref_font())
    data['network_proxy'] = 'system'
    return data


def update_settings(values):
    with _lock:
        base_changed = ('ai_base_url' in values and
                        str(values['ai_base_url']).strip() != _settings['ai_base_url'])
        for key in DEFAULT_SETTINGS:
            if key not in values or key == 'ai_api_key':
                continue
            value = values[key]
            if isinstance(DEFAULT_SETTINGS[key], bool):
                value = bool(value)
            elif isinstance(DEFAULT_SETTINGS[key], int):
                value = int(value or 0)
            elif isinstance(value, str):
                value = value.strip()
            _settings[key] = value
        # 留空表示沿用已保存的密钥，避免设置接口把密钥回传给局域网页面。
        if values.get('clear_api_key'):
            _settings['ai_api_key'] = ''
        elif values.get('api_key'):
            _settings['ai_api_key'] = str(values['api_key']).strip()
        elif base_changed:
            _settings['ai_api_key'] = ''
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        tmp = SETTINGS_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(_settings, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_FILE)
        return get_settings()


def list_checkpoints(model_dir=None):
    model_dir = model_dir or get_settings()['model_dir']
    if not model_dir:
        return []
    items = []
    for path in glob.glob(os.path.join(os.path.expanduser(model_dir), '*.pth')):
        name = os.path.basename(path)
        m = re.search(r'ep(\d+)', name, re.I)
        items.append({'path': path, 'name': name,
                      'label': ('步数/轮次 ' + m.group(1)) if m else name,
                      'epoch': int(m.group(1)) if m else -1})
    return sorted(items, key=lambda x: (-x['epoch'], x['name']))


os.makedirs(SESSIONS, exist_ok=True)
