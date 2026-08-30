#!/usr/bin/env python3
"""Normalize OCR geometry and page styling into a reusable EPUB layout JSON."""

from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from PIL import Image


SCHEMA_VERSION = 1
TEXT_LABELS = {"Text", "ListGroup", "SectionHeader", "Caption", "Footnote"}
VISUAL_LABELS = {"Figure", "Picture", "Diagram", "Chart", "Image", "Table", "Equation"}
RUNNING_LABELS = {"PageHeader", "PageFooter", "PageNumber"}
LIST_PATTERN = re.compile(r"^(?:[-•·▪◦]|d{1,3}[.)]|[①-⑳]|[A-Za-z가-힣][.)])\s*")
QUOTE_PATTERN = re.compile(r"^[\s\"'‘’“”「『〈《]")


def plain_text(fragment: str) -> str:
    fragment = re.sub(r"(?i)<br\s*/?>", "\n", fragment)
    fragment = re.sub(r"(?i)</(?:p|div|li|h[1-6]|tr)>", "\n", fragment)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    lines = [re.sub(r"\s+", " ", html.unescape(line)).strip() for line in fragment.splitlines()]
    return " ".join(line for line in lines if line).strip()


def page_result(data: dict[str, Any], stem: str) -> dict[str, Any]:
    values = data.get(stem) or [{}]
    return values[0] if isinstance(values, list) and values and isinstance(values[0], dict) else {}


def numeric_bbox(block: dict[str, Any], width: int, height: int) -> tuple[int, int, int, int] | None:
    bbox = block.get("bbox")
    if not isinstance(bbox, list) or len(bbox) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(value) for value in bbox)
    except (TypeError, ValueError):
        return None
    result = (
        max(0, min(width, int(round(x0)))),
        max(0, min(height, int(round(y0)))),
        max(0, min(width, int(round(x1)))),
        max(0, min(height, int(round(y1)))),
    )
    return result if result[2] > result[0] and result[3] > result[1] else None


def _median_rgb(samples: Iterable[tuple[int, int, int]], fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    values = list(samples)
    if not values:
        return fallback
    return tuple(int(round(median(channel))) for channel in zip(*values))


def _luminance(color: tuple[int, int, int]) -> float:
    return 0.2126 * color[0] + 0.7152 * color[1] + 0.0722 * color[2]


def _color_distance(left: tuple[int, int, int], right: tuple[int, int, int]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right)))


def _hex_color(color: tuple[int, int, int]) -> str:
    return "#" + "".join(f"{value:02x}" for value in color)


def estimate_page_background(image: Image.Image) -> tuple[int, int, int]:
    rgb = image.convert("RGB")
    pixels = rgb.load()
    step = max(4, min(rgb.size) // 120)
    edge_x = max(1, round(rgb.width * 0.06))
    edge_y = max(1, round(rgb.height * 0.05))
    samples: list[tuple[int, int, int]] = []
    for y in range(0, rgb.height, step):
        for x in range(0, rgb.width, step):
            if x > edge_x and x < rgb.width - edge_x and y > edge_y and y < rgb.height - edge_y:
                continue
            color = pixels[x, y]
            if _luminance(color) >= 170:
                samples.append(color)
    return _median_rgb(samples, (255, 255, 255))


def estimate_block_background(
    image: Image.Image,
    bbox: tuple[int, int, int, int],
    fallback: tuple[int, int, int],
) -> tuple[int, int, int]:
    rgb = image.convert("RGB")
    pixels = rgb.load()
    x0, y0, x1, y1 = bbox
    inset_x = max(2, round((x1 - x0) * 0.04))
    inset_y = max(2, round((y1 - y0) * 0.06))
    step = max(3, min(x1 - x0, y1 - y0) // 36)
    samples: list[tuple[int, int, int]] = []
    for y in range(y0 + inset_y, max(y0 + inset_y + 1, y1 - inset_y), step):
        for x in range(x0 + inset_x, max(x0 + inset_x + 1, x1 - inset_x), step):
            color = pixels[min(rgb.width - 1, x), min(rgb.height - 1, y)]
            if _luminance(color) >= 165:
                samples.append(color)
    return _median_rgb(samples, fallback)


def _horizontal_dark_fraction(gray: Image.Image, y: int, x0: int, x1: int) -> float:
    pixels = gray.load()
    y = max(0, min(gray.height - 1, y))
    step = max(1, (x1 - x0) // 220)
    values = [pixels[x, y] for x in range(x0, x1, step)]
    return sum(value < 170 for value in values) / max(1, len(values))


def _vertical_dark_fraction(gray: Image.Image, x: int, y0: int, y1: int) -> float:
    pixels = gray.load()
    x = max(0, min(gray.width - 1, x))
    step = max(1, (y1 - y0) // 220)
    values = [pixels[x, y] for y in range(y0, y1, step)]
    return sum(value < 170 for value in values) / max(1, len(values))


def box_features(
    image: Image.Image,
    gray: Image.Image,
    bbox: tuple[int, int, int, int],
    page_background: tuple[int, int, int],
) -> dict[str, Any]:
    x0, y0, x1, y1 = bbox
    scan = max(5, min(36, round(min(image.size) * 0.015)))
    top_range = range(max(0, y0 - scan), min(gray.height, y0 + scan // 3 + 1))
    bottom_range = range(max(0, y1 - scan // 3), min(gray.height, y1 + scan + 1))
    left_range = range(max(0, x0 - scan), min(gray.width, x0 + scan // 3 + 1))
    right_range = range(max(0, x1 - scan // 3), min(gray.width, x1 + scan + 1))
    scores = {
        "top": max((_horizontal_dark_fraction(gray, y, x0, x1) for y in top_range), default=0.0),
        "bottom": max((_horizontal_dark_fraction(gray, y, x0, x1) for y in bottom_range), default=0.0),
        "left": max((_vertical_dark_fraction(gray, x, y0, y1) for x in left_range), default=0.0),
        "right": max((_vertical_dark_fraction(gray, x, y0, y1) for x in right_range), default=0.0),
    }
    sides = [name for name, score in scores.items() if score >= 0.58]
    block_background = estimate_block_background(image, bbox, page_background)
    background_delta = _color_distance(block_background, page_background)
    boxed = len(sides) >= 3
    highlighted = background_delta >= 22 and _luminance(block_background) < 247
    confidence = min(1.0, len(sides) * 0.2 + min(background_delta / 100, 0.2))
    return {
        "boxed": boxed,
        "highlighted": highlighted,
        "border_sides": sides,
        "border_scores": {name: round(score, 3) for name, score in scores.items()},
        "background_color": _hex_color(block_background),
        "page_background_color": _hex_color(page_background),
        "background_delta": round(background_delta, 2),
        "confidence": round(confidence, 3),
    }


def main_text_bounds(blocks: list[dict[str, Any]], width: int, height: int) -> tuple[int, int, int, int]:
    candidates: list[tuple[int, int, int, int]] = []
    for block in blocks:
        if not isinstance(block, dict) or block.get("label") not in TEXT_LABELS:
            continue
        bbox = numeric_bbox(block, width, height)
        if bbox and bbox[2] - bbox[0] >= width * 0.38:
            candidates.append(bbox)
    if not candidates:
        return (round(width * 0.1), round(height * 0.05), round(width * 0.9), round(height * 0.95))
    return (
        int(round(median(item[0] for item in candidates))),
        min(item[1] for item in candidates),
        int(round(median(item[2] for item in candidates))),
        max(item[3] for item in candidates),
    )


def semantic_role(label: str, text: str, features: dict[str, Any], inset: bool) -> str:
    if label == "SectionHeader":
        return "heading"
    if label == "Caption":
        return "caption"
    if label == "Footnote":
        return "footnote"
    if label == "ListGroup" or LIST_PATTERN.match(text):
        return "list"
    if label == "Table":
        return "table"
    if label == "Equation":
        return "equation"
    if label in VISUAL_LABELS:
        return "figure"
    if label in RUNNING_LABELS:
        return "running-matter"
    if features.get("boxed") or features.get("highlighted"):
        return "callout"
    if QUOTE_PATTERN.match(text):
        return "quote"
    if inset:
        return "inset"
    return "paragraph"


def _intersection_ratio(
    subject: tuple[int, int, int, int], container: tuple[int, int, int, int]
) -> float:
    x0 = max(subject[0], container[0])
    y0 = max(subject[1], container[1])
    x1 = min(subject[2], container[2])
    y1 = min(subject[3], container[3])
    intersection = max(0, x1 - x0) * max(0, y1 - y0)
    subject_area = max(1, (subject[2] - subject[0]) * (subject[3] - subject[1]))
    return intersection / subject_area


def visual_relation(
    source_index: int,
    bbox: tuple[int, int, int, int],
    text: str,
    visual_regions: list[tuple[int, str, tuple[int, int, int, int]]],
    page_height: int,
) -> tuple[str, dict[str, Any]] | None:
    for visual_index, visual_label, visual_bbox in visual_regions:
        if visual_index != source_index and _intersection_ratio(bbox, visual_bbox) >= 0.72:
            return (
                "contained",
                {"source_index": visual_index, "source_label": visual_label},
            )
    if len(text) > 220:
        return None
    candidates: list[tuple[int, int, str]] = []
    for visual_index, visual_label, visual_bbox in visual_regions:
        gap = bbox[1] - visual_bbox[3]
        if gap < 0 or gap > page_height * 0.045:
            continue
        horizontal_overlap = max(0, min(bbox[2], visual_bbox[2]) - max(bbox[0], visual_bbox[0]))
        reference_width = max(1, min(bbox[2] - bbox[0], visual_bbox[2] - visual_bbox[0]))
        if horizontal_overlap / reference_width >= 0.45:
            candidates.append((gap, visual_index, visual_label))
    if not candidates:
        return None
    _, visual_index, visual_label = min(candidates)
    return (
        "caption",
        {"source_index": visual_index, "source_label": visual_label},
    )


def analyze_page(image_path: Path, data: dict[str, Any], page_number: int) -> dict[str, Any]:
    result = page_result(data, image_path.stem)
    blocks = result.get("blocks", [])
    blocks = blocks if isinstance(blocks, list) else []
    with Image.open(image_path) as opened:
        image = opened.convert("RGB")
        gray = image.convert("L")
        width, height = image.size
        body_bounds = main_text_bounds(blocks, width, height)
        body_left, _, body_right, _ = body_bounds
        body_width = max(1, body_right - body_left)
        page_background = estimate_page_background(image)
        visual_regions: list[tuple[int, str, tuple[int, int, int, int]]] = []
        for visual_index, visual_block in enumerate(blocks):
            if not isinstance(visual_block, dict) or visual_block.get("label") not in VISUAL_LABELS:
                continue
            visual_bbox = numeric_bbox(visual_block, width, height)
            if visual_bbox is not None:
                visual_regions.append((visual_index, str(visual_block.get("label")), visual_bbox))
        analyzed: list[dict[str, Any]] = []
        previous_bottom: int | None = None
        ordered = sorted(
            enumerate(blocks),
            key=lambda pair: (
                int(pair[1].get("reading_order", pair[0])) if isinstance(pair[1], dict) else pair[0]
            ),
        )
        for source_index, block in ordered:
            if not isinstance(block, dict):
                continue
            bbox = numeric_bbox(block, width, height)
            if bbox is None:
                continue
            x0, y0, x1, y1 = bbox
            label = str(block.get("label") or "Text")
            source_html = str(block.get("html") or "")
            text = plain_text(source_html)
            left_offset = max(0.0, (x0 - body_left) / width)
            right_offset = max(0.0, (body_right - x1) / width)
            width_ratio = (x1 - x0) / max(1, width)
            inset = (left_offset >= 0.035 or right_offset >= 0.035) and (x1 - x0) < body_width * 0.92
            relation = (
                visual_relation(source_index, bbox, text, visual_regions, height)
                if label in TEXT_LABELS
                else None
            )
            center_delta = abs(((x0 + x1) / 2) - width / 2) / width
            if center_delta <= 0.04 and (x1 - x0) < body_width * 0.82:
                alignment = "center"
            elif x0 > body_left + width * 0.1 and abs(x1 - body_right) <= width * 0.06 and len(text) <= 160:
                alignment = "right"
            else:
                alignment = "left"
            gap_ratio = 0.0 if previous_bottom is None else max(0, y0 - previous_bottom) / height
            spacing = "large" if gap_ratio >= 0.045 else "medium" if gap_ratio >= 0.018 else "normal"
            previous_bottom = max(previous_bottom or 0, y1)
            features = (
                box_features(image, gray, bbox, page_background)
                if label in {"Text", "ListGroup", "Footnote"}
                else {
                    "boxed": False,
                    "highlighted": False,
                    "border_sides": [],
                    "border_scores": {},
                    "background_color": _hex_color(page_background),
                    "page_background_color": _hex_color(page_background),
                    "background_delta": 0.0,
                    "confidence": 0.0,
                }
            )
            if relation and relation[0] == "contained":
                role = "table-contained" if relation[1]["source_label"] == "Table" else "visual-contained"
            elif relation and relation[0] == "caption":
                role = "caption"
            else:
                role = semantic_role(label, text, features, inset)
            analyzed.append(
                {
                    "source_index": source_index,
                    "reading_order": block.get("reading_order", source_index),
                    "source_label": label,
                    "role": role,
                    "text": text,
                    "source_html": source_html,
                    "bbox": [x0, y0, x1, y1],
                    "normalized_bbox": {
                        "left": round(x0 / width, 5),
                        "top": round(y0 / height, 5),
                        "width": round((x1 - x0) / width, 5),
                        "height": round((y1 - y0) / height, 5),
                    },
                    "layout": {
                        "alignment": alignment,
                        "indent_percent": round(left_offset * 100, 2),
                        "right_margin_percent": round(right_offset * 100, 2),
                        "width_percent": round(width_ratio * 100, 2),
                        "spacing_before": spacing,
                        "spacing_before_ratio": round(gap_ratio, 5),
                        **features,
                    },
                    "relation": (
                        {"type": relation[0], **relation[1]} if relation is not None else None
                    ),
                    "ocr_confidence": block.get("confidence"),
                }
            )
    return {
        "page_number": page_number,
        "image_stem": image_path.stem,
        "image_size": [width, height],
        "main_text_bbox": list(body_bounds),
        "blocks": analyzed,
    }


def build_layout_document(images: list[Path], data: dict[str, Any], title: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "generator": "MyBookOCR",
        "title": title,
        "coordinate_system": "source-image-pixels",
        "pages": [analyze_page(path, data, number) for number, path in enumerate(images, start=1)],
    }


def page_layout_map(document: dict[str, Any]) -> dict[str, dict[int, dict[str, Any]]]:
    result: dict[str, dict[int, dict[str, Any]]] = {}
    for page in document.get("pages", []):
        if not isinstance(page, dict):
            continue
        by_index: dict[int, dict[str, Any]] = {}
        for block in page.get("blocks", []):
            if isinstance(block, dict) and isinstance(block.get("source_index"), int):
                by_index[block["source_index"]] = block
        result[str(page.get("image_stem") or "")] = by_index
    return result


def write_layout_json(document: dict[str, Any], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
