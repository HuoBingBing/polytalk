# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administrator endpoints for the enterprise translation model registry."""
import hmac
import os

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from ..services import model_registry as registry

router = APIRouter(prefix="/api/admin/models", tags=["model-admin"])


def admin(authorization: str | None = Header(default=None)):
    expected = os.getenv("FACTORY_ADMIN_TOKEN", "")
    if not expected or not registry.ready():
        raise HTTPException(503, "Model manager is not initialized")
    supplied = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(401, "Administrator credentials required")
    return True


class ModelInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    api_format: str = "openai_chat"
    base_url: str = Field(min_length=8, max_length=500)
    endpoint: str = Field(default="/v1/chat/completions", max_length=500)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = None
    enabled: bool = True


@router.get("")
def list_models(_=Depends(admin)):
    return {"models": registry.list_models()}


@router.post("", status_code=201)
def create_model(body: ModelInput, _=Depends(admin)):
    try:
        return registry.save_model(body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        if "UNIQUE constraint failed" in str(exc):
            raise HTTPException(409, "Model name already exists") from exc
        raise


@router.put("/{model_id}")
def update_model(model_id: int, body: ModelInput, _=Depends(admin)):
    try:
        return registry.save_model(body.model_dump(), model_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        if "UNIQUE constraint failed" in str(exc):
            raise HTTPException(409, "Model name already exists") from exc
        raise


@router.post("/{model_id}/activate")
def activate_model(model_id: int, _=Depends(admin)):
    try:
        return registry.activate(model_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.delete("/{model_id}", status_code=204)
def delete_model(model_id: int, _=Depends(admin)):
    registry.delete_model(model_id)


@router.post("/{model_id}/test")
async def test_model(model_id: int, _=Depends(admin)):
    """Live provider test; credentials never leave the backend response."""
    try:
        config = registry.config_for_test(model_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    from ..services.translation_service import TranslationService
    service = TranslationService()
    try:
        url, headers, payload = service._build_translation_request(
            "Test connection", "en", "zh",
            provider_config={**service._legacy_provider_config(), **config},
        )
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
            response = await client.post(url, headers=headers, json=payload)
        if response.is_redirect:
            return {"ok": False, "detail": "Provider redirects are not allowed"}
        if response.status_code >= 400:
            return {"ok": False, "status_code": response.status_code, "detail": "Provider returned an error"}
        parsed = service._parse_translation_response(
            response.json(), {**service._legacy_provider_config(), **config}
        )
        return {"ok": bool(parsed), "status_code": response.status_code,
                "detail": "Provider connection successful" if parsed else "Empty model response"}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        return {"ok": False, "detail": type(exc).__name__}
    finally:
        await service.close()
