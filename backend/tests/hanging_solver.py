"""Bộ giải chính "treo" cho case Solver timeout (test_verification_cases.test_solver_timeout).

AI Engine chạy hàm này trong tiến trình con (``SOLVER_ENTRY``); nó không bao giờ xong trước
hạn chót HTTP nên AI Engine luôn đi nhánh hết thời gian: dừng tiến trình con, trả lịch LLF
với status FALLBACK — tất định, không phụ thuộc máy nhanh hay chậm.
"""

from __future__ import annotations

import time


def solve(problem):  # noqa: ANN001, ARG001 - chữ ký SOLVER_ENTRY của ai_engine.service
    time.sleep(120)
    raise TimeoutError("không bao giờ tới đây")
