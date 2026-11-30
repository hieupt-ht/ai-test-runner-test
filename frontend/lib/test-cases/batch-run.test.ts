import { describe, expect, it } from "vitest"

import type { TestCase } from "@/lib/api/types"
import {
  buildBatchItem,
  countReadiness,
  isEvidenceUrlValid,
  isMissingResult,
  isReadyToRun,
  isRowComplete,
  isRunnable,
} from "@/lib/test-cases/batch-run"
import { filterTestCases } from "@/lib/test-cases/filter"

function makeCase(overrides: Partial<TestCase>): TestCase {
  return {
    id: "TC-000001",
    screen_id: "SC-0001",
    title: "Một case",
    steps: [{ action: "a", expected: "" }],
    status: "DRAFT",
    version: 3,
    execution_mode: "MANUAL",
    pending: null,
    ...overrides,
  } as TestCase
}

const PENDING = { status: "FAIL", actual_result: "Lỗi", failed_step: 1 } as const

describe("chạy hàng loạt: phân loại case", () => {
  it("chỉ case Manual đang Nháp hoặc Đã kiểm thử mới chạy được", () => {
    expect(isRunnable(makeCase({}))).toBe(true)
    expect(isRunnable(makeCase({ status: "TESTED" }))).toBe(true)
    expect(isRunnable(makeCase({ status: "IN_REVIEW" }))).toBe(false)
    expect(isRunnable(makeCase({ status: "ARCHIVED" }))).toBe(false)
    expect(isRunnable(makeCase({ execution_mode: "AUTOMATION" }))).toBe(false)
  })

  it("sẵn sàng chạy = chạy được và có kết quả chờ; thiếu kết quả = chạy được mà chưa có", () => {
    const ready = makeCase({ pending: PENDING })
    const missing = makeCase({})
    const approved = makeCase({ status: "APPROVED", pending: PENDING })

    expect(isReadyToRun(ready)).toBe(true)
    expect(isMissingResult(ready)).toBe(false)
    expect(isReadyToRun(missing)).toBe(false)
    expect(isMissingResult(missing)).toBe(true)
    expect(isReadyToRun(approved)).toBe(false)
    expect(isMissingResult(approved)).toBe(false)
  })

  it("đếm theo hai nhóm", () => {
    const cases = [
      makeCase({ id: "1", pending: PENDING }),
      makeCase({ id: "2", pending: PENDING }),
      makeCase({ id: "3" }),
      makeCase({ id: "4", status: "IN_REVIEW" }),
    ]

    expect(countReadiness(cases)).toEqual({ ready: 2, missing: 1 })
  })

  it("bộ lọc readiness chỉ giữ đúng nhóm", () => {
    const cases = [
      makeCase({ id: "1", pending: PENDING }),
      makeCase({ id: "2" }),
      makeCase({ id: "3", status: "IN_REVIEW" }),
    ]

    const ready = filterTestCases(cases, { query: "", readiness: "ready" })
    const missing = filterTestCases(cases, { query: "", readiness: "missing" })

    expect(ready.map((c) => c.id)).toEqual(["1"])
    expect(missing.map((c) => c.id)).toEqual(["2"])
  })
})

describe("buildBatchItem", () => {
  const testCase = makeCase({})

  it("Pass gửi trạng thái, version, bỏ bước lỗi", () => {
    const item = buildBatchItem(testCase, { status: "PASS", actual: " ", failedStep: "2", evidence: [] })
    expect(item).toEqual({
      case_id: "TC-000001",
      version: 3,
      status: "PASS",
      actual_result: "",
      failed_step: null,
      evidence: { video: null, screenshots: [] },
      evidence_url: null,
      assignee: "",
    })
  })

  it("Fail gửi kết quả sau test, bước lỗi và tách video khỏi ảnh", () => {
    const video = { kind: "video", url: "https://x/v.mp4", public_id: "p/evidence/v", note: "" } as const
    const image = { kind: "image", url: "https://x/a.png", public_id: "p/evidence/a", note: "" } as const

    const item = buildBatchItem(testCase, {
      status: "FAIL",
      actual: " Hiện lỗi 500 ",
      failedStep: "1",
      evidence: [video, image],
    })

    expect(item.actual_result).toBe("Hiện lỗi 500")
    expect(item.failed_step).toBe(1)
    expect(item.evidence).toEqual({ video, screenshots: [image] })
  })

  it("Fail không chọn bước lỗi thì failed_step null", () => {
    const item = buildBatchItem(testCase, { status: "FAIL", actual: "x", failedStep: "", evidence: [] })
    expect(item.failed_step).toBeNull()
  })
})

describe("link bằng chứng", () => {
  it("chấp nhận trống hoặc link https", () => {
    expect(isEvidenceUrlValid("")).toBe(true)
    expect(isEvidenceUrlValid(undefined)).toBe(true)
    expect(isEvidenceUrlValid(" https://drive.google.com/x ")).toBe(true)
  })

  it("từ chối link không phải https hoặc quá dài", () => {
    expect(isEvidenceUrlValid("http://x.com")).toBe(false)
    expect(isEvidenceUrlValid("drive.google.com/x")).toBe(false)
    expect(isEvidenceUrlValid(`https://x.com/${"a".repeat(500)}`)).toBe(false)
  })

  it("buildBatchItem gửi link đã cắt khoảng trắng, trống thì null", () => {
    const base = { status: "PASS" as const, actual: "", failedStep: "", evidence: [] }
    expect(buildBatchItem(makeCase({}), { ...base, evidenceUrl: " https://a.com/x " }).evidence_url).toBe(
      "https://a.com/x",
    )
    expect(buildBatchItem(makeCase({}), base).evidence_url).toBeNull()
  })

  it("dòng có link sai chưa đủ điều kiện lưu", () => {
    expect(
      isRowComplete({ status: "PASS", actual: "", failedStep: "", evidence: [], evidenceUrl: "ftp://x" }),
    ).toBe(false)
  })
})
