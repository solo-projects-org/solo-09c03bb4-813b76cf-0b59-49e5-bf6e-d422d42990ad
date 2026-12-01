"""成对作品比较的汇总计算。

规则：只统计同时获派两件的评委；高分作品得一票，同分弃权。
已报分数固定；缺分可取 0~100 范围内任一整数，因此一票可能有多种去向。

落库只保存每组（a 领先 / 平票 / b 领先）的**数量**与逐评委票型选项，
不逐条生成可达票型；查询分页时再用区间 DP 只展开所查页。

关键性质（已对 n<=7 位评委的全部选项组合穷举、并对 n<=300 随机例验证）：
逐评委做集合 DP 时，固定 a 的得票数后，可达的 b 得票数恒为连续整数区间。
因此计数与分页都只需维护 {a_votes: (b_min, b_max)}，状态规模 O(n^2)，
不需要枚举可能多达数万条的票型。
"""
from __future__ import annotations

VOTE_A = "A"  # 投给 work_a
VOTE_B = "B"  # 投给 work_b
VOTE_TIE = "T"  # 同分弃权

GROUPS = ("a_leads", "tie", "b_leads")


def vote_options(score_a, score_b):
    """单个评委这一票的所有可能去向，返回 {'A'/'B'/'T'} 子集。"""
    if score_a is not None and score_b is not None:
        if score_a > score_b:
            return {VOTE_A}
        if score_b > score_a:
            return {VOTE_B}
        return {VOTE_TIE}
    a_lo, a_hi = (score_a, score_a) if score_a is not None else (0, 100)
    b_lo, b_hi = (score_b, score_b) if score_b is not None else (0, 100)
    options = set()
    if a_hi > b_lo:  # 存在整数组合使 a > b
        options.add(VOTE_A)
    if a_lo < b_hi:  # 存在整数组合使 a < b
        options.add(VOTE_B)
    if max(a_lo, b_lo) <= min(a_hi, b_hi):  # 存在整数组合使 a == b
        options.add(VOTE_TIE)
    return options


def achievable_vote_totals(options_per_judge):
    """所有可达的 (a 得票, b 得票) 组合。各评委的票相互独立，逐人做集合 DP。

    全量枚举，仅保留给小数据量的核对/测试使用；落库与分页路径不走这里。
    """
    states = {(0, 0)}
    for options in options_per_judge:
        nxt = set()
        for a_votes, b_votes in states:
            if VOTE_A in options:
                nxt.add((a_votes + 1, b_votes))
            if VOTE_B in options:
                nxt.add((a_votes, b_votes + 1))
            if VOTE_TIE in options:
                nxt.add((a_votes, b_votes))
        states = nxt
    return states


def outcome_intervals(options_per_judge):
    """区间 DP：返回 {a_votes: (b_min, b_max)}。

    固定 a_votes 时所有可达 b_votes 构成连续区间（模块 docstring 的性质），
    故每行只存两个端点，合并时取并集端点即可。
    """
    dp = {0: (0, 0)}
    for options in options_per_judge:
        nxt: dict[int, tuple[int, int]] = {}

        def add(a_votes: int, lo: int, hi: int) -> None:
            if a_votes in nxt:
                old_lo, old_hi = nxt[a_votes]
                nxt[a_votes] = (min(old_lo, lo), max(old_hi, hi))
            else:
                nxt[a_votes] = (lo, hi)

        for a_votes, (lo, hi) in dp.items():
            if VOTE_TIE in options:  # 弃权：票型不变
                add(a_votes, lo, hi)
            if VOTE_A in options:  # a 加一票
                add(a_votes + 1, lo, hi)
            if VOTE_B in options:  # b 加一票：区间整体平移
                add(a_votes, lo + 1, hi + 1)
        dp = nxt
    return dp


def _group_row_range(a_votes: int, lo: int, hi: int, group: str):
    """某个 a_votes 行内，属于指定组的 b_votes 闭区间；无元素则返回 None。"""
    if group == "a_leads":  # a > b
        g_lo, g_hi = lo, min(hi, a_votes - 1)
    elif group == "tie":  # a == b，每行至多一个
        g_lo = g_hi = a_votes
        if not (lo <= a_votes <= hi):
            return None
    else:  # b_leads：a < b
        g_lo, g_hi = max(lo, a_votes + 1), hi
    if g_lo > g_hi:
        return None
    return g_lo, g_hi


def count_outcomes(intervals) -> dict[str, int]:
    """三组票型的准确总数，直接由区间长度求和，不枚举票型。"""
    counts = {"a_leads": 0, "tie": 0, "b_leads": 0}
    for a_votes, (lo, hi) in intervals.items():
        rng = _group_row_range(a_votes, lo, hi, "a_leads")
        if rng is not None:
            counts["a_leads"] += rng[1] - rng[0] + 1
        if lo <= a_votes <= hi:
            counts["tie"] += 1
        rng = _group_row_range(a_votes, lo, hi, "b_leads")
        if rng is not None:
            counts["b_leads"] += rng[1] - rng[0] + 1
    return counts


def page_outcomes(intervals, group: str, offset: int, limit: int):
    """取一组票型规范顺序（a 升序、同行 b 升序，即原详情 sorted 顺序）的一页。

    返回 (total, items)；items 为 [[a_votes, b_votes], ...]。
    跳到后页时按区间长度做索引算术跳过，不展开跳过的票型。
    """
    if group not in GROUPS:
        raise ValueError(f"未知票型组: {group}")
    total = 0
    items: list[list[int]] = []
    pos = 0  # 已扫描元素的全局下标
    end = offset + limit
    for a_votes in sorted(intervals):
        lo, hi = intervals[a_votes]
        rng = _group_row_range(a_votes, lo, hi, group)
        if rng is None:
            continue
        g_lo, g_hi = rng
        row_len = g_hi - g_lo + 1
        row_start, row_end = pos, pos + row_len
        total += row_len
        if row_end > offset and row_start < end:  # 本行与所查页有交集
            skip = max(offset, row_start) - row_start
            take = min(end, row_end) - row_start
            for b_votes in range(g_lo + skip, g_lo + take):
                items.append([a_votes, b_votes])
        pos = row_end
    return total, items


def build_summary_payload(work_a, work_b, judge_rows):
    """生成一对作品的**紧凑**汇总 payload（落库内容）。

    judge_rows: [(judge_id, score_a|None, score_b|None), ...]，仅含共同评委。
    与旧版的区别：不保存 possible_outcomes 全量票型，改存每组数量
    outcome_counts 与逐评委票型选项 judge_options，体积只随评委数增长。
    """
    base = {"work_a": work_a, "work_b": work_b, "common_judges": len(judge_rows)}
    if not judge_rows:
        return {
            **base,
            "status": "no_common_judge",
            "message": "没有评委同时获派这两件作品，无法比较",
            "decided": False,
            "certain_outcome": None,
            "judge_options": [],
            "outcome_counts": {"a_leads": 0, "tie": 0, "b_leads": 0},
        }
    determined = {"a_votes": 0, "b_votes": 0, "abstentions": 0}
    options_list = []
    judge_options = []
    missing_scores = 0
    for judge_id, score_a, score_b in judge_rows:
        options = vote_options(score_a, score_b)
        options_list.append(options)
        judge_options.append({"judge_id": judge_id, "options": sorted(options)})
        missing_scores += (score_a is None) + (score_b is None)
        if options == {VOTE_A}:
            determined["a_votes"] += 1
        elif options == {VOTE_B}:
            determined["b_votes"] += 1
        elif options == {VOTE_TIE}:
            determined["abstentions"] += 1
    counts = count_outcomes(outcome_intervals(options_list))
    nonempty = [name for name in GROUPS if counts[name] > 0]
    decided = len(nonempty) == 1
    certain = nonempty[0] if decided else None
    return {
        **base,
        "status": "ok",
        "missing_scores": missing_scores,
        "determined": determined,
        "judge_options": judge_options,
        "outcome_counts": counts,
        "decided": decided,
        "certain_outcome": certain,
        "message": "结果已确定，可停止催分" if decided else "结果受缺分影响，仍需催分",
    }


def expand_full_payload(payload):
    """把紧凑 payload 展开成旧版完整详情（含 possible_outcomes 全量票型）。

    供原详情接口 GET /pairs/{a}/{b} 使用：只读汇总里的 judge_options 重放 DP，
    一次展开三组全部票型；无共同评委时给出空分组。
    """
    if "possible_outcomes" in payload:  # 旧数据卷里的历史 payload，直接沿用
        return payload
    full = {k: v for k, v in payload.items()
            if k not in ("judge_options", "outcome_counts")}
    if payload["status"] != "ok":
        full["possible_outcomes"] = {"a_leads": [], "tie": [], "b_leads": []}
        return full
    options_list = [set(item["options"]) for item in payload["judge_options"]]
    intervals = outcome_intervals(options_list)
    possible = {}
    for group in GROUPS:
        _total, items = page_outcomes(intervals, group, 0,
                                      payload["outcome_counts"][group])
        possible[group] = items
    full["possible_outcomes"] = possible
    return full


def flip_payload(payload):
    """把完整详情换成 (work_b, work_a) 视角。"""
    flipped = dict(payload)
    flipped["work_a"], flipped["work_b"] = payload["work_b"], payload["work_a"]
    if payload["status"] != "ok":
        return flipped
    det = payload["determined"]
    flipped["determined"] = {
        "a_votes": det["b_votes"],
        "b_votes": det["a_votes"],
        "abstentions": det["abstentions"],
    }
    po = payload["possible_outcomes"]
    flipped["possible_outcomes"] = {
        "a_leads": [[b, a] for a, b in po["b_leads"]],
        "tie": [list(t) for t in po["tie"]],
        "b_leads": [[b, a] for a, b in po["a_leads"]],
    }
    certain = payload["certain_outcome"]
    flipped["certain_outcome"] = {"a_leads": "b_leads", "b_leads": "a_leads"}.get(certain, certain)
    return flipped
