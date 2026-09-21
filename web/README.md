# WorkbookLM web (mocktest client)

Next.js client for the existing FastAPI backend. No part of `src/` is touched.

## Run

```bash
make up && make migrate   # backend stack (from repo root)
make api                  # backend on http://localhost:8000 (terminal 2)
make worker               # ingestion worker (terminal 3)
make web                  # this UI on http://localhost:3000 (terminal 4)
```

`WORKBOOKLM_API_URL` (in `web/.env.local`, default `http://localhost:8000`)
points the proxy at the backend. The browser only ever calls `/api/...`.

## Mocktest checklist

1. Token bar: empty → Test shows `local@workbooklm.dev (admin)`; bogus token → red `AUTH_INVALID_TOKEN`.
2. Notebooks: create → appears; paging prev/next; delete with confirm.
3. Sources: upload `.txt` → row `pending` → polls every 2s → `processed`; re-ingest; delete; download link (works with auth disabled; with auth enabled the plain link has no header and returns 401 JSON — use no-auth mode for download).
4. Add URL: shows `ADD_URL_UNSUPPORTED` until the backend implements `POST /notebooks/{id}/add-url`.
5. Chat: new session → ask → status/tokens/citations stream → done line → history refresh; Stop → `stopped early`; Retry after a drop replays the thread from the start (backend replays from beginning by default).
