"""read_file on a PDF: its text page by page, and a plain message for one that is scanned, damaged or locked."""
from __future__ import annotations

import asyncio

import pypdf
import pytest

from bot.agent_runtime import tools


def _pdf(pages: list[str]) -> bytes:
    """A small, valid PDF with one line of text on each page ("" = an empty page)."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        body = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET" if text else ""
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * i} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>")
        objs.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
    out, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    start = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(b"%010d 00000 n \n" % a for a in at)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()


@pytest.fixture
def read(tmp_path, temp_db):
    def go(data: bytes, **kw) -> str:
        (tmp_path / "a.pdf").write_bytes(data)
        return asyncio.run(tools.execute_tool("read_file", {"path": "a.pdf", **kw}, workspace=tmp_path))
    return go


def test_the_text_comes_back_page_by_page(read):
    out = read(_pdf(["Quarterly report", "Total 42 euros"]))
    assert out.index("[page 1]") < out.index("Quarterly report") < out.index("[page 2]") < out.index("Total 42 euros")
    assert "Total 42 euros" in read(_pdf(["Quarterly report", "Total 42 euros"]), offset=4, limit=3)


def test_a_long_pdf_says_how_much_is_left(read):
    out = read(_pdf([f"page text {i}" for i in range(53)]))
    assert "page text 49" in out and "page text 50" not in out and "3 more pages" in out


def test_scanned_damaged_and_locked_files_are_a_message_not_a_crash(read, tmp_path):
    assert "no text in it" in read(_pdf(["", ""]))
    assert "could not be read" in read(b"%PDF-1.4 nothing here")
    writer = pypdf.PdfWriter()
    writer.add_blank_page(100, 100)
    writer.encrypt("secret", algorithm="RC4-128")
    with open(tmp_path / "locked.pdf", "wb") as f:
        writer.write(f)
    assert "could not be read" in read((tmp_path / "locked.pdf").read_bytes())
