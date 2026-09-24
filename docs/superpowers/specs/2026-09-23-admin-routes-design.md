# Admin routes + identity switch — Design Doc

> **Date:** 2026-09-23
> **Branch:** `feature/admin`
> **Status:** Approved design, awaiting spec review before implementation plan
> **Scope:** `src/api/routes/admin.py` (new), `src/api/auth.py`, `src/repo/llm_calls.py`,
> `web/` (header switch + `/admin` pages). No change under `src/rag/`.

## 1. Background

`docs/architecture.md` §6.1–6.2 đã định nghĩa 5 route `/admin/*` nhưng chưa route nào
được viết. Nền tảng đã có sẵn: `require_admin`/`AdminUser`, `record_admin_action`, bảng
`admin_actions` (enum `CHANGE_ROLE`, `DEACTIVATE_USER`, `REACTIVATE_USER` đã khai báo),
các error code `USER_NOT_FOUND`, `ADMIN_SELF_MODIFICATION`, `ADMIN_LAST_ACTIVE`, và
`LlmUsageReader` (scope là một `Select` do caller dựng).

Web UI (spec 2026-09-21) xếp trang admin vào non-goal; nay đưa vào, kèm một nút chuyển
identity User ⇄ Admin ở header. **Chưa làm đăng nhập thật** (không Firebase SDK).

## 2. Decisions (đã chốt với user)

| # | Câu hỏi | Quyết định |
|---|---------|------------|
| 1 | Nút switch làm gì | **Đổi identity giả lập** — swap bearer token giữa hai preset `dev:` |
| 2 | Cơ chế | **A. Preset token phía web**; loại B (header `X-Dev-Role` trong `auth.py`) vì mở backdoor trong file giữ toàn bộ permission surface |
| 3 | Backend | Viết đủ 5 route theo contract §6.1–6.2 |

**Ràng buộc vận hành:** với `WORKBOOKLM_AUTH__ENABLED=false` backend bỏ qua token, mọi
request là local admin — switch không có tác dụng. Switch cần:

```
WORKBOOKLM_AUTH__ENABLED=true
WORKBOOKLM_AUTH__PROVIDER=dev
WORKBOOKLM_AUTH__BOOTSTRAP_ADMIN_EMAILS=admin@local.dev
```

`dev:admin@local.dev` được provision là admin ở request đầu; `dev:user@local.dev` là user
thường. Config validator đã chặn `provider=dev` khi `environment=prod`.

## 3. Backend

### 3.1 `src/api/routes/admin.py`

Router `prefix="/admin"`, `tags=["admin"]`; **mọi handler khai báo `AdminUser`** (rule 7).
Đăng ký trong `api/app.py` cạnh các router khác.

| Method | Path | Response |
|---|---|---|
| GET | `/admin/users` | `AdminUser[]` |
| PATCH | `/admin/users/{id}` | `AdminUser` |
| GET | `/admin/notebooks` | `AdminNotebook[]` |
| GET | `/admin/usage` | `AdminUsageReport` |
| GET | `/admin/audit` | `{total, actions: AdminAction[]}` |

**`AdminUser`** (response model; tên class Python là `AdminUserResponse` để không đụng
`api.auth.AdminUser`): `id, email, display_name, role, is_active, created_at,
last_seen_at, notebook_count, cost_usd` (string decimal, tổng `llm_calls.cost_usd` theo
`user_id`, mọi thời gian). Sắp xếp `created_at` tăng dần. Không phân trang (YAGNI — số
user nhỏ ở giai đoạn này).

**`PATCH /admin/users/{id}`** — body `{role?: "user"|"admin", is_active?: bool}`; không
field nào → 422. Target không tồn tại → 404 `USER_NOT_FOUND`. Quy tắc:

| Rule | Status |
|---|---|
| Admin đổi `role`/`is_active` của chính mình | 409 `ADMIN_SELF_MODIFICATION` |
| Demote hoặc deactivate admin active cuối cùng | 409 `ADMIN_LAST_ACTIVE` |

Hai check này so sánh `user_id`/`role` nên sống trong `api/auth.py` (rule 6) — một hàm
`change_user(session, settings, *, admin, target, role, is_active)` kiểm tra, ghi audit và
gán field; handler chỉ gọi nó rồi commit. Qua HTTP, `ADMIN_LAST_ACTIVE` không thể xảy ra
(người gọi luôn là một admin active khác target), nên nó được test trực tiếp ở hàm — giữ
làm phòng thủ cho caller khác sau này.

Mỗi field thực sự đổi ghi một row `admin_actions` qua `record_admin_action`
(`target_type=user`, `target_owner_id=target.id`):
- role đổi → `change_role`, `detail={"from": old, "to": new}`
- `is_active` true→false → `deactivate_user`; false→true → `reactivate_user`

Field gửi lên nhưng không đổi giá trị → không ghi row. Commit một lần sau cùng.

**`GET /admin/notebooks`** — `id, name, description, created_at, updated_at,
owner: {id, email}, source_count`. Sắp xếp `updated_at` giảm dần. Chỉ đọc metadata nên
không ghi audit (audit dành cho đọc *nội dung*, đã có trong `owned_notebook`).

**`GET /admin/usage`** — query `group_by=user|model|operation` (mặc định `user`),
`since`, `until` (cùng mặc định và cùng lỗi `USAGE_INVALID_WINDOW` như `/me/usage` —
tái dùng helper window của `routes/usage.py`, chuyển nó ra chỗ dùng chung nếu cần).
Scope là `select(LlmCall)` không lọc (hàm `all_llm_calls()` mới trong `api/auth.py`, cạnh
`visible_llm_calls`, để "của ai" vẫn chỉ được trả lời ở một file). `LlmUsageReader` thêm
`by_user()` (outer join `User`, label = email) và `by_model()` (không label). Response:

```json
{
  "window": {"since": "...", "until": "..."},
  "group_by": "user",
  "totals": {"calls", "input_tokens", "output_tokens", "cost_usd", "unpriced_calls"},
  "groups": [{"key": "uuid|str|null", "label": "email|null", "calls", "input_tokens",
              "output_tokens", "cost_usd", "unpriced_calls"}]
}
```

`totals` lồng như `/me/usage` (changelog v1.14), không phẳng như ví dụ cũ ở §6.2 — cập
nhật §6.2 cho khớp. Group `key=null` (user đã xoá, eval/CLI) giữ nguyên, không gộp.

**`GET /admin/audit`** — query `admin_user_id, target_type, target_id, since, until,
limit` (mặc định 50, 1..500). Newest first. `total` là count với cùng filter (trước
limit). Mỗi action: `id, admin {id, email}, action, target_type, target_id,
target_owner {id, email} | null, detail, created_at`. Read-only; không có route xoá.

### 3.2 Tests — `tests/unit/api/test_admin.py`

Chạy trên SQLite in-memory như các test API khác, dùng helper `dev:<email>` của
`tests/conftest.py`:
- Non-admin gọi từng route → 403 `AUTH_FORBIDDEN`.
- `GET /admin/users` trả `notebook_count`, `cost_usd` đúng.
- PATCH: đổi role ghi `change_role` với detail; deactivate/reactivate ghi đúng action;
  PATCH không đổi gì → không ghi row; body rỗng → 422; id lạ → 404.
- Tự sửa mình → 409 `ADMIN_SELF_MODIFICATION`; demote admin active cuối → 409
  `ADMIN_LAST_ACTIVE` (gọi `change_user` trực tiếp).
- User bị deactivate → request kế tiếp 403 `AUTH_ACCOUNT_DISABLED`.
- `/admin/notebooks` thấy notebook của mọi user kèm owner.
- `/admin/usage` ba kiểu `group_by`, group `null`, tổng groups = totals.
- `/admin/audit` lọc theo từng filter, `limit`, thứ tự newest first.

## 4. Web

### 4.1 Identity switch

`lib/token-store.tsx` giữ thêm hai preset (localStorage, sửa được):
`workbooklm.preset.user` = `dev:user@local.dev`, `workbooklm.preset.admin` =
`dev:admin@local.dev`. Token hiện hành vẫn là `workbooklm.token` — mọi hook dữ liệu
không đổi.

Header: segmented switch **User | Admin** trước `AuthMenu`. Bấm một bên → `setToken(preset)`.
Bên nào sáng được suy ra bằng so khớp token hiện hành với preset (token tay khác cả hai →
không bên nào sáng). `AuthMenu` thêm hai ô sửa preset. Link **Admin** hiện khi `/me`
trả `role=admin` (một hook `useMe()` fetch lại khi token đổi) — đúng nguồn sự thật (D17)
thay vì tin vào vị trí của switch.

Đổi identity khi đang ở trang notebook của người khác sẽ ra 404 — hành vi đúng, không xử
lý thêm.

### 4.2 `/admin` pages

`app/admin/layout.tsx` với tab nav: Users · Notebooks · Usage · Audit
(`/admin/users` là mặc định; `/admin` redirect về đó).

- **Users** — bảng: email, tên, role (select), active (toggle), notebooks, cost, last
  seen. Đổi → PATCH, lỗi 409 hiển thị bằng `describeError` ngay dòng đó. Dòng của chính
  mình disable control.
- **Notebooks** — bảng: tên (link `/notebooks/{id}`, mở được nhờ admin bypass + audit),
  owner, sources, updated.
- **Usage** — chọn `group_by` + khoảng ngày, bảng groups + dòng tổng; tái dùng
  formatter/bảng trong `components/usage.tsx` nếu vừa.
- **Audit** — bảng newest first, filter target_type + khoảng ngày, nút "Load more"
  tăng `limit`.

403 từ bất kỳ trang admin → khối thông báo "Identity hiện tại không phải admin — bật
Admin ở header; backend cần `AUTH__ENABLED=true`, `PROVIDER=dev`,
`BOOTSTRAP_ADMIN_EMAILS` chứa email preset admin."

## 5. Docs & config

- `src/.env.example`: comment block ở mục AUTH mô tả 3 dòng bật chế độ switch.
- `web/README.md`: mục ngắn về switch.
- `docs/architecture.md` §6.2: sửa ví dụ `/admin/usage` cho khớp shape `totals` lồng;
  changelog một dòng.

## 6. Non-goals

Đăng nhập thật (Firebase SDK), xoá user, phân trang `/admin/users`/`/admin/notebooks`,
`cost_tracking_enabled`, admin xoá notebook từ trang admin (route `DELETE /notebooks/{id}`
đã có, admin bypass sẵn — không cần UI riêng lúc này).
