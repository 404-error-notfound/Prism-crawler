FROM docker.m.daocloud.io/python:3.11-slim

# 与宿主机/其他服务（prism、proxy-hub）时区对齐，日志时间才是北京时间
ENV TZ=Asia/Shanghai

# 国内 apt 源 + 用清华 pip 源装 uv
RUN sed -i 's/deb.debian.org/mirrors.tuna.tsinghua.edu.cn/g' /etc/apt/sources.list.d/debian.sources && \
    sed -i 's/security.debian.org/mirrors.tuna.tsinghua.edu.cn/g' /etc/apt/sources.list.d/debian.sources && \
    pip install uv -i https://pypi.tuna.tsinghua.edu.cn/simple

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl libxml2-dev libxslt-dev \
    libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libxkbcommon0 \
    libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2 \
    && rm -rf /var/lib/apt/lists/*

# 依赖层（pyproject.toml/uv.lock 不变时直接命中缓存）
COPY pyproject.toml uv.lock* ./
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_HTTP_TIMEOUT=300 \
    uv sync --no-install-project --no-dev

# 安装 crawl4ai 浏览器（持久化到 volume 避免重复下载）
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN .venv/bin/crawl4ai-setup || .venv/bin/playwright install chromium

COPY . .

# 预下载 embedding 模型到镜像，避免容器首次运行时去 HuggingFace 下载
# 使用 ModelScope (modelscope.cn) 阿里云 CDN，Docker build 容器可直连
# 若宿主机 EMBED_MODEL 配成其他模型，则仍需运行时下载对应模型
RUN .venv/bin/python - <<'PYEOF'
import os, requests
MS = "https://modelscope.cn/api/v1/models"
CACHE = "/root/.cache/huggingface/hub"
COMMIT = "baked"
FILES = [
    "config.json", "tokenizer.json", "tokenizer_config.json",
    "special_tokens_map.json", "vocab.txt", "model.safetensors",
    "sentence_bert_config.json", "modules.json",
    "config_sentence_transformers.json", "1_Pooling/config.json",
]
snap = f"{CACHE}/models--BAAI--bge-small-zh-v1.5/snapshots/{COMMIT}"
refs = f"{CACHE}/models--BAAI--bge-small-zh-v1.5/refs"
for d in {os.path.dirname(f"{snap}/{f}") for f in FILES} | {snap, refs}:
    os.makedirs(d, exist_ok=True)
with open(f"{refs}/main", "w") as fh:
    fh.write(COMMIT)
for f in FILES:
    out = f"{snap}/{f}"
    if os.path.exists(out) and os.path.getsize(out) > 0:
        print(f"skip {f}")
        continue
    print(f"GET {f}", flush=True)
    url = f"{MS}/BAAI/bge-small-zh-v1.5/repo?Revision=master&FilePath={f}"
    with requests.get(url, stream=True, timeout=600) as r:
        if r.status_code == 404:
            print(f"404 skip {f}")
            continue
        r.raise_for_status()
        with open(out, "wb") as fh:
            for chunk in r.iter_content(chunk_size=65536):
                fh.write(chunk)
    print(f"OK {f} ({os.path.getsize(out)//1024}KB)", flush=True)
PYEOF

CMD [".venv/bin/python", "main.py"]

# 爬虫无 HTTP 端口，健康探针用日志新鲜度：调度器每 30 分钟必有一轮爬取日志，
# 40 分钟内任何 crawler*.log 都没更新说明 reactor 卡死/调度链路断了。
# 注意：unhealthy 仅标记状态（docker ps 可见），不会自动重启——
# 自动拉起依赖 restart: always 处理进程退出场景。
HEALTHCHECK --interval=10m --timeout=10s --start-period=15m --retries=2 \
    CMD find /app/logs -name 'crawler*.log' -mmin -40 -print -quit | grep -q . || exit 1
