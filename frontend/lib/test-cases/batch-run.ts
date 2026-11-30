import type { BatchItem, Media, TestCase } from "@/lib/api/types"
import { limitEvidence, splitEvidence } from "@/lib/test-cases/manual-run"

/** Backend nhận tối đa 50 case trong một request chạy hàng loạt. */
export const MAX_BATCH = 50

/** Case chạy tay đang Nháp hoặc Đã kiểm thử: gửi kết quả được (backend còn xét quyền từng case). */
export function isRunnable(testCase: TestCase): boolean {
  return (
    testCase.execution_mode === "MANUAL" &&
    (testCase.status === "DRAFT" || testCase.status === "TESTED")
  )
}

/** Có kết quả chờ và chạy được: chỉ cần xem lại rồi lưu. */
export function isReadyToRun(testCase: TestCase): boolean {
  return isRunnable(testCase) && Boolean(testCase.pending)
}

/** Chạy được nhưng chưa có kết quả chờ. */
export function isMissingResult(testCase: TestCase): boolean {
  return isRunnable(testCase) && !testCase.pending
}

export function countReadiness(cases: TestCase[]): { ready: number; missing: number } {
  return {
    ready: cases.filter(isReadyToRun).length,
    missing: cases.filter(isMissingResult).length,
  }
}

/** Phần người dùng nhập cho một dòng của bảng chạy hàng loạt. */
export type RowInput = {
  status: "PASS" | "FAIL" | "BLOCKED"
  actual: string
  failedStep: string // "" = chưa chọn
  evidence: Media[]
  evidenceUrl?: string // link ngoài app (vd. Google Drive), "" hoặc bỏ trống = không có
}

/** Link bằng chứng hợp lệ: trống, hoặc bắt đầu bằng https:// và tối đa 500 ký tự. */
export function isEvidenceUrlValid(url: string | undefined): boolean {
  const text = (url ?? "").trim()
  return text === "" || (text.startsWith("https://") && text.length <= 500)
}

/** Đổi dòng đã nhập thành một phần tử của request `batch-results`. */
export function buildBatchItem(testCase: TestCase, input: RowInput): BatchItem {
  const isFail = input.status === "FAIL"
  return {
    case_id: testCase.id,
    version: testCase.version,
    status: input.status,
    actual_result: input.status === "PASS" ? "" : input.actual.trim(),
    failed_step: isFail && input.failedStep !== "" ? Number(input.failedStep) : null,
    evidence: splitEvidence(limitEvidence(input.evidence)),
    evidence_url: (input.evidenceUrl ?? "").trim() || null,
    assignee: "", // dev phụ trách lấy theo màn hình
  }
}

/** Fail/Blocked cần "Kết quả sau test"; Pass thì không. */
export function isRowComplete(input: RowInput): boolean {
  if (!isEvidenceUrlValid(input.evidenceUrl)) return false
  return input.status === "PASS" || input.actual.trim() !== ""
}
