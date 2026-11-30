import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { NextIntlClientProvider } from "next-intl"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { BatchRunDialog } from "@/components/test-cases/batch-run-dialog"
import { ApiError } from "@/lib/api/client"
import type { TestCase } from "@/lib/api/types"
import messages from "@/messages/vi.json"

const mocks = vi.hoisted(() => ({ run: vi.fn() }))

vi.mock("@/lib/use-batch-results", () => ({
  useBatchResults: () => ({ mutateAsync: mocks.run, isPending: false }),
}))
// Ô chọn ảnh thật cần mạng: nút giả lập thêm một ảnh bằng chứng.
vi.mock("@/components/media/media-picker", () => ({
  MediaPicker: ({ onChange }: { onChange?: (next: unknown[]) => void }) => (
    <button
      type="button"
      onClick={() =>
        onChange?.([
          { kind: "image", url: "https://x/a.png", public_id: "ai-test-runner/p/evidence/a", note: "" },
        ])
      }
    >
      thêm-ảnh
    </button>
  ),
}))

function makeCase(id: string, title: string, overrides: Partial<TestCase> = {}): TestCase {
  return {
    id,
    title,
    screen_id: "SC-0001",
    version: 3,
    status: "DRAFT",
    execution_mode: "MANUAL",
    steps: [
      { action: "Mở trang", expected: "", guide_media: [] },
      { action: "Bấm nút", expected: "", guide_media: [] },
    ],
    pending: null,
    ...overrides,
  } as unknown as TestCase
}

const CASES = [
  makeCase("TC-000001", "Đăng nhập thành công"),
  makeCase("TC-000002", "Sai mật khẩu"),
  makeCase("TC-000003", "Quên mật khẩu"),
]

function dialogTree(cases: TestCase[], onOpenChange: () => void) {
  return (
    <NextIntlClientProvider locale="vi" messages={messages}>
      <BatchRunDialog projectId="P1" storage="cloudinary" cases={cases} open onOpenChange={onOpenChange} />
    </NextIntlClientProvider>
  )
}

function renderDialog(cases: TestCase[] = CASES, onOpenChange = vi.fn()) {
  const view = render(dialogTree(cases, onOpenChange))
  return Object.assign(onOpenChange, { rerenderCases: (next: TestCase[]) => view.rerender(dialogTree(next, onOpenChange)) })
}

function savedReply(...ids: string[]) {
  return {
    run_id: "RUN-0001",
    saved: ids.map((id) => ({ case_id: id, case: makeCase(id, "x", { version: 4, status: "TESTED" }) })),
    errors: [],
  }
}

function setEnvironment(value = "Pixel 7 / Android 14") {
  fireEvent.change(screen.getByLabelText("Môi trường"), { target: { value } })
}

function choose(id: string, label: "Pass" | "Fail" | "Blocked") {
  fireEvent.click(screen.getByLabelText(`${id}: ${label}`))
}

describe("Bảng chạy hàng loạt", () => {
  beforeEach(() => {
    mocks.run.mockReset()
    localStorage.clear()
  })
  afterEach(cleanup)

  it("đang gửi thì khoá các nút chọn kết quả, kết quả hiện đúng cái đã gửi", async () => {
    let finish: (value: unknown) => void = () => {}
    mocks.run.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    renderDialog()
    setEnvironment()

    choose("TC-000001", "Pass")

    await waitFor(() => expect(screen.getByLabelText("TC-000001: Fail")).toBeDisabled())
    expect(screen.getByLabelText("TC-000001: Pass")).toBeDisabled()
    finish(savedReply("TC-000001"))
    expect(await screen.findByText("Đã chạy 1/3")).toBeInTheDocument()
    expect(screen.getByLabelText("TC-000001: Pass")).toBeChecked()
  })

  it("danh sách tải lại với version mới thì dòng chưa lưu vẫn gửi version lúc mở bảng", async () => {
    mocks.run.mockResolvedValue(savedReply("TC-000002"))
    const view = renderDialog()
    setEnvironment()
    view.rerenderCases(CASES.map((c) => ({ ...c, version: 9 }) as TestCase))

    choose("TC-000002", "Pass")

    await waitFor(() => expect(mocks.run).toHaveBeenCalledTimes(1))
    expect(mocks.run.mock.calls[0][0].items[0]).toMatchObject({ case_id: "TC-000002", version: 3 })
  })

  it("liệt kê từng case kèm tiến độ đã chạy", () => {
    renderDialog()

    for (const c of CASES) expect(screen.getByText(c.title)).toBeInTheDocument()
    expect(screen.getByText("Đã chạy 0/3")).toBeInTheDocument()
  })

  it("điền sẵn kết quả chờ của case", () => {
    const withPending = makeCase("TC-000009", "Có kết quả chờ", {
      pending: { status: "FAIL", actual_result: "Hiện lỗi 500", failed_step: 2 },
    })
    renderDialog([withPending])

    expect(screen.getByLabelText("TC-000009: Fail")).toBeChecked()
    expect(screen.getByLabelText("Kết quả sau test TC-000009")).toHaveValue("Hiện lỗi 500")
    expect(screen.getByLabelText("Bước lỗi TC-000009")).toHaveValue("2")
  })

  it("điền sẵn link bằng chứng từ kết quả chờ và gửi kèm khi lưu", async () => {
    mocks.run.mockResolvedValue(savedReply("TC-000009"))
    const withLink = makeCase("TC-000009", "Có link", {
      pending: { status: "PASS", actual_result: "", evidence_url: "https://drive.google.com/x" },
    })
    renderDialog([withLink])
    setEnvironment()

    expect(screen.getByLabelText("Link bằng chứng (Google Drive...), không bắt buộc TC-000009")).toHaveValue(
      "https://drive.google.com/x",
    )
    fireEvent.click(screen.getByRole("button", { name: /Lưu tất cả/ }))

    await waitFor(() => expect(mocks.run).toHaveBeenCalledTimes(1))
    expect(mocks.run.mock.calls[0][0].items[0]).toMatchObject({
      evidence_url: "https://drive.google.com/x",
    })
  })

  it("link không phải https thì báo lỗi và chưa lưu được", () => {
    renderDialog()
    setEnvironment()
    fireEvent.change(
      screen.getByLabelText("Link bằng chứng (Google Drive...), không bắt buộc TC-000001"),
      { target: { value: "http://x.com" } },
    )
    choose("TC-000001", "Pass")

    expect(screen.getByText("Link phải bắt đầu bằng https://")).toBeInTheDocument()
    expect(mocks.run).not.toHaveBeenCalled()
  })

  it("nhớ môi trường của lần nhập gần nhất", () => {
    localStorage.setItem("manual-run-environment", "Chrome 130")
    renderDialog()

    expect(screen.getByLabelText("Môi trường")).toHaveValue("Chrome 130")
  })

  it("bấm Pass là lưu ngay dòng đó trong một request", async () => {
    mocks.run.mockResolvedValue(savedReply("TC-000001"))
    renderDialog()
    setEnvironment()

    choose("TC-000001", "Pass")

    await waitFor(() => expect(mocks.run).toHaveBeenCalledTimes(1))
    expect(mocks.run).toHaveBeenCalledWith({
      environment: "Pixel 7 / Android 14",
      build_version: "",
      items: [expect.objectContaining({ case_id: "TC-000001", version: 3, status: "PASS" })],
    })
    expect(await screen.findByText("Đã chạy 1/3")).toBeInTheDocument()
    expect(screen.getByLabelText("TC-000001: Pass")).toBeDisabled()
  })

  it("chưa nhập môi trường thì bấm Pass chỉ chọn, chưa lưu", () => {
    renderDialog()

    choose("TC-000001", "Pass")

    expect(mocks.run).not.toHaveBeenCalled()
    expect(screen.getByText("Hãy nhập Môi trường trước khi lưu.")).toBeInTheDocument()
  })

  it("Fail cần Kết quả sau test mới lưu được và gửi bước lỗi", async () => {
    mocks.run.mockResolvedValue(savedReply("TC-000002"))
    renderDialog()
    setEnvironment()
    choose("TC-000002", "Fail")
    const row = screen.getByText("Sai mật khẩu").closest("li") as HTMLElement
    const save = within(row).getByRole("button", { name: "Lưu" })
    expect(save).toBeDisabled()

    fireEvent.change(screen.getByLabelText("Kết quả sau test TC-000002"), {
      target: { value: "Hiện lỗi 500" },
    })
    fireEvent.change(screen.getByLabelText("Bước lỗi TC-000002"), { target: { value: "2" } })
    expect(save).toBeEnabled()
    fireEvent.click(save)

    await waitFor(() => expect(mocks.run).toHaveBeenCalledTimes(1))
    expect(mocks.run.mock.calls[0][0].items[0]).toMatchObject({
      case_id: "TC-000002",
      status: "FAIL",
      actual_result: "Hiện lỗi 500",
      failed_step: 2,
    })
  })

  it("Fail chưa có ảnh/video chỉ nhắc màu vàng, vẫn lưu được", () => {
    renderDialog()
    setEnvironment()
    choose("TC-000002", "Fail")
    fireEvent.change(screen.getByLabelText("Kết quả sau test TC-000002"), { target: { value: "Lỗi" } })

    expect(screen.getByText("Nên thêm ảnh hoặc video để dev dễ tìm lỗi.")).toBeInTheDocument()
    const row = screen.getByText("Sai mật khẩu").closest("li") as HTMLElement
    expect(within(row).getByRole("button", { name: "Lưu" })).toBeEnabled()

    fireEvent.click(within(row).getByRole("button", { name: "thêm-ảnh" }))
    expect(screen.queryByText("Nên thêm ảnh hoặc video để dev dễ tìm lỗi.")).not.toBeInTheDocument()
  })

  it("Lưu tất cả gửi MỘT request cho các dòng đủ điều kiện, dòng thiếu thì báo lỗi dòng đó", async () => {
    mocks.run.mockResolvedValue(savedReply("TC-000002"))
    renderDialog()
    // Cố ý không nhập môi trường lúc chọn để Pass không tự lưu
    choose("TC-000001", "Fail") // thiếu Kết quả sau test
    choose("TC-000002", "Pass")
    setEnvironment()

    fireEvent.click(screen.getByRole("button", { name: "Lưu tất cả (1)" }))

    await waitFor(() => expect(mocks.run).toHaveBeenCalledTimes(1))
    const items = mocks.run.mock.calls[0][0].items
    expect(items.map((i: { case_id: string }) => i.case_id)).toEqual(["TC-000002"])
    expect(screen.getByText("Cần ghi Kết quả sau test")).toBeInTheDocument()
  })

  it("Đánh tất cả chưa chọn là Pass chỉ điền giao diện, chưa lưu", () => {
    renderDialog()
    setEnvironment()
    choose("TC-000001", "Fail")

    fireEvent.click(screen.getByRole("button", { name: "Đánh tất cả chưa chọn là Pass" }))

    expect(mocks.run).not.toHaveBeenCalled()
    expect(screen.getByLabelText("TC-000001: Fail")).toBeChecked() // dòng đã chọn giữ nguyên
    expect(screen.getByLabelText("TC-000002: Pass")).toBeChecked()
    expect(screen.getByLabelText("TC-000003: Pass")).toBeChecked()
  })

  it("lỗi riêng một case hiện ở dòng đó, các dòng khác vẫn lưu", async () => {
    mocks.run.mockResolvedValue({
      run_id: "RUN-0001",
      saved: savedReply("TC-000002").saved,
      errors: [{ case_id: "TC-000001", message: "Case vừa được sửa, hãy tải lại" }],
    })
    renderDialog()
    choose("TC-000001", "Pass")
    choose("TC-000002", "Pass")
    setEnvironment()

    fireEvent.click(screen.getByRole("button", { name: "Lưu tất cả (2)" }))

    expect(await screen.findByText("Case vừa được sửa, hãy tải lại")).toBeInTheDocument()
    expect(screen.getByText("Đã chạy 1/3")).toBeInTheDocument()
    expect(screen.getByLabelText("TC-000001: Pass")).toBeEnabled() // còn sửa và lưu lại được
  })

  it("422 (không case nào ghi được) hiện lỗi từng dòng", async () => {
    mocks.run.mockRejectedValue(
      new ApiError(422, "Không ghi được kết quả nào", {
        errors: [{ case_id: "TC-000001", message: "Case này chạy tự động" }],
      }),
    )
    renderDialog()
    choose("TC-000001", "Pass")
    setEnvironment()

    fireEvent.click(screen.getByRole("button", { name: "Lưu tất cả (1)" }))

    expect(await screen.findByText("Case này chạy tự động")).toBeInTheDocument()
  })

  it("409 khoá bận: báo chung, giữ nguyên các dòng chưa lưu", async () => {
    mocks.run.mockRejectedValue(new ApiError(409, "Đang có người ghi kết quả, hãy thử lại"))
    renderDialog()
    choose("TC-000001", "Pass")
    setEnvironment()

    fireEvent.click(screen.getByRole("button", { name: "Lưu tất cả (1)" }))

    expect(await screen.findByText("Đang có người ghi kết quả, hãy thử lại")).toBeInTheDocument()
    expect(screen.getByLabelText("TC-000001: Pass")).toBeChecked()
    expect(screen.getByLabelText("TC-000001: Pass")).toBeEnabled()
    expect(screen.getByText("Đã chạy 0/3")).toBeInTheDocument()
  })

  it("đóng khi còn dòng đã chọn chưa lưu thì hỏi lại", () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false)
    const onOpenChange = renderDialog()
    choose("TC-000001", "Pass")

    fireEvent.click(screen.getByRole("button", { name: "Đóng" }))

    expect(confirm).toHaveBeenCalledWith("Còn 1 kết quả chưa lưu. Đóng bảng?")
    expect(onOpenChange).not.toHaveBeenCalled()

    confirm.mockReturnValue(true)
    fireEvent.click(screen.getByRole("button", { name: "Đóng" }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
    confirm.mockRestore()
  })

  it("không còn dòng nào chưa lưu thì đóng luôn, không hỏi", () => {
    const confirm = vi.spyOn(window, "confirm")
    const onOpenChange = renderDialog()

    fireEvent.click(screen.getByRole("button", { name: "Đóng" }))

    expect(confirm).not.toHaveBeenCalled()
    expect(onOpenChange).toHaveBeenCalledWith(false)
    confirm.mockRestore()
  })
})
