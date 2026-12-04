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
  version_lock: {                    # 层3：引擎版本 + 能力清单
    engine_version, required, capabilities_sha256,
  },
  lineage: {                         # 层4：基因血缘 DAG
    edges: { <source_sha256>: [<gene_sha256>, ...] }
  },
  digest: "<64位完整sha256>",        # 覆盖以上全部四层
}
```

## 血缘 DAG 的 identity-based replay

借鉴 execution lineage 的核心：**identity 变了才重算**。

- 基因 identity = `sha256(source + contract)`（不含证书——证书变化不改基因身份）
- 胶囊封印时把每个基因的 identity 写进血缘边
- 某基因改了 → `capsule_affected(gene_hash)` 列出所有引用它的胶囊 → 只重验这些
- 无关胶囊不动（论文里"无关分支更新 exact-preservation=1.00"的本项目版本）

这解决了之前架构文档里"多个游戏用同一基因怎么分账/怎么联动"的问题：
分账靠 `author_index()`（作者→基因 hash），联动靠 `affected_by()`。

## 验证

`tests/test_capsule.py` 16 条测试：
- 完整 sha256（64位，非12位）、canonical 键序无关
- 血缘反查/上游查询/去重、基因 hash 排除证书
- 真封印（种子基因，fitness 75 / good_challenge）、四层齐全
- 篡改源码/血缘/证书三类都拒收
- 幂等键可复现、边界声明存在、private 可见性

## 使用

```bash
python3 tools/capsule.py seal core.player core.collect core.hud --name my_game
python3 tools/capsule.py verify capsules/my_game.capsule.json
python3 tools/capsule.py affected <gene_sha256>
```

MCP：`capsule_seal` / `capsule_verify` / `capsule_affected`（genes 分组）。

## 边界（必须写清）

1. 胶囊验证只证明**字节未被篡改 + 引擎曾验证过该行为**，不证明游戏有价值、
   安全无害、或适合所有玩家——和 Sigstore/C2PA 一样，"验证通过 ≠ 内容为真"。
2. 能力清单是"协商"不是"兼容层"：不满足直接拒收，不试图让新引擎兼容旧胶囊。
3. 私密胶囊（`visibility=private`）源码仍封在包里（购买者要能玩），
   只是不进公开索引；血缘里仍记作者 hash，不公开也能分账。
4. 正式版前无服务端、无签名密钥体系——内容寻址 + 本地验证足够，
   到需要跨机构可信分发时再叠加 Sigstore（那是 P3 之后的事）。
