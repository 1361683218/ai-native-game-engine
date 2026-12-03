# AGX 基因协议 v0.1 —— 社区模板的可验证格式

> 2026-12-03。用户目标：社区生态 / 任何人上传好用的模板 / 正式版前开放仓库 /
> 模块化低耦合 / 让用 AI 的人用 AI 尝试更多组合。

## 零、为什么是"基因"不是"模板市场"

传统模板市场（Asset Store、npm）的三个死穴：

1. **信任靠人**：下载量、星级、作者信誉。新上传的好东西没人敢用。
2. **组合靠人**：下载两个模板，自己改代码适配。AI 用不上——它不知道模板改了哪些变量、依赖哪些实体。
3. **质量靠审**：人工审核慢，且审不了"这个模板在 10000 帧后会不会崩"。

这台引擎有一个别人没有的资产：**VM 是可执行的适应度函数**（MVP-1/2/3 已建成）。
任何一段 AGX 都能被机器客观评分、长跑、反刷分、对抗找漏洞。

所以社区模板不该是"一段代码 + 一段说明"，而是一个**带机器可读契约和行为证书的基因**：

```
基因 = AGX 片段 + 接口契约(requires/provides/forbids) + 行为证书(fitness/行为坐标/长跑/对抗)
```

证书由引擎生成，上传者无法伪造。这直接解决上面三个死穴：
- 信任 → 看证书，不看星级
- 组合 → AI 读契约自动装配，不用人改代码
- 质量 → 引擎自动体检，坏的基因进不了库

## 一、基因格式（schema `agx-gene/1`）

一个基因是一个 JSON 文件，放在 `genes/<作者>/<名字>.gene.json`：

```json
{
  "schema": "agx-gene/1",
  "id": "core.player",
  "name": "WASD 玩家",
  "description": "蓝色方块，WASD 移动，暴露 player 实体和 px/pz 坐标",
  "author": "core",
  "tags": ["player", "input", "movement"],
  "license": "MIT",
  "contract": {
    "provides": {
      "entities": ["player"],
      "vars": ["px", "pz"],
      "events": []
    },
    "requires": {
      "entities": [],
      "vars": [],
      "inputs": ["input_w", "input_a", "input_s", "input_d"]
    },
    "forbids": []
  },
  "source": {
    "scene": "    quality draft\n    height 8",
    "ready": "    add_entity(\"player\", \"cube\", Vector3(0, 0.6, 0), color=Vector3(0.1, 0.3, 0.95))\n    camera.distance = 24\n    camera.height = 18",
    "update": "    persist px = 0\n    persist pz = 0\n    var mx = input_d - input_a\n    var mz = input_s - input_w\n    px = player.position.x + mx * dt * 7\n    pz = player.position.z + mz * dt * 7\n    player.position.x = px\n    player.position.z = pz"
  },
  "certificate": {
    "verified": true,
    "engine_version": "v8.0",
    "compiled": true,
    "fitness": 0.0,
    "long_run": true,
    "verified_at": "..."
  }
}
```

### 契约三种关系

| 关系 | 含义 | 组合器行为 |
|---|---|---|
| `provides` | 我暴露的实体 id / 变量名 / 事件名 | 登记为全局符号，供其他基因 `requires` |
| `requires` | 我依赖的符号 | 必须有别的基因提供，否则组合失败并列出缺失 |
| `forbids` | 我不允许组合中出现的符号 | 别的基因提供它则冲突；自己提供自己禁止是合法的（表示"这块我独占"） |

**这就是"低耦合"的机制**：基因之间只通过符号名交互，谁也不知道对方内部实现。
AI 挑基因时读的是契约（几个词），不是源码（几百行）。

## 二、组合器怎么工作

`tools/gene.py` 的 `compose(ids)` 分四步：

1. **静态契约检查**：收集所有 `provides` → 校验每个 `requires` 被满足 → 校验 `forbids` 无冲突 → 校验 `provides` 无重复占用。
2. **拓扑排序**：若基因 A `requires` 某符号、基因 B `provides` 它，则 B 排在 A 之前。
   AI 不用声明顺序，依赖关系自动决定 `_update` 里的语句顺序。
3. **拼装 AGX**：把各基因的 `scene`/`ready`/`update` 片段合并成一个完整 `.agx`。
4. **证书验证**：`compile_agx` → `playability.evaluate` → `long_run_check`，整合成组合证书。

任一基因拖垮整体（编译失败 / 长跑崩溃 / 反刷分被抓），组合直接拒绝——和 MAP-Elites 
"坏变异不占格"是同一条硬约束。

## 三、和已有体系的关系（不是另起炉灶）

| 已有能力 | 在新体系里的角色 |
|---|---|
| `compile_agx` 封闭词汇表 | 基因的硬语法校验器（GAVEL 里的 Ludii 校验器角色） |
| `playability` fitness / BD | 行为证书的数据源；BD 坐标同时是基因库的检索维度 |
| `long_run_check` / `adversarial_check` | 基因的"10000 帧不崩 + 找不出漏洞"证明 |
| `contract.py` 持久契约 | 基因作者必须遵守的规则（现在写进基因 schema 校验） |
| `map_elites.py` 档案 | 进化搜索；基因池是它的**样本来源**，不是替代品 |
| `mcp_server.py` 工具层 | AI 调 `gene_publish` / `gene_list` / `gene_compose` |

## 四、开源期与商业化边界

### 现在（正式版前）：全开放

- 协议、基因库、验证器、组合器全部开源。
- 公共基因库任何人可上传、可读取、可组合。
- 上传即验证：基因入库前自动跑证书，不合格拒绝。
- 这是生态冷启动阶段——锁住任何东西都是自杀。

### 正式版：不卖基因，卖流通

**关键决策：公共基因永远免费开放。** 商业化不靠"卖模板"（那会杀死组合网络效应），
靠三样基因生态天然产生、且别人抄不走的东西：

1. **算力**：大规模进化搜索（N 代 × M 变体 × 10000 帧 VM）是真实成本，按量收费。
2. **私密空间**：有人不想公开自己的小巧思——付费私有基因库（对应"很多人有很多小巧思"）。
3. **分发**：组合出的游戏一键打包 / 上架 / 跨设备存档。

**作者分账**：基因被组合进达标的游戏时，按贡献度给作者分成。
贡献度 = 证书质量 × 被采用次数 × 存活率（进 MAP-Elites 精英格的比例），全部由引擎数据算出，
不靠人工评审。这是传统模板市场给不出的东西——因为你没有客观适应度函数。

## 五、明确不做

- 不做"人逛街买模板"的 UI 商店——这个库的消费者是 AI，接口是 MCP 工具。
- 不做账号系统 / 支付 / 云端，正式版前全部本地文件 + git。
- 不强制任何人用基因：手写 AGX 照样能跑（延续"可选模板"原则）。
