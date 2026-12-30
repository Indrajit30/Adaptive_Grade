"""Bounded, text-only DOCX rendering inside the existing document subprocess."""

import io
import re
import stat
import unicodedata
import zipfile
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

import pymupdf

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
EXPORT = " Export the document as PDF to preserve its full content."
UNSUPPORTED = {
    "drawing",
    "pict",
    "object",
    "sym",
    "fldSimple",
    "fldChar",
    "instrText",
    "delText",
    "ins",
    "del",
    "moveFrom",
    "moveTo",
    "altChunk",
    "txbxContent",
    "sdt",
    "vanish",
    "webHidden",
    "numPr",
    "vMerge",
    "hMerge",
    "gridSpan",
    "customXml",
    "subDoc",
    "strike",
    "dstrike",
    "vertAlign",
    "ptab",
    "pgNum",
    "AlternateContent",
    "headerReference",
    "footerReference",
    "footnoteReference",
    "endnoteReference",
    "commentReference",
}


def fail(message):
    raise ValueError(message + EXPORT)


def xml(raw):
    try:
        value = raw.decode("utf-8-sig")
        if re.search(r"<!\s*(DOCTYPE|ENTITY)", value, re.IGNORECASE):
            fail("DOCX entity/DTD declarations are unsupported.")
        tree = ET.fromstring(value)
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("DOCX contains invalid or unsupported XML." + EXPORT) from exc
    stack, count = [(tree, 0)], 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if depth > 64 or count > 100000:
            fail("DOCX XML complexity exceeds the limit.")
        stack.extend((child, depth + 1) for child in node)
    return tree


def read_body(raw, options):
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid DOCX archive." + EXPORT) from exc
    with archive:
        infos = archive.infolist()
        if (
            len(infos) > 1000
            or sum(i.file_size for i in infos) > options["docx_max_uncompressed_bytes"]
        ):
            fail("DOCX archive exceeds the expansion limit.")
        names, trees = set(), {}
        for info in infos:
            name = info.filename
            path = PurePosixPath(name)
            if (
                name.casefold() in names
                or path.is_absolute()
                or ".." in path.parts
                or "\\" in name
                or "\x00" in name
                or info.flag_bits & 1
                or stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK
            ):
                fail("DOCX has unsafe, duplicate or encrypted archive entries.")
            names.add(name.casefold())
            if info.is_dir():
                continue
            if "vba" in name.casefold() or name.startswith(
                ("word/media/", "word/embeddings/", "word/activeX/")
            ):
                fail("DOCX images, embedded objects and macros need a PDF export.")
            if name.endswith((".xml", ".rels")):
                if info.file_size > 8 * 1024**2:
                    fail("A DOCX XML part exceeds the size limit.")
                tree = xml(archive.read(info))
                trees[name] = tree
                for element in tree.iter():
                    local = element.tag.split("}")[-1]
                    if name == "word/document.xml" and (
                        local in UNSUPPORTED or "officedocument/2006/math" in element.tag.lower()
                    ):
                        fail("DOCX contains unsupported layout, equations, fields or revisions.")
                    if name.endswith(".rels") and element.get("TargetMode") == "External":
                        if not element.get("Type", "").endswith("/hyperlink"):
                            fail("DOCX external content is unsupported.")
                if re.fullmatch(
                    r"word/(?:header\d*|footer\d*|footnotes|endnotes|comments)\.xml", name
                ):
                    if any((e.text or "").strip() for e in tree.iter(f"{{{W}}}t")):
                        fail("DOCX notes, comments, headers or footers contain additional text.")
        types = trees.get("[Content_Types].xml")
        relationships = trees.get("_rels/.rels")
        main = trees.get("word/document.xml")
        if types is None or relationships is None or main is None:
            fail("This archive is not a supported DOCX document.")
        if types.tag != f"{{{CT}}}Types" or not any(
            e.get("PartName") == "/word/document.xml" and e.get("ContentType") == DOCX_MAIN
            for e in types
        ):
            fail("DOCX main content type is unsupported.")
        if relationships.tag != f"{{{R}}}Relationships" or not any(
            e.get("Type", "").endswith("/officeDocument")
            and e.get("Target") in {"word/document.xml", "/word/document.xml"}
            and e.get("TargetMode", "Internal") == "Internal"
            for e in relationships
        ):
            fail("DOCX main relationship is invalid.")
        if main.tag != f"{{{W}}}document":
            fail("DOCX document namespace is unsupported.")
        body = main.find(f"{{{W}}}body")
        if body is None:
            fail("DOCX document body is missing.")
        # Office often ships unused equation/superscript styles and math settings.
        # Inspect only styles actually applied to this document, including inherited defaults.
        styles_tree = trees.get("word/styles.xml")
        styles = (
            {}
            if styles_tree is None
            else {
                style.get(f"{{{W}}}styleId"): style
                for style in styles_tree.findall(f"{{{W}}}style")
            }
        )
        selected = {
            e.get(f"{{{W}}}val")
            for e in body.iter()
            if e.tag in {f"{{{W}}}pStyle", f"{{{W}}}rStyle", f"{{{W}}}tblStyle"}
        }
        selected.update(
            identifier
            for identifier, style in styles.items()
            if style.get(f"{{{W}}}default") in {"1", "true", "on"}
        )
        pending, seen = [(identifier, 0) for identifier in selected], set()
        while pending:
            identifier, depth = pending.pop()
            if identifier in seen:
                continue
            if depth > 64 or identifier not in styles:
                fail("DOCX style references are invalid or too complex.")
            seen.add(identifier)
            style = styles[identifier]
            for element in style.iter():
                if element.tag.split("}")[-1] in UNSUPPORTED:
                    fail("An applied DOCX style has unsupported formatting.")
            parent = style.find(f"{{{W}}}basedOn")
            if parent is not None:
                pending.append((parent.get(f"{{{W}}}val"), depth + 1))
        if styles_tree is not None:
            defaults = styles_tree.find(f"{{{W}}}docDefaults")
            if defaults is not None and any(
                e.tag.split("}")[-1] in UNSUPPORTED for e in defaults.iter()
            ):
                fail("DOCX default formatting needs PDF export.")
        return body


def paragraph(element):
    result = []
    for node in element.iter():
        if node.tag == f"{{{W}}}t":
            result.append(node.text or "")
        elif node.tag == f"{{{W}}}tab":
            result.append("    ")
        elif node.tag == f"{{{W}}}br":
            result.append("\f" if node.get(f"{{{W}}}type") == "page" else "\n")
        elif node.tag == f"{{{W}}}cr":
            result.append("\n")
        elif node.tag == f"{{{W}}}noBreakHyphen":
            result.append("\u2011")
        elif node.tag == f"{{{W}}}softHyphen":
            result.append("\u00ad")
    return "".join(result)


def body_text(body, options):
    blocks = []
    for node in body:
        if node.tag == f"{{{W}}}p":
            blocks.append(paragraph(node))
        elif node.tag == f"{{{W}}}tbl":
            for row in node.findall(f"{{{W}}}tr"):
                cells = []
                for cell in row.findall(f"{{{W}}}tc"):
                    if cell.find(f"{{{W}}}tbl") is not None:
                        fail("Nested DOCX tables need a PDF export.")
                    cells.append(" / ".join(paragraph(p) for p in cell.findall(f"{{{W}}}p")))
                blocks.append(" | ".join(cells))
        elif node.tag != f"{{{W}}}sectPr":
            fail("DOCX body contains unsupported content.")
    text = "\n".join(blocks)
    if len(text) > options["max_chars"]:
        fail("DOCX text exceeds the configured limit.")
    if not text.strip():
        fail("DOCX contains no supported answer text.")
    return text


def render_docx(raw, options):
    text = body_text(read_body(raw, options), options)
    return render_text(text, options)


def render_text(text, options):
    if not text.strip() or len(text) > options["max_chars"]:
        raise ValueError("Text is empty or exceeds the configured limit")
    font = pymupdf.Font("cjk")
    widths = {}
    for character in set(text) - {"\n", "\f"}:
        if unicodedata.bidirectional(character) in {"R", "AL", "AN"} or not font.has_glyph(
            ord(character)
        ):
            fail("Text has characters requiring its original fonts or text shaping.")
        widths[character] = font.text_length(character, fontsize=11)
    # Deliberate reflow: page numbers/coordinates belong to this preview, not Word pagination.
    lines = []
    for logical in text.split("\n"):
        line, width = "", 0.0
        for token in re.findall(r"\f|[^\S\n\f]+|[^\s]+", logical):
            if token == "\f":
                lines.append(line)
                lines.append(None)
                line, width = "", 0.0
                continue
            size = sum(widths[c] for c in token)
            if line and width + size > 490:
                lines.append(line)
                line, width = "", 0.0
            for character in token:
                if line and width + widths[character] > 490:
                    lines.append(line)
                    line, width = "", 0.0
                line += character
                width += widths[character]
        lines.append(line)
    document, writer, y = pymupdf.open(), None, 0
    try:
        page = None
        for line in lines:
            if line is None or page is None or y > 785:
                if writer is not None:
                    writer.write_text(page)
                if document.page_count >= options["max_pages"]:
                    fail("Text preview page count exceeds the configured limit.")
                page = document.new_page(width=595, height=842)
                writer, y = pymupdf.TextWriter(page.rect), 56
                if line is None:
                    continue
            writer.append((50, y), line, font=font, fontsize=11)
            y += 16
        if writer is not None:
            writer.write_text(page)
        return document
    except Exception:
        document.close()
        raise
