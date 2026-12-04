"""Markdown 본문 속 HTML 표(병합 셀)를 표 블록으로 읽는지 검사한다."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from anyway_to_hwpx_com import parse_html, parse_markdown  # noqa: E402

MERGED_TABLE = (
    "<table>\n"
    '<tr><th rowspan="2">구분</th><th colspan="2">내용</th></tr>\n'
    "<tr><th>세부</th><th>담당</th></tr>\n"
    "<tr><td>A</td><td>긴 내용</td><td>교학팀</td></tr>\n"
    "</table>"
)


def tables(blocks):
    return [block for block in blocks if block["type"] == "table"]


class MarkdownHtmlTableTests(unittest.TestCase):
    def test_merged_table_matches_html_input(self):
        blocks = parse_markdown(f"# 제목\n\n본문 앞 문단\n\n{MERGED_TABLE}\n\n본문 뒤 문단\n")
        self.assertEqual([block["type"] for block in blocks], ["h", "p", "table", "p"])
        self.assertEqual(tables(blocks), tables(parse_html(MERGED_TABLE)))
        self.assertEqual(blocks[2]["merged_cells"], [[0, 0, 2, 1], [0, 1, 1, 2]])
        self.assertEqual(blocks[2]["header"], ["구분", "내용", ""])
        self.assertEqual(blocks[3]["text"], "본문 뒤 문단")

    def test_single_line_table(self):
        one_line = MERGED_TABLE.replace("\n", "")
        self.assertEqual(tables(parse_markdown(f"앞\n\n{one_line}\n\n뒤")), tables(parse_html(one_line)))

    def test_two_tables_and_pipe_table_coexist(self):
        text = f"{MERGED_TABLE}\n\n| 가 | 나 |\n| --- | --- |\n| 1 | 2 |\n\n{MERGED_TABLE}\n"
        found = tables(parse_markdown(text))
        self.assertEqual([table["table_source"] for table in found], ["html", "markdown", "html"])
        self.assertEqual(found[1]["header"], ["가", "나"])
        self.assertNotIn("merged_cells", found[1])

    def test_unclosed_table_falls_back_to_text(self):
        blocks = parse_markdown("앞 문단\n\n<table>\n<tr><td>닫는 태그 없음</td></tr>\n\n뒤 문단\n")
        self.assertEqual(tables(blocks), [])
        self.assertTrue(any("뒤 문단" in str(block.get("text", "")) for block in blocks))

    def test_table_in_code_fence_stays_code(self):
        blocks = parse_markdown(f"```\n{MERGED_TABLE}\n```\n")
        self.assertEqual(tables(blocks), [])
        self.assertTrue(all(block["type"] == "code" for block in blocks))

    def test_inline_mention_is_not_a_table(self):
        blocks = parse_markdown("병합 셀은 <table> 태그로 적는다.\n")
        self.assertEqual(tables(blocks), [])

    def test_table_without_rows_falls_back(self):
        self.assertEqual(tables(parse_markdown("<table></table>\n\n문단\n")), [])


if __name__ == "__main__":
    unittest.main()
