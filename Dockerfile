FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 CACHE_DIR=/data/cache DB_PATH=/data/gohub.db
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY templates templates
VOLUME /data
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request as u;u.urlopen('http://localhost:8080/healthz')"
CMD ["gunicorn","-b","0.0.0.0:8080","-k","gthread","-w","2","--threads","16","--timeout","300","app:app"]
