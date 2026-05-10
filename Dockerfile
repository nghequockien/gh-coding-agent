# ─── Build stage ──────────────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r requirements.txt

# ─── Production stage ─────────────────────────────────────────────────────────
FROM python:3.11-slim AS production

# GitHub Copilot CLI (bundled with copilot-sdk) needs these system packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy source code
COPY . .

# ── Foundry Hosted Agent MUST listen on port 8088 ────────────────────────────
EXPOSE 8088

# Health check — Foundry uses GET /health to verify the container is ready.
# ResponsesHostServer registers this endpoint automatically.
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD curl -sf http://localhost:8088/health || exit 1

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

# Start the Foundry Hosted Agent server
CMD ["python", "main.py"]
