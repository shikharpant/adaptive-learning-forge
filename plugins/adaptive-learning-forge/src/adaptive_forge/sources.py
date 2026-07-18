from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath
from xml.etree import ElementTree

from lxml import html


MAX_ARCHIVE_MEMBERS = 10_000
MAX_ARCHIVE_MEMBER_BYTES = 25 * 1024 * 1024
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024


@dataclass(frozen=True)
class ParsedSource:
    title: str
    text: str
    headings: tuple[str, ...]
    objectives: tuple[str, ...]
    items: tuple[dict, ...]
    evidence_blocks: tuple[dict, ...]


class SourceParser:
    """Deterministic adapters for the v1 document formats."""

    def parse(self, path: str | Path) -> ParsedSource:
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix in {".md", ".markdown", ".txt"}:
            raw = path.read_text(encoding="utf-8")
            headings = tuple(re.sub(r"^#+\s*", "", line).strip() for line in raw.splitlines()
                             if re.match(r"^#+\s+", line))
            locators = tuple(f"lines:{index}" for index, _ in enumerate(raw.splitlines(), 1))
            return self._from_text(path, raw, headings, line_locators=locators)
        if suffix in {".html", ".htm", ".xhtml"}:
            document = html.fromstring(path.read_bytes())
            return self._from_html_document(path, document, locator_prefix="xpath:")
        if suffix in {".epub", ".docx"}:
            return self._from_zip_xml(path)
        if suffix == ".pdf":
            try:
                import pypdf
            except ImportError as exc:
                raise ValueError("PDF adapter requires the optional pypdf dependency") from exc
            reader = pypdf.PdfReader(str(path))
            lines, locators = [], []
            for page_number, page in enumerate(reader.pages, 1):
                for line_number, line in enumerate((page.extract_text() or "").splitlines(), 1):
                    lines.append(line); locators.append(f"pdf:page:{page_number}:line:{line_number}")
            text = "\n".join(lines)
            if len(text.strip()) < 100:
                raise ValueError("PDF appears scanned or contains insufficient extractable text")
            return self._from_text(path, text, (), line_locators=tuple(locators))
        raise ValueError(f"unsupported source format: {suffix or '<none>'}")

    def _from_zip_xml(self, path: Path) -> ParsedSource:
        fragments, locators, headings = [], [], []
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if (len(infos) > MAX_ARCHIVE_MEMBERS
                    or sum(info.file_size for info in infos) > MAX_ARCHIVE_UNCOMPRESSED_BYTES):
                raise ValueError("document archive exceeds safe expansion limits")
            if len({info.filename for info in infos}) != len(infos):
                raise ValueError("document archive contains duplicate member names")
            for info in infos:
                self._validate_archive_member(info)
            if path.suffix.lower() == ".docx":
                names = [name for name in ("word/document.xml", "word/footnotes.xml", "word/endnotes.xml")
                         if name in archive.namelist()]
            else:
                names = self._epub_spine(archive)
            for name in names:
                try:
                    payload = self._safe_archive_read(archive, name)
                    root = ElementTree.fromstring(payload)
                except (KeyError, ElementTree.ParseError):
                    continue
                if path.suffix.lower() == ".docx":
                    paragraphs = [node for node in root.iter() if node.tag.endswith("}p")]
                    for paragraph_number, paragraph in enumerate(paragraphs, 1):
                        text = " ".join(value.strip() for value in paragraph.itertext() if value.strip())
                        if text:
                            fragments.append(text)
                            locators.append(f"docx:{name}:paragraph:{paragraph_number}")
                else:
                    try:
                        document = html.fromstring(payload)
                    except (ValueError, TypeError):
                        continue
                    tree = document.getroottree()
                    for node in document.xpath("//h1|//h2|//h3|//h4|//h5|//h6|//p|//li"):
                        text = " ".join(value.strip() for value in node.itertext() if value.strip())
                        if not text:
                            continue
                        fragments.append(text)
                        locators.append(f"epub:{name}#xpath:{tree.getpath(node)}")
                        if str(node.tag).lower() in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                            headings.append(text)
        if not fragments:
            raise ValueError("archive contains no readable document XML")
        return self._from_text(path, "\n".join(fragments), tuple(headings),
                               line_locators=tuple(locators))

    @staticmethod
    def _from_html_document(path: Path, document, *, locator_prefix: str) -> ParsedSource:
        lines, locators, headings = [], [], []
        tree = document.getroottree()
        for node in document.xpath("//h1|//h2|//h3|//h4|//h5|//h6|//p|//li"):
            text = " ".join(value.strip() for value in node.itertext() if value.strip())
            if not text:
                continue
            lines.append(text); locators.append(f"{locator_prefix}{tree.getpath(node)}")
            if str(node.tag).lower() in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                headings.append(text)
        if not lines:
            raise ValueError("HTML contains no readable instructional elements")
        return SourceParser._from_text(path, "\n".join(lines), tuple(headings),
                                       line_locators=tuple(locators))

    @staticmethod
    def _validate_archive_member(info: zipfile.ZipInfo) -> None:
        pure = PurePosixPath(info.filename)
        if (not info.filename or pure.is_absolute() or ".." in pure.parts
                or "\\" in info.filename or "\x00" in info.filename):
            raise ValueError("document archive contains an unsafe member path")
        if info.flag_bits & 0x1:
            raise ValueError("encrypted document archives are unsupported")
        if info.file_size > MAX_ARCHIVE_MEMBER_BYTES:
            raise ValueError("document archive member exceeds safe expansion limit")

    @classmethod
    def _safe_archive_read(cls, archive: zipfile.ZipFile, name: str) -> bytes:
        info = archive.getinfo(name)
        cls._validate_archive_member(info)
        payload = archive.read(info)
        if len(payload) != info.file_size:
            raise ValueError("document archive member size mismatch")
        return payload

    @classmethod
    def _epub_spine(cls, archive: zipfile.ZipFile) -> list[str]:
        try:
            container = ElementTree.fromstring(cls._safe_archive_read(
                archive, "META-INF/container.xml"))
            rootfile = next(node.attrib["full-path"] for node in container.iter()
                            if node.tag.endswith("rootfile"))
            root_pure = PurePosixPath(rootfile)
            if root_pure.is_absolute() or ".." in root_pure.parts or "\\" in rootfile:
                raise ValueError("EPUB rootfile path is unsafe")
            opf = ElementTree.fromstring(cls._safe_archive_read(archive, rootfile))
            manifest = {node.attrib["id"]: node.attrib["href"] for node in opf.iter()
                        if node.tag.endswith("item") and "id" in node.attrib and "href" in node.attrib}
            prefix = str(Path(rootfile).parent)
            names = []
            for node in opf.iter():
                if node.tag.endswith("itemref") and node.attrib.get("idref") in manifest:
                    name = str((Path(prefix) / manifest[node.attrib["idref"]]).as_posix())
                    if name in archive.namelist(): names.append(name)
            if names: return names
        except (KeyError, StopIteration, ElementTree.ParseError):
            pass
        return sorted(name for name in archive.namelist()
                      if name.lower().endswith((".xhtml", ".html", ".xml"))
                      and not name.upper().startswith("META-INF/"))

    @staticmethod
    def _from_text(path: Path, text: str, headings: tuple[str, ...],
                   *, line_locators: tuple[str, ...] | None = None) -> ParsedSource:
        objectives = [match.strip() for match in re.findall(
            r"(?im)^\s*(?:objective|learning objective|learning goal)\s*:\s*(.+)$", text
        )]
        lines = text.splitlines()
        in_objectives = False
        for line in lines:
            directive = re.match(r"^:{3,}\s*([a-z_-]+)?\s*$", line.strip(), re.I)
            if directive:
                name = (directive.group(1) or "").lower()
                if in_objectives and name != "objectives":
                    in_objectives = False
                elif name == "objectives":
                    in_objectives = True
                continue
            if in_objectives:
                bullet = re.match(r"^\s*[-*]\s+(.+?)\s*$", line)
                if bullet: objectives.append(bullet.group(1).strip())
        questions = re.findall(r"(?im)^\s*(?:question|q)\s*:\s*(.+)$", text)
        answers = re.findall(r"(?im)^\s*(?:answer|a)\s*:\s*(.+)$", text)
        items = tuple({"prompt": question.strip(), "expected_answer": answers[index].strip() if index < len(answers) else None}
                      for index, question in enumerate(questions))
        blocks = SourceParser._blocks(text, line_locators=line_locators)
        return ParsedSource(
            title=headings[0] if headings else path.stem.replace("-", " ").title(),
            text=text, headings=headings, objectives=tuple(dict.fromkeys(objectives)), items=items,
            evidence_blocks=blocks,
        )

    @staticmethod
    def _blocks(text: str, *, maximum_chars: int = 2400,
                line_locators: tuple[str, ...] | None = None) -> tuple[dict, ...]:
        """Create deterministic, locator-bearing semantic blocks without a model."""
        lines = text.splitlines()
        blocks: list[dict] = []
        start = 0
        buffer: list[str] = []
        heading = "document"

        def locator_for(first: int, last: int) -> str:
            if line_locators and first < len(line_locators):
                start_locator = line_locators[first]
                end_locator = line_locators[min(last - 1, len(line_locators) - 1)]
                return start_locator if start_locator == end_locator else f"{start_locator}..{end_locator}"
            return f"lines:{first + 1}-{last}"

        def flush(end: int) -> None:
            nonlocal start, buffer
            excerpt = "\n".join(buffer).strip()
            if excerpt:
                blocks.append({
                    "locator": locator_for(start, end),
                    "heading": heading,
                    "excerpt": excerpt,
                })
            buffer = []

        for index, line in enumerate(lines):
            heading_match = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
            if len(line) > maximum_chars:
                if buffer:
                    flush(index)
                for offset in range(0, len(line), maximum_chars):
                    excerpt = line[offset:offset + maximum_chars].strip()
                    if excerpt:
                        blocks.append({"locator": locator_for(index, index + 1),
                                       "heading": heading, "excerpt": excerpt})
                start = index + 1
                continue
            projected = len("\n".join(buffer + [line]))
            if buffer and (heading_match or projected > maximum_chars):
                flush(index)
                start = index
            if heading_match:
                heading = heading_match.group(1).strip()
            if not buffer:
                start = index
            buffer.append(line)
        flush(len(lines))
        if not blocks and text.strip():
            blocks.append({"locator": "lines:1-1", "heading": "document", "excerpt": text.strip()})
        return tuple(blocks)
