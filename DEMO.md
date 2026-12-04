# Run the API locally

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
SAMSARA_WEBHOOK_SECRET=demo ADMIN_BOOTSTRAP_TOKEN=demo uvicorn backend.app.main:app --port 8000
curl -s localhost:8000/healthz
```
