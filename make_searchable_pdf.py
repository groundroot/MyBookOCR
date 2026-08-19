#!/usr/bin/env python3
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import img2pdf
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from ocr_progress import OCRProgressMonitor
from status_store import update_status


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
DEFAULT_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
    "/System/Library/Fonts/Supplemental/NotoSansGothic-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)
FONT_NAME = "KoreanOCRFont"
# 블록 안 글줄 찾기(행 투영). Surya 2 는 블록 bbox 만 주므로 줄 위치는 이미지에서 읽는다.
LINE_INK_FRACTION = 0.002   # 행의 잉크 비율이 이보다 크면 글줄의 일부
MIN_LINE_HEIGHT_PX = 3      # 이보다 얇은 띠는 먼지·밑줄로 보고 버린다


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Surya Korean OCR and add an invisible Unicode text layer to ordered page images."
    )
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("output_pdf", type=Path, nargs="?")
    parser.add_argument("--surya-bin", type=Path)
    parser.add_argument("--results-json", type=Path)
    parser.add_argument("--results-dir", type=Path)
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--font", type=Path)
    parser.add_argument("--backend", default="llamacpp")
    parser.add_argument("--status-file", type=Path)
    parser.add_argument(
        "--text-output",
        type=Path,
        help="Write page-separated OCR text for Markdown or EPUB generation.",
    )
    parser.add_argument(
        "--skip-pdf",
        action="store_true",
        help="Run OCR and write text/results without creating a PDF.",
    )
    return parser.parse_args()


def report_status(args: argparse.Namespace, phase: str, message: str, progress: float | None = None) -> None:
    if not args.status_file:
        return
    update_status(
        args.status_file.expanduser(),
        state="running",
        phase=phase,
        message=message,
        phase_progress=progress,
    )


def resolve_images(input_dir: Path) -> list[Path]:
    if not input_dir.is_dir():
        raise SystemExit(f"Input directory not found: {input_dir}")
    images = sorted(p for p in input_dir.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    if not images:
        raise SystemExit(f"No supported page images found in: {input_dir}")
    if len({p.stem for p in images}) != len(images):
        raise SystemExit("Image stems must be unique because Surya keys results by stem")
    return images


def resolve_font(explicit_font: Path | None) -> Path:
    if explicit_font:
        if not explicit_font.is_file():
            raise SystemExit(f"Font not found: {explicit_font}")
        return explicit_font
    for candidate in DEFAULT_FONT_CANDIDATES:
        path = Path(candidate)
        if path.is_file():
            return path
    raise SystemExit("No Korean font found. Pass --font with an embeddable Korean TTF/OTF file")


def plain_text(fragment: str) -> str:
    fragment = re.sub(r"(?i)<br\s*/?>", "\n", fragment)
    fragment = re.sub(r"(?i)</(?:p|div|li|h[1-6])>", "\n", fragment)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    lines = [re.sub(r"\s+", " ", line).strip() for line in html.unescape(fragment).splitlines()]
    return re.sub(r"\s+", " ", " ".join(line for line in lines if line)).strip()


def write_page_text(data: dict, images: list[Path], output_path: Path) -> int:
    pages: list[str] = []
    hangul = 0
    for image_path in images:
        page_result = data.get(image_path.stem, [{}])[0]
        blocks: list[str] = []
        for block in page_result.get("blocks", []):
            if block.get("skipped") or block.get("error") or not block.get("html"):
                continue
            text = plain_text(block["html"])
            if text:
                blocks.append(text)
                hangul += len(re.findall(r"[가-힣]", text))
        pages.append("\n\n".join(blocks))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\f".join(pages) + "\f", encoding="utf-8")
    return hangul


def run_surya(
    args: argparse.Namespace,
    input_dir: Path,
    results_root: Path,
    page_count: int,
) -> Path:
    surya_bin = args.surya_bin or (Path(shutil.which("surya_ocr")) if shutil.which("surya_ocr") else None)
    if not surya_bin or not surya_bin.is_file():
        raise SystemExit("surya_ocr not found. Run install_surya_macos.sh or pass --surya-bin")

    environment = os.environ.copy()
    environment["SURYA_INFERENCE_BACKEND"] = args.backend
    environment.pop("SURYA_INFERENCE_KEEP_ALIVE", None)
    report_status(args, "ocr", f"한글 OCR 0/{page_count}쪽 · 모델을 준비하고 있습니다.", 0.01)
    command = [str(surya_bin), str(input_dir), "--output_dir", str(results_root)]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=environment,
    )
    monitor = OCRProgressMonitor(args.status_file, page_count) if args.status_file else None
    port_pattern = re.compile(r"\bport(?:=|\s+)(\d{2,5})\b")
    try:
        assert process.stdout is not None
        for line in process.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            if monitor is not None:
                match = port_pattern.search(line)
                if match:
                    monitor.start(int(match.group(1)))
        return_code = process.wait()
        if return_code:
            raise subprocess.CalledProcessError(return_code, command)
    finally:
        if monitor is not None:
            monitor.stop()

    report_status(args, "ocr", "한글 OCR 분석을 완료했습니다.", 1.0)
    expected = results_root / input_dir.name / "results.json"
    if expected.is_file():
        return expected
    matches = list(results_root.rglob("results.json"))
    if len(matches) != 1:
        raise SystemExit(f"Could not identify Surya results.json under {results_root}")
    return matches[0]


def create_background(images: list[Path], dpi: int, output_path: Path) -> list[tuple[int, int]]:
    sizes: list[tuple[int, int]] = []
    for image_path in images:
        with Image.open(image_path) as image:
            sizes.append(image.size)
    layout = img2pdf.get_fixed_dpi_layout_fun((dpi, dpi))
    output_path.write_bytes(img2pdf.convert([str(p) for p in images], layout_fun=layout))
    return sizes


def detect_lines(page_image: Image.Image, bbox: list[float]) -> list[tuple[int, int, int, int]]:
    """블록 안의 글줄을 (top, bottom, left, right) 픽셀로 돌려준다.

    행마다 잉크 비율을 재서 글줄 띠를 자른다. 글줄을 못 찾으면 빈 목록 —
    호출자가 블록 단위로 되돌아간다.
    """
    x0, y0 = max(0, int(bbox[0])), max(0, int(bbox[1]))
    x1, y1 = min(page_image.width, int(round(bbox[2]))), min(page_image.height, int(round(bbox[3])))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return []
    gray = page_image.crop((x0, y0, x1, y1)).convert("L")
    low, high = gray.getextrema()
    if high - low < 64:
        return []
    threshold = low + (high - low) * 0.5
    ink = gray.point(lambda value: 255 if value < threshold else 0)
    # BOX 축소 = 행 평균. 순수 파이썬 루프 없이 C 에서 투영한다.
    rows = ink.resize((1, ink.height), Image.BOX).getdata()
    bands: list[tuple[int, int]] = []
    start = None
    for y, value in enumerate(rows):
        on = value / 255.0 >= LINE_INK_FRACTION
        if on and start is None:
            start = y
        elif not on and start is not None:
            bands.append((start, y))
            start = None
    if start is not None:
        bands.append((start, ink.height))
    if not bands:
        return []
    median_height = sorted(b - a for a, b in bands)[len(bands) // 2]
    lines: list[tuple[int, int, int, int]] = []
    for top, bottom in bands:
        if bottom - top < max(MIN_LINE_HEIGHT_PX, median_height * 0.4):
            continue
        columns = ink.crop((0, top, ink.width, bottom)).resize((ink.width, 1), Image.BOX).getdata()
        inked = [x for x, value in enumerate(columns) if value > 0]
        if not inked:
            continue
        lines.append((y0 + top, y0 + bottom, x0 + inked[0], x0 + inked[-1] + 1))
    return lines


def split_across_lines(text: str, widths: list[float], font_size: float) -> list[str]:
    """글줄 너비에 비례해 낱말을 줄에 나눠 담는다. 띄어쓰기가 드물면 글자 단위."""
    if len(widths) <= 1:
        return [text]
    units, joiner = text.split(" "), " "
    if len(units) < len(widths) * 2:
        units, joiner = list(text), ""
    measure = lambda fragment: pdfmetrics.stringWidth(fragment, FONT_NAME, font_size)
    total_width = sum(widths) or 1.0
    full = measure(joiner.join(units)) or 1.0
    lines: list[str] = []
    cursor, consumed, cumulative = 0, 0.0, 0.0
    for index, width in enumerate(widths):
        cumulative += width
        budget = full * cumulative / total_width
        last = index == len(widths) - 1
        taken: list[str] = []
        while cursor < len(units):
            candidate = joiner.join(taken + [units[cursor]])
            if taken and not last and consumed + measure(candidate) > budget:
                break
            taken.append(units[cursor])
            cursor += 1
        line = joiner.join(taken)
        consumed += measure(line + joiner)
        lines.append(line)
    return lines


def draw_invisible(pdf: canvas.Canvas, text: str, left: float, baseline: float,
                   font_size: float, max_width: float, allow_stretch: bool) -> None:
    natural_width = max(0.1, pdfmetrics.stringWidth(text, FONT_NAME, font_size))
    ceiling = 400.0 if allow_stretch else 100.0
    horizontal_scale = min(ceiling, max(1.0, max_width / natural_width * 100.0))
    text_object = pdf.beginText()
    text_object.setTextOrigin(left, baseline)
    text_object.setFont(FONT_NAME, font_size)
    text_object.setHorizScale(horizontal_scale)
    text_object.setTextRenderMode(3)
    text_object.textLine(text)
    pdf.drawText(text_object)


def create_overlay(
    data: dict,
    images: list[Path],
    sizes: list[tuple[int, int]],
    dpi: int,
    font_path: Path,
    output_path: Path,
) -> tuple[int, int]:
    pdfmetrics.registerFont(TTFont(FONT_NAME, str(font_path)))
    pdf = canvas.Canvas(str(output_path), pageCompression=1)
    hangul = 0
    latin = 0

    for image_path, (pixel_width, pixel_height) in zip(images, sizes):
        page_width = pixel_width / dpi * 72
        page_height = pixel_height / dpi * 72
        pixel_to_point = 72 / dpi
        pdf.setPageSize((page_width, page_height))
        page_result = data.get(image_path.stem, [{}])[0]

        with Image.open(image_path) as page_image:
            for block in page_result.get("blocks", []):
                if block.get("skipped") or block.get("error") or not block.get("html"):
                    continue
                text = plain_text(block["html"])
                if not text:
                    continue
                hangul += len(re.findall(r"[가-힣]", text))
                latin += len(re.findall(r"[A-Za-z]", text))

                x0, y0, x1, y1 = block["bbox"]
                lines = detect_lines(page_image, block["bbox"])
                if lines:
                    # 글줄마다 실제 글자 위에 얹는다. 그래야 선택·검색 강조가 본문과 겹친다.
                    heights = [(bottom - top) * pixel_to_point for top, bottom, _, _ in lines]
                    font_size = max(3.0, sorted(heights)[len(heights) // 2])
                    pieces = split_across_lines(
                        text, [right - left for _, _, left, right in lines], font_size
                    )
                    for (top, bottom, left, right), piece in zip(lines, pieces):
                        if not piece:
                            continue
                        line_size = max(3.0, (bottom - top) * pixel_to_point)
                        baseline = page_height - bottom * pixel_to_point + line_size * 0.15
                        draw_invisible(
                            pdf, piece, left * pixel_to_point, baseline, line_size,
                            (right - left) * pixel_to_point, allow_stretch=True,
                        )
                    continue

                # 글줄을 못 찾은 블록(표·그림 설명 등)은 예전처럼 블록 위에 한 줄로 둔다.
                left = x0 * pixel_to_point
                top = page_height - y0 * pixel_to_point
                max_width = max(1.0, (x1 - x0) * pixel_to_point)
                block_height = max(1.0, (y1 - y0) * pixel_to_point)
                font_size = min(6.5, max(3.5, block_height * 0.55))
                draw_invisible(pdf, text, left, top - font_size, font_size, max_width, allow_stretch=False)
        pdf.showPage()
    pdf.save()
    return hangul, latin


def merge_pdf(background_path: Path, overlay_path: Path, output_path: Path) -> None:
    background = PdfReader(str(background_path))
    overlay = PdfReader(str(overlay_path))
    if len(background.pages) != len(overlay.pages):
        raise SystemExit("Background and OCR overlay page counts differ")

    writer = PdfWriter()
    for background_page, overlay_page in zip(background.pages, overlay.pages):
        background_page.merge_page(overlay_page, over=True)
        writer.add_page(background_page)
    writer.add_metadata({
        "/Title": output_path.stem,
        "/Producer": "Surya OCR 2 + img2pdf + ReportLab + pypdf",
    })
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as output_file:
        writer.write(output_file)


def build_pdf(args: argparse.Namespace, images: list[Path], results_json: Path, work_dir: Path) -> None:
    data = json.loads(results_json.read_text(encoding="utf-8"))
    missing = [p.stem for p in images if p.stem not in data]
    if missing:
        raise SystemExit(f"Surya results are missing image keys: {', '.join(missing)}")

    background_path = work_dir / "background.pdf"
    overlay_path = work_dir / "overlay.pdf"
    report_status(args, "pdf", "원본 페이지 이미지를 PDF로 묶고 있습니다.", 0.15)
    sizes = create_background(images, args.dpi, background_path)
    report_status(args, "pdf", "인식한 한글을 검색 가능한 텍스트 층으로 만들고 있습니다.", 0.5)
    hangul, latin = create_overlay(data, images, sizes, args.dpi, resolve_font(args.font), overlay_path)
    report_status(args, "pdf", "이미지와 텍스트 층을 하나의 PDF로 합치고 있습니다.", 0.8)
    merge_pdf(background_path, overlay_path, args.output_pdf.resolve())

    final_pdf = PdfReader(str(args.output_pdf.resolve()))
    if len(final_pdf.pages) != len(images):
        raise SystemExit("Final PDF page count does not match the image count")
    report_status(args, "pdf", "검색 가능한 PDF를 완성했습니다.", 1.0)
    print(f"output={args.output_pdf.resolve()}")
    print(f"pages={len(images)}")
    print(f"hangul_chars={hangul}")
    print(f"latin_chars={latin}")


def main() -> None:
    args = parse_args()
    if args.skip_pdf and args.text_output is None:
        raise SystemExit("--skip-pdf requires --text-output")
    if not args.skip_pdf and args.output_pdf is None:
        raise SystemExit("output_pdf is required unless --skip-pdf is used")
    input_dir = args.input_dir.resolve()
    if args.output_pdf is not None:
        args.output_pdf = args.output_pdf.resolve()
    images = resolve_images(input_dir)

    with tempfile.TemporaryDirectory(prefix="surya-korean-ocr-") as temporary:
        temporary_path = Path(temporary)
        if args.results_json:
            results_json = args.results_json.resolve()
        else:
            results_root = args.results_dir.resolve() if args.results_dir else temporary_path / "surya-results"
            results_root.mkdir(parents=True, exist_ok=True)
            results_json = run_surya(args, input_dir, results_root, len(images))
        data = json.loads(results_json.read_text(encoding="utf-8"))
        missing = [path.stem for path in images if path.stem not in data]
        if missing:
            raise SystemExit(
                f"Surya results are missing image keys: {', '.join(missing)}"
            )
        if args.text_output is not None:
            hangul = write_page_text(data, images, args.text_output.resolve())
            print(f"text_output={args.text_output.resolve()}")
            print(f"text_hangul_chars={hangul}")
        if not args.skip_pdf:
            build_pdf(args, images, results_json, temporary_path)


if __name__ == "__main__":
    main()
