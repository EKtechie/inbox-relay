FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml ./
COPY inbox_agent ./inbox_agent
RUN pip install ".[caldav,google]"
RUN useradd -u 1000 -m app && mkdir -p /app/data && chown -R app:app /app/data
USER app
# Healthy while the inbox poll keeps succeeding (heartbeat touched on each IMAP fetch).
HEALTHCHECK --interval=60s --timeout=5s --start-period=180s --retries=3 \
  CMD python -c "import os,sys,time; sys.exit(0 if time.time()-os.path.getmtime('/app/data/heartbeat')<1800 else 1)"
CMD ["python", "-m", "inbox_agent"]
