FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-inter fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ravenhall ravenhall
RUN useradd -r raven && mkdir -p /data /inbox && chown raven /data
ENV HF_HOME=/data/models/hf
USER raven
CMD ["python", "-m", "ravenhall.worker"]
