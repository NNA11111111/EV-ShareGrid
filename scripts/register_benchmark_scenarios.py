import os
import re
import sys
from contextlib import closing
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backend.migrations import sync_id_sequences  # noqa: E402

DATA_DIR = BASE_DIR / "data"
FILE_PATTERN = re.compile(r"^scenario_(\d+)_requests\.csv$")
REGISTRY_USERS = 100000
SCENARIO_SEED = 42


def scenario_name(request_count: int) -> str:
    return f"Kịch bản Thực nghiệm {request_count} requests"


def scenario_sizes(data_dir: Path = DATA_DIR) -> list[int]:
    sizes = []
    for path in Path(data_dir).glob("scenario_*_requests.csv"):
        match = FILE_PATTERN.match(path.name)
        if match:
            sizes.append(int(match.group(1)))
    return sorted(sizes)


def register_benchmark_scenarios(cursor, sizes: list[int]) -> dict[int, int]:
    registered = {}
    for request_count in sizes:
        name = scenario_name(request_count)
        cursor.execute(
            "SELECT scenario_id FROM simulation_scenario WHERE name = %s ORDER BY scenario_id LIMIT 1",
            (name,),
        )
        row = cursor.fetchone()
        if row is None:
            cursor.execute(
                "INSERT INTO simulation_scenario (name, source_type, seed, registry_users, active_requests) "
                "VALUES (%s, 'SIMULATED', %s, %s, %s) RETURNING scenario_id",
                (name, SCENARIO_SEED, REGISTRY_USERS, request_count),
            )
            row = cursor.fetchone()
        else:
            cursor.execute(
                "UPDATE simulation_scenario SET active_requests = %s WHERE scenario_id = %s",
                (request_count, row[0]),
            )
        registered[request_count] = int(row[0])
    sync_id_sequences(cursor, {"simulation_scenario": "scenario_id"})
    return registered


def db_config() -> dict:
    return {
        "dbname": os.environ.get("POSTGRES_DB", "ev_sharegrid"),
        "user": os.environ.get("POSTGRES_USER", "postgres"),
        "password": os.environ.get("POSTGRES_PASSWORD"),
        "host": os.environ.get("POSTGRES_HOST", "localhost"),
        "port": int(os.environ.get("POSTGRES_PORT", 5432)),
    }


def main() -> None:
    import psycopg2

    sizes = scenario_sizes()
    with closing(psycopg2.connect(**db_config())) as conn, conn, conn.cursor() as cursor:
        registered = register_benchmark_scenarios(cursor, sizes)
    print(
        "BENCHMARK_SCENARIOS: "
        + ", ".join(f"{size} request → #{sid}" for size, sid in registered.items())
        if registered
        else "BENCHMARK_SCENARIOS: không có file data/scenario_*_requests.csv"
    )


if __name__ == "__main__":
    main()
