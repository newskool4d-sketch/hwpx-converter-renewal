from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
import shutil
import tempfile
import zipfile
import xml.etree.ElementTree as ET

from hwpx_layout import TABLE_TOTAL_WIDTH
from hwpx_layout import calc_row_heights
from hwpx_layout import calc_table_after_para_space
from hwpx_layout import calc_table_cell_margin
from hwpx_layout import calc_table_cell_para_space
from hwpx_layout import cell_wraps
from hwpx_layout import normalize_table_rows
from table_model import TableBlock
from table_model import TableLayout
from table_model import table_layout_from_block
from table_model import table_layout_for
from table_hwpx_styles import CELL_PARA_SHORT
from table_hwpx_styles import CELL_PARA_WRAP
from table_hwpx_styles import CellParaStyle
from table_hwpx_styles import HP_NS
from table_hwpx_styles import TABLE_FRAME_SPEC
from table_hwpx_styles import ensure_cell_border_fill
from table_hwpx_styles import ensure_cell_char_pr
from table_hwpx_styles import ensure_cell_para_pr
from table_hwpx_styles import positional_border_spec
from table_hwpx_styles import register_hwpx_namespaces
from table_hwpx_styles import serialize_hwpml_part


NS = {"hp": HP_NS}


def _rewrite_zip_entry(zip_path, entry_name: str, data: bytes) -> None:
    src = os.fspath(zip_path)
    fd, tmp_name = tempfile.mkstemp(suffix=".hwpx")
    os.close(fd)
    try:
        with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(tmp_name, "w") as zout:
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


def _int_attr(element: ET.Element, name: str, default: int = 0) -> int:
    try:
        return int(element.attrib.get(name, default) or default)
    except (TypeError, ValueError):
        return default


def _set_attrs(element: ET.Element, attrs: Mapping[str, int | str]) -> bool:
    changed = False
    for key, value in attrs.items():
        text = str(value)
        if element.attrib.get(key) != text:
            element.set(key, text)
            changed = True
    return changed


def _hp_tag(name: str) -> str:
    return f"{{{HP_NS}}}{name}"


def _ensure_child(parent: ET.Element, tag_name: str) -> ET.Element:
    child = parent.find(_hp_tag(tag_name))
    if child is None:
        child = ET.SubElement(parent, _hp_tag(tag_name))
    return child


def _section_text_width(root: ET.Element) -> int | None:
    page_pr = root.find(f".//{{{HP_NS}}}pagePr")
    if page_pr is None:
        return None
    page_width = _int_attr(page_pr, "width", 0)
    margin = page_pr.find(f"{{{HP_NS}}}margin")
    if page_width <= 0 or margin is None:
        return None
    width = page_width - _int_attr(margin, "left", 0) - _int_attr(margin, "right", 0) - _int_attr(margin, "gutter", 0)
    return width if width > 1000 else None


def _iter_parent_child_pairs(root: ET.Element):
    for parent in root.iter():
        for child in list(parent):
            yield parent, child


def _compact_paragraph_after_table(root: ET.Element, tbl: ET.Element, attrs: dict[str, int]) -> bool:
    for parent, child in _iter_parent_child_pairs(root):
        if child is not tbl:
            continue
        siblings = list(parent)
        idx = siblings.index(child)
        for next_sibling in siblings[idx + 1:]:
            if next_sibling.tag == _hp_tag("p"):
                para_pr = _ensure_child(next_sibling, "paraPr")
                return _set_attrs(para_pr, attrs)
        return False
    return False


def _compact_cell_paragraphs(tc: ET.Element, attrs: dict[str, int]) -> bool:
    changed = False
    for para in tc.findall(".//hp:p", NS):
        para_pr = _ensure_child(para, "paraPr")
        changed = _set_attrs(para_pr, attrs) or changed
    return changed


def _ensure_cell_margin(tc: ET.Element, layout: TableLayout) -> bool:
    cell_margin = _ensure_child(tc, "cellMargin")
    return _set_attrs(
        cell_margin,
        {
            "left": layout.style.margin_left,
            "right": layout.style.margin_right,
            "top": layout.style.margin_top,
            "bottom": layout.style.margin_bottom,
        },
    )


def _ensure_table_cell_margin(tbl: ET.Element, attrs: dict[str, int]) -> bool:
    cell_margin = _ensure_child(tbl, "cellMargin")
    return _set_attrs(cell_margin, attrs)


def _ensure_cell_span(tc: ET.Element) -> ET.Element:
    return _ensure_child(tc, "cellSpan")


def _span_by_addr(layout: TableLayout) -> dict[tuple[int, int], list[int]]:
    return {(span[0], span[1]): span for span in layout.merged_cells if len(span) == 4}


def _filter_spans_to_grid(
    spans: dict[tuple[int, int], list[int]], col_count: int, row_count: int
) -> tuple[dict[tuple[int, int], list[int]], list[list[int]]]:
    """격자 범위를 벗어나거나 크기가 비정상인 병합 span을 제거한다.

    구 모놀리스는 격자 불일치 병합을 skip했으나 모듈 경로는 미방어였다.
    범위를 넘는 span을 그대로 적용하면 colSpan/rowSpan이 격자를 초과해
    malformed HWPX가 되고 피병합 셀이 잘못 제거된다.
    """
    valid: dict[tuple[int, int], list[int]] = {}
    dropped: list[list[int]] = []
    for key, span in spans.items():
        row, col, row_span, col_span = span
        if (
            row < 0 or col < 0 or row_span < 1 or col_span < 1
            or row + row_span > row_count or col + col_span > col_count
        ):
            dropped.append(span)
            continue
        valid[key] = span
    return valid, dropped


def _filter_spans_covering_text(
    tbl: ET.Element, spans: dict[tuple[int, int], list[int]]
) -> tuple[dict[tuple[int, int], list[int]], list[list[int]]]:
    """피병합 자리에 글자가 있는 병합은 적용하지 않는다 — 좌표가 어긋난 병합이 본문을 지우지 못하게 함."""
    filled: set[tuple[int, int]] = set()
    for tc in tbl.findall(".//hp:tc", NS):
        cell_addr = tc.find("hp:cellAddr", NS)
        if cell_addr is None:
            continue
        if any((node.text or "").strip() for node in tc.iter(_hp_tag("t"))):
            filled.add((_int_attr(cell_addr, "rowAddr", -1), _int_attr(cell_addr, "colAddr", -1)))
    valid: dict[tuple[int, int], list[int]] = {}
    dropped: list[list[int]] = []
    for key, span in spans.items():
        if _covered_addrs({key: span}) & filled:
            dropped.append(span)
        else:
            valid[key] = span
    return valid, dropped


def _covered_addrs(spans: dict[tuple[int, int], list[int]]) -> set[tuple[int, int]]:
    covered: set[tuple[int, int]] = set()
    for (row, col), span in spans.items():
        for ri in range(row, row + span[2]):
            for ci in range(col, col + span[3]):
                if (ri, ci) != (row, col):
                    covered.add((ri, ci))
    return covered


def _remove_covered_cells(tbl: ET.Element, spans: dict[tuple[int, int], list[int]]) -> bool:
    """병합 범위에 흡수된 피병합 셀을 제거 (HWPX 정상 병합 요건)."""
    covered = _covered_addrs(spans)
    if not covered:
        return False
    removed = False
    for parent in list(tbl.iter()):
        for tc in list(parent.findall("hp:tc", NS)):
            cell_addr = tc.find("hp:cellAddr", NS)
            if cell_addr is None:
                continue
            key = (_int_attr(cell_addr, "rowAddr", -1), _int_attr(cell_addr, "colAddr", -1))
            if key in covered:
                parent.remove(tc)
                removed = True
    return removed


def _wrapping_columns(
    layout: TableLayout, widths: Sequence[int], spans: dict[tuple[int, int], list[int]]
) -> list[bool]:
    """열마다 본문 칸 중 하나라도 줄이 넘어가는가 — 넘어가는 열은 양쪽 정렬·글자 단위, 나머지는 가운데·어절 단위.

    머리글 행(0행)은 판정에서 뺀다(항상 가운데·어절 단위). 병합 칸은 병합 범위 폭으로 판정해 시작 열에 반영한다.
    """
    normalized, _ = normalize_table_rows(layout.header, layout.rows)
    wrapping = [False] * len(widths)
    for row_index, row in enumerate(normalized[1:], start=1):
        for col_index, text in enumerate(row[: len(widths)]):
            span = spans.get((row_index, col_index))
            col_span = span[3] if span is not None else 1
            if cell_wraps(text, sum(widths[col_index : col_index + col_span])):
                wrapping[col_index] = True
    return wrapping


def _restyle_cell_text(
    tc: ET.Element,
    header_root: ET.Element,
    para_style: CellParaStyle,
    para_cache: dict[tuple[str, CellParaStyle], str],
    char_cache: dict[str, str],
) -> tuple[bool, bool]:
    """셀 문단·글자를 셀 전용 속성으로 재지정한다. 반환: (section 변경, header 변경).

    COM이 셀 안에서 준 정렬은 문단 속성에 남지 않고(셀 문단이 본문과 같은 속성을 씀), 줄간격도 본문과 같아
    후처리에서 셀 전용 속성으로 바꾼다.
    """
    section_changed = False
    header_changed = False
    for para in tc.findall(".//hp:p", NS):
        para_ref = para.attrib.get("paraPrIDRef")
        para_result = ensure_cell_para_pr(header_root, para_ref, para_style, para_cache) if para_ref is not None else None
        if para_result is not None:
            header_changed = header_changed or para_result.changed
            if para_ref != para_result.ref_id:
                para.set("paraPrIDRef", para_result.ref_id)
                section_changed = True
        for run in para.findall("hp:run", NS):
            char_ref = run.attrib.get("charPrIDRef")
            char_result = ensure_cell_char_pr(header_root, char_ref, char_cache) if char_ref is not None else None
            if char_result is not None:
                header_changed = header_changed or char_result.changed
                if char_ref != char_result.ref_id:
                    run.set("charPrIDRef", char_result.ref_id)
                    section_changed = True
    return section_changed, header_changed


def _layout_for(layout: TableLayout | TableBlock, total_width: int) -> TableLayout:
    if isinstance(layout, TableLayout):
        return table_layout_for(
            layout.header,
            layout.rows,
            layout.table_role,
            layout.column_widths,
            layout.table_source,
            layout.worksheet_title,
            layout.merged_cells,
            total_width=total_width,
        )
    return table_layout_from_block(layout, total_width=total_width)


def _read_header_root(hwpx_path, header_name: str) -> ET.Element | None:
    try:
        with zipfile.ZipFile(hwpx_path, "r") as zf:
            return ET.fromstring(zf.read(header_name))
    except KeyError:
        return None


def apply_table_layout_profiles(hwpx_path, table_layouts: Sequence[TableLayout | TableBlock]) -> list[str]:
    return apply_table_width_profiles(hwpx_path, table_layouts)


def apply_table_width_profiles(hwpx_path, table_layouts: Sequence[TableLayout | TableBlock]) -> list[str]:
    """표 폭·테두리·병합 후처리. 반환: 사용자에게 전달할 경고 note 목록(없으면 빈 목록)."""
    notes: list[str] = []
    if not table_layouts or not os.path.exists(hwpx_path):
        return notes
    section_name = "Contents/section0.xml"
    header_name = "Contents/header.xml"
    try:
        with zipfile.ZipFile(hwpx_path, "r") as zf:
            section_xml = zf.read(section_name)
    except (KeyError, OSError, zipfile.BadZipFile) as exc:
        notes.append(f"[경고] 표 후처리 준비 실패: {exc}")
        return notes
    try:
        register_hwpx_namespaces()
        root = ET.fromstring(section_xml)
        header_root = _read_header_root(hwpx_path, header_name)
        changed = False
        header_changed = False
        # 셀 전용 문단·글자 속성은 문서 안 모든 표가 원본 속성별로 하나씩 같이 쓴다.
        para_cache: dict[tuple[str, CellParaStyle], str] = {}
        char_cache: dict[str, str] = {}
        text_width = _section_text_width(root)
        for table_index, tbl in enumerate(root.findall(".//hp:tbl", NS)):
            if table_index >= len(table_layouts):
                break
            col_count = _int_attr(tbl, "colCnt", 0)
            if col_count <= 0:
                continue
            # 자동 생성 표는 글자처럼 취급하지 않아 긴 표의 쪽 나눔을 허용한다.
            position = tbl.find("hp:pos", NS)
            if position is not None:
                changed = _set_attrs(position, {"treatAsChar": "0"}) or changed
            sz = tbl.find("hp:sz", NS)
            total_width = text_width or (int(sz.attrib.get("width", TABLE_TOTAL_WIDTH) or TABLE_TOTAL_WIDTH) if sz is not None else TABLE_TOTAL_WIDTH)
            layout = _layout_for(table_layouts[table_index], total_width)
            widths = layout.column_widths
            if len(widths) != col_count:
                widths = table_layout_for(layout.header, layout.rows, total_width=total_width).column_widths
            row_heights = calc_row_heights(layout.header, layout.rows, widths)
            if sz is not None:
                changed = _set_attrs(sz, {"width": sum(widths), "height": sum(row_heights)}) or changed
            body_ref = ensure_cell_border_fill(header_root, TABLE_FRAME_SPEC) if header_root is not None else None
            header_changed = header_changed or bool(body_ref and body_ref.changed)
            if body_ref is not None:
                tbl.set("borderFillIDRef", body_ref.border_id)
                changed = True
            row_count = _int_attr(tbl, "rowCnt", 0) or len(row_heights)
            spans = _span_by_addr(layout)
            spans, dropped_spans = _filter_spans_to_grid(spans, len(widths), len(row_heights))
            if dropped_spans:
                notes.append(f"[경고] 격자 범위를 벗어난 병합 {len(dropped_spans)}건 무시")
            spans, text_spans = _filter_spans_covering_text(tbl, spans)
            if text_spans:
                notes.append(
                    f"[확인 필요] 표 {table_index + 1}: 병합 대상 칸에 내용이 있어 병합 {len(text_spans)}건을 적용하지 않았습니다. 원본 표와 대조하세요."
                )
            wrapping = _wrapping_columns(layout, widths, spans)
            cell_para_space = calc_table_cell_para_space(layout.header, layout.rows, widths)
            after_para_space = calc_table_after_para_space(layout.header, layout.rows, widths)
            changed = _ensure_table_cell_margin(tbl, calc_table_cell_margin(layout.header, layout.rows, widths)) or changed
            for tc in tbl.findall(".//hp:tc", NS):
                cell_addr = tc.find("hp:cellAddr", NS)
                if cell_addr is None:
                    continue
                cell_sz = tc.find("hp:cellSz", NS)
                if cell_sz is None:
                    cell_sz = ET.SubElement(tc, _hp_tag("cellSz"))
                row = _int_attr(cell_addr, "rowAddr", 0)
                col = _int_attr(cell_addr, "colAddr", 0)
                row_span = 1
                col_span = 1
                span = spans.get((row, col))
                if span is not None:
                    row_span = span[2]
                    col_span = span[3]
                    cell_span = _ensure_cell_span(tc)
                    changed = _set_attrs(cell_span, {"rowSpan": row_span, "colSpan": col_span}) or changed
                if 0 <= col < len(widths):
                    changed = _set_attrs(cell_sz, {"width": sum(widths[col : min(len(widths), col + col_span)])}) or changed
                if 0 <= row < len(row_heights):
                    changed = _set_attrs(cell_sz, {"height": sum(row_heights[row : min(len(row_heights), row + row_span)])}) or changed
                if row == 0:
                    tc.set("header", "1")
                if header_root is not None:
                    spec = positional_border_spec(
                        row,
                        col,
                        row_span,
                        col_span,
                        row_count,
                        len(widths),
                        header_fill_color=layout.style.header_fill_color,
                    )
                    cell_ref = ensure_cell_border_fill(header_root, spec)
                    header_changed = header_changed or cell_ref.changed
                    if tc.attrib.get("borderFillIDRef") != cell_ref.border_id:
                        tc.set("borderFillIDRef", cell_ref.border_id)
                        changed = True
                    para_style = CELL_PARA_WRAP if row > 0 and 0 <= col < len(wrapping) and wrapping[col] else CELL_PARA_SHORT
                    cell_changed, cell_header_changed = _restyle_cell_text(tc, header_root, para_style, para_cache, char_cache)
                    changed = cell_changed or changed
                    header_changed = header_changed or cell_header_changed
                tc.set("hasMargin", "1")
                changed = _ensure_cell_margin(tc, layout) or changed
                changed = _compact_cell_paragraphs(tc, cell_para_space) or changed
            changed = _remove_covered_cells(tbl, spans) or changed
            changed = _compact_paragraph_after_table(root, tbl, after_para_space) or changed
        if header_root is not None and header_changed:
            _rewrite_zip_entry(hwpx_path, header_name, serialize_hwpml_part(header_root))
        if changed:
            _rewrite_zip_entry(hwpx_path, section_name, serialize_hwpml_part(root))
    except (ET.ParseError, OSError, ValueError, zipfile.BadZipFile) as exc:
        notes.append(f"[경고] 표 후처리 실패: {exc}")
    return notes
