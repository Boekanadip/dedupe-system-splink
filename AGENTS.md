# AGENTS.md

## Commands (Windows, repo root)
- Setup: `python -m venv .venv` then `.venv\Scripts\pip install -r requirements.txt` (`-r requirements-dev.txt` for tests/lint).
- FastAPI (Nexus backend): `.venv\Scripts\python.exe -m uvicorn api.app:app --host 127.0.0.1 --port 8000`
- Nexus frontend: `cd nexus-data-intelligence-live && npm install && npm run dev` (port 5174, proxies `/api` + `/health` to `:8000`).
- Frontend build: `cd nexus-data-intelligence-live && npm run build`
- Streamlit UI: `.venv\Scripts\streamlit run app.py` (entrypoint is root `app.py`, not `pages/app_streamlit.py`).
- Tests: `.venv\Scripts\pytest -q` or single file ` .venv\Scripts\pytest tests/test_nexus_api.py -q`.
- Pipeline: `.venv\Scripts\python.exe -m src.run_all` (`--sample` smoke, `--full` full run). Individual steps are `python -m src.<module>`.
- Quick compile check: `python -m py_compile src/*.py api/app.py`

## Layout / entrypoints
- `api/app.py`: FastAPI app and `/api/*` endpoints used by Nexus.
- `nexus-data-intelligence-live/`: React/Vite dashboard (real frontend package). Root `package.json` is not the dashboard.
- `app.py` + `pages/`: Streamlit UI.
- `src/`: dedup pipeline and core logic (`run_all.py` orchestrates; `config.py` holds paths/thresholds; `splink_model.py` trains/scores; `standardize.py`, `clustering.py`, etc.).
- `scripts/`: operational/diagnostic scripts; `notebooks/`: experiments/ad-hoc analysis. `tests/` contains pytest tests plus some manual DB/integration-style scripts.

## Repo-specific gotchas
- `data/`, `outputs/`, `models/` are local gitignored working artifacts; do not assume they are clean or disposable.
- Pipeline staging is real: `src.config` writes pipeline artifacts to `outputs/.staging/` when `PIPELINE_STAGING=1` and commits via `finalize_staged()`. Use `active_path()`/atomic write helpers; don't write pipeline outputs directly when extending pipeline steps.
- Nexus local dev auth: set `NEXUS_LOCAL_DEV_AUTH=true` for loopback-only no-login dev. Do not enable bypass on public hosts; hosted mode expects Supabase bearer token + allowlisted UUIDs.
- Upload validation currently requires mappable dataset columns; `record_id` is auto-created when missing by API upload prep, but downstream dedup quality depends on mapped identity/contact columns.
- Makefile targets exist but some are stale vs README/code (e.g. Streamlit path, direct script paths). Prefer README/actual module paths.
- CI (`.github/workflows/ci.yml`): pytest with coverage over `src,api,ui` and flake8/black checks on `src/ api/ ui/` (Python 3.11).
