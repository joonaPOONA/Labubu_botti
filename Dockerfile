FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir requests beautifulsoup4

COPY app.py ./

CMD ["python", "app.py"]
