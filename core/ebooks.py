"""将 TXT 与非 DRM EPUB 解析为适合连续阅读的章节。"""

import io
import os
import posixpath
import re
import zipfile
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

_MIN_CHUNK = 600
_MAX_CHUNK = 1000
_IDEAL_CHUNK = 800
_FONT_OBFUSCATION = {
    'http://www.idpf.org/2008/embedding',
    'http://ns.adobe.com/pdf/enc#RC',
}
_CHAPTER_TITLE = re.compile(
    r'^(?:'
    r'第\s*[0-9０-９零〇一二两三四五六七八九十百千万]+\s*[卷部篇章节回集](?:\s*.*)?'
    r'|(?:序章|序言|序|前言|楔子|尾声|终章|后记|跋)(?:\s*.*)?'
    r'|番外(?:\s*.*)?'
    r'|chapter\s+[0-9ivxlcdm]+(?:\s*.*)?'
    r')$',
    re.IGNORECASE,
)
_BLOCK_TAGS = {
    'address', 'article', 'aside', 'blockquote', 'br', 'dd', 'div', 'dl',
    'dt', 'figcaption', 'figure', 'footer', 'h1', 'h2', 'h3', 'h4', 'h5',
    'h6', 'header', 'hr', 'li', 'main', 'nav', 'ol', 'p', 'pre', 'section',
    'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'ul',
}
_HEADING_TAGS = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}


def _local_name(tag):
    return tag.rsplit('}', 1)[-1].lower()


def _book_title(filename):
    name = re.split(r'[/\\]', filename or '')[-1]
    return os.path.splitext(name)[0].strip() or '未命名书籍'


def _decode_txt(data):
    for encoding in ('utf-8-sig', 'utf-16', 'gb18030'):
        if encoding == 'utf-16' and not data.startswith((b'\xff\xfe', b'\xfe\xff')):
            continue
        try:
            return data.decode(encoding)
        except UnicodeError:
            pass
    raise ValueError('TXT 编码无法识别，请使用 UTF-8、UTF-16 或 GB18030 编码')


def _paragraphs(text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    paragraphs = []
    for block in re.split(r'\n\s*\n', text):
        lines = [line.strip() for line in block.split('\n') if line.strip()]
        if not lines:
            continue
        paragraph = '\n'.join(lines)
        if len(paragraph) > _MAX_CHUNK and len(lines) > 1:
            paragraphs.extend(lines)
        else:
            paragraphs.append(paragraph)
    return paragraphs


def _split_long_paragraph(text):
    pieces = []
    while len(text) > _MAX_CHUNK:
        candidates = []
        for match in re.finditer(r'[。！？!?；;\n]', text[:_MAX_CHUNK + 1]):
            end = match.end()
            while end < len(text) and text[end] in '”’"\'」』】）)]》':
                end += 1
            if _MIN_CHUNK <= end <= _MAX_CHUNK:
                candidates.append(end)
        cut = min(candidates, key=lambda pos: abs(pos - _IDEAL_CHUNK)) if candidates else _IDEAL_CHUNK
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        pieces.append(text)
    return [piece for piece in pieces if piece]


def _reading_chunks(text):
    units = []
    for paragraph in _paragraphs(text):
        if len(paragraph) > _MAX_CHUNK:
            units.extend(_split_long_paragraph(paragraph))
        else:
            units.append(paragraph)
    chunks = []
    current = ''
    for unit in units:
        combined = current + '\n\n' + unit if current else unit
        if current and len(combined) > _MAX_CHUNK:
            chunks.append(current)
            current = unit
        else:
            current = combined
    if current:
        chunks.append(current)
    return chunks


def _titled_chapters(title, text):
    chunks = _reading_chunks(text)
    if len(chunks) == 1:
        return [{'title': title, 'text': chunks[0]}]
    return [
        {'title': '%s（%d）' % (title, index), 'text': chunk}
        for index, chunk in enumerate(chunks, 1)
    ]


def _is_chapter_title(line):
    stripped = line.strip()
    return bool(stripped and len(stripped) <= 80 and _CHAPTER_TITLE.fullmatch(stripped))


def _parse_txt(filename, data):
    text = _decode_txt(data).replace('\r\n', '\n').replace('\r', '\n').strip('\ufeff')
    if not text.strip():
        raise ValueError('TXT 中没有可读取的正文')
    sections = []
    current_title = ''
    current_lines = []
    has_headings = False
    for line in text.split('\n'):
        if _is_chapter_title(line):
            has_headings = True
            if '\n'.join(current_lines).strip():
                sections.append((current_title or '正文', '\n'.join(current_lines)))
            current_title = line.strip()
            current_lines = []
        else:
            current_lines.append(line)
    if '\n'.join(current_lines).strip():
        sections.append((current_title or '正文', '\n'.join(current_lines)))

    chapters = []
    if has_headings:
        for title, section_text in sections:
            chapters.extend(_titled_chapters(title, section_text))
    else:
        for index, chunk in enumerate(_reading_chunks(text), 1):
            chapters.append({'title': '第 %d 节' % index, 'text': chunk})
    if not chapters:
        raise ValueError('TXT 中没有可读取的正文')
    return {'title': _book_title(filename), 'chapters': chapters}


def _safe_zip_path(href, base=''):
    if not href or not isinstance(href, str):
        raise ValueError('EPUB 包含无效的内部文件路径')
    parsed = urlsplit(href.strip())
    if parsed.scheme or parsed.netloc:
        raise ValueError('EPUB 不允许引用外部文件')
    path = unquote(parsed.path)
    if not path or path.startswith('/') or '\x00' in path or '\\' in path:
        raise ValueError('EPUB 包含不安全的内部文件路径')
    if any(part == '..' for part in path.split('/')):
        raise ValueError('EPUB 内部文件路径不能越过包根目录')
    joined = posixpath.join(base, path) if base else path
    normalized = posixpath.normpath(joined)
    if normalized in ('', '.', '..') or normalized.startswith(('/', '../')):
        raise ValueError('EPUB 包含不安全的内部文件路径')
    return normalized


def _xml_root(data, description):
    try:
        return ElementTree.fromstring(data)
    except (ElementTree.ParseError, ValueError):
        raise ValueError('%s 格式不正确' % description) from None


def _zip_read(archive, members, path, description):
    info = members.get(path)
    if info is None:
        raise ValueError('EPUB 缺少%s：%s' % (description, path))
    if info.flag_bits & 0x1:
        raise ValueError('不支持 DRM 或加密的 EPUB')
    try:
        with archive.open(info) as source:
            return source.read()
    except (OSError, RuntimeError, NotImplementedError, zipfile.BadZipFile):
        raise ValueError('无法读取 EPUB 内部文件：%s' % path) from None


def _check_encryption(archive, members):
    path = 'META-INF/encryption.xml'
    if path not in members:
        return
    root = _xml_root(_zip_read(archive, members, path, '加密信息'), 'EPUB 加密信息')
    for encrypted in root.iter():
        if _local_name(encrypted.tag) != 'encrypteddata':
            continue
        algorithm = ''
        for node in encrypted.iter():
            if _local_name(node.tag) == 'encryptionmethod':
                algorithm = node.attrib.get('Algorithm', '')
                break
        if algorithm not in _FONT_OBFUSCATION:
            raise ValueError('不支持 DRM 或加密的 EPUB')


def _decode_xhtml(data):
    for encoding in ('utf-8-sig', 'utf-16'):
        try:
            return data.decode(encoding)
        except UnicodeError:
            pass
    declaration = re.search(br'<\?xml[^>]*encoding=["\']([A-Za-z0-9._-]+)', data[:256], re.IGNORECASE)
    if declaration:
        try:
            return data.decode(declaration.group(1).decode('ascii'))
        except (LookupError, UnicodeError):
            pass
    raise ValueError('EPUB 章节编码无法识别')


class _XHTMLTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pieces = []
        self.heading = ''
        self.document_title = ''
        self._heading_parts = None
        self._heading_tag = ''
        self._title_parts = None
        self._head_depth = 0
        self._skip_tag = ''

    def _break(self):
        self.pieces.append('\n')

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self._skip_tag:
            return
        if tag in ('script', 'style'):
            self._skip_tag = tag
            return
        if tag == 'head':
            self._head_depth += 1
            return
        if tag == 'title':
            self._title_parts = []
            return
        if self._head_depth:
            return
        if tag in _HEADING_TAGS and self._heading_parts is None and not self.heading:
            self._heading_tag = tag
            self._heading_parts = []
            return
        if tag in _BLOCK_TAGS:
            self._break()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._skip_tag:
            if tag == self._skip_tag:
                self._skip_tag = ''
            return
        if tag == 'head':
            self._head_depth = max(0, self._head_depth - 1)
            return
        if tag == 'title' and self._title_parts is not None:
            self.document_title = ''.join(self._title_parts).strip()
            self._title_parts = None
            return
        if self._head_depth:
            return
        if self._heading_parts is not None and tag == self._heading_tag:
            self.heading = re.sub(r'\s+', ' ', ''.join(self._heading_parts)).strip()
            self._heading_parts = None
            self._heading_tag = ''
            self._break()
            return
        if tag in _BLOCK_TAGS:
            self._break()

    def handle_data(self, data):
        if self._skip_tag:
            return
        data = re.sub(r'\s+', ' ', data)
        if self._title_parts is not None:
            self._title_parts.append(data)
            return
        if self._head_depth:
            return
        if self._heading_parts is not None:
            self._heading_parts.append(data)
            return
        self.pieces.append(data)

    def result(self):
        lines = []
        for line in ''.join(self.pieces).split('\n'):
            line = re.sub(r'[\s\u00a0\u3000]+', ' ', line).strip()
            if line:
                lines.append(line)
        return '\n\n'.join(lines), self.heading or self.document_title


def _xhtml_text(data):
    parser = _XHTMLTextParser()
    try:
        parser.feed(_decode_xhtml(data))
        parser.close()
    except ValueError:
        raise
    except Exception:
        raise ValueError('EPUB 的 XHTML 章节格式不正确') from None
    return parser.result()


def _parse_epub(filename, data):
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise ValueError('EPUB 文件不是有效的 ZIP 压缩包') from None
    with archive:
        members = {info.filename: info for info in archive.infolist() if not info.is_dir()}
        _check_encryption(archive, members)
        container = _xml_root(
            _zip_read(archive, members, 'META-INF/container.xml', 'container.xml'),
            'EPUB container.xml',
        )
        rootfiles = [node for node in container.iter() if _local_name(node.tag) == 'rootfile']
        if not rootfiles:
            raise ValueError('EPUB container.xml 中没有 OPF 根文件')
        rootfile = next(
            (node for node in rootfiles
             if node.attrib.get('media-type') == 'application/oebps-package+xml'),
            rootfiles[0],
        )
        opf_path = _safe_zip_path(rootfile.attrib.get('full-path', ''))
        opf = _xml_root(_zip_read(archive, members, opf_path, 'OPF 文件'), 'EPUB OPF 文件')
        base = posixpath.dirname(opf_path)

        title = ''
        for node in opf.iter():
            if _local_name(node.tag) == 'title':
                title = ' '.join(''.join(node.itertext()).split())
                if title:
                    break

        manifest = {}
        for node in opf.iter():
            if _local_name(node.tag) != 'item':
                continue
            item_id = node.attrib.get('id', '')
            href = node.attrib.get('href', '')
            if item_id and href:
                manifest[item_id] = (
                    _safe_zip_path(href, base),
                    node.attrib.get('media-type', '').lower(),
                )
        spine = next((node for node in opf.iter() if _local_name(node.tag) == 'spine'), None)
        if spine is None:
            raise ValueError('EPUB OPF 文件缺少 spine 阅读顺序')

        chapters = []
        for itemref in spine.iter():
            if _local_name(itemref.tag) != 'itemref':
                continue
            item = manifest.get(itemref.attrib.get('idref', ''))
            if item is None:
                raise ValueError('EPUB spine 引用了不存在的 manifest 项目')
            path, media_type = item
            if media_type not in ('application/xhtml+xml', 'text/html'):
                continue
            text, heading = _xhtml_text(_zip_read(archive, members, path, 'XHTML 章节'))
            if not text:
                continue
            chapter_title = heading or '第 %d 章' % (len(chapters) + 1)
            chapters.extend(_titled_chapters(chapter_title, text))
        if not chapters:
            raise ValueError('EPUB 中没有可读取的 XHTML 正文')
        return {'title': title or _book_title(filename), 'chapters': chapters}


def parse_book(filename: str, data: bytes) -> dict:
    """解析上传的 TXT 或 EPUB 字节，返回书名及非空章节列表。"""
    extension = os.path.splitext(filename or '')[1].lower()
    if extension == '.txt':
        return _parse_txt(filename, data)
    if extension == '.epub':
        return _parse_epub(filename, data)
    raise ValueError('仅支持 TXT 和非 DRM EPUB 文件')
