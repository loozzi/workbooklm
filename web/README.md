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

## Identity switch (User ⇄ Admin)

Real sign-in is not built yet. The **User | Admin** switch in the header swaps the
bearer token between two presets, `dev:user@local.dev` and `dev:admin@local.dev`
(editable at the bottom of the key menu). It only has an effect when the backend runs
the dev verifier and knows the admin email — in `src/.env`:

```bash
WORKBOOKLM_AUTH__ENABLED=true
WORKBOOKLM_AUTH__PROVIDER=dev
WORKBOOKLM_AUTH__BOOTSTRAP_ADMIN_EMAILS=admin@local.dev
```

With `AUTH__ENABLED=false` every request is the local admin whatever the switch says.
The **Admin** link appears when `/me` reports `role: admin`, not when the switch is on
Admin — the backend decides.

## Mocktest checklist

1. Key menu (top right): empty → Test /me shows `local@workbooklm.dev · admin`; bogus token → red `AUTH_INVALID_TOKEN`.
2. Notebooks: create from the dialog → card appears; paging when there are more than 12; delete from the card's hover icon. Edit the name and description from the card's pencil or the pencil next to the name inside a notebook: only changed fields are sent (PATCH), an emptied description clears it, and Save with nothing changed just closes.
3. Sources (right column): upload or drag-and-drop `.pdf/.txt/.md` → `Queued` → polls every 2s → `Ready` with chunk count; re-ingest; delete; download (sends the bearer token: the proxy resolves the backend's redirect to the presigned URL when asked with `x-workbooklm-resolve-redirect: 1`, and the file opens in a new tab — so it works with auth enabled too).
4. Web link: paste a URL → `Queued` → the worker fetches it → `Ready`; the same link again (even with `utm_*` or a trailing slash) → `SOURCE_DUPLICATE`; `ftp://…` → `SOURCE_INVALID_URL`. An unreachable page ends as `Failed` with the reason.
5. Chat (middle column, with the chat list as the left sidebar): New chat → ask (Enter sends, Shift+Enter breaks the line) → stage label → streamed markdown with a caret → meta line (model · seconds · chunks) → history refresh without a blank beat; Stop → `stopped early`; Retry after a drop replays the thread from the start. Sessions with more than 10 messages show all of them. The first answered question names a new chat (`title` event). Rename with the pencil next to the chat name or on a row of the chat list: Enter or clicking away saves, Escape cancels, an empty name clears it back to "Untitled chat". The open chat is kept in `?session=` (replaceState, so no extra Back steps): a reload or a shared link reopens it, and a link to a chat that is not in this notebook falls back to the newest one. A question whose run failed shows "No answer — this run failed." under it with Ask again, which sends it as a new question; the failed one stays in the transcript but is not sent to the model as history.
6. Citations: every `[n]` renders as a chip (accent = verified, grey = unverified, faded = citation event not arrived yet). Clicking one opens a card with the claim, the cited passage(s) from `GET /notebooks/{id}/chunks` (page and section path, "Show more" for long ones), the verified badge and support score; the source name highlights and scrolls to it in the left panel. A passage whose source was re-ingested or deleted since shows a "no longer exists" note instead.
7. Usage (header → Usage for the account; inside a notebook, Usage at the bottom of the chat sidebar — or the chart icon in the chat header on small screens — opens that notebook's report in a modal, where a chat row opens the chat): cost, calls and tokens for 7 days / 30 days / all time; by notebook (`GET /me/usage`) with deleted notebooks in one "Other" row, and per notebook by chat (`GET /notebooks/{id}/usage`) with deleted chats and calls that predate the ledger's chat link in "Other"; both also by pipeline step. A cost prefixed `≥` includes calls on a model missing from the price table. Chats that made no LLM call in the period are not listed. A chat row opens that chat (`/notebooks/{id}?session=…`).
8. Dark mode follows the OS; below the `lg` breakpoint Sources and Chat become tabs and the chat list moves into a dropdown on the chat name.
9. Admin (dev auth as above): switch to **User** → no Admin link, `/admin/users` shows the "not an administrator" hint; switch to **Admin** → Admin link. Users: change a role or toggle Active (your own row is locked; the other identity must have made one request to exist). A disabled user's next request is `AUTH_ACCOUNT_DISABLED`. Notebooks lists every owner's; opening another user's writes an audit row. Usage groups the whole ledger by account / model / step, with deleted accounts and eval/CLI calls in "Other". Audit shows role and status changes and cross-account reads, newest first, filterable by target.
