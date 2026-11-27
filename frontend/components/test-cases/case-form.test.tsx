import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react"
import { NextIntlClientProvider } from "next-intl"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { toast } from "sonner"

import { CaseForm } from "@/components/test-cases/case-form"
import messages from "@/messages/vi.json"

vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }))
const createMock = vi.hoisted(() => vi.fn())
const batchMock = vi.hoisted(() => vi.fn())
const pushMock = vi.hoisted(() => vi.fn())
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: pushMock }) }))
vi.mock("@/lib/use-batch-results", () => ({
  useBatchResults: () => ({ mutateAsync: batchMock, isPending: false }),
}))
vi.mock("@/lib/use-test-cases", () => ({
  useCreateTestCase: () => ({ mutateAsync: createMock, isPending: false }),
  useUpdateTestCase: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useTransitionTestCase: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRefreshCases: () => vi.fn(),
}))
// Ô chọn ảnh thật cần mạng; ở đây chỉ cần giả lập "đang tải lên".
// Dự án này lưu ảnh/video ở Drive: form phải chuyển thông tin đó xuống ô chọn ảnh.
vi.mock("@/lib/use-projects", () => ({
  useProject: () => ({ data: { storage: "drive" } }),
}))
vi.mock("@/components/media/media-picker", () => ({
  MediaPicker: ({
    onBusyChange,
    storage,
  }: {
    onBusyChange?: (busy: boolean) => void
    storage?: string
  }) => (
    <button type="button" data-storage={storage} onClick={() => onBusyChange?.(true)}>
      giả-lập-tải-lên
    </button>
  ),
}))

function renderForm() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <NextIntlClientProvider locale="vi" messages={messages}>
        <CaseForm
          projectId="PRJ-0001"
          screens={[{ id: "SC-0001", name: "Đăng nhập" } as never]}
          defaultScreenId="SC-0001"
        />
      </NextIntlClientProvider>
    </QueryClientProvider>,
  )
}

// Case mới mặc định là test tay (không có "Gửi duyệt"); đổi sang Tự động để dùng luồng duyệt.
function chooseAutomation() {
  fireEvent.click(screen.getByRole("button", { name: "Tự động" }))
}

describe("CaseForm", () => {
  afterEach(cleanup)

  it("case mới mặc định là Test tay và không có nút gửi duyệt", () => {
    renderForm()
    expect(screen.getByRole("button", { name: "Test tay" })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByRole("button", { name: "Tự động" })).toHaveAttribute("aria-pressed", "false")
    expect(screen.queryByRole("button", { name: "Lưu và gửi duyệt" })).not.toBeInTheDocument()
    // Test tay không có bước duyệt nên nút lưu không gọi là "nháp"
    expect(screen.getByRole("button", { name: "Lưu test case" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Lưu nháp" })).not.toBeInTheDocument()
  })

  it("bấm Tự động thì hiện ghi chú về agent và có lại nút gửi duyệt", () => {
    renderForm()
    expect(screen.queryByText(/Agent sẽ chạy sau khi case được duyệt/)).not.toBeInTheDocument()
    chooseAutomation()
    expect(screen.getByRole("button", { name: "Tự động" })).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByText(/Agent sẽ chạy sau khi case được duyệt/)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Lưu và gửi duyệt" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Lưu nháp" })).toBeInTheDocument()
  })

  it.each([
    ["mặc định", false, "MANUAL"],
    ["chọn Tự động", true, "AUTOMATION"],
  ])("lưu case (%s) gửi execution_mode %s", async (_name, automation, expected) => {
    createMock.mockResolvedValue({ id: "TC-000001", version: 1 })
    renderForm()
    if (automation) chooseAutomation()
    fireEvent.change(screen.getByLabelText("Tiêu đề"), { target: { value: "Đăng nhập đúng" } })
    fireEvent.change(screen.getByLabelText("Thao tác 1"), { target: { value: "Mở trang" } })
    fireEvent.change(screen.getByLabelText("Kết quả mong đợi"), { target: { value: "Vào được" } })
    fireEvent.click(screen.getByRole("button", { name: automation ? "Lưu nháp" : "Lưu test case" }))
    await vi.waitFor(() =>
      expect(createMock).toHaveBeenCalledWith(expect.objectContaining({ execution_mode: expected })),
    )
  })

  it("truyền nơi lưu của dự án cho ô chọn ảnh/video", () => {
    renderForm()
    const pickers = screen.getAllByRole("button", { name: "giả-lập-tải-lên" })
    expect(pickers.length).toBeGreaterThan(0)
    for (const picker of pickers) expect(picker).toHaveAttribute("data-storage", "drive")
  })

  it("có ô Nền tảng, Loại, Regression và Bắt đầu tại", () => {
    renderForm()
    expect(screen.getByRole("combobox", { name: "Nền tảng" })).toBeInTheDocument()
    expect(screen.getByRole("combobox", { name: "Loại test" })).toBeInTheDocument()
    expect(screen.getByRole("checkbox", { name: "Regression" })).not.toBeChecked()
    expect(screen.getByLabelText("Bắt đầu tại")).toBeInTheDocument()
  })

  it("nhắc không chụp mật khẩu hay thông tin cá nhân", () => {
    renderForm()
    expect(
      screen.getByText(
        "Đừng chụp mật khẩu hoặc thông tin cá nhân; ảnh có thể hiện trong issue công khai.",
      ),
    ).toBeInTheDocument()
  })

  it("gom điều kiện, dữ liệu, điều kiện sau, mã yêu cầu vào một mục thu gọn", () => {
    renderForm()
    const summary = screen.getByText("Điều kiện, dữ liệu, ...")
    const section = summary.closest("details") as HTMLElement
    expect(section).not.toBeNull()
    expect(section).not.toHaveAttribute("open")
    for (const label of [
      "Điều kiện tiên quyết",
      "Dữ liệu kiểm thử",
      "Điều kiện sau",
      "Mã yêu cầu",
    ]) {
      expect(within(section).getByLabelText(label)).toBeInTheDocument()
    }
  })

  it("khoá nút Lưu và Gửi khi còn đang tải ảnh/video", () => {
    renderForm()
    chooseAutomation()
    expect(screen.getByRole("button", { name: "Lưu nháp" })).toBeEnabled()

    fireEvent.click(screen.getAllByRole("button", { name: "giả-lập-tải-lên" })[0])

    expect(screen.getByRole("button", { name: "Lưu nháp" })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Lưu và gửi duyệt" })).toBeDisabled()
  })

  it("bấm Gửi khi form chưa hợp lệ thì báo lỗi bằng thông báo nổi, không im lặng", async () => {
    renderForm()
    chooseAutomation()
    // Tiêu đề, bước, kết quả mong đợi đều đang trống
    fireEvent.click(screen.getByRole("button", { name: "Lưu và gửi duyệt" }))
    // Thông báo phải nói rõ ô nào sai, không chỉ bảo "xem chữ đỏ"
    await vi.waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        expect.stringContaining("Tiêu đề, Các bước 1, Kết quả mong đợi"),
      ),
    )
  })

  it("lỗi nằm trong mục thu gọn thì tự mở mục đó ra để thấy chữ đỏ", async () => {
    renderForm()
    chooseAutomation()
    fireEvent.change(screen.getByLabelText("Điều kiện tiên quyết"), {
      target: { value: "x".repeat(2001) },
    })
    fireEvent.click(screen.getByRole("button", { name: "Lưu và gửi duyệt" }))
    await vi.waitFor(() =>
      expect(screen.getByText("Điều kiện, dữ liệu, ...").closest("details")).toHaveAttribute("open"),
    )
  })
})

describe("CaseForm – sửa case test tay", () => {
  afterEach(cleanup)

  it("case test tay đã kiểm thử: nhắc sửa sẽ về Nháp, không có nút gửi duyệt", () => {
    const testCase = {
      id: "TC-000001",
      title: "Đăng nhập",
      steps: [{ action: "Mở", expected: "", guide_media: [] }],
      status: "TESTED",
      version: 3,
      execution_mode: "MANUAL",
    }
    render(
      <QueryClientProvider client={new QueryClient()}>
        <NextIntlClientProvider locale="vi" messages={messages}>
          <CaseForm projectId="PRJ-0001" testCase={testCase as never} />
        </NextIntlClientProvider>
      </QueryClientProvider>,
    )
    expect(screen.getByText("Sửa nội dung sẽ đưa case về Nháp, cần chạy test lại.")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Lưu và gửi duyệt" })).not.toBeInTheDocument()
  })
})

describe("CaseForm – màn hình", () => {
  afterEach(cleanup)

  function renderWithScreens(screens: unknown[], defaultScreenId?: string) {
    return render(
      <QueryClientProvider client={new QueryClient()}>
        <NextIntlClientProvider locale="vi" messages={messages}>
          <CaseForm
            projectId="PRJ-0001"
            screens={screens as never}
            defaultScreenId={defaultScreenId}
          />
        </NextIntlClientProvider>
      </QueryClientProvider>,
    )
  }

  it("chọn màn hình có ảnh thì hiện ảnh của màn hình đó", () => {
    const url = "https://res.cloudinary.com/demo/image/upload/login.png"
    renderWithScreens(
      [
        {
          id: "SC-0001",
          name: "Đăng nhập",
          media: [{ kind: "image", public_id: "guide/login", url, note: "" }],
        },
      ],
      "SC-0001",
    )
    expect(screen.getByRole("img")).toHaveAttribute("src", url)
  })

  it("danh sách màn hình trống thì nhắc nhờ QA Lead giao việc", () => {
    renderWithScreens([])
    expect(
      screen.getByText(
        "Bạn chưa được giao màn hình nào để viết test case. Hãy nhờ QA Lead giao việc.",
      ),
    ).toBeInTheDocument()
  })

  describe("Lưu và chạy", () => {
    function fillCase() {
      fireEvent.change(screen.getByLabelText("Tiêu đề"), { target: { value: "Đăng nhập đúng" } })
      fireEvent.change(screen.getByLabelText("Thao tác 1"), { target: { value: "Mở trang" } })
      fireEvent.change(screen.getByLabelText("Kết quả mong đợi"), { target: { value: "Vào được" } })
    }
    const runButton = () => screen.getByRole("button", { name: "Lưu và chạy" })

    beforeEach(() => {
      createMock.mockReset()
      batchMock.mockReset()
      pushMock.mockReset()
      vi.mocked(toast.warning).mockReset()
      localStorage.clear()
      createMock.mockResolvedValue({ id: "TC-000001", version: 1, steps: [{ action: "Mở trang" }] })
    })

    it("case Test tay có nút Lưu và chạy, case Tự động thì không", () => {
      renderForm()
      expect(runButton()).toBeInTheDocument()
      chooseAutomation()
      expect(screen.queryByRole("button", { name: "Lưu và chạy" })).not.toBeInTheDocument()
    })

    it("bấm lần đầu chỉ mở phần kết quả, chưa tạo case", () => {
      renderForm()
      expect(screen.queryByLabelText("Môi trường")).not.toBeInTheDocument()

      fireEvent.click(runButton())

      expect(screen.getByLabelText("Môi trường")).toBeInTheDocument()
      expect(createMock).not.toHaveBeenCalled()
    })

    it("tạo case rồi ghi kết quả bằng batch-results với đúng mã và version", async () => {
      batchMock.mockResolvedValue({ run_id: "RUN-0001", saved: [{ case_id: "TC-000001" }], errors: [] })
      renderForm()
      fillCase()
      fireEvent.click(runButton())
      fireEvent.click(screen.getByLabelText("Kết quả chạy: Pass"))
      fireEvent.change(screen.getByLabelText("Môi trường"), { target: { value: "Chrome 130" } })

      fireEvent.click(runButton())

      await vi.waitFor(() => expect(batchMock).toHaveBeenCalledTimes(1))
      expect(createMock).toHaveBeenCalledTimes(1)
      expect(batchMock).toHaveBeenCalledWith({
        environment: "Chrome 130",
        build_version: "",
        items: [expect.objectContaining({ case_id: "TC-000001", version: 1, status: "PASS" })],
      })
      await vi.waitFor(() => expect(pushMock).toHaveBeenCalledWith("/projects/PRJ-0001/test-cases/TC-000001"))
    })

    it("Fail cần Kết quả sau test mới bấm được và gửi bước lỗi", async () => {
      batchMock.mockResolvedValue({ run_id: "RUN-0001", saved: [{ case_id: "TC-000001" }], errors: [] })
      renderForm()
      fillCase()
      fireEvent.click(runButton())
      fireEvent.click(screen.getByLabelText("Kết quả chạy: Fail"))
      fireEvent.change(screen.getByLabelText("Môi trường"), { target: { value: "Chrome 130" } })
      expect(runButton()).toBeDisabled()

      fireEvent.change(screen.getByLabelText("Kết quả sau test"), { target: { value: "Báo lỗi 500" } })
      fireEvent.change(screen.getByLabelText("Bước lỗi"), { target: { value: "1" } })
      expect(runButton()).toBeEnabled()
      fireEvent.click(runButton())

      await vi.waitFor(() => expect(batchMock).toHaveBeenCalledTimes(1))
      expect(batchMock.mock.calls[0][0].items[0]).toMatchObject({
        status: "FAIL",
        actual_result: "Báo lỗi 500",
        failed_step: 1,
      })
    })

    it("tạo được nhưng chạy lỗi thì báo đã lưu case và chuyển tới trang case", async () => {
      batchMock.mockRejectedValue(new Error("Đang có người ghi kết quả, hãy thử lại"))
      renderForm()
      fillCase()
      fireEvent.click(runButton())
      fireEvent.click(screen.getByLabelText("Kết quả chạy: Pass"))
      fireEvent.change(screen.getByLabelText("Môi trường"), { target: { value: "Chrome 130" } })

      fireEvent.click(runButton())

      await vi.waitFor(() =>
        expect(toast.warning).toHaveBeenCalledWith(
          "Đã lưu case nhưng chưa chạy được: Đang có người ghi kết quả, hãy thử lại",
        ),
      )
      expect(pushMock).toHaveBeenCalledWith("/projects/PRJ-0001/test-cases/TC-000001")
    })

    it("backend báo lỗi riêng case này thì cũng báo đã lưu nhưng chưa chạy được", async () => {
      batchMock.mockResolvedValue({
        run_id: "RUN-0001",
        saved: [],
        errors: [{ case_id: "TC-000001", message: "Bạn không có quyền chạy test case này" }],
      })
      renderForm()
      fillCase()
      fireEvent.click(runButton())
      fireEvent.click(screen.getByLabelText("Kết quả chạy: Pass"))
      fireEvent.change(screen.getByLabelText("Môi trường"), { target: { value: "Chrome 130" } })

      fireEvent.click(runButton())

      await vi.waitFor(() =>
        expect(toast.warning).toHaveBeenCalledWith(
          "Đã lưu case nhưng chưa chạy được: Bạn không có quyền chạy test case này",
        ),
      )
    })
  })
})
