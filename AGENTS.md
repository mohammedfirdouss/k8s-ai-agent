# AGENTS.md

- `backend/` is FastAPI, `frontend/` is Next.js. See each README for how to run and test it.
- History is a local SQLite file (`backend/app/services/history.py`). There is no hosted backend and no login.
- With no login, keep the app reachable only from its own machine: don't widen `ALLOWED_HOSTS` or the `127.0.0.1` port bindings by default.
- Scope every history query to the user id, so that a login can be added later.
- Anything sent to the LLM goes through `app/kubernetes/redact.py` first.
