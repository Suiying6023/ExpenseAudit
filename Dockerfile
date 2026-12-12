FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    EXPENSE_AUDIT_ALLOW_LIVE_LLM=0

WORKDIR /app

RUN pip install --no-cache-dir \
    pydantic>=2.10 \
    defusedxml>=0.7 \
    rapidocr-onnxruntime>=1.4 \
    fastapi>=0.115 \
    uvicorn>=0.30

COPY data/policy /app/data/policy
COPY src /app/src

VOLUME ["/app/runtime"]

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"

CMD ["uvicorn", "expense_audit.api:app", "--host", "0.0.0.0", "--port", "8080"]
