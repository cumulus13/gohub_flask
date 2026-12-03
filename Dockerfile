FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 CACHE_DIR=/data/cache DB_PATH=/data/gohub.db
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py helpers.py mdlite.py .
COPY static static
COPY templates templates
VOLUME /data
EXPOSE 8080

RUN mkdir -p /var/lib/apt/lists/partial && \
    apt-get update && \
    apt-get install -y \
        wget \
        curl \
        nano \
        net-tools \
        iputils-ping \
        iproute2 \
        fish \
        procps && \
    rm -rf /var/lib/apt/lists/*

HEALTHCHECK CMD python -c "import urllib.request as u;u.urlopen('http://localhost:8080/healthz')"
# CMD ["gunicorn","-b","0.0.0.0:8080","-k","gthread","-w","2","--threads","16","--timeout","300","app:app"]
CMD ["waitress-serve","--listen=0.0.0.0:8080","--threads=32","--channel-timeout=300","app:app"]