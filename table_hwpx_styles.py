from __future__ import annotations

from dataclasses import dataclass
from typing import Final
import copy
import re
import xml.etree.ElementTree as ET

from hwpx_layout import TABLE_CELL_LINE_SPACING


HH_NS: Final = "http://www.hancom.co.kr/hwpml/2011/head"
HC_NS: Final = "http://www.hancom.co.kr/hwpml/2011/core"
HP_NS: Final = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HS_NS: Final = "http://www.hancom.co.kr/hwpml/2011/section"
XML_NS: Final = {"hh": HH_NS, "hc": HC_NS}

# 정품 한컴이 header.xml·section0.xml 루트에 항상 선언하는 15종.
# python-hwpx 6.0.2 의 HWPML_COMPAT_ROOT_NAMESPACES 와 동일하며,
# 하나라도 빠지면 편집기 안전성 게이트가 호환성 error 로 검출한다.
HWPML_ROOT_NAMESPACES: Final[dict[str, str]] = {
    "ha": "http://www.hancom.co.kr/hwpml/2011/app",
    "hp": HP_NS,
    "hp10": "http://www.hancom.co.kr/hwpml/2016/paragraph",
    "hs": HS_NS,
    "hc": HC_NS,
    "hh": HH_NS,
    "hhs": "http://www.hancom.co.kr/hwpml/2011/history",
    "hm": "http://www.hancom.co.kr/hwpml/2011/master-page",
    "hpf": "http://www.hancom.co.kr/schema/2011/hpf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "opf": "http://www.idpf.org/2007/opf/",
    "ooxmlchart": "http://www.hancom.co.kr/hwpml/2016/ooxmlchart",
    "hwpunitchar": "http://www.hancom.co.kr/hwpml/2016/HwpUnitChar",
    "epub": "http://www.idpf.org/2007/ops",
    "config": "urn:oasis:names:tc:opendocument:xmlns:config:1.0",
}
_XML_DECLARATION: Final = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
_ROOT_TAG_NAME_RE: Final = re.compile(r"<[^\s/>]+")
DIAGONAL_BORDER_WIDTH: Final = "0.1 mm"
DIAGONAL_BORDER_COLOR: Final = "#000000"
BORDER_NAMES: Final = ("leftBorder", "rightBorder", "topBorder", "bottomBorder")
CHAR_LANGS: Final = ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user")

# 본청 실물형 표(2026-11-30, ICE Plan Studio f2cae44 공문 조판 결정 이식): 윗선·마지막 행 아래 0.4mm,
# 머리글 아래 이중선 0.5mm, 바깥 좌우선 없음, 안쪽 0.1mm — 선은 모두 회색(#808080, 정본 코드의 단일 선 색).
# 정본 §8-6(외곽 사방 0.4mm·내부 0.12mm·검정)과 다르다. 선 굵기는 한글 고정 목록 값만 쓴다.
# 면 = (종류, 굵기, 색)
BorderSide = tuple[str, str, str]
TABLE_LINE_COLOR: Final = "#808080"
INNER_SIDE: Final[BorderSide] = ("SOLID", "0.1 mm", TABLE_LINE_COLOR)
OUTER_SIDE: Final[BorderSide] = ("SOLID", "0.4 mm", TABLE_LINE_COLOR)
HEADER_SEP_SIDE: Final[BorderSide] = ("DOUBLE_SLIM", "0.5 mm", TABLE_LINE_COLOR)
NONE_SIDE: Final[BorderSide] = ("NONE", "0.1 mm", TABLE_LINE_COLOR)

# 표 셀 문단(본청 실물형): 짧은 칸·머리글은 가운데·어절 단위, 줄이 넘어가는 칸은 양쪽 정렬·글자 단위,
# 셀 줄간격 150%, 문단 위아래 간격 0. 줄 나눔 속성 이름은 동작과 반대다 —
# breakNonLatinWord="KEEP_WORD"가 한글 '글자 단위', "BREAK_WORD"가 '어절 단위'(한글 실측, ICE Plan Studio 검토 §7-2).
# '글자 단위로 고친다'며 BREAK_WORD로 바꾸면 반대로 어절 단위가 된다.
CellParaStyle = tuple[str, str]  # (가로 정렬, breakNonLatinWord)
CELL_PARA_SHORT: Final[CellParaStyle] = ("CENTER", "BREAK_WORD")
CELL_PARA_WRAP: Final[CellParaStyle] = ("JUSTIFY", "KEEP_WORD")
CELL_CHAR_SPACING: Final = -3  # 셀 글자 자간 % (머리글·본문 공통)


@dataclass(frozen=True, slots=True)
class BorderFillResult:
    border_id: str
    changed: bool


@dataclass(frozen=True, slots=True)
class StyleRefResult:
    ref_id: str
    changed: bool


@dataclass(frozen=True, slots=True)
class CellBorderSpec:
    left: BorderSide = INNER_SIDE
    right: BorderSide = INNER_SIDE
    top: BorderSide = INNER_SIDE
    bottom: BorderSide = INNER_SIDE
    fill_color: str | None = None


# 표 자체 테두리(hp:tbl borderFillIDRef)는 선 없이 둔다 — 셀마다 위치별 테두리를 쓰므로 표 테두리에 선이 있으면
# 바깥 좌우선이 되살아날 수 있다(정본 코드와 같은 처리).
TABLE_FRAME_SPEC: Final = CellBorderSpec(left=NONE_SIDE, right=NONE_SIDE, top=NONE_SIDE, bottom=NONE_SIDE)


def register_hwpx_namespaces() -> None:
    ET.register_namespace("hp", HP_NS)
    ET.register_namespace("hh", HH_NS)
    ET.register_namespace("hc", HC_NS)
    ET.register_namespace("hs", HS_NS)


def serialize_hwpml_part(root: ET.Element) -> bytes:
    """header.xml·section0.xml 을 정품 한컴과 동일한 선언부로 직렬화한다.

    ET 는 실제 사용된 프리픽스만 방출하고 XML 선언에 standalone 을 넣지 않으므로,
    후처리로 파트를 다시 쓰면 COM 이 저장한 정품 선언부가 소실된다.
    이미 선언된 프리픽스는 건드리지 않는다 — 중복 선언은 XML 파싱 자체를 깨뜨린다.
    미등록 네임스페이스에 ET 가 붙이는 ns0: 자동 프리픽스도 함께 차단한다.
    """
    for prefix, uri in HWPML_ROOT_NAMESPACES.items():
        ET.register_namespace(prefix, uri)
    body = ET.tostring(root, encoding="unicode")
    open_tag = body[: body.index(">")]
    insert_at = _ROOT_TAG_NAME_RE.match(body).end()
    missing = "".join(
        f' xmlns:{prefix}="{uri}"'
        for prefix, uri in HWPML_ROOT_NAMESPACES.items()
        if f'xmlns:{prefix}="' not in open_tag
    )
    return (_XML_DECLARATION + body[:insert_at] + missing + body[insert_at:]).encode("utf-8")


def _rgb_color(value: int) -> str:
    return f"#{value & 0xFFFFFF:06X}"


def positional_border_spec(
    row: int,
    col: int,
    row_span: int,
    col_span: int,
    row_count: int,
    col_count: int,
    header_fill_color: int | None = None,
) -> CellBorderSpec:
    """셀 위치(병합 span 범위 기준)에 따른 본청 실물형 테두리 스펙.

    윗선·아랫선 접촉이 헤더 경계 이중선보다 우선한다 — 1행 표의 하단은 0.4mm 선.
    이중선은 헤더 하단과 본문 1행 상단 양쪽에 선언해 렌더링을 일관시킨다.
    바깥 좌우선은 없다 — 1열 표는 세로선이 하나도 없다.
    """
    touches_top = row == 0
    touches_bottom = row + row_span >= row_count
    top = OUTER_SIDE if touches_top else (HEADER_SEP_SIDE if row == 1 else INNER_SIDE)
    bottom = OUTER_SIDE if touches_bottom else (HEADER_SEP_SIDE if row + row_span == 1 else INNER_SIDE)
    return CellBorderSpec(
        left=NONE_SIDE if col == 0 else INNER_SIDE,
        right=NONE_SIDE if col + col_span >= col_count else INNER_SIDE,
        top=top,
        bottom=bottom,
        fill_color=_rgb_color(header_fill_color) if row == 0 and header_fill_color is not None else None,
    )


def _spec_sides(spec: CellBorderSpec) -> dict[str, BorderSide]:
    return {
        "leftBorder": spec.left,
        "rightBorder": spec.right,
        "topBorder": spec.top,
        "bottomBorder": spec.bottom,
    }


def _border_fill_count(border_fills: ET.Element) -> int:
    return len(border_fills.findall("hh:borderFill", XML_NS))


def _next_border_fill_id(border_fills: ET.Element) -> str:
    ids: list[int] = []
    for border_fill in border_fills.findall("hh:borderFill", XML_NS):
        raw_id = border_fill.attrib.get("id")
        if raw_id is None:
            continue
        try:
            ids.append(int(raw_id))
        except ValueError:
            continue
    return str(max(ids, default=0) + 1)


def _set_border_fill_count(border_fills: ET.Element) -> None:
    border_fills.set("itemCnt", str(_border_fill_count(border_fills)))


def _border_fill_matches(border_fill: ET.Element, spec: CellBorderSpec) -> bool:
    for border_name, (line_type, line_width, line_color) in _spec_sides(spec).items():
        border = border_fill.find(f"hh:{border_name}", XML_NS)
        if border is None:
            return False
        if border.attrib.get("type") != line_type:
            return False
        if border.attrib.get("width") != line_width:
            return False
        if border.attrib.get("color") != line_color:
            return False
    win_brush = border_fill.find("hc:fillBrush/hc:winBrush", XML_NS)
    if spec.fill_color is None:
        return win_brush is None
    return win_brush is not None and win_brush.attrib.get("faceColor") == spec.fill_color


def _make_border_fill(spec: CellBorderSpec) -> ET.Element:
    border_fill = ET.Element(
        f"{{{HH_NS}}}borderFill",
        {"threeD": "0", "shadow": "0", "centerLine": "NONE", "breakCellSeparateLine": "0"},
    )
    ET.SubElement(border_fill, f"{{{HH_NS}}}slash", {"type": "NONE", "Crooked": "0", "isCounter": "0"})
    ET.SubElement(border_fill, f"{{{HH_NS}}}backSlash", {"type": "NONE", "Crooked": "0", "isCounter": "0"})
    for border_name, (line_type, line_width, line_color) in _spec_sides(spec).items():
        ET.SubElement(
            border_fill,
            f"{{{HH_NS}}}{border_name}",
            {"type": line_type, "width": line_width, "color": line_color},
        )
    ET.SubElement(
        border_fill,
        f"{{{HH_NS}}}diagonal",
        {"type": "SOLID", "width": DIAGONAL_BORDER_WIDTH, "color": DIAGONAL_BORDER_COLOR},
    )
    if spec.fill_color is not None:
        fill_brush = ET.SubElement(border_fill, f"{{{HC_NS}}}fillBrush")
        ET.SubElement(fill_brush, f"{{{HC_NS}}}winBrush", {"faceColor": spec.fill_color, "hatchColor": "#999999", "alpha": "0"})
    return border_fill


def _ensure_border_fill(border_fills: ET.Element, spec: CellBorderSpec) -> BorderFillResult:
    for border_fill in border_fills.findall("hh:borderFill", XML_NS):
        border_id = border_fill.attrib.get("id")
        if border_id is not None and _border_fill_matches(border_fill, spec):
            return BorderFillResult(border_id=border_id, changed=False)
    border_id = _next_border_fill_id(border_fills)
    border_fill = _make_border_fill(spec)
    border_fill.set("id", border_id)
    border_fills.append(border_fill)
    _set_border_fill_count(border_fills)
    return BorderFillResult(border_id=border_id, changed=True)


def ensure_cell_border_fill(header_root: ET.Element, spec: CellBorderSpec) -> BorderFillResult:
    border_fills = header_root.find(".//hh:borderFills", XML_NS)
    if border_fills is None:
        raise ValueError("header.xml borderFills not found")
    return _ensure_border_fill(border_fills, spec)


def _clone_header_item(header_root: ET.Element, container_tag: str, item_tag: str, source_id: str) -> ET.Element | None:
    """header 속성 목록의 원본을 복제해 맨 뒤 번호로 덧붙인다(원본이 없으면 None).

    한글은 IDRef를 목록 위치로 찾으므로 새 번호는 '최대 번호 + 1'로 빈 번호 없이 잇고 itemCnt를 맞춘다.
    """
    container = header_root.find(f".//hh:{container_tag}", XML_NS)
    if container is None:
        return None
    items = container.findall(f"hh:{item_tag}", XML_NS)
    source = next((item for item in items if item.attrib.get("id") == source_id), None)
    if source is None:
        return None
    clone = copy.deepcopy(source)
    clone.set("id", str(max((int(item.attrib["id"]) for item in items if item.attrib.get("id", "").isdigit()), default=-1) + 1))
    container.append(clone)
    container.set("itemCnt", str(len(items) + 1))
    return clone


def ensure_cell_para_pr(
    header_root: ET.Element,
    source_id: str,
    style: CellParaStyle,
    cache: dict[tuple[str, CellParaStyle], str],
) -> StyleRefResult | None:
    """표 셀 전용 문단 속성 — 원본(COM이 본문과 함께 쓰는 속성)을 복제해 정렬·줄 나눔·줄간격만 바꾼다.

    줄간격·위아래 간격은 직접 자식과 hp:switch 안 case·default에 모두 있어 전부 바꾼다(한글은 case를 읽는다).
    """
    key = (source_id, style)
    if key in cache:
        return StyleRefResult(ref_id=cache[key], changed=False)
    clone = _clone_header_item(header_root, "paraProperties", "paraPr", source_id)
    if clone is None:
        return None
    horizontal, break_non_latin = style
    align = clone.find("hh:align", XML_NS)
    if align is None:
        align = ET.Element(f"{{{HH_NS}}}align", {"vertical": "BASELINE"})
        clone.insert(0, align)
    align.set("horizontal", horizontal)
    setting = clone.find("hh:breakSetting", XML_NS)
    if setting is not None:
        setting.set("breakNonLatinWord", break_non_latin)
    for line_spacing in clone.iter(f"{{{HH_NS}}}lineSpacing"):
        line_spacing.set("type", "PERCENT")
        line_spacing.set("value", str(TABLE_CELL_LINE_SPACING))
    for margin in clone.iter(f"{{{HH_NS}}}margin"):
        for name in ("prev", "next"):
            spacing = margin.find(f"hc:{name}", XML_NS)
            if spacing is not None:
                spacing.set("value", "0")
    cache[key] = clone.attrib["id"]
    return StyleRefResult(ref_id=clone.attrib["id"], changed=True)


def ensure_cell_char_pr(header_root: ET.Element, source_id: str, cache: dict[str, str]) -> StyleRefResult | None:
    """표 셀 전용 글자 속성 — 원본을 복제해 자간만 −3%로 둔다(원본은 표 앵커 문단 등과 함께 쓰일 수 있다)."""
    if source_id in cache:
        return StyleRefResult(ref_id=cache[source_id], changed=False)
    clone = _clone_header_item(header_root, "charProperties", "charPr", source_id)
    if clone is None:
        return None
    spacing = clone.find("hh:spacing", XML_NS)
    if spacing is None:
        anchor = clone.find("hh:ratio", XML_NS)
        if anchor is None:
            anchor = clone.find("hh:fontRef", XML_NS)
        spacing = ET.Element(f"{{{HH_NS}}}spacing")
        clone.insert(list(clone).index(anchor) + 1 if anchor is not None else 0, spacing)
    for lang in CHAR_LANGS:
        spacing.set(lang, str(CELL_CHAR_SPACING))
    cache[source_id] = clone.attrib["id"]
    return StyleRefResult(ref_id=clone.attrib["id"], changed=True)
