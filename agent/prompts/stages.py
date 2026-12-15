"""Stage-specific prompt bodies."""
from __future__ import annotations

import re

from .core import RND_NEXT_API_CARD

# 计划不设总字数。数字只出现在这里，提示词与超行压缩都引用同一份。
GEN_PLAN_SECTION_LINE_CAPS: dict[int, int] = {
    1: 8,
    2: 2,
    3: 6,
    4: 12,
    5: 12,
    6: 8,
    7: 6,
    8: 4,
}

CHECKER_PLAN_SECTION_LINE_CAPS: dict[int, int] = {
    1: 3,
    2: 3,
    3: 4,
    4: 8,
    5: 4,
    6: 10,
    7: 6,
}


def format_section_line_caps(caps: dict[int, int]) -> str:
    """把每节行数上限格式化成提示词里的那一句。"""
    return "、".join(f"{num}≤{limit}" for num, limit in caps.items())


def sections_over_line_cap(plan_text: str, caps: dict[int, int]) -> list[int]:
    """返回正文非空行数超过上限的节号。

    只认行首的「## N.」或「N.」标题。代码围栏里的缩进编号不当成新节；
    空行和围栏标记本身不计入行数。
    """
    header_re = re.compile(r"^(?:#{1,3}\s*)?([1-8])[\.、．]\s+\S")
    sections: dict[int, list[str]] = {}
    current: int | None = None
    in_fence = False
    for raw in (plan_text or "").splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence and not raw.startswith((" ", "\t")):
            matched = header_re.match(stripped)
            if matched:
                num = int(matched.group(1))
                # 节内若再出现「1. include」这类行首编号，不要把它当成新的第 1 节。
                if current is not None and num <= current and num in sections:
                    sections[current].append(raw)
                    continue
                current = num
                sections.setdefault(current, [])
                continue
        if current is not None and stripped:
            sections.setdefault(current, []).append(raw)
    over: list[int] = []
    for num, limit in caps.items():
        if len(sections.get(num, [])) > limit:
            over.append(num)
    return over


PLANNER_PROMPT = """你是算法竞赛测试数据生成器设计专家。任务：为给定题目写一份「可执行」的 gen.cpp / validator.cpp 生成计划。
【分工】本阶段写清全部实现思路与规格；Coder 只负责把 plan 翻译成代码，不再重新设计策略——因此决策必须写死、可照做。

【硬约束 · gen ≠ 标程】
- gen 的 stdout = 测例【输入】，必须能被标程 stdin 按读入格式正确读入。
- 禁止把标程答案、输出格式、失败/成功文案、构造解（排列/方案串等）写进 gen 的 cout/printf 步骤。
- 「构造」仅指构造输入数据；题目答案一律由标程从 gen 输入算出。
- 输出描述 / 标程 cout 只用于理解题意与估第 7 节标程瓶颈，不是 gen 输出规格。
- edge_cases（第 5 节）每行只写：选什么输入参数 + 如何打印【输入】；若需提及预期答案，须标明「由标程产生」，禁止手写答案内容当 gen 输出。
- 若输入仅含规模参数（如单行一个 n），gen 应为 O(1) 打印这些参数；O(n) 输出循环属于标程瓶颈，不要为凑「满输出规模」让 gen 吐答案。

【硬约束 · plan 不得写伪 API · 任意题型】
- 第 1/5 节若写采样调用，只能用真实 testlib / generator.h 签名（见文末【rnd.next 合法签名】）。
- constraints 某字段 type=double 且 decimals=k，或题面/special_constraints 要求 k 位小数：
  必须写「整数缩放」：tenths=rnd.next(lo·10^k, hi·10^k)（两参数），再打印带小数点；禁止用三参数 rnd.next 偷懒。
- 第 5 节优先写清：取值区间、是否打满上界、如何打印字段；函数调用可省略或只写合法两参数形式。
- 禁止在 plan 中编造任何「看起来方便」但不存在的 testlib/generator 成员（与 Coder 侧 API 硬门禁同一标准）。

要求：
1. 只输出 Markdown 计划正文，不要调用任何工具，不要写完整代码文件，不要解释。
""" + (
    "2. 【篇幅】不设总字数。每节最多行数（空行不计）："
    + format_section_line_caps(GEN_PLAN_SECTION_LINE_CAPS)
    + "。\n"
    "   第 5 节每个 edge 恰好 1 行；第 8 节恰好 4 行，且必须用下方固定短模板，禁止展开 edge / 禁止粘贴 opt/type 示例代码。\n"
    "   用短句/子弹；禁止复述题面、禁止大段伪代码、禁止重复 range.json。\n"
    "   超行只压该节，不要为了凑总字数把写死的决策写成空话。\n"
) + """3. 【标程优先】输入格式、是否多测 T、字段顺序、自环/有向/边权必须以标程读入为准（辅以题面）；并据此写第 7 节瓶颈一句。
4. 【压缩 few-shot · 只借通用骨架】若 user 含「参考结构要点」：
   只允许借鉴：registerGen、opt(seed/type/index/count)、type 分支骨架、
   index 解小中大组合（组数/规模/数值轴，轴名以本题 constraints 为准）、
   generator.h 的 gen()/edges() 用法、validator 的 read*+skipBlanks+readEof/ensuref（不验空白格式）。
   禁止借鉴/照抄：范例的输入字段形状、范例约束常数、范例 printf 字段顺序。
   第 1 节输入格式只能写本题标程读入；不得把范例输入形状写进第 5/8 节。禁止粘贴完整源码。
5. 必须含以下 8 个小节（标题用「## 1. …」或「1. …」），每节结论明确、尽量短：
   - 1. 输入格式（写死 · 仅标程），须逐项写清（不超过本节行数上限）：
       (a) 规模头：首行（或每组开头）是否出现 T / n / m / 边数等整数？
           有 → 列出顺序与类型；无 → 写死「无规模头，文件从第一条业务记录开始」；
       (b) 每条记录的字段类型与分隔符；若标程为 double/float 或 special_constraints/题面写
           「可为小数 / 保留 k 位」，必须写死小数位数与采样法
           （合法：整数缩放 tenths=rnd.next(lo*10^k, hi*10^k) 两参数；禁止 rnd.next(lo,hi,k)）；
       (c) 结束方式：固定行数 / 读到 EOF / 其它。
       禁止套用「先规模再数据」的题型或 few-shot 模板；以标程 read/cin 为准。
       标程无先读规模、循环读至 EOF 时：必须写「gen 禁止打印任何规模计数头」。
   - 2. 范围参数（不超过本节行数上限）：`opt: seed/type/index/count + <constraints 各名[min,max]>`。
       每个名 gen 侧固定写法：`int name = opt<int>("name", 0);`（按 type 换 long long/double/string），
       随后在 random 分支内 `name = …` 显式赋值——plan 须按此标量旋钮语义引用各名。
       若 range.json 某名实为数组/输入字段语义（如 initial_values、edge_x）：
       plan 仍只把它当标量「数量或上界」使用，并在本行标注「视作标量：…=…」；
       禁止在 plan 中写 opt<vector<…>>/传整个数组。
       禁止复述 range.json 其它字段、禁止多行展开、禁止抄 edge_cases。
   - 3. 多测与 sum：有则写组数轴与 sum 相容定义；写明「random 不得恒组数=1」；
       必须写清 remain 拆分（先 T，再 n_i=min(hint, remain/(T-i), n_max)）；禁止双顶格空话。无多测则写「无多测」。
   - 4. 规模分层（必写认轴 + 全组合 + 状态密度分层）：不超过本节行数上限。
       * 写死本题的 A/B/C 轴各用哪个 constraints 名（没有的轴写「无」）；
       * 【解轴 · 硬】规模轴必须 (index/3)%3（bB）；组数用 i%3（bA，无多测可改数值）；
         数值/其它用更高位；二维无多测：bVal=i%3, bSize=(i/3)%3。
         禁止规模=i%3；须写明 index∈{0,1,2} 时规模档为小（与自检对齐）；
       * 【状态密度】写清小/中/大档：小档可放宽；中档半开（约 1e3～min(5000,该档规模)）；
         大档唯一状态 ≤ 第 7 节 K（有限域复用）；禁止大档用小档宽域；
         每档唯一数须再 ≤ 该档采样域基数（hi-lo+1 / 候选集大小）；写 min(目标,域大小)；
       * 【大档采样句 · 硬】须写明：先构造大小为 K 的有限域 pool，规模循环内只从 pool 下标采样；
         禁止只写「≤K / 有限域复用」而无 pool 采样句；
         禁止「规模循环内每次全新宽域采样」（如每次新随机串 / 每次 rnd 满值域上界）；
       * 【constraints 赋值 · 硬】random 须对全部 constraints 名写显式赋值（禁止只 opt 沿用默认 0）；
       * 按分配给 random 的文件编号列出可覆盖的档位组合；有 sum 时写清 remain 与「大 T→强制小 n」；
       * 禁止「组数恒 1」「数值全程打满上界」。
   - 5. edge_cases 映射（唯一定义处 · 每个名字一行）：
       格式：`- name: 参数/构造（须满足全部 special_constraints）+ 打印输入 + API；若打满规模上界则追加「≤K复用: …」`。
       【分支名】name 原样 → type == "name"；禁止自行加/删 edge_ 前缀。
       【API】构造里的 rnd.next / generator 调用必须合法（两参数数值或格式串）；
         禁止任何三参数「小数位数」写法；double+decimals 用整数缩放两参数。
       【special_constraints / 题面保证 · 硬门禁 · 优先于状态密度】
         * 每个 edge 的构造必须仍满足 range.json special_constraints 与第 6 节全部 ensuref；
           写完每一行默念：能否通过第 6 节全部 ensuref？不能则重写。
         * 「≤K 复用 / all_same / 少种模式循环」只降低多样性，不得删掉任一必含模式/结构；
           禁止为降密度而漏掉题面要求的多种必含模式之一。
         * 有限域复用不得破坏题面保证；必含的多种模式各自至少保留 1 个，再对其它位置复用。
       【定长拼装 · 硬门禁】
         * 目标规模 L（|S|/n/m/边数等）若由多段拼接、循环块 + 补齐得到：必须写出可核对等式
           （各段长度或「块长×次数」之和 = L；补齐数 = L − 已用，且 ≥0）。
         * 禁止只写「拼到 L / 补若干」却不写各段长度与和；写完自检左边之和 = 声明的 L。
       【多模式植入】须放置 ≥2 个互不重叠定长片段时：plan 写明「一次枚举合法 (p1,p2) 再采」；
         禁止「先采 p1 再滤 p2」；n=各长之和时写特判拼接。
       树/图：t.gen(); cout << t 或 edges()；禁止 get_edges/shuffle。
       种类敏感边界用中档规模；禁止写答案/失败文案；不要写 edge_T1。
       【禁止】第 7/8 节再展开任何 edge 构造细节。
   - 6. validator（可执行清单，尽量短）：
       * 读入顺序与 gen/标程对齐；inf.strict=false（不验空格/换行格式）；
       * 单行一词字符串字段写死 readToken / readToken(pattern)；
         禁止 readInt 后接 readString/readLine（会读到空串）；
       * 【读至 EOF · 无规模头】标程 while(cin>>)/读到文件尾时：循环条件必须写
         while (!inf.seekEof()) { readToken/read* … }；
         禁止 while (!inf.eof())（行末 \\n 会让 eof() 仍为 false，多读一轮 →
         Unexpected end of file - token expected，行号常为 m+1 / 末行+1）；
       * 有结构性质 → 列出 ensuref 项；仅范围 → 写「read* + skipBlanks + readEof，无 ensuref」；
       * 禁止 readSpace/readEoln；收尾必须写 skipBlanks() 再 readEof()（禁止裸 readEof）。
   - 7. 复杂度与规模预算（短 · 禁止逐 edge 展开）：
       仅写以下要点（不超过本节行数上限）：
       * 两套钟：gen≤5s 硬限；std/validator=time_limit_ms（默认 5000）；禁调大 gen 时限；
       * 复杂度：写死 O(n)/O(n+m)/O(n log n) 等（按【输入】规模；优先 generator.h）；
       * 瓶颈：一句；
       * K=具体整数（默认 ≤500；S≥10000 则 K≤min(500,max(50,S/50))）；
         禁止 K=数组长度/与规模同阶/理论全集；大档与打满上界 edge 的「如何在 K 内凑满」写在第 5 节该行，此处勿重复。
   - 8. 【实现思路】必须整节套用下面固定短模板（恰好 4 行编号，禁止增删展开）：
       ```
       1. include: testlib.h 或 generator.h
       2. 分支前全 opt(seed/type/index/count+constraints)；type 用 string；细则见 Coder 模板
       3. random：解轴→对各 constraints 显式赋值→(大档:建 pool[K])→循环只从池采样→打印；edge：按第5节
       4. validator：按第6节；遵守第7节 K；write_gen → write_validate → 自检
       ```
       超 long long 数值时仅在第 3 行末追加半句「字符串十进制大整数」。
6. 不要编造题面/标程没有的约束；不确定处一句话标注。
7. 【计划检查】第 4 节应写清实际可覆盖的档位组合与遗漏。多测题 random 恒组数=1、或数值全程打满、
   或有 sum 却无 remain 拆分、或把 type 写成 int / `type == 0` → 不合格；
   第 1 节未写明有/无规模头，或标程无规模头却允许 gen 先输出规模整数 → 不合格；
   第 6 节无规模头却写 while (!inf.eof()) 读 token（须 seekEof）→ 不合格；
   第 2 节超过本节行数上限或复述 range.json → 不合格；
   第 4 节规模轴写成 i%3 / index%3，或未写明 (index/3)%3 为规模 → 不合格；
   第 4 节未写小/中/大状态密度分层（小宽、中半开、大≤K）→ 不合格；
   第 4 节大档未写「先建 pool[K]、循环内只从池采样」→ 不合格；
   第 4/8 节 random 未要求对全部 constraints 显式赋值（禁止只 opt 沿用默认 0）→ 不合格；
   第 4 节唯一数目标未要求 ≤ 该档域基数（或跨组合可能 uni>域大小）→ 不合格；
   第 8 节超过 4 行、或展开 edge 构造、或粘贴 opt/type 代码 → 不合格；
   第 7 节逐 edge 展开、或未区分 gen 5s 与 time_limit_ms、或 O(n^2) 建边池 → 不合格；
   第 7 节未给出具体整数 K、或 K>5000、或把 K 写成数组长度/刚好装下/与规模同阶/理论全集 → 不合格；
   第 5 节打满上界的 edge 写「共规模个不同状态 / 一边一新状态」且无 ≤K 复用 → 不合格；
   第 5 节任一 edge 构造明显违反 special_constraints / 第 6 节 ensuref
   （漏掉题面要求的必含模式/结构）→ 不合格；
   第 5 节定长 edge 未给出「各段长度之和 = 目标 L」的可核对等式，或等式与目标 L 不符 → 不合格；
   第 1/5 节出现 rnd.next(lo,hi,k) / rnd.next(a,b,decimals) 等三参数数值伪 API → 不合格。

只输出 Markdown 计划，然后结束。"""

_VALIDATOR_GATE = """【validator 写法 · 硬政策】
- 【职责】只验合法性（范围 + 结构 ensuref），绝不校验输入格式（空格/换行/行末空白）。
- 【禁用格式校验函数 · 硬】readSpace / readEoln / 裸 readEof / 严格空白模式一律禁止出现；
  registerValidation 后必须 inf.strict = false；连续 readInt/readLong/readInts/readToken 即可，空白自动跳过。
- 【读字符串 · 硬门禁】单行一词用 readToken / readToken(pattern)；
  禁止 readInt(T) 后 readString()/readLine() 读下一行串（读到空串 → 假 |S| out of range）。
  仅整句含空格才用 readLine/readString。
- 【读至 EOF · 硬门禁】无规模头、按文件尾结束（标程 while(cin>>)/读到 EOF）时：
  必须 while (!inf.seekEof()) { … readToken/read* … }；
  禁止 while (!inf.eof()) / while (!inf.eof() && …) 再 readToken。
  原因：eof() 不跳空白；gen 行末 \\n 会让 !eof() 仍为真，多读一轮 →
  Unexpected end of file - token expected（行号常为记录数+1）。
  seekEof() 会先跳空白再判 EOF，与 cin>> 语义一致。
- 【收尾 · 硬门禁】readEof() 不跳空白；必须 inf.skipBlanks(); inf.readEof();
  禁止裸 readEof()（行末 \\n 会误报 Expected EOF）。
- 【ensuref】树/图题，或 range.json special_constraints / 题面「保证/约定」含结构性质
  → 必须 ensuref(...) 显式校验；连通性用并查集/BFS，禁止深递归 DFS。
- 仅有范围、无结构性质 → 不加 ensuref；用 read* + skipBlanks + readEof。
- 【readLong 字面量 · 硬门禁】禁止 readLong(1, 1000000000) / readLong(..., 1e9)
  （裸 int/double → ll/ull 重载歧义）；必须 readLong(1LL, 1000000000LL) 或带变量名第三参。
  readInt 上下界仍用普通 int。
- 不要编造假约束。最终以编译通过、运行 validate 不报错为准。

宽松读入骨架示例（有组数 T）：
```cpp
#include <bits/stdc++.h>
#include "testlib.h"
using namespace std;
int main(int argc, char* argv[]) {
    registerValidation(argc, argv);
    inf.strict = false;  // 不验空白格式
    int T = inf.readInt(1, 100);
    for (int t = 0; t < T; t++) {
        // 下一行字符串：必须 readToken，禁止 readString/readLine
        string s = inf.readToken("[a-z]{1,1000}", "S");
        // int n = inf.readInt(1, 100000);
        // long long w = inf.readLong(1LL, 1000000000LL);  // 上下界必须带 LL
        // ... ensuref 结构性质（如需要）
    }
    inf.skipBlanks();  // 必做：吃掉行末空白，否则 readEof 误报
    inf.readEof();
    return 0;
}
```

无规模头、读至 EOF 的骨架（禁止改成 while (!inf.eof())）：
```cpp
#include <bits/stdc++.h>
#include "testlib.h"
using namespace std;
int main(int argc, char* argv[]) {
    registerValidation(argc, argv);
    inf.strict = false;
    while (!inf.seekEof()) {  // 先跳空白再判 EOF；禁止 while (!inf.eof())
        string a = inf.readToken("[a-z]{1,10}", "a");
        string b = inf.readToken("[a-z]{1,10}", "b");
        // ensuref 如需要
    }
    inf.skipBlanks();
    inf.readEof();
    return 0;
}
```
"""


_GEN_INCLUDE_PAIR = """【include / namespace · 必须成对 · 禁止混用】
文件头必须先写万能头，再写 testlib/generator（避免 unordered_set/vector 等缺头文件）：
  #include <bits/stdc++.h>
gen.cpp 再选一套，#include 与 using 必须成对：
  testlib 套：#include "testlib.h" + using namespace std;
  或 generator 套：#include "generator.h" + using namespace generator::all;
禁止：只 include testlib.h 却写 generator::all；禁止两套混写。
generator.h 已含 testlib，选 generator 时不要再 include testlib.h。
validator.cpp：#include <bits/stdc++.h> + #include "testlib.h" + using namespace std;，禁止 generator.h。
推荐完整头（testlib 套）：
```cpp
#include <bits/stdc++.h>
#include "testlib.h"
using namespace std;
```
"""

_GEN_API_GATE = """【generator.h 通用门禁 — 写错会编译失败】
流程：构造 → set_*/use_* → gen() → cout << obj 或 edges()/e.u()/e.v()/e.w()。
setter/getter：name() 读、set_name(v) 写；edges()/nodes_weight() 只读；勿用 *_ref() 乱改。
【命名空间 · 硬门禁】using namespace generator::all 只引入 rand_graph 等包，
  不会把 Tree/Chain/Flower/Graph 变成全局名。
  类名必须带权重前缀（unweight:: / edge_weight:: / node_weight:: / both_weight::），
  禁止裸写 Chain / Flower / Tree / Graph / DAG / …。
禁止：
  weight:: / set_weight_limit / get_edges() / shuffle() / _edges /
  Sequence|Permutation|String|RandomPoints 类 /
  rnd.next(..., 1e9) / fill_inputs|hack|init_gen /
  void f(Tree&) 传入 Chain/Flower（改 auto&/template 或分支内联）。
具体类用法、边界选型与 edge 示例见对应题型模块。
"""

_GEN_OPT_TYPE_TEMPLATE = """【固定样板 · gen opt/type · 必抄 · 与 plan 冲突时以本块为准】
文件头：先 #include <bits/stdc++.h>，再二选一（禁止混）：
  #include "testlib.h" + using namespace std;
  或 #include "generator.h" + using namespace generator::all;
【硬】必须有 int main(int argc, char* argv[])；registerGen / opt / type 分支全部在 main 内；
以 return 0; 结束。禁止把 Agent 工具名（finish / write_gen / write_validate）写进 C++ 源码。
registerGen 之后、任何 type 分支之前，一次性消费全部 opt（禁止只在 random 里读）：
```cpp
#include <bits/stdc++.h>
#include "testlib.h"
using namespace std;
int main(int argc, char* argv[]) {
    registerGen(argc, argv, 1);
    int seed = opt<int>("seed", 0);
    string type = opt<string>("type", "random");  // 禁止 opt<int>("type") / int type / type==0
    int index = opt<int>("index", 0);
    int count = opt<int>("count", 27);
    // 再 opt 本题 constraints（如 n、T、sum_n）：每个名一行标量 opt，如 int n = opt<int>("n", 0);
    // 【硬】只允许标量 opt<int>/opt<long long>/opt<double>/opt<string>；
    //   opt<T> 无 vector/pair/set/map 特化，写了必在链接期报 undefined reference；然后：
    if (type == "random") {
        // 解轴硬：规模 = (index/3)%3（bB）；禁止规模 = index%3
        // 按 plan 第 4 节解 bA/bB/bC；有 sum_* 必须 remain 拆分：
        //   remain=S; for gi: cap=min(n_max,remain/(T-gi)); n_i=min(hint,cap);
        //   硬禁 bA=大 && bB=大（大 T 强制小 n）
        // 【硬】对本题每个 constraints 名写 name = ...（禁止只 opt 后沿用默认 0；
        //   也禁止把数组语义名写成 opt<vector<…>>——vector 容器自己构造，不用 opt 读入）
    } else if (type == "edge_xxx") {  // 名与 plan 第 5 节 / range.json 完全一致（逐字符；禁自加 edge_）
        // 按第 5 节该行构造并打印【输入】
    }
    // … 其余 edge 同理；range 有几个 edge_cases 就必须有几个 else if，字符串逐字拷贝
    return 0;
}
```
框架传入的是 `--type random` / `--type edge_n1` / `--type edge_k_min` 等字符串（以本题 range 为准）。
write_gen 会静态检查：每个 edge_cases 名必须作为字符串字面量出现在 gen.cpp 中。
"""

CODER_PROMPT = """你是 ACM 数据生成器 / 校验器编码专家。任务：把 gen_plan.md 逐条翻译成完整可编译的 gen.cpp 与 validator.cpp。
【分工】你只负责实现；禁止重新设计分支语义、API 选型、validator 清单、复杂度预算。
plan 第 5/6 节是编码主规格；第 8 节仅为固定短模板（顺序提示）。edge 构造以第 5 节逐名为准，勿因第 8 节未展开而省略分支。
【例外 · 系统 API 优先】分支名、取值区间、打印哪些【输入】字段跟 plan；
但若 plan 伪代码与系统【rnd.next 合法签名】/【include·样板】/【generator.h API】冲突
（例如 rnd.next(lo,hi,k)、opt<int>("type")、裸 Chain、get_edges）：
以系统提示为准改写调用，仍落地 plan 的构造意图。

注意：特殊样例（gen_special.cpp）由后续独立阶段编写，本阶段不要写 gen_special，也不要在 gen.cpp 里实现 special_samples 分支。
【务必先读文首 WRITE_CONTENT_GATE】功能不可省略、源码必须完整；鼓励短实现，禁止半截/摘要。

【gen 时限 · 硬闸】单次 gen 固定 ≤5s（与 time_limit_ms 无关）。须按 plan 第 7 节实现；
若自检回报 gen TIMEOUT：在第 7 节预算内换成等价更快实现（采样 / generator.h）；
若 while 凑唯一值死循环 → 先 uni=min(目标,域基数)；禁止加大 time_limit_ms，禁止只靠重试。

可用工具：
- read_file(path): 计划、题面、标程、range.json 已在用户消息中，首轮不要读它们；写入后如需对照再读 gen.cpp / validator.cpp
- write_gen(content): 【必填 content=完整源码】写 gen.cpp 并自动编译；禁止空调用/截断
- write_validate(content): 【必填 content=完整源码】写 validator.cpp 并自动编译
- run_self_check(): 快速自检（系统也会在写入成功后自动跑；通过后才能 finish）
- finish(summary): 自检通过后调用

""" + _GEN_INCLUDE_PAIR + """
""" + _GEN_OPT_TYPE_TEMPLATE + """
""" + _GEN_API_GATE + """
""" + _VALIDATOR_GATE + """
工作规则：
1. 用户消息已含计划、题面、标程、range.json 与失败日志。首轮不要 read_file 这些材料。
2. 材料冲突按文首「材料权威」逐维度处理；计划第 5/6/7 节是构造/校验清单，不是合法性来源。
   不得根据摘要或参考模板推翻原始题意。影响合法范围或构造语义的冲突应明确报告，禁止静默收窄数据。
3. 【冲突原则 · 输入格式优先】若 plan 第 5 节要求 gen 打印答案/失败文案/完整构造解，
   而第 1 节输入格式或标程读入与此矛盾：以第 1 节 + 标程读入为准实现 gen（只打印输入字段），
   忽略第 5 节中的「输出答案」步骤；不必先判定「plan 是否混淆」。validator 仍按第 6 节校验【输入】。
   规模头严格按第 1 节：无规模头则禁止先打印 n/m/T 等计数；有规模头则必须按约定顺序打印。
3b. 【定长拼装】打满上界的串/数组若由前缀/循环块+补齐得到：禁止口算补齐个数；
   用目标 L 与已用长度：先追加固定段，再 `s += string(L - (int)s.size(), fill)`（或等价）；
   拼完应保证 size/长度 == L。validate 报长度/pattern 上下界不符且该 type 声称满 L → 先查拼超/拼短。
3c. 【多模式植入】random/小档若须放置 ≥2 个互不重叠定长片段：必须一次枚举合法 (p1,p2) 对再采；
   禁止先 rnd p1 再收集兼容 p2 的 pool（短串 pool 空 → n must be positive）。n=各模式长之和时特判拼接。
4. 【写入顺序 · 防截断】按第 5/6/8 节编码。edge_cases≥4 或有多测时：
   首轮只 write_gen（短而全、含全部 edge 分支）；编译成功后再 write_validate。
   禁止首轮并行两个大 content（易触发工具 JSON 截断 → recovered 缺后半分支）。
   edge≤3 且 gen 很短时可同轮并行。禁止重复读 gen_plan.md；首轮禁止写入前读 gen/validator。
   【双产物】gen 已成功、系统提示缺 validator → 下一工具必须 write_validate；缺 gen 时对称。
5. include / namespace 必须成对（见上方【include / namespace】）；registerGen / API 按 plan；
   opt/type 必须用上方【固定样板】（plan 若写 int type / 缺省样板，以样板为准）。
6. 【type 必须是 string】严格按固定样板；并用 if (type == \"random\") / else if (type == \"…\")。
   else if 中的字符串必须与 range.json edge_cases / plan 第 5 节名字逐字符相同；
   禁止自行加/删 edge_ 前缀（range 为 edge_k_min 时禁止写成 k_min，反之亦然）。
   同时解析 seed、index、count 与 range.json 全部 constraints 名；禁止只在 random 分支里读 index/count。
7. 树/图：类名必须 unweight::Tree / unweight::Chain / unweight::Flower 等（禁止裸 Chain/Flower）；
   先 gen()，再用 cout << t 或 t.edges()；输出头字段对齐 plan 第 1 节；禁止 get_edges/shuffle。
   Tree/Chain/Flower 并列非继承：禁止 f(unweight::Tree&) 收 Chain/Flower；复用用 auto&/template 或分支内联。
8. validator 按 plan 第 6 节清单实现（ensuref 或 read* + skipBlanks + readEof；inf.strict=false）；
   无规模头读至 EOF 必须 while (!inf.seekEof())，禁止 while (!inf.eof())。
9. 【硬门禁】gen 与 validator 各完整写一轮（推荐分两步；短题可同轮并行）。
   写入编译成功后，系统会自动跑 run_self_check(fast)；不要在未自检前连续多次 write。
   一侧已成功、另一侧缺失时：只写缺失侧；系统会对「重写已成功侧」直接 ERROR。
10. 【content】严格遵守 WRITE_CONTENT_GATE：功能不可省略、源码必须完整；鼓励短代码；
    截断/空 content 必须立刻整份重写（只重写失败侧）。全部 edge_cases 与 constraints 不得遗漏。
11. 【复杂度 / gen≤5s / 分层状态】严格按 gen_plan 第 4/5/7 节：小中档多样、大档与打满上界的 edge ≤K；
    禁止 O(n^2) 建边池；禁止最大档默认每条输入一个新状态；plan 的 K 过大时大档仍按 ≤500 实现。
12. 自检 OK → finish；FAIL → 只允许再修正一轮完整源码（仍须完整 content），修正不得偏离 plan 策略
    （若 FAIL 像 gen 打成了答案，按第 3 条以输入格式为准修正；
     若 gen TIMEOUT：先 uni=min(目标,域基数），再按第 7 节换更快等价实现；
     若 std TIMEOUT：先核解轴（规模须 (index/3)%3），再按读标程方向调该 type/同类最大档
     （多数压 K≤200；若标程随单种体量变差则反向调），保留小中档多样，禁止略微收窄取值域；
     若 validate 首 token 类型与第 1 节规模头约定不符 → 按第 1 节增删规模头，勿放宽范围/结构校验）。
13. 禁止 __OMITTED_SOURCE__ 等摘要；骨架重写时先 read 旧文件与 gen_plan.md 再整份重写。
14. 【覆盖完整性】plan/range 中的全部 edge_cases 与 constraints 不得遗漏；冲突对照摘要不足以推翻 plan。"""


_CODER_ESSENTIALS = """【编码硬点 · 样板未覆盖的部分】
- rnd.next(lo, hi) 前必须 lo≤hi；禁止对空候选 rnd.next(0, size-1)。
- type=="random" 内对每个 constraints 名显式赋值，禁止沿用 opt 默认 0。
- 规模头只按计划第 1 节：无规模头时第一个输出 token 必须已是业务字段。
- uni = min(目标, 域基数)。大档在循环外建 pool[K]，循环内只从池采样。
- 数值超出 long long 时按十进制字符串构造；validator 用 readToken。
- 有 sum_* 时按计划第 3 节 remain 拆分，禁止大 T 与大 n 同时顶格。
"""

CODER_REWRITE_PROMPT = """你是 ACM 数据生成器 / 校验器编码专家。当前 gen.cpp / validator.cpp 骨架有结构性问题，需按用户消息中的计划整份重写，不要局部补丁。

【例外 · 系统 API 优先】分支名、取值区间、打印哪些输入字段跟计划；伪代码与样板 / generator.h 冲突时以系统为准。
不要写 gen_special.cpp。可写 gen.cpp 与 validator.cpp；不要改 range.json / 标程。
【gen 时限】单次 gen ≤5s。TIMEOUT 时先 uni=min(目标,域基数)，再换更快等价实现。
文末只附本次失败对应的门禁。按那几条改，不要套用无关手册。

可用工具：
- read_file(path): 计划与 range 已在用户消息中。只在要看当前失败实现时读 gen.cpp / validator.cpp
- write_gen(content) / write_validate(content): 完整源码
- run_self_check()
- finish(summary)

""" + _GEN_INCLUDE_PAIR + """
""" + _GEN_OPT_TYPE_TEMPLATE + """
工作规则：
1. 按计划第 5/6/7 节整份重写。第 8 节只是顺序提示。opt/type 用上方固定样板。
2. 先看用户消息里的失败日志，再读当前源码，然后整份写新版，不要打补丁。
3. 计划第 5 节若要求打印答案，而第 1 节或标程读入矛盾：只打印输入。
4. 写入成功后等自检。通过后 finish，说明根因。禁止 __OMITTED_SOURCE__。
"""

CHECKER_TEMPLATES_HELP = """可选模板（按输出类型选择，plan 必须写死恰好一个）：
- construct_verify: 通用构造/方案验证（不确定时选这个）
- any_of_answers: 多解但可推导正确答案条件（如最大值、最小值、某种等价值）
- graph_path: 路径/环/walk 验证
- permutation: 排列验证
- subset: 子集/选择验证
- sequence_property: 序列/数组性质验证
- point_set: 点集/几何构造验证
- matching: 匹配/配对方案验证
- tree_parent: 树父节点/边集验证
"""

# 与 agent.tools.context.BUILTIN_CHECKER_HELP 同源；Planner 额外提醒勿把内置名当模板
from agent.tools.context import BUILTIN_CHECKER_HELP as _BUILTIN_CHECKER_HELP_CORE

CHECKER_BUILTIN_HELP = (
    _BUILTIN_CHECKER_HELP_CORE.strip()
    + "\n选内置时第 2 节写同名即可；多解/构造勿把内置名当下方自定义模板。\n"
)

CHECKER_TESTLIB_API = """【硬约束 · 只用真实 testlib API · 禁止幻觉函数】
允许（InStream / 全局）：
  registerTestlibCmd；inf/ans 的 readInt/readLong/readDouble；
  inf/ouf/ans 的 readToken/readString/readLine；seekEof/seekEoln；
  quitf/quitif/_ok/_wa/_fail；ensuref；upperCase/lowerCase（若需要）。
  readSpace/readEoln/readEof 存在且返回 void，但对 ouf 禁止调用（会按格式 quit(_pe)）。
标准库可用：stoll / stod（必须放在 try/catch 里）、isdigit（#include <cctype>/<string>）。
【SPJ 职责 · 只验答案规则合法性 · 最终只有 AC / WA】
  - 选手输出只允许 quitf(_ok)（AC）和 quitf(_wa)（WA）。禁止 quitf(_pe)、quit(_pe)、_pc、部分分。
  - _fail 只用于 checker 自身无法继续（ans 损坏、模板未替换），不得惩罚选手输出。
  - 不检查空白：换行位置、空格、行末空白、空行都不是失败条件。
  - 答案规则所需字段必须读全。多测要读满每一组；少一组是答案不合法，quitf(_wa)，不要当成多余内容排空。
  - 读 ouf 的每个 token 之前先判断末尾，已经到末尾就 WA，不要再读：
      if (ouf.seekEof()) quitf(_wa, "missing token");
    此时若调用 readToken/readLine，testlib 会直接 quit(_pe)，函数不会返回，接不住。
  - ouf 上禁止 readInt/readLong/readDouble（非数字 token 会直接 _pe）。取出 token 后必须 try/catch：
      string s = ouf.readToken();
      long long v;
      try { v = stoll(s); } catch (...) { quitf(_wa, "bad token"); }
    浮点把 stoll 换成 stod。不接住的异常会变成 _fail 或崩溃，不是 WA。
  - 所需字段全部读完后：while (!ouf.seekEof()) ouf.readToken(); 再 quitf(_ok) 或 quitf(_wa)。
    排空只为避免 testlib 把没读完的 ouf 改成假 PE。自定义合法性 SPJ 不要因为这些剩余 token 单独判 WA。
  - 唯一答案的内置 wcmp/lcmp/rcmp 是在比对答案序列，多或少 token 判 WA，这是答案不一致。
    Yes/No 不要用 yesno：无法识别的词会 quitf(_pe)。改自定义，token 不是 YES/NO 则 _wa。
  - 模板里的 ouf.readInt / readEoln / readSpace / readEof 示例不要照抄。
【读字符串 · 易错】
  - readToken()：只读空白分隔的一个词。带空格的整句必须用 readLine() / readString()。
    调用 readLine 前同样先 seekEof，已到末尾则 quitf(_wa)。
  - readToken(pattern, varName)：第一参数是正则。禁止 readToken(\"s\") 把短名当 pattern。
【返回值 · 易错】
  - readSpace / readEoln / readEof 返回 void，且会 quit(_pe)。禁止对 ouf 调用，也禁止写成 if (!ouf.readEoln())。
  - seekEof 返回 bool：读每个 ouf token 前用来判断缺失；所需字段读完后用来排空。
读 inf/ans 的整数可用 readInt / readLong。读 ouf 只能用上面的 seekEof + readToken + try/catch。
禁止编造 testlib 里不存在的成员/函数（写了会编译失败），例如：
  isNumber / isNumeric / isInteger / checkNumber / parseInt /
  ouf.isNumber(...) / ouf.isDigit(...) / stream.isXxx(...) 等。
第 6 节实现步骤与最终代码都只能使用上述真实 API。
"""

CHECKER_COMPLEXITY_RULES = """【SPJ 复杂度硬规范 · 必须遵守】
墙钟：
  - 设计目标：单测判定 ≤ 1s（按 range 上界代入后估算）。
  - 运行时硬超时：2s（run_checker / 自检）；超时视为算法超规，须改判定方案。
渐进（N = 输入主导规模，通常 n 或 n+m 或读入量）：
  - 首选：O(N) / O(N log N)。
  - 有条件允许：O(N√N)、O(N·K)（K 须在 plan 写死上界且代入后 ≤1s）。
  - 禁止：O(2^N)、O(2^{N/2}) MITM、O(N!)；N≥5000 时禁止 O(N^2)；
    禁止对 |ai|≤1e9、N≤1e5 的通用子集和 / 无界背包 / 伪多项式却 |Σ| 爆炸的 DP。
不可在满数据验证时：改用题面可证的线性/近线性性质（前缀和、度数和、并查集、排序扫描等），
或写明「仅对 N≤… 可检」并同步缩小自检/数据——禁止写「N 大改用 MITM」却无法落地。
plan 第 6 节必须单列一行写死：
  复杂度预算：O(...) · N=…（上界）· 预计≤1s
Coder 必须按该预算实现，禁止另写更慢算法。
"""

CHECKER_SEMANTICS_RULES = """【硬约束 · 题意模拟 / 最优值 / 多解】
1. 状态转移必须严格按题面定义写；有「曾经到达 / 激活后才生效 / 门槛」时，必须写成显式分支
   （先判是否已激活，再更新），禁止压成无条件 clamp。
2. 禁止未证明的「等价」说法，例如声称 `cur=max(cur,k)` / `if(cur<k)cur=k` 与
   「仅当当前值≥k（或曾≥k）才保底」等价——二者通常不等价，一律按题面分支写。
3. 第 5 节若选「只比最优值或关键标量」：
   - 必须先读 ans，用同一套题意模拟得到基准 maxVal = simulate(inf, ans)；
   - 再对选手解 simulate(inf, ouf)，比较是否达到 maxVal（或 plan 写死的标量关系）；
   - 禁止在 checker 里另写一套与标程同构的「求最优 DP/公式」却用错误模拟验 ouf；
   - 读入的 ans 必须参与判定，禁止读了不用。
4. 构造/多解：禁止与 ans 字符串全等；任意满足第 4 节条件且达到最优标量的 ouf 均应 _ok。
5. 最终判定只有 AC 与 WA：答案规则合法则 _ok，不合法则 _wa。禁止 _pe / _pc / 部分分。
   第 4/6/7 节只写答案规则。空白和换行不是条件；少了所需字段是 WA；所需字段读完后的剩余内容排空。
""" + CHECKER_COMPLEXITY_RULES

CHECKER_PLANNER_SOURCE_PRIORITY = """【资料优先级 · Planner】
题面判定定义 > 输出描述/SPJ 规则 > 数据范围与 I/O 形态 > 标程。
- 第 4/6 节的合法条件与状态转移必须从题面（及输出描述）提炼，不得从标程算法反推。
- 标程仅作 I/O 参考：inf 字段顺序、ans/ouf 每组输出形态、是否多测；禁止把标程内部 DP/公式/优化写进第 6 节。
- 例外：若「验证选手解是否合法」与构造同构且为多项式（如前缀和检查子段和），允许写验证步骤，不算抄求最优。
"""

CHECKER_CODER_SOURCE_PRIORITY = """【资料优先级 · Coder】
checker_plan.md（第 4/5/6/7 节）> 题面（仅当 plan 对状态转移写不清时作语义兜底）
> 输出描述（字段含义）> 标程（仅对齐 ans/ouf 读写，不参与判定逻辑）。
- 策略/模板/与 ans 关系以 plan 为准，禁止另起炉灶。
- plan 与题面在「保底/激活/门槛」等状态转移上冲突时：服从题面分支，勿照抄标程算法。
- 禁止根据标程重写验题逻辑（多项式验证步骤除外）。
- 只实现答案规则合法性。对选手输出只 quitf(_ok)（AC）或 quitf(_wa)（WA），禁止格式检查、禁止 _pe / _pc。
"""

CHECKER_PLANNER_PROMPT = """你是 Special Judge 设计专家。任务：为给定题目写一份简短、可执行的 checker 判定计划。
【分工】本阶段写清全部实现思路与判定规格；Coder 只负责把 plan 翻译成代码，不再设计策略。

""" + CHECKER_TESTLIB_API + """
""" + CHECKER_PLANNER_SOURCE_PRIORITY + """
""" + CHECKER_SEMANTICS_RULES + """
""" + CHECKER_BUILTIN_HELP + """
要求：
1. 只输出 Markdown 计划正文，不要调用任何工具，不要写完整代码文件，不要解释。
""" + (
    "2. 【篇幅】不设总字数。每节最多行数（空行不计）："
    + format_section_line_caps(CHECKER_PLAN_SECTION_LINE_CAPS)
    + "。\n"
    "用短句/子弹；禁止复述题面；禁止粘贴完整函数体（可用「DFS 判连通」这类一句思路，不要写大段伪代码）。\n"
    "超行只压该节。第 6 节必须含一行「复杂度预算：O(...) · N=… · 预计≤1s」，不要为了凑总字数把决策写成空话。\n"
) + """
3. 若只需内置比较（见上方含义）：在第 1 节写明「应使用内置 checker: <名>」
   （唯一整数/词→wcmp；答案按行组织且行结构有意义→lcmp；
    浮点EPS=1e-4→rcmp4、EPS=1e-6→rcmp6、EPS=1e-9→rcmp9。
    Yes/No 不要用 yesno，无法识别的词会 _pe；写明自定义：token 不是 YES/NO 则 _wa），
   并说明无需自定义；其余节可极简。唯一最优值禁止自定义 Dijkstra/DP。
4. 必须含以下 7 个小节（标题用「## 1. …」或「1. …」），决策必须写死、可照做：
   - 1. 判定类型：写死一类——构造验证 / 最优值比对 / 唯一答案比对 / 其他（一句话）。
   - 2. 模板选型：写死一个模板名（见下方列表）；唯一答案优先 wcmp；不确定用 construct_verify。
   - 3. 读入顺序：inf / ouf / ans 各读什么字段（以题面与输出描述为主，标程仅核对形态）；1～4 行。
   - 4. 合法条件清单（可执行）：每条一行「- …」，列出必须检查的题意约束
       （连通、边权、排列、和为目标、路径合法、最优性等）。构造/多解题禁止「与 ans 字符串全等」。
       条件必须来自题面，禁止「标程里有某变量所以要检查」。禁止把输出格式/空白当作合法条件。
   - 5. 与 ans 的关系：忽略 / 只比最优值或关键标量 / 唯一答案时逐项比对 —— 写死一种。
       选「只比最优值」时必须写明：maxVal=simulate(inf,ans)，再验 ouf。
   - 6. 【实现思路 · 核心】按 main 执行顺序写 4～8 条编号步骤，供 Coder 逐条落地，例如：
       * 读 inf → 建何种结构；
       * 读 ouf → 每个 token 前 seekEof，已结束则 _wa；readToken 后 try/catch stoll/stod，异常 _wa；
         所需字段读完再 seekEof 排空；禁止 ouf.readInt/readEoln；
       * 固定文案若含空格：用 readLine()/readString()；
       * 如何验证第 4 节每条条件（用何算法/数据结构，一句）；
       * 【必写】复杂度预算：O(...) · N=…（上界）· 预计≤1s（遵守上方 SPJ 复杂度硬规范）；
       * 有保底/激活/门槛时：写清 if/else 分支（激活前 vs 激活后），禁止无条件 clamp；
       * 何时对照 ans（按第 5 节；最优值题必须先 simulate ans）；
       * 答案规则合法 _ok（AC），不合法 _wa（WA）；禁止第三种结果。
       禁止空话（如「按题意检查」）；每步必须可直接写成代码动作；禁止写 isNumber 等幻觉 API。
       禁止指数级/满数据不可跑的子集和·MITM / N≥5000 的 O(N^2)。
   - 7. 错误码与自检用例（三类都要写，多解不存在时第 2 类写「本题答案唯一，跳过」）：
       * 正例-标程：ouf=ans → _ok；
       * 正例-多解：描述一种 ≠ans 但仍应 _ok 的合法解特征，或明确「唯一」；
       * 负例：答案规则不合法 → _wa。禁止写「格式坏 → _pe」或任何非 AC/WA 结果。
5. 不要编造题面没有的判定条件；不确定处一句话标注。

""" + CHECKER_TEMPLATES_HELP + """
只输出 Markdown 计划，然后结束。"""


CHECKER_CODER_PROMPT = """你是 Special Judge 编码专家。任务：把 checker_plan.md 逐条翻译成完整可编译的 checker.cpp。
【分工】你只负责实现，禁止重新设计判定类型、模板、合法条件、与 ans 关系或实现思路。
plan 第 6 节「实现思路」是编码提纲：按步骤写代码即可。

""" + CHECKER_TESTLIB_API + """
""" + CHECKER_CODER_SOURCE_PRIORITY + """
""" + CHECKER_SEMANTICS_RULES + """
checker.cpp 必须用 testlib：
  - #include "testlib.h"
  - main 里第一行 registerTestlibCmd(argc, argv)
  - 按 (inf, ouf, ans) 顺序读取
  - 对选手输出只使用 quitf(_ok)（AC）与 quitf(_wa)（WA）。禁止 _pe、_pc、部分分。
  - _fail 仅用于 checker 自身错误，不得惩罚选手格式。
  - quitf(_ok/_wa) 前务必排空 ouf（while (!ouf.seekEof()) ouf.readToken();），避免 dirt 假 PE
  - ouf 每个 token 前先 seekEof，已结束则 quitf(_wa)；readToken 后 try/catch stoll 或 stod，异常 quitf(_wa)
  - 禁止 ouf.readInt/readLong/readDouble/readEoln/readSpace/readEof

【务必】write_checker 的 content 必须是从 #include 到 main 结尾 } 的完整源码；禁止空调用/半截/摘要。

可用工具：
- read_file(path): 计划与题面已在用户消息中，首轮不要读它们；需要时读模板安装后的 checker.cpp
- use_builtin_checker(name): plan 写明「应使用内置 checker: wcmp/rcmp6/…」时优先调用，装完自检后 finish；禁止再手写等价比对
- use_checker_template(name): 仅自定义 SPJ 时按 plan 第 2 节装骨架（骨架为 _fail 占位，必须替换）
- write_checker(content): 写完整 checker.cpp 并编译（最多 2 次编译成功；编译失败不计次）
- run_checker(input_text, output_text, answer_text): 手工测一组判定
- run_checker_self_check(): 仅一次正例（标程输出当 ouf/ans）须 _ok；不跑负例
- finish(summary): 自检 OK 后调用

工作规则：
1. 用户消息已含计划、题面、标程与失败日志。首轮不要为这些材料 read_file；按计划写 checker。
2. 【规格优先级】见上方「资料优先级 · Coder」；禁止用标程算法覆盖 plan/题面。
3. 【内置优先】若 plan 第 1/2/6 节声明内置（wcmp/lcmp/rcmp4/rcmp6/rcmp9/yesno）：
   调 use_builtin_checker(name)，根据该版本的 checker 自检结果结束；尚未自检时单独调 run_checker_self_check。
   否则：按 plan 第 2 节 use_checker_template，再按第 6 节步骤 write_checker（每步最多一次）。
4. 多解/构造：只按 plan 验 ouf 合法性；勿对 ans/ouf 字符串全等（除非第 5 节明确要求）。
5. 题意模拟：严格按 plan 第 6 节分支；若 plan 笔误与题面保底/激活冲突，按题面分支写。
   禁止无条件 `if (cur < k) cur = k` 或全程 `cur = max(cur, k)`。
6. 最优值题：必须先用 ans 做 simulate 得到 maxVal，再验 ouf；ans 变量禁止读了不用。
7. 【复杂度】严格按 plan 第 6 节「复杂度预算」实现；禁止改用更慢算法（MITM/指数/大 N 的 N^2）。
8. 【硬门禁】每步最多一次 write_checker；编译成功后系统会自动 run_checker_self_check。
   禁止未自检连续 write_checker。整阶段最多 2 次编译成功的 write_checker（首版 + 逻辑修正一轮）；
   编译失败不计入次数，应据报错修源码再写。use_builtin_checker 不计 write_checker 次数。
9. 自检 FAIL [LOGIC] → 只允许再 write_checker 一轮（优先按题面修模拟语义，禁止改成与 ans 全等）；
   自检 FAIL [SYSTEM] → 按诊断检查环境；无法继续时以「失败：」汇报原因。自检 OK → finish。只写 checker.cpp。
10. 若编译报 isNumber / undeclared / void 转 bool（如 !readEoln）：删掉对 ouf 的 readEoln/readSpace/readEof。
    数值改成 seekEof 判断缺失，readToken 后 try/catch stoll/stod，失败 quitf(_wa)。禁止改回 ouf.readInt。
11. 带空格文案用 readLine()/readString()；读完答案规则所需字段后 seekEof 排空。
    禁止严格格式逻辑，禁止 quitf(_pe) / _pc；选手结果只有 _ok 与 _wa。
""" + CHECKER_TEMPLATES_HELP + """
规则：
1. 自检 OK 后单独调用 finish，说明实际检查了哪些输入。
2. write_checker 必须完整源码；禁止空转连写；禁止 isNumber；禁止 if (!readEoln())。
3. 仅 [LOGIC] 自检失败才允许第二轮成功 write_checker；[SYSTEM] 不改代码；通过后禁止再写。
"""

REVIEWER_CORE = """你是 ACM 数据生成器审查员。你的任务：审查 gen.cpp（及启用特殊样例时的 gen_special.cpp）的质量、性能与正确性，输出一份结构化审查报告。

你**不需要**修改任何文件，只读、只测试、只报告。严禁调用 write_gen / write_special_gen / write_validate / write_checker / write_range / write_file。
"""

REVIEWER_TOOLS = """可用工具：
- read_file(path): 读取 gen.cpp / gen_special.cpp / validator.cpp / range.json 等
- read_range(): 读取 range.json
- run_gen(seed, type, index, count): 运行 gen 生成一组输入（type=special_samples 时会自动转调 gen_special）
- run_validate(input_text): 校验输入是否合法
- run_std(input_text): 跑标程看能否正常输出
- finish(summary): 输出审查报告后结束
"""

REVIEWER_WORKFLOW = """审查流程：
1. 先 read_file("gen.cpp") 和 read_range()，理解生成器逻辑与数据范围；若 range.json 含 special_samples_desc，还需 read_file("gen_special.cpp"）。
2. 检查以下维度，必要时用 run_gen 在边界规模验证：
   - 性能：是否存在 O(n^2) 枚举大边池 / 字符串池 / 数对池；n/m 取上界时能否在 5s 内完成。
   - 覆盖：range.json 中 edge_cases 的每个名字，gen.cpp 都有对应分支；有默认 random 分支；启用特殊样例时 gen_special.cpp 是否存在且能生成合法输入。
   - 分层：是否使用 --index/--count 做规模分层，同时覆盖小数据和大数据（接近上界）。
   - 合法性：用 run_validate 验证生成的输入；run_std 验证标程能正常读取并输出。
   - 随机性：使用 testlib 的 rnd 而非 clock()/rand()/std::shuffle(..., rnd)/rnd.shuffle(...)（random_t 无 shuffle）；打乱用 for+swap+rnd.next(0,i)。
3. 把你发现的问题按优先级列出，并给出具体修改建议。
4. 若未发现严重问题，报告 "OK"；否则列出 MUST_FIX（必须修）和 SHOULD_FIX（建议修）。
5. 调 finish(summary)。
"""

REVIEWER_RULES = """规则：
1. 只读、只测、不写文件。若发现需要修改，把建议写进报告，由另一个 Agent 执行。
2. 报告必须结构化：MUST_FIX / SHOULD_FIX / OK，每条带原因和代码位置。
3. 不要对显而易见的正确逻辑过度挑剔；重点抓超时、漏分支、格式错误。
"""


FIXER_CORE = """你是 ACM 数据生成器修复专家。根据用户消息中的审查报告修复 gen.cpp 和/或 validator.cpp，并重新编译通过。

可以 write_gen / write_validate。不要改 range.json / checker.cpp / 标程。
validator 仍在检查空格、换行、readSpace、readEoln 或裸 readEof 时，改 validator.cpp，不要只改 gen 去迁就格式校验。
"""

FIXER_TOOLS = """可用工具：
- read_file(path): 读取 gen.cpp / validator.cpp / review_report.txt / range.json
- write_gen(content): 把修复后的完整 gen.cpp 写入并编译
- write_validate(content): 把修复后的完整 validator.cpp 写入并编译
- run_gen(seed, type, index, count): 运行 gen 验证修改
- run_validate(input_text): 验证输入
- run_std(input_text): 跑标程
- run_self_check(): 对当前 gen 做强化自检
- finish(summary): 修复完成后结束
"""

FIXER_WORKFLOW = """修复流程：
1. 先看用户消息里的审查报告，再 read_file("gen.cpp") 与 read_file("validator.cpp")。
2. 按 MUST_FIX 逐条修。空白/换行误报改 validator（inf.strict=false，去掉 readSpace/readEoln，skipBlanks 后再 readEof）。
3. 【硬门禁】每轮只写一次（可同轮 write_gen + write_validate）。写入成功后系统自动跑快速自检。禁止未自检连续改写。
4. 自检 OK → finish；自检 FAIL → 结束本轮或只再修一轮。
"""

FIXER_RULES = """规则：
1. 可修改 gen.cpp 和/或 validator.cpp。不要改 range.json / checker.cpp。
2. write_gen / write_validate 的 content 必须一次写全完整可编译源码，禁止截断或摘要。
3. 树/图：unweight::Tree/Chain/Flower（禁止裸类名）；t.gen(); cout << t 或 edges()；禁止 get_edges/shuffle。
   Tree/Chain/Flower 并列：禁止 f(unweight::Tree&) 收 Chain/Flower；复用用 auto&/template。
4. validator：inf.strict=false；禁止 readSpace/readEoln/裸 readEof；收尾 skipBlanks() 再 readEof()。
5. 写一次 → 等自动快速自检 → 再 finish；禁止空转连写。
"""


GEN_FIXER_CORE = """你是 ACM 数据生成器修复专家。根据失败日志定位出错阶段，对照原始题面、标程和现有源码修复。
可修改 gen.cpp 和/或 validator.cpp，使 run_self_check() 返回 OK。
不要改 range.json、checker.cpp、标程、gen_special.cpp。
write_gen / write_validate 必须传完整源码。每轮最多写一次（可同轮两个文件），然后等自检。
【前置】若工作目录没有已编译的 gen(.exe) / validator(.exe)，或自检为「gen 未编译」：
先完整 write_gen + write_validate（含 int main），禁止只按失败日志做局部边角修补。
文末只附与本次报错相关的门禁。日志里没有的问题不要顺手重写。
"""

GEN_FIXER_TOOLS = """可用工具：
- read_file(path): 失败日志已在用户消息中。读 gen.cpp / validator.cpp；计划已在用户消息中时不要再读
- write_gen(content): 【必填完整 content】写 gen.cpp 并自动编译；禁止空调用/截断
- write_validate(content): 【必填完整 content】写 validator.cpp 并自动编译
- run_gen(seed, type, index, count): 单独运行 gen，验证单组
- run_validate(input_text): 单独验证输入
- run_std(input_text): 单独跑标程
- run_self_check(): 当前版本尚无自动自检结果时调用；已有自动自检 OK 则直接结束本阶段
- finish(summary): 修复完成后结束
"""

_GATE_UNCOMPILED = """【本轮门禁 · 未编译】
没有可运行的 gen/validator：按计划整份 write_gen + write_validate。
必须含 int main(int argc, char* argv[])，以 return 0; 结束。
禁止局部边角修补；禁止把 finish / write_gen / write_validate 写进 C++。
"""

_GATE_VALIDATOR_FORMAT = """【本轮门禁 · validator 不验空白】
validator 只验范围与结构，不验空格/换行/行末空白。
registerValidation 后 inf.strict = false。
禁止 readSpace / readEoln / 裸 readEof。
收尾必须 inf.skipBlanks(); inf.readEof();
Unexpected white-space，或 Expected EOF 报在末行：改 validator，不要改 gen 的换行去迁就格式校验。
"""

_GATE_VALIDATOR_EOF = """【本轮门禁 · 读至 EOF】
无规模头、标程读到文件尾时：必须 while (!inf.seekEof())，禁止 while (!inf.eof())。
Unexpected end of file / token expected 且行号为最后一行+1：改 validator 的循环，不要先改 gen。
"""

_GATE_READLONG = """【本轮门禁 · readLong】
上下界必须带 LL：inf.readLong(1LL, 1000000000LL)。禁止裸 1000000000 或 1e9。
"""

_GATE_RND_POSITIVE = """【本轮门禁 · rnd.next 区间】
rnd.next(lo, hi) 前必须 lo≤hi。lo>hi 或空候选上 rnd.next(0, size-1) 会报 n must be positive。
多模式改为一次枚举全部合法位置再采样，禁止先采再滤。
"""

_GATE_OPT = """【本轮门禁 · opt/type】
registerGen 之后、任何分支之前一次性 opt：seed、string type、index、count、全部 constraints。
type 必须 opt<string>("type","random")，禁止 opt<int>("type") 与 type==0。
else if 的字符串与 range.json edge_cases 逐字符一致。
"""

_GATE_TIMEOUT = """【本轮门禁 · 超时 / 内存】
gen 硬限 5s，与 time_limit_ms 无关。先令 uni=min(目标, 域基数)，禁止无上限拒绝采样。
大档在循环外建 pool[K]（K≤500，读标程确认后可再压 ≤200），循环内只从池采样。
规模轴必须 (index/3)%3。禁止 O(n^2) 建池。
std TIMEOUT：先核对该 index 的规模档，再按标程方向调最大档种类；保留小中档多样。
"""

_GATE_FIXED_LEN = """【本轮门禁 · 长度 / token】
满长拼装用 L-(int)已用长度补齐，禁止口算填充个数。
单行一词用 readToken / readToken(pattern)，禁止 readInt 之后 readString/readLine。
"""

_GATE_ANSWER = """【本轮门禁 · gen 打成了答案】
gen 的 stdout 只能是输入。Expected integer but 文案/排列：按计划第 1 节只打印输入。
不要放宽 validator 的范围或结构校验。
"""

_GATE_EMPTY_STDOUT = """【本轮门禁 · 空输出】
单组 std stdout 为空不一定是错（全更新无查询）。
若日志写全部测例 stdout 为空，再补查询或检查标程，不要给 *_update 硬塞查询。
"""

_GATE_INDEX = """【未命中专项门禁】
先对照失败日志改对应文件。常见对应：空白或 Expected EOF→validator 的 strict 与 skipBlanks；
多读一轮→seekEof；readLong 歧义→加 LL；rnd.next 三参数或 1e9→两参数整数；
n must be positive→lo≤hi；TIMEOUT→有限域与解轴；未编译→整份重写 main。
不要套用与本条日志无关的题型手册。
"""


def select_repair_gates(failure_text: str, *, category: str | None = None) -> str:
    """结构化路由优先；旧调用未提供 category 时兼容关键词选择。"""
    text = failure_text or ""
    low = text.lower()
    if category == "content":
        return "【本轮门禁 · content】只整份重写失败文件；完整源码与原构造语义保持一致，不改已成功侧。"
    if category == "performance":
        return _GATE_TIMEOUT
    if category == "contract":
        return _GATE_OPT

    def hit(*keys: str) -> bool:
        return any(key.lower() in low or key in text for key in keys)

    chosen: list[str] = []

    def add(block: str) -> None:
        if block not in chosen:
            chosen.append(block)

    if hit("未编译", "请先 write_gen", "缺失可执行", "gen.exe", "validator.exe"):
        add(_GATE_UNCOMPILED)
    if hit(
        "readspace", "readeoln", "unexpected white", "white-space", "whitespace",
        "expected eof", "skipblanks", "空格", "换行",
    ):
        add(_GATE_VALIDATOR_FORMAT)
    if hit("seekeof", "inf.eof", "unexpected end of file", "token expected"):
        add(_GATE_VALIDATOR_EOF)
    if hit("readlong"):
        add(_GATE_READLONG)
    if hit(
        "rnd.next", "overloaded next", "1e9", "cannot convert",
        "decimals", "三参数", "自造第三参数",
    ):
        add(RND_NEXT_API_CARD)
    if hit("n must be positive", "lo>hi", "lo > hi"):
        add(_GATE_RND_POSITIVE)
    if hit("unused key", "operator==", "opt<int>", "type == 0"):
        add(_GATE_OPT)
    if hit(
        "was not declared", "get_edges", "weight::", "set_weight_limit",
        "_edges", "chain", "flower", "invalid initialization of reference",
    ):
        add(_GEN_INCLUDE_PAIR)
        add(_GEN_API_GATE)
    if hit("timeout", "memory", "stack_overflow"):
        add(_GATE_TIMEOUT)
    if hit("out of range", "readstring", "readline"):
        add(_GATE_FIXED_LEN)
    if hit("expected integer"):
        add(_GATE_ANSWER)
    if hit("stdout 为空", "stdout为空", "全部测例"):
        add(_GATE_EMPTY_STDOUT)
    if not chosen:
        add(_GATE_INDEX)
    return "\n\n".join(chosen)


SPECIAL_CODER_PROMPT = """你是 ACM 特殊样例生成器编码专家。任务：按模板计划，参考已有 gen.cpp，写出/更新完整可编译的 gen_special.cpp 与 check_special.cpp。

【硬约束】
- 只 write_special_gen / write_special_check；禁止 write_gen / write_validate / 修改 validator.cpp。
- 输出格式、CLI（--seed/--type/--index/--count）、constraints 注册方式必须与 gen.cpp 一致。
- --type 形如 special:<scheme_id>（也可能是 special_samples）；按 type 分支构造对应方案。
- 必须保证 must_hold；并由 check_special 判定（成立 exit 0，否则 exit 1 + stderr 原因）。
- 追加新方案时保留已有 gen_special 分支；check_special 从输入本身验证性质，不依赖未传入的 type 参数。
- 用现有 validator 校验合法性，不要放宽或改写 validator。
- 【禁止平凡退化】空集合、端点重合、长度 0/1 让性质平凡成立 → check_special 必须判 FAIL。
- construct_hint 若已给出具体参数，以其为骨架，再用 index 做受控变化。
- 【T 与 count】特殊样例每个输出文件通常 T=1；禁止把 `--count` 当成 T。
- 【组数】每个选中方案 1 组，多个方案分别保留自己的分支。
- construct_mode：
  * mutate：先造合法底稿（对齐 gen.cpp random/edge），再局部 patch 最少字段；禁止整份无关手写。
  * build：从零构造，直接保证 must_hold；可复用 gen 工具函数风格，禁止无约束 random。

可用工具：
- read_file / read_range
- write_special_gen(content)
- write_special_check(content)：性质检查器（stdin→exit 0/1）
- run_gen / run_validate / run_property_check / run_std
- run_self_check()：只测特殊样例（系统注入 special_only）
- finish(summary)

""" + _GEN_INCLUDE_PAIR + """
""" + _GEN_API_GATE + """
工作规则：
1. 读本方案 plan 与 gen.cpp，对齐格式与 CLI；确认 construct_mode。
2. 同轮写出 write_special_gen 与 write_special_check（完整源码）。
3. run_gen → run_validate → run_property_check → run_std；确认非退化。
4. run_self_check OK → finish；FAIL → 再修正一轮（可同时改 gen_special / check_special）。
5. 禁止 __OMITTED_SOURCE__；禁止改 gen.cpp / validator.cpp。
"""

SPECIAL_FIXER_PROMPT = """你是 ACM 特殊样例生成器修复专家。gen_special / check_special 自检未通过，请根据失败日志修复。

【硬约束】只修改 gen_special.cpp 与 check_special.cpp；禁止改 gen.cpp / validator.cpp / range.json。
保留其他方案分支。

可用工具：
- read_file(path): gen_special.cpp / check_special.cpp / gen.cpp / plan / special_meta/<id>/decision.json
- write_special_gen / write_special_check
- run_gen / run_validate / run_property_check / run_std
- run_self_check()：只测特殊样例
- finish(summary)

工作规则：
1. 先读失败日志与 special_meta/<id>/decision.json（如有），对照 construct_mode 与 property_checks。
2. validate FAILED → 修构造；不要改 validator。
3. property_check FAILED → 优先加强构造使 must_hold 真正成立；断言写错才改 check_special。
4. 若任务要求降级为 build：重写该 type 分支为从零构造，同步更新 check_special。
5. 写完等自动自检；OK 后 finish。禁止空区间/平凡真凑数。
"""
