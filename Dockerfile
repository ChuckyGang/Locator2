# Locator2 in one container: the public site on 8080, the admin site on 8081.
# Everything Locator2 keeps (database, boards) is in /data: keep that in a volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LOCATOR2_DATA=/data
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY locator2 locator2
COPY web web
COPY deploy/docker-start.sh /usr/local/bin/locator2-start

RUN useradd --system --uid 1000 --home-dir /data locator2 && mkdir /data && chown locator2:locator2 /data
USER locator2
VOLUME /data
EXPOSE 8080 8081
CMD ["locator2-start"]
