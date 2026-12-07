from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.services.auth_service import AuthContext, AuthError, resolve_auth_context
from app.services.rate_limit_service import ai_extractions_last_24h, limiter, retry_after_header


def get_auth_context(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> AuthContext:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header.",
        )

    access_token = authorization.split(" ", 1)[1].strip()
    try:
        return resolve_auth_context(db, access_token)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc


def rate_limit(scope: str, setting_name: str):
    """Per-user limit of `settings.<setting_name>` requests per minute on an endpoint.
    Keyed by the verified user id, so it can't be dodged by changing IP; the limit is
    read on every call so it can be tuned via environment variables."""

    def dependency(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
        limit = getattr(settings, setting_name)
        if settings.rate_limit_enabled and limit > 0:
            retry_after = limiter.hit(f"{scope}:{auth.user_id}", limit, 60)
            if retry_after is not None:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Demasiadas solicitudes seguidas. Espera unos segundos e inténtalo de nuevo.",
                    headers=retry_after_header(retry_after),
                )
        return auth

    return dependency


def ensure_ai_quota(db: Session, auth: AuthContext, requested: int = 1) -> None:
    """Refuses new Claude extractions once the company's daily quota is used up, so a
    leaked session or a runaway script can't run up the Anthropic bill. Checked at the
    endpoint (not inside the extraction service) so the automatic recovery of stuck
    documents is never blocked."""
    quota = settings.daily_ai_extractions_per_company
    if not settings.rate_limit_enabled or quota <= 0 or requested <= 0:
        return
    used = ai_extractions_last_24h(db, auth.company_id)
    if used + requested > quota:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Se alcanzó el límite diario de {quota} extracciones con IA de la empresa "
                f"({used} en las últimas 24 horas). Inténtalo más tarde o contacta al soporte."
            ),
            headers=retry_after_header(3600),
        )
