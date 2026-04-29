FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV TZ=America/Lima

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY main.py .
COPY insert_expense_supabase.py .
COPY README.md .
COPY .env.example .

RUN mkdir -p /app/storage/receipts /app/logs /app/state

CMD ["python", "main.py"]

