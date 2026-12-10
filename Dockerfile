FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY nightwatch ./nightwatch

ENV PORT=8000
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

CMD ["sh", "-c", "uvicorn nightwatch.app:app --host 0.0.0.0 --port ${PORT} --workers 1 --timeout-keep-alive 30 --no-access-log"]
