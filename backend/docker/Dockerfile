# Senta D Agent (SDA) 1.0.16 — 比赛/离线轻量镜像
# 模型只做理解与表达；状态/证据/约束/评分/权限/审计全部由程序完成。
#
# 能力边界（与 Dockerfile.full 对应，二选一，不混装）：
#   本镜像  = 核心 API + 规则决策 + Mock/离线模型 + 文档解析（pdf/docx，ARG 可控）
#   Dockerfile.full = 上述全部 + OCR（tesseract eng/chi_sim）+ 语音转写（faster-whisper/PyAV）
# 安装失败必须中断构建——禁止 || true 吞掉核心依赖错误（1.0.16 审计修复，F-50）。
#
# 构建源可覆盖（1.0.16）：官方 PyPI 在部分网络下仅 ~10 kB/s，构建可能超时；
#   docker build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
#                 --build-arg APT_MIRROR=https://mirrors.aliyun.com/debian -f docker/Dockerfile .
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    SDA_PROFILE=production \
    SDA_DATA_DIR=/data \
    SDA_ISOLATION_WORKSPACE_ROOT=/data/workspace \
    SDA_ISOLATION_NETWORK_ACCESS=false

WORKDIR /app

# 文档解析 extras：默认装入；传 SDA_EXTRAS="" 构建纯核心镜像（比赛最小集）
ARG SDA_EXTRAS=pdf,docx
# pip 源可覆盖（默认官方；受限网络请传国内镜像）
ARG PIP_INDEX_URL=https://pypi.org/simple
COPY pyproject.toml README.md ./
COPY senta ./senta
COPY config ./config
RUN pip install --no-cache-dir --index-url ${PIP_INDEX_URL} ".[${SDA_EXTRAS}]"

RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8000

# 健康检查：只探本地 health，不依赖外部模型
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/v1/health', timeout=3).status==200 else 1)" || exit 1

CMD ["senta", "serve", "--host", "0.0.0.0", "--port", "8000"]
