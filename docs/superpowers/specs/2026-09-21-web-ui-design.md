# /web UI — Design Doc (mocktest client for the existing API)

> **Date:** 2026-09-21
> **Branch:** `feature/web-ui`
> **Status:** Approved design, awaiting spec review before implementation plan
> **Scope:** New top-level `/web` (Next.js) ngang cấp `/src`. No change to `src/`.

## 1. Background

Backend đã có: notebooks CRUD + list page, sources (multipart upload
`POST /notebooks/{id}/sources`, add-url `POST /notebooks/{id}/add-url`,
list, `GET .../sources/status` polling, reingest, delete, download),
chat (`POST /notebooks/{id}/chat` → 202 `{thread_id, session_id}` +
`GET /chat/threads/{id}/events` SSE với các frame
`status/token/citation/done/error`, history messages, rename/delete
session), auth (`AUTH_ENABLED=false` → local admin không token,
`provider=dev` → `Bearer dev:<email>`), `GET /me`.

Hai ràng buộc quyết định design, phát hiện khi đọc code:

1. Backend **không có CORS middleware** (`src/api/app.py` không gắn
   `CORSMiddleware`) — browser gọi thẳng `localhost:8000` sẽ rớt CORS.
2. SSE endpoint đọc token qua header `Authorization: Bearer`, nhưng
   native `EventSource` **không set được custom header**.

## 2. Decisions (đã chốt với user)

| # | Câu hỏi | Quyết định |
|---|---------|------------|
| 1 | Auth mocktest | Ô nhập token tay, lưu localStorage (để trống = no-auth local admin; nhập `dev:<email>` hoặc Firebase ID token) |
| 2 | Chat | Full SSE streaming (POST → thread → stream token realtime + Stop button) |
| 3 | Sources | Full (upload + add-url + list + status polling + reingest + delete + download) |
| 4 | Stack | App Router + TypeScript + Tailwind + shadcn/ui |
| 5 | Cách gọi API | **A. Route Handlers proxy** (loại B rewrites, C bật CORS trong `src/`) |
| 6 | Docker cho web | Chưa — chỉ `make web` + `npm run dev` (YAGNI) |

## 3. Layout

```text
web/
├── package.json            # next, react, typescript, tailwind, shadcn deps
│                           # (class-variance-authority, clsx, tailwind-merge,
│                           #  lucide-react, @radix-ui/react-slot, -dialog, -tabs)
├── tsconfig.json
├── next.config.ts          # không rewrites; chỉ env WORKBOOKLM_API_URL
├── tailwind.config.ts
├── components.json         # shadcn
├── .env.example            # WORKBOOKLM_API_URL=http://localhost:8000
├── app/
│   ├── layout.tsx          # TokenBar global + TokenProvider
│   ├── page.tsx            # list notebooks + create dialog + delete
│   ├── notebooks/[id]/page.tsx  # tabs Sources | Chat
│   └── api/[...path]/route.ts   # catch-all proxy (GET/POST/PATCH/DELETE)
├── components/             # token-bar, notebook-*, source-*, chat-*
│                           # (shadcn: button, input, dialog, table, tabs, badge, card)
└── lib/
    ├── api.ts              # apiFetch qua /api proxy, không hardcode backend URL
    ├── token-store.tsx     # TokenContext + localStorage
    └── use-chat-thread.ts  # SSE fetch + ReadableStream parser + reconnect
```

`src/` không đổi một dòng. `Makefile` thêm target `make web`
(`cd web && npm run dev -- -p 3000`).

## 4. Proxy + auth + SSE

- `lib/api.ts`: mọi call đi `/api/...` kèm `Authorization` từ
  TokenContext. Client không bao giờ thấy `WORKBOOKLM_API_URL`.
- `app/api/[...path]/route.ts`: forward method + query + **raw body**
  (passthrough `FormData` nguyên cho upload multipart — không parse JSON
  mù), giữ nguyên backend status, stream body trực tiếp cho SSE,
  `dynamic = 'force-dynamic'`. `WORKBOOKLM_API_URL` server-only.
- TokenBar: input + Save/Clear + Test (`GET /me`).
- `use-chat-thread(threadId)`: `fetch` với `Accept: text/event-stream` +
  `Authorization` (được vì fetch set header, EventSource thì không);
  parse frame `id:/event:/data:`, state `status/tokens/citations/done|error`;
  reconnect gửi `Last-Event-ID` từ id cuối; Stop =
  `DELETE /chat/threads/{id}`.

## 5. Screens & data flow

- `/`: `GET /notebooks` (prev/next đơn giản) + dialog tạo (`POST
  /notebooks`) + xóa (`DELETE /notebooks/{id}`).
- `/notebooks/[id]` tab Sources: upload (`POST .../sources` multipart) +
  add-url (`POST .../add-url {url}`) + bảng (`GET .../sources`) + polling
  `GET .../sources/status` mỗi 2s khi `in_progress` + reingest/delete/
  download từng dòng.
- `/notebooks/[id]` tab Chat: sessions (`GET/POST .../chat/sessions`,
  rename/delete) + history (`GET /chat/sessions/{sid}/messages`) + ask
  (`POST .../chat {message, session_id}` → thread → hook SSE) +
  citations dưới bubble (`[n]` claim + badge verified).

## 6. Errors, config, testing, non-goals

- Lỗi backend `{"error":{"code","message"}}` giữ nguyên status qua proxy;
  UI hiện `code + message`. `AUTH_TOKEN_EXPIRED` → hint refresh token;
  `AUTH_INVALID_TOKEN` → hint paste lại.
- Không cần `NEXT_PUBLIC_*` vì client không gọi backend trực tiếp.
- Test = checklist tay: CRUD notebook, upload pdf/txt → processed, ask →
  token stream + citations, Stop, token sai/hết hạn. Không automated test
  cho web phase này.
- Non-goals: summary route (backend còn trống), trang admin, Firebase SDK
  login (chỉ paste token), polish mobile, Docker/CI cho web.
