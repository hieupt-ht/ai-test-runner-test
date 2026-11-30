"use client"

import { useMutation, useQueryClient } from "@tanstack/react-query"

import { api } from "@/lib/api/client"
import { unwrap } from "@/lib/api/request"
import type { BatchRequest, BatchResponse } from "@/lib/api/types"

/**
 * Gửi kết quả nhiều case trong MỘT request (một Run). Không case nào ghi được thì ném ApiError 422
 * với `body.errors`; 409 là khoá bận (giữ nguyên các dòng chưa lưu để thử lại).
 */
export function useBatchResults(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: BatchRequest): Promise<BatchResponse> =>
      unwrap(
        await api.POST("/api/projects/{project_id}/test-cases/batch-results", {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["projects", projectId] })
      void queryClient.invalidateQueries({ queryKey: ["me", "assignments"] })
      void queryClient.invalidateQueries({ queryKey: ["me", "pet"] })
      void queryClient.invalidateQueries({ queryKey: ["me", "dashboard"] })
    },
  })
}
