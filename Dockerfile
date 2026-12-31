FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-chi-tra tesseract-ocr-jpn && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.lock.txt /app/backend/requirements.lock.txt
RUN python -m pip install -r /app/backend/requirements.lock.txt
COPY backend /app/backend
COPY frontend /app/frontend
ENV PYTHONPATH=/app/backend SENTA_FRONTEND_DIR=/app/frontend
# /data 是 SQLite 库与证据原件的数据卷挂载点；必须属主为非 root 的 senta 用户，
# 否则 SENTA_LOCAL=1 本地模式写库会失败（2026-11-07 部署修复）。
RUN useradd --uid 10001 --create-home senta \
    && mkdir -p /tmp/senta-workspace /data/objects \
    && chown -R senta:senta /tmp/senta-workspace /data
USER senta
EXPOSE 3000
# 健康检查只探本地客户入口，不依赖外部模型/数据库供应商。
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=20s \
    CMD python -c "import urllib.request,sys,os; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','3000')+'/api/client/health', timeout=3).status==200 else 1)" || exit 1
CMD ["sh", "-c", "exec python -m uvicorn senta.api.hosted:create_hosted_app --factory --host 0.0.0.0 --port ${PORT:-3000} --no-access-log"]
