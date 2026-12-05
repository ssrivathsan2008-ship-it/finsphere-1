FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY .streamlit/config.toml ./.streamlit/config.toml
COPY finsphere ./finsphere
COPY scripts ./scripts

RUN mkdir -p /app/finsphere/data \
    && useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

CMD ["sh", "-c", "exec python -m streamlit run finsphere/app.py --server.port=${PORT:-8080} --server.address=0.0.0.0 --server.headless=true"]
