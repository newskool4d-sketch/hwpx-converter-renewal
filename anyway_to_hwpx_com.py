"""
HWP COM 자동화로 Markdown / TXT / DOCX / HTML / CSV / XLSX / PDF → HWPX 변환.
확장자를 자동 감지하여 내부 blocks 구조로 정규화한 뒤 HWP COM으로 저장.
"""
__version__ = '2026.12.01'  # 릴리스 시 태그 날짜(YYYY.MM.DD)로 갱신, 릴리스 사이 개발 중에는 +dev

from pathlib import Path
import argparse
import contextvars
import copy
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import zipfile
import tempfile
import shutil
import xml.etree.ElementTree as ET
from urllib.parse import unquote
from collections.abc import Callable
from typing import assert_never

from pdf_layout import PdfMode, PdfPageImageBlock, RenderedPdfLayout, parse_pdf_mode, render_pdf_layout
from runtime_capabilities import detect_capabilities

from hwpx_layout import (
    OFFICIAL_LIST_MAX_DEPTH,
    TABLE_AFTER_PARA_SPACE,
    TABLE_CELL_MARGIN,
    TABLE_CELL_PARA_SPACE,
    TABLE_MIN_ROW_HEIGHT,
    TABLE_TOTAL_WIDTH,
    _profile_to_widths,
    _table_header_profile,
    calc_col_widths,
    calc_row_heights,
    calc_table_after_para_space,
    calc_table_cell_margin,
    calc_table_cell_para_space,
    detect_official_list_item,
    normalize_table_rows,
    official_list_para_shape,
)
from table_grid import MAX_TABLE_CELLS, SourceCell, block_rows_from_grid, expand_spanned_rows
from table_hwpx_postprocess import apply_table_layout_profiles as _apply_table_layout_profiles_new
from table_hwpx_styles import HWPML_ROOT_NAMESPACES, serialize_hwpml_part
from table_model import table_layout_for


DiagnoseStageReporter = Callable[[str], None]


def _configure_utf8_stdio():
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    for stream_name in ('stdout', 'stderr'):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def _utf8_subprocess_env():
    env = os.environ.copy()
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    env.setdefault('PYTHONUTF8', '1')
    return env


_configure_utf8_stdio()


SUPPORTED_EXTENSIONS = {'.md', '.txt', '.docx', '.html', '.htm', '.csv', '.xlsx', '.pdf'}
OPTIONAL_DEPENDENCIES = {
    '.docx': 'python-docx',
    '.html': 'beautifulsoup4',
    '.htm': 'beautifulsoup4',
    '.xlsx': 'openpyxl',
    '.pdf': 'opendataloader-pdf (권장), KORDOC_HOME 환경변수 또는 --kordoc-home, pdfplumber, PyMuPDF 또는 pypdf',
}
OUTPUT_MANIFEST_NAME = '.anyway_to_hwpx_output.json'


def as_path(value):
    return Path(value).expanduser().resolve()


def read_text_file(path):
    for encoding in ('utf-8-sig', 'utf-8', 'cp949'):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError('unknown', b'', 0, 1, f'텍스트 인코딩을 판별할 수 없음: {path}')


def require_file(path):
    if not path.exists():
        raise FileNotFoundError(f'입력 파일을 찾을 수 없음: {path}')
    if not path.is_file():
        raise ValueError(f'입력 경로가 파일이 아님: {path}')


def resolve_kordoc_dir(explicit_path=None):
    candidates = []
    if explicit_path:
        candidates.append(Path(explicit_path))
    for env_name in ('KORDOC_HOME', 'KORDOC_AI_HOME'):
        value = os.environ.get(env_name)
        if value:
            candidates.append(Path(value))

    for candidate in candidates:
        expanded = candidate.expanduser()
        if expanded.exists():
            return expanded.resolve()
    return None


def _kordoc_commands(kordoc_dir, path):
    return [
        ['python', str(kordoc_dir / 'main.py'), str(path)],
        ['python', '-m', 'kordoc', str(path)],
    ]


# ─── Markdown 파서 ─────────────────────────────────────────────────────────────

_MD_IMAGE_PATTERN = re.compile(r'!\[[^\]]*\]\([^\)]+\)')
_MD_LINK_PATTERN = re.compile(r'\[([^\]]+)\]\([^\)]+\)')
# 실제 HTML 태그·주석만 제거 — '<붙임 1>', '점수 < 60 … > 90' 같은 본문 꺾쇠는 보존
_HTML_BREAK_PATTERN = re.compile(r'<br\s*/?>', re.IGNORECASE)
_HTML_TAG_PATTERN = re.compile(r'<!--.*?-->|</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>')


def _clean_inline(text):
    text = _MD_IMAGE_PATTERN.sub('', text)  # 링크보다 먼저 — 순서가 바뀌면 '!alt'가 본문에 남음
    text = _MD_LINK_PATTERN.sub(r'\1', text)
    text = re.sub(r'`([^`]+)`', r'\1', text)
    text = re.sub(r'\*\*([^*]+)\*\*', r'\1', text)
    # 밑줄 강조는 단어 경계에서만(CommonMark) — 'plan_2026_final' 같은 식별자 보존
    text = re.sub(r'(?<!\w)__([^_]+)__(?!\w)', r'\1', text)
    # 숫자 사이 별표는 곱셈 표기('3*4*5')로 보고 보존
    text = re.sub(r'(?<!\d)\*([^*]+)\*(?!\d)', r'\1', text)
    text = re.sub(r'(?<!\w)_([^_]+)_(?!\w)', r'\1', text)
    text = text.replace('&nbsp;', ' ')
    text = _HTML_BREAK_PATTERN.sub(' ', text)
    text = _HTML_TAG_PATTERN.sub('', text)
    return text.strip()


def _plain_inline(text):
    """Markdown이 아닌 원본(TXT·HTML·CSV·XLSX·PDF 셀)의 글자는 해석하지 않고 보존한다."""
    return text.replace('\xa0', ' ').strip()


def _is_separator(line):
    if len(line) > 500:
        return False
    cells = _split_markdown_table_cells(line)
    return len(cells) >= 1 and all(re.match(r'^[ \t]*:?-+:?[ \t]*$', c) for c in cells)


def _split_markdown_table_cells(line):
    stripped = line.strip()
    if stripped.startswith('|'):
        stripped = stripped[1:]
    if stripped.endswith('|'):
        stripped = stripped[:-1]

    cells = []
    current = []
    escaped = False
    for char in stripped:
        if escaped:
            if char == '|':
                current.append('|')
            else:
                current.append('\\')
                current.append(char)
            escaped = False
            continue
        if char == '\\':
            escaped = True
            continue
        if char == '|':
            cells.append(''.join(current))
            current = []
            continue
        current.append(char)
    if escaped:
        current.append('\\')
    cells.append(''.join(current))
    return cells


def _parse_table_row(line, clean=_clean_inline):
    return [clean(c.strip()) for c in _split_markdown_table_cells(line)]


def _normalize_parsed_table(header, rows):
    normalized, _ = normalize_table_rows(header, rows)
    if not normalized:
        return header, rows
    return normalized[0], normalized[1:]


# 항목체계 로마숫자 최상위 레벨 허용 여부(정본 §2-1).
# True  = 계획서·보고서 관행(Ⅰ. 최상위, 기본값) / False = 대외 시행문(1.이 최상위, 로마숫자 미인식)
# detect_and_parse(doc_type=…)가 변환 1건 범위로만 설정·복원한다(PDF 경로 포함, 변환 간·스레드 간 누수 없음).
_ALLOW_ROMAN_LEVEL = contextvars.ContextVar('allow_roman_level', default=True)
_DOC_TYPES = ('plan', 'sihaengmun')


def _detect_list_item(line, clean=_clean_inline):
    return detect_official_list_item(line, clean, allow_roman=_ALLOW_ROMAN_LEVEL.get())


def _heading_block(level, text, clean):
    """DOCX·HTML·PDF 편집 경로·kordoc 제목 — 공문 번호(1.·가.·Ⅰ. 등)로 시작하면 목록 항목, 아니면 제목(Markdown 파서와 같은 규칙).

    번호 제목이 가운데 정렬 제목(H1~H3)으로 가지 않고 항목 체계 들여쓰기를 따르게 한다. 글머리(-·*)는 제목으로 둔다.
    """
    li_result = _detect_list_item(text, clean)
    if li_result and li_result['marker'] != '•':
        return {
            'type': 'li',
            'text': li_result['text'],
            'depth': li_result['depth'],
            'marker': li_result['marker'],
            'content': li_result['content'],
        }
    return {'type': 'h', 'level': level, 'text': clean(text)}


_ATTACHMENT_HEAD_PATTERN = re.compile(r'^붙임\s*[::]?\s+(\S.*)$')
_ATTACHMENT_ITEM_PATTERN = re.compile(r'^\d{1,2}\.\s+.*\d+\s*(?:부|매|장|권|개|식|건)\.?\s*$')


def _detect_attachment_head(line):
    """'붙임  1. ○○계획서 1부.' 형식 감지 → 붙임 뒤 2타로 정규화."""
    match = _ATTACHMENT_HEAD_PATTERN.match(line.strip())
    if match is None:
        return None
    return {'type': 'attachment', 'text': '붙임  ' + match.group(1).strip()}


def _bullet_depth(raw_line, last_official_depth, heading_level=0):
    """공문서 위계: 불릿(•)은 직전 항목기호의 한 단계 하위 들여쓰기를 따른다.

    마크다운 들여쓰기(2칸 = 1단계)는 추가 하위 단계로 누적된다.
    직전 항목기호가 없으면 제목 수준 → 기본값(1) 순서로 기준을 잡는다.
    """
    expanded = raw_line.replace('\t', '  ')
    indent_levels = (len(expanded) - len(expanded.lstrip(' '))) // 2
    if last_official_depth is not None:
        base = last_official_depth + 1
    elif heading_level > 0:
        base = heading_level
    else:
        base = 1
    return min(base + indent_levels, OFFICIAL_LIST_MAX_DEPTH)


def parse_markdown(text, source_dir=None):
    source_text = text
    lines = text.splitlines()
    blocks = []
    inserted_images = 0
    i = 0
    in_front = False
    current_heading_level = 0  # tracks last seen # heading depth
    last_official_depth = None  # depth of the most recent official-numbered list item
    in_attachment = False  # 붙임 목록 연속 항목 추적

    while i < len(lines):
        line = lines[i]

        if not line.strip():
            in_attachment = False
            i += 1
            continue

        if line.strip() == '---':
            # 닫는 '---'가 있을 때만 front matter — 없으면 첫 줄 구분선이 문서 전체를 삼킨다.
            if i == 0 and any(later.strip() == '---' for later in lines[1:]):
                in_front = True
                i += 1
                continue
            elif in_front:
                in_front = False
                i += 1
                continue
            else:
                blocks.append({'type': 'hr'})
                i += 1
                continue

        if in_front:
            i += 1
            continue

        if source_dir is not None and _MD_IMAGE_PATTERN.fullmatch(line.strip()):
            match = re.fullmatch(r'!\[([^\]]*)\]\((.*)\)', line.strip())
            image_block = _markdown_image_block(match.group(2), source_dir)
            if image_block is not None:
                image_block['alt'] = match.group(1)
                blocks.append(image_block)
                inserted_images += 1
            i += 1
            continue

        # 붙임 표시 (시행규칙 제4조제4항): 첫 줄 '붙임  1. …', 이후 '2. ○○ 1부.' 연속 항목
        attachment = _detect_attachment_head(line)
        if attachment:
            in_attachment = True
            blocks.append(attachment)
            i += 1
            continue
        if in_attachment:
            if _ATTACHMENT_ITEM_PATTERN.match(line.strip()):
                blocks.append({'type': 'attachment', 'text': line.strip(), 'cont': True})
                i += 1
                continue
            in_attachment = False

        stripped_line = line.strip()

        if re.match(r'^(수신|경유|제목)\s*:', stripped_line):
            colon_idx = stripped_line.index(':')
            key = stripped_line[:colon_idx].strip()
            value = _clean_inline(stripped_line[colon_idx + 1:].strip())
            blocks.append({'type': 'official_header', 'key': key, 'value': value})
            i += 1
            continue

        if re.match(r'^-{3,}\s*$', line) or re.match(r'^\*{3,}\s*$', line):
            blocks.append({'type': 'hr'})
            i += 1
            continue

        m = re.match(r'^(#{1,3})\s+(.*)', line)
        if m:
            heading_level = len(m.group(1))
            heading_text = m.group(2)
            current_heading_level = heading_level
            # Convert headings whose text matches official Korean numbering (1. 가. etc.) to list items.
            # Plain headings (no numbered prefix) remain as h blocks.
            li_result = _detect_list_item(heading_text)
            if li_result and li_result['marker'] != '•':
                last_official_depth = li_result['depth']
                blocks.append({
                    'type': 'li',
                    'text': li_result['text'],
                    'depth': li_result['depth'],
                    'marker': li_result['marker'],
                    'content': li_result['content'],
                })
            else:
                last_official_depth = None
                blocks.append({'type': 'h', 'level': heading_level, 'text': _clean_inline(heading_text)})
            i += 1
            continue

        if _MD_HTML_TABLE_OPEN.match(stripped_line):
            html_tables = _markdown_html_tables(lines, i)
            if html_tables is not None:
                blocks.extend(html_tables[0])
                i = html_tables[1]
                continue

        if line.strip().startswith('|') and i + 1 < len(lines) and _is_separator(lines[i + 1]):
            header = _parse_table_row(line)
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith('|'):
                rows.append(_parse_table_row(lines[i]))
                i += 1
            header, rows = _normalize_parsed_table(header, rows)
            blocks.append({'type': 'table', 'header': header, 'rows': rows, 'table_source': 'markdown'})
            continue

        li_result = _detect_list_item(line)
        if li_result:
            depth = li_result['depth']
            if li_result['marker'] == '•':
                depth = _bullet_depth(line, last_official_depth, current_heading_level)
            else:
                last_official_depth = depth
            blocks.append({
                'type': 'li',
                'text': li_result['text'],
                'depth': depth,
                'marker': li_result['marker'],
                'content': li_result['content'],
            })
            i += 1
            continue

        if line.strip().startswith('>'):
            text = re.sub(r'^>\s*', '', line.strip())
            if text:
                blocks.append({'type': 'bq', 'text': _clean_inline(text)})
            i += 1
            continue

        if line.strip().startswith('```'):
            i += 1
            code_lines = []
            while i < len(lines) and not lines[i].strip().startswith('```'):
                code_lines.append(lines[i])
                i += 1
            i += 1
            for cl in code_lines:
                if cl.strip():
                    blocks.append({'type': 'code', 'text': cl})
            continue

        t = _clean_inline(line)
        if t:
            blocks.append({'type': 'p', 'text': t})
        i += 1

    images, links = _markdown_media_counts(source_text)
    missing_images = max(0, images - inserted_images)
    if missing_images:
        if source_dir is None:
            _add_conversion_note(f'[확인 필요] Markdown 이미지 {missing_images}개 미삽입(이미지 삽입 미지원) — 필요 시 한글에서 직접 삽입')
        else:
            _add_conversion_note(f'[확인 필요] Markdown 이미지 {missing_images}개 미삽입 — 인라인·외부 URL·지원하지 않는 이미지 또는 누락 파일 확인')
    if links:
        _add_conversion_note(f'[참고] Markdown 링크 {links}개는 표시 텍스트만 유지(URL 제외)')
    return blocks


def _image_size_mm(blob, width_mm=None, height_mm=None):
    """Read local raster metadata without downloading or executing content."""
    from docx.image.image import Image

    if len(blob) > 32 * 1024 * 1024:
        raise ValueError('이미지 파일 크기가 32 MiB를 초과했습니다.')
    image = Image.from_blob(blob)
    if image.ext.lower() not in ('png', 'jpg', 'jpeg', 'gif', 'bmp', 'tif', 'tiff'):
        raise ValueError('지원하지 않는 이미지 형식입니다.')
    width = float(width_mm or (image.px_width * 25.4 / max(1, image.horz_dpi)))
    height = float(height_mm or (image.px_height * 25.4 / max(1, image.vert_dpi)))
    if width <= 0 or height <= 0:
        raise ValueError('이미지 크기가 올바르지 않습니다.')
    scale = min(1.0, 170.0 / width, 230.0 / height)
    return width * scale, height * scale, image.ext.lower()


def _markdown_image_block(target, source_dir):
    target = target.strip()
    if target.startswith('<') and '>' in target:
        target = target[1:target.index('>')]
    else:
        target = re.sub(r'\s+[\"\'].*[\"\']\s*$', '', target)
    target = unquote(target)
    # 외부에서 받은 문서가 PC의 다른 이미지를 끌어오거나 네트워크 경로에 접속하지 못하게,
    # 문서 폴더 안의 상대 경로만 허용한다. 파일 시스템 접근(resolve) 전에 글자 수준에서 먼저 거른다.
    parts = re.split(r'[\\/]+', target)
    if (
        not target
        or target[0] in '\\/~'
        or re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:', target)
        or '..' in parts
    ):
        _add_conversion_note('[확인 필요] 문서 폴더 밖 경로의 이미지는 넣지 않았습니다. 이미지를 문서와 같은 폴더(하위 폴더 포함)에 두세요.')
        return None
    try:
        root = Path(source_dir).resolve()
        path = (root / target).resolve()
        if not path.is_relative_to(root):  # 폴더 안 링크가 밖을 가리키는 경우
            _add_conversion_note('[확인 필요] 문서 폴더 밖 경로의 이미지는 넣지 않았습니다. 이미지를 문서와 같은 폴더(하위 폴더 포함)에 두세요.')
            return None
        if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
            return None
        width, height, _ = _image_size_mm(path.read_bytes())
    except (OSError, ValueError, ImportError, KeyError):
        return None
    except Exception:
        # python-docx reports unsupported/corrupt raster headers with custom errors.
        return None
    return {'type': 'image', 'path': str(path), 'width_mm': width, 'height_mm': height}


def _markdown_media_counts(text):
    """코드 블록 밖 Markdown 이미지·링크 수 (parse_markdown과 같은 ``` 경계 규칙)."""
    images = links = 0
    in_code = False
    for line in text.splitlines():
        if line.strip().startswith('```'):
            in_code = not in_code
            continue
        if in_code:
            continue
        images += len(_MD_IMAGE_PATTERN.findall(line))
        links += len(_MD_LINK_PATTERN.findall(_MD_IMAGE_PATTERN.sub('', line)))
    return images, links


def _split_tab_row(line):
    return [cell.strip() for cell in line.rstrip('\n').split('\t')]


def _tab_table_run(lines, start):
    """start부터 탭 구분 표 행이 몇 줄 이어지는지 센다 (2열 이상, 2줄 이상)."""
    count = 0
    while start + count < len(lines):
        line = lines[start + count]
        if '\t' not in line or len(_split_tab_row(line)) < 2 or not line.strip():
            break
        count += 1
    return count if count >= 2 else 0


def _pipe_table_run(lines, start):
    """start부터 파이프(|) 표 행이 몇 줄 이어지는지 센다 (2줄 이상)."""
    count = 0
    while start + count < len(lines) and lines[start + count].strip().startswith('|'):
        count += 1
    return count if count >= 2 else 0


def parse_plain_text(text):
    lines = text.splitlines()
    blocks = []
    last_official_depth = None
    in_attachment = False
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        line = raw_line.strip()
        if not line:
            in_attachment = False
            i += 1
            continue

        # 표 구조 보존: 탭 구분 표 (TSV 형태)
        tab_run = _tab_table_run(lines, i)
        if tab_run:
            rows = [_split_tab_row(lines[i + k]) for k in range(tab_run)]
            header, body = _normalize_parsed_table(rows[0], rows[1:])
            blocks.append({'type': 'table', 'header': header, 'rows': body, 'table_source': 'text'})
            i += tab_run
            continue

        # 표 구조 보존: 파이프(|) 구분 표
        pipe_run = _pipe_table_run(lines, i)
        if pipe_run:
            table_lines = [lines[i + k] for k in range(pipe_run)]
            if len(table_lines) >= 2 and _is_separator(table_lines[1]):
                header = _parse_table_row(table_lines[0], _plain_inline)
                body_rows = [_parse_table_row(ln, _plain_inline) for ln in table_lines[2:]]
            else:
                header = _parse_table_row(table_lines[0], _plain_inline)
                body_rows = [_parse_table_row(ln, _plain_inline) for ln in table_lines[1:]]
            header, body_rows = _normalize_parsed_table(header, body_rows)
            blocks.append({'type': 'table', 'header': header, 'rows': body_rows, 'table_source': 'text'})
            i += pipe_run
            continue

        # 붙임 표시 (시행규칙 제4조제4항)
        attachment = _detect_attachment_head(line)
        if attachment:
            in_attachment = True
            blocks.append(attachment)
            i += 1
            continue
        if in_attachment:
            if _ATTACHMENT_ITEM_PATTERN.match(line):
                blocks.append({'type': 'attachment', 'text': line, 'cont': True})
                i += 1
                continue
            in_attachment = False

        li_result = _detect_list_item(line, _plain_inline)
        if li_result:
            depth = li_result['depth']
            if li_result['marker'] == '•':
                depth = _bullet_depth(raw_line, last_official_depth)
            else:
                last_official_depth = depth
            blocks.append({
                'type': 'li',
                'text': li_result['text'],
                'depth': depth,
                'marker': li_result['marker'],
                'content': li_result['content'],
            })
        else:
            blocks.append({'type': 'p', 'text': _plain_inline(line)})
        i += 1
    return blocks


def _html_span(value):
    """rowspan/colspan 속성값 — 브라우저처럼 앞쪽 숫자만 읽고, 못 읽으면 1."""
    match = re.match(r'\s*(\d{1,6})', str(value or ''))
    return max(1, int(match.group(1))) if match else 1


def parse_html(text):
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:
        raise RuntimeError('HTML 변환에는 beautifulsoup4가 필요함: pip install beautifulsoup4') from exc

    soup = BeautifulSoup(text, 'html.parser')
    blocks = []
    body = soup.body or soup
    block_tags = ['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'blockquote', 'pre', 'table', 'li']
    leaf_tags = ('div', 'dt', 'dd')  # 하위에 블록 요소가 없을 때만 문단으로 본다
    for node in body.find_all(block_tags + list(leaf_tags), recursive=True):
        if node.find_parent(['table']) and node.name != 'table':
            continue
        if node.find_parent(['blockquote', 'pre']) and node.name not in ('blockquote', 'pre'):
            continue
        if node.find_parent('li') and node.name != 'li':
            continue
        if node.name in leaf_tags:
            if node.find(block_tags + list(leaf_tags) + ['ul', 'ol']) is None:
                value = node.get_text(' ', strip=True)
                if value:
                    blocks.append({'type': 'p', 'text': _plain_inline(value)})
            continue
        if node.name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            level = min(int(node.name[1]), 3)
            value = node.get_text(' ', strip=True)
            if value:
                blocks.append(_heading_block(level, value, _plain_inline))
        elif node.name == 'p':
            value = node.get_text(' ', strip=True)
            if value:
                blocks.append({'type': 'p', 'text': _plain_inline(value)})
        elif node.name == 'blockquote':
            value = node.get_text(' ', strip=True)
            if value:
                blocks.append({'type': 'bq', 'text': _plain_inline(value)})
        elif node.name == 'pre':
            value = node.get_text('\n', strip=True)
            for line in value.splitlines():
                if line.strip():
                    blocks.append({'type': 'code', 'text': line.rstrip()})
        elif node.name == 'li':
            parts = []
            for child in node.contents:
                if getattr(child, 'name', None) in ('ul', 'ol'):
                    continue
                if hasattr(child, 'get_text'):
                    child_text = child.get_text(' ', strip=True)
                else:
                    child_text = str(child).strip()
                if child_text:
                    parts.append(child_text)
            value = ' '.join(parts)
            if value:
                depth = len(node.find_parents(['ul', 'ol'])) - 1
                blocks.append({'type': 'li', 'text': _plain_inline(value), 'depth': max(depth, 0)})
        elif node.name == 'table':
            block = _html_table_block(node)
            if block is not None:
                blocks.append(block)
    return blocks


def _html_table_block(node):
    """HTML <table> 요소를 표 블록으로 — 병합(rowspan·colspan)은 merged_cells로 남긴다. 머리 행이 없으면 None."""
    source_rows = []
    open_spans = 0  # 위 행의 rowspan이 아직 덮고 있는 행 수
    for tr in node.find_all('tr'):
        cells = [
            SourceCell(
                text=cell.get_text(' ', strip=True),
                row_span=_html_span(cell.get('rowspan')),
                col_span=_html_span(cell.get('colspan')),
            )
            for cell in tr.find_all(['th', 'td'])
        ]
        # 빈 <tr>도 rowspan이 덮는 자리면 남겨야 다음 행이 옆으로 밀리지 않는다.
        if cells or open_spans > 0:
            source_rows.append(cells)
        open_spans = max([open_spans - 1] + [cell.row_span - 1 for cell in cells])
    grid, merged_cells = expand_spanned_rows(source_rows)
    header, rows = block_rows_from_grid(grid)
    if not header:
        return None
    if merged_cells:
        return {'type': 'table', 'header': header, 'rows': rows, 'table_source': 'html', 'merged_cells': merged_cells}
    return {'type': 'table', 'header': header, 'rows': rows, 'table_source': 'html'}


_MD_HTML_TABLE_OPEN = re.compile(r'<table\b', re.IGNORECASE)
_MD_HTML_TABLE_CLOSE = re.compile(r'</table\s*>', re.IGNORECASE)


def _markdown_html_tables(lines, start):
    """Markdown 본문에서 start 줄에 시작하는 HTML 표를 읽는다 → (표 블록들, 다음 줄 번호) 또는 None.

    병합 셀은 파이프 표로 적을 수 없어 HTML 표로 적는다(이 앱의 Markdown 내보내기도 그렇게 낸다).
    닫는 </table>이 없거나 beautifulsoup4가 없거나 표로 읽히지 않으면 None — 종전대로 글로 처리한다.
    """
    depth = 0
    end = None
    for index in range(start, len(lines)):
        depth += len(_MD_HTML_TABLE_OPEN.findall(lines[index])) - len(_MD_HTML_TABLE_CLOSE.findall(lines[index]))
        if depth <= 0:
            end = index
            break
    if end is None:
        return None
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return None
    soup = BeautifulSoup('\n'.join(lines[start:end + 1]), 'html.parser')
    tables = [node for node in soup.find_all('table') if node.find_parent('table') is None]
    blocks = [block for block in (_html_table_block(node) for node in tables) if block is not None]
    return (blocks, end + 1) if blocks else None


def parse_csv_file(path):
    text = read_text_file(path)
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample)
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(text.splitlines(), dialect))
    rows = [[_plain_inline(cell) for cell in row] for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return []
    return [{'type': 'table', 'header': rows[0], 'rows': rows[1:], 'table_source': 'csv'}]


def _trim_grid(grid):
    while grid and not any(grid[-1]):
        grid.pop()
    max_cols = max((len(row) for row in grid), default=0)
    while max_cols > 0 and all((len(row) <= max_cols - 1 or row[max_cols - 1] == '') for row in grid):
        max_cols -= 1
    return [row[:max_cols] for row in grid]


def _xlsx_table_block(ws):
    # 서식만 지정된 먼 셀이 max_row/max_column을 부풀린다 — 값이 있는 범위만 읽는다.
    valued = [(cell.row, cell.column) for cell in getattr(ws, '_cells', {}).values() if cell.value is not None]
    if not valued:
        return None
    max_row = max(row for row, _ in valued)
    max_col = max(col for _, col in valued)
    if max_row * max_col > MAX_TABLE_CELLS:
        raise ValueError(
            f'시트 "{ws.title}"의 사용 범위({max_row:,}행×{max_col:,}열)가 처리 한도({MAX_TABLE_CELLS:,}칸)를 초과했습니다.'
        )
    top_left_spans = {}
    covered = set()
    for merged_range in ws.merged_cells.ranges:
        if merged_range.min_row > max_row or merged_range.min_col > max_col:
            continue
        last_row = min(merged_range.max_row, max_row)
        last_col = min(merged_range.max_col, max_col)
        row_span = last_row - merged_range.min_row + 1
        col_span = last_col - merged_range.min_col + 1
        top_left_spans[(merged_range.min_row, merged_range.min_col)] = (row_span, col_span)
        for row_index in range(merged_range.min_row, last_row + 1):
            for col_index in range(merged_range.min_col, last_col + 1):
                if row_index == merged_range.min_row and col_index == merged_range.min_col:
                    continue
                covered.add((row_index, col_index))
    source_rows = []
    for row_index in range(1, max_row + 1):
        source_row = []
        for col_index in range(1, max_col + 1):
            if (row_index, col_index) in covered:
                continue
            row_span, col_span = top_left_spans.get((row_index, col_index), (1, 1))
            value = ws.cell(row=row_index, column=col_index).value
            source_row.append(SourceCell('' if value is None else _plain_inline(str(value)), row_span, col_span))
        # 병합에 전부 가려진 행도 자리를 지켜야 이후 행·병합 좌표가 밀리지 않는다.
        source_rows.append(source_row)
    grid, merged_cells = expand_spanned_rows(source_rows)
    grid = _trim_grid(grid)
    header, rows = block_rows_from_grid(grid)
    if not header:
        return None
    col_count = len(header)
    merged_cells = [
        span for span in merged_cells
        if span[0] + span[2] <= len(grid) and span[1] + span[3] <= col_count
    ]
    block = {
        'type': 'table',
        'header': header,
        'rows': rows,
        'table_source': 'xlsx',
        'worksheet_title': ws.title,
    }
    if merged_cells:
        block['merged_cells'] = merged_cells
    return block


def parse_xlsx(path):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError('XLSX 변환에는 openpyxl이 필요함: pip install openpyxl') from exc

    wb = load_workbook(path, data_only=True)
    try:
        blocks = []
        for ws in wb.worksheets:
            table_block = _xlsx_table_block(ws)
            if table_block is None:
                continue
            blocks.append({'type': 'h', 'level': 2, 'text': ws.title})
            blocks.append(table_block)
        return blocks
    finally:
        wb.close()


def _odl_cell_text(cell):
    """tableCell.kids에서 텍스트를 추출하여 하나의 문자열로 반환."""
    parts = _odl_collect_text_parts(cell)
    return " ".join(parts)


def _odl_collect_text_parts(element):
    parts = []
    content = element.get("content", "").strip()
    if content:
        parts.append(content)
    for kid in element.get("kids", []):
        parts.extend(_odl_collect_text_parts(kid))
    for item in element.get("list items", []):
        item_content = item.get("content", "").strip()
        if item_content:
            parts.append(item_content)
        for kid in item.get("kids", []):
            parts.extend(_odl_collect_text_parts(kid))
    return parts


def _odl_span(cell, keys):
    for key in keys:
        value = cell.get(key)
        if value is None:
            continue
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return 1
    return 1


def _odl_table_grid(element):
    """ODL 셀 좌표(row/column number, span)로 원본 표 격자를 복원.

    병합 셀(rowspan/colspan)은 앵커 위치에만 내용을 두고 병합 범위는
    빈 칸으로 유지해 열 밀림을 방지한다. 좌표 정보가 없는 구버전 JSON은
    기존 순서 기반 배열로 폴백.

    Returns:
        (grid, merges) — merges는 (row, col, row_span, col_span) 목록.
        행·열 인덱스는 헤더 포함 0부터 시작하며, 빈 행 제거 후 좌표로 보정됨.
    """
    rows = element.get("rows", [])
    flat = [cell for row in rows for cell in (row.get("cells") or [])]
    if not flat:
        return [], []
    has_coords = all(
        isinstance(cell.get("row number"), int) and isinstance(cell.get("column number"), int)
        for cell in flat
    )
    if not has_coords:
        source_rows = []
        for row in rows:
            source_row = [
                SourceCell(
                    _odl_cell_text(cell),
                    _odl_span(cell, ("rowspan", "rowSpan", "row span", "row_span")),
                    _odl_span(cell, ("colspan", "colSpan", "column span", "col span", "col_span")),
                )
                for cell in (row.get("cells") or [])
            ]
            if any(cell.text for cell in source_row):
                source_rows.append(source_row)
        grid, merged_cells = expand_spanned_rows(source_rows)
        return grid, [tuple(span) for span in merged_cells]
    n_rows = max(cell["row number"] for cell in flat)
    n_cols = max(cell["column number"] + cell.get("column span", 1) - 1 for cell in flat)
    grid = [[''] * n_cols for _ in range(n_rows)]
    merges = []
    for cell in flat:
        r = cell["row number"] - 1
        c = cell["column number"] - 1
        grid[r][c] = _odl_cell_text(cell)
        row_span = max(int(cell.get("row span", 1) or 1), 1)
        col_span = max(int(cell.get("column span", 1) or 1), 1)
        if row_span > 1 or col_span > 1:
            merges.append((r, c, row_span, col_span))

    # 빈 행 제거 + 병합 좌표 보정
    kept = [ri for ri, row in enumerate(grid) if any(cell.strip() for cell in row)]
    if len(kept) == len(grid):
        return grid, merges
    new_index = {old: new for new, old in enumerate(kept)}
    remapped = []
    for r, c, row_span, col_span in merges:
        if r not in new_index:
            continue
        span_kept = sum(1 for ri in range(r, r + row_span) if ri in new_index)
        remapped.append((new_index[r], c, max(span_kept, 1), col_span))
    return [grid[ri] for ri in kept], remapped


def _odl_text_to_block(content, default_type="p"):
    """ODL 텍스트를 항목기호 정규화를 거쳐 li 또는 p 블록으로 변환.

    '1.다음 …'처럼 점 뒤 공백이 없는 PDF 추출 텍스트도
    공문서 항목기호 규칙('1. ' 1타)으로 정규화된다.
    """
    li_result = _detect_list_item(content)
    if li_result and li_result['marker'] != '•':
        return {
            'type': 'li',
            'text': li_result['text'],
            'depth': li_result['depth'],
            'marker': li_result['marker'],
            'content': li_result['content'],
        }
    return {'type': default_type, 'text': content, **({'depth': 1} if default_type == 'li' else {})}


def _odl_element_to_blocks(element):
    """opendataloader-pdf JSON element 하나를 내부 blocks 리스트로 변환."""
    blocks = []
    etype = element.get("type", "")

    if etype == "heading":
        level = min(max(int(element.get("heading level", 1)), 1), 3)
        content = element.get("content", "").strip()
        if content:
            blocks.append(_heading_block(level, content, str.strip))

    elif etype in ("paragraph", "caption"):
        content = element.get("content", "").strip()
        if content:
            blocks.append(_odl_text_to_block(content))

    elif etype == "table":
        grid, merges = _odl_table_grid(element)
        if grid:
            block = {"type": "table", "header": grid[0], "rows": grid[1:], "table_source": "pdf"}
            if merges:
                block["merged_cells"] = [list(span) for span in merges]
            blocks.append(block)

    elif etype == "list":
        for item in element.get("list items", []):
            content = item.get("content", "").strip()
            if content:
                blocks.append(_odl_text_to_block(content, default_type="li"))
            for child in item.get("kids", []):
                blocks.extend(_odl_element_to_blocks(child))

    elif etype == "text block":
        for child in element.get("kids", []):
            blocks.extend(_odl_element_to_blocks(child))

    # image / header / footer → 무시
    return blocks


def _odl_element_meta(element):
    """요소의 (page, x0, y0, x1, y1). 좌표 정보가 없으면 None."""
    bb = element.get('bounding box')
    page = element.get('page number')
    if not bb or len(bb) < 4 or not isinstance(page, int):
        return None
    try:
        return (page, float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
    except (TypeError, ValueError):
        return None


def _page_column_classifier(metas):
    """페이지 내 요소 좌표로 (열 판별 함수, 2단 여부)를 반환.

    열 판별 함수는 (x0, x1)을 받아 'left'/'right'/'full'을 돌려준다.
    """
    x_min = min(m[1] for m in metas)
    x_max = max(m[3] for m in metas)
    mid = (x_min + x_max) / 2
    tol = (x_max - x_min) * 0.05

    def column_of(x0, x1):
        if x0 < mid - tol and x1 > mid + tol:
            return 'full'
        return 'left' if (x0 + x1) / 2 < mid else 'right'

    columns = [column_of(m[1], m[3]) for m in metas]
    is_two_col = columns.count('left') >= 3 and columns.count('right') >= 3
    return column_of, is_two_col


def _odl_reading_order(elements):
    """2단 조판 페이지의 요소를 좌표 기반(좌열 전체 → 우열 전체)으로 재정렬.

    ODL이 좌/우 열 본문을 y좌표 순으로 교차 배열하는 경우(시험지 등)를
    교정한다. 중앙을 가로지르는 요소는 밴드 경계로 취급하고, 단일 컬럼
    페이지나 좌표 없는 요소가 있으면 원본 순서를 유지한다.
    """
    metas = [_odl_element_meta(e) for e in elements]
    if not elements or any(m is None for m in metas):
        return list(elements)
    pages = {}
    for element, meta in zip(elements, metas):
        pages.setdefault(meta[0], []).append((element, meta))
    ordered = []
    for page in sorted(pages):
        items = pages[page]
        classify, is_two_col = _page_column_classifier([m for _, m in items])

        def column_of(meta):
            return classify(meta[1], meta[3])

        if not is_two_col:
            ordered.extend(e for e, _ in items)
            continue
        # PDF 좌표(원점 좌하단): 위→아래 = y1 내림차순
        seq = sorted(
            ((item, column_of(item[1])) for item in items),
            key=lambda it: -it[0][1][4],
        )
        band = {'left': [], 'right': []}

        def flush_band():
            ordered.extend(e for e in band['left'])
            ordered.extend(e for e in band['right'])
            band['left'], band['right'] = [], []

        for (element, meta), col in seq:
            if col == 'full':
                flush_band()
                ordered.append(element)
            else:
                band[col].append(element)
        flush_band()
    return ordered


# ─── 변환 노트 (보완·경고 메시지를 CLI·GUI 양쪽에 전달) ─────────────────────────

_conversion_notes = []


def _add_conversion_note(message):
    _conversion_notes.append(message)


def pop_conversion_notes():
    notes = list(_conversion_notes)
    _conversion_notes.clear()
    return notes


# ─── ODL 누락 줄 자동 보완 (pdfplumber 교차 검증) ──────────────────────────────

_MATCH_TRANSLATE = str.maketrans({
    'ㆍ': '·', '∼': '~', '−': '-', '–': '-', '—': '-',
    ' ': '', '“': '"', '”': '"', '‘': "'", '’': "'",
})


def _norm_match_text(text):
    """엔진 간 대조용 정규화: 공백 제거 + 유사 문자 통일."""
    return re.sub(r'\s+', '', str(text or '')).translate(_MATCH_TRANSLATE)


def _odl_subtree_texts(element):
    """요소 서브트리의 모든 content 문자열 수집 (표 셀·목록 항목 포함)."""
    texts = []

    def walk(node):
        if isinstance(node, dict):
            content = str(node.get('content', '') or '')
            if content.strip():
                texts.append(content)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(element)
    return texts


def _group_words_into_lines(page_no, page_height, words):
    lines = []
    current, current_top = [], None
    for word in sorted(words, key=lambda w: (_word_number(w, 'top'), _word_number(w, 'x0'))):
        top = _word_number(word, 'top')
        if current_top is None or abs(top - current_top) <= 4:
            current.append(word)
            current_top = top if current_top is None else current_top
            continue
        lines.append(_line_from_words(page_no, page_height, current))
        current, current_top = [word], top
    if current:
        lines.append(_line_from_words(page_no, page_height, current))
    return lines


def _pdfplumber_page_lines(path):
    """pdfplumber로 페이지별 텍스트 줄을 좌표(PDF 좌표계)와 함께 추출.

    - 표 영역 안의 줄 제외 (셀 줄바꿈 차이로 인한 오탐 방지)
    - 2단 페이지는 열별로 줄을 구성 (좌·우 열 합성 줄 방지)
    """
    import pdfplumber

    lines = []
    with pdfplumber.open(str(path)) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            height = float(page.height or 0)
            table_bboxes = [t.bbox for t in (page.find_tables() or [])]
            words = [
                w for w in (page.extract_words() or [])
                if not any(_word_inside_bbox(w, bbox) for bbox in table_bboxes)
            ]
            mid = _pdfplumber_column_mid(getattr(page, 'width', 0), words)
            if mid is None:
                word_groups = [words]
            else:
                word_groups = [
                    [w for w in words if _word_center_x(w) < mid],
                    [w for w in words if _word_center_x(w) >= mid],
                ]
            for group in word_groups:
                lines.extend(_group_words_into_lines(page_no, height, group))
    return [ln for ln in lines if ln]


def _line_from_words(page_no, page_height, words):
    text = ' '.join(str(w.get('text', '')).strip() for w in words).strip()
    if not text:
        return None
    return {
        'page': page_no,
        'x0': min(_word_number(w, 'x0') for w in words),
        'x1': max(_word_number(w, 'x1') for w in words),
        # PDF 좌표계(원점 좌하단)로 변환: ODL bbox와 동일 기준
        'y_top': page_height - min(_word_number(w, 'top') for w in words),
        'text': text,
    }


_PAGE_NUMBER_LINE = re.compile(r'^[-‒–—]?\s*\d{1,3}\s*[-‒–—]?$')


def _merge_missing_lines(elements, lines):
    """ODL 결과에 없는 pdfplumber 줄을 좌표 기반 위치에 삽입.

    Returns:
        (elements, recovered_texts, warning_texts)
        - 확실한 위치를 찾은 줄은 paragraph 요소로 삽입
        - 페이지에 기준 요소가 없는 줄은 warning으로만 보고
        - 짧은 줄·쪽번호·반복 머리글(3개 페이지 이상 동일)은 무시
    """
    elements = list(elements)
    metas = [_odl_element_meta(e) for e in elements]
    if not elements or any(m is None for m in metas):
        return elements, [], []

    # 페이지별 코퍼스 (동일 텍스트가 여러 문항에 반복되는 경우 대비)
    page_corpus = {}
    for element, meta in zip(elements, metas):
        page_corpus.setdefault(meta[0], []).append(
            _norm_match_text(' '.join(_odl_subtree_texts(element)))
        )

    # ODL이 이미지로 처리한 영역(그림 내부 라벨)은 보완 대상에서 제외
    image_boxes = {}
    for element, meta in zip(elements, metas):
        if element.get('type') == 'image' and meta:
            image_boxes.setdefault(meta[0], []).append(meta[1:])

    def _inside_image(line):
        cx = (line['x0'] + line['x1']) / 2
        cy = line['y_top'] - 5
        for x0, y0, x1, y1 in image_boxes.get(line['page'], ()):
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return True
        return False

    # 머리글·꼬리말 제외: ODL 본문 요소 영역(envelope) 밖 y좌표의 줄
    page_envelope = {}
    for meta in metas:
        lo, hi = page_envelope.get(meta[0], (float('inf'), float('-inf')))
        page_envelope[meta[0]] = (min(lo, meta[2]), max(hi, meta[4]))

    def _outside_body(line):
        lo, hi = page_envelope.get(line['page'], (None, None))
        if lo is None:
            return False
        return line['y_top'] > hi + 5 or line['y_top'] - 10 < lo - 5

    def _missing_instances(page, norm, instances):
        """같은 페이지에서 norm이 등장하는 줄 인스턴스 중 ODL에 없는 것을 선별.

        동일 텍스트가 여러 문항에 반복될 수 있으므로, norm을 포함한 ODL
        요소의 y좌표와 인스턴스를 짝지어 남는 인스턴스만 누락으로 본다.
        """
        joined = ''.join(page_corpus.get(page, []))
        if norm not in joined:
            return list(instances)
        element_ys = [
            m[4] for element, m in zip(elements, metas)
            if m[0] == page and norm in _norm_match_text(' '.join(_odl_subtree_texts(element)))
        ]
        budget = max(1, len(element_ys))
        if len(instances) <= budget:
            return []
        # 요소 y와 가까운 인스턴스부터 '존재'로 매칭, 남는 것이 누락
        remaining = list(instances)
        for ey in element_ys:
            if not remaining:
                break
            closest = min(remaining, key=lambda ln: abs(ln['y_top'] - ey))
            remaining.remove(closest)
        # element_ys가 비었지만 joined에 있는 경우(조각 분할)는 1개를 존재로 간주
        if not element_ys and remaining:
            remaining = sorted(remaining, key=lambda ln: -ln['y_top'])[1:]
        return remaining

    page_joined = {page: ''.join(parts) for page, parts in page_corpus.items()}

    # (페이지, 정규화 텍스트) 단위로 묶어 누락 인스턴스 선별
    grouped = {}
    for line in lines:
        norm = _norm_match_text(line['text'])
        if len(norm) < 6 or _PAGE_NUMBER_LINE.match(line['text'].strip()):
            continue
        if _outside_body(line):
            continue
        if _inside_image(line):
            continue
        joined = page_joined.get(line['page'], '')
        if norm not in joined:
            # 부분 일치: 줄바꿈 병합 차이·그림 라벨 합성으로 인한 유사 중복 스킵
            trim = max(6, len(norm) // 3)
            if len(norm) > trim and (norm[trim:] in joined or norm[:-trim] in joined):
                continue
        grouped.setdefault((line['page'], norm), []).append(line)

    missing_lines = []
    for (page, norm), instances in grouped.items():
        missing_lines.extend(_missing_instances(page, norm, instances))

    recovered, warnings = [], []
    for line in sorted(missing_lines, key=lambda ln: (ln['page'], -ln['y_top'])):
        page_items = [(i, m) for i, m in enumerate(metas) if m and m[0] == line['page']]
        if not page_items:
            warnings.append(line['text'])
            continue
        classify, is_two_col = _page_column_classifier([m for _, m in page_items])
        candidates = page_items
        if is_two_col:
            line_col = classify(line['x0'], line['x1'])
            if line_col in ('left', 'right'):
                same_col = [
                    (i, m) for i, m in page_items
                    if classify(m[1], m[3]) == line_col
                ]
                if same_col:
                    candidates = same_col
        insert_at = None
        for i, m in candidates:
            if m[4] < line['y_top']:  # 요소 상단이 줄보다 아래 → 줄을 그 앞에
                insert_at = i
                break
        if insert_at is None:
            insert_at = candidates[-1][0] + 1
        synthetic = {
            'type': 'paragraph',
            'page number': line['page'],
            'bounding box': [line['x0'], line['y_top'] - 10, line['x1'], line['y_top']],
            'content': line['text'],
            'kids': [],
        }
        elements.insert(insert_at, synthetic)
        metas.insert(insert_at, _odl_element_meta(synthetic))
        recovered.append(line['text'])
    return elements, recovered, warnings


def _odl_data_to_blocks(data, source_path=None):
    """opendataloader-pdf JSON 최상위 객체 전체를 blocks 리스트로 변환.

    source_path가 주어지면 pdfplumber 교차 검증으로 ODL이 유실한 줄을
    자동 보완하고, 보완 불가 줄은 변환 노트로 보고한다.
    """
    elements = _odl_reading_order(data.get("kids", []))
    if source_path is not None:
        try:
            lines = _pdfplumber_page_lines(source_path)
        except Exception:
            lines = []
        if lines:
            elements, recovered, warnings = _merge_missing_lines(elements, lines)
            if recovered:
                _add_conversion_note(f'[보완] PDF 교차 검증: 누락 줄 {len(recovered)}건 자동 복구')
            for warning in warnings:
                _add_conversion_note(f'[확인 필요] 위치를 정하지 못한 누락 줄: {warning[:50]}')
    blocks = []
    for element in elements:
        blocks.extend(_odl_element_to_blocks(element))
    return blocks


def extract_pdf_blocks_odl(path):
    """opendataloader-pdf로 PDF를 JSON 추출하여 구조화된 blocks를 반환.

    Java 또는 opendataloader_pdf 패키지가 없으면 RuntimeError를 발생시킨다.
    """
    try:
        import opendataloader_pdf
    except ImportError as exc:
        raise RuntimeError(f"opendataloader_pdf 패키지 없음: {exc}") from exc

    with tempfile.TemporaryDirectory() as tmpdir:
        try:
            opendataloader_pdf.convert(
                input_path=[str(path)],
                output_dir=tmpdir,
                format="json",
            )
        except Exception as exc:
            raise RuntimeError(f"opendataloader-pdf 변환 실패: {exc}") from exc

        json_files = sorted(Path(tmpdir).glob("*.json"))
        if not json_files:
            raise RuntimeError("opendataloader-pdf: JSON 출력 파일을 찾을 수 없음")

        data = json.loads(json_files[0].read_text(encoding="utf-8"))

    blocks = _odl_data_to_blocks(data, source_path=path)
    if not blocks:
        raise RuntimeError("opendataloader-pdf: 추출된 blocks가 없음")
    return blocks


def _pdfplumber_clean_cell(value):
    if value is None:
        return ''
    text = re.sub(r'\s+', ' ', str(value).replace('\n', ' '))
    return _plain_inline(text)


def _pdfplumber_table_to_block(table_rows):
    rows = []
    for raw_row in table_rows or []:
        row = [_pdfplumber_clean_cell(cell) for cell in (raw_row or [])]
        if any(row):
            rows.append(row)
    if not rows:
        return None
    header, body = _normalize_parsed_table(rows[0], rows[1:])
    return {'type': 'table', 'header': header, 'rows': body, 'table_source': 'pdf'}


def _word_number(word, key):
    try:
        return float(word.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _word_center_y(word):
    return (_word_number(word, 'top') + _word_number(word, 'bottom')) / 2


def _word_inside_bbox(word, bbox):
    x = (_word_number(word, 'x0') + _word_number(word, 'x1')) / 2
    y = _word_center_y(word)
    left, top, right, bottom = bbox
    return left <= x <= right and top <= y <= bottom


def _words_in_vertical_band(words, top, bottom, table_bboxes):
    band_words = []
    for word in words:
        y = _word_center_y(word)
        if y < top or y >= bottom:
            continue
        if any(_word_inside_bbox(word, bbox) for bbox in table_bboxes):
            continue
        band_words.append(word)
    return band_words


def _pdfplumber_words_to_text(words):
    lines = []
    current_line = []
    current_top = None
    for word in sorted(words, key=lambda item: (_word_number(item, 'top'), _word_number(item, 'x0'))):
        text = str(word.get('text', '')).strip()
        if not text:
            continue
        top = _word_number(word, 'top')
        if current_top is None or abs(top - current_top) <= 4:
            current_line.append(text)
            current_top = top if current_top is None else current_top
            continue
        lines.append(' '.join(current_line))
        current_line = [text]
        current_top = top
    if current_line:
        lines.append(' '.join(current_line))
    return '\n'.join(lines)


def _word_center_x(word):
    return (_word_number(word, 'x0') + _word_number(word, 'x1')) / 2


def _pdfplumber_column_mid(page_width, words):
    """2단(좌/우) 레이아웃 감지. 2단이면 분할 x좌표, 아니면 None.

    페이지 중앙을 가로지르는 단어가 적고 좌·우에 내용이 고르게 분포할 때만
    2단으로 판단한다 (시험지·자료집의 2단 조판).
    """
    try:
        page_width = float(page_width or 0)
    except (TypeError, ValueError):
        return None
    if page_width <= 0 or not words or len(words) < 40:
        return None
    mid = page_width / 2
    crossing = sum(
        1 for w in words
        if _word_number(w, 'x0') < mid - 8 and _word_number(w, 'x1') > mid + 8
    )
    if crossing / len(words) > 0.08:
        return None
    left = sum(1 for w in words if _word_center_x(w) < mid)
    right = len(words) - left
    if min(left, right) / len(words) < 0.25:
        return None
    return mid


def _pdfplumber_region_blocks(words, table_items):
    """단어·표 목록 하나의 영역(열)을 위→아래 순서로 blocks로 변환."""
    table_items = sorted(table_items, key=lambda item: item[0][1])
    table_bboxes = [bbox for bbox, _ in table_items]
    blocks = []
    cursor = 0.0
    for bbox, block in table_items:
        text = _pdfplumber_words_to_text(_words_in_vertical_band(words, cursor, bbox[1], table_bboxes))
        if text.strip():
            blocks.extend(parse_plain_text(text))
        blocks.append(block)
        cursor = max(cursor, bbox[3])
    text = _pdfplumber_words_to_text(_words_in_vertical_band(words, cursor, float('inf'), table_bboxes))
    if text.strip():
        blocks.extend(parse_plain_text(text))
    return blocks


def _pdfplumber_page_to_blocks(page):
    table_items = []
    for table in page.find_tables() or []:
        block = _pdfplumber_table_to_block(table.extract())
        if block:
            table_items.append((table.bbox, block))

    words = page.extract_words() or []
    mid = _pdfplumber_column_mid(getattr(page, 'width', 0), words)

    if mid is not None:
        # 2단 조판: 좌측 열 전체 → 우측 열 전체 순서로 읽는다
        blocks = []
        for is_left in (True, False):
            side_words = [w for w in words if (_word_center_x(w) < mid) == is_left]
            side_tables = [
                (bbox, block) for bbox, block in table_items
                if (((bbox[0] + bbox[2]) / 2) < mid) == is_left
            ]
            blocks.extend(_pdfplumber_region_blocks(side_words, side_tables))
        return blocks

    if not table_items:
        page_text = page.extract_text() or ''
        if page_text.strip():
            return parse_markdown(page_text)

    return _pdfplumber_region_blocks(words, table_items)


def extract_pdf_blocks_pdfplumber(path):
    try:
        import pdfplumber
    except ImportError as exc:
        raise RuntimeError(f'pdfplumber 없음: {exc}') from exc

    blocks = []
    try:
        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages:
                blocks.extend(_pdfplumber_page_to_blocks(page))
    except Exception as exc:
        raise RuntimeError(f'pdfplumber 구조 추출 실패: {exc}') from exc
    if not blocks:
        raise RuntimeError('pdfplumber: 추출된 blocks가 없음')
    return blocks


def try_kordoc_pdf_text(path, kordoc_home=None):
    kordoc_dir = resolve_kordoc_dir(kordoc_home)
    if kordoc_dir is None:
        return None
    for cmd in _kordoc_commands(kordoc_dir, path):
        try:
            result = subprocess.run(
                cmd,
                cwd=str(kordoc_dir),
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=120,
                check=False,
                env=_utf8_subprocess_env(),
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        output = (result.stdout or '').strip()
        if result.returncode == 0 and output:
            return output
    return None


def extract_pdf_text_fallback(path):
    errors = []

    try:
        import pdfplumber
        parts = []
        with pdfplumber.open(str(path)) as pdf:
            for page in pdf.pages:
                text = page.extract_text() or ''
                if text.strip():
                    parts.append(text)
        if parts:
            return '\n\n'.join(parts)
    except ImportError as exc:
        errors.append(f'pdfplumber 없음: {exc}')
    except Exception as exc:
        errors.append(f'pdfplumber 실패: {exc}')

    try:
        import fitz
        parts = []
        with fitz.open(str(path)) as doc:
            for page in doc:
                text = page.get_text('text') or ''
                if text.strip():
                    parts.append(text)
        if parts:
            return '\n\n'.join(parts)
    except ImportError as exc:
        errors.append(f'PyMuPDF 없음: {exc}')
    except Exception as exc:
        errors.append(f'PyMuPDF 실패: {exc}')

    try:
        from pypdf import PdfReader
    except ImportError as exc:
        errors.append(f'pypdf 없음: {exc}')
    else:
        try:
            reader = PdfReader(str(path))
            parts = []
            for page in reader.pages:
                text = page.extract_text() or ''
                if text.strip():
                    parts.append(text)
            if parts:
                return '\n\n'.join(parts)
        except Exception as exc:
            errors.append(f'pypdf 실패: {exc}')

    detail = '; '.join(errors) if errors else '사용 가능한 PDF 텍스트 추출기가 없음'
    raise RuntimeError(f'PDF 텍스트 추출 실패: {detail}')


def parse_pdf(path, kordoc_home=None, pdf_mode='editable', asset_dir=None):
    mode = parse_pdf_mode(pdf_mode)
    match mode:
        case PdfMode.LAYOUT:
            if asset_dir is None:
                raise RuntimeError('PDF layout mode requires a caller-owned asset directory.')
            return render_pdf_layout(path, asset_dir)
        case PdfMode.EDITABLE:
            pass
        case unreachable:
            assert_never(unreachable)

    try:
        return extract_pdf_blocks_odl(path)
    except RuntimeError as odl_exc:
        _odl_warn = str(odl_exc)

    try:
        return extract_pdf_blocks_pdfplumber(path)
    except RuntimeError as plumber_exc:
        _plumber_warn = str(plumber_exc)

    text = try_kordoc_pdf_text(path, kordoc_home=kordoc_home)

    if text is None:
        try:
            text = extract_pdf_text_fallback(path)
        except RuntimeError as fb_exc:
            raise RuntimeError(
                f'PDF 텍스트 추출 실패.\n'
                f'  opendataloader-pdf: {_odl_warn}\n'
                f'  pdfplumber 구조 추출: {_plumber_warn}\n'
                f'  fallback: {fb_exc}'
            ) from fb_exc

    if not text.strip():
        raise RuntimeError(f'PDF에서 텍스트를 추출하지 못함: {path}')
    return parse_markdown(text)


# ─── DOCX 파서 ─────────────────────────────────────────────────────────────────

def _iter_block_items(doc):
    from docx.oxml.ns import qn
    from docx.table import Table as DocxTable
    from docx.text.paragraph import Paragraph as DocxParagraph

    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == qn('w:p'):
            yield DocxParagraph(child, doc)
        elif child.tag == qn('w:tbl'):
            yield DocxTable(child, doc)


def _list_depth(para):
    from docx.oxml.ns import qn
    pPr = para._p.pPr
    if pPr is None:
        return -1
    numPr = pPr.find(qn('w:numPr'))
    if numPr is None:
        return -1
    ilvl = numPr.find(qn('w:ilvl'))
    if ilvl is None:
        return 0
    try:
        return int(ilvl.get(qn('w:val'), 0))
    except (TypeError, ValueError):
        return 0


def _docx_cell_text(tc, text_tag):
    return ''.join(node.text for node in tc.iter() if node.tag == text_tag and node.text).strip()


def _docx_grid_span(tc):
    grid_span = tc.tcPr.gridSpan if tc.tcPr is not None else None
    if grid_span is None or grid_span.val is None:
        return 1
    return max(1, int(grid_span.val))


def _docx_vmerge_value(tc):
    vmerge = tc.tcPr.vMerge if tc.tcPr is not None else None
    return '' if vmerge is None or vmerge.val is None else str(vmerge.val)


def _docx_table_grid(table):
    from docx.oxml.ns import qn
    text_tag = qn('w:t')
    grid = []
    kept_rows = []
    merged_cells = []
    active_vertical = {}
    for row_index, table_row in enumerate(table._tbl.tr_lst):
        row_values = []
        col_index = 0
        for tc in table_row.tc_lst:
            while len(row_values) <= col_index:
                row_values.append('')
            col_span = _docx_grid_span(tc)
            vmerge = _docx_vmerge_value(tc)
            if vmerge == 'continue':
                merge_index = active_vertical.get(col_index)
                if merge_index is not None:
                    merged_cells[merge_index][2] += 1
                row_values[col_index] = ''
            else:
                for covered_col in range(col_index, col_index + col_span):
                    active_vertical.pop(covered_col, None)
                row_values[col_index] = _docx_cell_text(tc, text_tag)
                if col_span > 1 or vmerge == 'restart':
                    merged_cells.append([row_index, col_index, 1, col_span])
                    merge_index = len(merged_cells) - 1
                    if vmerge == 'restart':
                        for covered_col in range(col_index, col_index + col_span):
                            active_vertical[covered_col] = merge_index
            for covered_col in range(col_index + 1, col_index + col_span):
                while len(row_values) <= covered_col:
                    row_values.append('')
                row_values[covered_col] = ''
            col_index += col_span
        if any(row_values):
            kept_rows.append(row_index)
            grid.append(row_values)
    max_cols = max((len(row) for row in grid), default=0)
    normalized = [row + [''] * (max_cols - len(row)) for row in grid]
    # 빈 행을 뺐으므로 병합 좌표도 남은 행 기준으로 다시 매긴다(안 그러면 후처리가 엉뚱한 셀을 지움).
    remapped = []
    for row, col, row_span, col_span in merged_cells:
        covered_rows = [index for index, kept in enumerate(kept_rows) if row <= kept < row + row_span]
        if covered_rows and (len(covered_rows) > 1 or col_span > 1):
            remapped.append([covered_rows[0], col, len(covered_rows), col_span])
    return normalized, remapped


def _iter_docx_content_nodes(element):
    """Select one OOXML compatibility branch instead of duplicating fallback."""
    mc = '{http://schemas.openxmlformats.org/markup-compatibility/2006}'
    if element.tag == mc + 'AlternateContent':
        choices = [child for child in element if child.tag == mc + 'Choice']
        selected = next((child for child in choices if any(
            node.tag == '{http://schemas.openxmlformats.org/drawingml/2006/main}blip'
            for node in child.iter()
        )), None)
        if selected is None:
            selected = next((child for child in element if child.tag == mc + 'Fallback'), None)
        if selected is None and choices:
            selected = choices[0]
        if selected is not None:
            yield from _iter_docx_content_nodes(selected)
        return
    yield element
    if element.tag == '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}txbxContent':
        return  # 글상자 문단은 호출자가 독립 단락으로 처리한다.
    for child in element:
        yield from _iter_docx_content_nodes(child)


def _docx_paragraph_segments(para, asset_dir=None):
    """Yield text and embedded raster images in their original run order."""
    from docx.oxml.ns import qn

    text_parts = []
    for node in _iter_docx_content_nodes(para._p):
        if node.tag == qn('w:t'):
            text_parts.append(node.text or '')
        elif node.tag in (qn('w:tab'), qn('w:ptab')):
            text_parts.append('\t')
        elif node.tag == qn('w:noBreakHyphen'):
            text_parts.append('-')
        elif node.tag == qn('w:cr') or (node.tag == qn('w:br') and node.get(qn('w:type'), 'textWrapping') == 'textWrapping'):
            text_parts.append('\n')
        elif node.tag == qn('w:txbxContent'):
            # Keep text-box paragraphs separate instead of gluing them onto the
            # anchoring body paragraph.
            text = ''.join(text_parts).strip()
            text_parts = []
            if text:
                yield text
            boxed = [''.join(t.text or '' for t in inner.iter(qn('w:t'))).strip() for inner in node.iter(qn('w:p'))]
            boxed = [line for line in boxed if line]
            if boxed:
                _add_conversion_note('[확인 필요] DOCX 글상자 텍스트는 본문 순서의 독립 단락으로 배치합니다.')
            yield from boxed
        elif node.tag in (qn('a:blip'), '{urn:schemas-microsoft-com:vml}imagedata'):
            text = ''.join(text_parts).strip()
            text_parts = []
            if text:
                yield text
            rel_id = node.get(qn('r:embed')) or node.get(qn('r:id'))
            if not rel_id:
                _add_conversion_note('[확인 필요] DOCX 외부 연결 이미지는 다운로드하지 않습니다.')
                continue
            rel = para.part.rels.get(rel_id)
            if rel is None or rel.is_external:
                _add_conversion_note('[확인 필요] DOCX 이미지 관계가 누락되었거나 외부 연결입니다.')
                continue
            try:
                blob = rel.target_part.blob
                width_mm = height_mm = None
                ancestor = node
                while ancestor is not None and ancestor.tag != qn('w:drawing'):
                    ancestor = ancestor.getparent()
                if ancestor is not None:
                    extent = next(ancestor.iter(qn('wp:extent')), None)
                    if extent is not None:
                        width_mm = int(extent.get('cx', '0')) / 36000
                        height_mm = int(extent.get('cy', '0')) / 36000
                    if next(ancestor.iter(qn('wp:anchor')), None) is not None:
                        _add_conversion_note('[확인 필요] DOCX 떠 있는 이미지는 본문 순서의 독립 이미지로 배치합니다.')
                width, height, extension = _image_size_mm(blob, width_mm, height_mm)
                block = {'type': 'image', 'width_mm': width, 'height_mm': height, 'extension': extension}
                if asset_dir is None:
                    block['data'] = blob
                else:
                    asset_path = Path(asset_dir) / f'image-{hashlib.sha256(blob).hexdigest()}.{extension}'
                    if not asset_path.exists():
                        with asset_path.open('xb') as image_file:
                            image_file.write(blob)
                    block['path'] = str(asset_path)
                yield block
            except Exception:
                _add_conversion_note('[확인 필요] DOCX 이미지가 지원하지 않는 형식이거나 손상되어 삽입하지 못했습니다.')
    text = ''.join(text_parts).strip()
    if text:
        yield text


def _docx_text_block(para, text):
    style_name = para.style.name if para.style else ''
    heading_match = re.match(r'^(?:Heading|제목|머리말)\s*(\d+)$', style_name, re.IGNORECASE)
    if heading_match:
        return _heading_block(max(1, min(int(heading_match.group(1)), 3)), text, lambda value: value.strip())
    depth = _list_depth(para)
    if depth >= 0:
        return {'type': 'li', 'text': text, 'depth': min(depth, 7)}
    if re.search(r'[Qq]uote|인용', style_name):
        return {'type': 'bq', 'text': text}
    if re.search(r'[Cc]ode|코드', style_name):
        return {'type': 'code', 'text': text}
    if re.match(r'^(수신|경유|제목)\s*:', text):
        colon_idx = text.index(':')
        return {'type': 'official_header', 'key': text[:colon_idx].strip(), 'value': text[colon_idx + 1:].strip()}
    if re.search(r'[Hh]orizontal|구분선', style_name):
        return {'type': 'hr'}
    return {'type': 'p', 'text': text}


def parse_docx(docx_path, asset_dir=None):
    try:
        from docx import Document
        from docx.table import Table as DocxTable
    except ImportError as exc:
        raise RuntimeError('DOCX 변환에는 python-docx가 필요함: pip install python-docx') from exc

    doc = Document(docx_path)
    blocks = []

    for item in _iter_block_items(doc):
        if isinstance(item, DocxTable):
            if not item.rows:
                continue
            grid, merged_cells = _docx_table_grid(item)
            header, rows = block_rows_from_grid(grid)
            if all(not h for h in header) and not rows:
                continue
            block = {'type': 'table', 'header': header, 'rows': rows, 'table_source': 'docx'}
            if merged_cells:
                block['merged_cells'] = merged_cells
            from docx.oxml.ns import qn
            if any(node.tag in (qn('w:drawing'), qn('w:pict')) for node in item._tbl.iter()):
                _add_conversion_note('[확인 필요] DOCX 표 셀 내부 이미지는 삽입하지 않습니다. 원본과 대조하세요.')
            blocks.append(block)
            continue
        segments = list(_docx_paragraph_segments(item, asset_dir=asset_dir))
        if any(isinstance(segment, dict) for segment in segments) and any(isinstance(segment, str) for segment in segments):
            _add_conversion_note('[참고] DOCX 인라인 이미지와 텍스트는 순서대로 독립 단락에 배치합니다.')
        for segment in segments:
            blocks.append(segment if isinstance(segment, dict) else _docx_text_block(item, segment))

    return blocks


# ─── 확장자 자동 감지 ──────────────────────────────────────────────────────────

def detect_and_parse(file_path, kordoc_home=None, pdf_mode='layout', asset_dir=None, doc_type='plan', input_engine='native', kordoc_package=None):
    if doc_type not in _DOC_TYPES:
        raise ValueError(f'지원하지 않는 문서 유형: {doc_type} (지원: {", ".join(_DOC_TYPES)})')
    token = _ALLOW_ROMAN_LEVEL.set(doc_type != 'sihaengmun')
    try:
        if input_engine == 'kordoc':
            return parse_kordoc_document(file_path, package_dir=kordoc_package)
        if input_engine != 'native':
            raise ValueError(f'지원하지 않는 입력 엔진: {input_engine}')
        parsed = _parse_by_extension(file_path, kordoc_home=kordoc_home, pdf_mode=pdf_mode, asset_dir=asset_dir)
        if isinstance(parsed, list) and not parsed:
            # 빈 문서를 '완료'로 저장하면 내용 누락을 알 수 없다.
            raise RuntimeError('변환할 본문·표를 찾지 못했습니다. 원본 내용과 형식을 확인하세요.')
        return parsed
    finally:
        _ALLOW_ROMAN_LEVEL.reset(token)


def parse_kordoc_document(file_path, package_dir=None):
    # Optional dependency is imported only for this explicitly selected path.
    from document_ir import KORDOC_INPUT_EXTENSIONS, kordoc_to_blocks
    from kordoc_client import KordocClient

    path = as_path(file_path)
    require_file(path)
    _conversion_notes.clear()
    if path.suffix.lower() not in KORDOC_INPUT_EXTENSIONS:
        raise ValueError('kordoc 입력 엔진이 지원하지 않는 형식입니다: ' + path.suffix)
    response = KordocClient(package_dir=package_dir).request('parse', path=str(path))
    if response.get('status') not in ('success', 'partial') or not response.get('data'):
        error = response.get('error') or {}
        raise RuntimeError('kordoc 읽기 실패: ' + str(error.get('message') or response.get('status')))
    blocks, warnings = kordoc_to_blocks(response['data'])
    # 번호 제목은 다른 입력 경로와 같이 목록 항목으로(document_ir은 변환기 규칙에 의존하지 않게 여기서 바꾼다).
    blocks = [_heading_block(block['level'], block['text'], str.strip) if block.get('type') == 'h' else block for block in blocks]
    # Parser warnings may quote document content; regular conversion logs only
    # carry codes. Full details remain in the explicitly requested parse report.
    for warning in response.get('warnings', []):
        code = warning.get('code', 'WARNING') if isinstance(warning, dict) else 'WARNING'
        safe_code = re.sub(r'[^A-Za-z0-9_-]', '', str(code))[:80] or 'WARNING'
        _add_conversion_note(f'[확인 필요] kordoc 읽기 경고({safe_code}) — 세부 내용은 문서 도구의 읽기 보고서에서 확인하세요.')
    for warning in warnings:
        _add_conversion_note('[확인 필요] ' + str(warning))
    if response.get('status') == 'partial':
        _add_conversion_note('[확인 필요] kordoc이 일부 읽기만 완료했습니다. 원본과 대조하세요.')
    _add_conversion_note('[참고] kordoc 문서를 기관 기본 서식으로 재구성합니다. 원본 서식 보존 편집은 문서 도구의 패치를 사용하세요.')
    if not blocks:
        raise RuntimeError('kordoc 결과에 변환할 본문·표가 없습니다.')
    return blocks


def _parse_by_extension(file_path, kordoc_home=None, pdf_mode='layout', asset_dir=None):
    path = as_path(file_path)
    require_file(path)
    _conversion_notes.clear()
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        supported = ', '.join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f'지원하지 않는 형식: {ext}  (지원: {supported})')
    if ext == '.md':
        return parse_markdown(read_text_file(path), source_dir=path.parent)
    if ext == '.txt':
        return parse_plain_text(read_text_file(path))
    if ext == '.docx':
        return parse_docx(str(path), asset_dir=asset_dir)
    if ext in ('.html', '.htm'):
        return parse_html(read_text_file(path))
    if ext == '.csv':
        return parse_csv_file(path)
    if ext == '.xlsx':
        return parse_xlsx(path)
    if ext == '.pdf':
        capabilities = detect_capabilities()
        if not capabilities.pdf_enabled:
            raise RuntimeError(
                'PDF input is unavailable in this runtime; install a supported PDF stack '
                'or choose a runtime with layout/text capability.'
            )
        if pdf_mode == PdfMode.EDITABLE.value and not capabilities.odl_enabled:
            if capabilities.java_major is not None and capabilities.java_major < 11:
                reason = f'Java {capabilities.java_major}(11 미만)이라 opendataloader-pdf를 쓸 수 없어'
            else:
                reason = 'opendataloader-pdf를 쓸 수 없어'
            _add_conversion_note(
                f'[참고] PDF 편집 모드: {reason} pdfplumber·PyMuPDF·pypdf 대체 추출 사용 — '
                '표·읽기 순서 품질을 높이려면 Java 11 이상 설치 후 full 스택 사용'
            )
        return parse_pdf(
            path,
            kordoc_home=kordoc_home,
            pdf_mode=pdf_mode,
            asset_dir=asset_dir,
        )
    raise ValueError(f'지원하지 않는 형식: {ext}')


# ─── HWP COM 헬퍼 ─────────────────────────────────────────────────────────────

def format_hwp_startup_error(exc):
    return (
        'HWP COM 자동화 시작 실패. Hancom Office HWP 설치, COM 등록, '
        'FilePathCheckDLL 보안 모듈 등록 상태를 확인하세요. '
        f'원인: {exc}'
    )


try:
    import pywintypes as _pywintypes
    _COM_ERROR = _pywintypes.com_error
except ImportError:
    _COM_ERROR = None


def _com_call(fn, retries=3, delay=1.0):
    """Retry a callable on transient pywintypes.com_error (Windows COM instability)."""
    if _COM_ERROR is None:
        return fn()
    for attempt in range(retries):
        try:
            return fn()
        except _COM_ERROR:
            if attempt < retries - 1:
                time.sleep(delay)
            else:
                raise


_SECURITY_MODULE_KEY = r'Software\HNC\HwpAutomation\Modules'
_DEFAULT_SECURITY_MODULE = 'SecurityModule'  # 기존 관례 이름 — 레지스트리 등록 이름이 모두 실패할 때 마지막으로 시도
_SECURITY_MODULE_WARNING = (
    '[확인 필요] 한글 보안 모듈 등록 실패 — 저장·열기 때 한글이 파일 접근 허용을 물어 무인 실행이 멈출 수 있음 '
    r'(HKCU\Software\HNC\HwpAutomation\Modules 등록 확인)'
)


def _registered_security_modules():
    """HKCU에 등록된 한글 자동화 보안 모듈 값 이름(읽기 전용). 없거나 읽을 수 없으면 빈 목록."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SECURITY_MODULE_KEY) as key:
            return [winreg.EnumValue(key, index)[0] for index in range(winreg.QueryInfoKey(key)[1])]
    except (ImportError, OSError):
        return []


def register_security_module(hwp):
    """한글 자동화 보안 모듈 등록 — 레지스트리에 실제 등록된 이름을 먼저, 관례 이름을 마지막에 시도(N16).

    반환: 등록에 성공한 모듈 이름. 모두 실패하면 None(파일 접근 때 한글 확인 창이 뜰 수 있음).
    """
    for name in dict.fromkeys(_registered_security_modules() + [_DEFAULT_SECURITY_MODULE]):
        try:
            if hwp.RegisterModule('FilePathCheckDLL', name):
                return name
        except Exception:  # noqa: BLE001 — 이름별 시도, 전부 실패하면 None으로 보고
            continue
    return None


def create_hwp_object(visible=True, warn=None):
    try:
        import win32com.client
    except ImportError as exc:
        raise RuntimeError('HWP COM 자동화에는 pywin32가 필요함: pip install pywin32') from exc

    try:
        hwp = win32com.client.Dispatch('HWPFrame.HwpObject')
        if register_security_module(hwp) is None and warn is not None:
            warn(_SECURITY_MODULE_WARNING)
        hwp.XHwpWindows.Item(0).Visible = visible
        return hwp
    except Exception as exc:
        raise RuntimeError(format_hwp_startup_error(exc)) from exc


def _run_hwp_preflight_worker(visible=False):
    hwp = None
    problems = []
    try:
        hwp = create_hwp_object(visible=visible, warn=problems.append)
        if problems:
            raise RuntimeError(problems[0])
        return 'HWP COM preflight OK: HWPFrame.HwpObject 생성 및 보안 모듈 등록 성공'
    finally:
        if hwp is not None:
            try:
                hwp.Quit()
            except Exception:
                pass


def run_hwp_preflight(visible=False, timeout=45):
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        '--_preflight-worker',
    ]
    if visible:
        cmd.append('--_preflight-visible')
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
            check=False,
            env=_utf8_subprocess_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'HWP COM preflight timed out after {timeout} seconds.') from exc

    output = (result.stdout or '').strip()
    error = (result.stderr or '').strip()
    if result.returncode == 0:
        return output or 'HWP COM preflight OK'
    raise RuntimeError(error or output or 'HWP COM preflight failed.')


def insert_text(hwp, text):
    hwp.HAction.GetDefault('InsertText', hwp.HParameterSet.HInsertText.HSet)
    hwp.HParameterSet.HInsertText.Text = text
    _require_hwp_success(
        hwp.HAction.Execute('InsertText', hwp.HParameterSet.HInsertText.HSet),
        'InsertText',
    )


def break_para(hwp):
    _require_hwp_success(hwp.HAction.Run('BreakPara'), 'BreakPara')


def _blank_line(hwp):
    set_para_shape(hwp, align=0)
    set_char_shape(hwp, height=1300, font='body')
    break_para(hwp)


# 글꼴(2026-11-30 ICE Plan Studio 공문 조판 결정 이식, f2cae44): 본문은 휴먼명조, 표·코드는 맑은 고딕을
# 일곱 언어 슬롯 모두에 둔다 — 종전 영문 Arial·나머지 슬롯 함초롬바탕(새 문서 기본값 상속)을 한 글꼴로 정리.
# 슬롯 원칙(2026-12-01 사용자 판정): 정본 코드에 대응 지정이 있으면 따르고, 없으면 휴먼명조. 정본의 ○ 기호
# 한양신명조는 이 변환기에 ○ 항목 기호가 없어 해당 없음(원문 ○는 본문 슬롯대로 휴먼명조). 코드의 맑은 고딕은
# 슬롯이 아니라 역할 지정(Vault 서식 정본 §7-1 '코드·고정폭')이라 유지.
_CHAR_FACE_ITEMS = (
    'FaceNameHangul', 'FaceNameLatin', 'FaceNameHanja', 'FaceNameJapanese',
    'FaceNameOther', 'FaceNameSymbol', 'FaceNameUser',
)


def set_char_shape(hwp, height=1300, bold=False, italic=False, font='body'):
    face = '휴먼명조' if font == 'body' else '맑은 고딕'
    act = hwp.CreateAction('CharShape')
    pset = act.CreateSet()
    act.GetDefault(pset)
    pset.SetItem('Height', height)
    pset.SetItem('Bold', bold)
    pset.SetItem('Italic', italic)
    for item in _CHAR_FACE_ITEMS:
        pset.SetItem(item, face)
    _require_hwp_success(act.Execute(pset), 'CharShape')


def _require_hwp_success(result, operation):
    if result is False or result == 0:
        raise RuntimeError(f'HWP COM operation failed: {operation}')


def set_para_shape(hwp, align=0, space_before=0, space_after=0, indent_left=0, indent_first=0):
    act = hwp.CreateAction('ParagraphShape')
    pset = act.CreateSet()
    act.GetDefault(pset)
    # 정렬 항목은 'AlignType'(실COM 2026-12-01 확인): 0=양쪽(JUSTIFY)·1=왼쪽(LEFT)·2=오른쪽(RIGHT)·3=가운데(CENTER)·
    # 4=배분(DISTRIBUTE)·5=나눔(DISTRIBUTE_SPACE). 종전 'Align'은 없는 항목이라 오류 없이 무시돼 모든 문단이 양쪽 정렬로 저장됐다.
    pset.SetItem('AlignType', align)
    pset.SetItem('LineSpacingType', 0)
    pset.SetItem('LineSpacing', 160)
    pset.SetItem('PrevSpacing', space_before)
    pset.SetItem('NextSpacing', 200 if space_after == 0 else space_after)
    # 한글 줄 나눔(2026-11-30 공문 조판 결정): 본문은 글자 단위 — 종전 어절 단위('명사·조사 보호')에서 바꿈.
    # COM BreakNonLatinWord 0=어절·1=글자. HWPX에는 0→breakNonLatinWord="BREAK_WORD", 1→"KEEP_WORD"로
    # 저장되고, 한글은 KEEP_WORD를 글자 단위·BREAK_WORD를 어절 단위로 조판한다 — XML 이름이 동작과 반대.
    # 표의 짧은 칸·머리글만 표 후처리가 어절 단위 셀 문단 속성으로 바꾼다.
    pset.SetItem('BreakNonLatinWord', 1)
    # LeftMargin works with 0.5× ratio (COM LeftMargin=X → hp:case hc:left=X/2)
    # Pass indent_left×2 so that hp:case stores indent_left exactly.
    # Always set explicitly (even 0) to prevent inheritance from the previous paragraph's LeftMargin.
    pset.SetItem('LeftMargin', indent_left * 2)
    # IndentFirst has no COM equivalent — apply_list_hanging_indents handles hc:intent post-processing
    _require_hwp_success(act.Execute(pset), 'ParagraphShape')


def _rewrite_zip_entry(zip_path, entry_name, data):
    src = os.fspath(zip_path)
    fd, tmp_name = tempfile.mkstemp(suffix='.hwpx')
    os.close(fd)
    try:
        with zipfile.ZipFile(src, 'r') as zin, zipfile.ZipFile(tmp_name, 'w') as zout:
            for item in zin.infolist():
                content = data if item.filename == entry_name else zin.read(item.filename)
                zi = zipfile.ZipInfo(item.filename, item.date_time)
                zi.comment = item.comment
                zi.extra = item.extra
                zi.internal_attr = item.internal_attr
                zi.external_attr = item.external_attr
                zi.create_system = item.create_system
                zi.compress_type = item.compress_type
                zout.writestr(zi, content)
        shutil.move(tmp_name, src)
    finally:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)


def _hp_tag(name):
    return f'{{http://www.hancom.co.kr/hwpml/2011/paragraph}}{name}'


def _int_attr(element, name, default=0):
    try:
        return int(element.attrib.get(name, default) or default)
    except (TypeError, ValueError):
        return default


def _coerce_table_layout(layout):
    if isinstance(layout, dict):
        return layout.get('header') or [], layout.get('rows') or []
    return layout or [], []


def _ensure_child(parent, tag_name):
    tag = _hp_tag(tag_name)
    child = parent.find(tag)
    if child is None:
        child = ET.SubElement(parent, tag)
    return child


def _set_attrs(element, attrs):
    changed = False
    for key, value in attrs.items():
        value = str(value)
        if element.attrib.get(key) != value:
            element.set(key, value)
            changed = True
    return changed


def _apply_table_cell_margin(tbl, attrs):
    margin = _ensure_child(tbl, 'cellMargin')
    return _set_attrs(margin, attrs)


def _compact_cell_paragraphs(tc, attrs):
    changed = False
    for para in tc.findall('.//hp:p', {'hp': 'http://www.hancom.co.kr/hwpml/2011/paragraph'}):
        para_pr = _ensure_child(para, 'paraPr')
        changed = _set_attrs(para_pr, attrs) or changed
    return changed


def _iter_parent_child_pairs(root):
    for parent in root.iter():
        for child in list(parent):
            yield parent, child


def _compact_paragraph_after_table(root, tbl, attrs):
    for parent, child in _iter_parent_child_pairs(root):
        if child is not tbl:
            continue
        siblings = list(parent)
        idx = siblings.index(child)
        for next_sibling in siblings[idx + 1:]:
            if next_sibling.tag == _hp_tag('p'):
                para_pr = _ensure_child(next_sibling, 'paraPr')
                return _set_attrs(para_pr, attrs)
        return False
    return False


# hc:left in hp:case (HwpUnitChar) → hc:intent
# Section markers and bullets diverge at depths 2, 4, 6 — both sets included.
_LIST_CASE_LEFT_TO_INTENT = {
    620:  -620,  # depth=0  Ⅰ. / •
    900:  -540,  # depth=1  1~9. / •
    960:  -600,  # depth=1  wide: 10.+ or 가.(depth=1 context)
    1260: -540,  # depth=2  •
    1320: -600,  # depth=2  가.
    1620: -540,  # depth=3  1) / •
    1980: -540,  # depth=4  •
    2040: -600,  # depth=4  가)
    2400: -600,  # depth=5  (1) / •
    2760: -600,  # depth=6  •
    2880: -720,  # depth=6  (가)
    3060: -540,  # depth=7  ① / •
    3420: -540,  # depth=8  ㉮ / •
}
# hp:default stores 2× values (standard HWPUNIT, not HwpUnitChar)
_LIST_DEFAULT_LEFT_TO_INTENT = {k * 2: v * 2 for k, v in _LIST_CASE_LEFT_TO_INTENT.items()}

_NS_HH = 'http://www.hancom.co.kr/hwpml/2011/head'
_NS_HP = 'http://www.hancom.co.kr/hwpml/2011/paragraph'
_NS_HC = 'http://www.hancom.co.kr/hwpml/2011/core'


def apply_list_hanging_indents(hwpx_path):
    """Post-process header.xml: set hc:intent for list paragraph styles created by set_para_shape."""
    if not os.path.exists(hwpx_path):
        return
    header_name = 'Contents/header.xml'
    try:
        with zipfile.ZipFile(hwpx_path, 'r') as zf:
            header_xml = zf.read(header_name)
        for prefix, uri in re.findall(rb'xmlns:(\w+)="([^"]+)"', header_xml[:4096]):
            ET.register_namespace(prefix.decode(), uri.decode())
        root = ET.fromstring(header_xml)
        changed = False
        for para_pr in root.iter(f'{{{_NS_HH}}}paraPr'):
            for switch in para_pr.iter(f'{{{_NS_HP}}}switch'):
                for block in switch:
                    margin = block.find(f'{{{_NS_HH}}}margin')
                    if margin is None:
                        continue
                    left_elem = margin.find(f'{{{_NS_HC}}}left')
                    intent_elem = margin.find(f'{{{_NS_HC}}}intent')
                    if left_elem is None or intent_elem is None:
                        continue
                    left_val = int(left_elem.get('value', '0'))
                    is_case = block.tag == f'{{{_NS_HP}}}case'
                    lookup = _LIST_CASE_LEFT_TO_INTENT if is_case else _LIST_DEFAULT_LEFT_TO_INTENT
                    if left_val in lookup:
                        new_intent = str(lookup[left_val])
                        if intent_elem.get('value') != new_intent:
                            intent_elem.set('value', new_intent)
                            changed = True
        if not changed:
            return
        _rewrite_zip_entry(hwpx_path, header_name, serialize_hwpml_part(root))
    except Exception as e:
        _add_conversion_note(f'[경고] 목록 내어쓰기 후처리 실패: {e}')


# 공문서 목록 마커 패턴 (텍스트가 이 패턴으로 시작하면 목록 항목)
_LIST_MARKER_RE = re.compile(
    r'^(?:'
    r'[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.?[ \t]+\S'          # Ⅰ. 총칙
    r'|\d{1,2}\.(?!\d)[ \t]+\S'              # 1. 목적 (not 2026. 3.)
    r'|[가나다라마바사아자차카타파하]\.[ \t]+\S'       # 가. 방침
    r'|\d{1,2}\)[ \t]+\S'                    # 1) 세부
    r'|[가나다라마바사아자차카타파하]\)[ \t]+\S'       # 가) 대상
    r'|\(\d{1,2}\)[ \t]+\S'                  # (1) 내용
    r'|\([가나다라마바사아자차카타파하]\)[ \t]+\S'     # (가) 방법
    r'|[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳][ \t]*\S'  # ① 확인
    r'|[㉮㉯㉰㉱㉲㉳㉴㉵㉶㉷㉸㉹㉺㉻][ \t]*\S'      # ㉮ 보완
    r'|[•\-][ \t]+\S'                        # bullet/dash
    r')'
)


def fix_body_text_prid(hwpx_path):
    """Post-process section0.xml: fix body text paragraphs assigned to list paraPr IDs.

    HWP COM's SetItem('LeftMargin', 0) is silently ignored (treated as no-op).
    As a result, body text paragraphs that follow list items inherit the list's
    paraPr (left=900 etc.) instead of the body text paraPr (left=0 = paraPr=0).
    This function corrects those assignments in the generated HWPX.
    """
    if not os.path.exists(hwpx_path):
        return
    section_name = 'Contents/section0.xml'
    try:
        with zipfile.ZipFile(hwpx_path, 'r') as zf:
            header_xml = zf.read('Contents/header.xml')
            section_xml = zf.read(section_name)
        for source in (header_xml, section_xml):
            for prefix, uri in re.findall(rb'xmlns:(\w+)="([^"]+)"', source[:4096]):
                ET.register_namespace(prefix.decode(), uri.decode())
        hroot = ET.fromstring(header_xml)
        sroot = ET.fromstring(section_xml)

        # Collect paraPr IDs whose left value is a known list body-stop
        list_prid_set: set[str] = set()
        for para_pr in hroot.iter(f'{{{_NS_HH}}}paraPr'):
            pid = para_pr.get('id', '')
            if not pid:
                continue
            for switch in para_pr.iter(f'{{{_NS_HP}}}switch'):
                for block in switch:
                    if block.tag != f'{{{_NS_HP}}}case':
                        continue
                    margin = block.find(f'{{{_NS_HH}}}margin')
                    if margin is None:
                        continue
                    left_elem = margin.find(f'{{{_NS_HC}}}left')
                    if left_elem is None:
                        continue
                    if int(left_elem.get('value', '0')) in _LIST_CASE_LEFT_TO_INTENT:
                        list_prid_set.add(pid)

        if not list_prid_set:
            return

        # Fix paragraphs that use a list paraPr but are not list items
        changed = False
        for p in sroot.iter(f'{{{_NS_HP}}}p'):
            prid = p.get('paraPrIDRef', '')
            if prid not in list_prid_set:
                continue
            text = ''.join(t.text or '' for t in p.iter(f'{{{_NS_HP}}}t'))
            if text and _LIST_MARKER_RE.match(text):
                continue  # Proper list item — keep
            # Body text or blank paragraph: reset to Normal (paraPr=0)
            p.set('paraPrIDRef', '0')
            changed = True

        if changed:
            _rewrite_zip_entry(hwpx_path, section_name, serialize_hwpml_part(sroot))
    except Exception as e:
        _add_conversion_note(f'[경고] 본문 단락 paraPr 보정 실패: {e}')


# 페이지 여백 (HWPX_작성규칙 7-2): 상 25 / 하 20 / 좌우 25 / 머리말·꼬리말 10 (mm)
_MM_TO_HWPUNIT = 7200 / 25.4
_OFFICIAL_PAGE_MARGINS = {
    'top': round(25 * _MM_TO_HWPUNIT),
    'bottom': round(20 * _MM_TO_HWPUNIT),
    'left': round(25 * _MM_TO_HWPUNIT),
    'right': round(25 * _MM_TO_HWPUNIT),
    'header': round(10 * _MM_TO_HWPUNIT),
    'footer': round(10 * _MM_TO_HWPUNIT),
}
_OFFICIAL_LINE_SPACING = 160  # 정본 §7-3: 줄 간격 160% (apply_official_line_spacing가 header.xml에 강제)


def _table_cell_only_para_pr_ids(section_root):
    """표 셀 안에서만 쓰이는 문단 속성 id — 본문과 함께 쓰이는 속성은 빠진다."""
    inside, outside = set(), set()
    tc_tag, p_tag = f'{{{_NS_HP}}}tc', f'{{{_NS_HP}}}p'

    def walk(element, in_cell):
        for child in element:
            nested = in_cell or child.tag == tc_tag
            if child.tag == p_tag:
                (inside if nested else outside).add(child.get('paraPrIDRef'))
            walk(child, nested)

    walk(section_root, False)
    return inside - outside


def apply_official_line_spacing(hwpx_path):
    """Post-process header.xml: 단락 속성(paraPr)의 줄 간격을 160%로 강제 (정본 §7-3).

    단락 속성은 header.xml의 hh:paraPr 정의에 저장되고 hp:p가 paraPrIDRef로 참조한다.
    기존 hh:lineSpacing이 있으면 값만 갱신(자식 순서 위험 0), 없으면 switch 뒤에 삽입한다.
    표 셀 안에서만 쓰이는 속성은 건너뛴다 — 표 후처리가 준 셀 줄간격 150%(본청 실물형 표, 2026-11-30)를 지킨다.
    """
    if not os.path.exists(hwpx_path):
        return
    header_name = 'Contents/header.xml'
    ls_tag = f'{{{_NS_HH}}}lineSpacing'
    switch_tag = f'{{{_NS_HP}}}switch'
    try:
        with zipfile.ZipFile(hwpx_path, 'r') as zf:
            header_xml = zf.read(header_name)
            section_xml = zf.read('Contents/section0.xml') if 'Contents/section0.xml' in zf.namelist() else None
        for prefix, uri in re.findall(rb'xmlns:(\w+)="([^"]+)"', header_xml[:4096]):
            ET.register_namespace(prefix.decode(), uri.decode())
        root = ET.fromstring(header_xml)
        cell_only = _table_cell_only_para_pr_ids(ET.fromstring(section_xml)) if section_xml else set()
        changed = False
        for para_pr in root.iter(f'{{{_NS_HH}}}paraPr'):
            if para_pr.get('id') in cell_only:
                continue
            line_spacing = para_pr.find(ls_tag)
            if line_spacing is None:
                line_spacing = ET.Element(ls_tag)
                children = list(para_pr)
                insert_at = len(children)
                for index, child in enumerate(children):
                    if child.tag == switch_tag:
                        insert_at = index + 1
                        break
                para_pr.insert(insert_at, line_spacing)
            if _set_attrs(line_spacing, {'type': 'PERCENT', 'value': str(_OFFICIAL_LINE_SPACING), 'unit': 'HWPUNIT'}):
                changed = True
        if changed:
            _rewrite_zip_entry(hwpx_path, header_name, serialize_hwpml_part(root))
    except Exception as e:
        _add_conversion_note(f'[경고] 줄 간격 후처리 실패: {e}')


# 정본 §7-3 제목 단락 간격 (앞, 뒤) — 1pt = 100 HWPUNIT
_HEADING_SPACING = {
    'H1': (500, 250),
    'H2': (400, 200),
    'H3': (300, 150),
}


def _charpr_level_map(header_root):
    """charPr id → 제목 레벨('H1'/'H2'/'H3') 또는 None(본문). 정본 §7-1 크기 기준."""
    level = {}
    for cp in header_root.iter(f'{{{_NS_HH}}}charPr'):
        cid = cp.get('id')
        height = int(cp.get('height') or 0)
        bold = cp.find(f'{{{_NS_HH}}}bold') is not None
        if height >= 1600:
            level[cid] = 'H1'
        elif height >= 1400:
            level[cid] = 'H2'
        elif height >= 1300 and bold:
            level[cid] = 'H3'
        else:
            level[cid] = None
    return level


def _apply_para_margin(para_pr, prev, nxt):
    margins = list(para_pr.iter(f'{{{_NS_HH}}}margin'))
    if not margins:
        return False
    changed = False
    for margin in margins:
        for tag, value in (('prev', prev), ('next', nxt)):
            elem = margin.find(f'{{{_NS_HC}}}{tag}')
            if elem is None:
                elem = ET.SubElement(margin, f'{{{_NS_HC}}}{tag}')
            if elem.get('value') != str(value) or elem.get('unit') != 'HWPUNIT':
                elem.set('value', str(value))
                elem.set('unit', 'HWPUNIT')
                changed = True
    return changed


def _set_heading_para_spacing(header_root, section_root):
    """제목 단락(H1~H3)에 §7-3 앞/뒤 간격을 설정한다.

    제목 paraPr이 본문·타 레벨과 공유되면 clone을 만들어 제목 단락에만 재배정한다
    (본문 0/0 보존). 반환: (changed, cloned) — cloned는 새로 만든 paraPr 수.
    """
    char_level = _charpr_level_map(header_root)
    para_info = []  # (p_elem, ppid, level)
    usage = {}  # paraPrIDRef → 사용된 레벨 집합(None = 본문)
    for p in section_root.iter(f'{{{_NS_HP}}}p'):
        ppid = p.get('paraPrIDRef')
        if ppid is None:
            continue
        plevel = None
        for run in p.iter(f'{{{_NS_HP}}}run'):
            lv = char_level.get(run.get('charPrIDRef'))
            if lv is not None and (plevel is None or lv < plevel):  # H1<H2<H3 우선
                plevel = lv
        para_info.append((p, ppid, plevel))
        usage.setdefault(ppid, set()).add(plevel)

    para_by_id = {e.get('id'): e for e in header_root.iter(f'{{{_NS_HH}}}paraPr')}
    container = header_root.find(f'.//{{{_NS_HH}}}paraProperties')
    existing_ids = [int(i) for i in para_by_id if str(i).isdigit()]
    next_id = (max(existing_ids) + 1) if existing_ids else 0

    changed = False
    cloned = 0
    clone_map = {}  # (원본 ppid, level) → 새 paraPr id
    for ppid, levels in usage.items():
        heading_levels = {lv for lv in levels if lv is not None}
        if not heading_levels:
            continue  # 본문 전용 paraPr → 변경 없음
        if len(levels) == 1 and len(heading_levels) == 1:
            # 배타적 제목 paraPr → 제자리 설정
            para_pr = para_by_id.get(ppid)
            prev, nxt = _HEADING_SPACING[next(iter(heading_levels))]
            if para_pr is not None and _apply_para_margin(para_pr, prev, nxt):
                changed = True
        else:
            # 본문·타 레벨과 공유 → 레벨별 clone 생성
            source = para_by_id.get(ppid)
            if source is None or container is None:
                continue
            for level in heading_levels:
                clone = copy.deepcopy(source)
                new_id = str(next_id)
                next_id += 1
                clone.set('id', new_id)
                prev, nxt = _HEADING_SPACING[level]
                _apply_para_margin(clone, prev, nxt)
                container.append(clone)
                para_by_id[new_id] = clone
                clone_map[(ppid, level)] = new_id
                cloned += 1
                changed = True

    # 공유였던 제목 단락을 clone으로 재배정 (본문은 원본 유지)
    for p, ppid, level in para_info:
        if level is not None and (ppid, level) in clone_map:
            p.set('paraPrIDRef', clone_map[(ppid, level)])

    if cloned and container is not None and container.get('itemCnt') is not None:
        container.set('itemCnt', str(len(container.findall(f'{{{_NS_HH}}}paraPr'))))

    return changed, cloned


def _keep_table_headings_with_next(header_root, section_root):
    """표 바로 앞 제목과 사이의 빈 문단만 묶고, 긴 표의 쪽 나눔은 유지한다."""
    hp = f'{{{_NS_HP}}}'
    hh = f'{{{_NS_HH}}}'
    char_levels = _charpr_level_map(header_root)
    breaks_before = {
        para_pr.get('id') for para_pr in header_root.iter(f'{hh}paraPr')
        if any(setting.get('pageBreakBefore') == '1' for setting in para_pr.findall(f'{hh}breakSetting'))
    }
    paragraphs = section_root.findall(f'{hp}p')
    targets = []
    for index, paragraph in enumerate(paragraphs):
        if paragraph.find(f'{hp}run/{hp}tbl') is None:
            continue
        previous = index - 1
        while previous >= 0:
            candidate = paragraphs[previous]
            runs = candidate.findall(f'{hp}run')
            # 그림·필드·다른 표가 있는 문단은 빈 문단으로 건너뛰지 않는다.
            if any(child.tag != f'{hp}t' for run in runs for child in run):
                break
            text = ''.join(node.text or '' for run in runs for node in run.findall(f'{hp}t')).strip()
            if text:
                if any(char_levels.get(run.get('charPrIDRef')) for run in runs):
                    chain = paragraphs[previous:index + 1]
                    if not any(p.get('pageBreak') == '1' or p.get('columnBreak') == '1'
                               or p.get('paraPrIDRef') in breaks_before for p in chain[1:]):
                        targets.extend(chain[:-1])
                break
            previous -= 1

    container = header_root.find(f'.//{hh}paraProperties')
    if not targets or container is None:
        return False
    para_by_id = {p.get('id'): p for p in container.findall(f'{hh}paraPr')}
    next_id = max((int(pid) for pid in para_by_id if str(pid).isdigit()), default=-1) + 1
    clones = {}
    changed = False
    for paragraph in targets:
        pid = paragraph.get('paraPrIDRef')
        source = para_by_id.get(pid)
        if source is None:
            continue
        setting = source.find(f'{hh}breakSetting')
        if setting is not None and setting.get('keepWithNext') == '1' and setting.get('keepLines') == '1':
            continue
        if pid not in clones:
            clone = copy.deepcopy(source)
            clone_id = str(next_id)
            next_id += 1
            clone.set('id', clone_id)
            setting = clone.find(f'{hh}breakSetting')
            if setting is None:
                setting = ET.Element(f'{hh}breakSetting')
                children = list(clone)
                heading = clone.find(f'{hh}heading')
                clone.insert(children.index(heading) + 1 if heading is not None else 0, setting)
            setting.set('keepWithNext', '1')
            setting.set('keepLines', '1')
            container.append(clone)
            clones[pid] = clone_id
        paragraph.set('paraPrIDRef', clones[pid])
        changed = True
    if changed:
        container.set('itemCnt', str(len(container.findall(f'{hh}paraPr'))))
    return changed


def apply_official_paragraph_spacing(hwpx_path):
    """제목 단락 간격(정본 §7-3)과 제목·표 시작의 쪽 배치를 후처리한다.

    COM이 무시하는 SpaceBefore/After를 paraPr margin(hc:prev/next)으로 실제 반영한다.
    본문은 0/0(무변경). 제목이 본문과 paraPr을 공유하면 clone을 만들어 제목 단락에만
    재배정한다. 표 직전 제목과 사이 빈 문단도 공유 속성을 분리해 함께 배치한다.
    참조를 재배정한 경우 header.xml과 section0.xml을 함께 다시 쓴다.
    """
    if not os.path.exists(hwpx_path):
        return
    header_name = 'Contents/header.xml'
    section_name = 'Contents/section0.xml'
    try:
        with zipfile.ZipFile(hwpx_path, 'r') as zf:
            header_xml = zf.read(header_name)
            section_xml = zf.read(section_name)
        for xml in (header_xml, section_xml):
            for prefix, uri in re.findall(rb'xmlns:(\w+)="([^"]+)"', xml[:4096]):
                ET.register_namespace(prefix.decode(), uri.decode())
        header_root = ET.fromstring(header_xml)
        section_root = ET.fromstring(section_xml)
        changed, cloned = _set_heading_para_spacing(header_root, section_root)
        pagination_changed = _keep_table_headings_with_next(header_root, section_root)
        if cloned:
            _add_conversion_note(f'[참고] 제목 단락 간격: 공유 paraPr {cloned}건 분리 적용 (§7-3)')
        if changed or pagination_changed:
            _rewrite_zip_entry(hwpx_path, header_name, serialize_hwpml_part(header_root))
        if cloned or pagination_changed:
            # 간격·쪽 배치용 clone 참조를 section0.xml에도 함께 기록한다.
            _rewrite_zip_entry(hwpx_path, section_name, serialize_hwpml_part(section_root))
    except Exception as e:
        _add_conversion_note(f'[경고] 단락 간격 후처리 실패: {e}')


def apply_official_page_margins(hwpx_path):
    """Post-process section0.xml: 공문서 페이지 여백 적용."""
    if not os.path.exists(hwpx_path):
        return
    section_name = 'Contents/section0.xml'
    try:
        with zipfile.ZipFile(hwpx_path, 'r') as zf:
            section_xml = zf.read(section_name)
        for prefix, uri in re.findall(rb'xmlns:(\w+)="([^"]+)"', section_xml[:4096]):
            ET.register_namespace(prefix.decode(), uri.decode())
        root = ET.fromstring(section_xml)
        changed = False
        for page_pr in root.iter(f'{{{_NS_HP}}}pagePr'):
            margin = page_pr.find(f'{{{_NS_HP}}}margin')
            if margin is None:
                continue
            for key, value in _OFFICIAL_PAGE_MARGINS.items():
                if margin.get(key) != str(value):
                    margin.set(key, str(value))
                    changed = True
        if changed:
            _rewrite_zip_entry(hwpx_path, section_name, serialize_hwpml_part(root))
    except Exception as e:
        _add_conversion_note(f'[경고] 페이지 여백 후처리 실패: {e}')


def _section_text_width(root):
    """secPr의 페이지 크기·여백으로 본문 폭(HWPUNIT)을 계산. 없으면 None."""
    page_pr = root.find(f'.//{{{_NS_HP}}}pagePr')
    if page_pr is None:
        return None
    page_width = _int_attr(page_pr, 'width', 0)
    margin = page_pr.find(f'{{{_NS_HP}}}margin')
    if page_width <= 0 or margin is None:
        return None
    width = (
        page_width
        - _int_attr(margin, 'left', 0)
        - _int_attr(margin, 'right', 0)
        - _int_attr(margin, 'gutter', 0)
    )
    return width if width > 1000 else None


def apply_table_layout_profiles(hwpx_path, table_layouts):
    for note in _apply_table_layout_profiles_new(hwpx_path, table_layouts) or ():
        _add_conversion_note(note)


def apply_table_width_profiles(hwpx_path, table_headers):
    table_layouts = [{'header': header or [], 'rows': []} for header in (table_headers or [])]
    apply_table_layout_profiles(hwpx_path, table_layouts)


def insert_table(hwp, header, rows, table_role=None, column_widths=None, table_source=None, worksheet_title=None, merged_cells=None, try_col_width=True):
    """표 삽입. 반환: TableColWidth 액션 사용 가능 여부(액션이 None이면 False).

    열 너비는 XML 후처리(apply_table_layout_profiles)가 최종 적용하므로 COM 조정은 보조다.
    """
    all_rows = ([header] if header else []) + rows
    if not all_rows:
        return
    num_rows = len(all_rows)
    num_cols = max(len(r) for r in all_rows)
    layout = table_layout_for(
        header or [],
        rows,
        table_role=table_role if isinstance(table_role, str) else None,
        column_widths=column_widths if isinstance(column_widths, list) else None,
        table_source=table_source if isinstance(table_source, str) else None,
        worksheet_title=worksheet_title if isinstance(worksheet_title, str) else None,
        merged_cells=merged_cells if isinstance(merged_cells, list) else None,
    )
    col_widths = layout.column_widths
    row_heights = calc_row_heights(header or [], rows, col_widths)
    act = hwp.CreateAction('TableCreate')
    pset = act.CreateSet()
    act.GetDefault(pset)
    pset.SetItem('Rows', num_rows)
    pset.SetItem('Cols', num_cols)
    pset.SetItem('WidthType', 0)
    pset.SetItem('HeightType', 0)
    pset.SetItem('AutoHeight', True)
    for key, value in (('WidthValue', sum(col_widths)), ('HeightValue', sum(row_heights))):
        try:
            pset.SetItem(key, value)
        except Exception:
            pass
    _require_hwp_success(act.Execute(pset), 'TableCreate')
    col_width_available = True
    moved_right = 0
    if try_col_width:
        try:
            for ci, w in enumerate(col_widths):
                sel_act = hwp.CreateAction('TableColWidth')
                if sel_act is None:
                    col_width_available = False
                    break
                sel_pset = sel_act.CreateSet()
                sel_act.GetDefault(sel_pset)
                sel_pset.SetItem('Width', w)
                sel_act.Execute(sel_pset)
                if ci < num_cols - 1:
                    hwp.HAction.Run('TableRightCell')
                    moved_right += 1
        except Exception as e:
            _add_conversion_note(f'[경고] 열 너비 조정 실패: {e}')
        finally:
            for _ in range(moved_right):
                hwp.HAction.Run('TableLeftCell')
    first_cell = True
    for ri, row in enumerate(all_rows):
        is_header = (ri == 0 and header is not None)
        for ci in range(num_cols):
            if not first_cell:
                hwp.HAction.Run('TableRightCell')
            first_cell = False
            cell_text = row[ci] if ci < len(row) else ''
            if is_header:
                set_para_shape(hwp, align=layout.style.header_align)
                set_char_shape(hwp, height=1200, bold=True, font='table')
            else:
                set_para_shape(hwp, align=layout.style.body_align)
                set_char_shape(hwp, height=1200, font='table')
            if cell_text:
                insert_text(hwp, cell_text)
    hwp.HAction.Run('MoveDocEnd')
    break_para(hwp)
    return col_width_available


def configure_pdf_page_setup(hwp, pages):
    if not pages:
        raise ValueError('PDF layout requires at least one page')
    if not hasattr(hwp, 'HParameterSet'):
        return
    # hwp.CreateAction('PageSetup') + action.Execute() reports success but
    # silently discards margin changes in real HWP COM: re-reading the
    # parameter set afterward still shows the untouched document defaults
    # (e.g. LeftMargin stays 8504). hwp.HParameterSet.HSecDef combined with
    # hwp.HAction.GetDefault/Execute('PageSetup', ...) is the pattern that
    # actually persists margin changes.
    page_width = int(round(min(page.width_points for page in pages) * 100))
    page_height = int(round(max(page.height_points for page in pages) * 100))
    sec_def = hwp.HParameterSet.HSecDef
    hwp.HAction.GetDefault('PageSetup', sec_def.HSet)
    page_def = sec_def.PageDef
    page_def.PaperWidth = page_width
    page_def.PaperHeight = page_height
    page_def.Landscape = int(page_width > page_height)
    for item_name in ('TopMargin', 'BottomMargin', 'LeftMargin', 'RightMargin', 'HeaderLen', 'FooterLen', 'GutterLen'):
        setattr(page_def, item_name, 0)
    page_def.GutterType = 0
    _require_hwp_success(hwp.HAction.Execute('PageSetup', sec_def.HSet), 'PageSetup')


def insert_pdf_page_image(hwp, page: PdfPageImageBlock):
    if not page.image_path.is_file():
        raise FileNotFoundError(f'PDF layout asset missing: {page.image_path}')
    width_mm = page.width_points * 25.4 / 72
    height_mm = page.height_points * 25.4 / 72
    result = hwp.InsertPicture(
        str(page.image_path),
        True,
        1,
        False,
        False,
        0,
        width_mm,
        height_mm,
    )
    _require_hwp_success(result, f'InsertPicture({page.image_path})')


def insert_pdf_page_images(hwp, pages):
    if pages:
        first_page = pages[0]
        first_orientation = first_page.width_points > first_page.height_points
        for page in pages[1:]:
            orientation = page.width_points > page.height_points
            if (
                abs(page.width_points - first_page.width_points) > 0.01
                or abs(page.height_points - first_page.height_points) > 0.01
                or orientation != first_orientation
            ):
                raise RuntimeError('PDF layout pages have mixed dimensions or orientations')
    configure_pdf_page_setup(hwp, pages)
    for index, page in enumerate(pages):
        insert_pdf_page_image(hwp, page)
        if index + 1 < len(pages):
            _require_hwp_success(hwp.HAction.Run('BreakPage'), 'BreakPage')


# ─── 문서 빌드 ─────────────────────────────────────────────────────────────────

def insert_body_image(hwp, block):
    """Embed a raster image using the proven PDF picture insertion contract."""
    def insert(path):
        if not path.is_file():
            raise FileNotFoundError('본문 이미지 파일이 없습니다: ' + str(path))
        width, height = float(block['width_mm']), float(block['height_mm'])
        if not 0 < width <= 170 or not 0 < height <= 230:
            raise ValueError('본문 이미지 크기가 인쇄 영역을 벗어났습니다.')
        result = hwp.InsertPicture(str(path), True, 1, False, False, 0, width, height)
        _require_hwp_success(result, 'InsertPicture(body image)')

    if block.get('path'):
        insert(Path(block['path']))
    elif isinstance(block.get('data'), bytes):
        # Direct parse_docx/build_doc callers may use in-memory image blocks.
        # convert_file supplies a private asset folder lasting through SaveAs.
        extension = block.get('extension', 'png')
        if extension not in ('png', 'jpg', 'jpeg', 'gif', 'bmp', 'tif', 'tiff'):
            raise ValueError('지원하지 않는 본문 이미지 형식입니다.')
        with tempfile.TemporaryDirectory(prefix='anyway-to-hwpx-image-') as directory:
            path = Path(directory) / ('image.' + extension)
            path.write_bytes(block['data'])
            insert(path)
    else:
        raise ValueError('본문 이미지 데이터가 없습니다.')


def build_doc(hwp, blocks, doc_type='plan'):
    first_depth1_li_seen = False
    col_width_supported = True  # TableColWidth 미지원 확인 후에는 표마다 재시도하지 않음

    for i, blk in enumerate(blocks):
        t = blk.get('type')

        if t == 'h':
            lv = blk['level']
            heights = {1: 1600, 2: 1400, 3: 1300}
            sbefore = {1: 500, 2: 400, 3: 300}
            safter = {1: 250, 2: 200, 3: 150}
            # 제목(번호 없는 H1~H3)은 가운데(3) — 종전 값 1은 AlignType상 왼쪽이었고, 'Align' 결함으로 실제로는 양쪽 정렬이었다.
            set_para_shape(hwp, align=3, space_before=sbefore.get(lv, 300), space_after=safter.get(lv, 150))
            set_char_shape(hwp, height=heights.get(lv, 1300), bold=True, font='body')
            insert_text(hwp, blk['text'])
            break_para(hwp)
            set_para_shape(hwp, align=0)
            set_char_shape(hwp, height=1300, font='body')

        elif t == 'p':
            set_para_shape(hwp, align=0)
            set_char_shape(hwp, height=1300, font='body')
            insert_text(hwp, blk['text'])
            break_para(hwp)

        elif t == 'li':
            depth = blk.get('depth', 0)
            # 시행문은 항목 사이 빈 줄 없음(정본 §2-2 예시·§7-3 본문 단락 0pt, N19) — 계획서는 '1.' 단계 절 구분 유지
            if depth == 1 and doc_type != 'sihaengmun':
                if first_depth1_li_seen:
                    _blank_line(hwp)
                first_depth1_li_seen = True
            para_shape = official_list_para_shape(depth, blk.get('marker', ''))
            set_para_shape(
                hwp,
                align=para_shape['align'],
                space_before=para_shape.get('space_before', 0),
                space_after=para_shape.get('space_after', 0),
                indent_left=para_shape['indent_left'],
                indent_first=para_shape['indent_first'],
            )
            # Section markers (1. 가. Ⅰ. etc.) are bold; plain bullets (•) are not
            marker = blk.get('marker', '')
            bold = depth <= 2 and marker != '•'
            set_char_shape(hwp, height=1300, bold=bold, font='body')
            insert_text(hwp, blk['text'])
            break_para(hwp)

        elif t == 'bq':
            set_para_shape(hwp, align=1, indent_left=600)
            set_char_shape(hwp, height=1200, italic=True, font='body')
            insert_text(hwp, blk['text'])
            break_para(hwp)

        elif t == 'code':
            set_para_shape(hwp, align=1, indent_left=600)
            set_char_shape(hwp, height=1100, font='table')
            insert_text(hwp, blk['text'])
            break_para(hwp)

        elif t == 'hr':
            set_para_shape(hwp, align=3)
            set_char_shape(hwp, height=1000, font='body')
            insert_text(hwp, '─' * 30)
            break_para(hwp)

        elif t == 'image':
            set_para_shape(hwp, align=3)
            insert_body_image(hwp, blk)
            break_para(hwp)

        elif t == 'table':
            if i > 0:
                _blank_line(hwp)
            set_para_shape(hwp, align=0)
            set_char_shape(hwp, height=1200, font='table')
            available = insert_table(
                hwp,
                blk.get('header'),
                blk.get('rows', []),
                table_role=blk.get('table_role'),
                column_widths=blk.get('column_widths'),
                table_source=blk.get('table_source'),
                worksheet_title=blk.get('worksheet_title'),
                merged_cells=blk.get('merged_cells') or blk.get('merges'),
                try_col_width=col_width_supported,
            )
            if col_width_supported and not available:
                col_width_supported = False
                _add_conversion_note('[참고] 표 열 너비: 이 한글 버전은 TableColWidth 미지원 — XML 후처리로 적용')
            _blank_line(hwp)

        elif t == 'official_header':
            set_para_shape(hwp, align=0)
            set_char_shape(hwp, height=1300, font='body')
            insert_text(hwp, blk['key'] + ': ' + blk['value'])
            break_para(hwp)

        elif t == 'attachment':
            # 붙임 연속 항목(2.~)은 '붙임  ' 너비(시각폭 6자)만큼 들여 정렬
            indent = 720 if blk.get('cont') else 0
            set_para_shape(hwp, align=0, indent_left=indent)
            set_char_shape(hwp, height=1300, font='body')
            insert_text(hwp, blk['text'])
            break_para(hwp)


def _ends_with_end_mark(text):
    return (text or '').strip().rstrip('.').endswith('끝')


def append_end_mark_blocks(blocks):
    """공문서 '끝' 표시 규칙 (시행규칙 제4조제5항) — 블록 전처리.

    - 본문/붙임 마지막 글자 뒤 같은 줄에 2타 띄우고 '끝.'
    - 표로 끝난 경우 표 아래 왼쪽에서 1타 띄우고 '끝.' (별도 단락)
    - 이미 '끝'·'이하 빈칸'으로 마감된 문서는 그대로 둠
    """
    if not blocks:
        return blocks
    last = blocks[-1]
    if _ends_with_end_mark(last.get('text', '')):
        return blocks
    if last['type'] == 'table':
        last_rows = last.get('rows') or []
        if last_rows:
            last_row_text = ' '.join(last_rows[-1]).strip()
            if _ends_with_end_mark(last_row_text) or last_row_text == '이하 빈칸':
                return blocks
        return blocks + [{'type': 'p', 'text': ' 끝.'}]
    if last['type'] in ('p', 'li', 'bq', 'attachment'):
        updated = dict(last)
        updated['text'] = (updated.get('text', '') or '').rstrip() + '  끝.'
        return blocks[:-1] + [updated]
    return blocks + [{'type': 'p', 'text': '  끝.'}]


# 끝 온점 앞 공백은 온점이 있을 때만 소비 — '2026.3.22 행사'의 뒤 공백 보존(N17)
# 파일명·문서번호·규격('계획서_2026.03.22.hwpx', '2026.12.31.001', '1200.5.3mm')은 날짜가 아니다:
# 앞이 영숫자·밑줄·온점이거나 뒤가 영숫자(온점 뒤 포함)이면 건드리지 않는다.
_OFFICIAL_DATE_PATTERN = re.compile(
    r'(?<![A-Za-z0-9_.])(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})'
    r'(?:\s*\.(?![A-Za-z0-9]))?(?![A-Za-z0-9])(?!\.[A-Za-z0-9])'
)


def _format_official_date(match):
    year, month, day = match.group(1), int(match.group(2)), int(match.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return match.group(0)
    return f'{year}. {month}. {day}.'


def normalize_official_dates(blocks):
    """날짜 표기 규칙 (행정업무운영규정 영 제7조) — '2026.3.22' → '2026. 3. 22.'"""
    return _normalize_official_text(blocks, _OFFICIAL_DATE_PATTERN, _format_official_date)


def _normalize_official_text(blocks, pattern, formatter):
    """본문 블록의 text·value에 표기 정규화를 적용 (official_header는 value만 있을 수 있음)."""
    result = []
    for blk in blocks:
        if blk.get('type') in ('p', 'li', 'bq', 'attachment', 'official_header', 'h'):
            updated = dict(blk)
            for key in ('text', 'value'):
                if isinstance(updated.get(key), str) and updated[key]:
                    updated[key] = pattern.sub(formatter, updated[key])
            result.append(updated)
        else:
            result.append(blk)
    return result


_SINO_DIGITS = '영일이삼사오육칠팔구'
_SINO_PLACE = ('', '십', '백', '천')
_SINO_GROUP = ('', '만', '억', '조', '경')


def _sino_korean_amount(value):
    """정수를 한글 금액 표기로 변환 (정본 §1-2). 예: 113560 → 일십일만삼천오백육십.

    각 자리 숫자를 모두 표기(일십·일백 형식)하는 공문 금액 표기 방식.
    """
    n = int(value)
    if n == 0:
        return '영'
    sign = '마이너스' if n < 0 else ''
    n = abs(n)
    groups = []
    while n > 0:
        groups.append(n % 10000)
        n //= 10000
    parts = []
    for index in range(len(groups) - 1, -1, -1):
        group = groups[index]
        if group == 0:
            continue
        digits = ''
        for place in range(3, -1, -1):
            digit = (group // (10 ** place)) % 10
            if digit:
                digits += _SINO_DIGITS[digit] + _SINO_PLACE[place]
        parts.append(digits + _SINO_GROUP[index])
    return sign + ''.join(parts)


# 앞이 숫자·온점·쉼표이면 소수('1,385.5원')나 잘못 끊긴 수의 일부이므로 금액으로 보지 않는다.
_OFFICIAL_AMOUNT_PATTERN = re.compile(
    r'(?<![\d.,])금?(\d{1,3}(?:,\d{3})+|\d+)\s*원(?!\s*\()'
)
# 쉼표 없는 수 뒤의 '원'이 다른 낱말의 첫 글자인 경우('3원칙', '2026 원년', '3 원격수업')
_NON_AMOUNT_WON_WORD = re.compile(
    r'(?:칙|년|격|안|본|고|래|장|생|아|활|점|문|서|료|형|리|소|자|어|작|인|가(?!량))'
)


def _format_official_amount(match):
    raw = match.group(1)
    if ',' not in raw and _NON_AMOUNT_WON_WORD.match(match.string, match.end()):
        return match.group(0)
    digits = int(raw.replace(',', ''))
    return f'금{raw}원(금{_sino_korean_amount(digits)}원)'


def normalize_official_amounts(blocks):
    """금액 표기 규칙 (정본 §1-2) — '113,560원' → '금113,560원(금일십일만삼천오백육십원)'.

    이미 한글 병기된 금액(뒤에 '(...'가 오는 경우)은 건드리지 않는다.
    """
    return _normalize_official_text(blocks, _OFFICIAL_AMOUNT_PATTERN, _format_official_amount)


# ─── 공공언어 스타일 린트 (정본 §1-1, 경고 수준·비강제) ──────────────────────────

_STYLE_TEXT_TYPES = ('p', 'li', 'bq', 'attachment', 'official_header', 'h')

# (피할 표현, 권장 표현, 뒤에 오면 제외할 접미사 정규식) — 정본 §1-1 공공언어 순화 예시
_STYLE_LINT_RULES = (
    # '금일'은 금액 한글병기(금일백·금일십·금일원 등)의 Sino 표기와 충돌 → 금액 접미사 제외
    ('금일', '오늘', '[백십천만억조경원]'),
    ('향후', '앞으로', None),
    ('만전을 기해', '최선을 다할', None),
    ('에 있어서', '에서', None),
    ('에 위치한', '에 있는', None),
    ('에 의거', '에 따름', None),
    ('실시', '함/한다', '간'),  # '실시간'은 순화 대상 아님
)


# 표기 린트 등급: 산출물 문제([확인 필요])와 구분해 로그에만 표시, GUI '확인 필요' 집계 제외(사용자 결정 2026-09-28)
_NOTATION_TIER = '[표기 점검]'


def _lint_texts(blocks, include_tables=False):
    texts = []
    for blk in blocks:
        if blk.get('type') in _STYLE_TEXT_TYPES:
            if blk.get('text'):
                texts.append(blk['text'])
            if blk.get('value'):
                texts.append(blk['value'])
        elif include_tables and blk.get('type') == 'table':
            for row in ([blk.get('header') or []] + (blk.get('rows') or [])):
                texts.extend(str(cell) for cell in row if cell)
    return texts


def lint_official_style(blocks):
    """정본 §1-1 공공언어 순화·병렬('및') 경고를 반환한다(비강제, 텍스트 미수정)."""
    combined = '\n'.join(_lint_texts(blocks))
    notes = []
    for avoid, prefer, exclude in _STYLE_LINT_RULES:
        if exclude:
            # exclude는 정규식 조각(문자클래스 허용) — negative lookahead로 제외
            found = re.search(re.escape(avoid) + f'(?!{exclude})', combined)
        else:
            found = avoid in combined
        if found:
            notes.append(f"{_NOTATION_TIER} 공공언어 순화: '{avoid}' → '{prefer}' 권장 (정본 §1-1)")
    if '및' in combined:
        notes.append(f"{_NOTATION_TIER} '및' 사용 — '와/과/·'로 병렬관계 명확화 검토 (정본 §1-1)")
    return notes


# 숫자(콤마 허용) + '천원' 축약 — 예: 400천원, 3,400천원 (정본 §1-2 위반)
_CHEONWON_PATTERN = re.compile(r'\d[\d,]*\s*천\s*원')


def lint_money_notation(blocks):
    """정본 §1-2 금액 표기 — '천원' 축약 경고를 반환한다(비강제, 텍스트 미수정).

    금액은 '천원'으로 줄이지 않고 아라비아 숫자로 적는다(예: 345,000원).
    예산액은 대부분 표 안에 나오므로 lint_official_style과 달리 표 셀까지 스캔한다.
    """
    combined = '\n'.join(_lint_texts(blocks, include_tables=True))
    if _CHEONWON_PATTERN.search(combined):
        return [f"{_NOTATION_TIER} 금액 표기: '천원' 축약 대신 아라비아 숫자로 (예: 345,000원) (정본 §1-2)"]
    return []


# '오후 3시 20분'·'14시 30분'·'오전 9시' — '2시간'(기간)은 제외. 정본 §1-2: 24시각제·시분 글자 생략·쌍점
_TIME_EXPR_PATTERN = re.compile(r'(?:(오전|오후)\s*)?(?<!\d)(\d{1,2})\s*시(?!간)(?:\s*(\d{1,2})\s*분)?')


def _suggest_24h(match):
    meridiem, hour, minute = match.group(1), int(match.group(2)), int(match.group(3) or 0)
    if meridiem == '오후' and hour < 12:
        hour += 12
    elif meridiem == '오전' and hour == 12:
        hour = 0
    return f'{hour}:{minute:02d}'


def lint_official_time(blocks):
    """정본 §1-2 시간 표기(24시각제·쌍점) 경고를 1건으로 요약해 반환한다(비강제, 텍스트 미수정)."""
    hits = [
        match
        for text in _lint_texts(blocks, include_tables=True)
        for match in _TIME_EXPR_PATTERN.finditer(text)
        if int(match.group(2)) <= 24
    ]
    if not hits:
        return []
    first = hits[0]
    more = ' 등' if len(hits) > 1 else ''
    return [
        f"{_NOTATION_TIER} 시간 표기 {len(hits)}건: '{first.group(0).strip()}' → '{_suggest_24h(first)}'{more}"
        " — 24시각제·쌍점 표기 권장 (정본 §1-2)"
    ]


# ─── 산출물 자가검증 (변환 직후, 표준 라이브러리) ────────────────────────────────

_SECTION_PART_RE = re.compile(r'Contents/section\d+\.xml')
_ROOT_OPEN_TAG_RE = re.compile(rb'<(?![?!])[^>]*>')


def self_check_hwpx(hwpx_path):
    """변환 직후 산출물의 구조 이상을 [확인 필요] note 목록으로 반환한다.

    ZIP·mimetype·XML 파싱·루트 선언(정품 한컴 15종)·표 rowCnt/colCnt만 가볍게 본다.
    편집기 안전성 게이트(scripts/hwpx_editor_safety_gate.py)를 대체하지 않는다.
    """
    problems = []
    try:
        package = zipfile.ZipFile(hwpx_path)
    except (OSError, zipfile.BadZipFile) as exc:
        return [f'[확인 필요] 산출물 자가검증: HWPX(ZIP)를 열 수 없음 — {exc}']
    with package:
        entries = package.infolist()
        if not entries or entries[0].filename != 'mimetype' or entries[0].compress_type != zipfile.ZIP_STORED:
            problems.append('mimetype이 첫 엔트리·무압축이 아님')
        for entry in entries:
            if not entry.filename.endswith(('.xml', '.hpf')):
                continue
            data = package.read(entry.filename)
            try:
                root = ET.fromstring(data)
            except ET.ParseError as exc:
                problems.append(f'{entry.filename} XML 파싱 실패({exc})')
                continue
            is_section = bool(_SECTION_PART_RE.fullmatch(entry.filename))
            if is_section or entry.filename == 'Contents/header.xml':
                open_tag = _ROOT_OPEN_TAG_RE.search(data)
                declared = open_tag.group(0) if open_tag else b''
                missing = [prefix for prefix in HWPML_ROOT_NAMESPACES if f'xmlns:{prefix}="'.encode() not in declared]
                if missing:
                    more = '…' if len(missing) > 3 else ''
                    problems.append(f'{entry.filename} 루트 네임스페이스 {len(missing)}종 누락({", ".join(missing[:3])}{more})')
            if is_section and any(
                not tbl.get('rowCnt') or not tbl.get('colCnt') for tbl in root.iter(f'{{{_NS_HP}}}tbl')
            ):
                problems.append(f'{entry.filename} 표 rowCnt/colCnt 누락')
            if is_section and any(
                tr.find(f'{{{_NS_HP}}}tc') is None for tr in root.iter(f'{{{_NS_HP}}}tr')
            ):
                problems.append(f'{entry.filename} 셀이 없는 표 행 — 한글에서 열리지 않을 수 있음')
    return [f'[확인 필요] 산출물 자가검증: {problem}' for problem in problems]


# ─── 변환 실행 ─────────────────────────────────────────────────────────────────

def build_output_path(src_path, output_dir):
    src = as_path(src_path)
    out_dir = as_path(output_dir) if output_dir else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    candidate = out_dir / f'{src.stem}.hwpx'
    if not candidate.exists():
        return candidate
    for idx in range(2, 1000):
        candidate = out_dir / f'{src.stem} - {idx}.hwpx'
        if not candidate.exists():
            return candidate
    raise FileExistsError(f'저장 가능한 파일명을 찾지 못함: {out_dir / (src.stem + ".hwpx")}')


def _output_manifest_path(output_dir):
    return as_path(output_dir) / OUTPUT_MANIFEST_NAME


def read_output_manifest(output_dir):
    manifest_path = _output_manifest_path(output_dir)
    if not manifest_path.exists():
        return []
    try:
        data = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f'출력 폴더 manifest를 읽을 수 없음: {manifest_path}') from exc
    files = data.get('files', [])
    if not isinstance(files, list):
        raise RuntimeError(f'출력 폴더 manifest 형식이 올바르지 않음: {manifest_path}')
    return [str(item) for item in files if isinstance(item, str)]


def write_output_manifest(output_dir, output_files):
    out_dir = as_path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    names = []
    for output_file in output_files:
        candidate = Path(output_file)
        if not candidate.is_absolute():
            if '..' in candidate.parts:
                raise RuntimeError(f'manifest에 출력 폴더 밖의 파일을 기록할 수 없음: {output_file}')
            names.append(candidate.as_posix())
            continue
        output_path = candidate.expanduser().resolve()
        try:
            names.append(output_path.relative_to(out_dir).as_posix())
        except ValueError as exc:
            raise RuntimeError(f'manifest에 출력 폴더 밖의 파일을 기록할 수 없음: {output_path}') from exc
    payload = {
        'app': 'anyway_to_hwpx',
        'files': sorted(dict.fromkeys(names)),
    }
    _output_manifest_path(out_dir).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )


_APP_TEMP_DIR_PREFIXES = ('anyway-to-hwpx-pdf-', 'anyway-to-hwpx-docx-', '.conversion-', '.to-md-')


def prepare_output_dir(output_dir, empty_output_folder=False, protected_paths=()):
    out_dir = as_path(output_dir)
    if empty_output_folder:
        for protected in protected_paths:
            if as_path(protected).is_relative_to(out_dir):
                raise ValueError('입력 원본이 출력 정리 폴더 안에 있습니다. --empty-output-folder를 사용할 수 없습니다.')
    out_dir.mkdir(parents=True, exist_ok=True)
    if not empty_output_folder:
        return out_dir

    manifest_path = _output_manifest_path(out_dir)
    children = [child for child in out_dir.iterdir() if child.name != OUTPUT_MANIFEST_NAME]
    if children and not manifest_path.exists():
        raise RuntimeError(
            f'출력 폴더가 비어 있지 않고 이 앱의 manifest가 없음: {out_dir}\n'
            f'다른 파일 보호를 위해 --empty-output-folder를 중단함.'
        )

    managed_files = set(read_output_manifest(out_dir))
    unknown_files = []
    for child in children:
        rel_name = child.relative_to(out_dir).as_posix()
        # 중단된 변환이 남긴 이 앱의 임시 폴더는 관리 대상으로 보고 함께 비운다.
        if child.is_dir() and child.name.startswith(_APP_TEMP_DIR_PREFIXES):
            continue
        if rel_name not in managed_files:
            unknown_files.append(rel_name)
    if unknown_files:
        preview = ', '.join(unknown_files[:5])
        raise RuntimeError(
            f'출력 폴더에 manifest가 관리하지 않는 파일이 있음: {preview}\n'
            f'다른 파일 보호를 위해 --empty-output-folder를 중단함.'
        )

    for child in children:
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    write_output_manifest(out_dir, [])
    return out_dir


def record_output_file(output_dir, output_file):
    if output_dir is None:
        return
    out_dir = as_path(output_dir)
    if not _output_manifest_path(out_dir).exists():
        return
    files = read_output_manifest(out_dir)
    output_path = as_path(output_file)
    try:
        rel_name = output_path.relative_to(out_dir).as_posix()
    except ValueError:
        return
    files.append(rel_name)
    write_output_manifest(out_dir, files)


def convert_file(
    hwp,
    src_path,
    hwpx_path,
    insert_end_mark=False,
    kordoc_home=None,
    diagnose_stage: DiagnoseStageReporter | None = None,
    pdf_mode='layout',
    doc_type='plan',
    official=False,
    input_engine='native',
    kordoc_package=None,
):
    src = as_path(src_path)
    out = as_path(hwpx_path)
    if src == out or (out.exists() and src.exists() and os.path.samefile(src, out)):
        raise ValueError('입력 원본을 덮어쓸 수 없습니다. 새 HWPX 경로를 선택하세요.')
    selected_pdf_mode = parse_pdf_mode(pdf_mode)
    if diagnose_stage:
        diagnose_stage('parse_source')
    is_pdf = src.suffix.lower() == '.pdf'

    def convert_loaded(parsed):
        rendered_layout = isinstance(parsed, RenderedPdfLayout)
        notes = pop_conversion_notes()
        blocks = parsed
        # 공문 표기 정규화는 --official 단독으로도, --insert-end-mark(현행 의미: 정규화 포함)로도 켜진다
        if not rendered_layout and (official or insert_end_mark):
            blocks = normalize_official_dates(blocks)
            blocks = normalize_official_amounts(blocks)
            notes.extend(lint_official_style(blocks))
            notes.extend(lint_money_notation(blocks))
            notes.extend(lint_official_time(blocks))
            if insert_end_mark:
                blocks = append_end_mark_blocks(blocks)
        table_layouts = [
            {
                'header': blk.get('header') or [],
                'rows': blk.get('rows') or [],
                'table_role': blk.get('table_role') or '',
                'column_widths': blk.get('column_widths') or [],
                'table_source': blk.get('table_source') or '',
                'worksheet_title': blk.get('worksheet_title') or '',
                'merged_cells': blk.get('merged_cells') or blk.get('merges') or [],
            }
            for blk in blocks
            if blk.get('type') == 'table'
        ] if not rendered_layout else []

        if diagnose_stage:
            diagnose_stage('XHwpDocuments.Add')
        _com_call(lambda: hwp.XHwpDocuments.Add(isTab=False))
        time.sleep(0.5)
        doc = hwp.XHwpDocuments.Item(hwp.XHwpDocuments.Count - 1)

        try:
            try:
                if diagnose_stage:
                    diagnose_stage('build_doc')
                if rendered_layout:
                    insert_pdf_page_images(hwp, parsed.pages)
                else:
                    build_doc(hwp, blocks, doc_type=doc_type)
            except Exception as exc:
                if rendered_layout:
                    raise RuntimeError(f'PDF layout build failed for {src.name}: {exc}') from exc
                raise
            try:
                if diagnose_stage:
                    diagnose_stage('SaveAs')
                save_result = _com_call(lambda: hwp.SaveAs(str(out), 'HWPX', 'lock:false'))
                _require_hwp_success(save_result, 'SaveAs')
            except Exception as exc:
                if rendered_layout:
                    raise RuntimeError(f'PDF layout save failed for {src.name}: {exc}') from exc
                raise
            time.sleep(0.5)
        finally:
            if diagnose_stage:
                diagnose_stage('doc.Close')
            _com_call(lambda: doc.Close(isDirty=False))
            time.sleep(0.3)
        if rendered_layout:
            notes.extend(pop_conversion_notes())
            notes.extend(self_check_hwpx(out))
            return {'notes': notes}
        if diagnose_stage:
            diagnose_stage('postprocess')
        apply_official_page_margins(out)
        apply_table_layout_profiles(out, table_layouts)
        apply_list_hanging_indents(out)
        fix_body_text_prid(out)
        apply_official_line_spacing(out)
        apply_official_paragraph_spacing(out)
        notes.extend(pop_conversion_notes())  # 빌드·후처리 단계 note 합류
        notes.extend(self_check_hwpx(out))
        if diagnose_stage:
            diagnose_stage('finalize')
        return {'notes': notes}

    engine_options = {} if input_engine == 'native' and kordoc_package is None else {
        'input_engine': input_engine, 'kordoc_package': kordoc_package,
    }
    needs_assets = input_engine == 'native' and (
        (is_pdf and selected_pdf_mode is PdfMode.LAYOUT) or src.suffix.lower() == '.docx'
    )
    if needs_assets:
        temp_parent = str(out.parent) if out.parent.is_dir() else None
        prefix = 'anyway-to-hwpx-pdf-' if is_pdf else 'anyway-to-hwpx-docx-'
        with tempfile.TemporaryDirectory(prefix=prefix, dir=temp_parent) as temp_dir:
            parsed = detect_and_parse(
                src,
                kordoc_home=kordoc_home,
                pdf_mode=selected_pdf_mode.value,
                asset_dir=Path(temp_dir),
                doc_type=doc_type,
                **engine_options,
            )
            result = convert_loaded(parsed)
    else:
        parsed = detect_and_parse(
            src,
            kordoc_home=kordoc_home,
            pdf_mode=selected_pdf_mode.value,
            doc_type=doc_type,
            **engine_options,
        )
        result = convert_loaded(parsed)
    ext = src.suffix.upper().lstrip('.')
    print(f'[완료] {ext} → {out.name}')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Markdown / TXT / DOCX / HTML / CSV / XLSX / PDF → HWPX 변환 (HWP COM 방식)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    parser.add_argument('files', nargs='*', help='변환할 파일 경로')
    parser.add_argument('-o', '--output-dir', default=None, help='저장할 폴더 경로 (기본: 입력 파일과 같은 폴더)')
    parser.add_argument('--empty-output-folder', action='store_true', help='변환 전 앱 manifest가 관리하는 출력 폴더 파일만 비움')
    parser.add_argument('--insert-end-mark', action='store_true', help="문서 끝에 '끝' 표시를 자동 삽입 (공문 표기 정규화 포함)")
    parser.add_argument(
        '--official', action='store_true',
        help="공문 표기 정규화(날짜·금액)와 표기 점검만 적용 — '끝' 표시 없음 (--insert-end-mark는 이를 포함)",
    )
    parser.add_argument(
        '--doc-type', choices=['plan', 'sihaengmun'], default='plan',
        help='항목체계 최상위 레벨: plan=Ⅰ.(계획서·보고서, 기본) / sihaengmun=1.(대외 시행문, 로마숫자 미사용)',
    )
    parser.add_argument('--list-formats', action='store_true', help='지원 형식 목록 출력')
    parser.add_argument('--preflight', action='store_true', help='HWP COM 실행 가능 여부만 점검하고 종료')
    parser.add_argument('--startup-timeout', type=int, default=45, help='HWP COM 시작 제한 시간(초)')
    parser.add_argument('--diagnose-stages', action='store_true', help='실제 변환 hang 진단용 단계 로그 출력')
    parser.add_argument(
        '--pdf-mode', choices=['layout', 'editable'], default='layout',
        help='PDF 변환 모드: 페이지 이미지 보존 또는 편집 가능한 텍스트 (default: layout)',
    )
    parser.add_argument('--kordoc-home', default=None, help='스캔 PDF OCR용 kordoc-ai 경로 (또는 KORDOC_HOME 환경변수)')
    parser.add_argument('--input-engine', choices=['native', 'kordoc'], default='native', help='입력 읽기 엔진 (기본: 기존 native 경로)')
    parser.add_argument('--kordoc-package', default=None, help='선택 설치한 kordoc 패키지 경로 (--input-engine kordoc)')
    parser.add_argument('--_preflight-worker', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--_preflight-visible', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args._preflight_worker:
        try:
            print(_run_hwp_preflight_worker(visible=args._preflight_visible))
            return 0
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            return 2

    if args.list_formats:
        formats = SUPPORTED_EXTENSIONS
        if args.input_engine == 'kordoc':
            from document_ir import KORDOC_INPUT_EXTENSIONS
            formats = KORDOC_INPUT_EXTENSIONS
        print('지원 입력 형식: ' + ', '.join(sorted(formats)))
        return 0

    if args.preflight:
        try:
            print(run_hwp_preflight(visible=False, timeout=args.startup_timeout))
            return 0
        except Exception as exc:
            print(f'[FAIL] {exc}', file=sys.stderr)
            return 2

    if not args.files:
        parser.error('변환할 파일 경로가 필요함')
    if args.empty_output_folder and not args.output_dir:
        parser.error('--empty-output-folder는 -o/--output-dir와 함께 사용해야 함')

    hwp = None
    failures = []
    try:
        prepared_output_dir = prepare_output_dir(args.output_dir, args.empty_output_folder, protected_paths=args.files) if args.output_dir else None
        print('HWP 실행 중...')
        try:
            hwp = create_hwp_object(visible=True, warn=lambda message: print(f'  {message}', file=sys.stderr))
        except Exception as exc:
            print(f'[FAIL] {exc}', file=sys.stderr)
            return 2
        time.sleep(1.5)

        for src_arg in args.files:
            try:
                src_path = as_path(src_arg)
                hwpx_path = build_output_path(src_path, prepared_output_dir)
                print(f'변환 중: {src_path.name} → {hwpx_path.name}')
                diagnose_stage = None
                if args.diagnose_stages:
                    def diagnose_stage(stage):
                        print(f'[diagnose] {stage}', flush=True)

                result = convert_file(
                    hwp,
                    src_path,
                    hwpx_path,
                    insert_end_mark=args.insert_end_mark,
                    kordoc_home=args.kordoc_home,
                    diagnose_stage=diagnose_stage,
                    pdf_mode=args.pdf_mode,
                    doc_type=args.doc_type,
                    official=args.official,
                    input_engine=args.input_engine,
                    kordoc_package=args.kordoc_package,
                )
                for note in (result or {}).get('notes', []):
                    print(f'  {note}', file=sys.stderr)
                record_output_file(prepared_output_dir, hwpx_path)
            except Exception as exc:
                failures.append((src_arg, exc))
                print(f'[FAIL] {src_arg}: {exc}', file=sys.stderr)
    finally:
        if hwp is not None:
            hwp.Quit()

    if failures:
        print('\n실패 목록:', file=sys.stderr)
        for src_arg, exc in failures:
            print(f'- {src_arg}: {exc}', file=sys.stderr)
        return 1
    print('\n전체 변환 완료.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
