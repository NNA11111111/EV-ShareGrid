"""Đọc cấu hình service khi khởi động."""
import os


EPS_KWH = EPS_KW = 1e-6
# Chênh đủ xa dung sai cho biến bật của các cổng khai báo sàn bằng 0.
ZERO_MINIMUM_ON_KW = 0.001
# Dung sai khi kiểm số kWh đã cam kết (1 Wh): polish() có thể bớt ~2,5e-4 kWh mỗi slot
# để sửa dung sai trần của SCIP, không được coi là phá cam kết.
COMMIT_EPS_KWH = 1e-3
# "Làm tròn theo giờ": khối dài bội số 4 slot (1 giờ), sạc xong xe giữ cổng tối đa
# HOURLY_HOLD_SLOTS slot (1 slot = 15 phút, trong giới hạn 15–20 phút người dùng chốt).
HOURLY_BLOCK_SLOTS = 4
HOURLY_HOLD_SLOTS = 1


def is_zero(value: float, eps: float = EPS_KWH) -> bool:
    return abs(value) <= eps


def is_leq(a: float, b: float, eps: float = EPS_KWH) -> bool:
    return a <= b + eps


def snap(value: float, eps: float = EPS_KWH) -> float:
    return 0.0 if is_zero(value, eps) else value


def minimum_active_power(minimum: float, maximum: float) -> float:
    return min(maximum, ZERO_MINIMUM_ON_KW) if is_zero(minimum, EPS_KW) else minimum


def positive(name: str, default: int) -> int:
    """Đọc số nguyên dương từ biến môi trường."""
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} phải lớn hơn 0")
    return value


WORKERS = positive("WORKERS", 1)
# Số tiến trình giải nạp sẵn OR-Tools trong mỗi worker uvicorn (pool của /ai/optimize).
SOLVER_PROCESSES = positive("SOLVER_PROCESSES", 2)
DEFAULT_TIME_BUDGET_MS = positive("DEFAULT_TIME_BUDGET_MS", 10000)
LARGE_SCENARIO_TIME_BUDGET_MS = positive("LARGE_SCENARIO_TIME_BUDGET_MS", 2000)
SMALL_SCENARIO_REQUEST_LIMIT = 300
DECOMPOSE_THRESHOLD = positive("DECOMPOSE_THRESHOLD", 250)
# Master LP: số luồng giải các trạm song song (SCIP nhả GIL khi giải) và số request tối đa
# của một trạm để giải bằng MILP cổng cố định; trạm lớn hơn dùng LLF trong ngân sách được cấp.
MASTER_LP_THREADS = positive("MASTER_LP_THREADS", min(4, os.cpu_count() or 1))
STATION_MILP_LIMIT = positive("STATION_MILP_LIMIT", 80)
# Ngân sách LLF của POST /ai/feasibility (Backend gọi đồng bộ khi đặt lịch, timeout ngắn).
FEASIBILITY_TIME_BUDGET_MS = positive("FEASIBILITY_TIME_BUDGET_MS", 1500)
# Gộp thời gian theo MPC trong MILP: giữ slot 15 phút trong MPC_FINE_HOURS giờ đầu,
# phần sau gộp thành khối MPC_BLOCK_MINUTES phút (15 = không gộp). Lịch trả về vẫn theo slot 15 phút.
# Mặc định 30 phút / 2 giờ chốt theo quét EV-N07 (11/12/2026, TOU, R = 1,0 seed 42, 3 hồ sơ + 2 bãi):
# Master LP thiếu 4.748 kWh so với 6.568 kWh khi không gộp, solve_ms tổng 38,7 so với 48,9 s.
MPC_BLOCK_MINUTES = int(os.getenv("MPC_BLOCK_MINUTES", "30"))
if MPC_BLOCK_MINUTES not in (15, 30, 60):
    raise ValueError("MPC_BLOCK_MINUTES phải là 15, 30 hoặc 60")
MPC_FINE_HOURS = float(os.getenv("MPC_FINE_HOURS", "2"))
if MPC_FINE_HOURS < 0 or MPC_FINE_HOURS * 4 != int(MPC_FINE_HOURS * 4):
    raise ValueError("MPC_FINE_HOURS phải không âm và là bội số của 0,25 giờ")
LOG_LEVEL = os.getenv("LOG_LEVEL", "info").lower()
if LOG_LEVEL not in {"critical", "error", "warning", "info", "debug", "trace"}:
    raise ValueError("LOG_LEVEL không hợp lệ")
