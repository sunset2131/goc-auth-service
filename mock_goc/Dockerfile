FROM goc-auth-service:1.0.0
WORKDIR /mock
COPY server.py index.html ./
CMD ["python","-m","uvicorn","server:app","--host","0.0.0.0","--port","8000","--no-access-log","--no-proxy-headers"]
