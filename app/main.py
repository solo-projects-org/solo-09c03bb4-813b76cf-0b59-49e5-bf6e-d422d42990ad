"""展评作品对比报分系统 API。

- 评委报送 / 整份换报获派作品的 0~100 整数分，允许缺项；
- 换报与受影响作品对的汇总重算在同一事务中提交，失败则整体回滚；
- 查询只读预先算好的紧凑汇总：详情接口按需展开全量票型，
  票型分页接口只展开所查页，并以首页标识检测换报导致的票型变化。
"""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request

from . import db as dbmod
from .schemas import SubmissionIn
from .summary import expand_full_payload, flip_payload, page_outcomes

# 请求视角 → 规范（小 id 在前）视角的组名映射；视角反转时 a/b 领先互换。
CANONICAL_GROUP = {"a_leads": "b_leads", "tie": "tie", "b_leads": "a_leads"}


def create_app(db_path: str | None = None) -> FastAPI:
    db_path = db_path or os.environ.get("DB_PATH", "exhibition.db")
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = dbmod.connect(db_path)
        try:
            dbmod.init_db(conn)
        finally:
            conn.close()
        yield

    app = FastAPI(title="展评作品对比报分系统", version="1.1.0", lifespan=lifespan)
    app.state.db_path = db_path

    def get_conn(request: Request):
        conn = dbmod.connect(request.app.state.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def _load_pair(conn, work_a: int, work_b: int):
        """校验作品并返回 (规范 payload, 是否视角反转)。"""
        if work_a == work_b:
            raise HTTPException(400, "同一作品无法与自己比较")
        for w in (work_a, work_b):
            if conn.execute("SELECT 1 FROM works WHERE id=?", (w,)).fetchone() is None:
                raise HTTPException(404, f"作品 {w} 不存在")
        a, b = sorted((work_a, work_b))
        payload = dbmod.load_canonical_pair(conn, a, b)
        if payload is None:  # 正常不会发生：初始化已为全部作品对建档
            raise HTTPException(404, "该作品对暂无汇总")
        return payload, (work_a, work_b) != (a, b)

    def _page_token(payload: dict) -> str:
        """首页标识：随票型数据本身变化（不含 updated_at，等价重算不失效）。"""
        material = {k: payload[k] for k in
                    ("work_a", "work_b", "status", "determined",
                     "judge_options", "outcome_counts") if k in payload}
        raw = json.dumps(material, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @app.get("/")
    def index():
        return {"service": "展评作品对比报分系统", "docs": "/docs", "health": "/health"}

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/works")
    def list_works(conn=Depends(get_conn)):
        rows = conn.execute("SELECT id, name FROM works ORDER BY id").fetchall()
        return {"works": [dict(r) for r in rows]}

    @app.get("/judges")
    def list_judges(conn=Depends(get_conn)):
        rows = conn.execute("SELECT id, name FROM judges ORDER BY id").fetchall()
        judges = []
        for r in rows:
            works = [x["work_id"] for x in conn.execute(
                "SELECT work_id FROM assignments WHERE judge_id=? ORDER BY work_id",
                (r["id"],))]
            judges.append({"id": r["id"], "name": r["name"], "assigned_works": works})
        return {"judges": judges}

    @app.get("/judges/{judge_id}/scores")
    def judge_scores(judge_id: int, conn=Depends(get_conn)):
        judge = conn.execute(
            "SELECT id, name FROM judges WHERE id=?", (judge_id,)).fetchone()
        if judge is None:
            raise HTTPException(404, f"评委 {judge_id} 不存在")
        rows = conn.execute(
            """
            SELECT a.work_id, s.score
              FROM assignments a
              LEFT JOIN scores s ON s.judge_id = a.judge_id AND s.work_id = a.work_id
             WHERE a.judge_id = ?
             ORDER BY a.work_id
            """,
            (judge_id,),
        ).fetchall()
        return {
            "judge_id": judge_id,
            "scores": [{"work_id": r["work_id"], "score": r["score"]} for r in rows],
        }

    @app.put("/judges/{judge_id}/scores")
    def replace_scores(judge_id: int, body: SubmissionIn, conn=Depends(get_conn)):
        """整份换报：覆盖该评委全部旧报送；未列出的获派作品记为缺项。

        评分写入与受影响作品对的汇总重算在同一事务中完成：
        一起生效；任一步失败则整体回滚，保留原评分与原汇总。
        """
        judge = conn.execute("SELECT id FROM judges WHERE id=?", (judge_id,)).fetchone()
        if judge is None:
            raise HTTPException(404, f"评委 {judge_id} 不存在")
        assigned = {r["work_id"] for r in conn.execute(
            "SELECT work_id FROM assignments WHERE judge_id=?", (judge_id,))}
        seen = set()
        for item in body.scores:
            if item.work_id in seen:
                raise HTTPException(422, f"作品 {item.work_id} 在报送中重复")
            seen.add(item.work_id)
            if item.work_id not in assigned:
                raise HTTPException(422, f"作品 {item.work_id} 未分派给评委 {judge_id}，不能报送")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM scores WHERE judge_id=?", (judge_id,))
            conn.executemany(
                "INSERT INTO scores (judge_id, work_id, score) VALUES (?, ?, ?)",
                [(judge_id, it.work_id, it.score) for it in body.scores],
            )
            pairs = dbmod.recompute_pairs_for_judge(conn, judge_id)
            conn.execute("COMMIT")
        except HTTPException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        except Exception as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise HTTPException(500, "换报失败，已保留原评分与汇总") from exc
        return {
            "judge_id": judge_id,
            "reported": len(body.scores),
            "missing": sorted(assigned - seen),
            "recomputed_pairs": [list(p) for p in pairs],
        }

    @app.get("/pairs")
    def list_pairs(decided: bool | None = None, status: str | None = None,
                   conn=Depends(get_conn)):
        """全部作品对的汇总清单；decided=true 的即为可停催分的作品对。"""
        rows = conn.execute(
            "SELECT payload FROM pair_summaries ORDER BY work_a, work_b").fetchall()
        items = []
        for r in rows:
            p = json.loads(r["payload"])
            item = {
                "work_a": p["work_a"],
                "work_b": p["work_b"],
                "status": p["status"],
                "common_judges": p["common_judges"],
                "decided": p["decided"],
                "certain_outcome": p["certain_outcome"],
            }
            if decided is not None and item["decided"] != decided:
                continue
            if status is not None and item["status"] != status:
                continue
            items.append(item)
        return {"pairs": items}

    @app.get("/pairs/{work_a}/{work_b}")
    def pair_summary(work_a: int, work_b: int, conn=Depends(get_conn)):
        """两件作品的对比详情：各自领先 / 平票的所有可能票型（完整结果）。

        汇总表里只存紧凑数据，本接口只读汇总并按需重放 DP 展开全量票型，
        返回结构与历史版本一致（possible_outcomes 三组全量列出）。
        """
        payload, flipped = _load_pair(conn, work_a, work_b)
        full = expand_full_payload(payload)
        if flipped:
            full = flip_payload(full)
        return full

    @app.get("/pairs/{work_a}/{work_b}/outcomes")
    def pair_outcomes_page(
        work_a: int,
        work_b: int,
        group: Literal["a_leads", "tie", "b_leads"],
        offset: int = Query(0, ge=0, description="起始位置（组内从 0 开始）"),
        limit: int = Query(100, ge=1, le=1000, description="本页票型条数，1~1000"),
        first_page_token: str | None = Query(
            None, description="首页返回的标识；续页必带，票型已变则 409"),
        conn=Depends(get_conn),
    ):
        """按领先方 / 平票取一组票型的一页：准确总数 + 本页票型。

        - 票型顺序与同一查询方向的详情接口 possible_outcomes 完全一致；
        - 续页带首页标识，标识与当前票型一致才继续，否则提示从第一页重查；
        - 只展开所查页：跳过的页按区间长度做索引算术，不生成其票型。
        """
        payload, flipped = _load_pair(conn, work_a, work_b)
        token = _page_token(payload)
        if first_page_token is None and offset != 0:
            raise HTTPException(
                422, "跳页（offset>0）属于续页请求，必须带上首页返回的 first_page_token")
        if first_page_token is not None and first_page_token != token:
            raise HTTPException(409, detail={
                "message": "该作品对的票型已随换报变化，请从第一页重新查询",
                "first_page_token": token,
            })

        canonical_group = CANONICAL_GROUP[group] if flipped else group
        if payload["status"] != "ok":
            total, items = 0, []
        else:
            intervals = dbmod.intervals_from_payload(payload)
            total, items = page_outcomes(intervals, canonical_group, offset, limit)
        if flipped:
            # 规范视角是 (小id, 大id)；换回请求视角后逐对交换 a/b。
            # 保持规范组内的原顺序不重排，与 flip_payload 给出的详情顺序完全一致。
            items = [[b_votes, a_votes] for a_votes, b_votes in items]

        next_offset = offset + len(items)
        return {
            "work_a": work_a,
            "work_b": work_b,
            "group": group,
            "total": total,
            "offset": offset,
            "limit": limit,
            "outcomes": items,
            "first_page_token": token,
            "has_more": next_offset < total,
            "next_offset": next_offset if next_offset < total else None,
        }

    return app


app = create_app()
