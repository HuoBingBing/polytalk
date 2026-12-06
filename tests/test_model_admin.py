"""Model registry regression tests: encryption, masking, admin access and activation."""
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.main import app
from app.services import model_registry as registry


def test_model_crud_and_encryption(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("FACTORY_ADMIN_TOKEN", "test-admin-only")
    monkeypatch.setattr(registry, "DB_PATH", tmp_path / "models.sqlite")
    client = TestClient(app)
    headers = {"Authorization": "Bearer test-admin-only"}
    payload = {
        "name": "Egyptian Arabic translation",
        "api_format": "openai_chat",
        "base_url": "https://example.com",
        "endpoint": "/v1/chat/completions",
        "model": "sample-model",
        "api_key": "SUPER_SECRET_EXAMPLE_KEY",
        "enabled": True,
    }
    assert client.get("/api/admin/models").status_code == 401
    saved = client.post("/api/admin/models", headers=headers, json=payload)
    assert saved.status_code == 201, saved.text
    assert saved.json()["has_api_key"] is True
    assert "api_key" not in saved.json()
    assert b"SUPER_SECRET_EXAMPLE_KEY" not in (tmp_path / "models.sqlite").read_bytes()
    data = client.get("/api/admin/models", headers=headers)
    assert data.status_code == 200
    assert "SUPER_SECRET_EXAMPLE_KEY" not in data.text
    model_id = saved.json()["id"]
    enabled = client.post(f"/api/admin/models/{model_id}/activate", headers=headers)
    assert enabled.status_code == 200
    assert registry.active_config()["api_key"] == "SUPER_SECRET_EXAMPLE_KEY"
    assert registry.active_config()["model"] == "sample-model"
    updated = {**payload, "name": "Egyptian Arabic updated", "api_key": ""}
    assert client.put(f"/api/admin/models/{model_id}", headers=headers, json=updated).status_code == 200
    assert registry.active_config()["api_key"] == "SUPER_SECRET_EXAMPLE_KEY"
    assert client.delete(f"/api/admin/models/{model_id}", headers=headers).status_code == 204
    assert registry.active_config() is None


def test_bad_urls_and_missing_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "DB_PATH", tmp_path / "models.sqlite")
    monkeypatch.delenv("FACTORY_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("MODEL_SECRET_KEY", raising=False)
    assert TestClient(app).get("/api/admin/models").status_code == 503
    for url in ("file:///etc/passwd", "http://example.com", "https://user:password@example.com"):
        try:
            registry.validate_url(url)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Unsafe provider URL accepted: {url}")


def test_active_provider_override(tmp_path, monkeypatch):
    from app.services.translation_service import TranslationService
    monkeypatch.setenv("MODEL_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("FACTORY_ADMIN_TOKEN", "test-admin-only")
    monkeypatch.setattr(registry, "DB_PATH", tmp_path / "models.sqlite")
    record = registry.save_model({
        "name": "Local translation", "api_format": "openai_chat",
        "base_url": "http://localhost:8000", "endpoint": "/v1/chat/completions",
        "model": "factory-translation", "api_key": "", "enabled": True,
    })
    registry.activate(record["id"])
    service = TranslationService()
    try:
        selected = service._resolve_provider_config("zh", "ar")
        assert selected["model"] == "factory-translation"
        assert selected["base_url"] == "http://localhost:8000"
    finally:
        import asyncio
        asyncio.run(service.close())
