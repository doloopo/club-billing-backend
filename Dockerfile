FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server
COPY billing ./billing

# 静态目录里不应有账本数据（数据一律走 /app/data 卷）；.dockerignore 也排除了
# 这两个文件，这里再删一次做双保险。
RUN rm -f billing/billing.json billing/billing.json.bak

# 固定 uid/gid 1000，让容器写出的文件在宿主机上归你的用户组所有
# （bind mount ./data 时不会出现 systemd-journal 之类的组名）。
RUN groupadd --system --gid 1000 billing \
    && useradd --system --uid 1000 --gid 1000 billing \
    && mkdir -p /app/data \
    && chown -R billing:billing /app
USER billing

ENV BILLING_DATA_DIR=/app/data \
    BILLING_STATIC_DIR=/app/billing

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

# 端口映射默认只绑宿主机 127.0.0.1（见 docker-compose.yml），
# 因此 forwarded-allow-ips=* 不会暴露到公网。
CMD ["uvicorn", "server.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
