from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_compose_backend_has_required_ai_auth_and_seed_dependencies():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    backend = compose["services"]["backend"]

    assert backend["environment"]["AI_URL"] == "${AI_URL:-http://ai-engine:8001}"
    assert backend["environment"]["JWT_SECRET"] == "${JWT_SECRET:?Set JWT_SECRET in .env}"
    assert backend["environment"]["AUTH_PASSWORD_HASHES_JSON"] == (
        "${AUTH_PASSWORD_HASHES_JSON:?Set AUTH_PASSWORD_HASHES_JSON in .env}"
    )
    assert backend["depends_on"]["catalog-seed"]["condition"] == "service_completed_successfully"
    assert backend["depends_on"]["ai-engine"]["condition"] == "service_healthy"


def test_catalog_seed_applies_migrations_before_seeding_existing_volume():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    command = " ".join(compose["services"]["catalog-seed"]["command"])

    assert command.index("python -m backend.migrations") < command.index("scripts/import_catalog.py")
    assert command.index("scripts/import_catalog.py") < command.index("scripts/generate_checkin_history.py")
    assert "--if-missing" in command
    dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY database/migrations /app/database/migrations" in dockerfile


def test_env_example_documents_compose_auth_values_without_secrets():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "AI_URL=http://ai-engine:8001" in example
    assert "JWT_SECRET=" in example
    assert "AUTH_PASSWORD_HASHES_JSON=" in example
    assert "secrets.token_urlsafe(48)" in example
    assert "hash_password" in example


def test_compose_backend_defaults_to_production_so_dev_bypass_is_refused():
    backend = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["backend"]
    example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert backend["environment"]["ENV"] == "${ENV:-production}"
    assert "ENV=production" in example


def test_backend_sees_real_client_ip_behind_nginx():
    dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    nginx = (ROOT / "nginx" / "default.conf").read_text(encoding="utf-8")
    backend = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["backend"]

    assert "--proxy-headers" in dockerfile and "--forwarded-allow-ips" in dockerfile
    assert "FORWARDED_ALLOW_IPS" in backend["environment"]
    # nginx is the edge: overwrite (not append) so clients cannot spoof the address used for rate limits.
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in nginx
    assert "$proxy_add_x_forwarded_for" not in nginx


def test_nginx_streams_notification_sse_without_buffering():
    import re

    nginx = (ROOT / "nginx" / "default.conf").read_text(encoding="utf-8")
    match = re.search(r"location = /api/v1/notifications/stream \{(.*?)\n    \}", nginx, re.S)

    assert match, "nginx cần location riêng cho SSE"
    block = match.group(1)
    assert "proxy_pass http://backend:8000;" in block
    assert "proxy_buffering off;" in block
    assert "proxy_http_version 1.1;" in block
    assert "proxy_read_timeout 1h;" in block
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in block


def test_compose_runs_a_separate_optimization_worker_on_the_backend_image():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    backend = compose["services"]["backend"]
    worker = compose["services"]["worker"]

    assert worker["build"] == backend["build"]
    assert worker["command"] == ["python", "-m", "backend.worker"]
    assert worker["environment"]["AI_URL"] == backend["environment"]["AI_URL"]
    assert "ports" not in worker
    assert worker["depends_on"]["catalog-seed"]["condition"] == "service_completed_successfully"
    assert worker["depends_on"]["ai-engine"]["condition"] == "service_healthy"


def test_ci_runs_the_whole_python_suite_with_postgis_and_a_real_ai_engine():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "pr-check.yml").read_text(encoding="utf-8"))
    steps = [step.get("run", "") for step in workflow["jobs"]["python"]["steps"]]
    assert "sh scripts/test.sh" in steps  # không tham số: backend + AI

    harness = yaml.safe_load((ROOT / "docker-compose.test.yml").read_text(encoding="utf-8"))["services"]
    backend_tests = harness["backend-tests"]
    assert harness["test-db"]["image"].startswith("postgis/postgis:")
    assert backend_tests["depends_on"]["test-db"]["condition"] == "service_healthy"
    # 9 case kiểm chứng (test_verification_cases.py) gọi AI Engine thật qua HTTP.
    assert backend_tests["depends_on"]["ai-engine"]["condition"] == "service_healthy"
    assert backend_tests["environment"]["TEST_AI_URL"] == "http://ai-engine:8001"
    assert "ai_engine.main:app" in harness["ai-engine"]["entrypoint"]
    assert "ports" not in harness["ai-engine"]


def test_backend_trusts_forwarded_for_only_from_the_nginx_address():
    import ipaddress

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    backend = compose["services"]["backend"]
    web = compose["services"]["web"]
    trusted = backend["environment"]["FORWARDED_ALLOW_IPS"]
    web_ip = web["networks"]["edge"]["ipv4_address"]
    subnet = compose["networks"]["edge"]["ipam"]["config"][0]["subnet"]

    assert trusted == web_ip == "${WEB_PROXY_IP:-10.231.0.10}"
    assert list(web["networks"]) == ["edge"]
    assert "edge" in backend["networks"]
    assert subnet == "${EDGE_SUBNET:-10.231.0.0/28}"
    assert ipaddress.ip_address("10.231.0.10") in ipaddress.ip_network("10.231.0.0/28")
    assert "/" not in trusted and "," not in trusted
