"""Danh sách cụm điều phối ACTIVE cho dropdown (form trạm của HOST, màn ADMIN)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from backend.auth import AuthUser, require_roles
from backend.db import dict_cursor, transaction
from backend.errors import api_error


router = APIRouter(prefix="/api/v1/clusters", tags=["Clusters"])


@router.get("")
def list_active_clusters(_user: AuthUser = Depends(require_roles("HOST", "ADMIN"))):
    try:
        with transaction() as connection, dict_cursor(connection) as cursor:
            cursor.execute(
                """
                SELECT cluster_id, name, province, centroid_lat, centroid_lng
                FROM grid_cluster
                WHERE status = 'ACTIVE'
                ORDER BY cluster_id
                """
            )
            rows = cursor.fetchall()
    except Exception as exc:
        raise api_error(503, "DATABASE_UNAVAILABLE", "Không tải được danh sách cụm.") from exc
    data = [
        {
            "cluster_id": int(row["cluster_id"]),
            "name": row["name"],
            "province": row["province"],
            "centroid_lat": float(row["centroid_lat"]) if row["centroid_lat"] is not None else None,
            "centroid_lng": float(row["centroid_lng"]) if row["centroid_lng"] is not None else None,
        }
        for row in rows
    ]
    return {"count": len(data), "data": data}
