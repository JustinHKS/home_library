"""Build minimal PDF and MOBI files in memory for tests."""

import struct

from tests.conftest import make_image


def make_pdf(
    title: str = "Made to Stick",
    author: str = "Chip Heath; Dan Heath",
    text: str = "ISBN 978-1-4000-6428-1",
    keywords: str = "Marketing, Psychology",
) -> bytes:
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 450] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
    ]
    stream = f"BT /F1 14 Tf 20 400 Td ({text}) Tj ET"
    objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objs.append(f"<< /Title ({title}) /Author ({author}) /Keywords ({keywords}) "
                "/CreationDate (D:20080102000000) >>")  # fmt: skip
    out = "%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out.encode()))
        out += f"{i} 0 obj\n{body}\nendobj\n"
    xref = len(out.encode())
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n"
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += (
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    )
    return out.encode()


def make_mobi(title: str = "Influence", authors: tuple[str, ...] = ("Robert B. Cialdini",),
              isbn: str = "9780061899874", with_cover: bool = True) -> bytes:  # fmt: skip
    """A PalmDB/MOBI file: record 0 (PalmDOC + MOBI header + EXTH + title), a text record,
    and optionally an image record referenced by EXTH 201."""
    exth_records = [(100, a.encode()) for a in authors]
    exth_records += [(101, b"Harper Business"), (104, isbn.encode()), (105, b"Persuasion"),
                     (106, b"2009-12-01"), (103, b"<p>Why people say <b>yes</b>.</p>")]  # fmt: skip
    if with_cover:
        exth_records.append((201, struct.pack(">I", 0)))  # first image record + 0
    exth_body = b"".join(struct.pack(">II", k, len(v) + 8) + v for k, v in exth_records)
    exth = b"EXTH" + struct.pack(">II", 12 + len(exth_body), len(exth_records)) + exth_body

    mobi_header_len = 0xE8
    title_bytes = title.encode("utf-8")
    name_offset = 16 + mobi_header_len + len(exth)
    mobi = bytearray(mobi_header_len)
    mobi[0:4] = b"MOBI"
    struct.pack_into(">I", mobi, 4, mobi_header_len)
    struct.pack_into(">I", mobi, 8, 2)  # book
    struct.pack_into(">I", mobi, 12, 65001)  # UTF-8
    struct.pack_into(">I", mobi, 0x44, name_offset)
    struct.pack_into(">I", mobi, 0x48, len(title_bytes))
    struct.pack_into(">I", mobi, 0x5C, 2)  # first image record index
    struct.pack_into(">I", mobi, 0x70, 0x40)  # EXTH present
    palmdoc = struct.pack(">HHIHHHH", 1, 0, 100, 1, 4096, 0, 0)
    record0 = palmdoc + bytes(mobi) + exth + title_bytes + b"\0\0"
    records = [record0, b"Hello, reader." + b"\0" * 10]
    if with_cover:
        records.append(make_image(300, 450))

    count = len(records)
    header = bytearray(78)
    header[0 : len(title_bytes[:31])] = title_bytes[:31]
    header[60:68] = b"BOOKMOBI"
    struct.pack_into(">H", header, 76, count)
    offset = 78 + count * 8 + 2
    table = b""
    for i, rec in enumerate(records):
        table += struct.pack(">II", offset, i * 2)
        offset += len(rec)
    return bytes(header) + table + b"\0\0" + b"".join(records)
