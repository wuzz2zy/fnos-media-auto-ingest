# 飞牛影视自动入库服务 —— 镜像构建文件
# 基于 alpine（用国内可用镜像源，绕过飞牛默认源 docker.fnnas.com 的 401 问题）
# 脚本仅用标准库，无需 pip 装第三方包
#
# 说明：下面 FROM 用了完整的国内镜像地址。如果这个源也失效，
# 把 docker.m.daocloud.io 换成其他可用源即可，例如：
#   docker.1ms.run/library/alpine:3.20
#   docker.ketches.cn/library/alpine:3.20
FROM docker.m.daocloud.io/library/alpine:3.20

# 设置时区（日志时间准确）
ENV TZ=Asia/Shanghai

# 先把 apk 源换成国内镜像（阿里云），避免 dl-cdn.alpinelinux.org 连不上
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
