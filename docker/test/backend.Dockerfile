# Image chỉ chứa dependency; mã nguồn được mount từ repo khi chạy test.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt requirements-dev.txt /tmp/req/
RUN python -m pip install --no-cache-dir -r /tmp/req/requirements-dev.txt
