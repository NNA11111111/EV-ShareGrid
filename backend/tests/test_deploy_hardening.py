import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]


def nginx_conf():
    return (ROOT / "nginx" / "default.conf").read_text(encoding="utf-8")


def test_backend_and_worker_images_run_as_unprivileged_user():
    dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]

    users = re.findall(r"^USER\s+(\S+)", dockerfile, re.M)
    assert users == ["10001:10001"]
    assert dockerfile.index("USER 10001:10001") > dockerfile.rindex("COPY ")
    assert "COPY --chown=app:app data /app/data" in dockerfile
    for name in ("backend", "worker", "catalog-seed"):
        assert compose[name]["build"]["dockerfile"] == "backend/Dockerfile"
        assert "user" not in compose[name]


def test_nginx_hides_version_and_sends_security_headers_everywhere():
    conf = nginx_conf()
    server_level = conf.split("location", 1)[0]

    assert "server_tokens off;" in server_level
    for header in (
        'add_header X-Frame-Options "DENY" always;',
        'add_header X-Content-Type-Options "nosniff" always;',
        'add_header Referrer-Policy "strict-origin-when-cross-origin" always;',
        "add_header Content-Security-Policy ",
    ):
        assert header in server_level
    assert "add_header" not in conf.split("location", 1)[1]


def test_csp_allows_flutter_canvaskit_fonts_and_map_tiles_only():
    match = re.search(r'add_header Content-Security-Policy "([^"]+)" always;', nginx_conf())
    assert match
    policy = dict(
        (part.split()[0], part.split()[1:]) for part in (p.strip() for p in match.group(1).split(";")) if part
    )

    assert policy["default-src"] == ["'self'"]
    assert "'wasm-unsafe-eval'" in policy["script-src"]
    assert "'unsafe-eval'" not in policy["script-src"]
    assert "'unsafe-inline'" not in policy["script-src"]
    assert "https://www.gstatic.com" in policy["script-src"]
    assert "https://tile.openstreetmap.org" in policy["img-src"]
    assert "https://tile.openstreetmap.org" in policy["connect-src"]
    assert policy["frame-ancestors"] == ["'none'"]
    assert policy["object-src"] == ["'none'"]
    assert policy["base-uri"] == ["'self'"]
