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

1. Key menu (top right): empty → Test /me shows `local@workbooklm.dev · admin`; bogus token → red `AUTH_INVALID_TOKEN`.
2. Notebooks: create from the dialog → card appears; paging when there are more than 12; delete from the card's hover icon.
3. Sources (left panel): upload or drag-and-drop `.pdf/.txt/.md` → `Queued` → polls every 2s → `Ready` with chunk count; re-ingest; delete; download (works with auth disabled; with auth enabled the plain link has no header and returns 401 JSON — use no-auth mode for download).
4. Web link: paste a URL → `Queued` → the worker fetches it → `Ready`; the same link again (even with `utm_*` or a trailing slash) → `SOURCE_DUPLICATE`; `ftp://…` → `SOURCE_INVALID_URL`. An unreachable page ends as `Failed` with the reason.
5. Chat (right panel): New chat → ask (Enter sends, Shift+Enter breaks the line) → stage label → streamed markdown with a caret → meta line (model · seconds · chunks) → history refresh without a blank beat; Stop → `stopped early`; Retry after a drop replays the thread from the start. Sessions with more than 10 messages show all of them.
6. Citations: every `[n]` renders as a chip (accent = verified, grey = unverified, faded = citation event not arrived yet). Clicking one opens a card with the claim, verified badge, support score and the cited source(s); "show in sources" highlights and scrolls to the source in the left panel. The card shows no passage text: the API returns chunk ids only.
7. Dark mode follows the OS; below the `lg` breakpoint Sources and Chat become tabs.
