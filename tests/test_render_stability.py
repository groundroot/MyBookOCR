from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

import capture_millie_pages_stable as capture  # noqa: E402


def arguments(**overrides):
    values = {
        "max_refreshes": 80,
        "render_confirmations": 3,
        "retry_seconds": 0.02,
        "reader_format": "pdf",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class RenderStabilityTests(unittest.TestCase):
    def test_transition_frames_are_rejected_until_render_is_stable(self):
        hashes = iter(["previous", "blur-1", "blur-2", "final", "final", "final"])
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            capture, "capture_raw", return_value=None
        ) as capture_raw, patch.object(
            capture, "image_hash", side_effect=lambda _path: next(hashes)
        ), patch.object(capture.time, "sleep"):
            result = capture.capture_distinct_raw(
                arguments(),
                Path(temporary) / "page.jpg",
                expected_page=2,
                expected_total=20,
                previous_raw_hash="previous",
            )

        self.assertEqual(result, "final")
        self.assertEqual(capture_raw.call_count, 6)

    def test_first_page_is_accepted_without_an_unnecessary_wait(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            capture, "capture_raw", return_value=None
        ), patch.object(capture, "image_hash", return_value="first"), patch.object(
            capture.time, "sleep"
        ) as sleep:
            result = capture.capture_distinct_raw(
                arguments(),
                Path(temporary) / "page.jpg",
                expected_page=1,
                expected_total=20,
                previous_raw_hash=None,
            )

        self.assertEqual(result, "first")
        sleep.assert_not_called()

    def test_epub_accepts_the_first_changed_frame_at_original_speed(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            capture, "capture_raw", return_value=None
        ) as capture_raw, patch.object(
            capture, "image_hash", return_value="first-change"
        ), patch.object(capture.time, "sleep") as sleep:
            result = capture.capture_distinct_raw(
                arguments(reader_format="epub"),
                Path(temporary) / "page.jpg",
                expected_page=2,
                expected_total=20,
                previous_raw_hash="previous",
            )

        self.assertEqual(result, "first-change")
        self.assertEqual(capture_raw.call_count, 1)
        sleep.assert_not_called()

    def test_reader_format_is_detected_from_web_area_description(self):
        epub_tree = "role=AXWebArea name= description=epub value="
        pdf_tree = "role=AXWebArea name= description=PDF value="

        self.assertEqual(capture.reader_format_from_tree(epub_tree), "epub")
        self.assertEqual(capture.reader_format_from_tree(pdf_tree), "pdf")
        self.assertIsNone(capture.reader_format_from_tree("role=AXWebArea description=book"))

    def test_identical_page_requires_extended_confirmation(self):
        required_captures = 10
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            capture, "capture_raw", return_value=None
        ) as capture_raw, patch.object(
            capture, "image_hash", return_value="previous"
        ), patch.object(
            capture, "get_state", return_value=(2, 20, "Book")
        ), patch.object(capture.time, "sleep"):
            result = capture.capture_distinct_raw(
                arguments(),
                Path(temporary) / "page.jpg",
                expected_page=2,
                expected_total=20,
                previous_raw_hash="previous",
            )

        self.assertEqual(result, "previous")
        self.assertEqual(capture_raw.call_count, required_captures)


if __name__ == "__main__":
    unittest.main()
