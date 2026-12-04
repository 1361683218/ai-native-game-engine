# 游戏胶囊与血缘 DAG：LLM 工程机制的落地（P0b）

## 调研来源与落地对照

本次查了 LLM 工程论文与一线实践，只把**能真正落进本项目**的机制写进实现。
每条注明出处，不编造；落不进的说明原因。

| 机制 | 出处 | 本项目落地 | 状态 |
|---|---|---|---|
| 内容寻址用完整 digest，绑定 digest 而非 tag | OCI/cosign、DVC `.dvc/cache/ab/cdef...`（[来源](https://github.com/igounton/sota-skills/raw/refs/heads/main/skills/sota-devsecops/rules/02-provenance-signing.md)、[DVC](https://inferensys.com/glossary/algorithmic-trust-and-authority-signals/data-provenance-verification/data-version-control-dvc)） | `capsule.py` 用完整 sha256（64位）寻址；不用 gene 的 12 位短哈希做地址 | 已实现 |
| 签名覆盖目录中每个文件，改一字节即失败 | OpenSSF model_signing + Sigstore（[PlayCISO 实测](https://playciso.com/blog/sign-ai-model-provenance-attestation-example)） | `verify()` 重算四层 canonical JSON 摘要，篡改源码/血缘/证书都拒收 | 已实现 |
| Execution lineage：节点声明输入、identity 变了才重算下游，无关分支不动 | 《From Agent Loops to Deterministic Graphs》alphaXiv 2605.06365v1 | `Lineage.affected_by(gene_hash)` + `capsule_affected`：基因改了只重验受影响胶囊 | 已实现 |
| PROV-AGENT 四类查询（哪个输入导致产物/下游受影响/错误传播） | PROV-AGENT, arXiv 2508.02866（IEEE eScience 2025） | `Lineage.upstream()` / `affected_by()` / `author_index()` | 已实现（前两类） |
| 幂等键 `hash(run_id, step, tool, args)` 把 at-least-once 升级成 effectively-once | Agent 持久化实践（[来源](https://arganzheng.life/agent-runtime-sessions-persistence-and-durable-execution.html)） | 证书加 `idempotency_key = sha256(source_digest + frames + engine)`，重复体检同键 | 已实现 |
| "验证通过 ≠ 内容为真"的边界声明 | Sigstore/OMS/C2PA 共同声明（[PlayCISO](https://playciso.com/blog/who-can-attest-ai-model)） | `verify()` 返回 `boundary` 字段，明确不证明价值/安全 | 已实现 |
| C2PA `inputTo` ingredient 把 prompt/超参记为配方 | C2PA 2026 白皮书（[PDF](https://c2pa.org/wp-content/uploads/sites/33/2026/07/Use-of-Content-Credentials-to-Identify-Synthetic-and-Non-Synthetic-Content.pdf)） | 暂不实现：本项目 prompt 不随游戏胶囊分发（游戏源码自包含，无生成时 prompt 依赖） | 有依据地不做 |
| SLSA provenance 有效 ≠ 安全（84 个恶意 npm 都带有效 L3 证明） | [sota-devsecops](https://github.com/igounton/sota-skills/raw/refs/heads/main/skills/sota-devsecops/rules/02-provenance-signing.md) | 写进边界声明：证书只证明引擎验过的行为，不证明善意 | 已吸收为原则 |
| 记录式可复现（输入+模型版本+参数+工具结果可回溯），不承诺字节级相同 | Temporal/LangGraph 实践（[AppScale](https://appscale.blog/zh/blog/durable-execution-llm-agents-temporal-langgraph-checkpointing-2026)） | 胶囊存版本锁+能力清单，不承诺跨引擎字节级一致 | 已吸收为设计 |
| 语义版本/能力协商：加载前按消费者声明的能力拒收，不静默降级 | OCI capability negotiation、npm engines 的严格模式 | v10.6：胶囊记录 `dialect` + `capability_tier`，玩家端画像只支持 compatible/core 时拒收 agx-native/extended 胶囊 | 已实现 |
| 目录级签名：清单覆盖每个条目，clone 后逐文件复核（TUF 的 root/manifest 思想简化版） | OpenSSF model_signing、DVC 缓存清单 | v10.10：`community/catalog.json` 带 `catalog_sha256` + 每条完整 digest/gene_hash，`community_verify` 重算拒篡改；git clone 即分发 | 已实现（无密钥，靠哈希） |

## 一个关键判断：什么不该抄

调研里"模型签名 + SLSA + AIBOM"是给**二进制模型权重**用的（防 pickle RCE）。
本项目胶囊里是 **AGX 文本源码**，游戏跑在封闭词汇表 VM 里，没有反序列化执行面。
所以不引入 Sigstore 密钥体系——那是给"下载未知二进制"场景的，
这里用内容哈希 + 引擎重验就够，且更符合"正式版前全开放"的定位。

## 胶囊四层结构

```
capsule = {
  schema: "agx-capsule/1",
  source: "<AGX 源码>",              # 层1：完整 sha256 寻址
  certificate: {                     # 层2：引擎行为证书（gene.certify）
    verified, fitness, verdict, long_run,
    source_sha12,                    # 展示用短哈希
    idempotency_key,                 # 体检幂等键
  },
  version_lock: {                    # 层3：引擎版本 + 能力清单 + 语言契约
    engine_version, required, capabilities_sha256,
    dialect: "compatible" | "agx-native",   # v10.6：封印时从编译后 scene 读
    capability_tier: "core" | "extended",   # 有效层，native 默认 extended
  },
  lineage: {                         # 层4：基因血缘 DAG
    edges: { <source_sha256>: [<gene_sha256>, ...] }
  },
  digest: "<64位完整sha256>",        # 覆盖以上全部四层
}
```

## 方言协商：胶囊加载前的语义门禁

v10.6 之前，胶囊只验字节和引擎能力指纹；但 AGX 后来有了 `dialect agx-native` 和
core/extended 能力层——一个只支持 compatible/core 的瘦玩家端，加载 native/extended
胶囊会产生静默语义偏差。现在把语言契约也封进 `version_lock`：

- 封印时 `language_requirements(source)` 编译源码，从 scene JSON 读 `dialect` 和
  `capability_tier`。compatible 方言不在 scene 记录这两个字段，按 **compatible + core** 默认，
  旧胶囊零回归。
- `verify(capsule, player={...})` 按玩家端画像协商：
  `supported_dialects` / `supported_tiers` 不满足直接拒收，附"升级玩家端或作者收窄重封"建议。
  不填画像默认全支持，完整引擎零回归。
- 篡改 `dialect` 声明本身会被 digest 拒收；即使攻击者重算 digest，
  协商门禁仍会按玩家端画像拒收——两道门独立。
- CLI：`python3 tools/capsule.py verify <path> --player '{"supported_dialects":["compatible"]}'`
- MCP：`capsule_verify(path, player={...})`，AI 加载前就能看到 `language` 协商结果。

这是"兼容=验证，不做兼容层"原则的延伸：**不替玩家端偷偷降级语义**。

## 血缘 DAG 的 identity-based replay

借鉴 execution lineage 的核心：**identity 变了才重算**。

- 基因 identity = `sha256(source + contract)`（不含证书——证书变化不改基因身份）
- 胶囊封印时把每个基因的 identity 写进血缘边
- 某基因改了 → `capsule_affected(gene_hash)` 列出所有引用它的胶囊 → 只重验这些
- 无关胶囊不动（论文里"无关分支更新 exact-preservation=1.00"的本项目版本）

这解决了之前架构文档里"多个游戏用同一基因怎么分账/怎么联动"的问题：
分账靠 `author_index()`（作者→基因 hash），联动靠 `affected_by()`。

## 验证

`tests/test_capsule.py` 23 条测试：
- 完整 sha256（64位，非12位）、canonical 键序无关
- 血缘反查/上游查询/去重、基因 hash 排除证书
- 真封印（种子基因，fitness 75 / good_challenge）、四层齐全
- 篡改源码/血缘/证书三类都拒收
- 幂等键可复现、边界声明存在、private 可见性
- v10.6 协商：语言契约提取、native/extended 拒收、旧胶囊默认兼容零回归、篡改 dialect 双门拒收

## 使用

```bash
python3 tools/capsule.py seal core.player core.collect core.hud --name my_game
python3 tools/capsule.py verify capsules/my_game.capsule.json
# 瘦玩家端：只接受 compatible / core，native 或 extended 胶囊会被拒收
python3 tools/capsule.py verify capsules/my_game.capsule.json \
  --player '{"supported_dialects":["compatible"],"supported_tiers":["core"]}'
python3 tools/capsule.py affected <gene_sha256>
```

MCP：`capsule_seal` / `capsule_verify` / `capsule_affected` / `player_runtime` / `publish_game` / `community`（genes 分组）。

### 社区分发目录（v10.10）

`tools/community.py` 把公开胶囊 + 公共基因聚成内容寻址目录，正式版前用 git + 文件系统分发：

- `build`：`private` 胶囊不收录；胶囊登记重算后的 digest，基因登记 `gene_hash`（source+contract）。
- `catalog_sha256` 只覆盖条目与计数，不含生成时间 → 内容不变哈希稳定、可复现。
- `verify`：重算目录哈希 + 逐条文件内容哈希，**改 source 不改 digest 也拒收**（不只读声明值）。
- `search` / `resolve`：按 tag/provides/fitness/方言/能力层发现，按 name/digest 定位，只返回摘要不泄漏源码。
- `export`：`community/dist/`（清单 + 公开胶囊 + 公共基因 + README）整目录 commit/clone 即分发。
- 边界：目录不重新跑体检、不证明好玩或安全；行为证书来自胶囊第 2 层。

单测：`tests/test_community.py` 9 条（public-only、哈希稳定、目录/胶囊/基因三类篡改拒收、
检索与定位、git 分发一致性、空库零回归）。

P2 发布工位 `tools/publish.py` 把封印、复核、冒烟、发布证书和公开索引收成一个入口：
公开模板进 `capsules/index.json`（只带 digest/证书摘要），私密小巧思不进公开索引但血缘仍可分账。

P1 玩家端瘦运行时 `crates/player-runtime` 用 Rust 复刻同一套验签与协商规则，
再直接跑 AGX VM：玩家端不 spawn Python、不链接创作工具链，长驻逐帧回收日志。

## 边界（必须写清）

1. 胶囊验证只证明**字节未被篡改 + 引擎曾验证过该行为 + 当前玩家端能加载**，
   不证明游戏有价值、安全无害、或适合所有玩家——和 Sigstore/C2PA 一样，
   "验证通过 ≠ 内容为真"。
2. 能力清单是"协商"不是"兼容层"：不满足直接拒收，不试图让新引擎兼容旧胶囊。
3. 私密胶囊（`visibility=private`）源码仍封在包里（购买者要能玩），
   只是不进公开索引；血缘里仍记作者 hash，不公开也能分账。
4. 正式版前无服务端、无签名密钥体系——内容寻址 + 本地验证足够，
   到需要跨机构可信分发时再叠加 Sigstore（那是 P3 之后的事）。
