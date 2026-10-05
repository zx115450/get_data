# 完全独立投稿计划：国际会议 / Workshop / Demo

> 适用路径：无导师、自己选题、自己实验、自己投稿  
> 适合：已毕业、在职、或只想要一篇可公开引用的成果  
> 风险：中稿率偏低；学校/培养环节可能不认  
> 项目：`get_data` —— 面向 ACM/OI 的多 Agent 测例生成系统

---

## 1. 路径定义与边界

### 1.1 什么叫「完全独立」

| 你负责 | 不依赖 |
| --- | --- |
| 研究问题、实验、写作、投稿账号、注册费 | 导师选题、改稿、经费、通讯作者 |
| 作者署名（可仅你一人） | 课题组挂名、学院强制二作 |
| 单位栏可写学校 / 公司 / Independent Researcher | 「必须有导师才能投」的假定 |

### 1.2 明确接受的代价

- 中稿率通常低于有经验导师把关的稿件
- 国内升学、评奖、培养计划可能不计入该成果
- 审稿意见需自己消化；无人帮你做 rebuttal 策略
- 会议注册费、差旅（若线下 Demo）自理

若仍需要「学校盖章认定」，本路径不够；应改走「有单位署名 + 至少形式上知情」或「找通讯老师」。

### 1.3 本路径的成功标准（求职向）

不以「一定中 CCF-A」为唯一目标，而以可写入简历并支撑面试为准：

1. 有一篇英文公开成果（录用 / 正式 Workshop / 带 DOI 的 Demo 摘要均可）
2. 有可复现仓库或演示录像
3. 简历能写清：问题、方法、你的指标、你的贡献

---

## 2. 对外统一口径

**中文一句话：**  
独立实现并评估一套竞赛测例生成多 Agent 系统：LLM 编写生成器与校验器，经分级自检与修复/重写闭环提高端到端成功率。

**English（摘要 / 简历）：**  
Built and evaluated a multi-agent testcase generation system for programming contests: agents write generators and validators under compile–run feedback, staged self-checks, and fix/rewrite loops.

**三个关键词：** `LLM Agents` · `Execution Feedback` · `Automated Test Data Generation`

---

## 3. 投稿目标分层（独立作者优先）

独立作者更适合「系统可演示、实验规模可控」的轨道，而不是一上来冲主会长文。

| 优先级 | 类型 | 为什么适合独立作者 | 你要准备什么 |
| --- | --- | --- | --- |
| P0 | **Demo** | 篇幅短；看现场流程与场景 | 5～10 分钟演示脚本 + 短视频 + 1 页摘要 |
| P1 | **Workshop** | 接收应用/早期结果；周期相对灵活 | 4～8 页：系统 + 小规模表 + 局限 |
| P2 | **Tool / System 短文** | 简历信号最强 | 架构图 + 基线/消融小表 + 可复现附录 |
| P3 | 主会 Full Paper | 独立冲中概率低；有余力再试 | 更大题集、完整消融、相关工作扎实 |

选会时按 CFP 检索关键词（每年会名与截止日会变，以官网为准）：

- software engineering + AI / LLM
- LLM agents / tool-using agents
- automated testing / test generation
- computing education / programming pedagogy（场景向 Workshop）

投稿前自行核对：是否在你关心的 CCF / 其它目录中；独立求职可不强绑 CCF 字母，但若将来要国内认定再补投对口会。

---

## 4. 最小可行成果包（MVP）

在第一次投稿前，至少凑齐下面清单。

### 4.1 系统可演示

- [ ] 一条稳定路径：题面 + 标程 → 提交 → 产出 `data.zip`（含 `.in` / `.out`）
- [ ] 能展示一次「自检失败 → Fixer/Rewrite → 再通过」（可用预录 job 日志）
- [ ] 准备 2 道题：一道简单（array/string），一道结构题（tree/graph）
- [ ] 演示环境脚本：Python、g++、`.env` 模板（不含真实 Key）

### 4.2 评测最小集（Demo / Workshop 可先小后大）

| 项目 | Demo 最低 | Tool/System 建议 |
| --- | --- | --- |
| 题量 | 10～20 | 40～80 |
| 基线 | 至少 1 个：单次 prompt 写 gen | + 无反馈多轮；+ 去 Fixer 消融 |
| 主指标 | 端到端成功率 | + 一次 full 通过率、token/耗时、空测例率 |
| 失败分析 | 3～5 类典型错误 | 按题型 × 错误类型交叉表 |

成功判定建议写死（写进论文 Methods）：

1. `gen` / `validator` 编译成功
2. full 自检通过（或你文中定义的等价门禁）
3. 批跑得到非空、可被标程消费的测例包
4. （可选）人工抽检：是否达到「可直接用于练习赛」标准

### 4.3 公开材料

- [ ] 匿名审稿用仓库或补充材料（按 CFP：双盲则去身份信息）
- [ ] `README`：安装、配置、如何复现表中一行实验
- [ ] 录屏 3～5 分钟（Demo 强烈建议）
- [ ] 伦理与数据：题面来源说明；无泄题；无他人 API Key

---

## 5. 论文 / 摘要最小结构

### 5.1 Demo 摘要（常见 1～2 页）

1. Problem：人工造数贵；裸 LLM 不可靠
2. System：多 Agent 流水线 + 执行反馈（一张总图）
3. Demo scenario：观众现场或录像看到的步骤
4. Preliminary results：一张小表或 2～3 个数字
5. Availability：链接 / QR（若允许）

### 5.2 Workshop / Tool 短文

1. Introduction（贡献 ≤ 3 条）
2. Related Work（LLM 测例/代码生成、Agent 带工具、竞赛出题工具）
3. System Design（与仓库 `docs/llm-agent-pipeline.md` 对齐，勿写 UI 当创新）
4. Evaluation（协议、题集、基线、表、失败案例）
5. Limitations（模型版本、题型覆盖、无导师复现成本）
6. Conclusion

**贡献写法示例（可直接改）：**

1. A multi-agent pipeline specializing contest test-data generation with staged self-checks and fix/rewrite
2. Domain gates and knowledge (problem types, few-shot/RAG) that reduce invalid generators before/during execution
3. An empirical study on a curated problem set showing gains over single-shot and no-feedback baselines

---

## 6. 独立作者操作清单

### 6.1 账号与合规

- [ ] 注册会议投稿系统账号（常用 EasyChair / HotCRP / OpenReview）
- [ ] 确认作者身份：Student / Industry / Independent 选项如实填
- [ ] Affiliation：学校全称、公司、或 `Independent Researcher`
- [ ] 通讯作者：你自己；邮箱用长期可联系的地址
- [ ] 阅读并遵守双盲规则（若适用）：正文与仓库不要暴露姓名/学校彩蛋
- [ ] 确认版权与开源协议：录用后 camera-ready、是否允许同步 arXiv

### 6.2 署名建议（完全独立）

| 方案 | 何时用 |
| --- | --- |
| 独作 | 全部工作为你一人；最干净 |
| 你 + 1 名真实贡献者 | 同学协助跑实验/画图且贡献可说明 |
| 禁止 | 无关挂名、买卖署名 |

致谢可写工具与模型提供方；不要虚构基金号。

### 6.3 费用与时间

| 项 | 注意 |
| --- | --- |
| 注册费 | Demo / Workshop 常见数百美元量级；录用后再交 |
| 差旅 | 纯线上 Demo 可省；线下口头/展板另算 |
| LLM API | 评测全量跑题前先估 token 预算 |
| 时间盒 | 建议：8～12 周到首投（见下节） |

---

## 7. 12 周执行计划（首投）

| 周次 | 目标 | 完成标准 |
| --- | --- | --- |
| 1 | 定 claim + 选 2 个候选 CFP | 一页研究问题；截止日写入日历 |
| 2～3 | 冻结演示路径 + 录屏草稿 | 两道题端到端可重复跑通 |
| 4～5 | 建题集 v0 + 评测脚本 | ≥ 10 题；一键出「成功/失败」CSV |
| 6～7 | 跑基线与主系统 | 主表 v1；失败案例 5 个 |
| 8 | 写 Demo 摘要或 Workshop 初稿 | 完整草稿 + 总图 |
| 9 | 自审：相关工作、局限、复现附录 | 按 CFP 模板与页数裁剪 |
| 10 | 投出 P0；同步准备 P1 扩写 | 投稿确认邮件存档 |
| 11～12 | 缓冲：补实验 / 投第二会 | 不把希望压在单次投稿 |

并行建议：录用与否都把系统与评测协议公开（或投稿后放 arXiv，遵守会议政策），求职不等待录用函。

---

## 8. 演示脚本（面试与 Demo 共用）

总时长控制在 5～8 分钟。

1. **30s 背景**：出题人要 gen/validator/测例；纯手写慢，纯 LLM 易挂
2. **60s 架构**：指着流水线图讲 Range → Plan → Coder → self-check → Fixer/Rewrite → pack
3. **3min 现场或录像**：粘贴题面与标程 → 提交 → 日志出现自检 → 下载 zip → 打开一个 `.in`
4. **90s 证据**：展示表格（成功率对比）+ 一个失败类型如何被门禁拦住
5. **30s 收尾**：开源地址、你个人贡献边界、可改进点（诚实加分）

备用：若现场无 API / 无 g++，只播预录视频 + 讲架构，避免冷场。

---

## 9. 简历与面试怎么写

### 9.1 简历条目模板

```text
Independent Research — Multi-Agent Contest Test Data Generation
- Built an LLM agent pipeline (range planning, generator/validator coding, staged self-check, fix/rewrite)
- Evaluated on N problems; improved end-to-end success vs single-shot baseline by X%
- Submitted to [Venue] Demo/Workshop (YYYY); demo video & code: [link]
```

### 9.2 面试可能被问到的点（提前准备）

- 成功如何定义？为何不只看「能编译」？
- Fixer 与 Rewrite 如何分工？TIMEOUT 为何强制 full？
- 与直接 ChatGPT 写 gen 的本质差别是什么？
- 题集是否泄漏训练语料？如何避免过拟合 few-shot？
- 若换模型，结论是否还成立？（写进 Limitations）

---

## 10. 风险登记与缓解

| 风险 | 缓解 |
| --- | --- |
| 独立稿被拒 | 同时准备 Workshop + Demo；拒稿意见改完再投下一 CFP |
| 学校不认 | 求职导向接受；若要认定再补「单位署名 / 备案」路径 |
| 实验费超支 | 先小模型/小题集定协议，再全量；缓存 job 复用 |
| 双盲翻车 | 仓库、截图、致谢、文件元数据去身份 |
| 无法现场 Demo | 官方允许的预录视频 + 本地镜像包 |
| 伦理/版权 | 自建或授权题面；不发布未公开比赛测试数据 |

---

## 11. 与其它路径的关系

| 路径 | 何时切换 |
| --- | --- |
| 完全独立（本文） | 已毕业/在职/只要公开成果 |
| 有单位无深度指导 | 学校要求学生投稿备案或必须写学院署名 |
| 导师通讯 + 你主做 | 要冲更高档主会或需要经费与改稿 |

本文不替代具体 CFP；选定会议后，用该会模板覆盖第 5 节结构与页数。

---

## 12. 首周立刻可做的五件事

1. 写出你的 claim（三句以内）并请一位同行（非导师亦可）挑刺
2. 从现有 `jobs/` 或题库抽出 10 题，定义成功/失败标签表头
3. 录一段 3 分钟端到端视频（可后期配旁白）
4. 列出本季 2 个 Demo/Workshop CFP 的截止日
5. 准备投稿用英文 Title + Abstract 草稿（150～200 words）

**Title 草稿示例：**

> Verified Multi-Agent Test Data Generation for Programming Contests

**Abstract 要点顺序：** problem → approach → system capability → preliminary numbers → demo what attendees will see。

---

## 13. 相关仓库文档

- 流水线与策略：`docs/llm-agent-pipeline.md`
- 工程优化纪要（可作失败案例分析素材）：`docs/2026-08-19-优化纪要.md`
- 使用与架构概览：`README.md`

---

## 14. 一句话提醒

完全独立可以投国际 Demo / Workshop / Tool；胜负手不是「有没有导师」，而是 **可演示系统 + 写死的成功标准 + 至少一张对比表 + 按时投出**。学校认定与中稿率是已知风险，用双轨 CFP 与公开复现材料对冲。
