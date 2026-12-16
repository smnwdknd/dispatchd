FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY server/requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY server/dispatchd ./dispatchd
USER 10001:10001
ENV DISPATCHD_DATA=/data HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=3).status == 200 else 1)"
CMD ["python", "-m", "dispatchd", "serve", "--host", "0.0.0.0", "--port", "8790"]
