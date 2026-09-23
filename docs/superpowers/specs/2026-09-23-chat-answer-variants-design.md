# Retry câu trả lời + branching hội thoại — Design Doc

> **Date:** 2026-09-23
> **Branch:** `feature/answer-variants` (tách từ `main` sau khi `feature/latency-budget` merge)
> **Status:** Approved design, awaiting spec review before implementation plan
> **Scope:** `src/models/chat.py`, `src/repo/chat.py`, `src/services/chat_answers.py`,
> `src/api/routes/chat.py`, một migration, và `web/`. Không đụng `src/rag/`.

## 1. Bối cảnh

Hôm nay một turn là một row `chat_messages` với `role` (`user` | `assistant`), và DB cấm
hai row cùng `position` trong một session:

```python
UniqueConstraint("session_id", "position", name="uq_chat_messages_session_id_position")
```

Retry sinh N câu trả lời cho cùng một câu hỏi, nên ràng buộc đó phải đổi. Và vì người dùng
có thể retry một câu trả lời **ở giữa** cuộc hội thoại, các turn phía sau — vốn dựa trên câu
trả lời cũ — không còn đúng nữa. Đó là branching, và branching không phải là thứ một cờ
`is_active` trên mỗi row mô tả được: cờ boolean trả lời "variant nào của turn này đang hiện",
còn câu hỏi thật là "đường đi nào từ gốc tới lá đang là cuộc hội thoại hiện tại".

Chỉ có hai FK đang trỏ vào `chat_messages.id`: `chat_citations.message_id` và
`llm_calls.message_id` (ON DELETE SET NULL). Không có gì khác — đã grep toàn bộ `src/`.

## 2. Decisions (đã chốt với user)

| # | Câu hỏi | Quyết định | Loại bỏ |
|---|---------|------------|---------|
| 1 | Mô hình dữ liệu | Bảng riêng `chat_answers`, một row mỗi lần trả lời | `variant_index` + `is_active` phẳng trên `chat_messages`; `parent_message_id` self-FK |
| 2 | Phạm vi retry | Chạy lại toàn bộ pipeline (retrieval + generation) | Tái dùng `retrieved_chunks_json`, chỉ gọi lại LLM |
| 3 | Retry giữa cuộc | Branching đầy đủ — mỗi variant mang nhánh riêng | Chỉ cho retry turn cuối; ẩn các turn phía sau |
| 4 | `ChatRole` | Bỏ hẳn; role *là* bảng nào | Giữ assistant row làm "slot" rỗng |
| 5 | Ledger | `llm_calls.message_id` → `answer_id` | Giữ `message_id`; giữ cả hai cột |

## 3. Schema

```text
chat_messages                       chat_answers
  id                                  id
  session_id                          message_id      FK -> chat_messages.id  CASCADE
  parent_answer_id  FK -> answers     variant_index   int
     ON DELETE CASCADE                content         text
     NULL = câu hỏi đầu tiên          model_name      varchar(100) NULL
  content           text              stopped         bool
  depth             int               retrieved_chunks_json  JSON NULL
  CHECK(depth >= 1)                   UNIQUE(message_id, variant_index)
                                      CHECK(variant_index >= 1)
                                      INDEX(message_id, variant_index)

chat_sessions
  active_answer_id  FK -> chat_answers.id  ON DELETE SET NULL
```

Cả hai bảng mang `TimestampMixin` như phần còn lại của `models/` — `chat_answers.created_at`
là thứ UI hiện đang hiển thị cho một câu trả lời, và là khoá phụ của quy tắc "đi xuống tìm lá"
ở §6.

Cây xen kẽ: **câu hỏi → N câu trả lời → mỗi câu trả lời có M câu hỏi tiếp theo.**

Ba thao tác, mỗi thao tác một câu lệnh:

- **Retry** — `INSERT chat_answers(message_id = cùng câu hỏi, variant_index = max+1)`.
  Không đụng `chat_messages`, không đụng hình dạng cây.
- **Chọn variant** — `UPDATE chat_sessions SET active_answer_id = ...`. Một con trỏ duy
  nhất, nên trạng thái "hai nhánh cùng active" không biểu diễn được.
- **Hỏi tiếp** — `INSERT chat_messages(parent_answer_id = answer đang active)`.

### Vì sao bỏ `ChatRole`

Cột `stopped`, `model_name` và `retrieved_chunks_json` hiện nằm trên `ChatMessage` nhưng chỉ
có nghĩa với assistant — chúng nullable vì *không áp dụng*, không phải vì thiếu dữ liệu. Tách
bảng làm ba cột đó về đúng chỗ. `role` biến mất cùng lúc: một enum ít đi là một chỗ ít hơn để
quên kiểm tra.

### `depth` thay `position`

`position` cũ vừa là khoá sắp xếp vừa là ràng buộc duy nhất. Trong cây, hai nhánh khác nhau
đều có độ sâu 3, nên tính duy nhất mất nghĩa. `depth` giữ lại **chỉ để hiển thị** (đánh số turn
trong UI); thứ tự thật của transcript là đường đi từ gốc tới `active_answer_id`.

`UniqueConstraint(session_id, position)` và `Index(session_id, position)` bị bỏ. Thứ thay thế
chúng về mặt toàn vẹn là `UNIQUE(message_id, variant_index)`.

## 4. Migration

Một revision, `chat_answers_and_branching`. Các bước, theo thứ tự:

1. `CREATE TABLE chat_answers`.
2. Với mỗi row `chat_messages` có `role = 'assistant'`: insert một `chat_answers` với
   `variant_index = 1`, mang theo `content`, `model_name`, `stopped`,
   `retrieved_chunks_json`; `message_id` = row user ngay trước nó theo `position` trong
   cùng session.
3. `chat_citations`: thêm `answer_id`, backfill từ `message_id` (assistant row → answer vừa
   tạo), rồi drop `message_id`. Đổi `uq_chat_citations_message_id_ordinal` →
   `uq_chat_citations_answer_id_ordinal`, và index tương ứng.
4. `llm_calls`: thêm `answer_id` FK SET NULL, backfill tương tự, drop `message_id`.
   Cột `session_id` giữ nguyên — nó tồn tại chính vì một run thất bại không có answer.
5. `chat_messages`: thêm `parent_answer_id`, backfill = answer của cặp Q/A ngay trước; thêm
   `depth`, đánh số 1..N theo thứ tự `position` của **các user row** trong session. Không dùng
   công thức `(position + 1) / 2`: một run thất bại để lại câu hỏi không có câu trả lời, và
   công thức đó lệch từ chỗ ấy trở đi. Rồi xoá các assistant row; drop `role`,
   `model_name`, `stopped`, `retrieved_chunks_json` và `position`; `content` giữ nguyên; drop
   unique + index cũ.
6. `chat_sessions`: thêm `active_answer_id`, backfill = answer sâu nhất của session.

Downgrade viết được nhưng có mất mát: một session đã branch không ép ngược về chuỗi phẳng
được. Downgrade giữ **nhánh active** và bỏ phần còn lại; ghi rõ điều đó trong docstring của
revision, vì Alembic không nói hộ.

Migration này phải có test chạy trên dữ liệu phẳng có sẵn — không chỉ trên bảng rỗng.

## 5. Repo (`src/repo/chat.py`)

| Hàm | Thay đổi |
|---|---|
| `_next_position` | Thành `_next_depth(parent_answer_id)` = depth của parent + 1 (0 khi NULL). |
| `append_user_message` | Nhận `parent_answer_id`. |
| `append_assistant_message` | Thành `append_answer(message, ...)`: insert `chat_answers` + citations trong một flush, và set `session.active_answer_id` trong **cùng** transaction. |
| `record_verdicts` | Khoá theo `answer_id`. |
| `load_history` | Đi ngược từ `session.active_answer_id` lên gốc. |
| `has_answer` | `EXISTS` trên `chat_answers` join `chat_messages`. |
| `_cited_in_notebook` | Thêm một hop: `chunks → citations → answers → messages → sessions`. |
| `set_active_answer` | Mới. Nhận `answer_id`, đi xuống tìm lá (xem §6), ghi con trỏ. |
| `variants_of` | Mới. Các answer của một message, theo `variant_index`. |

`load_history` **không** cần recursive CTE: một session là hàng chục turn, nên nạp cả session
rồi dựng đường đi trong Python rẻ hơn và đọc dễ hơn. Nếu một ngày session dài tới mức đó là
vấn đề, CTE là thay đổi cục bộ trong đúng hàm này.

## 6. API (`src/api/routes/chat.py`)

| Endpoint | Việc |
|---|---|
| `POST /chat/messages/{message_id}/retry` | Mới. Body `{source_ids?}`. Trả `202 {thread_id, session_id}` y hệt `ask`. |
| `PATCH /chat/sessions/{session_id}/active-answer` | Mới. Body `{answer_id}`. Trả `ChatSessionResponse`. |
| `GET /chat/sessions/{id}/messages` | Thêm `variant_index` và `variants: [{id, variant_index}]` vào `ChatMessageResponse`. |

Hình dạng response giữ phẳng như cũ — mỗi turn vẫn là một `ChatMessageResponse` có `role`,
dựng từ cây trong route. Web không phải viết lại từ đầu, và client nào chỉ muốn đọc transcript
thì không cần biết cây tồn tại.

**Không có** endpoint đọc nội dung một variant khác. Bấm `‹ 2/3 ›` = PATCH active-answer rồi
refetch `messages`: đổi variant cũng đổi cả nhánh phía sau, nên client phải refetch dù sao —
một đường đi, không phải hai.

**Đi xuống tìm lá.** Khi PATCH sang một variant từng có turn tiếp theo, server đi xuống từ
variant đó, ở mỗi bậc chọn con được tạo gần nhất, cho tới khi hết. Nhánh cũ quay lại nguyên
vẹn thay vì bị cắt đuôi, và quy tắc này tất định nên hai lần chuyển qua lại cho cùng một kết quả.

Auth: cả hai route mới dùng `CurrentUser` + `_owned_session` như mọi route chat khác
(ràng buộc 7). Route retry phải tra ngược `message_id → session` rồi mới kiểm tra quyền —
một message không thuộc session người dùng thấy được là 404, không phải 403.

Lỗi mới trong `src/api/errors.py`: `CHAT_MESSAGE_NOT_FOUND`, `CHAT_ANSWER_NOT_FOUND`,
`CHAT_SESSION_BUSY`.

## 7. SSE và `build_producer`

`answered` và `done` đổi `message_id` → `answer_id`. Giữ tên cũ mà nhét answer id vào là loại
mơ hồ sẽ tốn một buổi debug sau này; đổi tên là 4 dòng trong
`web/lib/use-chat-thread.ts`.

`build_producer` (`src/services/chat_answers.py`) nhận thêm `retry_of_message_id`. Bốn chỗ
phải đúng:

1. **History của một retry là đường đi *tới* câu hỏi đó, không gồm câu trả lời đang bị retry.**
   Đây là lỗi dễ mắc nhất: `_history` đi từ `active_answer_id` sẽ nạp cả câu trả lời cũ và
   model sẽ "sửa bài mình" thay vì trả lời lại. Retry dựng history từ `parent_answer_id` của
   câu hỏi trở lên.
2. **Retry không bao giờ đặt title.** `needs_title` dựa trên `has_answer`, mà retry thì đã có
   answer — nên nó tự đúng. Vẫn cần một test khoá lại, vì D37 nói "titled once" và retry là
   đúng cạnh đó.
3. **`active_answer_id` chuyển sang variant mới trong chính commit của `persist()`.** Tách ra
   một transaction riêng thì một crash ở giữa để lại một variant không ai trỏ tới.
4. **Chặn retry khi session đang có run chạy.** `ChatRunner` hiện chỉ từ chối trùng
   `thread_id`, không trùng session, nên hai run song song sẽ tranh `active_answer_id`. Thêm
   một map `session_id → thread_id` trong `ChatRunner` và trả `409 CHAT_SESSION_BUSY`.

Chi phí: mỗi retry là một hoá đơn thật trong `llm_calls` (retrieval + generation + verify).
Usage report sẽ tăng, và đó là con số đúng — `answer_id` làm nó tra được tới từng lần retry.

## 8. Web

| File | Thay đổi |
|---|---|
| `web/lib/types.ts` | `ChatMessage` thêm `variant_index`, `variants`; bỏ `position` → `depth`. |
| `web/lib/use-chat-thread.ts` | `message_id` → `answer_id` trong `AnsweredPayload`/`DonePayload`. |
| `web/components/chat-panel.tsx` | Nút `↻ Retry` trên bubble assistant; bộ chuyển `‹ 2/3 ›` khi `variants.length > 1`; sau retry hoặc đổi variant thì refetch messages. |

Phần tốn nhất là `chat-panel.tsx` (949 dòng hôm nay). Nếu nó phình thêm, tách bubble assistant
+ bộ chuyển variant thành `components/answer-bubble.tsx` — một đơn vị có đúng một việc.

## 9. Testing

- `tests/unit/repo/test_chat_tree.py` — dựng cây, đi ngược từ lá, `active_answer_id` sau
  retry, đi xuống tìm lá khi chuyển nhánh.
- `tests/unit/api/test_chat_retry.py` — 202 khi retry, 409 khi session busy, 404 cho message
  của người khác, PATCH active-answer.
- Một test khoá rằng **history của retry không chứa câu trả lời bị retry** (§7.1).
- Một test khoá rằng **retry không đặt title** (§7.2).
- Test migration trên dữ liệu phẳng có sẵn, không chỉ bảng rỗng.
- `tests/unit/repo/test_cited_sources.py` hiện có phải xanh sau khi `_cited_in_notebook` thêm
  một join — D34 nói câu query đó là lý do citations là rows, nên nó không được hỏng.

## 10. Non-goals (cố tình không làm)

- Xoá một variant.
- Đặt tên hoặc ghim một variant.
- So sánh hai variant cạnh nhau.
- Sửa câu hỏi rồi gửi lại ("edit & resubmit"). Đây là feature khác, nhưng cây này đã sẵn sàng
  đỡ nó: một câu hỏi sửa lại là một `chat_messages` mới cùng `parent_answer_id`.
- UI cây/sơ đồ nhánh. Người dùng chỉ thấy `‹ 2/3 ›`.

## 11. Decision log — D40

Đề xuất thêm vào `docs/architecture.md` (số lớn nhất hiện tại là D39):

> **D40** — Một câu trả lời là một row `chat_answers` treo dưới `chat_messages`, và cuộc hội
> thoại là một cây: `chat_messages.parent_answer_id` + một con trỏ `chat_sessions.active_answer_id`.
> `ChatRole` bị bỏ. **Loại bỏ:** `variant_index` + `is_active` phẳng; `parent_message_id`
> self-FK trên một bảng; chỉ cho retry turn cuối.
> **Lý do:** một cờ `is_active` trên mỗi row không biểu diễn được "đường đi nào đang active" —
> nó cho phép trạng thái A1.v1 active cùng lúc với A2' thuộc nhánh v2, và không ràng buộc nào
> trong DB cấm được. Một con trỏ duy nhất trên session làm trạng thái sai *không biểu diễn được*
> thay vì *bị cấm*. Tách bảng vì một câu hỏi có đúng một nội dung còn một câu hỏi có N câu trả
> lời — ép cả hai vào một bảng với cột `role` chính là thứ làm branching khó, và ba cột
> `stopped`/`model_name`/`retrieved_chunks_json` vốn chỉ có nghĩa với assistant được về đúng chỗ.
> `llm_calls.message_id → answer_id` để mỗi lần retry là một chi phí tra được, vì đó đúng là lúc
> câu hỏi "retry tốn bao nhiêu" trở nên đáng hỏi. **Giá phải trả:** migration lớn nhất dự án tới
> giờ (tách assistant rows, nối `parent_answer_id`, đổi hai FK), `load_history` đi cây thay vì
> `ORDER BY position`, `_cited_in_notebook` (D34) thêm một join, và downgrade chỉ giữ được nhánh
> active.
