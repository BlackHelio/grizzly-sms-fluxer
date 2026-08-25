FROM python:3.13-slim

# Keep Python quiet and unbuffered for the log output.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Install deps first for better layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .

# Config is provided at runtime by mounting config.json into the container
# (see docker-compose.yml). It is git-ignored, so credentials are never baked
# into the image.
CMD ["python", "bot.py"]
