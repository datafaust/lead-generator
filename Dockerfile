# Pin base/tool digests; update deliberately alongside the dependency lock.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
COPY src/ src/
RUN uv sync --locked --extra web --no-dev --no-editable --no-cache

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ARG REVISION=unknown
LABEL org.opencontainers.image.source="https://github.com/datafaust/lead-generator" \
      org.opencontainers.image.revision="${REVISION}" \
      com.queenstechbros.lead-generator.state-contract="schema7-v1" \
      com.queenstechbros.lead-generator.maintenance="1"
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LEAD_GENERATOR_REVISION="${REVISION}"
WORKDIR /app
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home app \
    && mkdir /app/data && chown app:app /app/data && chmod 700 /app/data
COPY --from=build /app/.venv /app/.venv
USER 10001:10001
EXPOSE 5055
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5055/readyz', timeout=3).close()"]
CMD ["gunicorn", "--bind", "0.0.0.0:5055", "--workers", "1", "--worker-class", "gthread", "--threads", "4", "--timeout", "60", "--graceful-timeout", "30", "--umask", "63", "--access-logfile", "-", "--error-logfile", "-", "nonprofit_leadgen.wsgi:application()"]
