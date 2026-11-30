import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { describe, expect, it, vi } from "vitest"

import { api } from "@/lib/api/client"
import type { BatchRequest } from "@/lib/api/types"
import { useBatchResults } from "@/lib/use-batch-results"

vi.mock("@/lib/api/client", () => ({
  api: { POST: vi.fn() },
  ApiError: class extends Error {
    status: number
    body: unknown
    constructor(status: number, message: string, body?: unknown) {
      super(message)
      this.status = status
      this.body = body
    }
  },
  errorMessage: (body: { detail?: string } | undefined, fallback: string) => body?.detail ?? fallback,
}))

const BODY: BatchRequest = {
  environment: "Pixel 7",
  build_version: "1.4.2",
  items: [
    {
      case_id: "TC-000001",
      version: 3,
      status: "PASS",
      actual_result: "",
      failed_step: null,
      evidence: { video: null, screenshots: [] },
      assignee: "",
    },
  ],
}

function setup() {
  const client = new QueryClient()
  const invalidate = vi.spyOn(client, "invalidateQueries")
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return { invalidate, ...renderHook(() => useBatchResults("P1"), { wrapper }) }
}

describe("useBatchResults", () => {
  it("gửi cả lô trong một request rồi làm mới dữ liệu dự án và việc của tôi", async () => {
    vi.mocked(api.POST).mockResolvedValue({
      data: { run_id: "RUN-0001", saved: [], errors: [] },
      response: { ok: true, status: 201 },
    } as never)
    const { result, invalidate } = setup()

    const reply = await act(() => result.current.mutateAsync(BODY))

    expect(api.POST).toHaveBeenCalledTimes(1)
    expect(api.POST).toHaveBeenCalledWith("/api/projects/{project_id}/test-cases/batch-results", {
      params: { path: { project_id: "P1" } },
      body: BODY,
    })
    expect(reply.run_id).toBe("RUN-0001")
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["projects", "P1"] })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["me", "assignments"] })
  })

  it("422 (không case nào ghi được) ném lỗi kèm danh sách lỗi từng case", async () => {
    const errors = [{ case_id: "TC-000001", message: "Case vừa được sửa, hãy tải lại" }]
    vi.mocked(api.POST).mockResolvedValue({
      error: { detail: "Không ghi được kết quả nào", errors },
      response: { ok: false, status: 422 },
    } as never)
    const { result } = setup()

    await expect(act(() => result.current.mutateAsync(BODY))).rejects.toMatchObject({
      status: 422,
      body: { errors },
    })
  })
})
