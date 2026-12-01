# 3D LUT Color Grading

**日期**：2026-11-28
**目标**：对标 UE 的 ColorGradingLUT，补上电影行业标准的"一键调色"能力——AI 可直接生成 `.cube` 文件导入。

## 实现

- **wgpu 3D 纹理**：`Rgba8Unorm`，N³（2~64，内置预设 33³）。数据按 .cube 约定（r 最快、g 次之、b 最慢）写入，与 3D 纹理 x/y/z 对应。
- **采样**：`post.wgsl` 用 `textureSample(lut_tex, linear_sampler, color)`，硬件三线性插值；mixed by `post.lut_intensity`。
- **位置**：在 tonemap + gamma 之后的 display-referred LDR 空间查表（.cube 标准用法），与 ASC CDL 共存（CDL 在 tonemap 前/后由 tone_mapper 分支决定）。
- **零开销默认**：未指定 `lut_file` 时绑 1³ identity dummy 且强制 `intensity=0`（否则白色 dummy 会把画面刷白——踩过的坑）。
- **布局复用**：给 `post_bgl` 加 binding 5（3D texture），所有共用该 layout 的 bg（bright/blur/fxaa）绑同一 dummy，避免新建 pipeline layout。

## Scene 参数

```json
{
  "post": {
    "lut_file": "luts/cool_teal.cube",
    "lut_intensity": 1.0
  }
}
```

`lut_intensity` 为 0~1 混合系数，可叠加多段调色（如 0.5 强度做微妙风格化）。

## 工具链

- `tools/cube_lut.py generate --preset all --size 33`：生成内置预设
- `tools/cube_lut.py validate luts/*.cube`：校验格式/数量/范围
- MCP `generate_lut` 工具（已加入 "look" 能力分组）：AI 生成 LUT 后，用 `patch_scene` 设置 `post.lut_file` 即可

**内置预设**（`luts/*.cube`）：
| 预设 | 风格 |
|---|---|
| `warm_gold` | 暖金：提 R 压 B，暗部偏金，对比 +25% |
| `cool_teal` | 冷蓝青：经典 teal-orange，高光保留暖色 |
| `faded_film` | 褪色电影：抬黑位、降饱和 15%、柔和 S 曲线 |

## 验证

- warm_gold 应用后 98% 像素变化，avg_luma 152→160，dominant 出现暖色 `[160,160,96]`；视觉对比确认整体转暖、无色带
- 无 LUT 时 10 场景基线哈希不变
- 全量回归：Python 133、Rust 50、MCP 工具 51（含 generate_lut）、题库 5/5、文档 2/2、零警告

## 与 UE 的差异

UE 的 ColorGradingLUT 是 **tonemap 一体化**的（`PostProcessCombineLUTs.usf` 把 tonemap + grading 烘进 32³ LUT），我们的是 tonemap 后的独立查表层——好处是可与 ACES/AgX 自由组合、可实时调 intensity；差异是 LUT 的输入范围固定为 display LDR，不能做 HDR 域的色调重映射。
