"""Pipeline dự báo nhu cầu: lịch sử check-in thực tế -> AI Engine -> lưu forecast_model/demand_forecast.

Một "lượt" là một request có check-in thực tế (charging_session đầu tiên của request),
tính theo giờ bắt đầu phiên sạc đầu tiên, mỗi request đếm một lần. Giờ không có lượt
nào được điền 0 thay vì bỏ trống. Phiên mô phỏng (is_simulated) chỉ được dùng khi bật
include_simulated, và kết quả khi đó mang nhãn SIMULATED.

Chạy định kỳ (ví dụ cron): huấn luyện mỗi ngày, dự báo mỗi giờ.
    python -m backend.forecast_pipeline --all --train
    python -m backend.forecast_pipeline --all
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from ai_engine.schemas import ForecastModel, ForecastRequest, ForecastResponse, ForecastTrainResponse
from backend.ai_contract import AI_TIMEOUT_SECONDS, AIUpstreamError
from backend.db import connect, dict_cursor

VN = timezone(timedelta(hours=7))
HISTORY_HOURS = 672  # 28 ngày gần nhất
TRAIN_TIMEOUT_SECONDS = 120.0


class NoHistoryError(LookupError):
    """Cụm chưa có lượt check-in nào trong cửa sổ lịch sử."""


def data_label(include_simulated: bool) -> str:
    return "SIMULATED" if include_simulated else "REAL"


def checkin_history(cursor: Any, cluster_id: int, now: datetime, *,
                    include_simulated: bool = False, hours: int = HISTORY_HOURS) -> list[dict[str, Any]]:
    """Số lượt check-in theo giờ, đã điền 0, đến hết giờ trọn vẹn gần nhất trước now."""
    end = now.astimezone(VN).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(hours=hours)
    cursor.execute(
        """
        SELECT r.request_id, MIN(s.start_time) AS checkin_at
        FROM charging_session s
        JOIN charging_request r ON r.request_id = s.request_id
        WHERE r.cluster_id = %s
          AND (%s OR s.is_simulated IS FALSE)
        GROUP BY r.request_id
        HAVING MIN(s.start_time) >= %s AND MIN(s.start_time) < %s
        """,
        (cluster_id, include_simulated, start, end),
    )
    counts: Counter[datetime] = Counter()
    for row in cursor.fetchall():
        counts[row["checkin_at"].astimezone(VN).replace(minute=0, second=0, microsecond=0)] += 1
    if not counts:
        return []
    hour = min(counts)
    history = []
    while hour < end:
        history.append({"hour_start": hour, "arrivals": counts.get(hour, 0)})
        hour += timedelta(hours=1)
    return history


def _ai_url() -> str:
    url = os.getenv("AI_URL", "").strip().rstrip("/")
    if not url:
        raise AIUpstreamError(503, "AI_URL is not configured")
    return url


def _post_ai(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    try:
        response = httpx.post(f"{_ai_url()}{path}", json=payload, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise AIUpstreamError(503, f"AI Engine {path} timed out") from exc
    except httpx.RequestError as exc:
        raise AIUpstreamError(503, "AI Engine is unavailable") from exc
    if response.status_code >= 500 or response.status_code == 429:
        raise AIUpstreamError(503, f"AI Engine returned HTTP {response.status_code}")
    if response.status_code >= 400:
        raise AIUpstreamError(502, f"AI Engine {path} returned HTTP {response.status_code}")
    return response.json()


def _history_json(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"hour_start": row["hour_start"].isoformat(), "arrivals": int(row["arrivals"])} for row in history]


def store_forecast(cursor: Any, cluster_id: int, result: ForecastResponse, *, label: str,
                   history_hours: int, trained_until: datetime | None) -> int:
    """Lưu một lượt dự báo: một dòng forecast_model mô tả model thực tế + các dòng demand_forecast."""
    metrics = {
        "cluster_id": int(cluster_id),
        "data_label": label,
        "source": "CHECKIN",
        "history_hours": history_hours,
        "warnings": list(result.warnings),
        **(result.metrics or {}),
    }
    cursor.execute(
        """
        INSERT INTO forecast_model (name, version, algorithm, status, trained_until, metrics_json)
        VALUES (%s, %s, %s, 'ACTIVE', %s, %s::jsonb)
        RETURNING model_id
        """,
        (f"cluster-{cluster_id}-{result.model.value}", "predict", result.model.value, trained_until,
         json.dumps(metrics)),
    )
    model_id = int(cursor.fetchone()["model_id"])
    for item in result.predictions:
        cursor.execute(
            "INSERT INTO demand_forecast (cluster_id, model_id, hour_start, pred_arrivals) VALUES (%s, %s, %s, %s)",
            (cluster_id, model_id, item.hour_start, item.predicted_arrivals),
        )
    return model_id


def store_training(cursor: Any, cluster_id: int, result: ForecastTrainResponse, *, label: str) -> list[int]:
    """Lưu từng model vừa huấn luyện (ACTIVE) và chuyển bản cũ cùng cụm, cùng thuật toán sang INACTIVE."""
    ids = []
    for item in result.results:
        cursor.execute(
            """
            UPDATE forecast_model SET status = 'INACTIVE'
            WHERE status = 'ACTIVE' AND version = 'train' AND algorithm = %s
              AND metrics_json->>'cluster_id' = %s
            """,
            (item.model.value, str(cluster_id)),
        )
        metrics = {"cluster_id": int(cluster_id), "data_label": label, "source": "CHECKIN",
                   "history_hours": result.trained_hours, "requested_model": item.requested_model.value,
                   "best": item.model == result.best_model, "warnings": list(item.warnings), **item.metrics}
        cursor.execute(
            """
            INSERT INTO forecast_model (name, version, algorithm, artifact_path, status, trained_until, metrics_json)
            VALUES (%s, 'train', %s, %s, 'ACTIVE', %s, %s::jsonb)
            RETURNING model_id
            """,
            (f"cluster-{cluster_id}-{item.model.value}", item.model.value, item.artifact,
             result.trained_until, json.dumps(metrics)),
        )
        ids.append(int(cursor.fetchone()["model_id"]))
    return ids


def run_forecast(cluster_id: int, *, horizon_hours: int = 24, model: ForecastModel = ForecastModel.BEST,
                 include_simulated: bool = False, now: datetime | None = None,
                 history_hours: int = HISTORY_HOURS) -> dict[str, Any]:
    """Đọc lịch sử, gọi /ai/forecast, lưu kết quả; trả JSON tương thích ForecastResponse kèm model_id."""
    label = data_label(include_simulated)
    connection = connect()
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                history = checkin_history(cursor, cluster_id, now or datetime.now(VN),
                                          include_simulated=include_simulated, hours=history_hours)
                if not history:
                    raise NoHistoryError("Cụm chưa có lịch sử check-in để dự báo.")
                request = ForecastRequest(cluster_id=str(cluster_id), history=_history_json(history),
                                          horizon_hours=horizon_hours, model=model)
                try:
                    result = ForecastResponse.model_validate(
                        _post_ai("/ai/forecast", request.model_dump(mode="json"), AI_TIMEOUT_SECONDS))
                except ValueError as exc:
                    raise AIUpstreamError(502, "AI Engine returned an invalid forecast response") from exc
                model_id = store_forecast(cursor, cluster_id, result, label=label, history_hours=len(history),
                                          trained_until=history[-1]["hour_start"])
    finally:
        connection.close()
    body = result.model_dump(mode="json", by_alias=True)
    return {**body, "model_id": model_id, "data_label": label, "history_hours": len(history)}


def run_training(cluster_id: int, *, models: list[ForecastModel] | None = None,
                 include_simulated: bool = False, now: datetime | None = None,
                 history_hours: int = HISTORY_HOURS) -> dict[str, Any]:
    """Đọc lịch sử, gọi /ai/forecast/train, lưu metrics MAE/RMSE của từng model."""
    label = data_label(include_simulated)
    connection = connect()
    try:
        with connection:
            with dict_cursor(connection) as cursor:
                history = checkin_history(cursor, cluster_id, now or datetime.now(VN),
                                          include_simulated=include_simulated, hours=history_hours)
                if len(history) < 2:
                    raise NoHistoryError("Cần ít nhất 2 giờ lịch sử check-in để huấn luyện.")
                payload = {"cluster_id": str(cluster_id), "history": _history_json(history),
                           "models": [m.value for m in (models or [ForecastModel.RANDOM_FOREST, ForecastModel.XGBOOST])]}
                try:
                    result = ForecastTrainResponse.model_validate(
                        _post_ai("/ai/forecast/train", payload, TRAIN_TIMEOUT_SECONDS))
                except ValueError as exc:
                    raise AIUpstreamError(502, "AI Engine returned an invalid training response") from exc
                ids = store_training(cursor, cluster_id, result, label=label)
    finally:
        connection.close()
    return {**result.model_dump(mode="json"), "model_ids": ids, "data_label": label}


def _active_clusters() -> list[int]:
    connection = connect()
    try:
        with dict_cursor(connection) as cursor:
            cursor.execute("SELECT cluster_id FROM grid_cluster WHERE status = 'ACTIVE' ORDER BY cluster_id")
            return [int(row["cluster_id"]) for row in cursor.fetchall()]
    finally:
        connection.close()


def _aware_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=VN)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Huấn luyện / dự báo nhu cầu sạc theo cụm.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--cluster", type=int, help="Mã cụm")
    target.add_argument("--all", action="store_true", help="Mọi cụm ACTIVE")
    parser.add_argument("--train", action="store_true", help="Huấn luyện lại thay vì dự báo")
    parser.add_argument("--horizon", type=int, default=24)
    parser.add_argument("--include-simulated", action="store_true", help="Dùng cả phiên mô phỏng (nhãn SIMULATED)")
    parser.add_argument("--history-days", type=int, default=HISTORY_HOURS // 24,
                        help="Số ngày lịch sử check-in đọc từ DB (mặc định 28)")
    parser.add_argument("--now", type=_aware_datetime, default=None,
                        help="Mốc kết thúc lịch sử (ISO 8601, mặc định bây giờ) để huấn luyện tái lập được")
    args = parser.parse_args(argv)
    if args.history_days < 1:
        parser.error("--history-days phải ≥ 1")
    options = {"include_simulated": args.include_simulated, "now": args.now,
               "history_hours": args.history_days * 24}
    failures = 0
    for cluster in ([args.cluster] if args.cluster else _active_clusters()):
        try:
            if args.train:
                out = run_training(cluster, **options)
                metrics = "; ".join(
                    f"{item['model']} MAE {item['metrics'].get('mae', float('nan')):.3f} "
                    f"RMSE {item['metrics'].get('rmse', float('nan')):.3f}"
                    for item in out["results"]
                )
                print(f"cụm {cluster}: huấn luyện {out['trained_hours']} giờ ({out['data_label']}), "
                      f"tốt nhất {out['best_model']}; {metrics}")
            else:
                out = run_forecast(cluster, horizon_hours=args.horizon, **options)
                print(f"cụm {cluster}: dự báo {out['horizon_hours']} giờ bằng {out['model']} ({out['data_label']})")
        except (NoHistoryError, AIUpstreamError) as exc:
            failures += 1
            print(f"cụm {cluster}: bỏ qua - {exc}")
    return 1 if failures and args.cluster else 0


if __name__ == "__main__":
    raise SystemExit(main())
