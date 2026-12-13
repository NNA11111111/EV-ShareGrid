"""Chuẩn hóa dữ liệu theo slot 15 phút cho các bộ lập lịch."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Iterable, Iterator, Literal

from .settings import COMMIT_EPS_KWH, EPS_KW, is_zero, snap
from .schemas import (
    ConnectorType, ControlType, OptimizeRequest, PortStatus, RequestStatus,
    ScheduleItem, Tariff, Algorithm, FallbackReason, SolverStatus, ChargingRequestIn,
)

STEP = timedelta(minutes=15)
VN = timezone(timedelta(hours=7))
TERMINAL = {RequestStatus.DONE, RequestStatus.CANCELLED, RequestStatus.NO_SHOW, RequestStatus.FAILED}


def iso_to_slot(value: str | datetime, t0_time: datetime,
                rounding: Literal["floor", "ceil"] = "floor") -> int:
    """Đổi thời điểm thành chỉ số có dấu so với đầu horizon."""
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    if instant.utcoffset() != VN.utcoffset(None) or t0_time.utcoffset() != VN.utcoffset(None):
        raise ValueError("Thời điểm phải có múi giờ +07:00")
    delta = instant - t0_time
    if rounding == "ceil":
        return -((-delta) // STEP)
    if rounding != "floor":
        raise ValueError("rounding phải là floor hoặc ceil")
    return delta // STEP


def slot_to_iso(slot: int, t0_time: datetime) -> str:
    """Đổi chỉ số slot về chuỗi thời gian của Backend."""
    return (t0_time + slot * STEP).isoformat()


class SlotSet:
    """Tập slot tăng dần có thể có khoảng trống, ví dụ giờ đóng cửa giữa hai ngày.

    Hỗ trợ cùng giao diện với range mà solver dùng: in, len, lặp, start, stop.
    """

    __slots__ = ("values", "_lookup")

    def __init__(self, values: Iterable[int]) -> None:
        self.values = tuple(sorted(set(values)))
        self._lookup = frozenset(self.values)

    @property
    def start(self) -> int:
        return self.values[0] if self.values else 0

    @property
    def stop(self) -> int:
        return self.values[-1] + 1 if self.values else 0

    def __contains__(self, t: object) -> bool:
        return t in self._lookup

    def __iter__(self) -> Iterator[int]:
        return iter(self.values)

    def __len__(self) -> int:
        return len(self.values)

    def __bool__(self) -> bool:
        return bool(self.values)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (SlotSet, range)):
            return self.values == tuple(other)
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.values)

    def __repr__(self) -> str:
        return f"SlotSet({list(self.values)})"


Slots = range | SlotSet


def make_slots(values: Iterable[int]) -> Slots:
    """Trả range khi các slot liền nhau, SlotSet khi có khoảng trống."""
    ordered = sorted(set(values))
    if not ordered:
        return range(0)
    if ordered[-1] - ordered[0] + 1 == len(ordered):
        return range(ordered[0], ordered[-1] + 1)
    return SlotSet(ordered)


@dataclass(slots=True)
class Solution:
    """Nghiệm thưa của solver, chỉ ghi công suất dương tại các slot có sạc."""
    assign: dict[str, str]
    power: dict[tuple[str, str, int], float]
    status: SolverStatus
    algorithm: Algorithm
    shortfall: dict[str, float] = field(default_factory=dict)
    fallback_reason: FallbackReason = FallbackReason.NONE
    # Thời gian từng giai đoạn bên trong bộ giải, mili giây (ví dụ llf_seed, milp_cost).
    stage_ms: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class NormPort:
    """Cổng vật lý và miền công suất điều khiển."""
    port_id: str
    station_id: str
    connector_type: ConnectorType
    control_type: ControlType
    min_power_kw: float
    max_power_kw: float
    status: PortStatus


@dataclass(frozen=True, slots=True)
class NormStation:
    """Trạm với các slot mở cửa trọn vẹn (có thể gồm nhiều khoảng theo ngày)."""
    station_id: str
    station_power_kw: float
    open_slots: Slots
    port_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NormRequest:
    """Yêu cầu sau khi cắt cửa sổ sạc, đơn vị công suất kW."""
    request_id: str
    station_id: str
    connector_type: ConnectorType
    vehicle_max_kw: float
    arrival_time: datetime
    departure_time: datetime
    arrival_slot: int
    departure_slot: int
    active_slots: Slots
    remaining_kwh: float
    priority_weight: float
    status: RequestStatus
    locked_port_id: str | None
    candidate_ports: tuple[str, ...]
    replacement_ports: tuple[str, ...]
    port_lost: bool
    feasible_max_kw: float
    # Cam kết (EV-N06): số kWh còn phải giữ trong kỳ này (cùng gốc với remaining_kwh); 0 = không có.
    commit_kwh: float = 0.0
    # True khi cổng/trạm của xe có sự cố hoặc không còn đủ thời gian vật lý: cam kết thành phạt rất nặng.
    commit_soft: bool = False
    # Tùy chọn làm tròn theo giờ: khối bắt đầu lúc :00, dài bội số 1 giờ, giữ cổng tối đa 1 slot sau khi sạc xong.
    hourly_rounding: bool = False


def hour_slot(p: "NormProblem", t: int) -> bool:
    """Slot t bắt đầu đúng đầu giờ (:00)."""
    return (p.t0_time + t * STEP).minute == 0


COMMIT_STATUSES = {RequestStatus.CONFIRMED, RequestStatus.CHARGING}


@dataclass(frozen=True, slots=True)
class NormProblem:
    """Dữ liệu chung; requests chỉ chứa xe cần giải, tra cứu bằng ID."""
    t0_time: datetime
    snapshot_time: datetime
    T: int
    dt: float
    price: tuple[float, ...]
    grid_limit_kw: float
    time_budget_ms: int
    stations: dict[str, NormStation]
    ports: dict[str, NormPort]
    requests: dict[str, NormRequest]
    # Hai giá trị là allocated_kwh và shortfall_kwh của xe đã loại.
    skipped_results: dict[str, tuple[float, float]]
    # Slot 0 đã bắt đầu tại snapshot, giữ nguyên cho MPC.
    first_mutable_slot: int = 1
    previous_schedule: dict[tuple[str, str, int], float] = field(default_factory=dict)
    source_requests: dict[str, ChargingRequestIn] = field(default_factory=dict)
    prior_on_slot: dict[str, int] = field(default_factory=dict)
    # Trần riêng từng slot cho bài toán con của Master LP; None nghĩa là dùng grid_limit_kw.
    grid_limit_by_slot: tuple[float, ...] | None = None

    def grid_cap(self, t: int) -> float:
        """Trần công suất cụm (hoặc ngân sách trạm do Master LP cấp) tại slot t."""
        return self.grid_limit_kw if self.grid_limit_by_slot is None else self.grid_limit_by_slot[t]


def _minutes(clock: str) -> int:
    """Đổi giờ dân dụng, kể cả 24:00, thành phút từ đầu ngày."""
    hour, minute = map(int, clock.split(":"))
    return hour * 60 + minute


def _prices(tariffs: list[Tariff], t0: datetime, count: int) -> tuple[float, ...]:
    """Tính giá bình quân theo thời lượng và phát hiện thiếu hoặc trùng giá."""
    end = t0 + count * STEP
    periods: list[tuple[datetime, datetime, float]] = []
    for tariff in tariffs:
        start, stop = tariff.start_time, tariff.end_time
        if isinstance(start, datetime) and isinstance(stop, datetime):
            periods.append((start, stop, tariff.price_vnd_kwh))
        elif isinstance(start, str) and isinstance(stop, str):
            a, b = _minutes(start), _minutes(stop)
            if b <= a:
                b += 1440
            day = t0.replace(hour=0, minute=0) - timedelta(days=1)
            while day < end:
                periods.append((day + timedelta(minutes=a), day + timedelta(minutes=b), tariff.price_vnd_kwh))
                day += timedelta(days=1)
    periods.sort()
    values: list[float] = []
    cursor = t0
    cost = 0.0
    for start, stop, rate in periods:
        start, stop = max(t0, start), min(end, stop)
        if stop <= start:
            continue
        if start < cursor:
            raise ValueError(f"Giá chồng lấn tại {start.isoformat()}")
        if start > cursor:
            raise ValueError(f"Thiếu giá tại slot {len(values)} ({cursor.isoformat()})")
        while cursor < stop:
            boundary = t0 + (len(values) + 1) * STEP
            until = min(stop, boundary)
            cost += rate * ((until - cursor) / STEP)
            cursor = until
            if cursor == boundary:
                values.append(cost)
                cost = 0.0
    if cursor < end:
        raise ValueError(f"Thiếu giá tại slot {len(values)} ({cursor.isoformat()})")
    return tuple(values)


def normalize(req: OptimizeRequest) -> NormProblem:
    """Lập chỉ mục theo trạm và chuẩn đầu nối, chia sẻ danh sách cổng giữa các xe."""
    now = req.snapshot_time
    t0 = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    count = req.horizon_slots

    def clipped(value: datetime, rounding: Literal["floor", "ceil"]) -> int:
        """Cắt biên vào horizon, cho phép biên phải bằng T."""
        return max(0, min(count, iso_to_slot(value, t0, rounding)))

    stations: dict[str, NormStation] = {}
    ports: dict[str, NormPort] = {}
    groups: dict[tuple[str, ConnectorType], list[str]] = {}
    # Trạm + đầu nối có cổng MAINTENANCE/OFFLINE: cam kết của xe ở đó hạ thành phạt rất nặng.
    faulty: set[tuple[str, ConnectorType]] = set()
    for station in req.stations:
        sid = station.station_id
        opened = (t for start, stop in station.intervals()
                  for t in range(clipped(start, "ceil"), clipped(stop, "floor")))
        stations[sid] = NormStation(sid, station.station_power_kw, make_slots(opened),
                                    tuple(p.port_id for p in station.ports))
        for p in station.ports:
            ports[p.port_id] = NormPort(p.port_id, sid, p.connector_type, p.control_type,
                                        p.min_power_kw, p.max_power_kw, p.status)
            if p.status == PortStatus.ACTIVE:
                groups.setdefault((sid, p.connector_type), []).append(p.port_id)
            else:
                faulty.add((sid, p.connector_type))
    candidates = {key: tuple(ids) for key, ids in groups.items()}
    maxima = {key: max(ports[i].max_power_kw for i in ids) for key, ids in candidates.items()}
    requests: dict[str, NormRequest] = {}
    skipped: dict[str, tuple[float, float]] = {}
    for r in sorted(req.requests,key=lambda item:item.request_id):
        remaining = snap(max(0.0, r.energy_needed_kwh - r.energy_delivered_kwh))
        if not remaining or r.status in TERMINAL:
            skipped[r.request_id] = (0.0, 0.0)
            continue
        key = (r.station_id, r.connector_type)
        ids = candidates.get(key, ())
        maximum = maxima.get(key, 0.0)
        lost = False
        replacements: tuple[str, ...] = ()
        if r.locked_port_id is not None:
            locked = ports[r.locked_port_id]
            lost = locked.status != PortStatus.ACTIVE
            replacements = ids if lost else ()
            ids = () if lost else (locked.port_id,)
            maximum = 0.0 if lost else locked.max_power_kw
        arrival = clipped(r.arrival_time, "ceil")
        departure = clipped(r.departure_time, "floor")
        opened = stations[r.station_id].open_slots
        window = (range(max(arrival, opened.start), min(departure, opened.stop)) if isinstance(opened, range)
                  else make_slots(t for t in opened if arrival <= t < departure))
        commit = 0.0
        if (r.committed_kwh and r.status in COMMIT_STATUSES and now < r.departure_time
                and (r.commit_until is None or now < r.commit_until)):
            commit = snap(min(remaining, max(0.0, r.committed_kwh - r.energy_delivered_kwh)))
        requests[r.request_id] = NormRequest(
            r.request_id, r.station_id, r.connector_type, r.vehicle_max_kw, r.arrival_time,
            r.departure_time, arrival, departure, window,
            remaining, r.priority_weight, r.status, r.locked_port_id, ids, replacements,
            lost, min(r.vehicle_max_kw, maximum), commit,
            bool(commit) and (lost or not ids or key in faulty), r.hourly_rounding)
    previous: dict[tuple[str, str, int], float] = {}
    continuing: dict[str, str] = {}
    for row in req.previous_schedule:
        t = iso_to_slot(row.slot_start, t0)
        r = requests.get(row.request_id)
        if (t == -1 and r is not None and r.status == RequestStatus.CHARGING
                and r.locked_port_id == row.port_id and not is_zero(row.power_kw, EPS_KW)):
            continuing[r.request_id] = row.port_id
        if 0 <= t < count:
            key = (row.request_id, row.port_id, t)
            if key in previous:
                raise ValueError("Lịch MPC cũ trùng dòng")
            kw = snap(row.power_kw, EPS_KW)
            port = ports.get(row.port_id)
            if port and port.control_type == "ON_OFF_SWITCH" and is_zero(kw - port.max_power_kw, EPS_KW):
                kw = port.max_power_kw
            previous[key] = kw
    if continuing:
        first_mutable = int(now != t0 or any(t == 0 for _, _, t in previous))
    else:
        first_mutable = int(now != t0 or bool(previous) or any(r.status == RequestStatus.CHARGING
                                                             for r in requests.values()))
    # Slot đang dở mà Backend không gửi dòng khóa nằm ngoài phần lịch được lập lại.
    # Nối lượt đang sạc vào slot có thể lập lịch đầu tiên, không tạo dòng cấp điện giả.
    prior_on_slot = {rid: (0 if first_mutable and (rid, pid, 0) not in previous else -1)
                     for rid, pid in continuing.items()}
    # Cam kết vượt mức xe nhận được về mặt vật lý (đến muộn, còn ít slot) không thể giữ cứng.
    frozen: dict[str, float] = {}
    for (rid, _, t), kw in previous.items():
        if t < first_mutable:
            frozen[rid] = frozen.get(rid, 0.0) + kw * 0.25
    for rid, r in list(requests.items()):
        if r.commit_kwh and not r.commit_soft:
            reach = frozen.get(rid, 0.0) + r.feasible_max_kw * 0.25 * sum(
                1 for t in r.active_slots if t >= first_mutable)
            if reach + COMMIT_EPS_KWH < r.commit_kwh:
                requests[rid] = replace(r, commit_soft=True)
    return NormProblem(t0, now, count, 0.25, _prices(req.tariffs, t0, count), req.grid_limit_kw,
                       req.time_budget_ms, stations, ports, requests, skipped,
                       first_mutable_slot=first_mutable, previous_schedule=previous,
                       source_requests={r.request_id: r for r in req.requests}, prior_on_slot=prior_on_slot)


def to_response_slots(problem: NormProblem,
                      allocations: Iterable[tuple[str, str, int, float]]) -> list[ScheduleItem]:
    """Đổi các dòng (request_id, port_id, slot, power_kw) thành lịch JSON."""
    result: list[ScheduleItem] = []
    for request_id, port_id, slot, power_kw in allocations:
        if not 0 <= slot < problem.T:
            raise ValueError(f"Slot {slot} ngoài horizon")
        result.append(ScheduleItem(request_id=request_id, port_id=port_id,
                                   slot_start=slot_to_iso(slot, problem.t0_time), power_kw=power_kw))
    return result
