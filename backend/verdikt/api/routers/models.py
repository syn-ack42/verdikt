from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from verdikt.api.deps import get_auth_session, get_current_user
from verdikt.core.user_models import AuthenticatedUser
from verdikt.storage.auth_orm import ModelCatalogRow

router = APIRouter(prefix="/api/models", tags=["models"])

_LLM_DOMAINS = ("text", "image")


@router.get("/defaults")
def get_model_defaults(
    _user: AuthenticatedUser = Depends(get_current_user),
    session: Session = Depends(get_auth_session),
) -> dict:
    """Return the admin-designated default LLM model per domain."""
    rows = (
        session.query(ModelCatalogRow)
        .filter(
            ModelCatalogRow.type == "llm",
            ModelCatalogRow.enabled == True,  # noqa: E712
            ModelCatalogRow.is_default == True,  # noqa: E712
        )
        .all()
    )
    # A model with domain="any" can serve as default for both text and image
    defaults: dict[str, str | None] = {d: None for d in _LLM_DOMAINS}
    for row in rows:
        if row.domain == "any":
            for d in _LLM_DOMAINS:
                if defaults[d] is None:
                    defaults[d] = row.id
        elif row.domain in defaults:
            defaults[row.domain] = row.id
    # Not replaced by another default: that could silently move photos from a local
    # model to a hosted one. The user has to choose.
    if any(row.id == defaults["image"] and row.single_image for row in rows):
        defaults["image"] = None
    return {"llm_by_domain": defaults}


@router.get("/domain-availability")
def get_domain_availability(
    _user: AuthenticatedUser = Depends(get_current_user),
    session: Session = Depends(get_auth_session),
) -> dict:
    """Return which domains have at least one enabled LLM model."""
    rows = (
        session.query(ModelCatalogRow.domain, ModelCatalogRow.single_image)
        .filter(
            ModelCatalogRow.type == "llm",
            ModelCatalogRow.enabled == True,  # noqa: E712
        )
        .distinct()
        .all()
    )
    available_domains: set[str] = set()
    for domain, single_image in rows:
        domains = set(_LLM_DOMAINS) if domain == "any" else {domain}
        available_domains |= domains - {"image"} if single_image else domains
    return {d: d in available_domains for d in _LLM_DOMAINS}


@router.get("")
def list_enabled_models(
    type: str | None = None,
    domain: str | None = None,
    include_personal: bool = False,
    include_personal_venice: bool = False,  # legacy alias
    user: AuthenticatedUser = Depends(get_current_user),
    session: Session = Depends(get_auth_session),
) -> list[dict]:
    """Return admin-enabled models, optionally filtered by type and/or domain.

    When include_personal=true and the current user has a personal Venice or OpenRouter API key
    configured, also includes disabled models for those providers (so the personal section of the
    model picker can show the full catalog for each configured provider).
    """
    q = session.query(ModelCatalogRow).filter(ModelCatalogRow.enabled == True)  # noqa: E712
    if type is not None:
        q = q.filter(ModelCatalogRow.type == type)
    if domain is not None:
        q = q.filter(ModelCatalogRow.domain.in_([domain, "any"]))
    site_rows = q.order_by(ModelCatalogRow.type, ModelCatalogRow.id).all()

    personal_rows: list[ModelCatalogRow] = []
    if include_personal or include_personal_venice:
        from verdikt.storage.auth_orm import UserRow
        user_row = session.get(UserRow, user.id)
        personal_sources: list[str] = []
        if user_row and getattr(user_row, "venice_api_key_enc", None):
            personal_sources.append("venice")
        if user_row and getattr(user_row, "openrouter_api_key_enc", None):
            personal_sources.append("openrouter")
        if personal_sources:
            personal_q = session.query(ModelCatalogRow).filter(
                ModelCatalogRow.source.in_(personal_sources)
            )
            if type is not None:
                personal_q = personal_q.filter(ModelCatalogRow.type == type)
            if domain is not None:
                personal_q = personal_q.filter(ModelCatalogRow.domain.in_([domain, "any"]))
            personal_rows = personal_q.order_by(ModelCatalogRow.type, ModelCatalogRow.id).all()

    def _row(r: ModelCatalogRow, personal: bool = False) -> dict:
        d = {
            "id": r.id,
            "type": r.type,
            "domain": r.domain,
            "source": r.source,
            "is_default": r.is_default,
            "display_name": r.display_name,
            "description": r.description,
            "parameter_size": r.parameter_size,
            "context_length": r.context_length,
            "quantization": r.quantization,
            "input_cost_usd_per_mtok": r.input_cost_usd_per_mtok,
            "output_cost_usd_per_mtok": r.output_cost_usd_per_mtok,
            "privacy": r.privacy,
            "single_image": r.single_image,
            "enabled": r.enabled,
        }
        if personal:
            d["personal_only"] = True
        return d

    return [_row(r, personal=False) for r in site_rows] + [_row(r, personal=True) for r in personal_rows]
