FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir . && groupadd --gid 10001 appreader \
    && useradd --system --uid 10001 --gid appreader appreader \
    && mkdir -p /data /data/spool && chown -R appreader:appreader /data
ENV TMPDIR=/data/spool
USER appreader
EXPOSE 8000
CMD ["uvicorn", "video_reader.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log", "--timeout-graceful-shutdown", "30"]
