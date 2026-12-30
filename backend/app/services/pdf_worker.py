"""Short-lived local PDF worker. Stdout is data; native parser errors never escape."""

import base64
import hashlib
import json
import math
import resource
import sys
import zlib
from contextlib import ExitStack

import pymupdf

from backend.app.domain.source_formats import DOCX_MIME, source_mime


def image_dimensions(raw, mime):
    """Read bounded headers before asking the native decoder to allocate pixels."""
    if mime == "image/png":
        offset, dimensions, ended = 8, None, False
        while offset + 12 <= len(raw):
            length = int.from_bytes(raw[offset : offset + 4], "big")
            end = offset + length + 12
            if end > len(raw):
                raise ValueError("Truncated PNG")
            kind = raw[offset + 4 : offset + 8]
            payload = raw[offset + 8 : end - 4]
            if zlib.crc32(kind + payload) != int.from_bytes(raw[end - 4 : end], "big"):
                raise ValueError("PNG checksum is invalid")
            if offset == 8:
                if kind != b"IHDR" or length != 13:
                    raise ValueError("Invalid PNG header")
                dimensions = (
                    int.from_bytes(payload[:4], "big"),
                    int.from_bytes(payload[4:8], "big"),
                )
            elif kind == b"IHDR":
                raise ValueError("Duplicate PNG header")
            if kind == b"acTL":
                raise ValueError("Animated images are not supported; export a still PNG")
            offset = end
            if kind == b"IEND":
                ended = length == 0 and offset == len(raw)
                break
        if not ended or dimensions is None:
            raise ValueError("Incomplete PNG")
        return dimensions
    offset, dimensions = 2, None
    if not raw.endswith(b"\xff\xd9"):
        raise ValueError("Incomplete JPEG; export a fresh image")
    while offset + 4 <= len(raw):
        if raw[offset] != 255:
            break
        while offset < len(raw) and raw[offset] == 255:
            offset += 1
        if offset >= len(raw):
            break
        marker = raw[offset]
        offset += 1
        if marker == 0xDA and dimensions is not None:
            return dimensions
        if marker in {0xD9, 0xDA}:
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        length = int.from_bytes(raw[offset : offset + 2], "big")
        if length < 2 or offset + length > len(raw):
            break
        if 0xC0 <= marker <= 0xCF and marker not in {0xC4, 0xC8, 0xCC}:
            if length < 8 or dimensions is not None:
                break
            dimensions = (
                int.from_bytes(raw[offset + 5 : offset + 7], "big"),
                int.from_bytes(raw[offset + 3 : offset + 5], "big"),
            )
        offset += length
    raise ValueError("Invalid JPEG dimensions")


def open_source(raw, options):
    mime = options.get("source_type", "application/pdf")
    if mime == "text/plain":
        if source_mime(raw) is not None or b"\x00" in raw:
            raise ValueError("Upload a UTF-8 text file or choose PDF")
        from backend.app.services.docx_parser import render_text

        return render_text(raw.decode("utf-8-sig"), options)
    if source_mime(raw) != mime:
        raise ValueError("Source content does not match its declared format")
    if mime == "application/pdf":
        return pymupdf.open(stream=raw, filetype="pdf")
    if mime == DOCX_MIME:
        from backend.app.services.docx_parser import render_docx

        return render_docx(raw, options)
    if mime not in {"image/png", "image/jpeg"}:
        raise ValueError("Unsupported source format")
    width, height = image_dimensions(raw, mime)
    if not (
        1 <= width <= 20000
        and 1 <= height <= 20000
        and width * height <= options["image_max_pixels"]
    ):
        raise ValueError("Image dimensions exceed the configured pixel limit or are invalid")
    with pymupdf.open(stream=raw, filetype="png" if mime == "image/png" else "jpeg") as image:
        if image.page_count != 1:
            raise ValueError("Upload a single still image")
        # Render only in this bounded child process; the uploaded bytes stay unchanged.
        return pymupdf.open(stream=image.convert_to_pdf(), filetype="pdf")


def extract(document, max_chars: int) -> dict:
    pages, total, total_lines = [], 0, 0
    for page in document:
        flags = []
        if page.rotation:
            flags.append("ROTATED_PAGE")
        if page.get_images():
            flags.append("IMAGE_CONTENT_PRESENT")
        if page.first_annot is not None or page.first_widget is not None:
            flags.append("ANNOTATIONS_OR_FORM_FIELDS")
        blocks = page.get_text(
            "dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES, sort=True
        )["blocks"]
        text, lines = "", []
        rect = page.rect
        if rect.is_empty or not math.isfinite(rect.width * rect.height):
            raise ValueError("Invalid page geometry")
        for block in blocks:
            for line in block.get("lines", []):
                value = "".join(span["text"] for span in line["spans"])
                if not value.strip():
                    continue
                total += len(value) + 1
                total_lines += 1
                if total > max_chars or total_lines > 20000:
                    raise ValueError("PDF extracted text exceeds the configured limit")
                box = (pymupdf.Rect(line["bbox"]) * page.rotation_matrix) & rect
                if box.is_empty:
                    flags.append("TEXT_OUTSIDE_VISIBLE_PAGE")
                    continue
                bbox = [
                    max(0.0, min(1.0, coordinate))
                    for coordinate in [
                        box.x0 / rect.width,
                        box.y0 / rect.height,
                        box.x1 / rect.width,
                        box.y1 / rect.height,
                    ]
                ]
                lines.append(
                    {"start": len(text), "end": len(text) + len(value), "bbox": bbox, "text": value}
                )
                text += value + "\n"
        if not text.strip():
            flags.append("NO_EXTRACTABLE_TEXT")
        elif "\ufffd" in text:
            flags.append("UNCERTAIN_CHARACTERS")
        pages.append(
            {
                "number": page.number + 1,
                "width": rect.width,
                "height": rect.height,
                "rotation": page.rotation,
                "text": text,
                "lines": lines,
                "flags": sorted(set(flags)),
            }
        )
    return {
        "schema_version": "1.0",
        "extractor": "pymupdf-local-v1",
        "pages": pages,
        "flags": sorted({flag for page in pages for flag in page["flags"]}),
    }


def validate_document(document, options):
    if document.needs_pass or document.is_encrypted or document.metadata.get("encryption"):
        raise ValueError("Encrypted PDFs are not supported")
    if document.is_repaired:
        raise ValueError("PDF is malformed; export a fresh PDF and try again")
    if not 1 <= document.page_count <= options["max_pages"]:
        raise ValueError("PDF page count exceeds the configured limit")


def prepare(raw, options):
    pages = options["pages"]
    if not 1 <= len(pages) <= options["max_pages"]:
        raise ValueError("Prepared page count exceeds the configured limit")
    with ExitStack() as stack, pymupdf.open() as result:
        sources, offset, image_pixels = [], 0, 0
        for _ in range(options["source_count"]):
            length = int.from_bytes(raw[offset : offset + 4], "big")
            if not 0 < length <= options["max_bytes"] or offset + 4 + length > len(raw):
                raise ValueError("Invalid source length")
            content = raw[offset + 4 : offset + 4 + length]
            source_options = {**options, "source_type": source_mime(content)}
            if source_options["source_type"] in {"image/png", "image/jpeg"}:
                width, height = image_dimensions(content, source_options["source_type"])
                image_pixels += width * height
                if image_pixels > options["preparation_max_image_pixels"]:
                    raise ValueError("Combined image pixels exceed the preparation limit")
            document = stack.enter_context(open_source(content, source_options))
            validate_document(document, options)
            sources.append(document)
            offset += 4 + length
        if offset != len(raw):
            raise ValueError("Unexpected source data")
        for item in pages:
            source = sources[item["source"]]
            number, rotation = item["page"] - 1, item["rotation"]
            if not 0 <= number < source.page_count or rotation not in {0, 90, 180, 270}:
                raise ValueError("Invalid preparation page or rotation")
            # Preserve visible annotations and form fields; external links are not needed.
            result.insert_pdf(source, from_page=number, to_page=number, links=False)
            result[-1].set_rotation((source[number].rotation + rotation) % 360)
        output = result.tobytes(garbage=4, deflate=True)
        if len(output) > options["max_bytes"]:
            raise ValueError("Prepared PDF exceeds the upload limit; use fewer or smaller pages")
        sys.stdout.buffer.write(output)


def main():
    options = json.loads(sys.argv[1])
    timeout = options["timeout"]
    resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout + 1))
    # macOS does not reliably support RLIMIT_AS; the timeout/text/pixel caps still apply.
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    limit = (
        options["preparation_max_bytes"] if options["mode"] == "prepare" else options["max_bytes"]
    )
    raw = sys.stdin.buffer.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Document exceeds the upload size limit")
    if options["mode"] == "prepare":
        prepare(raw, options)
        return
    with open_source(raw, options) as document:
        validate_document(document, options)
        if options["mode"] == "recognition":
            from backend.app.services.recognition_images import render

            if not 1 <= options["page"] <= document.page_count:
                raise ValueError("Page not found")
            sys.stdout.write(
                json.dumps(
                    render(
                        document[options["page"] - 1],
                        bbox=options.get("bbox"),
                        dpi=options["dpi"],
                        max_pixels=options["max_pixels"],
                    )
                )
            )
            return
        if options["mode"] == "extract":
            result = extract(document, options["max_chars"])
            if options.get("source_type") == DOCX_MIME:
                result["extractor"] = "docx-text-reflow-v1"
                result["flags"] = sorted(set(result["flags"] + ["DOCX_LAYOUT_REVIEW_REQUIRED"]))
                for page in result["pages"]:
                    page["flags"] = sorted(set(page["flags"] + ["DOCX_LAYOUT_REVIEW_REQUIRED"]))
            elif options.get("source_type") == "text/plain":
                result["source_mime"] = "text/plain"
                result["extractor"] = "plain-text-reflow-v1"
            elif options.get("source_type", "application/pdf") != "application/pdf":
                result["extractor"] = "pymupdf-image-v1"
                result["flags"] = sorted(
                    set(result["flags"] + ["IMAGE_SOURCE", "CHECK_IMAGE_ORIENTATION"])
                )
                result["pages"][0]["flags"] = result["flags"]
            sys.stdout.write(json.dumps(result))
        else:
            number = options["page"]
            if not 1 <= number <= document.page_count:
                raise ValueError("Page not found")
            page = document[number - 1]
            area = page.rect.width * page.rect.height
            if not math.isfinite(area) or area <= 0:
                raise ValueError("Invalid page geometry")
            clip = page.rect
            if options["mode"] == "crop":
                x0, y0, x1, y1 = options["bbox"]
                if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
                    raise ValueError("Invalid crop bounds")
                clip = pymupdf.Rect(
                    x0 * page.rect.width,
                    y0 * page.rect.height,
                    x1 * page.rect.width,
                    y1 * page.rect.height,
                )
                scale = min(
                    3.0,
                    4096 / max(clip.width, clip.height),
                    math.sqrt(options["max_pixels"] / (clip.width * clip.height)),
                )
            else:
                scale = min(1.5, math.sqrt(options["max_pixels"] / area))
            pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
            if pixmap.width * pixmap.height > options["max_pixels"] * 1.01:
                raise ValueError("Preview exceeds pixel limit")
            png = pixmap.tobytes("png")
            if options["mode"] == "crop":
                if min(pixmap.width, pixmap.height) < 8:
                    raise ValueError("Select a larger answer region")
                if len(png) > 8 * 1024 * 1024:
                    raise ValueError("Region image exceeds the size limit")
                sys.stdout.write(
                    json.dumps(
                        {
                            "png": base64.b64encode(png).decode(),
                            "width": pixmap.width,
                            "height": pixmap.height,
                            "sha256": hashlib.sha256(png).hexdigest(),
                            "renderer": "pymupdf-crop-v1",
                            "page": number,
                            "bbox": options["bbox"],
                        }
                    )
                )
            else:
                sys.stdout.buffer.write(png)


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.stdout.write(json.dumps({"error": str(exc)}))
        sys.exit(2)
    except Exception:
        sys.stdout.write(json.dumps({"error": "Document could not be parsed; export a fresh file"}))
        sys.exit(2)
