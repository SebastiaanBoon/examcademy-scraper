FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EXAM_DATA_ROOT=/data \
    EXAM_DB_PATH=/data/exam_app.db \
    EXAM_SLUG=az-305 \
    EXAM_LOCAL_DB_DIR=/tmp/exam-local

WORKDIR /app
COPY requirements-app.txt .
RUN pip install --no-cache-dir -r requirements-app.txt

COPY ["Practice Exam/", "/app/"]

EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]
