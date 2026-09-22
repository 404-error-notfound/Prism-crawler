#!/bin/bash
set -e

# Jenkins 部署脚本
# 参数由 Jenkins 构建参数传入：
#   branchs    Git 分支，如 origin/develop / origin/test / origin/master
#   WORKSPACE  Jenkins 自动注入的工作区路径

PROJECT=prism-crawler
SOURCE_CODE=${WORKSPACE}
WEB_PATH=/opt/web/prism-crawler
WEB_USER=hcadmin

# ── 1. 根据分支确定目标 IP 和环境 ──────────────────
echo ">>> 当前分支: ${branchs}"

if [ "${branchs}" == "origin/test" ]; then
    IP="10.150.25.153"
    APP_ENV="test"

else
    echo "[ERROR] 未识别的分支: ${branchs}，终止部署"
    exit 1
fi

echo ">>> 目标服务器: ${IP}  环境: ${APP_ENV}"

# ── 2. 推送代码（含点文件）─────────────────────────
echo ">>> 推送代码至 ${WEB_USER}@${IP}:${WEB_PATH}"
rsync -avzP \
    --include='.*' \
    --exclude='.git/' \
    --exclude='.idea/' \
    --exclude='.env' \
    -e "ssh -p22" \
    "${SOURCE_CODE}/" \
    "${WEB_USER}@${IP}:${WEB_PATH}/"


# ── 3. 远程执行部署脚本（deploy.sh，按环境参数选择 .env.<环境>）──
echo ">>> 远程执行 deploy/deploy.sh ${APP_ENV} restart"
ssh "${WEB_USER}@${IP}" WEB_PATH="$WEB_PATH" APP_ENV="$APP_ENV" bash <<'EOF'
chmod +x "$WEB_PATH/deploy/deploy.sh"
"$WEB_PATH/deploy/deploy.sh" "${APP_ENV}" restart
EOF
echo ">>> 部署完成 [${PROJECT}] [${APP_ENV}] [${IP}]"
