# TODOS — WorkbookLM

Ảnh chụp tiến độ ngày **2026-09-23** (commit `0f2de92`, nhánh `main`). File này so sánh code hiện có
với thiết kế trong [architecture.md](architecture.md), [evaluation.md](evaluation.md),
[hitl.md](hitl.md) và roadmap trong [README.md](../README.md). Tài liệu thiết kế đi trước code,
nên mỗi mục dưới đây là phần đã thiết kế nhưng code chưa có.

Test suite: **823 passed** (có cả integration test, vì stack Docker đang chạy).

Mức ưu tiên: **P1** là cần để hệ thống dùng thật hoặc demo đúng như tuyên bố. **P2** là tính năng
đã thiết kế nhưng chưa bắt buộc. **P3** là giai đoạn stretch hoặc future.

---

## 1. Tổng quan theo phase

| Phase | Phạm vi | Trạng thái thực tế | Còn thiếu (tóm tắt) |
|---|---|---|---|
| 1 | Hạ tầng, model DB, storage, worker, loader, chunker, Qdrant upsert | ✅ Gần xong | `SemanticChunker`, OCR cho PDF scan, 2 integration test e2e rỗng |
| 2 | Retrieval: condense, rewrite, hybrid, RRF, rerank | 🟡 Phần lớn xong | Chưa có reranker nào; pipeline không dùng LangGraph (lệch D5) |
| 3 | Generation: citation, verification, SSE | ✅ Xong | — |
| 4 | Route FastAPI, UI notebook, chat, panel source | 🟡 Phần lớn xong | Summary, deep-search |
| 5 | Eval: dataset, metric, tool so sánh | 🟡 Mới có nửa retrieval | Judge, faithfulness, correctness, abstention; gate cứng chưa chạy được |
| 6 | Audio overview | ⬜ Chưa bắt đầu | Toàn bộ (stretch) |
| 7 | Polish, deploy, writeup | ⬜ Chưa bắt đầu | Dockerfile API/web, CI, rate limit, CORS prod |
| 7a | Auth: Firebase, role, ownership, admin console, audit | 🟡 Backend và trang admin xong | Web chưa có đăng nhập Firebase (mới có switch hai token `dev:`, D44) |
| 8 | Knowledge graph (Neo4j) | ⬜ Future | Toàn bộ, và bị chặn bởi Phase 5 |
| 9 | Human-in-the-loop | ⬜ Future | Toàn bộ; riêng 9a (feedback) được thiết kế để gộp vào Phase 5 |

---

## 2. Backend — module rỗng hoặc chưa làm

Các file dưới đây đang là file 0 byte. Theo CLAUDE.md, đó là module đã lên kế hoạch, không phải lỗi.

### P1

- [ ] **Reranker** trong [reranker.py](../src/rag/retrieval/reranker.py). Hiện chỉ có `RerankerProtocol`, chưa có
  implementation nào. `rerank_strategy` trong config cho phép `cohere` và `bge`, nhưng chọn một trong hai sẽ
  làm pipeline raise lỗi ngay, nên hiện tại buộc phải để `"none"`.
  - Cần làm: một implementation (bge cross-encoder chạy local, hoặc Cohere), wiring trong `dependencies.py`
    và trong eval, rồi đo lại precision@5 so với baseline.
  - Ghi chú: evaluation.md §4.1 báo cáo k=10 chính là để đo khoảng cách mà reranker có thể lấy lại.

### P2

- [ ] **Tóm tắt notebook** (`POST /notebooks/{id}/summary`, SSE). Cả 3 file đều rỗng:
  [summary.py](../src/api/routes/summary.py), [summarizer.py](../src/rag/generation/summarizer.py) và
  [prompts/summary.py](../src/rag/generation/prompts/summary.py).
  - Theo thiết kế: map-reduce hoặc tóm tắt phân cấp. Web chưa có nút gọi tính năng này.
- [ ] **Deep search** (`POST /notebooks/{id}/deep-search` và `.../deep-search/ingest`). Đã có trong bảng route
  architecture.md §6.1 và contract §6.2, nhưng chưa có dòng code nào, cũng chưa chọn provider tìm kiếm web.
- [ ] **Answer engine dạng agent** (D47, architecture.md §5.7, guide
  [agent-engine-with-deepagents.md](guides/agent-engine-with-deepagents.md)). Mới có thiết kế, chưa có code.
  - Cần làm: `AgentAnswerEngine` dựng bằng `create_deep_agent`, tool `search_notebook(query)` đọc scope từ
    runtime context (`AgentContext`, `context_schema`) và trả `(content, artifact)` (list source kèm output), `CitationNumbering`, tách phần trích citation ra `rag/generation/citations.py`, `UsageCallbackHandler`
    (`agent_step` / `agent_subagent`), status `searching`, settings `chat.engine` và nhóm `agent`.
  - Chỉ bật mặc định sau khi đã đo latency, chi phí và có judge metric (mục 4 bên dưới). Eval retrieval hiện
    tại không chấm được agent.
- [ ] **`SemanticChunker`** trong [semantic.py](../src/rag/ingestion/chunkers/semantic.py).
  - [IngestionService](../src/rag/ingestion/service.py) hiện chỉ chọn giữa `StructuralChunker` và `RecursiveChunker`.
  - Đã có guide [semantic-chunking.md](guides/semantic-chunking.md) và phải qua ablation của eval.
- [ ] **OCR cho PDF scan**. [pdf_loader.py](../src/rag/ingestion/loaders/pdf_loader.py) ghi rõ fallback pytesseract
  "là hướng sửa đã lên kế hoạch". Hiện PDF chỉ có ảnh thì không trích được chữ nào.
- [ ] **Provider LLM `gemini`**. Giá trị này có trong `Literal` của config nhưng
  [factory.py](../src/services/llm/factory.py) không có nhánh xử lý, nên chọn nó sẽ lỗi lúc boot.
  - Cần làm: thêm nhánh cho gemini, hoặc bỏ giá trị khỏi `Literal`.
- [x] **Ghi chi phí embedding** (D42): `MeteredEmbeddingService` ghi `embed_query`, `embed_verify`
  và `embed_documents` vào `llm_calls`; giá các model mặc định tạm để $0.
- [ ] **Ước tính chi phí trước khi re-embed** (`TODO(usage)` ở [reembed_cli.py](../scripts/reembed_cli.py)).
  - Chi phí đã được ghi sau khi chạy, nhưng chưa có ước tính trước khi enqueue.
- [ ] **Giá thật cho model embedding** trong [pricing.py](../src/services/llm/pricing.py): OpenAI và
  Workers AI đang để $0 tạm thời.
- [x] **Gợi ý câu hỏi** (D45, [spec](superpowers/specs/2026-09-24-suggested-questions-design.md)):
  - Follow-up: sau mỗi câu trả lời, gọi `suggest_followups` song song với bước verify citation, gửi event SSE
    `suggestions` trước `done` và lưu vào `chat_answers.suggested_questions`. Web hiện chip dưới câu trả lời mới nhất.
  - Câu hỏi khởi đầu: worker chạy job `refresh_starter_questions` sau mỗi lần ingest (có debounce) và sau khi xoá
    source, rồi lưu vào `notebooks.starter_questions` kèm fingerprint của tập source. `GET
    /notebooks/{id}/starter-questions` trả về kết quả và enqueue lại khi dữ liệu đã cũ; khung chat trống sẽ poll
    trong lúc chờ.
- [x] **Rút ngắn bước kiểm tra citation** (D46). Verifier dùng lại vector dense đã lưu trong Qdrant nên chỉ
  còn embed claim. Nhãn "Checking citations…" không còn tính cả thời gian chờ sinh follow-up, và điểm citation
  được ghi trước khi chờ gợi ý.
  - Còn lại: nếu vẫn thấy từng request embed chậm khi có nhiều request song song, gộp prefetch theo cửa sổ
    khoảng 250 ms để giảm số request.
- [ ] **Gợi ý câu hỏi — phần còn lại**:
  - Chưa đo chất lượng: chưa có metric nào kiểm tra câu gợi ý có trả lời được từ notebook hay không (ví dụ chạy
    retrieval cho từng câu gợi ý trong eval và đếm các câu không có chunk nào).
  - Chip follow-up chỉ xuất hiện sau `done` (khi history reload), chưa hiện từ event `suggestions` trong lúc stream.
  - Chọn một nhóm source (`source_ids`) không ảnh hưởng đến câu hỏi khởi đầu, vì chúng được sinh cho cả notebook.

### P3

- [x] **Lệch với D5 (LangGraph)** — đã sửa D5 cho khớp code (architecture.md v1.18). [pipeline.py](../src/rag/retrieval/pipeline.py) là async thuần, không import
  `langgraph`. Cần chọn một trong hai:
  - Chuyển pipeline sang LangGraph.
  - Hoặc (khuyên dùng) sửa D5 trong decision log cho khớp với code: hiện tracing Phoenix đã đảm nhận việc quan sát
    từng bước, vốn là lý do D5 chọn LangGraph.

---

## 3. Auth và admin (Phase 7a)

Backend đã có `current_user`, `require_admin`, `owned_notebook`, `record_admin_action`, model
`admin_actions` và `DevIdentityVerifier`/Firebase verifier. Phần còn thiếu:

- [ ] **P1 — Đăng nhập Firebase trên web.** Hiện [app-header.tsx](../web/components/app-header.tsx) bắt người
  dùng dán token bằng tay (`dev:…` hoặc ID token). Cần tích hợp Firebase JS SDK: sign-in với Google, tự refresh
  khi gặp `AUTH_TOKEN_EXPIRED`, sign-out khi gặp `AUTH_INVALID_TOKEN`.
- [x] **P2 — Route `/admin/*`** ([admin.py](../src/api/routes/admin.py), `api.auth.change_user`):
  - `GET /admin/users`
  - `PATCH /admin/users/{id}`, kèm hai luật: không tự hạ quyền mình, và không hạ quyền admin cuối cùng
  - `GET /admin/notebooks`
  - `GET /admin/usage`
  - `GET /admin/audit`
- [x] **P2 — Trang admin trên web** (`web/app/admin/`, kèm switch User ⇄ Admin). Cần có: danh sách user, bật/tắt user, đổi role, chi phí theo user/model,
  và audit log.

---

## 4. Eval (Phase 5)

Đã có:
- [run_eval.py](../eval/run_eval.py) và [compare.py](../eval/compare.py) (paired bootstrap, gate §9).
- Các metric retrieval: precision, recall, hit, MRR, ceiling.
- Latency.
- [qa_pairs.jsonl](../eval/dataset/qa_pairs.jsonl) với 103 câu hỏi.
- Mới có 1 file kết quả trong `eval/results/`.

Còn thiếu:

- [ ] **P1 — LLM-as-judge** (evaluation.md §6). Chưa có thư mục `eval/judge/`, và
  [faithfulness.py](../eval/metrics/faithfulness.py) còn rỗng. Thiếu judge thì không đo được:
  - answer correctness
  - citation faithfulness
  - unsupported claim rate
  - correct/false abstention và fabrication rate (§4.3)
- [ ] **P1 — Hai gate cứng ở §9 hiện chưa chạy được**: faithfulness và fabrication. Đây là tuyên bố cốt lõi của
  dự án, nên cho tới lúc có judge, mọi thay đổi prompt, model hay retrieval đều merge mà không có gate chặn.
- [ ] **P2 — Citation coverage** (§4.2). Metric này tính tất định được, không cần judge, nên làm được ngay.
- [ ] **P2 — Chấm verifier runtime** (§7.4): so `CitationVerifier` (embedding similarity) với judge để chọn
  `verification_threshold`, thay vì dùng con số 0.75 đang đặt tay.
- [ ] **P2 — Bảng retrieval ceiling theo từng loại câu hỏi** (§5) trong báo cáo. Bảng này cần có answer correctness.
- [ ] **P3 — Chi phí token và USD cho mỗi lần chạy eval** (§4.4). Hiện mới đo latency.
- [ ] **P3 — `scripts/seed_eval.py`** (rỗng): sinh dataset từ tài liệu đã gán nhãn.

---

## 5. Scripts và test

- [ ] **P2 — `scripts/ingest_cli.py`** (rỗng). Ingest bằng CLI mà không qua API. Đã có guide
  [cli-ingest-script.md](guides/cli-ingest-script.md).
- [ ] **P2 — Hai integration test e2e rỗng:** [test_ingestion_e2e.py](../tests/integration/test_ingestion_e2e.py)
  (upload → queue → worker → Qdrant) và [test_retrieval_e2e.py](../tests/integration/test_retrieval_e2e.py)
  (query → pipeline → cited answer). Các luồng này hiện chỉ được test từng khúc.
- [ ] **P3 — Test cho web.** `web/` chưa có test nào; hiện chỉ kiểm bằng `tsc` và `eslint`. Có thể bắt đầu bằng
  vài kịch bản Playwright cho các luồng dễ vỡ nhất:
  - chat (bao gồm retry, edit, chuyển nhánh)
  - upload source
  - xem source

---

## 6. Deploy và vận hành (Phase 7)

- [ ] **P1 — Đóng gói API và web.** Hiện chỉ có [worker.Dockerfile](../docker/worker.Dockerfile). Chưa có
  Dockerfile cho API, cho Next.js, và chưa có compose cho production.
- [ ] **P1 — CI.** Chưa có `.github/workflows`. Tối thiểu nên chạy:
  - `make lint`
  - `make test` (integration test tự skip khi thiếu Docker)
  - `tsc` và `eslint` cho web
- [ ] **P2 — Rate limiting** (§8.5 ghi "None"). Làm theo user id, dùng Redis sẵn có. Ưu tiên các endpoint tốn tiền:
  `POST /chat`, retry, edit, và add-url.
- [ ] **P2 — Khóa CORS** theo origin của frontend ở production.
- [ ] **P2 — CORS cho bucket S3.** Source viewer dùng `fetch` để đọc object, nên khi lên S3 cần thêm rule CORS
  cho bucket (MinIO cho phép sẵn). Cần ghi bước này vào hướng dẫn deploy.
- [ ] **P3 — Kiểm tra file upload** kỹ hơn: sniff nội dung cho khớp với đuôi file, quét virus (ClamAV).
- [ ] **P3 — Đẩy audit log ra ngoài** (append-only store hoặc SIEM).

---

## 7. Tài liệu bị lệch với code

Các mục này sửa nhanh nhưng đang gây hiểu nhầm về tiến độ. Đã sửa hết trong lần cập nhật tài liệu ngày 2026-09-24 (architecture.md v1.18, software-architecture.md v1.1):

- [x] **README roadmap**: mọi phase từ 2 trở đi vẫn ghi "⬜ Planned", và banner vẫn ghi "Phase 1 of 7, in
  progress". Thực tế Phase 2–4 đã xong phần lớn và Phase 5 đã có nửa retrieval.
- [x] **CLAUDE.md** vẫn ghi "ingestion is being written now on `feature/ingestion`" và "`scripts/` is still
  empty". Thực tế `scripts/` đã có `query_cli`, `latency_cli` và `reembed_cli`.
- [x] **Decision log thiếu D40.** Bảng route có nhắc D40 (retry, active-answer), và
  [spec](superpowers/specs/2026-09-23-chat-answer-variants-design.md) có mô tả, nhưng bảng §11 nhảy thẳng từ
  D39 sang D41.
- [x] **architecture.md §3** vẫn liệt kê một số file không tồn tại hoặc đã đổi hướng:
  - `hybrid_search.py`: phần này đã nằm trong `vector_store.py`.
  - `storage.py` được mô tả là "protocol + MinIO/S3/FS", trong khi code là một class boto3 duy nhất.
  - Cây thư mục chưa có các module mới: `repo/`, `common/tracing.py`, `titler.py`, `markdown.py`,
    `routes/usage.py`, `routes/chunks.py`, `routes/me.py`.
- [x] **Thứ tự D35/D36** trong decision log đang đảo (D36 đứng trước D35).

---

## 8. Phase tương lai (P3)

- [ ] **Phase 6 — Audio overview.**
- [ ] **Phase 8 — Knowledge graph (Neo4j).** Gồm: `rag/graph/` (extractor, resolver, store, community,
  retriever), `graph_worker`, 5 route `/notebooks/{id}/graph*`, và eval multi-hop.
  - Chỉ bắt đầu khi đã có judge của Phase 5. Nếu recall multi-hop không cải thiện thì tắt mặc định, đúng như
    kill criterion đã cam kết.
- [ ] **Phase 9 — HITL** ([hitl.md](hitl.md)):
  - 9a: feedback 👍/👎 ngay trên câu trả lời. Chưa có bảng hay route nào cho việc này. Đây là phần rẻ nhất và
    nên làm cùng Phase 5.
  - 9b: pipeline đưa feedback vào dataset eval.
  - 9c: review queue.

---

## Gợi ý thứ tự làm

1. **Judge và faithfulness (Phase 5)**. Mở khóa gate cứng, và cũng là điều kiện để làm reranker, semantic chunker
   và Phase 8.
2. **Reranker**. Đo ngay được bằng eval retrieval đang có.
3. **CI, Dockerfile API/web**. Rẻ, và làm cho tiến độ được nhìn đúng.
4. **Đăng nhập Firebase trên web, rate limit**. Cần có trước khi cho người khác dùng thử.
5. **Summary, deep search**. Tính năng sản phẩm còn lại của Phase 4.
