FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CREDIT_CHATBOT_ENABLED=FALSE \
    AUDIT_RETENTION_ENABLED=FALSE \
    MEMBERSHIP_SELF_SERVICE_ENABLED=FALSE

WORKDIR /app
COPY requirements-container.txt ./
RUN python -m pip install --no-cache-dir -r requirements-container.txt

COPY app.py ./
COPY src/ ./src/
USER 10001:10001

EXPOSE 8080
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
