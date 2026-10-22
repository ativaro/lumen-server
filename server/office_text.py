"""Bounded Office text extraction from pinned streams; no execution or external links."""

from pathlib import PurePosixPath
import re
import zipfile
from xml.etree import ElementTree as ET

EXTENSIONS = {".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm"}


def iter_text(stream, suffix):
    with zipfile.ZipFile(stream) as archive:

        def tag(element):
            return element.tag.rsplit("}", 1)[-1]

        class XMLSource:
            def __init__(self, source):
                self.source, self.tail = source, b""

            def read(self, size):
                data = self.source.read(min(size, 65536))
                declarations = self.tail + data.replace(b"\x00", b"").lower()
                if b"<!doctype" in declarations or b"<!entity" in declarations:
                    raise ValueError("Office XML entity declarations are not supported.")
                self.tail = declarations[-32:]
                return data

        def xml(name):
            with archive.open(name) as source:
                return ET.parse(XMLSource(source)).getroot()

        def elements(name, wanted):
            # Release completed rows/paragraphs instead of retaining whole XML parts.
            with archive.open(name) as source:
                stack = []
                retained = 0
                for event, element in ET.iterparse(XMLSource(source), events=("start", "end")):
                    match = tag(element) == wanted
                    if event == "start":
                        stack.append(element)
                        retained += match
                    else:
                        if match:
                            yield element
                            retained -= 1
                        stack.pop()
                        if not retained:
                            element.clear()
                            if stack:
                                stack[-1].remove(element)

        def relationships(name, folder):
            result = {}
            for row in xml(name):
                if row.get("TargetMode") == "External":
                    continue
                target = row.get("Target", "")
                path = (
                    PurePosixPath(target.lstrip("/"))
                    if target.startswith("/")
                    else PurePosixPath(folder) / target
                )
                if ".." not in path.parts:
                    result[row.get("Id")] = str(path)
            return result

        def rid(element):
            return element.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")

        if suffix in {".pptx", ".pptm"}:
            names = sorted(
                (name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)),
                key=lambda name: int(re.search(r"(\d+)\.xml$", name)[1]),
            )
            if "ppt/presentation.xml" in archive.namelist():
                links = relationships("ppt/_rels/presentation.xml.rels", "ppt")
                # Section lists repeat numeric slide IDs without relationship IDs.
                names = [
                    links[rid(row)]
                    for group in xml("ppt/presentation.xml")
                    if tag(group) == "sldIdLst"
                    for row in group
                    if tag(row) == "sldId"
                ]
            for index, name in enumerate(names, 1):
                for paragraph in elements(name, "p"):
                    value = " ".join(node.text or "" for node in paragraph.iter() if tag(node) == "t")
                    if value.strip():
                        yield f"Slide {index}\n{value}\n"
        elif suffix in {".xlsx", ".xlsm"}:
            strings = []
            if "xl/sharedStrings.xml" in archive.namelist():
                strings = [
                    "".join(node.text or "" for node in row.iter() if tag(node) == "t")
                    for row in elements("xl/sharedStrings.xml", "si")
                ]
            links = relationships("xl/_rels/workbook.xml.rels", "xl")
            for sheet in xml("xl/workbook.xml").iter():
                if tag(sheet) != "sheet":
                    continue
                for cell in elements(links[rid(sheet)], "c"):
                    values = [node.text or "" for node in cell.iter() if tag(node) in {"v", "t"}]
                    value = " ".join(values)
                    if cell.get("t") == "s" and values:
                        if int(values[0]) < 0:
                            raise ValueError("Invalid shared string index.")
                        value = strings[int(values[0])]
                    # Cached values only: formulas and workbook links are never evaluated.
                    if not value:
                        formulas = [node.text or "" for node in cell if tag(node) == "f"]
                        if formulas:
                            value = "[formula; no saved value] " + " ".join(formulas)
                    if value:
                        yield sheet.get("name", "") + "!" + cell.get("r", "?") + ": " + value + "\n"
        else:
            for name in ["word/document.xml", "word/footnotes.xml", "word/endnotes.xml"]:
                if name not in archive.namelist():
                    continue
                for index, paragraph in enumerate(elements(name, "p"), 1):
                    value = "".join(node.text or "" for node in paragraph.iter() if tag(node) == "t")
                    if value.strip():
                        yield f"{name} · Paragraph {index}: {value}\n"


def extract(stream, suffix, limit):
    output = []
    used = 0
    for value in iter_text(stream, suffix):
        if used + len(value) > limit:
            output.append(value[: max(0, limit - used)])
            return "".join(output).rstrip("\n"), True
        output.append(value)
        used += len(value)
    return "".join(output).rstrip("\n"), False
