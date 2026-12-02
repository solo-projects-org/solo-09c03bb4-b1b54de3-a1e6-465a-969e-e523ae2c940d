"""车次核对核心逻辑。

判定规则:
1. 出场总车次 != 收车总车次 -> total_mismatch, 给出差额。
2. 总数相等 -> 建二分网络流(源->标段->消纳场->汇), 最大流 == 总数则配平。
3. 配不平时, 在残量网络中取"能到达汇点"的最小汇侧割集, 其中的消纳场即
   "收车数超过可供车次最多"的一组; 该集合是所有最大缺口组中场数最少的
   (最小汇侧割集是任意最大缺口组的子集)。可供车次 = 获准送往组内任一场的
   标段车次之和, 每个标段只计一次。
"""

from collections import deque


def _normalize(departure_rows, receipt_rows):
    """合并重复标段(车次累加、去向取并集)与重复消纳场(收车数累加)。"""
    sections = {}  # 标段名 -> {"trips": int, "sites": set}
    for row in departure_rows:
        entry = sections.setdefault(row["section"], {"trips": 0, "sites": set()})
        entry["trips"] += int(row["trips"])
        entry["sites"].update(row["sites"])
    sites = {}  # 消纳场名 -> 收车数
    for row in receipt_rows:
        sites[row["site"]] = sites.get(row["site"], 0) + int(row["count"])
    return sections, sites


class _Dinic:
    """Dinic 最大流。边用 [to, cap, 反向边下标] 表示, cap 为残量。"""

    def __init__(self, n):
        self.n = n
        self.adj = [[] for _ in range(n)]

    def add_edge(self, u, v, cap):
        self.adj[u].append([v, cap, len(self.adj[v])])
        self.adj[v].append([u, 0, len(self.adj[u]) - 1])

    def max_flow(self, s, t):
        flow = 0
        n = self.n
        while True:
            level = [-1] * n
            level[s] = 0
            queue = deque([s])
            while queue:
                u = queue.popleft()
                for v, cap, _ in self.adj[u]:
                    if cap > 0 and level[v] < 0:
                        level[v] = level[u] + 1
                        queue.append(v)
            if level[t] < 0:
                return flow
            it = [0] * n

            def dfs(u, f):
                if u == t:
                    return f
                while it[u] < len(self.adj[u]):
                    edge = self.adj[u][it[u]]
                    v, cap, rev = edge
                    if cap > 0 and level[v] == level[u] + 1:
                        pushed = dfs(v, min(f, cap))
                        if pushed > 0:
                            edge[1] -= pushed
                            self.adj[v][rev][1] += pushed
                            return pushed
                    it[u] += 1
                return 0

            while True:
                pushed = dfs(s, 1 << 60)
                if pushed == 0:
                    break
                flow += pushed


def reconcile(departure_rows, receipt_rows):
    """核对同一天的两张表, 返回结果 dict。

    departure_rows: [{"section": str, "trips": int, "sites": [str, ...]}, ...]
    receipt_rows:   [{"site": str, "count": int}, ...]

    返回公共字段: status, total_out, total_in, unknown_sites
    total_mismatch: 另有 diff (出场 - 收车)
    unbalanced: 另有 group_sites / supply_sections / available / required / deficit / max_flow
    """
    sections, sites = _normalize(departure_rows, receipt_rows)
    total_out = sum(e["trips"] for e in sections.values())
    total_in = sum(sites.values())
    # 许可去向中出现、但收车表没有的场, 提示查单
    unknown_sites = sorted(
        {s for e in sections.values() for s in e["sites"]} - set(sites)
    )
    base = {"total_out": total_out, "total_in": total_in, "unknown_sites": unknown_sites}

    if total_out != total_in:
        return {**base, "status": "total_mismatch", "diff": total_out - total_in}

    sec_names = list(sections)
    site_names = list(sites)
    n, m = len(sec_names), len(site_names)
    src, snk = 0, n + m + 1
    dinic = _Dinic(n + m + 2)
    inf = total_out + 1
    for i, name in enumerate(sec_names):
        dinic.add_edge(src, 1 + i, sections[name]["trips"])
    site_node = {name: 1 + n + j for j, name in enumerate(site_names)}
    for i, name in enumerate(sec_names):
        for s in sections[name]["sites"]:
            if s in site_node:
                dinic.add_edge(1 + i, site_node[s], inf)
    for name in site_names:
        dinic.add_edge(site_node[name], snk, sites[name])

    flow = dinic.max_flow(src, snk)
    if flow == total_out:
        return {**base, "status": "balanced"}

    # 残量网络中反向 BFS: 能到达汇点的结点 = 最小汇侧割集
    can_reach_sink = [False] * dinic.n
    can_reach_sink[snk] = True
    queue = deque([snk])
    while queue:
        u = queue.popleft()
        for v, _cap, rev in dinic.adj[u]:
            # 边 u->v 的反向边 v->u 有残量, 说明 v 能走到 u
            if dinic.adj[v][rev][1] > 0 and not can_reach_sink[v]:
                can_reach_sink[v] = True
                queue.append(v)

    group = [name for j, name in enumerate(site_names) if can_reach_sink[1 + n + j]]
    group_set = set(group)
    supply_sections = [
        {
            "section": name,
            "trips": sections[name]["trips"],
            "sites": sorted(sections[name]["sites"]),
        }
        for name in sec_names
        if sections[name]["sites"] & group_set
    ]
    available = sum(s["trips"] for s in supply_sections)
    required = sum(sites[s] for s in group)
    return {
        **base,
        "status": "unbalanced",
        "max_flow": flow,
        "group_sites": [{"site": s, "count": sites[s]} for s in group],
        "supply_sections": supply_sections,
        "available": available,
        "required": required,
        "deficit": required - available,
    }
