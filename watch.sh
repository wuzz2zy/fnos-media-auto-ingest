#!/bin/bash
# ============================================================
# 飞牛影视(fnOS trim-media)自动入库监听脚本
# 功能：监听 CD2(CloudDrive2) 挂载目录的文件变动，
#       变动后调用飞牛影视的扫描媒体库接口，触发刮削入库。
#
# 用法：
#   1. 编辑下方【配置区】，填入飞牛影视地址和 token、监听目录
#   2. bash watch.sh  （前台运行，可看日志）
#      nohup bash watch.sh > watch.log 2>&1 &  （后台运行）
# ============================================================

set -u

# ==================== 配置区（按需修改） ====================
# 飞牛影视服务地址（默认跑在 8000 端口；若改过端口请一并修改）
FNOS_IP="192.168.1.100"
FNOS_PORT="8000"

# 鉴权信息：从飞牛影视网页登录后，按文档抓取以下三个值填入
#   authorization  —— 通常是 "Bearer <token>" 形式
#   authx          —— 额外的鉴权头
#   cookie         —— 有时需要，可留空
AUTHORIZATION=""
AUTHX=""
COOKIE=""

# 需要监听的 CD2 挂载目录（飞牛影视媒体库对应的目录，可填多个，空格分隔）
# 示例：/vol1/1000/CloudNAS/115/电影 /vol1/1000/CloudNAS/115/剧集
WATCH_DIRS=(
  "/path/to/your/media/library"
)

# 去抖时间（秒）：短时间内多次变动合并为一次扫描，避免频繁触发
DEBOUNCE_SEC=30
# ============================================================

SCAN_URL="http://${FNOS_IP}:${FNOS_PORT}/v/api/v1/mdb/scanall"

log() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"
}

# 触发飞牛影视扫描媒体库
trigger_scan() {
  log "检测到文件变动，触发扫描：${SCAN_URL}"
  local args=(-X POST "${SCAN_URL}" -H 'Content-Type: application/json')
  [ -n "$AUTHORIZATION" ] && args+=(-H "authorization: ${AUTHORIZATION}")
  [ -n "$AUTHX" ]         && args+=(-H "authx: ${AUTHX}")
  [ -n "$COOKIE" ]        && args+=(-H "cookie: ${COOKIE}")

  local resp
  resp=$(curl -s -m 30 "${args[@]}" 2>&1)
  local code=$?
  if [ $code -eq 0 ]; then
    log "扫描请求已发送，响应：${resp}"
  else
    log "扫描请求失败（curl 退出码 ${code}）：${resp}"
  fi
}

# 检查依赖
if ! command -v inotifywait >/dev/null 2>&1; then
  log "错误：未安装 inotifywait，请先安装 inotify-tools"
  log "  Debian/Ubuntu: sudo apt-get install -y inotify-tools"
  log "  Alpine:        apk add inotify-tools"
  exit 1
fi

if [ -z "$AUTHORIZATION" ] && [ -z "$AUTHX" ]; then
  log "警告：authorization / authx 均为空，扫描接口可能拒绝请求"
fi

# 校验监听目录是否存在
for d in "${WATCH_DIRS[@]}"; do
  if [ ! -d "$d" ]; then
    log "错误：监听目录不存在：$d"
    exit 1
  fi
done

log "开始监听目录：${WATCH_DIRS[*]}"
log "去抖时间：${DEBOUNCE_SEC} 秒"

# 事件列表：create(新建) moved_to(移入) moved_from(移出) delete(删除)
# close_write(文件写完成) modify(修改) attrib(属性变化)
EVENTS="create,close_write,moved_to,moved_from,delete,modify"

# 监听并去抖触发
inotifywait -m -r -e "$EVENTS" --format '%w%f|%e' "${WATCH_DIRS[@]}" | while IFS='|' read -r path event; do
  # 过滤临时文件、隐藏文件、正在传输的分片，减少误触发
  case "$path" in
    *.part|*.partial|*.tmp|*.!qB|*.crdownload|*.download|*/.~*) continue ;;
  esac

  log "变动事件 [${event}] ${path}"

  # 去抖：记录本次时间戳，若距上次触发超过阈值则立即触发，
  # 否则说明最近已触发过，跳过（依赖后台的延迟触发兜底）。
  now=$(date +%s)
  if [ -n "${last_trigger:-}" ] && [ $((now - last_trigger)) -lt "$DEBOUNCE_SEC" ]; then
    continue
  fi
  last_trigger=$now

  # 后台延迟一小段，等文件系统稳定后再触发一次扫描
  (
    sleep 5
    trigger_scan
  ) &
done
