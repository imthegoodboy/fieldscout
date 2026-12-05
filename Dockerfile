# FieldScout web app — runs on Hugging Face Spaces (Docker), Render, Railway, Fly or any container host.
# LinkedIn sending is intentionally not included in the hosted image: LinkedIn blocks logins from cloud
# servers, so DMs are sent from your own computer with `fieldscout outreach` (see README).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    FIELDSCOUT_HOME=/app \
    PORT=7860

RUN useradd -m -u 1000 app
WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY fieldscout ./fieldscout
RUN pip install .

COPY config ./config
RUN mkdir -p /app/data /app/exports && chown -R app:app /app
USER app

EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"7860\")}/healthz')"
CMD ["sh", "-c", "uvicorn fieldscout.web.app:app --host 0.0.0.0 --port ${PORT}"]
