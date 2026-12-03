FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY demo.py .
CMD ["uvicorn", "demo:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
