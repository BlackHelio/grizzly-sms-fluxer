FROM python:3.13-slim

# Keep Python quiet and unbuffered for the log output.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Install deps first for better layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .

# The bot reads its config from the environment (see .env).
# Credentials are provided at runtime, never baked into the image.
CMD ["python", "bot.py"]
