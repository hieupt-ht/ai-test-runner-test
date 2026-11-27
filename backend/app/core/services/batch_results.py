"""Chạy hàng loạt: dựng kết quả từng bước ở server (người chạy không chấm từng bước)."""

from typing import Literal

from app.core.models.run import StepResult


def build_step_results(
    status: Literal["PASS", "FAIL", "BLOCKED"], step_count: int, failed_step: int | None
) -> list[StepResult]:
    """Pass: mọi bước PASS. Fail có bước lỗi k: 1..k-1 PASS, k FAIL, sau đó SKIPPED.

    Fail không có bước lỗi, và Blocked: mọi bước SKIPPED.
    """
    steps: list[StepResult] = []
    for number in range(1, step_count + 1):
        if status == "PASS":
            step_status: Literal["PASS", "FAIL", "SKIPPED"] = "PASS"
        elif status == "FAIL" and failed_step is not None:
            step_status = (
                "PASS" if number < failed_step else "FAIL" if number == failed_step else "SKIPPED"
            )
        else:
            step_status = "SKIPPED"
        steps.append(StepResult(step_no=number, status=step_status))
    return steps
