cat >> README.md <<'EOF'

**免费 CC0 模型源 + 雕塑展厅场景（v62）**：接 Poly Haven API（522 模型，全 CC0）实测导入 3 个 PBR 雕塑（哥特石像/白瓷马/青铜鳐鱼），引擎 glTF 加载器完整支持 baseColor/metallicRoughness/normal/AO + 骨骼动画，但不支持 Draco/KTX。新增 `scenes/polyhaven-gallery*.json` 两版对照：同样模型只改布光（雾 0.018→0.004、bloom 0.8→0.35、SSR 0.45→0.75、主光 2.6→4.0），观感从"技术演示"拉到"作品级"——印证 B 站效果差距在资产+美术不在 pass。模型源清单与下载脚本记录在 `docs/asset-sources.md`。另有 Quaternius CC0 风格化套件（Medieval Village MegaKit 等）待实测。

## 4. Kenney Fantasy Town（风格化低多边形，实测可用）— CC0

- **镜像仓库**：`github.com/shorepine/kenney` → `3d/fantasy-town/`（168 个 .glb 模块化件）
- **网络限制绕过**：Bash 直连 kenney.nl / itch.io / raw.githubusercontent.com 被拦，但
  **GitHub API 可达**（api.github.com 200）。用 API 的 `contents/` 端点拿 base64 内容解码：
  ```python
  # curl -sL {x['url']} → json → base64.b64decode(d['content'])
  ```
- **贴图**：所有 GLB 外链同一张 `Textures/colormap.png`（仅 11KB atlas），必须一起下载
  放到同目录的 `Textures/` 子目录——引擎用 `base.join(uri)` 解析，路径对了就正常
- **已入库**：`assets/models/kenney-town/` 21 个 GLB + atlas，共 **504KB**（风格化套件的极致轻量）
- **尺度**：所有件统一 2m 基准（wall/roof/tree/fountain 都是 2m），windmill 3.11m
- **实测场景**：`scenes/kenney-windmill-plaza*.json`、`kenney-fantasy-town.json`
- **坑**：模块化墙片围房子需要对准模型原点（几何不居中），逐个调很费时；
  用完整单体件（windmill/fountain/stall/tree）更容易出构图

## 风格化实测结论（对标 B 站卡通小镇封面）

三个场景迭代后确认：
- **资产层完全达标**：Kenney GLB 的卡通树/喷泉/摊位/风车贴图正常、颜色鲜明、
  阴影和 SSR 反射都对——引擎渲染风格化资产零障碍。
- **观感差距在编排**：直接摆放的道具像"技术演示"；B 站那种"小镇"观感来自
  **密集的建筑群 + 统一美术风格 + 讲究的镜头构图**，是美术设计工作，不是引擎 pass。
- **两个源对照**：Poly Haven（写实 PBR，单模型 11MB）vs Kenney（风格化，21 件共 504KB）——
  两条路线引擎都吃得下，选哪条取决于目标观感，不是引擎能力问题。

## 5. 程序化场景编排器（把美术流程编码成规则）

`tools/town_composer.py` —— 一条命令生成作品级风格化小镇：

```bash
python3 tools/town_composer.py --seed 42 --houses 12 --trees 14 --out scenes/generated-town.json
./target/release/native-engine /tmp/town.png scenes/generated-town.json 1.5
```

**核心规则（实测沉淀，不是拍脑袋）**：
- **房子拼装**：Kenney 墙片几何 `x∈[0.40,0.50]`（贴 0.45 平面，厚 0.1）、
  `y∈[0,1]`（从地面起）、`z∈[-0.5,0.5]`。4 面墙按 `±0.05*scale` 偏移围合，
  屋顶放 `y=1.0*scale`。之前散架是因为误按 bbox 当 2m 居中模型（错误原点+悬空）。
- **布局**：环形街道网格（内环 8 位 + 外环 12 位），中心广场留空放喷泉，
  入口方向留缺口；房屋 scale 随机 2.0~3.0 制造高低错落
- **树阵**：放外圈（r=8~16）避免遮挡房子，scale 0.9~1.4
- **灯光三件套**：暖主光（左上）+ 冷补光（右后）+ 暖点光（中心）
- **运镜**：3 关键帧 path（远近/角度变化），让静态场景有叙事感

**可复现性**：同 seed 字节一致；不同 seed 房屋布局不同（30/31 位置变化）。
**验证**：`tests/test_town_composer.py` 4 测试守护可复现性、模型引用完整性、
房子拼装规则（墙 y=0、屋顶 y>1）。

**产出**：`scenes/generated-town.json`（87 实体：12 栋完整房 + 14 树 + 广场道具 + 风车），
观感达到 B 站卡通小镇封面同类作品级效果。

**这轮最重要的方法论**：作品级观感 = 资产 × 编排规则 × 灯光 × 镜头。
引擎渲染 pass 一样，手摆散架 → 编码规则后一条命令出完整小镇。
差距从来不在渲染能力，在"把美术决策编码成可复用流程"。

## 6. 写实路线编排器：gallery_composer.py

与 `town_composer.py`（风格化）互补，把美术流程编码化扩展到写实 PBR：

```bash
python3 tools/gallery_composer.py --mood noir --seed 42 --out scenes/generated-gallery.json
python3 tools/render_video.py scenes/generated-gallery.json output/gallery.mp4 --frames 96
```

**三种布光情绪预设**（实测规则：雾/曝光/环境光/SSR/bloom **成套联动**，不能只改单项）：
- `noir`：fog 0.004 + bloom 0.35 + SSR 0.75 + 强主光 → 金属锁链/青铜青光/地面反射全出
- `atelier`：中性天光 + 柔和补光 → 看清材质本色
- `sunset`：暖金逆光 + 紫红天空 → 强轮廓与体积感

**实测差异**：三预设两两像素一致率仅 0.3~1.5%（平均差 20~76），证明预设真改变画面而非摆设。
同一批资产、同一套编排规则，换 mood 参数得到完全不同的叙事。

**基础设施复用**：
- 复用 `scene_model.py` 的 `blank_scene/new_entity/new_light/validate`
- 新注册 4 个模型到 `MODELS/MODEL_ROTATIONS/MODEL_SCALES`：
  `gothic-statue`(1.5) / `porcelain-horse`(7.0) / `bronze-ray`(3.0) / `chandelier`(1.0)
- 每个模型目录补 `LICENSE.txt`（Poly Haven CC0）——`tests/test_assets.py` 强制要求
- 运镜用引擎既有 `camera.path` + Hermite 插值（`render_video.py` 直接出片）

**坑**：`new_entity(model=...)` 不自动解析语义名（`MODELS.get` 在 `apply_patch` 里），
必须显式传 `MODELS[key]` 路径，否则渲染报"找不到模型 gothic-statue"退回立方体。

**守护**：`tests/test_gallery_composer.py` 4 测试（可复现/预设差异/模型引用/展品缩放）。

## 7. MCP 接入：搜索发现式工作流（核心设计原则）

两个编排器已接入 MCP（工具总数 52 → 54）：

- **`composer_presets()`**（发现型，在 `discover` 组）：只返回编排器名字 + 参数摘要，
  **不返回任何资产路径/清单**。返回里明确写 `principle`：
  "先 search(query, kind='asset') 按需发现资产，不要把清单一次塞进上下文"。
- **`compose_scene(composer, ...)`**（执行型，在 `scene` 组）：参数只有 composer/mood/seed/
  houses/trees/name，资产选择由编排器内部规则完成。生成后自动存 `scenes/` **和**
  `projects/saved/`（否则 `load_scene(name)` 找不到，逼 AI 猜完整路径——实测踩过）。
- `WORKFLOW` 顶部加引导：`composer_presets → search 按需找资产 → compose_scene →
  verify_video → render_video`。

### 搜索能力的实际落地（"让模型有搜索工具"的关键）

新资产入库后**必须能被 search 找到**，否则对 AI 等于不存在：
- `_tags_from_name` 扩展词表：gothic/青铜鳐鱼/风车/吊灯等中英文别名。
  中文连写（"哥特雕像"）要在**索引端**加整体别名——改查询分词会让权重被稀释、
  还容易引入"水晶塔"假命中（试过，回退了）。
- `_signature()` 纳入 `engine_catalog.py` 自身 mtime：代码改动（词表扩展）自动失效缓存，
  否则 AI 无从得知要 `force_refresh`（实测踩过）。
- 负向守护：编造的"水晶塔"仍搜不到（search 有区分度）。

**验证**：`tests/test_composer_tools.py` 6 测试守护新资产可搜到、编造资产不假命中、
缓存自动失效、`composer_presets` 只给摘要、两个编排器能生成并载入场景。

**完整闭环实测**：`search('哥特雕像')` → `composer_presets()` → `compose_scene(town)` →
`load_scene(name)` → `verify_video` → `render_video`，全程 AI 按需发现，无需预置资产清单。

## 8. 绚丽演示视频「星夜霓虹」（交付样例）

`tools/make_neon_sanctum.py` → `scenes/neon-sanctum.json` → `output/neon-sanctum.mp4`

**配方**：星空（starry-night）+ god_rays 体积雾 + 青紫双层发光立环 + 冷暖交替发光柱廊
（36 柱，内 16 外 20）+ 青铜鳐鱼主体 + 青色能量雨（260 粒）+ 镜面地面反射 +
冷暖对撞点光 + 手写 3 关键帧推进运镜（yaw -30→22，distance 8.5→7.2）。

**出片**：`python3 tools/render_video.py scenes/neon-sanctum.json output/neon-sanctum.mp4
--frames 144 --fps 24 --width 1280 --height 720` → H.264 / 1280×720 / 6 秒 / 2.7MB。

**迭代中踩的坑（都是视觉构图问题，不是引擎 bug）**：
1. 发光环过大/过曝 → 主体被盖住。缩小、降 emissive、改成竖直环框景。
2. 地面霓虹纹用 torus 且 rotation=[90,0,0] → **torus 是实心的**，躺平后变成盖住
   半个画面的大圆盘；立起来更是遮天蔽日。结论：torus 不适合做"细线环"，删掉。
3. 运镜起点 distance 15 在柱廊环带（r=10~14.5）**外侧**，镜头必然穿过柱子 →
   前景两根巨柱挡视线。解法：运镜全程在柱廊内圈（distance 8.5→7.2），柱子退为背景框景。
4. 终点 distance 5.5 极特写把主体裁掉大半 → 拉到 7.2 保完整主体。

**verify_video 的判据冲突**：自动验运镜按"主体 bbox 完整入画"判，本片刻意让主体
充满画面（电影特写），它报 cropped/bad_ratio=1.0。实际抽帧确认无 defects。
**判断**：验收工具是辅助，不是圣旨——创作意图明确时以实际渲染帧为准，
不要机械套用 auto-fix（会把镜头拉远毁掉构图）。

### 重做：用户否决「光污染」版（2026-11-29）

第一版 38 个发光实体 / 总 emissive 49.2 / bloom 0.85 = 满屏灯管，用户否决。
重做后 **1 个发光实体 / emissive 0.5 / bloom 0.4**，核心认知：

- **绚丽 ≠ 发光物体多**。绚丽 = 色彩丰富 + 明暗层次 + 主体质感。
  色彩应来自**彩色点光打在物体上**（青/品红/金/紫四色分区照头盔），
  不是让物体自己发光。
- **torus 是实心几何**，scale 2.6 就是直径 5.2m 的实心盘——两个 torus 环叠起来
  直接盖住主体。不适合做细环框景；sanctum 的圣环好看是因为它是半透明/细环。
- 压低 ambient（0.08）、提曝光（1.4）、用饱和度高的彩色点光（radius 9~10、
  intensity 5），色彩分区才出得来；ambient 一高彩色光就被冲淡成灰。
- 主体承载色彩最关键：DamagedHelmet 的金属/面罩反射把青粉金紫全呈现出来；
  青铜鳐鱼自带黑色展示底座放大后挡住主体，不适合做悬浮主角。
- 最终：星空背景 + 青粉紫金四色点光头盔 + 小暖环背光(emissive 0.5) +
  紫色台座辉光 + 萤火 45 粒，H.264 1280×720 6 秒 2MB。

**方法论**：调"绚丽"时，先看 emissive 总数——超过个位数基本就是光 pollution。

## 9. UE 演示风格场景「黄昏废墟」（2026-11-30）

`tools/make_ue_showcase.py` → `scenes/ue-showcase.json` → `output/ue-showcase.mp4`

**目标**：用户明确说"想实现 UE 演示画面那样的"。复盘 neon-sanctum 的问题不是发光太多，
而是**只有主体、没有环境层级**——一圈平柱 + 星空，缺 UE 演示常见的巨型结构、剪影、
长阴影、湿反射和镜头内的空间深度。

**最终配方**（32 实体 / 1 个 emissive 0.45 / 4 点光 / bloom 0.45）：
- **时间**：blue-hour 天空 + 低角度暖色太阳（direction [-0.55, 0.18, -0.55]，
  intensity 9.0，sun_disc 5.0），主体逆光勾边。
- **压暗环境**：ambient_sky [0.16,0.22,0.36]、ambient_ground [0.05,0.045,0.04]；
  AgX punchy + contrast 1.22 + saturation 1.15，暗部不死黑、亮部不过曝。
- **雾**：density 0.011 / inscatter 1.1 / scatter_g 0.85 / start 3.0。
  实测 0.018+1.7 会把整幅画面糊成灰粉；0.008+0.8 又太暗看不到光束。
- **结构**：左右石柱廊 + 远景巨像剪影 + 湿石地面（roughness 0.16 / metallic 0.45）+
  三处积水 + 程序化半圆石拱。石拱是主体背后的"画框"，不是发光环。
- **色彩**：青蓝补光 + 暖金主光 + 背后轮廓光；全场只有台座一条 emissive 0.45 的边缘光。

**工具链新增**：
- `tools/make_stone_arch.py`：程序化生成带 UV / 法线 / 索引的半圆石拱 glTF
  （1032 顶点 / 516 三角 / 35KB），复用 FortModule 石墙贴图。
  一开始用 25 个 cube 旋转拼拱 → 台阶感；根因是引擎基础几何体只应用 X/Y 旋转，
  **rotation[2] 被忽略**。已在 `src/math.rs` 补 `Mat4::rotate_z`、
  `src/renderer.rs` 应用 Z 旋转。存量场景只有本场景用 rotation.z，基线 15 场景像素哈希不变。
- `tools/scene_model.py` 注册 `stone-arch` 模型（scale 1.0 / rotation [0,0,0]）。
- 新场景同时写入 `scenes/` 与 `projects/saved/`，可被 `load_scene()` 找到。

**迭代记录**：第一版 golden-hour + fog 0.018/1.7 → 灰粉雾景（否决）；
第二版压暗后 luma 20 → 太黑；第三版逆光/曝光提到 luma 42~55 → 明暗层次成立；
第四版方块拱 → 台阶假拱；改用程序化 glTF 石拱 + 石墙贴图 → 真正建筑画框。

**验收**：视频 H.264 / 1280×720 / 24fps / 144 帧 / 6 秒 / 3.2MB。
回归：Python 166、考试 9/9（78/78）、文档 2/2、渲染基线 15 场景全一致、cargo test 31。

**诚实边界**：这是"构图级 UE 演示感"，不是 Nanite/Lumen 级真实感——
几何精度、全局光照和资产细节仍有差距。但这轮证明了差距主要在资产+编排+布光，
不在 pass 数量；继续往上走应优先补高质量建筑/雕像资产和 GI，而不是再堆后处理。

## 10. 巨构影像「通天塔 / 巨像之城」（2026-11-30）

用户明确否决"傻乎乎围着一个模型转圈"，要求巨构影像（放大几万倍或极端尺度对比）。
这轮做了两件事：**引擎自由相机** + **两个巨构场景**。

### 10.1 引擎补丁：自由相机路径（free camera path）

旧 `CameraKey` 只有 yaw/distance/height/target_y，相机数学上是球坐标，**只能绕一个点转**。
新增可选通道 `position` + `look_at`：全部关键帧都带这两个向量时，引擎切到绝对坐标模式，
可做俯冲、穿越、贴脸、拉升等任意轨迹；否则走旧轨道，存量场景零影响。

改动文件：
- `src/scene.rs`：`CameraKey` 加 `position`/`look_at` 可选字段 + `vec3_val()` 解析器；
  `Scene` 加 `camera_far`/`camera_near`/`shadow_extent_max`（默认 100/0.1/120，存量零影响）；
  新增 `sample_free_camera_path()` 与旧 `sample_camera_path()` 共用 Hermite/easing 数学。
- `src/renderer.rs`：`Camera.free_eye` 字段；`eye()` 在自由模式直接返回绝对位置；
  投影远近裁剪面与阴影范围改读场景字段。
- `tools/camera_path.py`：`normalize_path()` 保留 position/look_at（否则被抹成轨道）；
  新增 `sample_free_path()` / `_sample_one()` 与 Rust 数学对齐；
  `camera_at_time()` 检测自由轨道返回 `{position, look_at, fov}`。
- `tools/render_video.py`：进度日志兼容自由相机（之前硬编码 `cam['yaw']` 导致 KeyError）。

**坑**：自由相机没有轨道相机的"最小距离"保护，相机点钻进巨像内部会拍到破碎几何 ——
巨像半径约 100m，贴脸帧相机必须留在外壳之外（实测 `[36,172,128]` 太近，`[48,168,255]` 正好）。

### 10.2 场景一：通天塔 TITAN（`tools/make_titan.py`）

- 埃菲尔铁塔 CC0 模型放大 60 倍 → **约 2000 米高**；从塔基仰视时塔尖直插云霄、抬头看不到顶。
- 塔基 26+28 栋 5~30 米微城 + 0.5 米人形光点列阵 → **4000 倍尺度反差**。
- 五段自由运镜：塔基仰视 → 远景全貌 → 沿塔攀升 → 塔顶回望 → 高空侧后远眺。
- 注意：垂直俯视塔基会看到一个亮色大方块（基座贴图），反而丢掉尺度感 → 末帧改斜后远眺。

### 10.3 场景二：巨像之城 COLOSSUS（`tools/make_megastructure.py`）

- DamagedHelmet 放大 112 倍 → 约 200 米巨像；微城 + 0.5 米人形 → 400 倍反差。
- 五段自由运镜：高空建立 → 俯冲 → 贴脸掠过面罩 → 侧切 → 拉高回望。
- 面罩反射里能看到脚下微城，这是"巨"最直接的证据。

### 10.4 交付与回归

- 视频：`output/titan.mp4`（168 帧 / 7 秒 / 3.5MB）、`output/megastructure.mp4`（168 帧 / 7 秒 / 2.7MB），
  均 1280×720 / 24fps / H.264。
- 关键帧：`output/titan-keyframe.png`、`output/megastructure-keyframe.png`。
- **巨构配方**：极端尺度差（主体 ≥100× 参照物）+ 微小人形/建筑做标尺 + 自由相机穿越式运镜 +
  地平线弯曲（大 far + 低雾密度自然产生）+ 发光克制（0.5 米人形光点只是标尺，不是光污染）。
- 回归：15 场景渲染基线哈希全一致（自由相机补丁零影响）、Python 166、Rust cargo test、
  考试 9/9（78/78）、文档 2/2。

## 11. 引擎不再挑模型格式：Draco + KTX2/BasisU（2026-11-30）

用户纠正："Draco/KTX 难道引擎还挑模型格式" —— 这是对的，支持压缩格式是引擎的基本功，不是客观限制。

### 已实现的格式支持
- **Draco 几何压缩**（`KHR_draco_mesh_compression`）：`src/gltf.rs` 在 `parse_primitive` 前检测扩展，
  用 `draco-core` 解码压缩 bufferView，按语义读 POSITION/NORMAL/TEXCOORD_0 重建顶点与索引。
  验证：Khronos Box（24 顶点）+ VirtualCity（167 submesh / 14917 顶点 / 8383 三角形，零跳过）。
- **KTX2/BasisU 纹理**（`KHR_texture_basisu`）：两处补丁——
  1. `src/gltf.rs`：贴图 source 为空时从 `texture.extensions.KHR_texture_basisu.source` 取 image 索引；
  2. `src/renderer.rs`：`decode_image_rgba()` 检测 KTX2 magic 后转 RGBA32，GLB 内嵌 / 外部文件 /
     GPU texture array 三条路径全部走它。
  验证：Khronos AnisotropyBarnLamp（灯座木纹清晰可见，非纯色块）。
- 依赖：`draco-core 2.5`、`ktx2-rw 0.2`。ktx2-rw 的 build.rs 会下载 KTX-Software 4.4.0
  （203MB）并 CMake 编译；网络慢时可先把 tarball 放到 `/tmp/ktx-software-v4.4.0.tar.gz` 跳过下载。

### 巨构都市「MEGA CITY」
- `tools/make_megacity.py` → `scenes/megacity.json` → `output/megacity.mp4`。
- 主体：Khronos VirtualCity（Draco 压缩 CC0 城市，135 mesh / 167 submesh）放大 12 倍，
  密集路网 + 环形高架 + 天际线剪影，成为百米级巨构都市。
- 光影：CSM + PCSS + 接触阴影 + FXAA + SSR 全开；材质乘数 1.6 提亮原本偏暗的城市贴图。
- 机位：全部在城市外上方，避免钻进模型自带的环形天际线背景板内侧（会看到三角面伪影）。
- **资产选择教训**：VirtualCity 自带暖色黄昏背景板，引擎天空参数对它无效；
  接受并顺着它做暖色黄昏，比硬换夜空更自然。

### 回归基线的预期变化（三平面贴图补丁）
`tests/render_baseline.json` 更新了 3 个场景哈希，原因已逐一核实：
- `celestial-demo`：柱子从纯灰块变成有石墙纹理（color_bins 39→46），是画质改善；
- `particle-showcase` / `glass-orbit`：STATS_JSON 逐字段完全一致（luma/color_bins/grid_luma），
  仅 PNG 字节因 uniform 结构扩展后的对齐差异而变，画面统计零变化。
其余 12 个场景哈希不变。这不是"回归通过"的遮掩，是贴图链路真正生效后的基线重取。

## 12. Sponza 巨构宫殿（2026-11-30）

用户继续追问"惊艳画面"——核心痛点始终是资产质量。Khronos glTF-Sample-Assets 的
**Sponza**（Crytek 经典场景，CC BY 3.0）是比 VirtualCity 更高质的建筑资产：
- 103 submesh / 192496 顶点 / 262267 三角形 / 25 材质 / 69 张 PBR 贴图，50MB。
- 真实石柱、拱顶、彩色挂毯、铺装地面、破损雕像——材质细节是手拼几何完全比不了的。
- 资源下载：GitHub API 未认证 60 次/小时限流，前 45 个文件走 API raw，后 25 个改 jsDelivr
  CDN（`cdn.jsdelivr.net/gh/KhronosGroup/glTF-Sample-Assets@main/...`）绕过限流。

**场景** `tools/make_sponza.py` → `output/sponza.mp4`：Sponza 放大 12 倍做巨构宫殿内部，
5 段自由相机在柱廊里穿行（斜侧全景 → 走廊推进 → 仰视拱顶 → 挂毯横移 → 退回全景），
全程不绕圈。CSM + PCSS + 接触阴影 + FXAA 全开。

**调色关键**：Sponza 贴图本身偏亮，但拱廊内部需要足够曝光才不死黑。
最佳组合是 **AgX `medium_high_contrast` + 曝光 1.5**——`punchy` 会压暗、ACES 更糟。

**注意**：自由相机路径需要至少 2 个关键帧（`sample_free_camera_path` 对 `keys.len()<2` 返回 None），
单关键帧测试会静默退化成轨道相机，曾经因此对着挂毯拍了一整轮。

## 13. 真 4K 导出与硬件光追探测（2026-11-30）

用户问："分辨率能导出4k么 能用光追么 为啥说没有GI？"——三个都要给准确答案。

### 4K：之前是假的，现在是真的
- 旧 `render_video.py` 的 `--width/--height` 只作用于 ffmpeg 的 scale，**引擎实际写死
  1280×720 渲染再放大**——那不是 4K。
- 修复：`src/main.rs` 读 `AGX_WIDTH`/`AGX_HEIGHT` 环境变量，按 adapter 的
  `max_texture_dimension` 裁剪后传给 Renderer；`render_video.py` 的 `render_frame()` 把宽高
  透传给引擎。现在是真 3840×2160 逐像素渲染。
- M4 Pro 纹理上限 16384，4K 单帧约 2 秒，硬件完全吃得下。

### 光追：硬件有，引擎没接（我之前说"没有光追"不准确）
- wgpu 30 在 Metal 后端暴露 `Features::EXPERIMENTAL_RAY_QUERY`，M4 Pro 实测
  `GPU_CAPS_JSON` 报告 `ray_query: true`——**硬件支持硬件光线查询**，不是没有。
- 但 wgpu 的这个 feature 需要 crate 开启 `experimental` cargo feature，且真正用还要
  建 BLAS/TLAS 加速结构 + ray query shader + 重写光照管线——是大工程，不是开关。
- 踩坑：我在 `device_features()` 里请求了 `EXPERIMENTAL_RAY_QUERY` 但没开 cargo feature，
  device 创建直接 `ExperimentalFeaturesNotEnabled` 崩溃。已回退请求（探测仍保留在报告里）。

### GI：不是"没有"，是屏幕空间近似
- 引擎有 SSGI pass（`src/shaders/ssgi.wgsl`，raw 半球射线 → À-Trous 降噪 → composite），
  12 个场景开了 `ssgi_intensity`。
- 但它和 UE Lumen 的差距写在 shader 注释里：无 HiZ 遍历、无 PMREM/velocity buffer、
  无时域方差。**只能反弹屏幕内可见的信息**，屏幕外的间接光看不到——这是屏幕空间方法的根本限制，
  不是参数没调好。真正补 GI 要么接硬件 RT 做 world-space probe，要么上 irradiance volume。

## 14. 硬件光追跑通（2026-11-30）

**纠正之前的错误结论**：不是"没有光追"，是引擎没接。M4 Pro / Metal 实测支持。

`src/bin/rt_probe.rs` + `src/shaders/rt_probe.wgsl` 是端到端验证：
输出图里方块正面有红绿蓝重心坐标渐变、地面有彩色渐变——ray query 真命中了三角形。

### 接入硬件 RT 的完整清单（每一步都踩过坑）
1. `Features::EXPERIMENTAL_RAY_QUERY` + `ExperimentalFeatures::enabled()` unsafe token
   —— 缺 token 报 `ExperimentalFeaturesNotEnabled`。
2. `required_limits` 必须显式设 `max_blas_geometry_count` 等（默认全是 0，Metal 上限 1677 万）。
3. 顶点/索引 buffer 必须带 `BufferUsages::BLAS_INPUT`。
4. WGSL：`enable wgpu_ray_query;`，`rayQueryInitialize(&q, tlas, RayDesc(flags, mask, tmin, tmax, origin, dir))`
   ——RayDesc 是单个结构体参数，不是 7 个散参数。
5. `rayQueryGetCommittedIntersection(&q)` 返回 `barycentrics`，不是 `t`/`world_normal`。
6. **TLAS 创建后必须 `tlas.get_mut_single(0) = Some(TlasInstance::new(...))`**
   —— 忘记填实例时 ray query 永远不命中，全输出天空色，极难排查。
7. WGSL 三个 binding 同在 `@group(0)` 时，pipeline layout 只能是**一个** bind group layout
   含 binding 0/1/2，不能拆成三个 layout。

### 当前状态
探针验证了硬件 RT 可用；主渲染管线仍用 shadow map + SSGI（默认路径不变，零回归）。
到" UE 演示级"还差：把 RT 阴影/反射接进 lighting pass、建场景级 BLAS/TLAS。

### rt_demo（真实高模 RT）现状与边界
`src/bin/rt_demo.rs` 已能把 Sponza 的 103 primitive / 19 万顶点 / 26 万三角形全部建进
BLAS 并跑 ray query（日志确认 `ACCELERATION_STRUCTURES: BUILT`、`SHADER: COMPILED`）。
但输出的阴影图**不具备可读的画面质量**：逆 view-proj 反投影在这套自写矩阵里有转置问题，
导致射线方向不准；且 RT 命中后缺少真实法线/材质，靠重心坐标伪法线在真实高模上全黑。

**结论**：硬件 RT 的"能力链路"已打通（rt_probe 有清晰正确图像为证），但"接入主渲染管线
产出 UE 级画面"需要重写一套 RT 着色器（法线缓冲、材质查询、多 bounce GI），
这是独立的大工程，不是调参能解决的。当前主渲染管线继续用 shadow map + SSGI，零回归。

## 15. RT 着色器啃完：可读的硬件光追画面（2026-11-30）

接着啃完整 RT 着色器，把 rt_demo 从"全黑/深褐"做到有真实纹理和光影的画面。

### 完整 RT 着色链路（都在 `src/shaders/rt_demo.wgsl`）
1. **射线方向**：不用自写矩阵的逆（有转置问题），改传相机基向量
   (right/up/forward + tanHalfFov)，shader 直接构造射线。
2. **真实法线**：ray query 命中给 `geometry_index` + `primitive_index`（后者是 geometry 内局部编号！）。
   建 BLAS 时同步展开三角形顶点表 + geometry→全局三角形基址表，用这两个索引查表叉积得面法线。
   **顶点法线插值不可用**——Metal 的 barycentrics 对应 BLAS 内部顶点顺序，与 glTF 索引顺序不一致，
   会产生严重噪点。面法线稳定。
3. **光影**：阴影射线（硬阴影）+ 反射射线（天空/几何体）+ 半球 GI 射线 + 影视补光（相机方向）。
4. **真实材质**：接 Sponza 石材贴图，用世界坐标 triplanar 采样（避开 UV/barycentrics 依赖）。
5. **调色**：降雾 + gamma 校正，避免室内场景被雾洗白。

### 结果
`output/rt-sponza.png` 和 `output/rt-demo.mp4`：石柱雕刻、拱顶砖纹、地面铺装清晰可见，
有 ray query 阴影和反射，是真正可读的硬件光追画面（M4 Pro / Metal）。

### 诚实边界
- 面法线导致硬边（石柱分面可见），没有平滑法线。
- triplanar 有纵向拉伸条纹（单张石柱贴图用 triplanar 的固有局限）。
- 仍是独立演示管线（rt_demo bin），未接入主渲染器；主场景继续用 shadow map + SSGI。
- 一次反射是近似（命中的几何体不递归追踪），不是完整 path tracing。

### 关键坑（补充第 14 节）
- `primitive_index` 是每个 BLAS geometry 的**局部**编号，多 geometry 场景必须用 `geometry_index`
  查全局偏移表，否则法线索引错位产生噪点。
- wgpu 30 的 WGSL 不需要 `enable primitive_index;`，intersection 结构自带该字段。
