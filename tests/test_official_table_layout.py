"""본청 실물형 표 서식 계약(2026-11-30 ICE Plan Studio 공문 조판 결정 이식, COM 불필요).

- 행 높이: 한 줄 1,900(글자 1,200 + 안여백 282 + 여유 418), 줄마다 줄 거리 1,800.
- 열 정렬: 본문 칸 중 하나라도 줄이 넘어가는 열은 양쪽 정렬·글자 단위(KEEP_WORD), 나머지·머리글은 가운데·어절 단위(BREAK_WORD).
- 셀 줄간격 150%·문단 위아래 간격 0, 셀 글자 자간 −3% — 셀 전용 속성을 복제해 본문 속성은 그대로 둔다.
- 줄간격 160% 후처리는 셀 전용 속성을 건너뛴다(후처리 사슬 전체로 확인).
"""

import tempfile
import unittest
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

import anyway_to_hwpx_com as converter

HH = "http://www.hancom.co.kr/hwpml/2011/head"
HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HC = "http://www.hancom.co.kr/hwpml/2011/core"
NS = {"hh": HH, "hp": HP, "hc": HC}
LONG_TEXT = "참여 학생의 이동 동선과 활동 장소를 확인하고 담당자별 안내 사항과 비상 연락 체계를 사전에 점검한다."


def para_pr_xml(pid, next_case, next_default, horizontal="JUSTIFY"):
    def block(tag, next_value):
        required = ' hp:required-namespace="http://www.hancom.co.kr/hwpml/2016/HwpUnitChar"' if tag == "case" else ""
        return (
            f"<hp:{tag}{required}>"
            '<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/>'
            '<hc:right value="0" unit="HWPUNIT"/><hc:prev value="0" unit="HWPUNIT"/>'
            f'<hc:next value="{next_value}" unit="HWPUNIT"/></hh:margin>'
            f'<hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/></hp:{tag}>'
        )

    return (
        f'<hh:paraPr id="{pid}" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" checked="0">'
        f'<hh:align horizontal="{horizontal}" vertical="BASELINE"/><hh:heading type="NONE" idRef="0" level="0"/>'
        '<hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="KEEP_WORD" widowOrphan="0" '
        'keepWithNext="0" keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/>'
        '<hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
        f'<hp:switch>{block("case", next_case)}{block("default", next_default)}</hp:switch>'
        '<hh:border borderFillIDRef="1" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="0" connect="0" ignoreMargin="0"/>'
        "</hh:paraPr>"
    )


def char_pr_xml(cid, height, bold=False):
    langs = ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user")
    attrs = lambda value: " ".join(f'{lang}="{value}"' for lang in langs)  # noqa: E731
    return (
        f'<hh:charPr id="{cid}" height="{height}" textColor="#000000" shadeColor="none" useFontSpace="0" '
        'useKerning="0" symMark="NONE" borderFillIDRef="1">'
        f"<hh:fontRef {attrs(0)}/><hh:ratio {attrs(100)}/><hh:spacing {attrs(0)}/>"
        f"{'<hh:bold/>' if bold else ''}</hh:charPr>"
    )


def header_xml():
    return (
        f'<hh:head xmlns:hh="{HH}" xmlns:hc="{HC}" xmlns:hp="{HP}"><hh:refList>'
        '<hh:borderFills itemCnt="1"><hh:borderFill id="1" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0"/></hh:borderFills>'
        f'<hh:charProperties itemCnt="3">{char_pr_xml(0, 1300)}{char_pr_xml(1, 1200)}{char_pr_xml(2, 1200, bold=True)}</hh:charProperties>'
        # 0 = 한글 기본 문단, 1 = COM이 본문과 셀에 함께 쓰는 문단(셀 정렬이 남지 않은 상태)
        f'<hh:paraProperties itemCnt="2">{para_pr_xml(0, 0, 0)}{para_pr_xml(1, 100, 200)}</hh:paraProperties>'
        "</hh:refList></hh:head>"
    )


def cell_xml(row, col, text, char_id):
    return (
        f'<hp:tc header="{1 if row == 0 else 0}" hasMargin="1" borderFillIDRef="1"><hp:subList>'
        f'<hp:p paraPrIDRef="1"><hp:run charPrIDRef="{char_id}"><hp:t>{text}</hp:t></hp:run></hp:p></hp:subList>'
        f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
        '<hp:cellSz width="1" height="900"/><hp:cellMargin left="510" right="510" top="200" bottom="200"/></hp:tc>'
    )


ROWS = [["구분", "내용"], ["준비", "자료 확인"], ["현장 운영", LONG_TEXT]]


def section_xml():
    trs = "".join(
        "<hp:tr>" + "".join(cell_xml(r, c, text, 2 if r == 0 else 1) for c, text in enumerate(row)) + "</hp:tr>"
        for r, row in enumerate(ROWS)
    )
    return (
        f'<hp:sec xmlns:hp="{HP}">'
        '<hp:p id="1" paraPrIDRef="1"><hp:run charPrIDRef="0"><hp:t>표 앞 본문</hp:t></hp:run></hp:p>'
        '<hp:p id="2" paraPrIDRef="1"><hp:run charPrIDRef="1">'
        '<hp:tbl rowCnt="3" colCnt="2" borderFillIDRef="1"><hp:sz width="45354" height="2700"/>'
        '<hp:pos treatAsChar="0"/><hp:inMargin left="510" right="510" top="141" bottom="141"/>'
        f"{trs}</hp:tbl></hp:run></hp:p>"
        '<hp:p id="3" paraPrIDRef="1"><hp:run charPrIDRef="0"><hp:t>표 뒤 본문</hp:t></hp:run></hp:p>'
        "</hp:sec>"
    )


def run_editable_postprocess_chain(path):
    """convert_file의 편집 가능 경로와 같은 순서로 후처리를 돌린다(쪽 여백은 이 검사와 무관해 뺌)."""
    converter.apply_table_layout_profiles(path, [{"header": ROWS[0], "rows": ROWS[1:]}])
    converter.apply_list_hanging_indents(path)
    converter.fix_body_text_prid(path)
    converter.apply_official_line_spacing(path)
    converter.apply_official_paragraph_spacing(path)


def line_spacings(para_pr):
    return [element.get("value") for element in para_pr.iter(f"{{{HH}}}lineSpacing")]


def prev_next(para_pr):
    return [
        (margin.find("hc:prev", NS).get("value"), margin.find("hc:next", NS).get("value"))
        for margin in para_pr.iter(f"{{{HH}}}margin")
    ]


class RowHeightTests(unittest.TestCase):
    def test_one_line_row_is_1900_and_each_extra_line_adds_1800(self):
        widths = [11000, 34000]  # 첫 열 글자 폭 9,980(= 11,000 − 좌우 안여백 1,020)

        heights = converter.calc_row_heights(["구분", "내용"], [["가" * 9, "짧음"], ["가\n나", "짧음"]], widths)

        # 머리글 1줄 / 넓은 글자 9개 = 10,530 > 9,980 → 2줄 / 강제 줄바꿈 2줄
        self.assertEqual(heights, [1900, 3700, 3700])

    def test_column_narrower_than_margins_counts_one_wide_char_per_line(self):
        # 원본 열 너비가 좌우 안여백(1,020)보다 좁아도 줄 수는 글자 수를 넘지 않는다
        self.assertEqual(converter.calc_row_heights([], [["1", "가나다"]], [600, 600]), [1900 + 2 * 1800])

    def test_wrap_judgement_uses_cell_text_room(self):
        from hwpx_layout import cell_wraps

        self.assertTrue(cell_wraps("가" * 9, 11000))
        self.assertFalse(cell_wraps("가" * 8, 11000))
        self.assertFalse(cell_wraps("가\n나", 11000))  # 강제 줄바꿈은 넘김이 아니다


class CellTextStyleChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chain.hwpx"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("Contents/header.xml", header_xml().encode("utf-8"))
                zf.writestr("Contents/section0.xml", section_xml().encode("utf-8"))
            run_editable_postprocess_chain(path)
            with zipfile.ZipFile(path) as zf:
                cls.header = ET.fromstring(zf.read("Contents/header.xml"))
                cls.section = ET.fromstring(zf.read("Contents/section0.xml"))

    def para_pr(self, pid):
        found = self.header.find(f'.//hh:paraPr[@id="{pid}"]', NS)
        self.assertIsNotNone(found, f"paraPr {pid}")
        return found

    def char_pr(self, cid):
        found = self.header.find(f'.//hh:charPr[@id="{cid}"]', NS)
        self.assertIsNotNone(found, f"charPr {cid}")
        return found

    def cell_paragraph(self, row, col):
        for tc in self.section.iter(f"{{{HP}}}tc"):
            addr = tc.find("hp:cellAddr", NS)
            if addr.get("rowAddr") == str(row) and addr.get("colAddr") == str(col):
                return tc.find(".//hp:p", NS)
        self.fail(f"cell {row},{col}")

    def style_of(self, row, col):
        para_pr = self.para_pr(self.cell_paragraph(row, col).get("paraPrIDRef"))
        return (
            para_pr.find("hh:align", NS).get("horizontal"),
            para_pr.find("hh:breakSetting", NS).get("breakNonLatinWord"),
        )

    def test_header_and_short_column_are_center_word_wrap_long_column_is_justify_char_wrap(self):
        self.assertEqual(self.style_of(0, 0), ("CENTER", "BREAK_WORD"))
        self.assertEqual(self.style_of(0, 1), ("CENTER", "BREAK_WORD"))
        self.assertEqual(self.style_of(1, 0), ("CENTER", "BREAK_WORD"))
        self.assertEqual(self.style_of(2, 0), ("CENTER", "BREAK_WORD"))
        # 2행의 긴 글 때문에 열 전체(짧은 1행 포함)가 양쪽 정렬·글자 단위
        self.assertEqual(self.style_of(1, 1), ("JUSTIFY", "KEEP_WORD"))
        self.assertEqual(self.style_of(2, 1), ("JUSTIFY", "KEEP_WORD"))

    def test_cell_paragraphs_keep_150_percent_and_zero_spacing_after_line_spacing_pass(self):
        for row, col in ((0, 0), (2, 1)):
            para_pr = self.para_pr(self.cell_paragraph(row, col).get("paraPrIDRef"))
            # case·default 안의 값까지 모두 150% — 160% 후처리가 직접 자식을 덧붙이지도 않는다
            self.assertEqual(set(line_spacings(para_pr)), {"150"})
            self.assertEqual(set(prev_next(para_pr)), {("0", "0")})

    def test_body_paragraphs_keep_shared_property_at_160_percent(self):
        for pid in ("1", "3"):
            body = self.section.find(f'hp:p[@id="{pid}"]', NS)
            self.assertEqual(body.get("paraPrIDRef"), "1")
        shared = self.para_pr("1")
        self.assertEqual(set(line_spacings(shared)), {"160"})
        self.assertEqual(shared.find("hh:align", NS).get("horizontal"), "JUSTIFY")
        self.assertEqual(shared.find("hh:breakSetting", NS).get("breakNonLatinWord"), "KEEP_WORD")

    def test_cell_runs_use_minus_3_percent_clones_and_anchor_run_is_untouched(self):
        header_run = self.cell_paragraph(0, 0).find("hp:run", NS)
        body_run = self.cell_paragraph(2, 1).find("hp:run", NS)
        header_char = self.char_pr(header_run.get("charPrIDRef"))
        body_char = self.char_pr(body_run.get("charPrIDRef"))
        self.assertEqual(set(header_char.find("hh:spacing", NS).attrib.values()), {"-3"})
        self.assertEqual(set(body_char.find("hh:spacing", NS).attrib.values()), {"-3"})
        self.assertIsNotNone(header_char.find("hh:bold", NS))
        self.assertIsNone(body_char.find("hh:bold", NS))
        self.assertEqual((header_char.get("height"), body_char.get("height")), ("1200", "1200"))
        anchor_run = self.section.find('hp:p[@id="2"]/hp:run', NS)
        self.assertEqual(anchor_run.get("charPrIDRef"), "1")
        self.assertEqual(set(self.char_pr("1").find("hh:spacing", NS).attrib.values()), {"0"})

    def test_added_properties_keep_ids_contiguous_and_counts_in_sync(self):
        for container_tag, item_tag in (("charProperties", "charPr"), ("paraProperties", "paraPr")):
            container = self.header.find(f".//hh:{container_tag}", NS)
            ids = [int(item.get("id")) for item in container.findall(f"hh:{item_tag}", NS)]
            self.assertEqual(ids, list(range(len(ids))), container_tag)
            self.assertEqual(container.get("itemCnt"), str(len(ids)), container_tag)
        # 원본 2개 + 셀 전용 2종(가운데·어절 / 양쪽·글자) — 표마다 늘지 않고 원본 속성별로 하나씩
        self.assertEqual(len(self.header.findall(".//hh:paraPr", NS)), 4)
        self.assertEqual(len(self.header.findall(".//hh:charPr", NS)), 5)


class AlignedComOutputChainTests(unittest.TestCase):
    """COM 정렬이 남는 구조(AlignType, 2026-12-01): 머리글 셀은 구분선과 가운데 속성을 공유, 내용 셀은 왼쪽 속성을 혼자 쓴다."""

    @classmethod
    def setUpClass(cls):
        header = (
            f'<hh:head xmlns:hh="{HH}" xmlns:hc="{HC}" xmlns:hp="{HP}"><hh:refList>'
            '<hh:borderFills itemCnt="1"><hh:borderFill id="1" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0"/></hh:borderFills>'
            f'<hh:charProperties itemCnt="3">{char_pr_xml(0, 1300)}{char_pr_xml(1, 1200)}{char_pr_xml(2, 1200, bold=True)}</hh:charProperties>'
            # 1 = 본문 양쪽, 2 = 가운데(구분선·머리글 셀 공용), 3 = 왼쪽(내용 셀 전용)
            f'<hh:paraProperties itemCnt="4">{para_pr_xml(0, 0, 0)}{para_pr_xml(1, 100, 200)}'
            f'{para_pr_xml(2, 100, 200, "CENTER")}{para_pr_xml(3, 100, 200, "LEFT")}</hh:paraProperties>'
            "</hh:refList></hh:head>"
        )
        trs = "".join(
            "<hp:tr>" + "".join(
                cell_xml(r, c, text, 2 if r == 0 else 1).replace('paraPrIDRef="1"', f'paraPrIDRef="{2 if r == 0 else 3}"')
                for c, text in enumerate(row)
            ) + "</hp:tr>"
            for r, row in enumerate(ROWS)
        )
        section = (
            f'<hp:sec xmlns:hp="{HP}">'
            '<hp:p id="1" paraPrIDRef="1"><hp:run charPrIDRef="0"><hp:t>표 앞 본문</hp:t></hp:run></hp:p>'
            '<hp:p id="2" paraPrIDRef="1"><hp:run charPrIDRef="1">'
            '<hp:tbl rowCnt="3" colCnt="2" borderFillIDRef="1"><hp:sz width="45354" height="2700"/>'
            '<hp:pos treatAsChar="0"/><hp:inMargin left="510" right="510" top="141" bottom="141"/>'
            f"{trs}</hp:tbl></hp:run></hp:p>"
            '<hp:p id="3" paraPrIDRef="2"><hp:run charPrIDRef="0"><hp:t>──────</hp:t></hp:run></hp:p>'
            "</hp:sec>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "aligned.hwpx"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("Contents/header.xml", header.encode("utf-8"))
                zf.writestr("Contents/section0.xml", section.encode("utf-8"))
            run_editable_postprocess_chain(path)
            with zipfile.ZipFile(path) as zf:
                cls.header = ET.fromstring(zf.read("Contents/header.xml"))
                cls.section = ET.fromstring(zf.read("Contents/section0.xml"))

    def para_pr_of(self, paragraph):
        return self.header.find(f'.//hh:paraPr[@id="{paragraph.get("paraPrIDRef")}"]', NS)

    def test_centered_body_paragraph_keeps_center_and_160_percent(self):
        rule = self.section.find('hp:p[@id="3"]', NS)
        self.assertEqual(rule.get("paraPrIDRef"), "2")
        para_pr = self.para_pr_of(rule)
        self.assertEqual(para_pr.find("hh:align", NS).get("horizontal"), "CENTER")
        self.assertEqual(set(line_spacings(para_pr)), {"160"})

    def test_cells_use_150_percent_clones_with_column_rule_alignment(self):
        styles = {}
        for tc in self.section.iter(f"{{{HP}}}tc"):
            addr = tc.find("hp:cellAddr", NS)
            para_pr = self.para_pr_of(tc.find(".//hp:p", NS))
            self.assertNotIn(para_pr.get("id"), ("1", "2", "3"))
            self.assertEqual(set(line_spacings(para_pr)), {"150"})
            styles[(int(addr.get("rowAddr")), int(addr.get("colAddr")))] = para_pr.find("hh:align", NS).get("horizontal")
        self.assertEqual(styles, {(0, 0): "CENTER", (0, 1): "CENTER", (1, 0): "CENTER", (2, 0): "CENTER", (1, 1): "JUSTIFY", (2, 1): "JUSTIFY"})

    def test_body_text_stays_justify_160_and_ids_stay_contiguous(self):
        body = self.para_pr_of(self.section.find('hp:p[@id="1"]', NS))
        self.assertEqual(body.find("hh:align", NS).get("horizontal"), "JUSTIFY")
        self.assertEqual(set(line_spacings(body)), {"160"})
        for container_tag, item_tag in (("charProperties", "charPr"), ("paraProperties", "paraPr")):
            container = self.header.find(f".//hh:{container_tag}", NS)
            ids = [int(item.get("id")) for item in container.findall(f"hh:{item_tag}", NS)]
            self.assertEqual(ids, list(range(len(ids))), container_tag)
            self.assertEqual(container.get("itemCnt"), str(len(ids)), container_tag)


class LineSpacingCellExclusionTests(unittest.TestCase):
    def test_only_properties_used_solely_inside_cells_are_skipped(self):
        header = (
            f'<hh:head xmlns:hh="{HH}" xmlns:hp="{HP}" xmlns:hc="{HC}"><hh:refList><hh:paraProperties itemCnt="3">'
            + "".join(
                f'<hh:paraPr id="{pid}"><hh:lineSpacing type="PERCENT" value="150" unit="HWPUNIT"/></hh:paraPr>'
                for pid in ("0", "1", "2")
            )
            + "</hh:paraProperties></hh:refList></hh:head>"
        )
        section = (
            f'<hp:sec xmlns:hp="{HP}"><hp:p paraPrIDRef="0"/><hp:p paraPrIDRef="2"/>'
            '<hp:p paraPrIDRef="0"><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList>'
            '<hp:p paraPrIDRef="1"/><hp:p paraPrIDRef="2"/>'
            "</hp:subList></hp:tc></hp:tr></hp:tbl></hp:run></hp:p></hp:sec>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ls.hwpx"
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("Contents/header.xml", header.encode("utf-8"))
                zf.writestr("Contents/section0.xml", section.encode("utf-8"))
            converter.apply_official_line_spacing(path)
            with zipfile.ZipFile(path) as zf:
                root = ET.fromstring(zf.read("Contents/header.xml"))
        values = {pp.get("id"): pp.find("hh:lineSpacing", NS).get("value") for pp in root.iter(f"{{{HH}}}paraPr")}
        # 0: 본문만 / 1: 셀만 / 2: 본문·셀 공용
        self.assertEqual(values, {"0": "160", "1": "150", "2": "160"})


if __name__ == "__main__":
    unittest.main()
