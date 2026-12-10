# backend/routes/requests.py
import os
import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
import pandas as pd

try:
    from backend.auth import AuthUser, require_roles
    from backend.db import connect, dict_cursor
    from backend.tariffs import (
        RATE_NORMAL,
        RATE_OFF_PEAK,
        RATE_PEAK,
        get_24h_tariff_schedule,
        get_tou_tier,
    )
    from backend.ai_contract import (
        AIUpstreamError,
        check_booking_feasibility,
        optimization_horizon,
        pick_request_result,
        snapshot_soc_pct,
        trigger_cluster_reoptimize,
    )
except ModuleNotFoundError:  # Support `python backend/main.py` as well as package imports.
    from auth import AuthUser, require_roles
    from db import connect, dict_cursor
    from tariffs import (
        RATE_NORMAL,
        RATE_OFF_PEAK,
        RATE_PEAK,
        get_24h_tariff_schedule,
        get_tou_tier,
    )
    from ai_contract import (
        AIUpstreamError,
        check_booking_feasibility,
        optimization_horizon,
        pick_request_result,
        snapshot_soc_pct,
        trigger_cluster_reoptimize,
    )

router = APIRouter(prefix="/api/v1", tags=["User Requests & Stations"])

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_DIR = os.path.join(BASE_DIR, "data")


class BookingRequestSchema(BaseModel):
    user_id: int
    vehicle_id: int
    station_id: int
    arrival_time: datetime
    departure_time: datetime
    soc_now: float = Field(ge=0, lt=100)
    soc_target: float = Field(gt=0, le=100)
    idempotency_key: str = Field(min_length=1, max_length=100)
    # Tùy chọn "Làm tròn theo giờ" (EV-N06): khối sạc bắt đầu lúc :00, dài bội số 1 giờ.
    hourly_rounding: bool = False

    @model_validator(mode="after")
    def validate_booking(self):
        if self.soc_now >= self.soc_target:
            raise ValueError("soc_now must be less than soc_target")
        if self.arrival_time.tzinfo is None or self.departure_time.tzinfo is None:
            raise ValueError("arrival_time and departure_time must include a timezone")
        if self.departure_time <= self.arrival_time:
            raise ValueError("departure_time must be after arrival_time")
        return self


@router.get("/vehicle-models")
def get_vehicle_models():
    """Lấy danh mục 19 mẫu xe điện thực tế từ khảo sát của Ánh"""
    try:
        conn = connect()
        cur = dict_cursor(conn)
        cur.execute("""
            SELECT model_id, brand, model_name, vehicle_type, connector_type,
                   battery_kwh, max_kw, max_ac_kw, max_dc_kw, standard_charger_kw, source_ref, data_note
            FROM vehicle_model
            ORDER BY model_id ASC;
        """)
        models = cur.fetchall()
        cur.close()
        conn.close()
        return {"status": "success", "count": len(models), "data": models}
    except Exception:
        # Fallback đọc từ file CSV đã làm sạch
        csv_path = os.path.join(DATA_DIR, "vehicle_model_cleaned.csv")
        if os.path.exists(csv_path):
            df = pd.read_csv(csv_path)
            return {"status": "success", "count": len(df), "data": df.to_dict("records")}
        raise HTTPException(status_code=500, detail="Không thể truy vấn danh mục mẫu xe điện")


@router.get("/tariffs")
def get_tariffs():
    """Lấy cấu hình 24 khung giờ biểu giá điện EVN (0h-23h)."""
    schedule = get_24h_tariff_schedule()
    return {
        "status": "success",
        "count": len(schedule),
        "data": schedule,
        "rates": {
            "OFF_PEAK": RATE_OFF_PEAK,
            "NORMAL": RATE_NORMAL,
            "PEAK": RATE_PEAK,
        },
    }


@router.get("/stations")
def get_stations(
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    radius_km: float = 25.0,
    status: Optional[str] = None
):
    """Tìm trạm sạc gần vị trí người dùng bằng hàm không gian PostGIS ST_DWithin hoặc lấy toàn bộ trạm"""
    try:
        conn = connect()
        cur = dict_cursor(conn)

        if lat is not None and lng is not None:
            # Truy vấn không gian PostGIS
            query = """
                SELECT station_id, cluster_id, name, address, province, area_label,
                       supported_vehicle_type, status, verified, lat, lng,
                       station_power_kw, service_fee_vnd, rating, listed_network, listed_port_count,
                       ST_Distance(location, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1000.0 as distance_km
                FROM charging_station
                WHERE location IS NOT NULL
                  AND (%s IS NULL OR status = %s)
                  AND ST_DWithin(location, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s * 1000)
                ORDER BY distance_km ASC;
            """
            cur.execute(query, (lng, lat, status, status, lng, lat, radius_km))
        else:
            # Lấy danh sách trạm tổng thể
            query = """
                SELECT station_id, cluster_id, name, address, province, area_label,
                       supported_vehicle_type, status, verified, lat, lng,
                       station_power_kw, service_fee_vnd, rating, listed_network, listed_port_count
                FROM charging_station
                WHERE (%s IS NULL OR status = %s)
                ORDER BY verified DESC, station_id ASC;
            """
            cur.execute(query, (status, status))

        stations = cur.fetchall()
        cur.close()
        conn.close()
        return {"status": "success", "count": len(stations), "data": stations}
    except Exception:
        # Fallback đọc từ file CSV
        csv_path = os.path.join(DATA_DIR, "charging_station_cleaned.csv")
        if os.path.exists(csv_path):
            df = pd.read_csv(csv_path)
            if status:
                df = df[df["status"] == status]
            return {"status": "success", "count": len(df), "data": df.to_dict("records")}
        raise HTTPException(status_code=500, detail="Lỗi truy vấn trạm sạc")


@router.get("/stations/{station_id}")
def get_station_detail(station_id: int):
    """Lấy chi tiết trạm sạc và danh sách cổng sạc (port)"""
    try:
        conn = connect()
        cur = dict_cursor(conn)
        cur.execute("SELECT * FROM charging_station WHERE station_id = %s;", (station_id,))
        station = cur.fetchone()
        if not station:
            cur.close()
            conn.close()
            raise HTTPException(status_code=404, detail=f"Không tìm thấy trạm sạc ID {station_id}")

        cur.execute("SELECT * FROM port WHERE station_id = %s ORDER BY port_id ASC;", (station_id,))
        ports = cur.fetchall()
        cur.close()
        conn.close()
        station["ports"] = ports
        return {"status": "success", "data": station}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Không thể tải chi tiết trạm sạc")


@router.post("/requests")
def create_booking_request(
    req: BookingRequestSchema,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Persist a pending request, publish its outbox event, then optimize its cluster."""
    if req.user_id != user.user_id:
        raise HTTPException(status_code=403, detail="A user can only create requests for their own account")
    horizon_start, horizon_end = optimization_horizon()
    if (
        req.arrival_time < horizon_start
        or req.arrival_time >= horizon_end
        or req.departure_time > horizon_end
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "Chỉ nhận đặt lịch có toàn bộ khung sạc trong vòng 24 giờ tới; "
                f"horizon tối ưu hiện tại kết thúc lúc {horizon_end.isoformat(timespec='minutes')}."
            ),
        )
    try:
        connection = connect()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Request database is unavailable") from exc
    request_id: int
    cluster_id: int
    outbox_event_id: int
    energy_needed_kwh: Decimal
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT v.vehicle_id, v.user_id, vm.battery_kwh, vm.max_kw
                    FROM vehicle v
                    JOIN vehicle_model vm ON vm.model_id = v.model_id
                    WHERE v.vehicle_id = %s AND v.user_id = %s
                    FOR UPDATE OF v
                    """,
                    (req.vehicle_id, req.user_id),
                )
                vehicle = cursor.fetchone()
                if vehicle is None:
                    raise HTTPException(status_code=404, detail="Vehicle not found for this user")
                battery_kwh = vehicle["battery_kwh"] if isinstance(vehicle, Mapping) else vehicle[2]
                max_kw = vehicle["max_kw"] if isinstance(vehicle, Mapping) else vehicle[3]

                cursor.execute(
                    """
                    SELECT s.station_id, s.cluster_id
                    FROM charging_station s
                    JOIN grid_cluster gc ON gc.cluster_id = s.cluster_id
                    WHERE s.station_id = %s AND s.status = 'ACTIVE' AND gc.status = 'ACTIVE'
                    """,
                    (req.station_id,),
                )
                station = cursor.fetchone()
                if station is None:
                    raise HTTPException(status_code=404, detail="Active charging station not found")
                cluster_id = int(station["cluster_id"] if isinstance(station, Mapping) else station[1])

                cursor.execute(
                    "SELECT request_id FROM charging_request WHERE idempotency_key = %s",
                    (req.idempotency_key,),
                )
                if cursor.fetchone() is not None:
                    raise HTTPException(status_code=409, detail="idempotency_key already exists")

                cursor.execute(
                    """
                    SELECT request_id
                    FROM charging_request
                    WHERE vehicle_id = %s
                      AND status NOT IN ('DONE', 'CANCELLED', 'NO_SHOW', 'FAILED')
                      AND arrival_time < %s
                      AND departure_time > %s
                    LIMIT 1
                    """,
                    (req.vehicle_id, req.departure_time, req.arrival_time),
                )
                if cursor.fetchone() is not None:
                    raise HTTPException(
                        status_code=409,
                        detail="This vehicle already has a charging request overlapping that time window",
                    )

                soc_now = Decimal(str(req.soc_now))
                soc_target = Decimal(str(req.soc_target))
                eta = Decimal("0.90")
                cursor.execute(
                    """
                    INSERT INTO charging_request (
                        user_id, vehicle_id, cluster_id, station_id, idempotency_key,
                        arrival_time, departure_time, soc_now, soc_target,
                        battery_kwh_snapshot, max_kw_snapshot, eta, energy_needed_kwh, status,
                        hourly_rounding
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        ((%s::numeric - %s::numeric) / 100 * %s::numeric) / %s::numeric,
                        'PENDING', %s
                    )
                    RETURNING request_id, cluster_id, energy_needed_kwh
                    """,
                    (
                        req.user_id,
                        req.vehicle_id,
                        cluster_id,
                        req.station_id,
                        req.idempotency_key,
                        req.arrival_time,
                        req.departure_time,
                        soc_now,
                        soc_target,
                        battery_kwh,
                        max_kw,
                        eta,
                        soc_target,
                        soc_now,
                        battery_kwh,
                        eta,
                        req.hourly_rounding,
                    ),
                )
                inserted = cursor.fetchone()
                if isinstance(inserted, Mapping):
                    request_id = int(inserted["request_id"])
                    cluster_id = int(inserted["cluster_id"])
                    energy_needed_kwh = inserted["energy_needed_kwh"]
                else:
                    request_id, cluster_id, energy_needed_kwh = inserted
                    request_id, cluster_id = int(request_id), int(cluster_id)

                dedupe = "booking:" + hashlib.sha256(req.idempotency_key.encode("utf-8")).hexdigest()
                cursor.execute(
                    """
                    INSERT INTO outbox_event (
                        cluster_id, aggregate_type, aggregate_id, event_type, payload_json, dedupe_key
                    ) VALUES (%s, 'CHARGING_REQUEST', %s, 'NEW_BOOKING', %s::jsonb, %s)
                    RETURNING event_id
                    """,
                    (
                        cluster_id,
                        request_id,
                        json.dumps({"request_id": request_id}),
                        dedupe,
                    ),
                )
                event_row = cursor.fetchone()
                outbox_event_id = int(event_row[0] if not isinstance(event_row, Mapping) else event_row["event_id"])
    except HTTPException:
        raise
    except Exception as exc:
        if getattr(exc, "pgcode", None) == "23505":
            raise HTTPException(status_code=409, detail="A request with this idempotency key already exists") from exc
        raise HTTPException(status_code=500, detail="Could not create charging request") from exc
    finally:
        connection.close()

    # Ước lượng nhanh phần xe mới nhận được từ công suất còn dư và 2–3 phương án khác.
    # AI lỗi hoặc quá hạn thì feasibility = None, đơn vẫn được nhận.
    feasibility = check_booking_feasibility(cluster_id, request_id)
    try:
        result = trigger_cluster_reoptimize(
            cluster_id,
            new_request_ids={request_id},
            trigger_event_id=outbox_event_id,
        )
        picked = pick_request_result(result, request_id)
    except AIUpstreamError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=f"{exc.detail}; request {request_id} remains PENDING",
        ) from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"AI Engine omitted the new request result; request {request_id} remains PENDING",
        ) from exc
    return {
        **picked,
        "request_id": request_id,
        "energy_needed_kwh": float(energy_needed_kwh),
        "status": "accepted",
        "feasibility": feasibility,
    }


@router.get("/requests/me")
def get_my_requests(
    limit: int = Query(default=50, ge=1, le=200),
    user: AuthUser = Depends(require_roles("USER")),
):
    try:
        connection = connect()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Request database is unavailable") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT r.request_id, r.station_id, s.name AS station_name, r.vehicle_id,
                       r.arrival_time, r.departure_time, r.status, r.created_at
                FROM charging_request r
                LEFT JOIN charging_station s ON s.station_id = r.station_id
                WHERE r.user_id = %s
                ORDER BY r.created_at DESC, r.request_id DESC
                LIMIT %s
                """,
                (user.user_id, limit),
            )
            rows = cursor.fetchall()
            return {"count": len(rows), "data": rows}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not load charging requests") from exc
    finally:
        connection.close()


@router.get("/requests/{request_id}/schedule")
def get_request_schedule(
    request_id: int,
    user: AuthUser = Depends(require_roles("USER")),
):
    """Return the request's active 15-minute Gantt slots."""
    try:
        connection = connect()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Request database is unavailable") from exc
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT cr.request_id, cr.status, cr.energy_needed_kwh, cr.shortfall_kwh,
                       cr.soc_now, cr.soc_target, cr.battery_kwh_snapshot, cr.eta,
                       cr.committed_kwh, cr.commit_until, cr.hourly_rounding,
                       sc.port_id, sc.slot_start, sc.power_kw, sc.version,
                       solver.solver_status, solver.algorithm, solver.solve_ms,
                       solver.explanation, solver.expected_soc, solver.estimated_cost_vnd
                FROM charging_request cr
                LEFT JOIN schedule sc
                  ON sc.request_id = cr.request_id AND sc.is_active = TRUE
                LEFT JOIN LATERAL (
                    SELECT run.status AS solver_status, run.algorithm, run.solve_ms,
                           rr.explanation, rr.expected_soc, rr.estimated_cost_vnd
                    FROM run_request rr
                    JOIN optimization_run run ON run.run_id = rr.run_id
                    WHERE rr.request_id = cr.request_id
                    ORDER BY run.started_at DESC, run.run_id DESC
                    LIMIT 1
                ) solver ON TRUE
                WHERE cr.request_id = %s AND cr.user_id = %s
                ORDER BY sc.slot_start, sc.schedule_id
                """,
                (request_id, user.user_id),
            )
            rows = cursor.fetchall()
            if not rows:
                raise HTTPException(status_code=404, detail="Charging request not found")
            first = rows[0]
            slots = []
            total_slot_cost = 0.0
            for row in rows:
                if row["slot_start"] is None:
                    continue
                slot_start = row["slot_start"]
                power_kw = float(row["power_kw"])
                energy_kwh = round(power_kw * 0.25, 4)
                tier, unit_price = get_tou_tier(slot_start)
                slot_cost = round(energy_kwh * unit_price, 2)
                total_slot_cost += slot_cost
                slots.append({
                    "slot_start": slot_start.isoformat(),
                    "slot_end": (slot_start + timedelta(minutes=15)).isoformat(),
                    "port_id": int(row["port_id"]),
                    "power_kw": power_kw,
                    "energy_kwh": energy_kwh,
                    "tariff_tier": tier,
                    "unit_price_vnd": unit_price,
                    "slot_cost_vnd": slot_cost,
                    "version": int(row["version"]),
                })

            energy_needed = float(first.get("energy_needed_kwh") or 0.0)
            shortfall = float(first.get("shortfall_kwh") or 0.0)
            if energy_needed > 0:
                fulfillment_pct = max(0.0, min(100.0, (energy_needed - shortfall) / energy_needed * 100.0))
            else:
                fulfillment_pct = 100.0

            expected_soc = None
            if first.get("expected_soc") is not None:
                expected_soc = float(first["expected_soc"])
            elif first.get("soc_target") is not None:
                soc_now = float(first.get("soc_now") or 0.0)
                soc_target = float(first["soc_target"])
                battery_kwh = float(first.get("battery_kwh_snapshot") or 0.0)
                if shortfall <= 0:
                    expected_soc = soc_target
                elif battery_kwh > 0:
                    delivered = max(0.0, energy_needed - shortfall)
                    expected_soc = snapshot_soc_pct(soc_now, delivered, battery_kwh, first.get("eta"))

            estimated_cost_vnd = total_slot_cost
            if estimated_cost_vnd == 0.0 and first.get("estimated_cost_vnd") is not None:
                estimated_cost_vnd = float(first["estimated_cost_vnd"])

            summary = {
                "estimated_cost_vnd": round(estimated_cost_vnd, 2),
                "fulfillment_pct": round(fulfillment_pct, 1),
                "expected_soc": round(expected_soc, 1) if expected_soc is not None else None,
                "energy_needed_kwh": energy_needed,
                "shortfall_kwh": shortfall,
            }

            response = {
                "request_id": int(first["request_id"]),
                "status": first["status"],
                "slot_minutes": 15,
                "energy_needed_kwh": energy_needed,
                "shortfall_kwh": shortfall,
                "estimated_cost_vnd": round(estimated_cost_vnd, 2),
                "fulfillment_pct": round(fulfillment_pct, 1),
                "expected_soc": round(expected_soc, 1) if expected_soc is not None else None,
                "summary": summary,
                "slots": slots,
                "committed_kwh": (float(first["committed_kwh"])
                                  if first.get("committed_kwh") is not None else None),
                "commit_until": (first["commit_until"].isoformat()
                                 if first.get("commit_until") is not None else None),
                "hourly_rounding": bool(first.get("hourly_rounding") or False),
            }
            for field in ("solver_status", "algorithm", "solve_ms", "explanation"):
                if first.get(field) is not None:
                    response[field] = first[field]
            return response
    finally:
        connection.close()
