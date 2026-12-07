from datetime import date
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import ensure_ai_quota, get_auth_context, rate_limit
from app.db.session import SessionLocal, get_db
from app.schemas.document import (
    DocumentBatchExtractRequest,
    DocumentBatchExtractResponse,
    DocumentClassifyRequest,
    DocumentClassifyResponse,
    DocumentExtractionRead,
    DocumentListItem,
    DocumentListResponse,
    DocumentUploadResponse,
)
from app.services.auth_service import AuthContext
from app.services.document_processing_service import (
    poll_and_ingest_batch,
    run_ai_extraction,
    run_ocr_extraction,
    submit_batch_ai_extraction,
)
from app.services.document_service import (
    classify_document,
    create_uploaded_document,
    delete_document,
    get_document_file,
    list_documents,
    list_outstanding_batch_ids,
    list_resumable_document_ids,
    try_claim_document_for_processing,
)
from app.services.export_service import build_documents_workbook

router = APIRouter(prefix="/documents", tags=["documents"])


def _resume_stale_document(document_id: UUID, company_id: UUID) -> None:
    db = SessionLocal()
    try:
        if not try_claim_document_for_processing(db, document_id):
            return  # already picked up by another sweep/tab in the meantime
        # OCR is no longer part of the default pipeline (Claude alone produces every
        # field the app depends on) -- resuming a stuck document goes straight to the
        # Claude-only pass rather than re-running local Tesseract OCR too.
        run_ai_extraction(db=db, document_id=document_id, company_id=company_id)
    except Exception:
        # Best-effort background resume -- run_ai_extraction already records the
        # failure on the document/processing_log; nothing else to do with the
        # exception here since there's no request/response to report it through.
        pass
    finally:
        db.close()


def _poll_batch(batch_id: str, company_id: UUID) -> None:
    db = SessionLocal()
    try:
        poll_and_ingest_batch(db=db, batch_id=batch_id, company_id=company_id)
    except Exception:
        # Best-effort background poll -- if this attempt fails (e.g. transient
        # Anthropic API error), the next sweep (triggered by the next GET /documents)
        # will simply retry; documents stay 'batch_queued' until then.
        pass
    finally:
        db.close()


@router.get("", response_model=DocumentListResponse)
def get_documents(
    background_tasks: BackgroundTasks,
    vendor_id: UUID | None = Query(None),
    expense_category_id: UUID | None = Query(None),
    document_date_from: date | None = Query(None),
    document_date_to: date | None = Query(None),
    missing_info: bool = Query(False),
    amount_alert: bool = Query(False),
    search: str | None = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
):
    """Lists documents for the caller's company (paginated), optionally filtered by
    vendor, expense category, the date range of the date extracted from the
    document itself (document_date, not upload time), and/or missing_info (any of
    vendor/category/amount not set yet, for finding documents that need manual
    review) and/or amount_alert (only documents whose extracted amount looks
    implausible, e.g. "186.900" read as 186,9) and/or search (free text matched against
vendor, category, filename, amount and document date; every word must match) -- the
endpoint the frontend uses to browse invoices.

    Also opportunistically resumes any documents stuck in 'uploaded' (e.g. the browser
    closed/lost connection between the upload call and the follow-up OCR call), or stuck
    in 'processing' because a previous resume attempt died mid-flight, since the frontend
    refreshes this list constantly -- so orphaned uploads self-heal without anyone needing
    to notice and click retry. Also polls any outstanding Anthropic Message Batches
    (large uploads submitted via POST /documents/batch-extract) and ingests their
    results as soon as they're ready."""
    for stale_id in list_resumable_document_ids(db=db, company_id=auth.company_id):
        background_tasks.add_task(_resume_stale_document, stale_id, auth.company_id)

    for batch_id in list_outstanding_batch_ids(db=db, company_id=auth.company_id):
        background_tasks.add_task(_poll_batch, batch_id, auth.company_id)

    items, total = list_documents(
        db=db,
        company_id=auth.company_id,
        vendor_id=vendor_id,
        expense_category_id=expense_category_id,
        document_date_from=document_date_from,
        document_date_to=document_date_to,
        missing_info=missing_info,
        amount_alert=amount_alert,
        limit=limit,
        offset=offset,
        search=search,
    )
    return DocumentListResponse(items=items, total=total)


@router.get("/export")
def export_documents(
    vendor_id: UUID | None = Query(None),
    expense_category_id: UUID | None = Query(None),
    document_date_from: date | None = Query(None),
    document_date_to: date | None = Query(None),
    missing_info: bool = Query(False),
    amount_alert: bool = Query(False),
    search: str | None = Query(None, max_length=200),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(rate_limit("export", "rate_limit_export_per_minute")),
):
    """Downloads every document matching the same filters as GET /documents (no
    pagination) as an .xlsx: an "Egresos" sheet with one row per document and a
    "Resumen" sheet with totals by category and by vendor."""
    content = build_documents_workbook(
        db=db,
        company_id=auth.company_id,
        vendor_id=vendor_id,
        expense_category_id=expense_category_id,
        document_date_from=document_date_from,
        document_date_to=document_date_to,
        missing_info=missing_info,
        amount_alert=amount_alert,
        search=search,
    )
    filename = f"costoad-egresos-{date.today().isoformat()}.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/upload", response_model=DocumentUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    document_type: str | None = Form(None),
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(rate_limit("upload", "rate_limit_upload_per_minute")),
):
    return await create_uploaded_document(
        db=db,
        file=file,
        company_id=auth.company_id,
        uploaded_by=auth.user_id,
        document_type=document_type,
    )


@router.post("/batch-extract", response_model=DocumentBatchExtractResponse, status_code=status.HTTP_202_ACCEPTED)
def batch_extract_documents(
    payload: DocumentBatchExtractRequest,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(rate_limit("batch_extract", "rate_limit_batch_extract_per_minute")),
):
    """Submits many documents (typically a large upload batch) as a single Anthropic
    Message Batch instead of one blocking Claude call per document -- intended for
    large uploads where processing them one request at a time would be too slow /
    too heavy for this backend. Results land asynchronously; GET /documents polls
    outstanding batches and ingests results as they complete."""
    ensure_ai_quota(db, auth, requested=len(set(payload.document_ids)))
    batch_id, submitted_ids, skipped_ids = submit_batch_ai_extraction(
        db=db, document_ids=payload.document_ids, company_id=auth.company_id
    )
    return DocumentBatchExtractResponse(
        batch_id=batch_id,
        submitted_document_ids=submitted_ids,
        skipped_document_ids=skipped_ids,
    )


@router.post("/{document_id}/ocr", response_model=DocumentExtractionRead, status_code=status.HTTP_201_CREATED)
def process_document_ocr(
    document_id: UUID,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(rate_limit("ai_extract", "rate_limit_ai_extract_per_minute")),
):
    """Runs OCR, then always runs the Claude structured extraction pass on the same
    document (regardless of OCR confidence) so vendor/amount/date fields are always
    populated."""
    ensure_ai_quota(db, auth)
    return run_ocr_extraction(db=db, document_id=document_id, company_id=auth.company_id)


@router.post("/{document_id}/ai-extract", response_model=DocumentExtractionRead, status_code=status.HTTP_201_CREATED)
def process_document_ai_extraction(
    document_id: UUID,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(rate_limit("ai_extract", "rate_limit_ai_extract_per_minute")),
):
    """Forces a Claude extraction pass regardless of OCR confidence. Useful for testing
    or for documents where OCR is known to be unreliable (e.g. handwritten receipts)."""
    ensure_ai_quota(db, auth)
    return run_ai_extraction(db=db, document_id=document_id, company_id=auth.company_id)


@router.get("/{document_id}/file")
def get_document_file_endpoint(
    document_id: UUID,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
):
    """Returns the original uploaded file (PDF/image) so the frontend can preview it
    -- fetched via authenticated request rather than a public URL, since Supabase
    Storage objects aren't public."""
    content, mime_type, _filename = get_document_file(db=db, document_id=document_id, company_id=auth.company_id)
    return Response(content=content, media_type=mime_type)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document_endpoint(
    document_id: UUID,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
):
    """Deletes a document, its stored file, and its extraction/log history --
    for duplicates or mistaken uploads. Vendors/categories it referenced are untouched."""
    delete_document(db=db, document_id=document_id, company_id=auth.company_id)


@router.patch("/{document_id}/classify", response_model=DocumentClassifyResponse)
def classify_document_endpoint(
    document_id: UUID,
    payload: DocumentClassifyRequest,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
):
    """Manually assigns/corrects the vendor and/or expense category for a document.
    A new category is also filled in on the vendor's other uncategorized documents."""
    return classify_document(
        db=db,
        document_id=document_id,
        company_id=auth.company_id,
        vendor_id=payload.vendor_id,
        expense_category_id=payload.expense_category_id,
    )
