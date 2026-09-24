#!/usr/bin/env bash
# =============================================================================
# deploy.sh — Prism-crawler 统一部署入口（按环境参数选择 .env.<环境> 文件）
#
# 用途：在目标服务器上完成「同步环境变量 → 构建镜像 → 删除旧容器 → 全新部署
#       → 状态检测 → crawler 启动观察」的完整发布流程。
#
# 用法：
#   deploy.sh <环境>           构建镜像后删除旧容器、全新创建（日常发布），如 deploy.sh test
#   deploy.sh <环境> restart   同上
#   deploy.sh <环境> stop      完全停机销毁容器（维护时使用）
#   deploy.sh <环境> status    仅查看各服务运行状态，不做任何变更
#
# 前置条件：
#   - 项目根目录存在对应环境文件：test -> .env.test，prod -> .env.prod
#   - 目标机已装 Docker 且当前用户可访问守护进程（docker info 通过）
#   - 推荐使用 docker compose v2（v1 兼容但已废弃，见脚本内说明）
#
# 在任意目录下执行均可，效果与在项目根目录手工执行 docker compose 完全一致。
# 生产环境可直接用 deploy/deploy-prod.sh（等价于 deploy.sh prod）。
# =============================================================================
set -euo pipefail

# 并发部署互斥锁：Jenkins 与手工部署同时跑会互相删容器/交错覆盖 .env
exec 9>/tmp/prism-crawler-deploy.lock
flock -n 9 || { echo "[ERROR] 已有部署任务进行中（/tmp/prism-crawler-deploy.lock）" >&2; exit 1; }

ENV="${1:-}"
ACTION="${2:-restart}"

# 项目根目录（脚本位于 deploy/ 下，向上取一级）
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ -z "$ENV" ]; then
  echo "用法: $0 <环境> [restart|stop|status]，如: $0 test restart" >&2
  exit 1
fi

# 环境变量文件：prod -> .env.prod，其余环境直接对应 .env.<环境>
ENV_FILE="$ROOT_DIR/.env.$ENV"
if [ ! -f "$ENV_FILE" ]; then
  echo "[ERROR] 环境文件不存在: $ENV_FILE" >&2
  exit 1
fi

# 兼容 docker compose v2 / docker-compose v1
if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
else
  COMPOSE=(docker-compose)
fi

# 前置检查：docker 命令存在且当前用户有权访问守护进程，
# 否则 compose 会以一屏 urllib3 traceback 报 Permission denied，难定位
command -v docker >/dev/null 2>&1 || { echo "[ERROR] 未找到 docker 命令" >&2; exit 1; }
docker info >/dev/null 2>&1 || {
  echo "[ERROR] 无法访问 Docker 守护进程：当前用户（$(whoami)）无权限或 daemon 未运行。" >&2
  echo "        若是权限问题，请执行: sudo usermod -aG docker $(whoami) 并重新建立会话" >&2
  exit 1
}

# 固定项目目录执行，project 名取目录名，与在项目目录下手工执行 docker compose up -d 一致
cd "$ROOT_DIR"
unset COMPOSE_PROJECT_NAME
export COMPOSE_HTTP_TIMEOUT=300

# compose 服务列表（与 docker-compose.yml 一致），用于状态检测
SERVICES=(crawler rsshub)

# 检测全部服务运行状态
check_all_running() {
  local failed=0
  for svc in "${SERVICES[@]}"; do
    local status
    # restart: always 下崩溃循环的容器 Running 也是 true（两次重启的间隙），
    # 必须看 Restarting 标志，否则发布脚本会把崩溃中的服务误判为正常
    status=$("${COMPOSE[@]}" ps --quiet "$svc" | xargs docker inspect -f '{{.State.Status}}{{if .State.Restarting}}(restarting){{end}}' 2>/dev/null | head -n1)
    if [[ "$status" != "running" ]]; then
      echo ">>> [异常] 服务 $svc 状态异常: ${status:-missing}"
      failed=1
    fi
  done
  return $failed
}

# 输出最终服务状态
report_status() {
  echo -e "\n>>> 最终运行状态："
  local fail_cnt=0
  for svc in "${SERVICES[@]}"; do
    local cid name status restarts
    cid=$("${COMPOSE[@]}" ps --quiet "$svc")
    if [[ -z "$cid" ]]; then
      echo "    [FAIL] $svc 无容器实例"
      fail_cnt=$((fail_cnt+1))
      continue
    fi
    name=$(docker inspect -f '{{.Name}}' "$cid")
    name="${name#/}"
    status=$(docker inspect -f '{{.State.Status}}{{if .State.Restarting}}(restarting){{end}}' "$cid")
    restarts=$(docker inspect -f '{{.RestartCount}}' "$cid")
    if [[ "$status" == "running" ]]; then
      echo "    [OK]   $svc 容器:$name 重启次数:$restarts"
    else
      echo "    [FAIL] $svc 容器:$name 状态:$status 重启次数:$restarts"
      echo "    ---- $svc 最近 20 行日志 ----"
      docker logs --tail 20 "$cid" 2>&1 | sed 's/^/    /' >&2 || true
      fail_cnt=$((fail_cnt+1))
    fi
  done
  if [[ "$fail_cnt" -eq 0 ]]; then
    echo ">>> 全部服务正常运行"
    return 0
  else
    echo ">>> [严重] 存在 $fail_cnt 个服务异常，请查看日志排查（docker logs <容器名>）" >&2
    return 1
  fi
}

# 删除本项目全部容器（含历史 project 残留），restart 部署前与 stop 停机时使用。
# 按 compose 服务标签识别（不看 working_dir / project 名）：
# 凡是 crawler / rsshub 服务的容器一律删除，包括 compose 已不接管的"别家"残留——
# 这类残留会占用 container_name（prism-crawler / rsshub）导致 up 报名字冲突；
# 同时规避 compose v1 重建容器的 KeyError: 'ContainerConfig'（旧容器不删会被改名残留）。
remove_all_containers() {
  local svc cid name
  for svc in "${SERVICES[@]}"; do
    for cid in $(docker ps -aq --filter "label=com.docker.compose.service=$svc"); do
      name="$(docker inspect -f '{{.Name}}' "$cid" 2>/dev/null || echo "$cid")"
      echo ">>> 删除容器: ${name#/}"
      docker rm -f "$cid" >/dev/null 2>&1 || true
    done
  done
}

# 爬虫无 HTTP 端口，冒烟测试改为启动观察：等待一段时间后确认 crawler
# 未进入崩溃重启循环，并输出最近日志便于人工确认调度器已正常运行
check_crawler_health() {
  echo ">>> 等待爬虫启动观察（20 秒）..."
  sleep 20
  local cid status
  cid=$("${COMPOSE[@]}" ps --quiet crawler)
  status=$(docker inspect -f '{{.State.Status}}{{if .State.Restarting}}(restarting){{end}}' "$cid" 2>/dev/null || echo missing)
  if [[ "$status" != "running" ]]; then
    echo ">>> [严重] crawler 启动观察期状态异常: ${status}，请执行 ${COMPOSE[*]} logs crawler 排查" >&2
    return 1
  fi
  echo ">>> crawler 启动观察通过，最近 10 行日志："
  docker logs --tail 10 "$cid" 2>&1 | sed 's/^/    /' || true
}

case "$ACTION" in
  restart | start | up)
    # 同步环境变量（compose env_file 读取 .env，代码经卷挂载热重载）
    cp "$ENV_FILE" "$ROOT_DIR/.env"
    echo "环境变量文件已就绪（来源：$(basename "$ENV_FILE")）："
    echo "  $ROOT_DIR/.env"

    # 磁盘水位检查：镜像含 torch+Chromium+嵌入模型有数 GB，磁盘不足时
    # docker build 会把 /var/lib/docker 写爆，拖垮整台宿主机（历史宕机路径之一）
    avail_kb=$(df -k "$ROOT_DIR" | awk 'NR==2{print $4}')
    if [ "${avail_kb:-0}" -lt 5242880 ]; then
      echo "[ERROR] 磁盘剩余不足 5G（当前 ${avail_kb}KB），先执行 docker image prune -f / docker builder prune -f 清理" >&2
      exit 1
    fi

    # 依赖/镜像变更后必须重建；先显式构建镜像，
    # 之后的 up -d 与手工执行完全一致
    "${COMPOSE[@]}" build

    # 构建成功后清理悬空镜像与构建缓存：tag 固定为 :latest，每次构建的旧镜像
    # 都变成 <none> 悬空镜像，BuildKit 缓存同样只增不减，不清理磁盘必被塞满
    docker image prune -f >/dev/null || true
    docker builder prune -f >/dev/null 2>&1 || true

    max_retry=5
    # 部署要求：up 前删除全部旧容器（含历史残留），再由 up 全新创建，
    # 避免旧容器占用 container_name 导致冲突，也保证每次发布都是干净的全新实例
    # （env_file 内容变化 compose 检测不到，不删旧容器会继续用创建时固化的旧环境变量）
    echo ">>> 删除旧容器，准备全新部署"
    remove_all_containers
    # 最多5轮重试
    for ((attempt=1; attempt<=max_retry; attempt++)); do
      echo ">>> 第 $attempt/$max_retry 轮执行 ${COMPOSE[*]} up -d"
      # 原生 up -d：有变更则重建对应容器；无变更仅重启，不会全杀服务
      if "${COMPOSE[@]}" up -d; then
        echo ">>> up 执行完成，校验服务状态"
      else
        echo ">>> up 执行出现告警，等待5秒后重试"
      fi
      # 校验所有服务
      if check_all_running; then
        break
      fi
      sleep 5
    done

    # 输出最终状态，异常直接退出
    if ! report_status; then
      exit 1
    fi
    # 启动观察通过才算发布完成
    check_crawler_health
    ;;
  stop | down)
    echo ">>> 执行停机操作 ${COMPOSE[*]} down（会中断业务，仅维护使用）"
    "${COMPOSE[@]}" down --remove-orphans || true
    remove_all_containers
    echo ">>> 所有容器已销毁"
    ;;
  status)
    report_status
    ;;
  *)
    echo "用法: $0 <环境> [restart|stop|status]，如: $0 test restart" >&2
    exit 1
    ;;
esac

echo ">>> 完成操作: $ENV $ACTION"
