FROM python:3.12-slim-bookworm AS dependencies
WORKDIR /build
COPY requirements.txt ./
COPY wheels/ wheels/
RUN if [ -n "$(ls wheels/*.whl 2>/dev/null)" ]; then export PIP_NO_INDEX=1; fi && \
    pip install --no-cache-dir --disable-pip-version-check --find-links=wheels --target=/packages -r requirements.txt

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
COPY --from=dependencies /packages/ /usr/local/lib/python3.12/site-packages/
COPY app/ app/
RUN chmod -R a-w /srv/app /srv/requirements.txt
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=4s --start-period=5s CMD ["python", "-c", "import httpx; httpx.get('http://127.0.0.1:8000/health/ready',trust_env=False,timeout=3).raise_for_status()"]
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--no-access-log","--no-proxy-headers"]
