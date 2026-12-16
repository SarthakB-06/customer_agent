FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data

ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/app/runtime/orders.db
ENV KB_DIR=/app/data/kb

EXPOSE 8000

CMD ["sh", "-c", "if [ ! -f \"$DB_PATH\" ]; then python -m data.seed_db; fi; uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --workers 1"]