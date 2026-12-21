# Word-to-PDF development guide

Self-hosted FastAPI/Python 3.12 conversion service with LibreOffice headless and plain HTML/CSS/JS frontend. Preserve existing formats, 20 MB per-file limit, concurrency/timeout boundaries and no external conversion API. The hosted demo processes uploaded files server-side; never imply browser-local privacy. Use only synthetic fixtures, sanitize diagnostics, isolate temp jobs and ensure cleanup; no production configuration, paid services or dependency changes without scope justification.

## Build and test
`pip install -r backend/requirements-dev.txt`; `uvicorn app.main:app --app-dir backend --reload --port 8000`; `python -m pytest -v`; `ruff check backend tests`; `ruff format --check backend tests`. Real conversion requires LibreOffice (`soffice`); use `docker compose up --build` when available. Check existing CI and distinguish mocks from real conversions. Do not claim production isolation from unit tests.

## Execution
Review scoped open PRs and issues; prioritize P0, P1, P2, P3. Finish eligible PRs only after required checks/reviews pass, then refresh main and implement an additional scoped improvement. Pending CI does not block independent work. Use branches and PRs; link the issue and verified commit/check evidence. Avoid duplicating existing work or spending runs on status/planning only; maintain a small actionable issue backlog. Never touch other repositories or change deployment without explicit approval.
