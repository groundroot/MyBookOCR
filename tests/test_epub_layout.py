from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image, ImageDraw


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

from epub_layout import build_layout_document, page_layout_map  # noqa: E402
from text_to_epub import build_epub  # noqa: E402


def block(label: str, bbox: list[int], source_html: str, order: int) -> dict:
    return {
        "label": label,
        "raw_label": label,
        "bbox": bbox,
        "polygon": [],
        "reading_order": order,
        "html": source_html,
        "confidence": 0.97,
        "skipped": False,
        "error": None,
    }


class EpubLayoutTests(unittest.TestCase):
    def make_pages(self, directory: Path) -> tuple[list[Path], dict]:
        first = directory / "page_0001.png"
        second = directory / "page_0002.png"
        Image.new("RGB", (1000, 1400), "white").save(first)
        page = Image.new("RGB", (1000, 1400), "white")
        drawing = ImageDraw.Draw(page)
        drawing.rectangle((132, 172, 868, 428), fill=(255, 246, 190), outline=(20, 20, 20), width=4)
        drawing.rectangle((150, 850, 850, 1120), outline=(30, 30, 30), width=3)
        page.save(second)
        data = {
            first.stem: [{"blocks": []}],
            second.stem: [
                {
                    "blocks": [
                        block("Text", [140, 180, 860, 420], "<p><b>중요</b> 박스 본문입니다.</p>", 0),
                        block(
                            "ListGroup",
                            [180, 500, 820, 720],
                            '<ul style="list-style-type: none;"><li>첫 번째</li><li>두 번째</li></ul>',
                            1,
                        ),
                        block(
                            "Table",
                            [150, 850, 850, 1120],
                            '<table border="1"><thead><tr><th>구분</th><th>값</th></tr></thead>'
                            '<tbody><tr><td>A</td><td>10</td></tr></tbody></table>',
                            2,
                        ),
                        block("Text", [300, 1130, 700, 1170], "<p>표 설명</p>", 3),
                        block("Equation", [300, 1200, 700, 1320], '<math display="block">a+b</math>', 4),
                    ]
                }
            ],
        }
        return [first, second], data

    def test_box_and_source_roles_are_recorded_in_layout_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            images, data = self.make_pages(root)
            document = build_layout_document(images, data, "테스트")
            mapped = page_layout_map(document)["page_0002"]

        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(mapped[0]["role"], "callout")
        self.assertTrue(mapped[0]["layout"]["boxed"])
        self.assertTrue(mapped[0]["layout"]["highlighted"])
        self.assertEqual(mapped[1]["role"], "list")
        self.assertEqual(mapped[2]["role"], "table")
        self.assertEqual(mapped[3]["role"], "caption")
        self.assertEqual(mapped[3]["relation"]["source_label"], "Table")
        self.assertEqual(mapped[4]["role"], "equation")

    def test_epub_contains_semantic_layout_and_embedded_json(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image_dir = root / "images"
            image_dir.mkdir()
            images, data = self.make_pages(image_dir)
            results_json = root / "results.json"
            results_json.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            input_txt = root / "extracted.txt"
            input_txt.write_text("표지\f중요 박스\n\n첫 번째\n\n구분 값\n\na+b\f", encoding="utf-8")
            output_epub = root / "book.epub"
            layout_json = root / "book_epub_layout.json"

            pages, visuals, cover = build_epub(
                input_txt,
                output_epub,
                "테스트 도서",
                images_dir=image_dir,
                results_json=results_json,
                assets_dir=root / "assets",
                layout_json=layout_json,
            )

            self.assertEqual(pages, 2)
            self.assertEqual(visuals, 1)
            self.assertIsNotNone(cover)
            self.assertTrue(layout_json.is_file())
            with zipfile.ZipFile(output_epub) as archive:
                names = set(archive.namelist())
                content = archive.read("EPUB/content.xhtml").decode("utf-8")
                package = archive.read("EPUB/package.opf").decode("utf-8")
                embedded_layout = json.loads(archive.read("EPUB/layout.json"))

            self.assertIn("EPUB/layout.json", names)
            self.assertIn("source-callout", content)
            self.assertIn("<b>중요</b>", content)
            self.assertIn("source-list", content)
            self.assertIn("<ul>", content)
            self.assertIn("source-table", content)
            self.assertIn("<table>", content)
            self.assertIn("source-layout", package)
            self.assertEqual(embedded_layout["schema_version"], 1)
            ElementTree.fromstring(content)


if __name__ == "__main__":
    unittest.main()
