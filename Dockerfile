FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends nodejs && ln -sf "$(command -v node)" /usr/local/bin/node && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py .
COPY assets ./banners
ENV DATA_DIR=/data
CMD ["python", "bot.py"]
