"""Regression tests for the issues found in the 2026-12-05 pentest: unbounded uploads,
spoofed file types, Excel formula injection, NUL bytes in search and missing security
headers. Rejected uploads fail before anything is stored, so nothing needs cleanup."""
import io

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.api.deps import get_auth_context
from app.db.seed import seed_test_company_and_user
from app.db.session import SessionLocal
from app.services.auth_service import AuthContext
from app.services.document_service import MAX_UPLOAD_BYTES, _content_matches_type
from app.services.export_service import _set_text
from main import app

client = TestClient(app)


@pytest.fixture
def as_seed_user():
    with SessionLocal() as db:
        company, user = seed_test_company_and_user(db)
        auth = AuthContext(user_id=user.id, company_id=company.id, email=user.email)
    app.dependency_overrides[get_auth_context] = lambda: auth
    yield
    app.dependency_overrides.pop(get_auth_context, None)


def _upload(name, content, content_type):
    return client.post("/documents/upload", files={"file": (name, content, content_type)})


def test_upload_over_size_limit_is_rejected(as_seed_user):
    response = _upload("grande.pdf", b"%PDF-1.4\n" + b"0" * MAX_UPLOAD_BYTES, "application/pdf")
    assert response.status_code == 413


@pytest.mark.parametrize(
    "name,content,content_type",
    [
        ("xss.png", b"<html><script>alert(1)</script></html>", "image/png"),
        ("fake.pdf", b"MZ\x90\x00 windows executable", "application/pdf"),
        ("fake.jpg", b"%PDF-1.4 a pdf pretending to be a jpeg", "image/jpeg"),
        ("empty.pdf", b"", "application/pdf"),
    ],
)
def test_upload_with_content_not_matching_its_type_is_rejected(as_seed_user, name, content, content_type):
    response = _upload(name, content, content_type)
    assert response.status_code == 400


@pytest.mark.parametrize(
    "content,content_type",
    [
        (b"%PDF-1.7\n...", "application/pdf"),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n\x00\x00", "image/png"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"II*\x00\x08\x00", "image/tiff"),
        (b"MM\x00*\x00\x08", "image/tiff"),
    ],
)
def test_real_file_signatures_are_accepted(content, content_type):
    assert _content_matches_type(content, content_type)


@pytest.mark.parametrize(
    "value",
    ['=HYPERLINK("https://evil.example","Ver")', '=cmd|"/c calc"!A1', "=1+1"],
)
def test_export_never_writes_user_text_as_a_formula(value):
    workbook = Workbook()
    _set_text(workbook.active.cell(row=1, column=1), value)
    buffer = io.BytesIO()
    workbook.save(buffer)
    cell = load_workbook(io.BytesIO(buffer.getvalue())).active.cell(row=1, column=1)
    assert cell.data_type == "s"
    assert cell.value == value


def test_search_with_nul_byte_does_not_crash(as_seed_user):
    response = client.get("/documents", params={"search": "factura\x00"})
    assert response.status_code == 200


def test_security_headers_are_present():
    headers = client.get("/health").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert "strict-transport-security" in headers
