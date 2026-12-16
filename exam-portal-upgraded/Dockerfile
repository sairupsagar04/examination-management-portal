FROM python:3.12-slim

WORKDIR /app

# Install dependencies first so this layer is cached across code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# SQLite database lives on a volume so data survives container restarts.
ENV DATABASE_PATH=/data/examination.db
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8000

# Seed demo data on first boot (idempotent), then serve with gunicorn.
# Set SECRET_KEY in the environment for any real deployment.
CMD ["sh", "-c", "flask --app run seed-demo && gunicorn --bind 0.0.0.0:8000 --workers 2 run:app"]
