FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /worker
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY analysis_worker/ analysis_worker/
USER 65534:65534
EXPOSE 8731
ENTRYPOINT ["python", "-m", "analysis_worker", "--host", "0.0.0.0"]
CMD ["--media-root", "/music"]
