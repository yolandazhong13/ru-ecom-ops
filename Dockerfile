# Multi-stage build for production deployment
FROM python:3.11-slim as builder

WORKDIR /app

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements
COPY requirements.txt .

# Build wheel packages
RUN pip install --user --no-cache-dir --compile -r requirements.txt

# Production stage
FROM python:3.11-slim

WORKDIR /app

# Install runtime dependencies only
RUN apt-get update && apt-get install -y --no-install-recommends \
    sqlite3 \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN useradd -m -u 1000 appuser

# Copy Python packages from builder
COPY --from=builder /root/.local /home/appuser/.local

# Set environment variables
ENV PATH=/home/appuser/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=5000 \
    LOG_LEVEL=INFO \
    OPS_CONSOLE_ALLOW_REMOTE=1

# Copy application
COPY --chown=appuser:appuser scripts/ /app/scripts/
COPY --chown=appuser:appuser config/ /app/config/
COPY --chown=appuser:appuser ops_console/ /app/ops_console/

# Create runtime data directories
RUN mkdir -p /app/outputs /app/data /app/logs && chown -R appuser:appuser /app/outputs /app/data /app/logs

# Health check — ops_console_server exposes /health via its static fallback;
# use a lightweight Python check instead
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:${PORT}/ || exit 1

# Switch to non-root user
USER appuser

# Expose port
EXPOSE ${PORT}

# Run application
CMD ["python", "-u", "scripts/ops_console_server.py", "--host", "0.0.0.0", "--port", "5000"]
