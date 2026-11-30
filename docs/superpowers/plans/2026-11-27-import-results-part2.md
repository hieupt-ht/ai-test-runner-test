# Nhập kết quả từ Excel — Phần 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** File Excel có thể mang kết quả test; kết quả được giữ làm "kết quả chờ" trên case, rồi tester chạy từng case, chạy hàng loạt, hoặc "Lưu và chạy" ngay khi tạo case.

**Architecture:** Thêm 3 cột `pending_*` vào cuối tab `TestCases` (không đổi `version`). Bộ đọc Excel nhận thêm 3 cột tuỳ chọn; nhập lại case đã có thì chỉ ghi kết quả chờ. API mới `POST /test-cases/batch-results` ghi nhiều case trong **một Run**, mỗi case xét riêng. Frontend thêm bảng chạy hàng loạt và nút "Lưu và chạy".

**Tech Stack:** FastAPI + Google Sheets (`FakeSheetsGateway` trong test) + Redis lock; Next.js 16 + TanStack Query + vitest.

**Spec:** `docs/superpowers/specs/2026-11-27-import-results-batch-run-design.md`, mục 4, 5, 6, 7 (Phần 1 đã xong ở nhánh `feature/import-results`, plan `2026-11-27-import-results-part1.md`).

**Nhánh:** làm tiếp trên `feature/import-results` nếu PR Phần 1 chưa merge, ngược lại tạo `feature/import-results-batch` từ `develop`. Không push/PR khi chưa được đồng ý (AGENTS.md).

## Global Constraints

- Cột Excel thêm, đúng thứ tự và tên: `Kết quả sau test` (≤2000 ký tự), `Trạng thái` (Pass/Fail/Blocked, không phân biệt hoa thường; nhận thêm `Đạt`, `Không đạt`, `Bị chặn`), `Bước lỗi` (số 1..số bước). File 16, 17, 18 hoặc 19 cột đều hợp lệ.
- Cột sheet mới nối CUỐI `TEST_CASE_COLUMNS`: `pending_status` (`PASS`/`FAIL`/`BLOCKED`/trống), `pending_actual`, `pending_failed_step`.
- Ghi/xoá kết quả chờ KHÔNG tăng `version`, KHÔNG đổi `updated_at`/`updated_by`; có AuditLog `action = "PENDING_RESULT"`.
- Chạy case thành công (bất kỳ đường nào) thì xoá kết quả chờ của case đó.
- `batch-results`: tối đa 50 case/request; một request = một Run, một lần ghi `Results`, một lần ghi AuditLog; mỗi case xét riêng; không case nào ghi được → không tạo Run, trả 422 kèm danh sách lỗi; trả `{run_id, saved: [{case_id, case}], errors: [{case_id, message}]}`.
- Kết quả từng bước do server dựng: Pass → mọi bước PASS; Fail có bước lỗi k → 1..k−1 PASS, k FAIL, sau đó SKIPPED; Fail không bước lỗi và Blocked → mọi bước SKIPPED. `reason` = `actual_result` = Kết quả sau test.
- `failed_step` không bắt buộc nữa ở cả `manual-results` lẫn `batch-results`; Fail vẫn cần mô tả lỗi (`reason`).
- Khoá giữ thứ tự: screens → assignments → module-assignments → test-cases → runs/results. Khoá bận → 409 "Đang có người ghi kết quả, hãy thử lại"; Google lỗi khi ghi Results → 503.
- Lỗi riêng dòng: "Case vừa được sửa, hãy tải lại" (lệch version); "Case đang <trạng thái>, chưa ghi kết quả được"; "Bạn không được chạy case này".
- Hai dòng cùng tiêu đề trong một file vẫn là lỗi; lỗi bất kỳ thì cả file không nhập.
- Giao diện tiếng Việt qua `frontend/messages/vi.json`; comment code tiếng Việt; TDD (test đỏ trước); chạy cả hai bộ test trước khi báo xong; không in giá trị `.env`.

## Review Focus

1. Nhập lại file có case Chờ duyệt/Đã duyệt/Lưu trữ/Ngừng dùng/Tự động mà có Trạng thái → lỗi dòng; không có Trạng thái → bỏ qua, file vẫn nhập được. (Task 3)
2. Sửa nội dung case làm số bước giảm dưới `pending_failed_step` → xoá bước lỗi chờ, giữ trạng thái và kết quả. (Task 1)
3. Batch có 1 case lệch version + 2 case tốt → 2 case được ghi, 1 lỗi riêng, `Run.total == 2`. Toàn bộ lỗi → 422, không tạo Run. (Task 4)
4. Hai tester cùng chạy hàng loạt một case: người sau gặp lệch version/đã TESTED, không ghi trùng. (Task 4)
5. Ô Trạng thái trống nhưng có Kết quả sau test → cảnh báo, không lỗi; đóng bảng chạy khi còn dòng chưa lưu → hỏi lại. (Task 2, Task 6)

---

### Task 1: Kết quả chờ trên case (model, sheet, repository, service)

**Files:**
- Modify: `backend/app/core/models/test_case.py`, `backend/app/core/sheets/schema.py`, `backend/app/core/repositories/test_cases.py`, `backend/app/core/services/test_cases.py`
- Test: `backend/tests/test_pending_result.py` (mới)

**Interfaces:**
- Produces: `class PendingResult(BaseModel)`: `status: Literal["PASS","FAIL","BLOCKED"]`, `actual_result: str` (≤2000), `failed_step: int | None`. `TestCase.pending: PendingResult | None = None`.
- Produces: `TestCaseRepository.set_pending(case_id: str, pending: PendingResult | None) -> TestCase` (không đổi version/updated_*, báo `TestCaseNotFoundError`), và `set_pending_many(items: list[tuple[str, PendingResult | None]]) -> list[TestCase]` (một lần ghi sheet, giữ khoá tab).
- Produces: `TestCaseService.set_pending(user, items: list[tuple[str, PendingResult]]) -> list[TestCase]` (kiểm tra `can_run`, ghi AuditLog `PENDING_RESULT` bằng `record_many`).

- [ ] **Step 1: Viết test đỏ** trong `test_pending_result.py` (dùng fixtures của `tests/conftest.py` như `test_test_cases_api.py`):
  - `test_pending_roundtrips_through_sheet`: `set_pending("TC-000001", PendingResult(status="FAIL", actual_result="Lỗi 500", failed_step=2))` rồi `get` trả `pending` đúng; case không có pending → `pending is None`.
  - `test_set_pending_keeps_version_and_updated_at`: sau `set_pending`, `version`, `updated_at`, `updated_by` không đổi.
  - `test_update_content_keeps_pending`: sửa tiêu đề → `pending` vẫn còn.
  - `test_update_content_drops_failed_step_when_steps_shrink`: case 3 bước, `failed_step=3`, sửa còn 2 bước → `pending.failed_step is None`, `status`/`actual_result` giữ nguyên.
  - `test_service_set_pending_writes_audit_and_checks_can_run`: tester không được giao màn hình → `TestCasePermissionError`; được giao → có dòng AuditLog `PENDING_RESULT`.
  - `test_api_returns_pending`: `GET /api/projects/{pid}/test-cases` và chi tiết trả `pending`.
- [ ] **Step 2: Chạy, thấy đỏ:** `pytest tests/test_pending_result.py -q` → FAIL (`PendingResult` chưa có).
- [ ] **Step 3: Cài đặt** theo Interfaces. `_to_record`/`_from_record` ghi 3 cột (`pending_failed_step` là số hoặc ""). Sheet cũ thiếu cột được app tự thêm khi khởi động (xem cơ chế ở `bootstrap.py`; thêm test nếu cần). `update_content` giữ `pending`, xoá `failed_step` khi `> len(steps)`.
- [ ] **Step 4: Chạy lại** file test → PASS; rồi `pytest -q` toàn bộ → xanh.
- [ ] **Step 5: Commit** `feat(backend): kết quả chờ trên test case`.

### Task 2: Đọc 3 cột kết quả trong file Excel và file mẫu

**Files:**
- Modify: `backend/app/core/services/case_import.py`
- Test: `backend/tests/test_case_import.py` (hoặc file test đọc Excel hiện có — tìm bằng `grep -l parse_workbook backend/tests`)

**Interfaces:**
- Consumes: `PendingResult` (Task 1).
- Produces: `ParsedCase.pending: PendingResult | None = None`. `COLUMNS` thêm 3 cột `ImportColumn(header, field=None, level="case", required=False, choices=...)`; `_check_header` chấp nhận 16–19 cột nếu phần thêm đúng tên/thứ tự.
- Produces: `parse_status(text: str) -> str | None` (`"PASS"|"FAIL"|"BLOCKED"`, hỗ trợ chữ Việt, không phân biệt hoa thường).

- [ ] **Step 1: Test đỏ** (workbook dựng bằng openpyxl như test hiện có): file 16 cột đọc như cũ; 17/18/19 cột đọc đúng `pending`; tên cột thêm sai → lỗi "File không đúng mẫu"; `Đạt`/`Không đạt`/`Bị chặn` map đúng; Trạng thái lạ → lỗi "Trạng thái phải là Pass, Fail hoặc Blocked"; Fail/Blocked thiếu Kết quả sau test → lỗi "Fail/Blocked cần ghi Kết quả sau test"; Bước lỗi không phải số hoặc ngoài 1..số bước → lỗi; Bước lỗi ghi khi Pass/Blocked → cảnh báo và bỏ qua; Trạng thái trống mà có Kết quả sau test → cảnh báo "Không có Trạng thái nên bỏ qua kết quả", `pending is None`; ba cột ở dòng sau của nhóm phải trống hoặc giống dòng đầu; Kết quả sau test 2001 ký tự → lỗi; `build_template()` có 19 cột, ô Trạng thái có data validation Pass/Fail/Blocked.
- [ ] **Step 2: Chạy, thấy đỏ.**
- [ ] **Step 3: Cài đặt.** `_build_case` đọc ba cột sau khi biết số bước; `ParseResult.warnings` nhận cảnh báo mới. Cập nhật sheet "Hướng dẫn" trong `_GUIDE_LINES` (một dòng mô tả 3 cột mới).
- [ ] **Step 4: Chạy lại file test và `pytest -q`** → xanh.
- [ ] **Step 5: Commit** `feat(backend): đọc cột kết quả trong file Excel`.

### Task 3: Nhập lại file có case đã có

**Files:**
- Modify: `backend/app/core/services/case_import.py` (`check_import`, `ParseResult`), `backend/app/core/services/test_cases.py` (`import_cases`, `ImportOutcome`), `backend/app/api/routers/case_import.py` (`ImportCreated`)
- Test: `backend/tests/test_case_import_api.py` (file test API nhập hiện có)

**Interfaces:**
- Consumes: `ParsedCase.pending` (Task 2), `TestCaseRepository.set_pending_many` và `TestCaseService.set_pending` (Task 1).
- Produces: `ParsedCase.existing_id: str | None` (đặt bởi `check_import`); `ParseResult.summary: ImportSummary` với `created: int`, `updated_pending: int`, `skipped: int`; `ImportCreated` thêm `updated: list[str]` (mã case đã ghi kết quả chờ).

- [ ] **Step 1: Test đỏ:** case trùng (cùng màn hình + tiêu đề chuẩn hoá) không còn là cảnh báo/lỗi mà được khớp; có Trạng thái → `updated`, không tạo mới, nội dung và `version` giữ nguyên, `pending` ghi đè; không có Trạng thái → bỏ qua (đếm `skipped`); case IN_REVIEW/APPROVED/ARCHIVED/DEPRECATED hoặc AUTOMATION có Trạng thái → lỗi dòng "Case đang <trạng thái>, chưa ghi kết quả được" (case tự động: "Case chạy tự động, chưa ghi kết quả được") và cả file không nhập; tester không `can_run` → lỗi "Bạn không được chạy case này"; hai dòng cùng tiêu đề trong file → vẫn lỗi; preview trả `summary` đúng (ví dụ 4 mới / 6 cập nhật / 2 bỏ qua); import hỗn hợp tạo mới + cập nhật trong cùng khoá.
- [ ] **Step 2: Chạy, thấy đỏ.**
- [ ] **Step 3: Cài đặt.** `check_import` nhận thêm tham số `can_run: Callable[[TestCase], bool]`; `_check_file`/`_check_module_file` truyền `lambda c: self.can_run(user, c)`. Với tester, quyền ghi vào màn hình cũ theo `can_run` thay vì `allowed_screen_ids` cho case đã có. `import_cases` chỉ tạo case mới (`create_many`), rồi `set_pending_many` cho case khớp, ghi AuditLog `PENDING_RESULT` (một lần). Thứ tự: tạo case trước, ghi kết quả chờ sau; lỗi Google ở bước chờ → `ImportWriteError`.
- [ ] **Step 4: Chạy lại** file test + `pytest -q` → xanh.
- [ ] **Step 5: Commit** `feat(backend): nhập lại file cập nhật kết quả chờ cho case đã có`.

### Task 4: API `batch-results` và bỏ bắt buộc bước lỗi

**Files:**
- Create: `backend/app/core/services/batch_results.py` (dựng Result, kiểm từng case), `backend/app/api/routers/batch_results.py`
- Modify: `backend/app/api/routers/manual_results.py`, `backend/app/api/routers/__init__.py`/`main.py` (đăng ký router, đặt TRƯỚC `/{case_id}` của test_cases), `backend/app/api/result_recording.py` nếu cần dùng lại hàm gom
- Test: `backend/tests/test_batch_results_api.py` (mới), `backend/tests/test_manual_results_api.py`

**Interfaces:**
- Consumes: `TestCaseRepository.set_pending_many` (Task 1), `_check_media`, `notify_results_recorded`, `sync_issues_for_results`, `prune_evidence` như `manual_results.py`.
- Produces: `build_step_results(status: Literal["PASS","FAIL","BLOCKED"], step_count: int, failed_step: int | None) -> list[StepResult]` (thuần, đúng luật Global Constraints); `POST /api/projects/{project_id}/test-cases/batch-results` với body `BatchRequest{environment: str(1..200), build_version: str(≤50), items: list[BatchItem](1..50)}`, `BatchItem{case_id, version, status, actual_result(≤2000), failed_step|None, evidence: AgentEvidence, assignee: str}`; response 201 `BatchResponse{run_id, saved: list[{case_id, case: TestCase}], errors: list[{case_id, message}]}`; 422 `{detail, errors}` khi không ghi được case nào.

- [ ] **Step 1: Test đỏ:** `build_step_results` cho 4 trường hợp (Pass, Fail bước 2/4, Fail không bước, Blocked); batch 3 case tốt → 1 Run `total=3`, `passed`/`failed` đúng, 3 Result ghi, case Pass/Fail thành TESTED, `pending` bị xoá, Blocked giữ nguyên trạng thái; batch 1 lệch version + 2 tốt → 2 saved + 1 error, `total=2`; mọi case lỗi → 422, danh sách Run không tăng; case tự động / sai trạng thái / không quyền → lỗi riêng; >50 item → 422; thiếu environment → 422; Fail thiếu `actual_result` → lỗi riêng; Fail không `failed_step` và không ảnh được nhận, issue vẫn được tạo (`FakeGitHub`); lock bận (`LockTimeout`) → 409 với chữ trong Global Constraints; Google lỗi khi `append_batch` → 503 và Run đánh dấu FAILED; `manual-results` Fail không `failed_step` giờ → 201 (sửa test hiện có đang đòi 422), vẫn đòi `reason`; `manual-results` thành công cũng xoá `pending`.
- [ ] **Step 2: Chạy, thấy đỏ.**
- [ ] **Step 3: Cài đặt.** Giữ khoá test-cases suốt lúc kiểm version và xoá pending; tạo Run một lần, `append_batch` toàn bộ Result, lưu Run, rồi (ngoài khoá) `mark_tested` từng case — gom thông báo/issue/`prune_evidence` thành một lần với tập `case_ids`. `_check_steps` của manual-results chỉ còn kiểm `reason` khi FAIL và `failed_step <= step_count` nếu có.
- [ ] **Step 4: Chạy lại** hai file test và `pytest -q` → xanh; `ruff check .` sạch.
- [ ] **Step 5: Cập nhật schema OpenAPI** (`python -m app.export_openapi` rồi `npm run` lệnh sinh type của frontend, xem `frontend/package.json`), commit `feat(backend): API ghi kết quả hàng loạt`.

### Task 5: Frontend — nhập file có kết quả (xem trước, mẫu)

**Files:**
- Modify: `frontend/components/test-cases/import-dialog.tsx`, `frontend/lib/use-case-import.ts`, `frontend/messages/vi.json`
- Test: `frontend/components/test-cases/import-dialog.test.tsx`, `frontend/lib/use-case-import.test.tsx`

**Interfaces:**
- Consumes: `ParseResult.summary`, `ParsedCase.pending`, `ImportCreated.updated` từ `schema.d.ts` (Task 3–4).
- Produces: bảng xem trước thêm cột "Trạng thái"; dòng tóm tắt "N case: A mới, B đã có (chỉ cập nhật kết quả chờ), C đã có (bỏ qua)".

- [ ] **Step 1: Test đỏ:** preview có `summary` hiện đúng câu tóm tắt; cột Trạng thái hiện Pass/Fail/Blocked hoặc "—"; cảnh báo hiện; sau khi nhập hiện "Đã tạo X, cập nhật kết quả chờ Y".
- [ ] **Step 2: Chạy `npx vitest run components/test-cases/import-dialog.test.tsx`** → đỏ.
- [ ] **Step 3: Cài đặt** + chuỗi vi.json (mục `testCases.import.*`).
- [ ] **Step 4: Chạy lại** → xanh, `npx tsc --noEmit` sạch.
- [ ] **Step 5: Commit** `feat(frontend): xem trước kết quả chờ khi nhập Excel`.

### Task 6: Frontend — bộ lọc, nhãn "Chờ chạy" và bảng chạy hàng loạt

**Files:**
- Create: `frontend/lib/use-batch-results.ts`, `frontend/components/test-cases/batch-run-dialog.tsx`
- Modify: `frontend/app/(app)/projects/[projectId]/test-cases/page.tsx`, `frontend/components/test-cases/filters-bar.tsx`, `frontend/components/test-cases/status-badge.tsx` (nhãn "Chờ chạy: Fail"), `frontend/messages/vi.json`
- Test: `frontend/components/test-cases/batch-run-dialog.test.tsx` (mới), `frontend/lib/use-batch-results.test.tsx` (mới), `frontend/app/(app)/projects/[projectId]/test-cases/page.test.tsx`

**Interfaces:**
- Consumes: `POST batch-results` (Task 4); `TestCase.pending`.
- Produces: `useBatchResults(projectId)` → mutation nhận `BatchRequest`, trả `BatchResponse`; `<BatchRunDialog cases: TestCase[] open onClose />`; môi trường nhớ ở `localStorage` (bọc try/catch), key theo project.

- [ ] **Step 1: Test đỏ:** bộ lọc "Sẵn sàng chạy (N)" và "Thiếu kết quả (M)" đếm/lọc đúng theo điều kiện spec 4.4; nhãn "Chờ chạy: Fail"; chọn 3 case → nút "Chạy 3 case" mở bảng; dòng có `pending` được điền sẵn; Pass bấm là gọi API 1 case rồi hiện ✓; Fail/Blocked cần Kết quả sau test mới bật nút Lưu; Fail thiếu ảnh hiện cảnh báo vàng nhưng vẫn lưu được; "Lưu tất cả" gửi đúng một request cho các dòng đã chọn chưa lưu; "Đánh tất cả chưa chọn là Pass" chỉ điền giao diện (không gọi API); thiếu Môi trường → không lưu; dòng đã lưu không sửa được; lỗi riêng dòng hiện tại dòng đó, dòng khác vẫn ✓; 409 → giữ nguyên dòng chưa lưu, hiện thông báo; đóng khi còn dòng chưa lưu → hỏi "Còn N kết quả chưa lưu".
- [ ] **Step 2: Chạy, thấy đỏ.**
- [ ] **Step 3: Cài đặt.** Tái dùng `enum-select`, bộ chọn ảnh/video của `manual-run-panel.tsx` (tách thành component dùng chung nếu cần, giữ test cũ xanh). Sau khi lưu xong gọi invalidate query test-cases.
- [ ] **Step 4: Chạy lại** các file test, rồi `npx vitest run` toàn bộ, `tsc`, `eslint` → sạch.
- [ ] **Step 5: Commit** `feat(frontend): chạy hàng loạt test case`.

### Task 7: Frontend — nút "Lưu và chạy" trong form tạo case

**Files:**
- Modify: `frontend/components/test-cases/case-form.tsx`, `frontend/messages/vi.json`
- Test: `frontend/components/test-cases/case-form.test.tsx`

**Interfaces:**
- Consumes: `useBatchResults` (Task 6), hook tạo case hiện có trong `use-test-cases.ts` (trả `TestCase` đã tạo).
- Produces: form tạo case Manual có hai nút "Lưu" và "Lưu và chạy"; "Lưu và chạy" mở phần kết quả dưới form (Trạng thái, Kết quả sau test, Bước lỗi, Môi trường, Bản build, ảnh/video tuỳ chọn). Case Tự động không có nút này; form sửa case không có.

- [ ] **Step 1: Test đỏ:** "Lưu" như cũ; "Lưu và chạy" bấm lần đầu mở phần kết quả, lần sau (đủ dữ liệu) tạo case rồi gọi `batch-results` với đúng `case_id`/`version` vừa tạo; tạo thành công nhưng chạy lỗi → hiện "Đã lưu case nhưng chưa chạy được: …" và chuyển tới trang case; chọn Tự động → ẩn nút "Lưu và chạy".
- [ ] **Step 2: Chạy, thấy đỏ.**
- [ ] **Step 3: Cài đặt.**
- [ ] **Step 4: Chạy lại** → xanh; `tsc`, `eslint` sạch.
- [ ] **Step 5: Commit** `feat(frontend): Lưu và chạy khi tạo test case`.

### Task 8: Tài liệu và kiểm tra cuối

**Files:**
- Modify: `DECISIONS.md` (mục 44: kết quả chờ không tăng version, batch một Run, bước lỗi tuỳ chọn), `HANDOFF.md`, `docs/superpowers/specs/2026-11-27-import-results-batch-run-design.md` (nếu lệch thực tế)

- [ ] **Step 1:** Cập nhật `DECISIONS.md` và `HANDOFF.md` ("Đã xong: nhập kết quả từ Excel — Phần 2", việc còn dở).
- [ ] **Step 2: Chạy toàn bộ:** `cd backend && pytest -q && ruff check .`; `cd frontend && npx vitest run && npx tsc --noEmit && npx eslint`. Expected: tất cả xanh.
- [ ] **Step 3: Commit** `docs: cập nhật HANDOFF sau Phần 2`.
- [ ] **Step 4:** Review cả nhánh bằng một subagent riêng (xem skill executing-plans), sửa lỗi Quan trọng bằng TDD, rồi hỏi chủ dự án trước khi push/PR.
