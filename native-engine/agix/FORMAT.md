# AGIX 格式规范 v1.0

`.agix` 是 **AGI 执行格式**（AGI e**X**ecution）——给 AI 写、交给引擎编译执行的声明式意图格式。

它不是"JSON 换个后缀"。它有自己的**格式声明**、**版本**、**schema** 和**校验规则**。语法借 JSON（编辑器直接改），但语义和约束由本规范定义——就像 `.gltf` 借 JSON 语法但自己是独立格式。

---

## 1. 格式声明（强制）

每个 `.agix` 文件**顶层必须**有 `agix` 字段，值是版本字符串：

```json
{"agix": "1", "name": "demo", "subject": "eiffel-tower", "intent": {...}}
```

| 值 | 含义 | 结构 |
|---|---|---|
| `"1"` | 单意图 | `subject` + `intent` + 可选 `constraints` |
| `"2"` | 多维 | `base` + `variants` / `timeline` / `graph` / `meta` |

**规则**：
- `save_agix` 保存时自动注入声明——AI 传裸对象也能存，落盘文件必带
- `load_agix` / `validate_agix` 读取时严格校验：缺声明、版本不认识、声明与内容结构冲突，都**明确拒绝**并给出修正建议
- `compile_scene` 直接传对象时按结构自动补声明（兼容内存调用，不要求手写）
- 编译器**按声明路由**版本，不再靠猜结构；声明与结构不符当场报错，不瞎兼容

历史遗留的 `version: 2` 字段由 `agix: "2"` 取代，不再作为路由依据。

---

## 2. v1 schema（单意图）

```json
{
  "agix": "1",
  "name": "night-tower",
  "subject": "eiffel-tower",
  "intent": {
    "mood": "夜景",
    "shot": "特写",
    "height": 33,
    "fill": 0.8
  },
  "constraints": {
    "quality": "draft",
    "frames": 48
  }
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agix` | string | ✅ | 固定 `"1"` |
| `name` | string | 否 | 存档名，省略时取文件名 |
| `subject` | string | ✅ | 模型注册名（如 `eiffel-tower`）或可检索描述；先 `search` 查，别编 |
| `intent.mood` | string | 否 | `night/day/sunset/studio` 或中文 `夜景/白天/黄昏/影棚` |
| `intent.shot` | string | 否 | `hero/closeup/establish/orbit/steady` 或中文 `主角/特写/远景/环绕/稳定` |
| `intent.height` | number | 否 | 主体目标高度 |
| `intent.fill` | number | 否 | 画面占比 0–1 |
| `constraints.quality` | string | 否 | `draft`（48 帧预览）/ `final`（144 帧交付） |
| `constraints.frames` | int | 否 | 显式帧数，覆盖 quality 预设 |

合法别名见 `tools/scene_spec.json`（数据驱动，加词不改代码）。

---

## 3. v2 schema（多维）

```json
{
  "agix": "2",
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

| 结构 | 说明 |
|---|---|
| `base` | 所有变体的共同底子（v1 形状） |
| `variants` + `extends` | 变体继承，深合并（dict 递归、list/scalar 覆盖），子只写差异；检测继承循环 |
| `timeline` | 分镜序列，引用变体，带时长与转场；检测悬空引用 |
| `graph` | 实体（含 `ref` 逻辑别名）、关系、约束。确定性才自动翻译，其余进 `unresolved` 并说明原因 |
| `meta` | 目标/理由/置信度/来源/未知项。原样透传，不参与渲染，让 AI 审计自己的决策 |

---

## 4. 校验规则（错误早暴露）

| 情况 | 结果 |
|---|---|
| 缺 `agix` 声明 | 落盘文件拒绝读取；提示补 `"agix": "1"\|"2"` |
| `agix` 值不认识 | 明确拒绝，列出支持版本 |
| 声明与结构冲突（如声明 `"1"` 却含 `variants`） | 明确拒绝，指出实际结构 |
| 未知 `mood` / `shot` | 编译期拒绝，提示查 vocab |
| 找不到 `subject` | 编译期拒绝，提示先 `search` |
| v2 继承循环 / 悬空变体引用 | 编译期拒绝 |
| `graph` 非确定性约束 | 不报错，标 `unresolved` + 原因，不假装生效 |

编译期体检（`scene_doctor`）在渲染前跑：穿模、埋地、灯失效、出画、面数预算——错误不流到渲染。

---

## 5. 与其它格式的分工

| 格式 | 内容 | 谁写 | 谁读 |
|---|---|---|---|
| `.agix` | 声明式意图（本规范） | AI / 人 | 编译器 + 人 |
| `.json`（`scenes/`） | 编译后的完整引擎场景（67 字段） | 编译器 | Rust 引擎 |

一眼分清"意图"和"产物"。`.agix` 是桥梁：让 AI 说人话，让引擎吃参数，中间由编译器翻译并体检。

---

## 6. 实现入口

- `tools/agix_format.py` —— 格式声明的单一真相源：`validate()` / `ensure()` / `version_of()`
- `tools/scene_spec.py` —— v1 编译器 + `compile_auto()` 按声明路由
- `tools/spec_v2.py` —— v2 多维展开
- `tools/agix_store.py` —— 落盘层，强制格式校验
- `tools/mcp_server.py` —— MCP 工具：`save_agix` / `load_agix` / `list_agix` / `validate_agix` / `compile_scene`
