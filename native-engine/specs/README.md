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
