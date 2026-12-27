# 飞牛影视自动入库服务 —— 镜像构建文件
# 基于官方 alpine，仅装 python3（脚本只用标准库，无需 pip 装包）
#
# 基础镜像地址可通过 build arg 覆盖：
#   - 默认 alpine:3.20（Docker Hub / GitHub Actions 云构建用）
#   - 国内/飞牛上的 Docker 若默认源拉不动（docker.fnnas.com 对 library/* 返回 401），
#     可在 .env 里设 BASE_IMAGE=docker.m.daocloud.io/library/alpine:3.20
ARG BASE_IMAGE=alpine:3.20
FROM ${BASE_IMAGE}

# 设置时区（日志时间准确）
ENV TZ=Asia/Shanghai

# apk 源换成阿里云镜像（加速国内构建，海外也可访问）
RUN sed -i 's#dl-cdn.alpinelinux.org#mirrors.aliyun.com#g' /etc/apk/repositories

# 安装 python3（脚本只用标准库，无需额外依赖）
RUN apk add --no-cache python3 tzdata \
    && cp /usr/share/zoneinfo/Asia/Shanghai /etc/localtime \
    && echo "Asia/Shanghai" > /etc/timezone

WORKDIR /app

# 复制服务脚本
COPY webhook_server.py /app/webhook_server.py

# 健康检查：访问本服务的 / 返回 ok
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/', timeout=3)" || exit 1

# 启动服务
CMD ["python3", "/app/webhook_server.py"]
