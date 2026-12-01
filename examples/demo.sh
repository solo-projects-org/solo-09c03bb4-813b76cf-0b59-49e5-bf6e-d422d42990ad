#!/usr/bin/env bash
# 可试跑的 API 请求示例。先启动服务：docker compose up --build
# 用法：bash examples/demo.sh   （可用 BASE=http://host:port 覆盖地址）
set -euo pipefail
BASE="${BASE:-http://localhost:8000}"

pp() { if command -v jq >/dev/null 2>&1; then jq .; else python3 -m json.tool; fi; }
req() { # method path [json-body]
  local method="$1" path="$2" body="${3:-}"
  echo "==> $method $BASE$path"
  if [ -n "$body" ]; then
    curl -sS -X "$method" -H 'Content-Type: application/json' -d "$body" "$BASE$path" | pp
  else
    curl -sS -X "$method" "$BASE$path" | pp
  fi
  echo
}
# 取 JSON 字段（优先 jq，否则用 python3）
jget() { # 用法：echo "$json" | jget .first_page_token
  local path="$1"
  if command -v jq >/dev/null 2>&1; then jq -r "$path"; else
    python3 -c 'import sys,json; d=json.load(sys.stdin)
for k in sys.argv[1].strip(".").split("."): d=d[k]
print(d)' "$path"; fi
}

req GET /health
req GET /works
req GET /judges

echo '### 评委甲（获派 1,2,3）整份报送'
req PUT /judges/1/scores '{"scores":[{"work_id":1,"score":92},{"work_id":2,"score":85},{"work_id":3,"score":88}]}'

echo '### 评委乙（获派 1,2,4）先只报作品1，允许缺项'
req PUT /judges/2/scores '{"scores":[{"work_id":1,"score":90}]}'

echo '### 评委丙、丁报送'
req PUT /judges/3/scores '{"scores":[{"work_id":3,"score":88},{"work_id":4,"score":91},{"work_id":5,"score":79}]}'
req PUT /judges/4/scores '{"scores":[{"work_id":4,"score":91},{"work_id":5,"score":82},{"work_id":6,"score":86}]}'

echo '### 原详情接口：作品 1 vs 2 完整票型（结构与旧版一致）'
req GET /pairs/1/2

echo '### 票型分页：先查 a_leads 组首页（每页 1 条），拿到准确总数与首页标识'
FIRST=$(curl -sS "$BASE/pairs/1/2/outcomes?group=a_leads&offset=0&limit=1")
echo "$FIRST" | pp
TOKEN=$(echo "$FIRST" | jget '.first_page_token')

echo '### 跳到后页 offset=1：带首页标识，只返回该页票型'
req GET "/pairs/1/2/outcomes?group=a_leads&offset=1&limit=1&first_page_token=$TOKEN"

echo '### 故意不带首页标识跳页（应 422，提示续页必须带首页标识）'
curl -sS -w '\nHTTP %{http_code}\n' "$BASE/pairs/1/2/outcomes?group=a_leads&offset=1&limit=1"
echo

echo '### 反向视角查询同一对：2/1 的 a_leads（即正向 1/2 的 b_leads，当前为空）'
req GET '/pairs/2/1/outcomes?group=a_leads'

echo '### 无共同评委的作品对：各组总数均为 0'
req GET '/pairs/1/5/outcomes?group=tie'

echo '### 评委乙整份换报（补上作品2=95），换报与新汇总同一事务一起生效'
req PUT /judges/2/scores '{"scores":[{"work_id":1,"score":90},{"work_id":2,"score":95}]}'

echo '### 换报后用旧首页标识续页（应 409，提示票型已变、从第一页重查，并给新标识）'
curl -sS -w '\nHTTP %{http_code}\n' \
  "$BASE/pairs/1/2/outcomes?group=a_leads&offset=1&limit=1&first_page_token=$TOKEN"
echo

echo '### 用 409 返回的新标识（或重新查首页）核对：此时 a_leads 已空、tie 唯一'
req GET '/pairs/1/2/outcomes?group=a_leads'
req GET '/pairs/1/2/outcomes?group=tie'
req GET /pairs/1/2

echo '### 复核员看板：全部作品对（decided=true 即可停催）'
req GET /pairs
req GET '/pairs?decided=true'
req GET '/pairs?status=no_common_judge'

echo '### 非法报送示例（应 422，且原评分与汇总不变）'
req PUT /judges/1/scores '{"scores":[{"work_id":1,"score":101}]}'
req PUT /judges/1/scores '{"scores":[{"work_id":5,"score":80}]}'
req GET /judges/1/scores
