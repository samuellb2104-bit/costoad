import { useCallback, useEffect, useRef, useState } from "react";
import { Loader } from "./Brand";
import {
  ApiError,
  classifyDocument,
  createExpenseCategory,
  createVendor,
  deleteDocument,
  exportDocuments,
  fetchDocumentFile,
  listDocuments,
  listExpenseCategories,
  listVendors,
  reprocessWithAi,
} from "../api/client";
import type { DocumentListItem, ExpenseCategoryRead, VendorRead } from "../api/types";

const STATUS_LABELS: Record<string, string> = {
  uploaded: "Subido",
  processing: "Procesando...",
  batch_queued: "En lote (IA)...",
  ocr_failed: "OCR fallo",
  ocr_completed: "Procesado (OCR)",
  ai_extraction_completed: "Procesado (IA)",
  needs_review: "Revisar",
};

// Any status other than a completed AI extraction means the pipeline never finished
// successfully (stuck upload, transient OCR/Claude error) -- offer a retry for those.
// "processing" and "batch_queued" are excluded: something else already has the
// document claimed (backend auto-resume, or an outstanding Anthropic Message Batch),
// so a manual retry here would just race it.
const RETRYABLE_STATUSES = new Set(["uploaded", "ocr_failed", "ocr_completed", "needs_review"]);

// How often to re-poll GET /documents while any document is still 'batch_queued' --
// batch results land minutes later, out-of-band from any user action, so nothing else
// in this app would ever surface them without a timer.
const BATCH_POLL_INTERVAL_MS = 20_000;

const PAGE_SIZE = 50;

// Wait for a pause in typing before querying, so each keystroke doesn't fire a request.
const SEARCH_DEBOUNCE_MS = 350;

function formatAmount(totalAmount: number | null, currency: string | null): string {
  if (totalAmount == null) return "-";
  const formatted = totalAmount.toLocaleString("es-CO", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
  return currency ? `${currency} ${formatted}` : formatted;
}

function formatDocumentDate(documentDate: string | null): string {
  return documentDate ?? "-";
}

interface DocumentsTableProps {
  refreshSignal: number;
  presetVendorId?: string;
}

export function DocumentsTable({ refreshSignal, presetVendorId }: DocumentsTableProps) {
  const [documents, setDocuments] = useState<DocumentListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [vendors, setVendors] = useState<VendorRead[]>([]);
  const [categories, setCategories] = useState<ExpenseCategoryRead[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [newVendorName, setNewVendorName] = useState("");
  const [newCategoryName, setNewCategoryName] = useState("");
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [documentDateFrom, setDocumentDateFrom] = useState("");
  const [documentDateTo, setDocumentDateTo] = useState("");
  const [vendorFilter, setVendorFilter] = useState(presetVendorId ?? "");
  const [missingInfoOnly, setMissingInfoOnly] = useState(false);
  const [amountAlertOnly, setAmountAlertOnly] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [hasLoaded, setHasLoaded] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [classifyNotice, setClassifyNotice] = useState<string | null>(null);
  const noticeTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [page, setPage] = useState(0);
  const [previewingId, setPreviewingId] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ url: string; mimeType: string; filename: string } | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const pollTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // The Proveedores tab jumps here with a fresh presetVendorId each time a vendor is
  // clicked -- pick that up even if the table was already mounted on "Documentos".
  useEffect(() => {
    setVendorFilter(presetVendorId ?? "");
  }, [presetVendorId]);

  useEffect(() => {
    const timeout = setTimeout(() => setSearch(searchInput.trim()), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timeout);
  }, [searchInput]);

  // Any filter change should snap back to page 0 -- staying on e.g. page 3 of a
  // narrower result set would just show an empty page.
  useEffect(() => {
    setPage(0);
  }, [documentDateFrom, documentDateTo, vendorFilter, missingInfoOnly, amountAlertOnly, search]);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [{ items, total: itemsTotal }, vendorList, categoryList] = await Promise.all([
        listDocuments({
          documentDateFrom: documentDateFrom || undefined,
          documentDateTo: documentDateTo || undefined,
          vendorId: vendorFilter || undefined,
          missingInfo: missingInfoOnly || undefined,
          amountAlert: amountAlertOnly || undefined,
          search: search || undefined,
          limit: PAGE_SIZE,
          offset: page * PAGE_SIZE,
        }),
        listVendors(),
        listExpenseCategories(),
      ]);
      setDocuments(items);
      setTotal(itemsTotal);
      setVendors(vendorList);
      setCategories(categoryList);
      setHasLoaded(true);

      // A fresh load supersedes any pending poll -- clear it before possibly
      // scheduling a new one below, so overlapping loads never double-poll.
      if (pollTimeoutRef.current) {
        clearTimeout(pollTimeoutRef.current);
        pollTimeoutRef.current = null;
      }
      if (items.some((doc) => doc.status === "batch_queued")) {
        pollTimeoutRef.current = setTimeout(() => void loadAll(), BATCH_POLL_INTERVAL_MS);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "No se pudieron cargar los documentos.");
    } finally {
      setLoading(false);
    }
  }, [documentDateFrom, documentDateTo, vendorFilter, missingInfoOnly, amountAlertOnly, search, page]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshSignal]);

  useEffect(() => {
    return () => {
      if (pollTimeoutRef.current) clearTimeout(pollTimeoutRef.current);
      if (noticeTimeoutRef.current) clearTimeout(noticeTimeoutRef.current);
    };
  }, []);

  useEffect(() => {
    return () => {
      if (preview) URL.revokeObjectURL(preview.url);
    };
  }, [preview]);

  async function handleClassify(documentId: string, field: "vendorId" | "expenseCategoryId", value: string) {
    const current = documents.find((d) => d.id === documentId);
    if (!current) return;

    const result = await classifyDocument(documentId, {
      vendorId: field === "vendorId" ? value : (current.vendor_id ?? undefined),
      expenseCategoryId: field === "expenseCategoryId" ? value : (current.expense_category_id ?? undefined),
    });
    if (result.category_propagated_count > 0) {
      const count = result.category_propagated_count;
      const categoryName = categories.find((c) => c.id === result.expense_category_id)?.name ?? "la categoria";
      setClassifyNotice(
        `"${categoryName}" tambien se aplico a ${count} ${count === 1 ? "egreso" : "egresos"} sin categoria del mismo proveedor.`,
      );
      if (noticeTimeoutRef.current) clearTimeout(noticeTimeoutRef.current);
      noticeTimeoutRef.current = setTimeout(() => setClassifyNotice(null), 6000);
    }
    await loadAll();
  }

  async function handleAddVendor() {
    if (!newVendorName.trim()) return;
    await createVendor(newVendorName.trim());
    setNewVendorName("");
    await loadAll();
  }

  async function handleAddCategory() {
    if (!newCategoryName.trim()) return;
    await createExpenseCategory(newCategoryName.trim());
    setNewCategoryName("");
    await loadAll();
  }

  async function handleRetry(doc: DocumentListItem) {
    setRetryingId(doc.id);
    setError(null);
    try {
      await reprocessWithAi(doc.id);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "No se pudo reprocesar el documento.");
    } finally {
      setRetryingId(null);
    }
  }

  async function handleExport() {
    setExporting(true);
    setExportError(null);
    try {
      const blob = await exportDocuments({
        documentDateFrom: documentDateFrom || undefined,
        documentDateTo: documentDateTo || undefined,
        vendorId: vendorFilter || undefined,
        missingInfo: missingInfoOnly || undefined,
        amountAlert: amountAlertOnly || undefined,
        search: search || undefined,
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `costoad-egresos-${new Date().toISOString().slice(0, 10)}.xlsx`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setExportError(err instanceof ApiError ? err.message : "No se pudo generar el archivo de Excel.");
    } finally {
      setExporting(false);
    }
  }

  async function handlePreview(doc: DocumentListItem) {
    setPreviewingId(doc.id);
    setPreviewError(null);
    try {
      const blob = await fetchDocumentFile(doc.id);
      const url = URL.createObjectURL(blob);
      setPreview({ url, mimeType: blob.type, filename: doc.original_filename });
    } catch (err) {
      setPreviewError(err instanceof ApiError ? err.message : "No se pudo cargar la vista previa.");
    } finally {
      setPreviewingId(null);
    }
  }

  function closePreview() {
    if (preview) URL.revokeObjectURL(preview.url);
    setPreview(null);
  }

  async function handleDelete(doc: DocumentListItem) {
    const confirmed = window.confirm(
      `¿Eliminar "${doc.original_filename}"? Esta accion no se puede deshacer.`,
    );
    if (!confirmed) return;

    setDeletingId(doc.id);
    try {
      await deleteDocument(doc.id);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "No se pudo eliminar el documento.");
    } finally {
      setDeletingId(null);
    }
  }

  // Full-screen loader only on the very first load: afterwards an empty result (e.g. a
  // search with no matches) must keep the toolbar mounted so the search box keeps focus.
  if (!hasLoaded) {
    return <Loader label="Cargando documentos..." />;
  }

  if (error) {
    return <p className="error-text">{error}</p>;
  }

  return (
    <div>
      <div className="search-bar">
        <input
          type="search"
          className="search-input"
          placeholder="Buscar por proveedor, valor, categoria o fecha (ej. claro, 186.900, 2026-03)"
          aria-label="Buscar comprobantes"
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && setSearchInput("")}
        />
        {searchInput && (
          <button className="search-clear" onClick={() => setSearchInput("")} aria-label="Limpiar busqueda">
            Limpiar
          </button>
        )}
        {search && !loading && (
          <span className="search-count">
            {total} {total === 1 ? "resultado" : "resultados"}
          </span>
        )}
        <button
          className="export-button"
          onClick={handleExport}
          disabled={exporting || total === 0}
          title="Descarga en Excel los comprobantes que coinciden con la busqueda y los filtros"
        >
          {exporting ? "Generando..." : "Exportar a Excel"}
        </button>
      </div>
      {exportError && <p className="error-text">{exportError}</p>}
      {classifyNotice && (
        <p className="notice-text" role="status">
          {classifyNotice}
        </p>
      )}

      <div className="quick-add-row">
        <div className="quick-add">
          <input
            placeholder="Nuevo proveedor..."
            value={newVendorName}
            onChange={(e) => setNewVendorName(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && handleAddVendor()}
          />
          <button onClick={handleAddVendor}>+ Proveedor</button>
        </div>
        <div className="quick-add">
          <input
            placeholder="Nueva categoria..."
            value={newCategoryName}
            onChange={(e) => setNewCategoryName(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && handleAddCategory()}
          />
          <button onClick={handleAddCategory}>+ Categoria</button>
        </div>
        <div className="quick-add">
          <label>
            Fecha documento desde{" "}
            <input
              type="date"
              value={documentDateFrom}
              onChange={(e) => setDocumentDateFrom(e.target.value)}
            />
          </label>
          <label>
            hasta{" "}
            <input type="date" value={documentDateTo} onChange={(e) => setDocumentDateTo(e.target.value)} />
          </label>
          {(documentDateFrom || documentDateTo) && (
            <button
              onClick={() => {
                setDocumentDateFrom("");
                setDocumentDateTo("");
              }}
            >
              Limpiar
            </button>
          )}
        </div>
        <div className="quick-add">
          <label>
            Proveedor{" "}
            <select value={vendorFilter} onChange={(e) => setVendorFilter(e.target.value)}>
              <option value="">-- Todos --</option>
              {vendors.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            <input
              type="checkbox"
              checked={missingInfoOnly}
              onChange={(e) => setMissingInfoOnly(e.target.checked)}
            />{" "}
            Solo sin clasificar
          </label>
          <label>
            <input
              type="checkbox"
              checked={amountAlertOnly}
              onChange={(e) => setAmountAlertOnly(e.target.checked)}
            />{" "}
            Solo con alertas de valor
          </label>
        </div>
      </div>

      {previewError && <p className="error-text">{previewError}</p>}

      {documents.length === 0 ? (
        <p>
          {search
            ? `No hay comprobantes que coincidan con "${search}".`
            : "No hay documentos que coincidan con los filtros."}
        </p>
      ) : (
        <div className="table-scroll">
<table className="documents-table">
          <thead>
            <tr>
              <th>Archivo</th>
              <th>Estado</th>
              <th>Confianza OCR</th>
              <th>Valor</th>
              <th>Fecha documento</th>
              <th>Proveedor</th>
              <th>Categoria</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {documents.map((doc) => (
              <tr key={doc.id}>
                <td>
                  <button
                    className="filename-link"
                    onClick={() => handlePreview(doc)}
                    disabled={previewingId === doc.id}
                  >
                    {previewingId === doc.id ? "Cargando..." : doc.original_filename}
                  </button>
                </td>
                <td>
                  <span className={`status-badge status-${doc.status}`}>
                    {STATUS_LABELS[doc.status] ?? doc.status}
                  </span>
                </td>
                <td>{doc.confidence_score != null ? `${doc.confidence_score.toFixed(0)}%` : "-"}</td>
                <td className="amount-cell">
                  {formatAmount(doc.total_amount, doc.currency)}
                  {doc.amount_warnings.length > 0 && (
                    <span
                      className="amount-warning"
                      title={doc.amount_warnings.join("\n")}
                      aria-label={`Alerta de valor: ${doc.amount_warnings.join(" ")}`}
                    >
                      {" "}
                      ⚠
                    </span>
                  )}
                </td>
                <td>{formatDocumentDate(doc.document_date)}</td>
                <td>
                  <select
                    value={doc.vendor_id ?? ""}
                    onChange={(e) => handleClassify(doc.id, "vendorId", e.target.value)}
                  >
                    <option value="">-- Sin proveedor --</option>
                    {vendors.map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.name}
                      </option>
                    ))}
                  </select>
                </td>
                <td>
                  <select
                    value={doc.expense_category_id ?? ""}
                    onChange={(e) => handleClassify(doc.id, "expenseCategoryId", e.target.value)}
                  >
                    <option value="">-- Sin categoria --</option>
                    {categories.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                </td>
                <td className="row-actions">
                  {RETRYABLE_STATUSES.has(doc.status) && (
                    <button
                      className="retry-button"
                      onClick={() => handleRetry(doc)}
                      disabled={retryingId === doc.id}
                    >
                      {retryingId === doc.id ? "Procesando..." : "Reintentar"}
                    </button>
                  )}
                  <button
                    className="delete-button"
                    onClick={() => handleDelete(doc)}
                    disabled={deletingId === doc.id}
                  >
                    {deletingId === doc.id ? "Eliminando..." : "Eliminar"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
</div>
      )}

      {total > 0 && (
        <div className="pagination-row">
          <button onClick={() => setPage((p) => Math.max(0, p - 1))} disabled={page === 0 || loading}>
            Anterior
          </button>
          <span>
            Mostrando {page * PAGE_SIZE + 1}-{Math.min(total, (page + 1) * PAGE_SIZE)} de {total}
          </span>
          <button
            onClick={() => setPage((p) => p + 1)}
            disabled={(page + 1) * PAGE_SIZE >= total || loading}
          >
            Siguiente
          </button>
        </div>
      )}

      {preview && (
        <div className="preview-overlay" onClick={closePreview}>
          <div className="preview-modal" onClick={(e) => e.stopPropagation()}>
            <div className="preview-modal-header">
              <span>{preview.filename}</span>
              <button onClick={closePreview}>Cerrar</button>
            </div>
            {preview.mimeType.startsWith("image/") ? (
              <img src={preview.url} alt={preview.filename} className="preview-image" />
            ) : (
              <iframe src={preview.url} title={preview.filename} className="preview-pdf" />
            )}
          </div>
        </div>
      )}
    </div>
  );
}
