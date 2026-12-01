"""票型分页、首页标识与旧数据卷迁移的自测。"""
import json

import pytest
from fastapi.testclient import TestClient

from app import db as dbmod
from app.main import create_app
from app.summary import (
    GROUPS,
    achievable_vote_totals,
    expand_full_payload,
    flip_payload,
    outcome_intervals,
    page_outcomes,
)


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "test.db"))
    with TestClient(app) as c:
        yield c


def put(client, judge, scores):
    return client.put(f"/judges/{judge}/scores", json={"scores": scores})


# ---------- 落库内容：紧凑汇总，不含票型 ----------

def test_stored_payload_is_compact_without_outcomes(client, tmp_path):
    put(client, 1, [{"work_id": 1, "score": 92}, {"work_id": 2, "score": 85}])
    conn = dbmod.connect(str(tmp_path / "test.db"))
    raw = conn.execute(
        "SELECT payload FROM pair_summaries WHERE work_a=1 AND work_b=2"
    ).fetchone()["payload"]
    conn.close()
    stored = json.loads(raw)
    assert "possible_outcomes" not in stored
    assert stored["outcome_counts"] == {"a_leads": 2, "tie": 1, "b_leads": 0}
    assert [j["judge_id"] for j in stored["judge_options"]] == [1, 2]
    assert stored["judge_options"][0]["options"] == ["A"]


# ---------- 分页：总数与本页，顺序与详情一致 ----------

def test_page_totals_and_order_match_full_detail(client):
    put(client, 1, [{"work_id": 1, "score": 92}, {"work_id": 2, "score": 85}])
    put(client, 2, [{"work_id": 1, "score": 90}])  # 作品2缺分
    detail = client.get("/pairs/1/2").json()["possible_outcomes"]
    for group in GROUPS:
        full = detail[group]
        r = client.get("/pairs/1/2/outcomes",
                       params={"group": group, "offset": 0, "limit": 1}).json()
        assert r["total"] == len(full)
        assert r["group"] == group
        # 逐页翻完，拼接结果与详情顺序逐元素一致
        collected, offset = [], 0
        token = None
        while True:
            params = {"group": group, "offset": offset, "limit": 2}
            if token is not None:
                params["first_page_token"] = token
            page = client.get("/pairs/1/2/outcomes", params=params).json()
            if offset == 0:
                token = page["first_page_token"]
            collected.extend(page["outcomes"])
            if page["next_offset"] is None:
                assert page["has_more"] is False
                break
            offset = page["next_offset"]
        assert collected == full


def test_last_and_overshoot_page(client):
    # 初始状态 (1,2)：a_leads 共 2 条 [[1,0],[2,0]]
    token = client.get("/pairs/1/2/outcomes",
                       params={"group": "a_leads", "limit": 1}).json()["first_page_token"]
    r = client.get("/pairs/1/2/outcomes",
                   params={"group": "a_leads", "offset": 1, "limit": 10,
                           "first_page_token": token}).json()
    assert r["total"] == 2
    assert r["outcomes"] == [[2, 0]]
    assert r["has_more"] is False and r["next_offset"] is None
    token = r["first_page_token"]
    over = client.get("/pairs/1/2/outcomes",
                      params={"group": "a_leads", "offset": 2, "limit": 10,
                              "first_page_token": token}).json()
    assert over["outcomes"] == [] and over["total"] == 2
    assert over["has_more"] is False and over["next_offset"] is None


def test_pagination_unknown_group_and_bad_params(client):
    assert client.get("/pairs/1/2/outcomes",
                      params={"group": "wrong"}).status_code == 422
    assert client.get("/pairs/1/2/outcomes",
                      params={"group": "tie", "limit": 0}).status_code == 422
    assert client.get("/pairs/1/2/outcomes",
                      params={"group": "tie", "limit": 1001}).status_code == 422
    assert client.get("/pairs/1/2/outcomes",
                      params={"group": "tie", "offset": -1}).status_code == 422
    # 跳页缺首页标识
    r = client.get("/pairs/1/2/outcomes",
                   params={"group": "tie", "offset": 5})
    assert r.status_code == 422 and "首页" in r.json()["detail"]


def test_no_common_judge_group_is_empty(client):
    r = client.get("/pairs/1/5/outcomes", params={"group": "a_leads"}).json()
    assert r["total"] == 0 and r["outcomes"] == []
    assert r["has_more"] is False and r["next_offset"] is None


# ---------- 视角反转：组名互换，顺序与反向详情一致 ----------

def test_reverse_orientation_group_mapping_and_order(client):
    put(client, 1, [{"work_id": 1, "score": 92}, {"work_id": 2, "score": 85}])
    fwd_detail = client.get("/pairs/1/2").json()["possible_outcomes"]
    rev_detail = client.get("/pairs/2/1").json()["possible_outcomes"]
    rev = client.get("/pairs/2/1/outcomes",
                     params={"group": "a_leads", "limit": 50}).json()
    # 反向视角的 a_leads == 正向 b_leads 交换 a/b
    assert rev["total"] == len(fwd_detail["b_leads"])
    assert rev["outcomes"] == rev_detail["a_leads"]
    rev_tie = client.get("/pairs/2/1/outcomes",
                         params={"group": "tie", "limit": 50}).json()
    assert rev_tie["outcomes"] == rev_detail["tie"]


# ---------- 首页标识：一致可续，换报后 409 提示从头查 ----------

def test_token_required_stable_and_invalidated_by_re_report(client):
    first = client.get("/pairs/1/2/outcomes",
                       params={"group": "a_leads", "limit": 1}).json()
    token = first["first_page_token"]
    # 带标识可续页
    ok = client.get("/pairs/1/2/outcomes",
                    params={"group": "a_leads", "offset": 1, "limit": 1,
                            "first_page_token": token})
    assert ok.status_code == 200
    # 标识错误 → 409，并回传新的首页标识
    bad = client.get("/pairs/1/2/outcomes",
                     params={"group": "a_leads", "offset": 1,
                             "first_page_token": "deadbeef"})
    assert bad.status_code == 409
    assert "第一页" in bad.json()["detail"]["message"]
    assert bad.json()["detail"]["first_page_token"] == token

    # 等价换报（数据不变）：标识保持有效，续页继续可用
    put(client, 1, [])
    again = client.get("/pairs/1/2/outcomes",
                       params={"group": "a_leads", "limit": 1}).json()
    assert again["first_page_token"] == token

    # 真实换报改变票型：旧标识 409，响应给出新标识
    put(client, 1, [{"work_id": 1, "score": 92}, {"work_id": 2, "score": 85}])
    stale = client.get("/pairs/1/2/outcomes",
                       params={"group": "a_leads", "offset": 1,
                               "first_page_token": token})
    assert stale.status_code == 409
    new_token = stale.json()["detail"]["first_page_token"]
    assert new_token != token
    refreshed = client.get("/pairs/1/2/outcomes",
                           params={"group": "a_leads", "limit": 1}).json()
    assert refreshed["first_page_token"] == new_token


# ---------- 旧数据卷迁移：历史全量 payload 自动转紧凑，详情照常 ----------

def test_legacy_payload_migrated_on_startup(tmp_path):
    path = str(tmp_path / "legacy.db")
    conn = dbmod.connect(path)
    dbmod.init_db(conn)
    # 模拟旧版本写入的全量 payload
    legacy = {
        "work_a": 1, "work_b": 2, "common_judges": 2, "status": "ok",
        "missing_scores": 4,
        "determined": {"a_votes": 0, "b_votes": 0, "abstentions": 0},
        "possible_outcomes": {
            "a_leads": [[1, 0], [2, 0]], "tie": [[0, 0], [1, 1]],
            "b_leads": [[0, 1], [0, 2]]},
        "decided": False, "certain_outcome": None, "message": "旧",
    }
    conn.execute(
        "UPDATE pair_summaries SET payload=? WHERE work_a=1 AND work_b=2",
        (json.dumps(legacy, ensure_ascii=False),))
    conn.close()

    # 重新启动应用：启动迁移把旧 payload 转为紧凑格式
    app = create_app(path)
    with TestClient(app) as c:
        detail = c.get("/pairs/1/2").json()
        assert detail["possible_outcomes"] == legacy["possible_outcomes"]
        page = c.get("/pairs/1/2/outcomes",
                     params={"group": "tie", "limit": 10}).json()
        assert page["total"] == 2 and page["outcomes"] == [[0, 0], [1, 1]]
    conn = dbmod.connect(path)
    stored = json.loads(conn.execute(
        "SELECT payload FROM pair_summaries WHERE work_a=1 AND work_b=2"
    ).fetchone()["payload"])
    conn.close()
    assert "possible_outcomes" not in stored
    assert stored["outcome_counts"] == {"a_leads": 2, "tie": 2, "b_leads": 2}


def test_flipped_page_order_matches_flip_payload_detail():
    """多评委下反向视角的分页顺序必须与 flip_payload 详情顺序逐条一致。

    7 位全自由票评委：a_leads 含 a=2 行的 b=0/1 与 a=3 行的 b=0/1/2，
    交换后在请求视角里不是逐元素有序，重排会与详情顺序不一致。
    """
    from app.summary import build_summary_payload

    judge_rows = [(i, None, None) for i in range(1, 8)]
    payload = build_summary_payload(1, 2, judge_rows)
    full = expand_full_payload(payload)
    flipped_detail = flip_payload(full)["possible_outcomes"]
    intervals = dbmod.intervals_from_payload(payload)
    # 模拟反向视角：组名映射 a_leads -> b_leads，逐条交换、保持原顺序
    _total, canonical_items = page_outcomes(intervals, "b_leads", 0, 1000)
    rev_items = [[b, a] for a, b in canonical_items]
    assert rev_items == flipped_detail["a_leads"]
    # 正向视角仍为规范顺序
    _t, fwd_items = page_outcomes(intervals, "a_leads", 0, 1000)
    assert fwd_items == full["possible_outcomes"]["a_leads"]


# ---------- 大规模：几万条票型下分页只展开所查页且结果正确 ----------
def test_large_scale_pagination_matches_full_enumeration():
    opts = [{"A", "B", "T"}] * 300  # 全自由票，可达票型 (301*302)/2 = 45451 条
    intervals = outcome_intervals(opts)
    full = {g: sorted(list(t) for t in achievable_vote_totals(opts)
                      if (g == "a_leads" and t[0] > t[1]
                          or g == "tie" and t[0] == t[1]
                          or g == "b_leads" and t[0] < t[1]))
            for g in GROUPS}
    for group in GROUPS:
        total, items = page_outcomes(intervals, group, 0, 1)
        assert total == len(full[group])
    # 深翻页：取 a_leads 中段一页，与全量枚举的切片逐元素一致
    offset, limit = 12345, 77
    total, items = page_outcomes(intervals, "a_leads", offset, limit)
    assert total == len(full["a_leads"])
    assert items == full["a_leads"][offset:offset + limit]
    # 最后一页（含越界收尾）
    last_off = total - 3
    total2, tail = page_outcomes(intervals, "b_leads", last_off, 100)
    assert tail == full["b_leads"][last_off:]
    assert len(tail) == 3
