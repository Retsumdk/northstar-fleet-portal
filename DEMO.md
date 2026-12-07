# Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
SAMSARA_WEBHOOK_SECRET=demo JWT_SECRET=local-demo uvicorn backend.app.main:app --port 8000
```

Open http://localhost:8000/ui and sign in. Create any accounts you need first:

```bash
python -m backend.app.cli create-user --email dispatcher@example.com --password local-demo-1 --name "M. Okafor" --role dispatcher
```

`GET /healthz` answers `ok`; the API's own docs are at `/api/docs`; `python -m pytest` proves the
build. The screens are at `/ui` (the root redirects there) — dispatcher, driver and fleet manager
views appear according to the role you sign in with.
