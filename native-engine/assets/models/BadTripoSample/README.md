# 坏模型体检样例（测试 fixture，非可用资产）

`bad-tripo.glb` 是**人工构造的反面教材**，模拟 Tripo/Meshy 这类 AI 生成工具
常见的输出缺陷，专门给 `tools/model_doctor.py` / `inspect_model` 做回归测试：

- 5000 单位高的失真尺度（正常场景主体约 1~2 单位）
- Z-up 躺倒（水平跨度 > 高度）
- 全部 primitive 无 `TEXCOORD_0`（UV 缺失 → 引擎贴图退化成单色）
- 无 `NORMAL`（引擎按面法线自动算，显棱）
- 7 个三角形里 1 个共线退化面（14%）
- 未水密的开放边（仅 info，不影响引擎渲染）

**不要把它加进 `scene_model.MODELS` 注册表**——它故意不健康，且没有 LICENSE.txt
（test_assets 会拦截未授权资产）。它只用于验证体检能正确判 `incompatible`。
