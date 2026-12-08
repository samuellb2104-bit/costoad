from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.documents import router as documents_router
from app.api.expense_categories import router as expense_categories_router
from app.api.health import router as health_router
from app.api.reports import router as reports_router
from app.api.team import router as team_router
from app.api.vendors import router as vendors_router
from app.core.config import settings
from app.services.rate_limit_service import limiter, retry_after_header


app = FastAPI(
    title=settings.app_name,
    docs_url="/docs" if settings.api_docs_enabled else None,
    redoc_url="/redoc" if settings.api_docs_enabled else None,
    openapi_url="/openapi.json" if settings.api_docs_enabled else None,
)

# Middleware order: each one added later wraps the ones before it. The IP limiter is
# added first (innermost) so its 429 still passes through CORS and gets CORS headers --
# otherwise the browser would report a CORS error instead of "too many requests".


def client_ip(request: Request) -> str:
    # Render sits behind Cloudflare, which sets CF-Connecting-IP to the real client IP
    # and overwrites any value the client sends. X-Forwarded-For is NOT used: a client
    # can put anything in it and dodge the limit.
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "unknown")


@app.middleware("http")
async def limit_requests_per_ip(request: Request, call_next):
    limit = settings.rate_limit_ip_per_minute
    exempt = request.method == "OPTIONS" or request.url.path.startswith("/health")
    if settings.rate_limit_enabled and limit > 0 and not exempt:
        retry_after = limiter.hit(f"ip:{client_ip(request)}", limit, 60)
        if retry_after is not None:
            return JSONResponse(
                status_code=429,
                content={"detail": "Demasiadas solicitudes desde esta conexión. Espera un momento."},
                headers=retry_after_header(retry_after),
            )
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allow_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Lets the frontend read Retry-After on a 429 to tell the user how long to wait.
    expose_headers=["Retry-After"],
)

SECURITY_HEADERS = {
    # Browsers must trust the declared Content-Type instead of guessing it, so an
    # uploaded file can never be "sniffed" into HTML/JS when previewed.
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
}


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


app.include_router(health_router)
app.include_router(documents_router)
app.include_router(vendors_router)
app.include_router(expense_categories_router)
app.include_router(reports_router)
app.include_router(team_router)
