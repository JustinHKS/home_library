"""Build small EPUB files in memory for tests."""

import io
import zipfile

from tests.conftest import make_image

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="{opf}" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""


def make_opf(
    title: str = "The Left Hand of Darkness",
    creators: tuple[str, ...] = ("Ursula K. Le Guin",),
    identifier: str = "urn:isbn:9780441478125",
    cover_style: str = "epub3",  # "epub3", "epub2", "filename" or "none"
    extra_meta: str = "",
) -> str:
    dc_creators = "".join(f"<dc:creator>{c}</dc:creator>" for c in creators)
    cover_meta = '<meta name="cover" content="cover-img"/>' if cover_style == "epub2" else ""
    props = ' properties="cover-image"' if cover_style == "epub3" else ""
    cover_id = "cover-img" if cover_style != "filename" else "img1"
    cover_item = (
        f'<item id="{cover_id}" href="images/cover.jpg" media-type="image/jpeg"{props}/>'
        if cover_style != "none"
        else ""
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>{title}</dc:title>{dc_creators}
    <dc:identifier id="id">{identifier}</dc:identifier>
    <dc:publisher>Ace Books</dc:publisher>
    <dc:date>1969-03-01</dc:date>
    <dc:language>en</dc:language>
    <dc:subject>Science fiction</dc:subject><dc:subject>Gender</dc:subject>
    <dc:description>&lt;p&gt;A lone human &lt;b&gt;envoy&lt;/b&gt; on a frozen world.&lt;/p&gt;
    </dc:description>
    {cover_meta}{extra_meta}
  </metadata>
  <manifest>
    <item id="text" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
    {cover_item}
  </manifest>
</package>"""


def make_epub(
    opf: str | None = None, opf_path: str = "OEBPS/content.opf", cover: bool = True
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", CONTAINER.format(opf=opf_path))
        zf.writestr(opf_path, opf if opf is not None else make_opf())
        zf.writestr("OEBPS/text/ch1.xhtml", "<html><body><p>Chapter 1</p></body></html>")
        if cover:
            zf.writestr("OEBPS/images/cover.jpg", make_image(400, 600))
    return buffer.getvalue()
