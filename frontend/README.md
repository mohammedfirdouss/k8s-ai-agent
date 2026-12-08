# AI Kubernetes Agent — Frontend

Next.js frontend for the AI Kubernetes Troubleshooting Agent. Built with
Next.js 16 (App Router), TypeScript, Tailwind CSS v4, Axios, and React Query.

Features: one-click cluster investigation with live progress steps, an AI
diagnosis card (root cause, fix, kubectl commands, confidence), and
investigation history with 👍/👎 feedback.

## Local development

```bash
npm install
cp .env.example .env.local   # point NEXT_PUBLIC_API_BASE_URL at your backend
npm run dev
```

Open http://localhost:3000. The backend must be running (default
http://localhost:8000) for investigations to work.

History and feedback come from the backend's `/history` endpoints. There is no
login; see [Access](../backend/README.md#access).

## Docker

```bash
docker build -t ai-kubernetes-agent-frontend .
docker run -p 127.0.0.1:3000:3000 ai-kubernetes-agent-frontend
```

## Structure

- `src/app/` — App Router pages, layout, React Query provider
- `src/components/` — UI components
- `src/services/api.ts` — Axios instance and API functions
- `src/hooks/` — React Query hooks
- `src/types/` — shared TypeScript types
