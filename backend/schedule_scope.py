from __future__ import annotations


PLANNED_STATUSES = ("PENDING", "SCHEDULED", "CONFIRMED")
SESSION_STATUSES = ("CHARGING", "DONE")
RELEASED_STATUSES = ("CANCELLED", "NO_SHOW", "FAILED")
OPEN_STATUSES = PLANNED_STATUSES + ("CHARGING",)


def _in(statuses: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{status}'" for status in statuses) + ")"


def effective_slot(schedule: str = "sc", request: str = "cr") -> str:
    return f"""(
        {request}.status IN {_in(PLANNED_STATUSES)}
        OR ({request}.status IN {_in(SESSION_STATUSES)} AND EXISTS (
            SELECT 1 FROM charging_session scope_cs
            WHERE scope_cs.request_id = {schedule}.request_id
              AND {schedule}.slot_start < COALESCE(scope_cs.end_time, 'infinity'::timestamptz)
              AND {schedule}.slot_start + INTERVAL '15 minutes' > scope_cs.start_time
        ))
    )"""


def schedule_active(status: str) -> bool:
    return status not in RELEASED_STATUSES
