# Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
SAMSARA_WEBHOOK_SECRET=demo python3 -m backend.app.cli create-user --email manager@example.test --password manager-password-1 --name "Dana Whitfield" --role fleet_manager
SAMSARA_WEBHOOK_SECRET=demo uvicorn backend.app.main:app --port 8000
```

Open <http://localhost:8000/ui> and sign in as `manager@example.test`. Import
`backend/tests/fixtures/vehicle_master_sample.csv` under **FSMA reports**, then run the browser test
(which seeds ten minutes of warm readings and drives the whole flow) with:

```bash
python -m pytest -q backend/tests/test_ui_browser.py
```
