"""Multi-tenant isolation (anti-IDOR) across every API router, against the real
Supabase Postgres: a user of company A must not see, change or delete anything that
belongs to company B -- not by listing, searching, exporting or reporting, and not by
sending B's ids directly. Every id-based call must answer 404 (never revealing that
the id exists) and leave B's data untouched."""
import io
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.api.deps import get_auth_context
from app.db.session import SessionLocal
from app.models.company import Company
from app.models.company_member import CompanyMember
from app.models.document import Document
from app.models.duplicate_dismissal import DuplicateDismissal
from app.models.expense_category import ExpenseCategory
from app.models.user import User
from app.models.vendor import Vendor
from app.services.auth_service import AuthContext
from main import app

client = TestClient(app)


def _document(company_id, vendor_id, category_id, filename) -> Document:
    return Document(
        company_id=company_id,
        original_filename=filename,
        source_format="pdf",
        status="ai_extraction_completed",
        mime_type="application/pdf",
        storage_path=f"uploads/{filename}",
        vendor_id=vendor_id,
        expense_category_id=category_id,
        total_amount=Decimal("123456.00"),
        currency="COP",
        document_date=date(2026, 3, 15),
    )


@pytest.fixture
def two_tenants():
    """Two companies, each with a user, vendor, category and two documents."""
    token = uuid4().hex[:8]
    created = {}
    # Full words, not "A"/"B": the search matches every word as a substring, and a
    # single letter like "b" could appear inside the other tenant's hex token.
    labels = {"a": "Alfa", "b": "Beta"}
    with SessionLocal() as db:
        for key in ("a", "b"):
            label = labels[key]
            company = Company(name=f"Tenant {label} {token}", contact_email=f"{key}-{token}@test.local")
            user = User(full_name=f"User {key}", email=f"user-{key}-{token}@test.local", password_hash="x")
            db.add_all([company, user])
            db.flush()
            db.add(CompanyMember(company_id=company.id, user_id=user.id, member_role="owner"))
            vendor = Vendor(company_id=company.id, name=f"Proveedor Secreto {label} {token}", tax_id=f"9{token}")
            category = ExpenseCategory(company_id=company.id, name=f"Categoria Secreta {label} {token}")
            db.add_all([vendor, category])
            db.flush()
            docs = [
                _document(company.id, vendor.id, category.id, f"factura-{label.lower()}-{token}-{n}.pdf") for n in (1, 2)
            ]
            db.add_all(docs)
            db.flush()
            created[key] = {
                "company_id": company.id,
                "user_id": user.id,
                "email": user.email,
                "vendor_id": vendor.id,
                "vendor_name": vendor.name,
                "category_id": category.id,
                "category_name": category.name,
                "doc_ids": [d.id for d in docs],
                "filenames": [d.original_filename for d in docs],
            }
        db.commit()

    a = created["a"]
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=a["user_id"], company_id=a["company_id"], email=a["email"]
    )
    try:
        yield created["a"], created["b"]
    finally:
        app.dependency_overrides.pop(get_auth_context, None)
        with SessionLocal() as db:
            company_ids = [created[k]["company_id"] for k in created]
            db.query(DuplicateDismissal).filter(DuplicateDismissal.company_id.in_(company_ids)).delete(
                synchronize_session=False
            )
            db.query(Document).filter(Document.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(Vendor).filter(Vendor.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(ExpenseCategory).filter(ExpenseCategory.company_id.in_(company_ids)).delete(
                synchronize_session=False
            )
            db.query(CompanyMember).filter(CompanyMember.company_id.in_(company_ids)).delete(
                synchronize_session=False
            )
            db.query(User).filter(User.id.in_([created[k]["user_id"] for k in created])).delete(
                synchronize_session=False
            )
            db.query(Company).filter(Company.id.in_(company_ids)).delete(synchronize_session=False)
            db.commit()


def _snapshot(b):
    """B's data as stored, to prove nothing changed after A's attempts."""
    with SessionLocal() as db:
        vendor = db.get(Vendor, b["vendor_id"])
        category = db.get(ExpenseCategory, b["category_id"])
        docs = [db.get(Document, doc_id) for doc_id in b["doc_ids"]]
        return {
            "vendor": (vendor.name, vendor.tax_id) if vendor else None,
            "category": category.name if category else None,
            "docs": [(d.vendor_id, d.expense_category_id, d.status) if d else None for d in docs],
        }


# --- Reading: B's data never shows up in A's lists, search, export or reports ---------


def test_lists_search_export_and_reports_only_show_own_company(two_tenants):
    a, b = two_tenants

    listed = client.get("/documents", params={"limit": 200, "search": a["vendor_name"]})
    assert listed.status_code == 200
    listed_ids = {item["id"] for item in listed.json()["items"]}
    assert listed_ids == {str(doc_id) for doc_id in a["doc_ids"]}

    for term in (b["vendor_name"], b["category_name"], b["filenames"][0]):
        found = client.get("/documents", params={"search": term})
        assert found.status_code == 200
        assert found.json()["total"] == 0, f"search for B's '{term}' leaked results"

    # Filtering by B's vendor/category ids must not reveal B's documents either.
    assert client.get("/documents", params={"vendor_id": str(b["vendor_id"])}).json()["total"] == 0
    assert client.get("/documents", params={"expense_category_id": str(b["category_id"])}).json()["total"] == 0

    vendor_ids = {v["id"] for v in client.get("/vendors").json()}
    assert str(a["vendor_id"]) in vendor_ids and str(b["vendor_id"]) not in vendor_ids

    category_ids = {c["id"] for c in client.get("/expense-categories").json()}
    assert str(a["category_id"]) in category_ids and str(b["category_id"]) not in category_ids

    summary = client.get("/reports/expense-summary").json()
    summary_ids = {row["document_id"] for row in summary["rows"]}
    assert summary_ids == {str(doc_id) for doc_id in a["doc_ids"]}
    assert client.get(
        "/reports/expense-summary", params={"vendor_id": str(b["vendor_id"])}
    ).json()["document_count"] == 0

    duplicates = client.get("/reports/probable-duplicates").json()
    flagged = str(duplicates)
    assert all(str(doc_id) not in flagged for doc_id in b["doc_ids"])

    export = client.get("/documents/export")
    assert export.status_code == 200
    sheet = load_workbook(io.BytesIO(export.content))["Egresos"]
    exported_text = " ".join(str(cell) for row in sheet.iter_rows(values_only=True) for cell in row if cell)
    assert a["filenames"][0] in exported_text
    assert b["vendor_name"] not in exported_text
    assert b["filenames"][0] not in exported_text


# --- Writing by id: every attempt on B's ids is a 404 and changes nothing ---------------


def test_document_endpoints_reject_other_company_ids(two_tenants):
    a, b = two_tenants
    before = _snapshot(b)
    b_doc = b["doc_ids"][0]

    attempts = [
        client.get(f"/documents/{b_doc}/file"),
        client.patch(f"/documents/{b_doc}/classify", json={"vendor_id": str(a["vendor_id"])}),
        client.patch(f"/documents/{b_doc}/classify", json={"expense_category_id": str(a["category_id"])}),
        client.post(f"/documents/{b_doc}/ai-extract"),
        client.post(f"/documents/{b_doc}/ocr"),
        client.delete(f"/documents/{b_doc}"),
    ]
    for response in attempts:
        assert response.status_code == 404, response.request.url
        assert response.json()["detail"] == "Document not found."

    # An id that doesn't exist at all answers exactly the same, so ids can't be probed.
    unknown = client.delete(f"/documents/{uuid4()}")
    assert unknown.status_code == 404
    assert unknown.json() == attempts[-1].json()

    assert _snapshot(b) == before


def test_batch_extract_skips_other_company_documents(two_tenants):
    _, b = two_tenants
    response = client.post("/documents/batch-extract", json={"document_ids": [str(d) for d in b["doc_ids"]]})
    assert response.status_code == 202
    body = response.json()
    assert body["batch_id"] is None
    assert body["submitted_document_ids"] == []
    assert set(body["skipped_document_ids"]) == {str(d) for d in b["doc_ids"]}


def test_cannot_attach_other_company_vendor_or_category_to_own_document(two_tenants):
    """Classifying one's own document with B's vendor/category ids must be refused:
    otherwise B's vendor name would leak into A's reports and Excel exports."""
    a, b = two_tenants
    a_doc = a["doc_ids"][0]

    foreign_vendor = client.patch(f"/documents/{a_doc}/classify", json={"vendor_id": str(b["vendor_id"])})
    assert foreign_vendor.status_code == 404
    assert foreign_vendor.json()["detail"] == "Vendor not found."

    foreign_category = client.patch(
        f"/documents/{a_doc}/classify", json={"expense_category_id": str(b["category_id"])}
    )
    assert foreign_category.status_code == 404
    assert foreign_category.json()["detail"] == "Category not found."

    with SessionLocal() as db:
        doc = db.get(Document, a_doc)
        assert (doc.vendor_id, doc.expense_category_id) == (a["vendor_id"], a["category_id"])

    # Its own vendor/category still work.
    own = client.patch(
        f"/documents/{a_doc}/classify",
        json={"vendor_id": str(a["vendor_id"]), "expense_category_id": str(a["category_id"])},
    )
    assert own.status_code == 200


def test_vendor_and_category_endpoints_reject_other_company_ids(two_tenants):
    _, b = two_tenants
    before = _snapshot(b)

    vendor = client.patch(f"/vendors/{b['vendor_id']}", json={"name": "Hackeado"})
    assert vendor.status_code == 404

    renamed = client.patch(f"/expense-categories/{b['category_id']}", json={"name": "Hackeada"})
    assert renamed.status_code == 404

    deleted = client.delete(f"/expense-categories/{b['category_id']}")
    assert deleted.status_code == 404

    assert _snapshot(b) == before


def test_duplicate_dismissal_rejects_other_company_documents(two_tenants):
    a, b = two_tenants

    mixed = client.post(
        "/reports/probable-duplicates/dismiss",
        json={"document_ids": [str(a["doc_ids"][0]), str(b["doc_ids"][0])]},
    )
    assert mixed.status_code == 404

    only_b = client.post("/reports/probable-duplicates/dismiss", json={"document_ids": [str(d) for d in b["doc_ids"]]})
    assert only_b.status_code == 404

    with SessionLocal() as db:
        assert db.query(DuplicateDismissal).filter(DuplicateDismissal.company_id == b["company_id"]).count() == 0
        assert db.query(DuplicateDismissal).filter(DuplicateDismissal.company_id == a["company_id"]).count() == 0


def test_creating_records_always_lands_in_own_company(two_tenants):
    """A client can't create into another tenant: company_id in the body is ignored."""
    a, b = two_tenants
    vendor = client.post("/vendors", json={"name": f"Nuevo {uuid4().hex[:6]}", "company_id": str(b["company_id"])})
    assert vendor.status_code == 201
    category = client.post(
        "/expense-categories", json={"name": f"Nueva {uuid4().hex[:6]}", "company_id": str(b["company_id"])}
    )
    assert category.status_code == 201

    with SessionLocal() as db:
        assert db.get(Vendor, vendor.json()["id"]).company_id == a["company_id"]
        assert db.get(ExpenseCategory, category.json()["id"]).company_id == a["company_id"]
