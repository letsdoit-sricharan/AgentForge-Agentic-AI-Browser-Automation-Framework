# AgentForge backend image (M17): the API and the job worker.
#
# Built on Microsoft's Playwright image, which has Chromium and every system
# library it needs. The pip "playwright" package must be the same version as
# the image, or it looks for browsers the image does not have.
#
#   API:     python -m app.cli migrate && uvicorn app.main:app ...  (the default)
#   Worker:  python -m app.cli worker
ARG PLAYWRIGHT_VERSION=1.61.0
FROM mcr.microsoft.com/playwright/python:v${PLAYWRIGHT_VERSION}-noble

ARG PLAYWRIGHT_VERSION
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HEADLESS=true \
    LOG_TO_FILE=false

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install -r requirements.txt "playwright==${PLAYWRIGHT_VERSION}"

COPY . .
# Screenshots (shared with the API through a volume) are written as pwuser.
RUN mkdir -p /app/artifacts/jobs && chown -R pwuser:pwuser /app/artifacts

# The image's unprivileged user; Chromium runs sandboxed as this user.
USER pwuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# --proxy-headers: the client address comes from the web container's
# X-Forwarded-For. Safe only because the API port is not published.
CMD ["sh", "-c", "python -m app.cli migrate && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
