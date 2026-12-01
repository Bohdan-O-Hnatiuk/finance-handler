FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sync.py .
# Run as an unprivileged user
RUN useradd --create-home --uid 1000 app && mkdir -p /app/state && chown app:app /app/state
USER app
CMD ["python", "sync.py"]
