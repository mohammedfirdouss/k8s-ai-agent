# AI Kubernetes Troubleshooting Agent — Backend

FastAPI backend that inspects a cluster (pods, logs, events, deployments,
networking) with kubectl and asks an LLM (Claude by default, or any model via
OpenRouter; see `LLM_PROVIDER` in `.env.example`) for a root cause,
fix, and confidence score.

## Run locally

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in values
uvicorn app.main:app --reload --port 8000
```

Then check: http://localhost:8000/health

## Access

There is **no login**: anyone who can reach the backend can read what its
kubeconfig can read. So it should only be reachable from your own machine:

- Uvicorn listens on `127.0.0.1` by default, and Docker Compose publishes the
  port there. Don't start it with `--host 0.0.0.0` outside a container.
- Requests must be addressed to a name in `ALLOWED_HOSTS` (default
  `localhost,127.0.0.1`). This stops websites you visit from reaching the
  backend through DNS rebinding. It is not a login: a program on another
  machine can fake the name, so the port must stay private too.

## API

| Method | Path | Description |
| --- | --- | --- |
| GET | `/health` | Liveness check |
| GET | `/clusters` | kubeconfig contexts available to the backend |
| POST | `/investigations` | Body `{"context": "<optional>"}`. Starts a background investigation and returns `{"investigation_id"}` (202) |
| GET | `/investigations/{id}` | Live progress, plus `result` (diagnosis + evidence) once `running` is false |
| GET | `/history` | The 10 most recent investigations, newest first |
| GET | `/history/{id}` | One saved investigation with its full diagnosis and feedback |
| PUT | `/history/{id}/feedback` | Body `{"rating": "helpful" or "not_helpful", "note": "<optional>"}`. Without `note`, a saved note is kept; `null` removes it |

Investigations run on a small thread pool (4 at once, 2 per user). Finished
results stay available from `GET /investigations/{id}` for 10 minutes; after
that, read them from `GET /history/{id}`.

## History

Finished investigations are saved to a SQLite file, `data/history.db` by default
(set `HISTORY_DB_PATH` to move it). It holds diagnoses, which quote redacted logs
and events, so treat it as private. If it can't be written, the investigation
still completes and the response says `"saved": false`.

To back it up, stop the backend and copy the file. With Docker Compose:

```bash
docker compose stop backend
docker compose cp backend:/data/history.db history-backup.db
docker compose start backend
```

`docker compose down` keeps the history; `docker compose down -v` deletes it.

## Agent tools

After collecting the standard evidence, the model may call read-only kubectl
tools to dig deeper, for example reading a pod's YAML to see its command,
probes or env. It gets up to `AGENT_MAX_TOOL_CALLS` calls per investigation
(default `0`, meaning single-shot diagnosis). Tool use is experimental: the evals
support it (`python -m evals.run` compares against `--no-tools`), but it has not been measured yet.

The model never writes kubectl commands itself. It picks from four tools
(`describe`, `get_yaml`, `list`, `logs`) and fills in typed arguments:

- Kinds come from an allowlist that excludes Secrets.
- Names must be valid Kubernetes names, so nothing can be passed as a flag.
- Every output is redacted and truncated before the model sees it.

The commands the agent ran are returned as `commands_run` and shown in the UI.

Pod logs, event messages and agent tool output are scrubbed of likely secrets (URL
credentials, tokens, values of password-like keys in env, YAML and JSON, private keys)
before they are sent to the LLM. This is pattern matching, so it has limits both ways:

- A secret can still get through under an innocent-looking name, in plain prose, as a
  separate argument (`--password x`), or where it looks like an image tag or an error
  (`user/token:x`, `InvalidToken: x`).
- Some harmless text is hidden when its name sounds secret, such as part of the event
  message for a volume called `token-vol`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Evals

`evals/` measures how often the agent diagnoses the
[test scenarios](../k8s-test-scenarios) correctly. Each diagnosis is scored
against a rubric: did it name the broken workload, give the right cause and
give the right fix?

```bash
# Replay recorded kubectl output (no cluster needed; uses the LLM in .env)
python -m evals.run --repeat 3

# Re-record fixtures from a dedicated test cluster (after changing inspectors)
kind create cluster --name k8s-ai-test
python -m evals.run --live --context kind-k8s-ai-test --record
```

`--no-tools` runs single-shot diagnosis (no agent tool calls) for comparison.

Fixtures (`evals/fixtures/`) store raw kubectl output, so replay runs the real
inspectors and inspector changes get evaluated too. Results are written to
`evals/results/` (gitignored). `--min-pass 0.8` makes the run exit non-zero
below an 80% pass rate, for CI.

## Run with Docker

```bash
cd backend
docker build -t k8s-ai-agent-backend .
docker run -p 127.0.0.1:8000:8000 --env-file .env \
  -e HISTORY_DB_PATH=/data/history.db -v k8s-ai-agent-history:/data \
  k8s-ai-agent-backend
```

## Project layout

```
app/
  main.py            # app factory, CORS, allowed hosts, logging
  api/routes.py      # HTTP endpoints
  core/config.py     # settings from env vars / .env
  core/auth.py       # who is calling (one local user; a login would go here)
  kubernetes/        # kubectl runner, cluster inspectors, secret redaction
  ai/                # prompt building + LLM analysis
  services/          # investigation orchestration, progress, history
  models/schemas.py  # Pydantic request/response models
```
