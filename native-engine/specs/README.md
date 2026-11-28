# specs/ —— 声明式意图存档

这里放 `.spec` 文件：**声明式场景意图**，不是编译后的场景。

- `.spec` = 意图（人/AI 写，短，语义化）
- `scenes/*.json` = 编译产物（编译器写，67 字段，引擎吃）

语法就是 JSON，只是后缀不同。编辑器直接改。

```json
{
  "name": "night-tower",
  "subject": "eiffel-tower",
  "intent": {"mood": "夜景", "shot": "特写", "height": 33},
  "constraints": {"quality": "draft"}
}
```

字段：
- `subject`：模型注册名（如 `eiffel-tower`），或可检索描述（先 `search` 查）
- `intent.mood`：`night/day/sunset/studio` 或中文 `夜景/白天/黄昏/影棚`
- `intent.shot`：`hero/closeup/establish/orbit/steady` 或中文 `主角/特写/远景/环绕/稳定`
- `intent.height`：主体在场景中的目标高度
- `constraints.quality`：`draft`（48 帧预览）/ `final`（144 帧交付）

用法（MCP 工具）：
- `save_spec(name, spec)` —— 保存，保存前校验，坏 spec 被拒
- `load_spec(name)` —— 读取
- `list_specs()` —— 列出全部
- `compile_scene(spec_file=name)` —— 从文件编译
- `compile_scene(spec_file=name, execute=true, deliver='video')` —— 直接出片


## v2：多维 spec（变体 / 分镜 / 场景图 / 推理元数据）

v1 只能表达"一个场景的一个意图"。加 `version: 2` 解锁四个维度——`specs/tower-story.spec` 是完整示例：

```json
{
  "version": 2,
  "name": "tower-story",
  "meta": {
    "goal": "品牌片目标", "source": "需求来源", "confidence": 0.9,
    "rationale": "为什么这么选", "constraints": ["不用付费资产"], "unknowns": ["帧率未定"]
  },
  "base": {
    "subject": "eiffel-tower",
    "intent": {"height": 33, "fill": 0.8},
    "constraints": {"quality": "draft"}
  },
  "variants": {
    "night-hero": {"extends": "base", "intent": {"mood": "夜景", "shot": "主角"}},
    "day-closeup": {"extends": "night-hero", "intent": {"mood": "白天", "shot": "特写"}}
  },
  "timeline": [
    {"variant": "night-hero", "duration": 3.0, "transition": "fade"},
    {"variant": "day-closeup", "duration": 2.5}
  ],
  "graph": {
    "entities": [{"id": "tower", "ref": "subject", "role": "hero"}],
    "relations": [{"type": "supports", "a": "ground", "b": "tower"}],
    "constraints": [{"type": "look_at", "target": "tower"}, {"type": "keep_in_frame"}]
  }
}
```

**五个结构**：
- `base` —— 所有变体的共同底子（v1 形状的 spec）
- `variants` + `extends` —— 变体继承，深合并（dict 递归、list/scalar 覆盖），子只写差异；检测继承循环
- `timeline` —— 分镜序列，引用变体，带时长与转场；检测悬空引用
- `graph` —— 实体（含 `ref` 逻辑别名）、关系、约束。**确定性才自动翻译**（`look_at` 设 target_y、`supports` 做位置校验、`keep_in_frame` 确认已满足），其余进 `unresolved` 并说明原因，不会假装生效
- `meta` —— 目标/理由/置信度/来源/未知项。原样透传，不参与渲染，但让 AI 能审计自己的决策

v1 和 v2 自动识别（按 `version` 或结构），`save_spec`/`validate_spec`/`compile_scene` 都透明支持。

**边界**：`timeline` 目前只产出分镜计划；`execute` 只渲染 `variant` 指定的单个变体（默认第一个），多段合成尚未实现。
