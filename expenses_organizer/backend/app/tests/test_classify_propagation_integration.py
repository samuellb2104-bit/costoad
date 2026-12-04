"""Integration test, against the real Supabase Postgres, for how a manual
classification spreads across a vendor's documents: a chosen category fills in the
vendor's uncategorized documents (never overwriting one already set), and moving an
uncategorized document to a vendor gives it that vendor's category."""
from uuid import uuid4

from app.db.seed import seed_test_company_and_user
from app.db.session import SessionLocal
from app.models.document import Document
from app.models.expense_category import ExpenseCategory
from app.models.vendor import Vendor
from app.services import document_service


def _doc(company_id, vendor_id=None, category_id=None) -> Document:
    return Document(
        company_id=company_id,
        original_filename="factura.pdf",
        source_format="pdf",
        status="ai_extraction_completed",
        mime_type="application/pdf",
        storage_path="uploads/factura.pdf",
        vendor_id=vendor_id,
        expense_category_id=category_id,
    )


def test_classify_propagates_category_to_same_vendor_without_overwriting():
    token = uuid4().hex[:8]
    with SessionLocal() as db:
        company, _ = seed_test_company_and_user(db)
        company_id = company.id
        vendor = Vendor(company_id=company_id, name=f"Proveedor Propagacion {token}")
        other_vendor = Vendor(company_id=company_id, name=f"Otro Proveedor {token}")
        insumos = ExpenseCategory(company_id=company_id, name=f"Insumos {token}")
        transporte = ExpenseCategory(company_id=company_id, name=f"Transporte {token}")
        db.add_all([vendor, other_vendor, insumos, transporte])
        db.flush()

        target = _doc(company_id, vendor.id)
        uncategorized_a = _doc(company_id, vendor.id)
        uncategorized_b = _doc(company_id, vendor.id)
        already_set = _doc(company_id, vendor.id, transporte.id)
        other_vendor_doc = _doc(company_id, other_vendor.id)
        orphan = _doc(company_id)
        docs = [target, uncategorized_a, uncategorized_b, already_set, other_vendor_doc, orphan]
        db.add_all(docs)
        db.commit()
        ids = {name: d.id for name, d in zip(
            ["target", "a", "b", "already_set", "other_vendor", "orphan"], docs
        )}
        vendor_ids = [vendor.id, other_vendor.id]
        insumos_id, transporte_id = insumos.id, transporte.id

    def category_of(key):
        with SessionLocal() as db:
            return db.get(Document, ids[key]).expense_category_id

    try:
        with SessionLocal() as db:
            result = document_service.classify_document(
                db, ids["target"], company_id, vendor_id=vendor_ids[0], expense_category_id=insumos_id
            )
        assert result.expense_category_id == insumos_id
        assert result.category_propagated_count == 2
        assert category_of("a") == insumos_id
        assert category_of("b") == insumos_id
        assert category_of("already_set") == transporte_id  # manual choice kept
        assert category_of("other_vendor") is None  # other vendors untouched

        # Re-sending the same category (the table always sends both fields) is a no-op.
        with SessionLocal() as db:
            again = document_service.classify_document(
                db, ids["target"], company_id, vendor_id=vendor_ids[0], expense_category_id=insumos_id
            )
        assert again.category_propagated_count == 0

        # Assigning the vendor to an uncategorized document pulls in its category.
        with SessionLocal() as db:
            moved = document_service.classify_document(db, ids["orphan"], company_id, vendor_id=vendor_ids[0])
        assert moved.expense_category_id is not None
    finally:
        with SessionLocal() as db:
            db.query(Document).filter(Document.id.in_(list(ids.values()))).delete(synchronize_session=False)
            db.query(Vendor).filter(Vendor.id.in_(vendor_ids)).delete(synchronize_session=False)
            db.query(ExpenseCategory).filter(ExpenseCategory.id.in_([insumos_id, transporte_id])).delete(
                synchronize_session=False
            )
            db.commit()
