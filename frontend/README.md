# AgentForge frontend

A React + Vite chat view over the conversation API (`/api/tasks`, M12). You type a request, and the agent:

1. asks what it still needs;
2. looks things up in a browser, with live steps and screenshots;
3. shows the options it found;
4. stops for your approval before any step that cannot be undone.

## Run it

```bash
npm install
npm run dev          # http://localhost:3000; /api is proxied to http://localhost:8000
```

Start the backend first (`uvicorn app.main:app` in `backend/`). To proxy to another backend, set `AGENTFORGE_API=http://host:port`.

`VITE_API_URL` is normally left empty, so the app calls `/api` on its own origin. If you set it, the backend's `CORS_ORIGINS` must allow the app's origin.

## Check it

```bash
npm run lint         # ESLint, no warnings allowed
npm test             # component tests (Vitest + Testing Library, jsdom)
npm run build        # type check + production build into dist/
```

There is also a browser end-to-end test, `backend/tests/frontend`. It loads `dist/` in headless Chromium against the real API and the offline fixture site. `bash backend/scripts/check.sh` runs all of these, frontend first.

## Layout

| Path | What it holds |
|---|---|
| `src/pages/Chat.tsx` | The chat page; `/tasks/:id` reopens a task |
| `src/hooks/useTask.ts` | One conversation: the actions, and the progress stream (reconnects while a job runs) |
| `src/components/chat/` | Transcript, message box, option cards with seat picker, approval dialog, step progress, result |
| `src/api/` | The HTTP client and the task API |
| `src/pages/Plugins.tsx` | The installed plugins, from their manifests |

The server decides the stage and the allowed actions (`actions` in every task view). The app only shows what is allowed. Choices default to a dry run, and approving needs an explicit confirmation.
