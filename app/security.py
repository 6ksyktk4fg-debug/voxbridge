"""Whitelist Telegram, jetons Bearer (comparaison à temps constant), limites de taille."""

from __future__ import annotations

import hmac
import logging
import uuid
from pathlib import Path

from fastapi import HTTPException, Request, UploadFile, status

from .config import Settings

log = logging.getLogger(__name__)
CHUNK = 1024 * 256


def is_allowed_telegram(user_id: int | None, settings: Settings) -> bool:
    return user_id is not None and user_id in settings.allowed_ids


def tokens_equal(provided: str | None, expected: str | None) -> bool:
    """Comparaison timing-safe ; un jeton attendu vide ne valide jamais rien."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token.strip()


def _check(request: Request, expected: str, label: str) -> None:
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"Accès {label} non configuré.")
    token = _bearer(request)
    if not tokens_equal(token, expected):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Jeton d'accès invalide ou absent.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_web(request: Request) -> None:
    _check(request, request.app.state.services.settings.web_access_token, "web")


def require_web_or_token(request: Request) -> None:
    """Comme require_web, mais accepte aussi ?token=… (claviers iOS, raccourcis, liens).

    À réserver aux routes en lecture d'audio : un jeton en query peut apparaître dans des
    journaux, on ne l'accepte donc pas sur les routes d'écriture.
    """
    expected = request.app.state.services.settings.web_access_token
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Accès web non configuré.")
    token = _bearer(request) or request.query_params.get("token")
    if not tokens_equal(token, expected):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Jeton d'accès invalide ou absent.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def audio_signature(audio_id: str, secret: str) -> str:
    """Signature HMAC courte d'un identifiant d'audio (liens de lecture/partage)."""
    return hmac.new(secret.encode("utf-8"), audio_id.encode("utf-8"), "sha256").hexdigest()[:32]


def audio_signature_valid(audio_id: str, sig: str | None, secret: str) -> bool:
    if not secret or not sig:
        return False
    return hmac.compare_digest(sig, audio_signature(audio_id, secret))


def require_link_token(request: Request) -> None:
    """Jeton des liens courts (/tr) : LINK_TOKEN, avec repli sur WEB_ACCESS_TOKEN."""
    settings = request.app.state.services.settings
    expected = settings.link_token or settings.web_access_token
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Accès lien non configuré.")
    token = _bearer(request) or request.query_params.get("token")
    if not tokens_equal(token, expected):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Jeton invalide ou absent.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_admin(request: Request) -> None:
    _check(request, request.app.state.services.settings.admin_token, "admin")


async def save_upload_limited(upload: UploadFile, dest_dir: Path, max_bytes: int) -> Path:
    """Copie l'upload par blocs sur disque ; 413 si la taille dépasse la limite."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(upload.filename or "").suffix.lower()[:8] or ".bin"
    if not suffix[1:].isalnum():
        suffix = ".bin"
    dest = dest_dir / f"in-{uuid.uuid4().hex}{suffix}"
    size = 0
    try:
        with dest.open("wb") as fh:
            while chunk := await upload.read(CHUNK):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        413,
                        f"Fichier trop volumineux (max {max_bytes // (1024 * 1024)} Mo).",
                    )
                fh.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(422, "Fichier audio vide.")
    return dest
