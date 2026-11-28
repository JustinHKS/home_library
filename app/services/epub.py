"""Read metadata and the cover from an EPUB file.

An EPUB is a zip: META-INF/container.xml points at the OPF package file, whose <metadata>
holds Dublin Core fields (dc:title, dc:creator, dc:identifier, …) and whose <manifest>
lists the files, including the cover image.

Uploads are untrusted, so:
- XML is parsed with defusedxml (no entity expansion / external entities, i.e. no
  "billion laughs" or XXE).
- The zip is checked before anything is read: entry count, total uncompressed size and the
  size of each file we read are capped (zip bombs).
- Nothing is ever extracted to disk; paths inside the zip are only used as lookup keys.
"""

import posixpath
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from io import BytesIO
from urllib.parse import unquote
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from app.errors import UserError
from app.services.isbn import to_isbn13

MAX_ENTRIES = 10_000
MAX_TOTAL_UNCOMPRESSED = 500 * 1024 * 1024
MAX_XML_BYTES = 5 * 1024 * 1024
MAX_COVER_BYTES = 15 * 1024 * 1024

NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
}
_TAGS = re.compile(r"<[^>]+>")
_YEAR = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b")


class EpubError(UserError):
    """The file isn't a usable EPUB (message is safe to show)."""


@dataclass
class EpubMeta:
    title: str
    authors: list[str] = field(default_factory=list)
    publisher: str | None = None
    year: int | None = None
    isbn13: str | None = None
    language: str | None = None
    subjects: list[str] = field(default_factory=list)
    description: str = ""
    cover: bytes | None = None


def _read(zf: zipfile.ZipFile, name: str, limit: int) -> bytes:
    try:
        info = zf.getinfo(name)
    except KeyError:
        raise EpubError(f"The EPUB is missing {name}.") from None
    if info.file_size > limit:
        raise EpubError("The EPUB contains a file that is too large.")
    try:
        with zf.open(info) as fh:
            data = fh.read(limit + 1)  # don't trust the header's size alone
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, OSError):
        # Corrupt data / bad CRC, encrypted entries, or an unsupported compression method.
        raise EpubError("The EPUB is damaged or encrypted and can't be read.") from None
    if len(data) > limit:
        raise EpubError("The EPUB contains a file that is too large.")
    return data


def _xml(data: bytes) -> Element:
    try:
        root: Element = ElementTree.fromstring(data)
    except (ElementTree.ParseError, DefusedXmlException, ValueError):
        raise EpubError("The EPUB's metadata isn't valid XML.") from None
    return root


def _texts(metadata: Element, tag: str) -> list[str]:
    values = []
    for el in metadata.findall(f"dc:{tag}", NS):
        text = " ".join("".join(el.itertext()).split())
        if text:
            values.append(text)
    return values


def _first(values: list[str]) -> str | None:
    return values[0] if values else None


def _clean_description(raw: str) -> str:
    import html

    return " ".join(html.unescape(_TAGS.sub(" ", raw)).split())[:5000]


def _find_isbn(metadata: Element) -> str | None:
    for el in metadata.findall("dc:identifier", NS):
        text = "".join(el.itertext()).strip()
        scheme = " ".join(v for k, v in el.attrib.items() if k.endswith("scheme")).lower()
        if "isbn" in scheme or "isbn" in text.lower() or re.fullmatch(r"[\d\-\sXx]{10,17}", text):
            candidate = re.sub(r"(?i)^(urn:)?isbn:?", "", text).strip()
            if isbn := to_isbn13(candidate):
                return isbn
    return None


def _cover_href(opf: Element) -> str | None:
    manifest = opf.find("opf:manifest", NS)
    if manifest is None:
        return None
    items = manifest.findall("opf:item", NS)
    # EPUB 3: <item properties="cover-image">
    for item in items:
        if "cover-image" in (item.get("properties") or "").split():
            return item.get("href")
    # EPUB 2: <meta name="cover" content="<item id>">
    metadata = opf.find("opf:metadata", NS)
    if metadata is not None:
        for meta in metadata.iter():
            if meta.tag.endswith("meta") and meta.get("name") == "cover":
                cover_id = meta.get("content")
                for item in items:
                    if item.get("id") == cover_id:
                        return item.get("href")
    # Fallback: an image whose id or file name says "cover".
    for item in items:
        media = item.get("media-type") or ""
        ident = f"{item.get('id', '')} {item.get('href', '')}".lower()
        if media.startswith("image/") and "cover" in ident:
            return item.get("href")
    return None


def parse_epub(data: bytes) -> EpubMeta:
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError, EOFError):
        raise EpubError("That file isn't an EPUB (it isn't a zip archive).") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise EpubError("The EPUB has too many files inside it.")
        if sum(i.file_size for i in infos) > MAX_TOTAL_UNCOMPRESSED:
            raise EpubError("The EPUB is too large once unpacked.")

        container = _xml(_read(zf, "META-INF/container.xml", MAX_XML_BYTES))
        rootfile = container.find(".//c:rootfile", NS)
        opf_path = rootfile.get("full-path") if rootfile is not None else None
        if not opf_path:
            raise EpubError("The EPUB doesn't say where its metadata is.")
        opf = _xml(_read(zf, opf_path, MAX_XML_BYTES))
        metadata = opf.find("opf:metadata", NS)
        if metadata is None:
            raise EpubError("The EPUB has no metadata section.")

        titles = _texts(metadata, "title")
        dates = _texts(metadata, "date")
        year_match = _YEAR.search(dates[0]) if dates else None
        descriptions = _texts(metadata, "description")
        meta = EpubMeta(
            title=titles[0][:500] if titles else "",
            authors=_texts(metadata, "creator")[:10],
            publisher=_first(_texts(metadata, "publisher")),
            year=int(year_match.group(1)) if year_match else None,
            isbn13=_find_isbn(metadata),
            language=_first(_texts(metadata, "language")),
            subjects=_texts(metadata, "subject")[:60],
            description=_clean_description(descriptions[0]) if descriptions else "",
        )

        if href := _cover_href(opf):
            base = posixpath.dirname(opf_path)
            cover_path = posixpath.normpath(posixpath.join(base, unquote(href)))
            try:
                meta.cover = _read(zf, cover_path, MAX_COVER_BYTES)
            except EpubError:
                meta.cover = None  # a missing/odd cover shouldn't reject the book
        return meta
