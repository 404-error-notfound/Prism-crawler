# ES 9.3.3 三节点集群部署手册（含 Kibana + IK 分词器）

> 适用环境：3 台 Linux 服务器，无法访问 Docker Hub，需离线部署。
>
> 线上节点 IP：
> - 主节点：`<ES_NODE1_IP>`
> - 节点 2：`<ES_NODE2_IP>`
> - 节点 3：`<ES_NODE3_IP>`

## 目录

- [前置准备（每台服务器都要做）](#前置准备每台服务器都要做)
- [步骤 1：生成 TLS 证书（只在第一台执行）](#步骤-1生成-tls-证书只在第一台执行)
- [步骤 2：构建带 IK 的 ES 镜像](#步骤-2构建带-ik-的-es-镜像)
- [步骤 3：编写 docker-compose.yml（每台略有不同）](#步骤-3编写-docker-composeyml每台略有不同)
- [步骤 4：启动 ES 集群（3 台依次启动）](#步骤-4启动-es-集群3-台依次启动)
- [步骤 5：配置用户密码（只在主节点执行）](#步骤-5配置用户密码只在主节点执行)
- [步骤 6：启动 Kibana（只在主节点执行）](#步骤-6启动-kibana只在主节点执行)
- [步骤 7：验证](#步骤-7验证)
- [步骤 8：创建 hot_news 索引（IK + bbq_hnsw）](#步骤-8创建-hot_news-索引ik--bbq_hnsw)
- [步骤 9：配置并启动 crawler](#步骤-9配置并启动-crawler)
- [常见问题](#常见问题)
- [账号密码汇总](#账号密码汇总)
- [参考命令（快速复制）](#参考命令快速复制)

---

## 前置准备（每台服务器都要做）

### 0. 迁移 Docker 数据目录（如系统盘较小）

如果服务器是「20G 系统盘 + 80G 数据盘」结构，先把 Docker 数据目录从 `/var/lib/docker` 迁到数据盘，否则导入镜像时会报 `no space left on device`。

```bash
# 1. 停止 Docker
systemctl stop docker containerd

# 2. 迁移数据
mkdir -p /mnt/docker
rsync -avz /var/lib/docker/ /mnt/docker/
# 如果没有 rsync，用：cp -a /var/lib/docker/* /mnt/docker/

# 3. 备份并创建软链接
mv /var/lib/docker /var/lib/docker.bak
ln -s /mnt/docker /var/lib/docker

# 4. 启动 Docker
systemctl start containerd docker

# 5. 验证
df -h /var/lib/docker          # 应该显示 /dev/vdb1（数据盘）
docker info | grep "Docker Root Dir"
```

> 如果 `/var/lib/docker` 本身就在大盘上，可跳过此步骤。

### 1. 创建目录结构

```bash
mkdir -p /opt/elasticsearch/{certs,data/es-data,data/es-logs}
chmod 777 /opt/elasticsearch/data/es-data /opt/elasticsearch/data/es-logs
chmod 777 /opt/elasticsearch/certs   # 重要！否则生成证书会报 AccessDeniedException
```

### 2. 导入基础镜像

```bash
docker load -i /opt/elasticsearch/es-9.3.3.tar
docker load -i /opt/elasticsearch/kibana-9.3.3.tar
docker images | grep elastic
```

### 3. 准备 IK 分词器 zip

把 `elasticsearch-analysis-ik-9.3.3.zip` 放到 `/opt/elasticsearch/` 目录下。

---

## 步骤 1：生成 TLS 证书（只在第一台执行）

```bash
# 生成 CA
docker run --rm --security-opt seccomp=unconfined \
  -v /opt/elasticsearch/certs:/certs \
  docker.elastic.co/elasticsearch/elasticsearch:9.3.3 \
  bin/elasticsearch-certutil ca --silent --out /certs/elastic-ca.p12 --pass ""

# 生成节点证书
docker run --rm --security-opt seccomp=unconfined \
  -v /opt/elasticsearch/certs:/certs \
  docker.elastic.co/elasticsearch/elasticsearch:9.3.3 \
  bin/elasticsearch-certutil cert --silent \
  --ca /certs/elastic-ca.p12 --ca-pass "" \
  --out /certs/elastic-certificates.p12 --pass ""

# 查看
ls -lh /opt/elasticsearch/certs/

# 把证书传到其他两台
scp /opt/elasticsearch/certs/elastic-certificates.p12 <user>@<ES_NODE2_IP>:/opt/elasticsearch/certs/
scp /opt/elasticsearch/certs/elastic-certificates.p12 <user>@<ES_NODE3_IP>:/opt/elasticsearch/certs/
```

> **注意**：如果报 `java.nio.file.AccessDeniedException: /certs/elastic-ca.p12`，先执行 `chmod 777 /opt/elasticsearch/certs` 再重试。

---

## 步骤 2：构建带 IK 的 ES 镜像

在第一台构建，然后导出给其他节点。

```bash
cd /opt/elasticsearch

cat > Dockerfile <<'EOF'
FROM docker.elastic.co/elasticsearch/elasticsearch:9.3.3
COPY elasticsearch-analysis-ik-9.3.3.zip /tmp/
RUN bin/elasticsearch-plugin install --batch file:///tmp/elasticsearch-analysis-ik-9.3.3.zip \
    && rm /tmp/elasticsearch-analysis-ik-9.3.3.zip
EOF

docker build -t elasticsearch-ik:9.3.3 .

# 验证
docker run --rm elasticsearch-ik:9.3.3 bin/elasticsearch-plugin list
```

> **注意**：部分服务器上 `docker build` 会报 seccomp / JVM 线程创建失败错误：
> ```
> Failed to start thread "ArchiveWorkerThread" - pthread_create failed (EPERM)
> Unable to create archive worker: unable to create native thread
> ```
> 此时改用下面的「替代方案」安装 IK 插件。

### 替代方案：docker run + docker commit（推荐用于受限环境）

如果 `docker build` 因 seccomp 限制失败，先启动一个临时容器安装插件，再提交为镜像：

```bash
cd /opt/elasticsearch

# 1. 启动临时容器（加 seccomp=unconfined）
docker run -d --name ik-install --security-opt seccomp=unconfined \
  docker.elastic.co/elasticsearch/elasticsearch:9.3.3 sleep infinity

# 2. 把 IK zip 复制进容器
docker cp elasticsearch-analysis-ik-9.3.3.zip ik-install:/tmp/ik.zip

# 3. 在容器里安装插件
docker exec ik-install bin/elasticsearch-plugin install --batch file:///tmp/ik.zip

# 4. 提交为新镜像
# 关键：必须显式指定正确的 CMD，因为临时容器用的是 sleep infinity，commit 后会继承这个 CMD
# 同时不要改成 eswrapper，否则会跳过官方 entrypoint 的目录权限初始化，导致 ES 启动报 gc.log Permission denied
docker commit --change 'CMD ["/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh", "eswrapper"]' \
  ik-install elasticsearch-ik:9.3.3

# 5. 清理临时容器
docker rm -f ik-install

# 6. 验证
docker run --rm --security-opt seccomp=unconfined elasticsearch-ik:9.3.3 bin/elasticsearch-plugin list
```

### 导出并分发到其他节点

```bash
docker save elasticsearch-ik:9.3.3 | gzip > /opt/elasticsearch/es-ik-9.3.3.tar.gz

scp /opt/elasticsearch/es-ik-9.3.3.tar.gz <user>@<ES_NODE2_IP>:/opt/elasticsearch/
scp /opt/elasticsearch/es-ik-9.3.3.tar.gz <user>@<ES_NODE3_IP>:/opt/elasticsearch/
```

其他节点导入：

```bash
docker load -i /opt/elasticsearch/es-ik-9.3.3.tar.gz
```

---

## 步骤 3：编写 docker-compose.yml（每台略有不同）

三台服务器的 `docker-compose.yml` 配置如下，直接复制到对应服务器的 `/opt/elasticsearch/docker-compose.yml` 即可。

### <ES_NODE1_IP>（主节点，含 Kibana）

```bash
cat > /opt/elasticsearch/docker-compose.yml <<'EOF'
services:
  elasticsearch:
    image: elasticsearch-ik:9.3.3
    container_name: es-node1
    restart: unless-stopped
    security_opt:
      - seccomp:unconfined
    environment:
      - node.name=es-node1
      - cluster.name=prism-es-cluster
      - discovery.seed_hosts=<ES_NODE1_IP>,<ES_NODE2_IP>,<ES_NODE3_IP>
      - cluster.initial_master_nodes=es-node1,es-node2,es-node3
      - network.publish_host=<ES_NODE1_IP>   # 关键！填当前机器实际 IP，否则节点间用 Docker 内网 IP 通信会失败
      - xpack.security.enabled=true
      - xpack.security.transport.ssl.enabled=true
      - xpack.security.transport.ssl.verification_mode=certificate
      - xpack.security.transport.ssl.keystore.path=certs/elastic-certificates.p12
      - xpack.security.transport.ssl.truststore.path=certs/elastic-certificates.p12
      - ELASTIC_PASSWORD=<ES_PASSWORD>
      - "ES_JAVA_OPTS=-Xms2g -Xmx2g"
    volumes:
      - /opt/elasticsearch/data/es-data:/usr/share/elasticsearch/data
      - /opt/elasticsearch/data/es-logs:/usr/share/elasticsearch/logs
      - /opt/elasticsearch/certs:/usr/share/elasticsearch/config/certs
    ports:
      - "9200:9200"
      - "9300:9300"
    networks:
      - es-net

  kibana:
    image: docker.elastic.co/kibana/kibana:9.3.3
    container_name: kibana
    restart: unless-stopped
    security_opt:
      - seccomp:unconfined
    environment:
      - ELASTICSEARCH_HOSTS=http://es-node1:9200
      - ELASTICSEARCH_USERNAME=kibana_system
      - ELASTICSEARCH_PASSWORD=<ES_PASSWORD>
      - ELASTICSEARCH_SSL_VERIFICATIONMODE=none
      - XPACK_ENCRYPTEDSAVEDOBJECTS_ENCRYPTIONKEY=<XPACK_ENCRYPTION_KEY>
      - I18N_LOCALE=zh-CN
    ports:
      - "5601:5601"
    networks:
      - es-net
    depends_on:
      - elasticsearch

networks:
  es-net:
    driver: bridge
EOF
```

### <ES_NODE2_IP>（节点 2）

```bash
cat > /opt/elasticsearch/docker-compose.yml <<'EOF'
services:
  elasticsearch:
    image: elasticsearch-ik:9.3.3
    container_name: es-node2
    restart: unless-stopped
    security_opt:
      - seccomp:unconfined
    environment:
      - node.name=es-node2
      - cluster.name=prism-es-cluster
      - discovery.seed_hosts=<ES_NODE1_IP>,<ES_NODE2_IP>,<ES_NODE3_IP>
      - cluster.initial_master_nodes=es-node1,es-node2,es-node3
      - network.publish_host=<ES_NODE2_IP>   # 关键！填当前机器实际 IP
      - xpack.security.enabled=true
      - xpack.security.transport.ssl.enabled=true
      - xpack.security.transport.ssl.verification_mode=certificate
      - xpack.security.transport.ssl.keystore.path=certs/elastic-certificates.p12
      - xpack.security.transport.ssl.truststore.path=certs/elastic-certificates.p12
      - ELASTIC_PASSWORD=<ES_PASSWORD>
      - "ES_JAVA_OPTS=-Xms2g -Xmx2g"
    volumes:
      - /opt/elasticsearch/data/es-data:/usr/share/elasticsearch/data
      - /opt/elasticsearch/data/es-logs:/usr/share/elasticsearch/logs
      - /opt/elasticsearch/certs:/usr/share/elasticsearch/config/certs
    ports:
      - "9200:9200"
      - "9300:9300"
    networks:
      - es-net

networks:
  es-net:
    driver: bridge
EOF
```

### <ES_NODE3_IP>（节点 3）

```bash
cat > /opt/elasticsearch/docker-compose.yml <<'EOF'
services:
  elasticsearch:
    image: elasticsearch-ik:9.3.3
    container_name: es-node3
    restart: unless-stopped
    security_opt:
      - seccomp:unconfined
    environment:
      - node.name=es-node3
      - cluster.name=prism-es-cluster
      - discovery.seed_hosts=<ES_NODE1_IP>,<ES_NODE2_IP>,<ES_NODE3_IP>
      - cluster.initial_master_nodes=es-node1,es-node2,es-node3
      - network.publish_host=<ES_NODE3_IP>   # 关键！填当前机器实际 IP
      - xpack.security.enabled=true
      - xpack.security.transport.ssl.enabled=true
      - xpack.security.transport.ssl.verification_mode=certificate
      - xpack.security.transport.ssl.keystore.path=certs/elastic-certificates.p12
      - xpack.security.transport.ssl.truststore.path=certs/elastic-certificates.p12
      - ELASTIC_PASSWORD=<ES_PASSWORD>
      - "ES_JAVA_OPTS=-Xms2g -Xmx2g"
    volumes:
      - /opt/elasticsearch/data/es-data:/usr/share/elasticsearch/data
      - /opt/elasticsearch/data/es-logs:/usr/share/elasticsearch/logs
      - /opt/elasticsearch/certs:/usr/share/elasticsearch/config/certs
    ports:
      - "9200:9200"
      - "9300:9300"
    networks:
      - es-net

networks:
  es-net:
    driver: bridge
EOF
```

### 节点对应关系

| 节点 IP | `node.name` | `container_name` | 是否跑 Kibana |
|---------|-------------|------------------|---------------|
| <ES_NODE1_IP> | `es-node1` | `es-node1` | 是 |
| <ES_NODE2_IP> | `es-node2` | `es-node2` | 否 |
| <ES_NODE3_IP> | `es-node3` | `es-node3` | 否 |

---

## 步骤 4：启动 ES 集群（3 台依次启动）

```bash
cd /opt/elasticsearch

# 每台都执行
docker-compose up -d elasticsearch

# 查看日志
docker logs es-node1 --tail 30
```

---

## 步骤 5：配置用户密码（只在主节点执行）

```bash
# 设置 elastic 密码
curl -u elastic:<ES_PASSWORD> \
  -X POST http://<ES_NODE1_IP>:9200/_security/user/elastic/_password \
  -H 'Content-Type: application/json' \
  -d '{"password":"<ES_PASSWORD>"}'

# 设置 kibana_system 密码
curl -u elastic:<ES_PASSWORD> \
  -X POST http://<ES_NODE1_IP>:9200/_security/user/kibana_system/_password \
  -H 'Content-Type: application/json' \
  -d '{"password":"<ES_PASSWORD>"}'
```

---

## 步骤 6：启动 Kibana（只在主节点执行）

```bash
cd /opt/elasticsearch
docker-compose up -d kibana

# 查看日志
docker logs kibana --tail 20
```

---

## 步骤 7：验证

```bash
# 集群健康
curl -u elastic:<ES_PASSWORD> http://<ES_NODE1_IP>:9200/_cluster/health?pretty

# 查看 IK 插件是否加载
curl -u elastic:<ES_PASSWORD> http://<ES_NODE1_IP>:9200/_cat/plugins?v

# Kibana 状态
curl http://<ES_NODE1_IP>:5601/api/status
```

---

## 步骤 8：创建 hot_news 索引（IK + bbq_hnsw）

```bash
cat > /tmp/hot_news_v2.json <<'EOF'
{
  "mappings": {
    "properties": {
      "title":    { "type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart" },
      "snippet":  { "type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart" },
      "content":  { "type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart" },
      "id":       { "type": "keyword" },
      "source":   { "type": "keyword" },
      "url":      { "type": "keyword" },
      "crawled_at":     { "type": "date" },
      "crawled_at_ts":  { "type": "long" },
      "published_at":   { "type": "date" },
      "published_at_ts":{ "type": "long" },
      "heat_score":     { "type": "long" },
      "simhash":        { "type": "long" },
      "vectors": {
        "type": "dense_vector",
        "dims": 512,
        "index": true,
        "similarity": "cosine",
        "index_options": {
          "type": "bbq_hnsw",
          "m": 16,
          "ef_construction": 100,
          "rescore_vector": { "oversample": 3.0 }
        }
      }
    }
  }
}
EOF

curl -u elastic:<ES_PASSWORD> -X PUT http://<ES_NODE1_IP>:9200/hot_news_v2 \
  -H 'Content-Type: application/json' --data-binary @/tmp/hot_news_v2.json
```

如果已有旧索引 `hot_news`，执行数据迁移和别名切换：

```bash
# reindex
cat > /tmp/reindex.json <<'EOF'
{ "source": { "index": "hot_news" }, "dest": { "index": "hot_news_v2" } }
EOF

curl -u elastic:<ES_PASSWORD> -X POST 'http://<ES_NODE1_IP>:9200/_reindex?wait_for_completion=false' \
  -H 'Content-Type: application/json' --data-binary @/tmp/reindex.json

# 查看进度
curl -u elastic:<ES_PASSWORD> 'http://<ES_NODE1_IP>:9200/_tasks/<task_id>'

# 切换别名
cat > /tmp/alias.json <<'EOF'
{ "actions": [
    { "remove_index": { "index": "hot_news" } },
    { "add": { "index": "hot_news_v2", "alias": "hot_news" } }
] }
EOF

curl -u elastic:<ES_PASSWORD> -X POST http://<ES_NODE1_IP>:9200/_aliases \
  -H 'Content-Type: application/json' --data-binary @/tmp/alias.json
```

---

## 步骤 9：配置并启动 crawler

### 修改 crawler 环境变量

```bash
# 服务器上 .env
ES_URL=https://<ES_NODE1_IP>:9200
ES_USER=elastic
ES_PASSWORD=<ES_PASSWORD>
ES_INDEX=hot_news
```

### 启动 crawler 容器

```bash
docker run -d \
  --name prism-crawler \
  --restart unless-stopped \
  -e ES_URL=https://<ES_NODE1_IP>:9200 \
  -e ES_USER=elastic \
  -e ES_PASSWORD=<ES_PASSWORD> \
  -e ES_INDEX=hot_news \
  -e FETCH_CONTENT=true \
  -e EMBED_MODEL=BAAI/bge-small-zh-v1.5 \
  -e HF_ENDPOINT=https://hf-mirror.com \
  -e LOG_LEVEL=INFO \
  -v /opt/web/crawler/logs:/app/logs \
  prism-crawler:latest
```

---

## 常见问题

### 1. 生成证书时报 `AccessDeniedException`

```bash
chmod 777 /opt/elasticsearch/certs
```

### 2. `docker build` 报 `pthread_create failed (EPERM)` / JVM 线程创建失败

这是 Docker 默认 seccomp 策略限制了 ES JVM 创建线程。`docker build` 不支持 `--security-opt`，改用「docker run + docker commit」方式安装 IK 插件（见步骤 2 替代方案）。

### 3. 容器启动失败，提示 seccomp 相关错误

在 `docker-compose.yml` 的每个服务下加上：

```yaml
    security_opt:
      - seccomp:unconfined
```

### 4. 节点之间无法通信 / `master_not_discovered_exception`

- **最常见原因**：ES 发布的是 Docker 容器内网 IP（172.x.x.x），其他节点连不上。必须在 `docker-compose.yml` 的 `environment` 中加：
  ```yaml
      - network.publish_host=<ES_NODE1_IP>   # 填当前机器实际 IP
  ```
- 检查防火墙是否开放 `9200` 和 `9300` 端口：
  ```bash
  firewall-cmd --add-port=9200/tcp --permanent
  firewall-cmd --add-port=9300/tcp --permanent
  firewall-cmd --reload
  ```
- 检查 `discovery.seed_hosts` 是否填对了 3 台内网 IP。

### 5. ES 启动报 `max virtual memory areas vm.max_map_count [65530] is too low`

系统 `vm.max_map_count` 太低，3 台都要调大：

```bash
sysctl -w vm.max_map_count=262144
echo "vm.max_map_count=262144" >> /etc/sysctl.conf
sysctl -p
```

### 6. ES 启动报 `not permitted to read the [PKCS12] keystore` / `AccessDeniedException`

证书文件权限不对，其他节点从主节点 `scp` 传过来后需要改权限：

```bash
chmod 644 /opt/elasticsearch/certs/elastic-certificates.p12
chmod 755 /opt/elasticsearch/certs/
```

### 7. ES 启动报 `Not a directory`（证书路径）

宿主机上的证书文件不存在时，Docker 会把它创建成一个目录。先删掉错误的目录，再从主节点传证书：

```bash
rm -rf /opt/elasticsearch/certs/elastic-certificates.p12
# 然后从主节点 scp 证书过来
```

### 8. 容器在跑但 ES 没启动（`docker top` 显示 `sleep infinity`）

`docker commit` 时继承了临时容器的 `sleep infinity` CMD。两种修复方式：

**方式 A（推荐）**：重新构建镜像，commit 时指定正确 CMD（见步骤 2 替代方案）。

**方式 B（快速）**：在 `docker-compose.yml` 的 `elasticsearch` 服务下加 `command` 覆盖：

```yaml
    command: ["/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh", "eswrapper"]
```

### 9. Kibana 连不上 ES，报 `packet length too long` / `EPROTO`

Kibana 配置的是 `https://`，但 ES 9200 端口实际是 HTTP（只启用了传输层 SSL，没启用 HTTP 层 SSL）。

```bash
sed -i 's|ELASTICSEARCH_HOSTS=https://es-node1:9200|ELASTICSEARCH_HOSTS=http://es-node1:9200|' /opt/elasticsearch/docker-compose.yml
docker-compose restart kibana
```

### 10. Kibana 启动失败，提示密码错误

确认 `kibana_system` 密码和 `docker-compose.yml` 里的 `ELASTICSEARCH_PASSWORD` 一致，然后强制重建：

```bash
docker-compose up -d --force-recreate kibana
```

---

## 账号密码汇总

| 用途 | 用户名 | 密码 |
|------|--------|------|
| ES 超级管理员 | `elastic` | `<ES_PASSWORD>` |
| Kibana 系统账号 | `kibana_system` | `<ES_PASSWORD>` |

---

## 参考命令（快速复制）

```bash
# 一键验证集群
curl -u elastic:<ES_PASSWORD> http://<ES_NODE1_IP>:9200/_cluster/health?pretty

# 查看所有索引
curl -u elastic:<ES_PASSWORD> http://<ES_NODE1_IP>:9200/_cat/indices?v

# 查看节点
curl -u elastic:<ES_PASSWORD> http://<ES_NODE1_IP>:9200/_cat/nodes?v
```
