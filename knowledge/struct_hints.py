"""按题面关键词提供构造建议。输入保证由题目原文决定。"""
_STRUCT_CONSTRAINT_HINTS = [
    {
        "keywords": ("哈密顿", "hamilton", "hamiltonian"),
        "title": "哈密顿路径/回路",
        "hint": (
            "若输入保证存在哈密顿路径，先排列全部顶点并连成链，再按图的其他约束加边；"
            "若保证存在回路，还要连接首尾。若任务是判定或计数，按题面允许的范围覆盖不存在路径的图。"
        ),
    },
    {
        "keywords": ("欧拉", "euler", "eulerian"),
        "title": "欧拉路径/回路",
        "hint": (
            "若输入保证存在欧拉路径或回路，校验所有非孤立点在底层无向图中连通，"
            "并按有向/无向及路径/回路核对相应度数条件。若任务是判断存在性，保留题面允许的反例。"
        ),
    },
    {
        "keywords": ("平面图", "planar"),
        "title": "平面图",
        "hint": (
            "若输入保证是平面图，构造时应保证可平面嵌入"
            "（如外平面图、链+局部边、K4 子结构受控）。"
            "推荐：unweight::Chain / Tree / GridGraph 作为骨架，避免 K5/K3,3。"
            "validator 用 ensuref 校验边数 <= 3n-6（n>=3）作为必要条件，"
            "或干脆只生成已知平面结构（链、树、外平面图、网格图）。"
        ),
    },
    {
        "keywords": ("竞赛图", "tournament"),
        "title": "竞赛图",
        "hint": (
            "若输入是竞赛图，每对点恰好一条有向边。"
            "生成器必须输出恰好 n*(n-1)/2 条边且每对 (u,v) 恰有一条。"
            "推荐做法：枚举所有 (u,v) u<v，随机决定方向。validator 用 ensuref 校验边数与方向唯一性。"
        ),
    },
    {
        "keywords": ("二分图", "bipartite"),
        "title": "二分图",
        "hint": (
            "若输入是二分图，可用 unweight::BipartiteGraph(n, m)；"
            "或手写：先随机划分左右部，再只在左右部之间连边。"
            "validator 用 ensuref + BFS 染色校验无奇环。"
            "edge_cases 至少含 edge_bipartite_balanced 和 edge_bipartite_unbalanced。"
        ),
    },
    {
        "keywords": ("弦图", "chordal"),
        "title": "弦图",
        "hint": (
            "若输入是弦图，可按完美消除序的逆序加点，使每个新点已有的邻居构成团。"
            "validator 校验存在完美消除序。"
        ),
    },
    {
        "keywords": ("连通图", "connected", "保证连通"),
        "title": "连通图",
        "hint": (
            "若输入保证无向图连通，可先用 unweight::Tree 作生成树骨架，再加额外边；"
            "或 unweight::Graph 并确保连通参数。validator 用 ensuref + 并查集/BFS 校验连通分量数=1。"
            "edge_cases 至少含 edge_connected_tree 和 edge_connected_dense。"
        ),
    },
    {
        "keywords": ("DAG", "有向无环", "directed acyclic", "拓扑"),
        "title": "DAG / 有向无环图",
        "hint": (
            "若输入保证是 DAG，可用 unweight::DAG(n, m)；"
            "或手写：固定顶点排列作拓扑序，只在前向（i<j）连边。"
            "validator 用 ensuref + Kahn 拓扑校验无环。"
            "edge_cases 至少含 edge_dag_chain（纯链）和 edge_dag_extra（链+前向边）。"
        ),
    },
    {
        "keywords": (
            "为根", "指向孩子", "父亲指向", "恰有一个父亲", "恰好有一个父亲",
            "没有边指向", "parent", "rooted tree", "u→v", "u → v",
        ),
        "title": "有根有向树",
        "hint": (
            "若输入是从根 R 向外定向的树，生成器须保留父亲指向孩子的方向："
            "unweight::Tree t(n); t.set_is_rooted(true); t.set_root(R); t.set_output_root(false); "
            "t.gen(); 再 cout << t 或按 e.u()→e.v() 打印（边须父→子）。"
            "Chain/Flower 需要方向时同样 set_is_rooted(true)+set_root(R)。"
            "禁止依赖无根 Tree 的随机端点交换（未 set_is_rooted 就 cout << t 易打出指向根的边）。"
            "手写边永远打印「父亲 孩子」。"
            "validator：ensuref(v!=R)；非根 indeg==1；并查集连通（边数=n-1、无自环）。"
        ),
    },
    {
        "keywords": ("树", "tree"),
        "title": "树",
        "hint": (
            "若输入是树（n-1 条边、连通、无环），可用 generator.h："
            "unweight::Tree / Chain（链）/ Flower（菊花）/ FlowerChain / MaxSonTree。"
            "仅当题面为无向树（无根、无父→子方向）时，才可裸写 t.gen(); cout << t；"
            "若输入边明确要求父亲在前、孩子在后，可按「有根有向树」提醒定向："
            "set_is_rooted(true); set_root(R); set_output_root(false); 再 gen()。"
            "自定义顺序用 for (auto &e : t.edges())。"
            "get_edges() / t.shuffle() 不存在，写错会编译失败。"
            "validator：边数=n-1、无自环、无重边、连通、无环；有根时再验无边指向根 + 非根恰一父亲。"
        ),
    },
    {
        "keywords": ("凸包", "convex hull", "convex"),
        "title": "凸包 / 点集几何",
        "hint": (
            "若输入保证是凸多边形，可用 ConvexHull<int>。若任务是求点集凸包，"
            "按题面允许的范围生成内部点、共线点等，validator 只校验输入点的约束。"
        ),
    },
    {
        "keywords": ("基环树", "伪树", "pseudotree", "cactus", "仙人掌"),
        "title": "基环树 / 仙人掌",
        "hint": (
            "若输入保证是基环树或仙人掌，可按确切类型选 unweight::PseudoTree / PseudoInTree / PseudoOutTree / Cactus。"
            "validator 按题意校验环数/块结构。"
        ),
    },
]


def scan_structural_hints(text: str) -> str:
    """扫题面文本，命中特殊结构约束时返回拼好的提醒块；未命中返回空串。

    用于在 runner 拼 task 时追加针对性提醒，避免 Agent 写出「格式合法但语义错误」的数据。
    """
    if not text:
        return ""
    low = text.lower()
    hits = []
    for spec in _STRUCT_CONSTRAINT_HINTS:
        for kw in spec["keywords"]:
            if kw.lower() in low:
                hits.append(spec)
                break
    if not hits:
        return ""
    lines = ["\n\n【结构关键词的构造建议】只有题面明确给出输入保证时，才在所有对应输入及 validator 中落实。"
             "性质若只出现在查询、计数、输出要求或样例中，须保留题面允许的反例。"]
    seen_titles = set()
    for spec in hits:
        if spec["title"] in seen_titles:
            continue
        seen_titles.add(spec["title"])
        lines.append(f"\n● {spec['title']}\n{spec['hint']}")
    return "".join(lines)


def scan_structural_titles(text: str) -> list[str]:
    """返回命中的结构关键词标题，供规划阶段回查题面，去重保序。"""
    if not text:
        return []
    low = text.lower()
    titles = []
    seen = set()
    for spec in _STRUCT_CONSTRAINT_HINTS:
        for kw in spec["keywords"]:
            if kw.lower() in low:
                if spec["title"] not in seen:
                    seen.add(spec["title"])
                    titles.append(spec["title"])
                break
    return titles
