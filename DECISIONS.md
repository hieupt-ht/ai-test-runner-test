# Các quyết định và giả định

Ghi lại những chỗ tài liệu thiết kế chưa nói rõ và cách đã chọn. Mục mới thêm vào cuối file.

1. **Backend viết đồng bộ (sync), endpoint khai báo bằng `def`.** FastAPI tự chạy các hàm này trong threadpool. Thư viện Google Sheets vốn đồng bộ, nên viết sync giúp code đơn giản và dễ đọc hơn async.
2. **Next.js 16.4 bật `cacheComponents`.** next-intl chỉ dùng ở phía client (nạp sẵn `messages/vi.json`), không đọc gì từ request trên server, để không phải bọc `<Suspense>` khắp nơi.
3. **Kiểu TypeScript sinh từ OpenAPI** bằng lệnh `npm run gen:api`. Lệnh này xuất OpenAPI trực tiếp từ code backend, không cần bật server.
4. **Backend chạy bằng `uvicorn app.main:create_app --factory`**, không tạo biến `app` ở cấp module, để import `app.main` trong test không tự đọc cấu hình thật.
5. **Một file `.env` duy nhất ở thư mục gốc**, dùng chung cho Docker và khi chạy backend trực tiếp. Test luôn dùng `Settings(_env_file=None)` để không phụ thuộc cấu hình trên máy.
6. **Bootstrap Admin**: tên hiển thị mặc định là "Admin". Admin đổi lại tên trong trang Người dùng.
7. **Người ngoài dự án nhận 404, không phải 403**, để không lộ là dự án đó có tồn tại.
8. **Repo và Google Sheet của dự án không đổi được sau khi tạo.** Đổi repo làm `code_paths` của các màn hình mất ý nghĩa. Branch vẫn đổi được.
9. **Mã dự án `PRJ-0001`** tính bằng số lớn nhất hiện có + 1 (trong khoá của tab `Projects`). Mã màn hình `SC-0001` và việc được giao `AS-0001` lấy từ bộ đếm ở tab `Meta` của Sheet dự án.
10. **Chỉ giao việc cho Tester đang hoạt động trong dự án.** Deadline tính theo giờ Việt Nam và không được ở quá khứ.
11. **Không xoá màn hình đang được giao việc, không bỏ thành viên đang được giao việc.** Phải bỏ giao việc trước.
12. **Trạng thái việc ở M2 luôn là `TODO`.** Từ M3, trạng thái tự suy ra từ các test case.
13. **Một khoá cho cả tab khi ghi** (`lock:system:projects`, `lock:system:project-members`, `lock:<project_id>:screens`, `lock:<project_id>:assignments`), vì thêm hoặc xoá dòng có thể làm các dòng khác dịch chỗ.
14. **Giao diện chưa có nút đổi deadline.** API `PATCH /api/projects/{id}/assignments/{id}` đã có và đã có test; tạm thời đổi deadline bằng cách bỏ giao việc rồi giao lại.
15. **Tester chỉ tạo case trên màn hình được giao cho mình; sửa được case mình tạo hoặc case thuộc màn hình được giao.** Bị bỏ giao việc vẫn sửa được case mình tạo.
16. **Trạng thái việc tính theo các case do chính tester đó tạo trên màn hình đó.** Mọi case của tester đều `DEPRECATED` thì coi như `TODO`. M3 chưa có run nên chưa bao giờ ra `TESTED`.
17. **Không đổi `screen_id` của case sau khi tạo.** Mã case `TC-000123` cũng không sửa được.
18. **Mỗi bước của case: `action` bắt buộc, `expected` được để trống.**
19. **Ai có quyền sửa case thì được chuyển case sang `DEPRECATED`; chỉ QA Lead/Admin khôi phục.** Khôi phục đưa case về `DRAFT`.
20. **Không xoá màn hình đang có test case**, kể cả case đã `DEPRECATED`.
21. **Mọi thao tác chuyển trạng thái cũng gửi `version` và cũng bị kiểm tra xung đột.** Nhờ vậy QA Lead không duyệt nhầm một nội dung mà mình chưa đọc.
22. **Lọc, tìm, phân trang làm ở trình duyệt.** Tìm không phân biệt hoa thường và dấu tiếng Việt.
23. **Quy tắc khoá khi ghi case.** Tạo case khoá cả tab `lock:<project_id>:test-cases`; sửa case khoá theo bản ghi `lock:<project_id>:test-case:<id>` (tab `TestCases` không xoá dòng nên dòng không dịch chỗ). Khi lồng khoá, luôn lấy `assignments` trước rồi mới `test-cases`, không bao giờ ngược lại.
24. **Cập nhật trạng thái việc sau khi lưu case là "cố gắng hết sức".** Case đã ghi xong thì không được báo lỗi nữa: nếu khoá `assignments` bận hoặc Sheet lỗi, API vẫn trả case đã lưu (tránh người dùng bấm lại và sinh case trùng). Trạng thái việc sẽ được tính lại ở lần ghi sau của màn hình đó.
25. **Cột `status` của Assignments là giá trị suy ra** từ các thao tác case đã ghi vào AuditLog, nên việc cập nhật nó không ghi AuditLog riêng.
26. **Dòng AuditLog của case được ghi ngay sau khi nhả khoá bản ghi.** Khi nhiều người sửa cùng lúc, thứ tự các dòng AuditLog có thể lệch nhẹ so với thứ tự `version`.
27. **Danh sách test case, việc được giao và màn hình được cache trong Redis 60 giây** (`sheet_cache_ttl_seconds`), vì mỗi lần gọi Google mất khoảng 0,4 giây. Ghi xong là xoá cache ngay. Việc kiểm tra phiên bản khi lưu case và mọi lần đọc trong khoá (kiểm tra rồi ghi) luôn đọc thẳng Sheet, nên cache cũ không gây mất dữ liệu. Đổi lại: sửa tay trực tiếp trên Google Sheet có thể mất tới 60 giây mới hiện ra trong app. Điều này thay quyết định cũ "không cache test case" (spec 9.7).
28. **"Bị trả lại" không lưu thành một cột riêng.** Case Nháp có lần đổi trạng thái mới nhất là `RETURN` trong AuditLog thì coi là bị trả lại; lý do là nhận xét của dòng đó. "Việc của tôi" hiện danh sách này kèm nút "Viết lại".
29. **Case chỉ sinh issue khi được duyệt.** Case chưa có issue và chưa `APPROVED` được bỏ qua. Issue đã có thì cập nhật khi nội dung/trạng thái case đổi, kể cả ngừng dùng (đóng issue) và khôi phục (mở lại).
30. **Sheet là nguồn chính, issue là bản sao một chiều trong repo của dự án.** Tìm issue bằng label `tc:<mã case>` ở đúng `repo_full_name`, không thêm cột Sheet. Mã case có thể lặp lại giữa các dự án.
31. **Đồng bộ tự động chạy tuần tự trong một luồng nền sau khi Sheet đã lưu.** Lỗi GitHub chỉ ghi cảnh báo, không làm hỏng thao tác lưu. QA Lead/Admin có nút đồng bộ lại, tối đa 200 case mỗi lượt, trả lỗi theo từng case.
32. **Repo app đang test có thể công khai.** Thân issue không có `test_data`, email người tạo/sửa; hành động tự do được thoát ký tự Markdown và nhắc tên `@`.
33. **Codex do người dùng tự mở; app không tự chạy agent.** Codex đọc issue qua GitHub MCP, lấy PASS/FAIL từ báo cáo JSON Playwright, comment lên issue, rồi gọi API riêng để ghi `Runs`/`Results`.
34. **API agent có token riêng `AGENT_API_TOKEN`.** Không cấu hình thì trả 404; token sai trả 401 trước khi kiểm tra body. API chỉ ghi kết quả cho case đã duyệt trong đúng dự án, không dùng cookie đăng nhập.
35. **Thông báo chỉ lưu trong Redis, tối đa 100 thông báo mỗi người và tự hết hạn sau 30 ngày.** Thông báo là dữ liệu hỗ trợ; nếu Redis mất dữ liệu thì dự án, test case và kết quả test trong Google Sheets vẫn còn nguyên.
36. **Dự án chỉ có thao tác Lưu trữ, không có thao tác xoá.** Dữ liệu cũ được giữ lại để còn tra cứu lịch sử và kết quả test.
37. **Agent comment hoặc ghi kết quả không làm xoá hay đóng GitHub issue.** Issue chỉ đóng khi case chuyển sang `DEPRECATED` (ngừng dùng), và được mở lại khi case được khôi phục.
38. **Chỉ Admin được mở Google Sheet từ giao diện.** QA Lead, Tester và Viewer làm việc qua ứng dụng để các kiểm tra quyền và quy tắc nghiệp vụ luôn được áp dụng.
39. **Việc đã hoàn thành không bị xoá.** Trang "Việc của tôi" chia tab "Đang làm" và "Đã xong" để giữ lịch sử nhưng vẫn giúp danh sách hiện tại gọn.
40. **Ảnh/video lưu được ở Cloudinary hoặc Google Drive, Admin chọn theo từng dự án (`Project.storage`).** Nơi lưu của một file nhận ra từ link của nó, nên đổi nơi lưu chỉ ảnh hưởng file mới. Drive dùng OAuth của Gmail cá nhân (scope `drive.file`, refresh token trong `.env`) vì service account không chứa file được trên Gmail cá nhân. Cloudinary tải thẳng từ trình duyệt bằng chữ ký; Drive thì gửi file cho backend rồi backend đẩy lên (để không lộ token). Chấp nhận: video Drive chỉ có ảnh đại diện trong issue GitHub.
41. **Khoá theo người tạo: tester chỉ sửa case mình tạo; được giao màn hình thì chỉ chạy.** Trước đây được giao màn hình là sửa được case của người khác. Nay tách hai quyền (`can_edit` và `can_run`) để nhiều người cùng chạy một case mà không ai sửa nhầm case người khác viết (spec nhập test case từ Excel, mục 4).
42. **Kết quả test tay FAIL phải có ít nhất một ảnh hoặc video (kể cả ảnh từng bước).** Kết quả của agent không đổi luật.
43. **Kết quả test tay FAIL không còn bắt buộc ảnh hoặc video (2026-11-27).** Tester test theo file Excel nên ảnh là "có thì tốt": app chỉ nhắc, vẫn ghi kết quả và tạo issue. Thay luật số 42; kết quả của agent không đổi.
44. **Kết quả nhập từ Excel là "kết quả chờ" trên case, chạy hàng loạt ghi một Run (2026-11-27).** Nhập file không bao giờ chạy case: Trạng thái, Kết quả sau test, Bước lỗi, Link bằng chứng (https, vd. Google Drive, mỗi case một link, thành `legacy_url` của kết quả khi chạy) lưu ở 4 cột `pending_*` cuối tab `TestCases`; ghi hoặc xoá chúng không tăng `version`, không đổi `updated_at`/`updated_by` (tránh báo "Case vừa được sửa" oan), chỉ có AuditLog `PENDING_RESULT`. Nhập lại file có case đã có (cùng màn hình và tiêu đề chuẩn hoá) không tạo trùng, chỉ ghi đè kết quả chờ. `POST /test-cases/batch-results` ghi tối đa 50 case trong một Run, mỗi case xét riêng; kết quả từng bước do server dựng; bước lỗi không bắt buộc (cả chạy tay). Chạy xong bằng đường nào cũng xoá kết quả chờ.
