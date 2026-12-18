"""内置文章库与 OpenAI 兼容接口的无限文章生成。"""

import base64
import http.client
import json
import os
import random
import re
import urllib.error
import urllib.request
from urllib.parse import urlparse

ARTICLES = [
    {
        'id': 'bookshop',
        'title': '雨后的旧书铺',
        'text': (
            '梅雨刚停，巷口的旧书铺就开了门。木门被水汽泡得发软，推开时发出低低的响声。'
            '老板把一摞书搬到窗边，让风从书页中间慢慢穿过。他说，纸怕潮，人也怕闷，'
            '晒一晒，字就活了。我蹲在门口翻一本旧杂志，封面上的人笑得很好看，边角却已经卷起。'
            '屋檐还在滴水，一滴一滴落在石阶上，像谁在轻轻数着时间。'
            '等到夕阳把整条巷子染成淡淡的金色，我才想起回家。'
        ),
    },
    {
        'id': 'postman',
        'title': '山城邮差',
        'text': (
            '山城的石阶一共有多少级，没有人说得清。老周每天背着邮包上下两趟，走了十二年。'
            '雨天路滑，他就把鞋带系紧，一步一步踩着青石走。有人劝他换条路，他摇头说，'
            '这条最近，信等不得。他最熟悉的是那几户人家的门牌：三楼的老太太等儿子的信，'
            '巷尾的画师等画展的回音，还有一家小面馆，总在午后收到一张明信片。'
            '傍晚他坐在桥边歇脚，看江水把灯光揉碎，又一封一封数完剩下的信。'
        ),
    },
    {
        'id': 'carpenter',
        'title': '灯下的手艺',
        'text': (
            '祖父的木工台靠着窗。刨花卷起来，像薄薄的云，落在他的袖口上。'
            '他做一把小凳子，先量，再画，最后才下锯。我问他为什么不快一点，'
            '他说，木头有自己的脾气，你急，它就裂。灯下他的手很稳，木屑落在光里，慢慢飘下去。'
            '那把凳子用了二十年，四条腿一点也不晃。如今他把刨子递给我，说，学会等，才学得会做。'
        ),
    },
    {
        'id': 'river',
        'title': '河边的清晨',
        'text': (
            '天还没亮透，河边已经有了人。卖早点的推车冒着白气，遛狗的老人慢慢走过石桥。'
            '水面平静，几只野鸭贴着芦苇游，偶尔把头埋进水里。我坐在岸边的长椅上，'
            '看对岸的灯一盏一盏灭下去。风吹过来，带着水草的气味。有人在不远处练嗓子，'
            '声音撞在桥上，又散开。太阳升起来的时候，整条河都亮了，像一条被谁轻轻抖开的长带子。'
        ),
    },
    {
        'id': 'teahouse',
        'title': '午后茶棚',
        'text': (
            '茶棚搭在老槐树下，四根竹竿支着一块旧布。老板烧水用的是柴灶，水开了，'
            '壶盖轻轻跳动。来喝茶的多是熟客，坐下不说话，先把杯子暖在手心。'
            '有人在棋盘上摆开一局，有人在树影里打盹。风把布棚吹得鼓起来，又慢慢落下。'
            '我把一碗茶喝到见底，看茶叶沉在碗底，像一小片安静的森林。'
        ),
    },
    {
        'id': 'nighttrain',
        'title': '夜行的火车',
        'text': (
            '火车在半夜停下，窗外的站台只有一盏灯。有人提着行李下去，有人在空位上坐下，'
            '把外套盖在腿上。车厢里很安静，只听见轮子压过铁轨的声音。我把额头贴在玻璃上，'
            '看远处的村子一闪而过，屋里的灯还亮着。对面的大姐分给我一个橘子，'
            '皮很厚，气味却很清。天亮的时候，广播响了，我收起书，跟着人群走向出口。'
        ),
    },
]


def get(article_id):
    for a in ARTICLES:
        if a['id'] == article_id:
            return a
    return None


def _endpoint(base_url, path):
    parsed = urlparse((base_url or '').strip())
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('AI 接口地址必须是有效的 http:// 或 https:// 地址')
    return base_url.rstrip('/') + path


LOCAL_HOSTS = ('127.0.0.1', 'localhost', '::1')


def _proxy_env(scheme):
    """读取系统代理：优先环境变量，其次 Windows 系统代理设置。"""
    for name in (scheme + '_proxy', scheme.upper() + '_PROXY',
                 'all_proxy', 'ALL_PROXY'):
        value = (os.environ.get(name) or '').strip()
        if value:
            return value
    if os.name == 'nt':
        return _windows_proxy(scheme)
    return None


def _windows_proxy(scheme):
    """读取 Windows“Internet 选项 → 局域网设置”里的系统代理。"""
    try:
        import winreg
    except ImportError:
        return None
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r'Software\Microsoft\Windows\CurrentVersion\Internet Settings')
        enabled, _ = winreg.QueryValueEx(key, 'ProxyEnable')
        server, _ = winreg.QueryValueEx(key, 'ProxyServer')
        winreg.CloseKey(key)
    except OSError:
        return None
    if not enabled or not server:
        return None
    server = str(server).strip()
    if not server:
        return None
    # ProxyServer 可能是 "http=host:port;https=host:port" 的按协议形式
    parts = dict(part.split('=', 1) for part in server.split(';') if '=' in part)
    if parts:
        target = parts.get(scheme) or parts.get('http')
        if not target:
            return None
        server = target
    return 'http://' + server if '://' not in server else server


def _proxy_auth(proxy_url):
    """解析代理地址中的 user:pass@，返回 Proxy-Authorization 头值或 None。"""
    p = urlparse(proxy_url if '://' in proxy_url else 'http://' + proxy_url)
    if not (p.username or p.password):
        return None
    return 'Basic ' + base64.b64encode(
        ('%s:%s' % (p.username or '', p.password or '')).encode('utf-8')).decode('ascii')


def _https_via_proxy(url, headers, data, method, timeout, proxy_url):
    """通过 http 代理由 CONNECT 隧道访问 https 目标，返回 (status, body_bytes)。"""
    pa = urlparse(proxy_url if '://' in proxy_url else 'http://' + proxy_url)
    target = urlparse(url)
    path = target.path or '/'
    if target.query:
        path += '?' + target.query
    auth = _proxy_auth(proxy_url)
    tunnel_headers = {'Proxy-Authorization': auth} if auth else None
    conn = http.client.HTTPSConnection(pa.hostname or '', pa.port or 8080,
                                       timeout=timeout)
    try:
        conn.set_tunnel(target.hostname or '', target.port or 443,
                        headers=tunnel_headers)
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _request(url, settings, payload=None, timeout=20):
    headers = {'Accept': 'application/json'}
    if payload is not None:
        headers['Content-Type'] = 'application/json'
    key = settings.get('ai_api_key') or ''
    if key:
        headers['Authorization'] = 'Bearer ' + key
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method='POST' if data is not None else 'GET')
    parsed = urlparse(url)
    host = parsed.hostname or ''
    proxy = None if host in LOCAL_HOSTS else _proxy_env(parsed.scheme)
    try:
        if parsed.scheme == 'https' and proxy:
            status, body = _https_via_proxy(url, headers, data, req.get_method(),
                                            timeout, proxy)
            if status >= 400:
                try:
                    detail = body.decode('utf-8', errors='replace')[:400]
                except Exception:
                    detail = ''
                raise RuntimeError('AI 接口返回 HTTP %d%s' % (status, ('：' + detail) if detail else ''))
            return json.loads(body.decode('utf-8'))
        if parsed.scheme == 'http' and proxy:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({'http': proxy}))
            with opener.open(req, timeout=timeout) as response:
                return json.loads(response.read().decode('utf-8'))
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode('utf-8', errors='replace')[:400]
        except Exception:
            detail = ''
        raise RuntimeError('AI 接口返回 HTTP %d%s' % (e.code, ('：' + detail) if detail else ''))
    except urllib.error.URLError as e:
        raise RuntimeError('无法连接 AI 接口：%s' % e.reason)
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise RuntimeError('代理/网络连接失败：%s' % e)


def list_ai_models(settings):
    """读取 OpenAI 兼容 /models；LM Studio 默认地址同样支持。"""
    result = _request(_endpoint(settings.get('ai_base_url'), '/models'), settings, timeout=12)
    rows = result.get('data') if isinstance(result, dict) else result
    if not isinstance(rows, list):
        raise RuntimeError('模型列表接口返回格式不正确')
    models = []
    for row in rows:
        if isinstance(row, str):
            models.append(row)
        elif isinstance(row, dict) and row.get('id'):
            models.append(str(row['id']))
    return sorted(set(models))


def generate_ai_article(settings, cmap=None):
    """生成一篇新短文；字体不包含的字符直接剔除，保证正文能原生渲染。"""
    if not settings.get('ai_model'):
        raise RuntimeError('尚未填写文章 AI 模型名称')
    prompt = random.choice([
        '悬疑推理短篇：用第三人称限制视角，让反常细节成为线索，结尾合理揭示真相。',
        '科幻短篇：围绕一项近未来技术展开，让人物为使用技术的后果作出艰难选择。',
        '武侠短篇：以有明确目的的护送或赴约为主线，用动作、较量和选择推进情节。',
        '历史短篇：让虚构小人物卷入具有时代特征的事件，以细节呈现处境，不照搬名人轶事。',
        '职场短篇：围绕有截止期限的任务，写出职业规则、同事情谊或个人利益之间的冲突。',
        '校园短篇：围绕一次比赛、演出或误会展开，让学生主角通过行动解决问题。',
        '旅行短篇：让一次意外打乱原定行程，通过途中相遇和解决难题推进，不写成景点清单。',
        '童话短篇：赋予动物或物件鲜明性格，用一次冒险或几次尝试完成清楚的因果故事。',
        '恐怖氛围短篇：以异常声响、失踪物件或不合常理的空间设悬，让事件逐步升级，不堆砌血腥。',
        '体育短篇：聚焦一场训练或比赛，写出身体极限、队友配合和关键时刻的具体抉择。',
        '美食短篇：让一道菜关联人物间的矛盾或约定，通过准备、分享或失手推动关系变化。',
        '家庭短篇：围绕照护、搬迁、误解或共同完成一件事展开，让家人通过事件表达真实情感。',
        '奇幻短篇：设定一条清楚自洽的魔法规则，让人物运用规则解决问题并付出相应代价。',
        '幽默短篇：用误解、身份反差或连锁意外构成喜剧，让人物动机真实并自然收束笑料。',
    ])
    payload = {
        'model': settings['ai_model'],
        'temperature': 0.9,
        'max_tokens': 700,
        'messages': [
            {'role': 'system', 'content': (
                '你是中文短篇小说作者。每次按用户指定的类型和叙事要求创作全新原创故事。'
                '故事必须有具体人物、明确目标、实际冲突和至少一个推动情节的事件，并有清楚收束。'
                '禁止只写笼统的景物描写、空泛感悟或鸡汤。第一行只写不超过12字的标题，第二行开始写正文。'
                '正文160至240个汉字，使用常见简体中文和自然标点，不要 Markdown，不要解释，不要分节。')},
            {'role': 'user', 'content': prompt},
        ],
    }
    result = _request(_endpoint(settings.get('ai_base_url'), '/chat/completions'),
                      settings, payload=payload, timeout=90)
    try:
        content = result['choices'][0]['message']['content'].strip()
    except (KeyError, IndexError, TypeError):
        raise RuntimeError('文章接口没有返回有效正文')
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if len(lines) < 2:
        raise RuntimeError('文章接口返回内容过短')
    title = re.sub(r'^(?:标题|题目)\s*[：:]\s*', '', lines[0]).strip('# 《》')[:24]
    text = ''.join(lines[1:])
    text = re.sub(r'^(?:正文|内容)\s*[：:]\s*', '', text)
    if cmap:
        text = ''.join(ch for ch in text if ord(ch) in cmap or ch in '\n，。、：；？！“”‘’（）《》—… ')
    if len(text) < 40:
        raise RuntimeError('AI 正文可用字不足，请换模型或重试')
    return {'id': 'ai', 'title': title or '未题', 'text': text, 'source': 'ai'}
