# Linux amd64 base digest resolved from official Python registry 27.12.2026
FROM python:3.12-slim@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 ca-certificates && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 ml && useradd --system --uid 10001 --gid 10001 --home-dir /tmp ml
WORKDIR /app
COPY requirements-service-linux.lock /app/
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-service-linux.lock && python -m pip check
COPY --chown=10001:10001 ml/ /app/ml/
USER 10001:10001
EXPOSE 8012
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8012/health/ready',timeout=5).read()"
CMD ["uvicorn","ml.serve:app","--factory","--host","0.0.0.0","--port","8012","--workers","1","--no-proxy-headers","--no-access-log","--timeout-keep-alive","5","--timeout-graceful-shutdown","30"]
