# Factory deployment / 工厂一键部署

## Requirements

Linux host with Docker Engine, Docker Compose v2, Python 3, available disk and network on initial install. For GPU acceleration install NVIDIA drivers and NVIDIA Container Toolkit. PolyTalk's underlying model services and voice packages require their own compatible weights and licenses.

## Start (development / test)

```bash
git clone https://github.com/HuoBingBing/polytalk.git
cd polytalk
git checkout develop/factory-mvp
bash deploy/one-click.sh
```

First execution creates `.env` and `config/config.yaml` if missing, generates random `FACTORY_ADMIN_TOKEN` and `MODEL_SECRET_KEY`, builds Docker images, installs default Piper voices (requires first-time Internet), and starts services on port 9000.

To administer models, browse `/static/model-admin.html` on the same host, enter the token from your server's `.env`, add an OpenAI-compatible (or supported Anthropic/Gemini) provider, test it, and click **启用**. Model API Keys are encrypted at rest in a persistent Docker volume and never returned through the admin API. **Do not overwrite or rotate MODEL_SECRET_KEY without a key rotation plan**; existing ciphertext becomes unreadable. Model management currently affects **MT translation**, not ASR or TTS.

## Production safety

1. Disable `mock_mode` separately for ASR/MT/TTS. Mock demonstrations are not real translations.
2. Publish the app only behind HTTPS/WSS with authentication. Restrict the model admin endpoint to a management VPN or private network. The initial single administrator token is a bootstrap mechanism, not full enterprise RBAC.
3. Use a locally licensed ASR model, locally licensed MT model via OpenAI-compatible API, and compatible Chinese + Egyptian Arabic TTS voices; actual dialect coverage must be validated.
4. No provider key or real employee recording belongs in this public repository. Review AGPL-3.0 obligations and any model/voice licenses.
5. Backup `model_registry_data`, `media/output`, application configuration and key material securely. Keep encryption key backups separate from database backups.
6. Only the MT model registry is dynamically configured; upstream STT and TTS are configured through environment/config files.

## Diagnostics and restart

```bash
docker compose ps
docker compose logs --tail=100 polytalk
curl -fsS http://127.0.0.1:9000/api/health
docker compose restart
```

## Offline acceptance

Perform first-time downloads while online and check image availability with `docker images`. Save all container images and model weights to offline media if a new host must be provisioned without Internet. Verify no provider points outside the factory LAN, no remote model fetch occurs at startup, and login + bidirectional audio, translation, playback and recordings survive a total WAN disconnect **and a restart**. The repository alone does not establish that offline voice/model bundles are complete.

## Bootstrap factory employees (administrator only)

After running `deploy/one-click.sh`, copy `FACTORY_ADMIN_TOKEN` locally from the server's `.env` file. Never paste the token into chat or commit it to Git.

```bash
# On the server (replace EXAMPLE values; use the generated token from .env)
curl -X POST http://127.0.0.1:9000/api/factory/bootstrap/employees \
  -H "Authorization: Bearer YOUR_GENERATED_FACTORY_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"tenant":"egypt-factory","username":"factory-manager","display_name":"Factory Manager","password":"REPLACE_WITH_STRONG_PASSWORD","role":"manager","preferred_language":"zh-CN"}'
```

Employees open `/static/factory-chat.html`, enter tenant, username and password. Admins configure MT at `/static/model-admin.html`. Bootstrap provisioning requires the administrator bearer token. Model administration is limited to MT for now.

**Network:** Compose binds to `127.0.0.1:9000` by default to avoid exposing employee login and administrator token over plaintext. Configure an authenticated TLS reverse proxy before granting factory-LAN access. The insecure direct binding can be changed using `FACTORY_BIND_ADDRESS` for local isolated experiments only.
