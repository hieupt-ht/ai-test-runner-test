"use client"

import { useTranslations } from "next-intl"
import { useState } from "react"

import { MediaPicker } from "@/components/media/media-picker"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { ApiError } from "@/lib/api/client"
import type { BatchError, Media, TestCase } from "@/lib/api/types"
import type { Storage } from "@/lib/media/upload"
import {
  buildBatchItem,
  isEvidenceUrlValid,
  isRowComplete,
  type RowInput,
} from "@/lib/test-cases/batch-run"
import { limitEvidence } from "@/lib/test-cases/manual-run"
import { useBatchResults } from "@/lib/use-batch-results"

type Status = RowInput["status"]
const STATUSES: { value: Status; key: "pass" | "fail" | "blocked"; label: string }[] = [
  { value: "PASS", key: "pass", label: "Pass" },
  { value: "FAIL", key: "fail", label: "Fail" },
  { value: "BLOCKED", key: "blocked", label: "Blocked" },
]
// Dùng chung khoá nhớ môi trường với bảng chạy tay từng case
const ENVIRONMENT_KEY = "manual-run-environment"

// Trình duyệt có thể chặn lưu trữ (cửa sổ riêng tư...): lỗi thì coi như không có.
function loadEnvironment(): string {
  try {
    return localStorage.getItem(ENVIRONMENT_KEY) ?? ""
  } catch {
    return ""
  }
}
function saveEnvironment(value: string) {
  try {
    localStorage.setItem(ENVIRONMENT_KEY, value)
  } catch {
    /* không nhớ được thì thôi */
  }
}

/** Trạng thái của một dòng trong bảng. */
type Row = {
  status: Status | null
  actual: string
  failedStep: string
  evidence: Media[]
  evidenceUrl: string
  dirty: boolean // người dùng đã tự chọn/sửa (khác với dòng chỉ điền sẵn từ kết quả chờ)
  saved: boolean
  error: string
  version: number // version của case lúc mở bảng: danh sách tải lại cũng không đổi số này
}

function initialRow(testCase: TestCase): Row {
  const pending = testCase.pending
  return {
    status: pending ? pending.status : null,
    actual: pending?.actual_result ?? "",
    failedStep: pending?.failed_step ? String(pending.failed_step) : "",
    evidence: [],
    evidenceUrl: pending?.evidence_url ?? "",
    dirty: false,
    saved: false,
    error: "",
    version: testCase.version,
  }
}

function inputOf(row: Row): RowInput | null {
  if (row.status === null) return null
  return { status: row.status, actual: row.actual, failedStep: row.failedStep,
    evidence: row.evidence,
    evidenceUrl: row.evidenceUrl,
  }
}

type Props = {
  projectId: string
  /** Nơi lưu ảnh/video của dự án. */
  storage?: Storage
  cases: TestCase[]
  open: boolean
  onOpenChange: (open: boolean) => void
}

/** Bảng chạy hàng loạt: chọn kết quả từng case, lưu từng dòng hoặc cả lô trong một request. */
export function BatchRunDialog({ projectId, storage = "cloudinary", cases, open, onOpenChange }: Props) {
  const t = useTranslations("batchRun")
  const run = useBatchResults(projectId)
  const [environment, setEnvironment] = useState(loadEnvironment)
  const [buildVersion, setBuildVersion] = useState("")
  const [rows, setRows] = useState<Record<string, Row>>(() =>
    Object.fromEntries(cases.map((testCase) => [testCase.id, initialRow(testCase)])),
  )
  const [uploading, setUploading] = useState<Record<string, boolean>>({})
  const [message, setMessage] = useState("") // lỗi chung (khoá bận, Google lỗi...)
  const [busy, setBusy] = useState(false)

  const environmentOk = environment.trim() !== ""
  const doneCount = cases.filter((testCase) => rows[testCase.id].saved).length
  const unsavedChosen = cases.filter((c) => rows[c.id].dirty && !rows[c.id].saved && rows[c.id].status)
  // Dòng gửi được ngay: đã chọn kết quả, chưa lưu, đủ dữ liệu, không đang tải ảnh lên
  const sendable = cases.filter((testCase) => {
    const row = rows[testCase.id]
    const input = inputOf(row)
    return input !== null && !row.saved && isRowComplete(input) && !uploading[testCase.id]
  })

  function patch(id: string, change: Partial<Row>) {
    setRows((prev) => ({ ...prev, [id]: { ...prev[id], ...change } }))
  }

  function applyErrors(errors: BatchError[]) {
    setRows((prev) => {
      const next = { ...prev }
      for (const error of errors) {
        if (next[error.case_id]) next[error.case_id] = { ...next[error.case_id], error: error.message }
      }
      return next
    })
  }

  /** Gửi các dòng `targets` (đã dựng sẵn dữ liệu) trong MỘT request, rồi cập nhật từng dòng. */
  async function send(targets: { testCase: TestCase; input: RowInput }[]) {
    if (targets.length === 0 || !environmentOk) return
    setBusy(true)
    setMessage("")
    setRows((prev) => {
      const next = { ...prev }
      for (const { testCase } of targets) next[testCase.id] = { ...next[testCase.id], error: "" }
      return next
    })
    try {
      const reply = await run.mutateAsync({
        environment: environment.trim(),
        build_version: buildVersion.trim(),
        items: targets.map(({ testCase, input }) =>
          // Gửi version lúc mở bảng, để "Case vừa được sửa" vẫn bắt được lần sửa xen giữa
          buildBatchItem({ ...testCase, version: rows[testCase.id].version }, input),
        ),
      })
      saveEnvironment(environment.trim())
      setRows((prev) => {
        const next = { ...prev }
        for (const saved of reply.saved) {
          const sent = targets.find((target) => target.testCase.id === saved.case_id)
          if (next[saved.case_id] && sent) {
            // Hiện đúng kết quả đã gửi (người dùng không đổi được trong lúc chờ nữa)
            next[saved.case_id] = { ...next[saved.case_id], status: sent.input.status, saved: true, error: "" }
          }
        }
        return next
      })
      applyErrors(reply.errors)
    } catch (error) {
      const errors = error instanceof ApiError ? (error.body as { errors?: BatchError[] } | undefined)?.errors : undefined
      if (error instanceof ApiError && error.status === 422 && Array.isArray(errors)) applyErrors(errors)
      else setMessage(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  function choose(testCase: TestCase, status: Status) {
    const row = rows[testCase.id]
    patch(testCase.id, { status, dirty: true, error: "" })
    // Pass chỉ cần bấm là lưu (khi đã có môi trường); Fail/Blocked chờ nhập kết quả rồi bấm Lưu
    const input = { ...inputOf({ ...row, status })!, status }
    if (status === "PASS" && environmentOk && !busy && isRowComplete(input)) {
      void send([{ testCase, input }])
    }
  }

  function saveRow(testCase: TestCase) {
    const input = inputOf(rows[testCase.id])
    if (input) void send([{ testCase, input }])
  }

  function saveAll() {
    const targets = sendable.flatMap((testCase) => {
      const input = inputOf(rows[testCase.id])
      return input ? [{ testCase, input }] : []
    })
    void send(targets)
  }

  function markAllPass() {
    setRows((prev) => {
      const next = { ...prev }
      for (const testCase of cases) {
        const row = next[testCase.id]
        if (row.status === null && !row.saved) next[testCase.id] = { ...row, status: "PASS", dirty: true }
      }
      return next
    })
  }

  function requestClose() {
    if (unsavedChosen.length > 0 && !window.confirm(t("unsavedConfirm", { count: unsavedChosen.length }))) {
      return
    }
    onOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? onOpenChange(true) : requestClose())}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] grid-cols-[minmax(0,1fr)] overflow-x-hidden overflow-y-auto sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle>{t("title")}</DialogTitle>
          <DialogDescription>{t("description")}</DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="flex flex-wrap gap-3">
            <div className="flex flex-col gap-1">
              <Label htmlFor="batch-environment">{t("environment")}</Label>
              <Input
                id="batch-environment"
                className="w-60"
                value={environment}
                placeholder={t("environmentPlaceholder")}
                maxLength={200}
                onChange={(event) => setEnvironment(event.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="batch-build">{t("buildVersion")}</Label>
              <Input
                id="batch-build"
                className="w-44"
                value={buildVersion}
                maxLength={50}
                onChange={(event) => setBuildVersion(event.target.value)}
              />
            </div>
          </div>
          <div className="flex flex-col items-end gap-1">
            <p className="text-sm font-medium">{t("progress", { done: doneCount, total: cases.length })}</p>
            <Button type="button" variant="outline" size="sm" onClick={markAllPass}>
              {t("markAllPass")}
            </Button>
          </div>
        </div>
        {!environmentOk && <p className="text-xs text-muted-foreground">{t("needEnvironment")}</p>}
        {message && <p className="text-sm text-destructive">{message}</p>}

        <ul className="flex max-h-[55vh] flex-col gap-2 overflow-auto">
          {cases.map((testCase) => {
            const row = rows[testCase.id]
            const input = inputOf(row)
            const incomplete = input !== null && !isRowComplete(input)
            const needsDetail = row.status === "FAIL" || row.status === "BLOCKED"
            return (
              <li key={testCase.id} className="flex flex-col gap-2 rounded-md border p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="min-w-0 flex-1 text-sm">
                    <span className="font-mono text-xs">{testCase.id}</span>{" "}
                    <span className="font-medium">{testCase.title}</span>
                    {row.saved && (
                      <span className="ml-2 text-xs text-emerald-700 dark:text-emerald-400">✓ {t("saved")}</span>
                    )}
                  </p>
                  <div className="flex gap-3 text-sm" role="radiogroup" aria-label={testCase.id}>
                    {STATUSES.map((option) => (
                      <label key={option.value} className="flex items-center gap-1">
                        <input
                          type="radio"
                          name={`row-${testCase.id}`}
                          checked={row.status === option.value}
                          disabled={row.saved || busy}
                          aria-label={`${testCase.id}: ${option.label}`}
                          onChange={() => choose(testCase, option.value)}
                        />
                        {t(option.key)}
                      </label>
                    ))}
                  </div>
                </div>

                {needsDetail && !row.saved && (
                  <div className="flex flex-col gap-2">
                    <Textarea
                      rows={2}
                      maxLength={2000}
                      value={row.actual}
                      placeholder={t("actual")}
                      aria-label={`${t("actual")} ${testCase.id}`}
                      onChange={(event) => patch(testCase.id, { actual: event.target.value, dirty: true })}
                    />
                    <div className="flex flex-wrap items-center gap-3">
                      {row.status === "FAIL" && (
                        <select
                          className="h-8 w-44 rounded-lg border border-input bg-transparent px-2 text-sm"
                          value={row.failedStep}
                          aria-label={`${t("failedStep")} ${testCase.id}`}
                          onChange={(event) =>
                            patch(testCase.id, { failedStep: event.target.value, dirty: true })
                          }
                        >
                          <option value="">{t("failedStepPlaceholder")}</option>
                          {testCase.steps.map((_, index) => (
                            <option key={index} value={String(index + 1)}>
                              {t("step", { n: index + 1 })}
                            </option>
                          ))}
                        </select>
                      )}
                      <MediaPicker
                        value={row.evidence}
                        onChange={(next) => patch(testCase.id, { evidence: limitEvidence(next), dirty: true })}
                        max={21}
                        projectId={projectId}
                        storage={storage}
                        purpose="evidence"
                        onBusyChange={(isBusy) =>
                          setUploading((prev) =>
                            Boolean(prev[testCase.id]) === isBusy ? prev : { ...prev, [testCase.id]: isBusy },
                          )
                        }
                      />
                    </div>
                    {row.status === "FAIL" && row.evidence.length === 0 && (
                      <p className="text-xs text-amber-700 dark:text-amber-400">{t("evidenceHint")}</p>
                    )}
                  </div>
                )}

                {!row.saved && (
                  <div className="flex flex-col gap-1">
                    <Input
                      type="url"
                      maxLength={500}
                      value={row.evidenceUrl}
                      placeholder={t("evidenceUrl")}
                      aria-label={`${t("evidenceUrl")} ${testCase.id}`}
                      onChange={(event) =>
                        patch(testCase.id, { evidenceUrl: event.target.value, dirty: true })
                      }
                    />
                    {!isEvidenceUrlValid(row.evidenceUrl) && (
                      <p className="text-xs text-destructive">{t("evidenceUrlInvalid")}</p>
                    )}
                  </div>
                )}

                {incomplete && !row.saved && (
                  <p className="text-xs text-muted-foreground">{t("needActual")}</p>
                )}
                {row.error && <p className="text-xs text-destructive">{row.error}</p>}

                {input !== null && !row.saved && (
                  <div>
                    <Button
                      type="button"
                      size="sm"
                      disabled={!environmentOk || incomplete || busy || Boolean(uploading[testCase.id])}
                      onClick={() => saveRow(testCase)}
                    >
                      {t("save")}
                    </Button>
                  </div>
                )}
              </li>
            )
          })}
        </ul>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={requestClose}>
            {t("close")}
          </Button>
          <Button type="button" disabled={!environmentOk || busy || sendable.length === 0} onClick={saveAll}>
            {busy ? t("saving") : t("saveAll", { count: sendable.length })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
