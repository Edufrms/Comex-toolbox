"""Regression tests using generated PDF fixtures; never contacts live services."""
from io import BytesIO
from pathlib import Path
import asyncio
import sys

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend


def pdf_fixture(*lines):
    """Minimal valid PDF with an embedded Helvetica text stream."""
    commands = [b"BT /F1 12 Tf 50 750 Td"]
    for i, line in enumerate(lines):
        if i:
            commands.append(b"0 -20 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(("(" + escaped + ") Tj").encode("ascii"))
    commands.append(b"ET")
    stream = b"\n".join(commands)
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    content = b"%PDF-1.4\n"
    offsets = [0]
    for i, obj in enumerate(objs, 1):
        offsets.append(len(content))
        content += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(content)
    content += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    for offset in offsets[1:]:
        content += f"{offset:010d} 00000 n \n".encode()
    content += f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return content


def workbook(response):
    assert response.status_code == 200
    assert response.headers["content-disposition"] == "attachment; filename=contactos.xlsx"
    return load_workbook(BytesIO(response.content), data_only=False)["Contactos"]


def test_two_pdfs_and_source_column():
    first = pdf_fixture("Alpha Example 600123456 alpha@example.com Madrid")
    second = pdf_fixture("Beta Example 611222333 beta@example.com Burgos")
    with TestClient(backend.app) as client:
        response = client.post("/api/convert", files=[
            ("files", ("one.pdf", first, "application/pdf")),
            ("files", ("two.pdf", second, "application/pdf")),
        ])
    sheet = workbook(response)
    assert [cell.value for cell in sheet[1]] == ["Nombre", "Telefono", "Correos", "Web", "Direccion", "Fuente"]
    assert {row[2] for row in sheet.iter_rows(min_row=2, values_only=True)} == {"alpha@example.com", "beta@example.com"}
    assert {row[5] for row in sheet.iter_rows(min_row=2, values_only=True)} == {"one.pdf", "two.pdf"}


def test_only_with_email_filter():
    fixture = pdf_fixture("Alpha Example 600123456 alpha@example.com Madrid", "Beta Example 611222333 Burgos")
    with TestClient(backend.app) as client:
        response = client.post("/api/convert?only_with_email=true", files=[
            ("files", ("contacts.pdf", fixture, "application/pdf")),
        ])
    sheet = workbook(response)
    assert sheet.max_row == 2
    assert sheet["C2"].value == "alpha@example.com"


def test_formula_like_text_is_literal():
    fixture = pdf_fixture("=TRUE() 600123456 alpha@example.com Madrid")
    with TestClient(backend.app) as client:
        response = client.post("/api/convert", files=[
            ("files", ("contacts.pdf", fixture, "application/pdf")),
        ])
    sheet = workbook(response)
    assert sheet["A2"].value == "=TRUE()"
    assert sheet["A2"].data_type == "s"


class SyntheticUpload:
    filename = "sample.pdf"

    def __init__(self, total_bytes, reported_size):
        self.total_bytes = total_bytes
        self.size = reported_size
        self.read_calls = []

    async def read(self, size=-1):
        self.read_calls.append(size)
        return b"x" * (self.total_bytes if size < 0 else min(size, self.total_bytes))


def call_convert(upload):
    return asyncio.run(backend.convert([upload], True, False, False))


def test_known_oversize_not_read_or_parsed(monkeypatch):
    monkeypatch.setattr(backend, "MAX_MB", 1)
    monkeypatch.setattr(backend, "read_pdf_text", lambda _: pytest.fail("oversize file parsed"))
    upload = SyntheticUpload(2 * 1024 * 1024, 2 * 1024 * 1024)
    response = call_convert(upload)
    assert response.status_code == 413
    assert upload.read_calls == []


def test_unknown_size_bounded_read(monkeypatch):
    monkeypatch.setattr(backend, "MAX_MB", 1)
    monkeypatch.setattr(backend, "read_pdf_text", lambda _: pytest.fail("oversize file parsed"))
    upload = SyntheticUpload(2 * 1024 * 1024, None)
    response = call_convert(upload)
    assert response.status_code == 413
    assert upload.read_calls == [1024 * 1024 + 1]


def test_non_pdf_returns_400():
    with TestClient(backend.app) as client:
        response = client.post("/api/convert", files=[("files", ("contacts.txt", b"sample", "text/plain"))])
    assert response.status_code == 400


def test_exact_limit_is_passed_to_parser(monkeypatch):
    monkeypatch.setattr(backend, "MAX_MB", 1)
    seen = []

    def no_text(data):
        seen.append(len(data))
        return ""

    monkeypatch.setattr(backend, "read_pdf_text", no_text)
    upload = SyntheticUpload(1024 * 1024, 1024 * 1024)
    response = call_convert(upload)
    assert response.status_code == 422  # no text, not an oversized file
    assert seen == [1024 * 1024]
    assert upload.read_calls == [1024 * 1024 + 1]


def test_empty_filename_returns_400():
    upload = SyntheticUpload(10, 10)
    upload.filename = None
    response = call_convert(upload)
    assert response.status_code == 400
    assert upload.read_calls == []


def test_oversized_multipart_rejected(monkeypatch):
    monkeypatch.setattr(backend, "MAX_MB", 1)
    monkeypatch.setattr(backend, "read_pdf_text", lambda _: pytest.fail("oversize file parsed"))
    with TestClient(backend.app) as client:
        response = client.post("/api/convert", files=[
            ("files", ("oversize.pdf", b"x" * (1024 * 1024 + 1), "application/pdf")),
        ])
    assert response.status_code == 413
