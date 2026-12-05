//! AGX 语义校验 + 代码生成 —— AST → scene JSON。
//! 压幻觉核心：封闭词汇表、引用检查、拼写建议；错误带行号，不静默忽略。

use serde_json::{json, Value};
use super::parser::{Expr, Stmt, StmtKind};
use super::effects;

#[derive(Clone, Debug)]
pub struct CompileError {
    pub line: usize,
    pub code: String,
    pub msg: String,
    pub next: String,
}

// 封闭词汇表
const MOODS: &[&str] = &["night", "day", "sunset", "studio"];
const SHOTS: &[&str] = &["hero", "closeup", "establish", "orbit", "steady"];
const QUALITIES: &[&str] = &["draft", "final"];

/// 全局对象属性白名单 —— 编译期校验与运行时 VM 校验共用（单一数据源，杜绝两处漂移）
pub(crate) const OBJ_PROPS: &[(&str, &[&str])] = &[
    ("camera", &["distance", "height", "target_y", "target", "fov", "yaw", "path_duration", "path_loop", "motion_blur_dt",
                 "position", "look_at", "far", "near", "shadow_extent"]),  // v1.2 自由相机 + 裁剪面
    ("sky", &["procedural", "time_of_day", "cycle_speed", "cloud_cover", "cloud_speed", "star_intensity", "turbidity"]),
    ("fog", &["density", "color", "height_falloff", "scatter_g", "inscatter", "start", "max_distance", "steps"]),
    ("light", &["direction", "color", "intensity", "sun_disc"]),
    ("post", &["exposure", "bloom_threshold", "bloom_intensity", "particle_intensity", "glass_ior", "glass_dispersion", "glass_blur", "glass_thickness", "ssr_intensity", "ssgi_intensity", "motion_blur_enabled", "motion_blur_intensity", "motion_blur_samples", "pass_order"]),
];

const METHODS: &[&str] = &[
    "add_model", "add_entity", "add_light", "frame_subject", "apply_camera_path",
    "add_particles", "add_component", "random_seed", "state_set",
    "hud_text", "hud_bar", "hud_clear",
];
const SHAPES: &[&str] = &["plane", "cube", "sphere", "cylinder", "cone", "torus"];

/// 引擎真实能力清单 —— 单一数据源，给 AI 自查用（MCP agx_capabilities / 文档自检都读它）。
/// 和校验器共用同一批常量，杜绝"文档说支持但实现不支持"的撒谎。
pub fn capabilities() -> Value {
    let props: Value = OBJ_PROPS.iter().map(|(obj, ps)| (obj.to_string(), json!(*ps))).collect();
    json!({
        "moods": MOODS,
        "shots": SHOTS,
        "qualities": QUALITIES,
        "objects": props,
        "methods": METHODS,
        // 资源效果契约：AI 查能力时就看到"哪些方法只能在 _ready 用"，
        // 不用等编译错误才知道。和编译器共用 effects::effect_of 单一数据源。
        "budget": json!({
            "hard_max_entities": HARD_MAX_ENTITIES,
            "hard_max_particles": HARD_MAX_PARTICLES,
            "syntax": "scene 块写 budget_entities N / budget_particles N（无等号）",
            "rule": "实体/粒子数超预算或硬上限编译期拒绝；for 循环按展开后数量计数",
            "why": "资源池按预算预分配，超了运行时会失败——编译期挡住比长跑崩溃好",
        }),
        // AGX 超集定位：GDScript 语法基底 + AGX 超集保证 + 分层能力。
        // 默认 core 最小面压幻觉；extended 显式声明才开，破坏动词任何层都不存在。
        "capability_tiers": crate::tiers::capability_tiers(),
        // v10.4 lambda 进阶：命名递归 + 块体。AI 查能力时就知道递归有上限、块体是纯计算。
        "lambda": json!({
            "tier": "extended（core 层 E_TIER 拒绝）",
            "expression": "func(x): x * 2",
            "named_recursive": "func fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)",
            "block_body": "func(x):\n    var y = x * 2\n    if y > 10:\n        return y\n    return y + 1",
            "higher_order": "apply / map / filter / reduce，支持 arr.map(func(x): x * 2)",
            "recursion_limit": 24,
            "recursion_rule": "递归深度写在闭包里，超过上限运行时带行号拒绝；不会在长驻进程里无限展开",
            "block_rule": "块体是纯计算：只支持 var/const/局部赋值/if/return/纯调用；禁止写场景属性、容器、循环和持久状态",
            "effect_rule": "_update 里 lambda body 禁止 add_entity 等结构性分配，map/filter 一帧 N 次也挡住",
            "why": "一等函数值让 AGX 有真正的算法表达力，但递归和资源都必须由语言与运行时兜底",
        }),
        // v10.5 解构：parser 降糖成普通 Var/ForEach，执行路径零侵入。
        "destructuring": json!({
            "array": "var a, b = [10, 20]  → a=10, b=20（按下标）",
            "dict": "var a, b = {\"a\": 1, \"b\": 2}  → 按变量名取同名键",
            "for_pairs": "for k, v in [[1,10],[2,20]]:  → 每组取两项",
            "for_dict": "for k, v in dict:  → k=键, v=值",
            "rule": "右侧只求值一次；下标越界/缺键带行号拒绝；只支持两个 for 变量",
            "limits": "暂不支持类型注解混用、persist 解构、for 解构 range()；_ready 场景构建期不支持",
            "why": "降糖到现有 Var/ForEach + 两个纯查询内建，expand/VM/codegen 零侵入，旧语法零回归",
        }),
        // v10.3 方言：GDScript 兼容层变可选。agx-native 强制 contract 块 + 默认 extended。
        "dialects": crate::tiers::dialect_capabilities(),
        "effect_scopes": json!({
            "alloc_only_in_ready": METHODS.iter()
                .filter(|m| effects::effect_of(m) == effects::Effect::Alloc)
                .collect::<Vec<_>>(),
            "io_allowed_in_update": effects::IO_FUNCTIONS,
            "rule": "_update 是稳态作用域，禁止结构性分配(alloc)；瞬态与 IO 合法",
            "why": "alloc 写在 _update 会跨帧单调增长，短评估看不出，长跑必崩",
        }),
        // v9.0 实体生命周期：一等存活状态，替代散落的 y<-50 魔法数字。
        "lifecycle": json!({
            "state_field": "entity.active（编译期默认 true，运行时可读写）",
            "verbs": {
                "kill_entity(id)": "释放实体：active=false + y=-100（渲染兼容）",
                "revive_entity(id)": "复用槽位：active=true + 恢复初始位置",
                "reset_scene()": "作用域边界：所有实体恢复初始快照，清 timers/日志",
                "is_active(id)": "查询存活：返回 1/0，不依赖 y 坐标",
            },
            "rule": "实体数编译期固定，kill 不减实体数只改状态；reset 确定性恢复到 _ready 后的快照",
            "why": "关卡切换要零残留：靠 AI 手搓 hide_all 会漏，作用域重置是编译期可保证的",
            "compat": "count_alive/pool_active 兼容旧游戏：active 缺失时回退 y>=-50 判定",
        }),
        // v1.9: 方法签名（参数顺序/类型/易混提示）——methods 只有名字，AI 自查时
        // 看不到参数顺序。add_light 的 radius/intensity 都是数字，写反不报错，
        // 是最典型的静默错误。签名与校验器共用同一份实现注释，杜绝文档漂移。
        "method_signatures": json!({
            "add_model": {
                "args": ["id: String", "model: String", "height: Number（位置参数）或 target_height=N"],
                "returns": "实体 id（变量）",
                "note": "用 var m = add_model(...) 接返回值；frame_subject(m) 传这个变量"
            },
            "add_entity": {
                "args": ["id: String", "shape: String", "pos: Vector3", "color=Vector3(r,g,b)", "scale=Vector3(s,s,s)"],
                "returns": "无——直接当语句用，编译期 var 只认 add_model",
                "note": "scale 必须是 Vector3 不是标量；id 可用 'e'+str(i)；调用写单行（不支持跨行参数）"
            },
                            "add_light": {
                "args": ["pos: Vector3", "color: Vector3", "radius: Number", "intensity: Number"],
                "returns": "无",
                "note": "注意第3个是 radius、第4个是 intensity——两个都是数字，写反不会报错但光照效果完全不同。推荐 radius=3 / intensity=1；拼错关键字会报 E_ARGS 并给建议。上限 4 盏"
            },
            "frame_subject": {
                "args": ["entity: 实体 id 字符串或 add_model 返回的变量"],
                "returns": "无",
                "note": "参数实际不被读取：取景高度来自 scene 头 height 或 add_model 的 target_height。对 add_entity 必须在 scene 头写 height N，否则跳过取景"
            },
            "add_particles": {
                "args": ["id: String", "pos: Vector3", "count=128", "kind=0", "lifetime/speed/spread/gravity/size/intensity 等全部发射器字段均可关键字覆盖"],
                "returns": "无",
                "note": "count 和 kind 都是数字，写反不报错但效果完全不同——推荐 count=N / kind=N，顺序无关；拼错关键字报 E_ARGS 并给建议。单发射器 ≤1024、全局 ≤4096"
            },
            "apply_camera_path": {
                "args": ["preset: String"],
                "returns": "无",
                "note": "暂不支持——编译器明确拒绝并提示用 MCP 工具，不写假字段"
            }
        }),
        "shapes": SHAPES,
        "math_functions": [
            "sin", "cos", "tan", "sqrt", "abs", "floor", "ceil", "round",
            "rad", "deg", "min", "max", "pow", "pi",
            "v0.4 球面/LOD: atan2(y,x)", "asin", "acos", "log2", "log10", "ln", "exp",
            "clamp(x,lo,hi)", "lerp(a,b,t)", "sign", "hypot(x,y)",
            "f32(x) 模拟 float32 量化（验证原点重定位）",
            "v7.5 物理: overlap(idA,idB) AABB碰撞0/1", "dist(idA,idB) 实体距离",
            "fall_y(y,vy,dt,floor) 重力积分+落地", "landed(y,floor) 是否着地",
            "v7.8 随机: rand()/rand_range(lo,hi)/rand_int(lo,hi)，_ready 里 random_seed(n) 设种子(可复现)",
            "v7.8 批量: move_all(prefix,dx,dy,dz)/hide_all(prefix)/show_all(prefix)/count_alive(prefix,yLine)",
            "v7.9 实体池: pool_spawn(prefix,x,y,z)/pool_free(prefix,i)/pool_clear(prefix)/pool_active(prefix) 真堆叠/增长/刷怪",
            "v8.0 状态机: state_set(name)/state_is(name)/state()/state_time()；_update首帧初始化",
            "v8.0 HUD: hud_text(id,text,x,y)/hud_bar(id,val,max,x,y)/hud_clear()，坐标归一化0..1"
        ],
        "syntax": [
            "scene \"name\":", "func NAME(p1, p2):", "return expr", "var x = expr",
            "persist x = expr（跨帧持久）", "if cond: / elif: / else:", "for i in range(n):", "at seconds:",
            "call \"path.py\"::func", "Vector3(x,y,z)", "[a, b]", "{\"k\": v}", "a[i] / d[\"k\"]",
            "v0.4 运行时容器写入: d[k] = v / d[\"k\"] = v / arr[i] = v（_update 内）",
            "v0.6 复合赋值: x += 1 / x -= 1 / x *= 2 / x /= 2", "v0.6 range(a,b,step)",
            "v0.6 容器方法: arr.append(x) / arr.pop_back() / arr.erase(i) / d.erase(k) / arr.clear()",
            "v0.7: a if cond else b", "v0.7: k in d / x in arr / sub in str",
            "v0.7: str.length/substr/find/contains/upper/lower/split", "v0.7: arr.sum/min/max, d.get(k,default)",
            "v0.8: for x in arr / for k in dict / for c in str", "v0.8: match x: 1: ... 2,3: ... _: ...",
            "v0.8: const NAME = expr / assert(cond) / print(args...)",
            "v0.9: a ** b（幂，右结合）/ & | ^ << >> ~（位运算）/ x &= y 等复合位赋值",
            "v0.9: var x: int = 1 / func f(a: int) -> float:（类型注解容忍，弱类型忽略）",
            "v0.9: signal name / emit(\"name\", payload) / pending(\"name\") / emit_count(\"name\")",
            "v0.9: after(sec) / every(sec) / timer(\"name\", sec) / timer_done(\"name\")",
            "v0.9: match x: 1 when cond: ...（when 守卫）",
            "v0.9: str.replace/rfind/begins_with/ends_with/join/strip/left/right/repeat/split_floats",
            "v0.9: arr.sorted/reversed/find/count/slice/duplicate/flatten + 原地 sort/reverse/insert/remove_at/pop_front",
            "v0.9: dict.duplicate/merged/原地 merge",
            "v1.0: var x: int = 1（类型注解生效并校验）/ try: ... except as e: ...（错误恢复）",
            "v1.2: camera.position = Vector3(...) / camera.look_at = Vector3(...)（运行时自由相机，逐帧穿越）",
            "v1.2: add_model(\"id\", \"model.gltf\", scale=12)（真缩放；target_height 只用于编译期取景）",
            "v1.4: yield_wait(sec)（协程挂起：本帧停在这，sec 秒后从下一句继续；一次性脚本跑完不再重跑）",
            "v2.3: add_component(\"id\", \"light\"|\"emitter\", key=value...)（组件挂在实体上，引擎加载时真展开）",
            "v2.3: post.pass_order = [\"fog\", \"ssr\"]（后处理链编排，合法项 ssr/ssgi/glass/fog/motion_blur/dof）",
            "v5.5: add_entity(..., pattern=\"checker\"|\"stripe\"|\"noise\", pattern_scale=2)（程序化材质图案，不用外部贴图）",
            "v5.6: add_entity(..., material=\"marble\"|\"brick\"|\"wood\"|\"terrazzo\")（语义材质预设：一个名字出完整材质，不用猜参数）",
            "v6.2: add_entity(..., animation=\"Walk\", animation_blend_to=\"Run\", animation_blend=0.5)（动画混合树：两段骨骼动画按权重混合；_update 里逐帧改 hero.animation_blend 做速度驱动）",
            "v6.3: add_entity(..., recipe=\"noise\"|\"stripe\"|\"gradient\"|\"cells\", recipe_hue1=200, recipe_hue2=30, pattern_scale=3)（参数化材质配方：4种图案×双色相，AI 自己配色）",
            "v10.1: contract: 块顶层契约声明（tier / budget entities / budget particles），AGX 原生一等语法",
            "v10.2: func(x): x*2（lambda 一等函数值，extended 层）；map(arr,f) / filter(arr,f) / reduce(arr,f,init) / apply(f,args...) 高阶函数",
            "v10.2: arr.map(f) / arr.filter(f) / arr.reduce(f,init) 容器方法形式；lambda 捕获定义时自由变量（快照）"
        ],
        "operators": ["+", "-", "*", "/", "%", ">", "<", ">=", "<=", "==", "!=", "and", "or", "not",
                      "v0.4: 字符串 + 拼接、Vector3 + - * /（向量/标量/向量逐元素）；字符串/向量/字典的非法算术编译期明确拒绝",
                      "v0.6: += -= *= /= %=", "v0.7: and/or 短路, in, 三元",
                      "v0.9: ** & | ^ << >> ~, &= |= ^= <<= >>="],
        "runtime_vm": {
            "entry": "func _update(dt):",
            "supports": ["while", "可变变量", "persist 跨帧状态", "实体属性读写 bullet.position.x",
                         "运行时实体索引 enemy[i].position.y", "全局对象 camera/sky/fog/light/post",
                         "dt / time 内置量", "可变容器 persist cache = {} / cache[k] = v",
                         "向量函数 length/distance/normalize/dot/cross", "str(x) / len() / has() / keys()",
                         "虚拟流送账本 stream_*（有预算、可评分）",
                         "v0.5 用户函数：_update 里可调 func foo(a,b): return expr（纯表达式，支持嵌套）",
                         "v0.6 break/continue（循环内）、复合赋值、容器方法 append/pop_back/erase/clear、range(a,b,step)",
                         "v0.7 短路 and/or、三元 a if c else b、in 操作符、字符串/数组/字典查询方法、d.get(k,default)",
                         "v0.8 for x in arr / for k in dict、match 多模式+_、const、assert、print（进 trace）",
                         "v0.9 默认参数 func f(a, b=2)、match when 守卫、类型注解容忍",
                         "v0.9 事件驱动 signal+emit+pending+emit_count、定时器 after/every/timer/timer_done",
                         "v0.9 事件进 trace.events、位运算、字符串/数组/字典方法大补全",
                         "v1.0 类型系统：var/persist/const 注解生效，类型不匹配带行号报错",
                         "v1.0 错误恢复：try/except as e 捕获运行时错误，errors 进 trace，errmsg/errline 变量",
                         "v1.4 协程 yield_wait(sec)：挂起函数体，到期从下一句恢复；一次性脚本跑完不再重跑"],
            "stream_api": {
                "stream_capacity(n)": "设置常驻预算（字节）；0 表示无限制",
                "stream_load(id, lod, bytes)": "请求加载 → 1 成功 / 0 拒绝（超预算或已常驻）",
                "stream_unload(id)": "卸载 → 1 成功 / 0 不存在",
                "stream_has(id) / stream_lod(id)": "查询常驻状态 / 层级（不在返回 -1）",
                "stream_resident() / stream_used() / stream_capacity()": "块数 / 已用字节 / 预算",
                "stream_rejects() / stream_loads() / stream_unloads()": "累计计数（评分器断言用）",
                "note": "纯记账无真实 IO；每帧 trace 带 stream 快照"
            },
            "cli": "agxc --vm file.agx --frames N --dt X",
            "tool": "run_agx_vm",
            "note": "编译期 while 会拒绝；动态逻辑放 _update"
        },
        "limits": {
            "point_lights": 4, "particles_per_emitter": 1024,
            "particles_total": 4096, "for_max": 512, "recursion_depth": 16
        }
    })
}

/// 编辑距离 —— 给拼写建议（AI 写错属性名时告诉它对的名字）
fn levenshtein(a: &str, b: &str) -> usize {
    let (a, b) = (a.as_bytes(), b.as_bytes());
    let mut prev: Vec<usize> = (0..=b.len()).collect();
    for i in 1..=a.len() {
        let mut cur = vec![i];
        for j in 1..=b.len() {
            cur.push((prev[j] + 1).min(cur[j-1] + 1).min(prev[j-1] + (a[i-1] != b[j-1]) as usize));
        }
        prev = cur;
    }
    prev[b.len()]
}

/// 编辑距离拼写建议（AI 写错属性名时告诉它对的名字）；VM 运行时校验也复用
pub(crate) fn suggest<'a>(word: &str, pool: &'a [&str]) -> Option<&'a str> {
    pool.iter().map(|s| (*s, levenshtein(word, s)))
        .min_by_key(|(_, d)| *d)
        .filter(|(_, d)| *d <= 3 && *d < word.len().max(1))
        .map(|(s, _)| s)
}

fn err(line: usize, code: &str, msg: String, next: String) -> CompileError {
    CompileError { line, code: code.into(), msg, next }
}

fn eval_num(e: &Expr, line: usize) -> Result<f64, CompileError> {
    match e {
        Expr::Num(n) => Ok(*n),
        _ => Err(err(line, "E_TYPE", "期望数字".into(), "这里写数字，如 9.0".into())),
    }
}

fn eval_vec3(e: &Expr, line: usize) -> Result<[f64; 3], CompileError> {
    match e {
        Expr::Vector3(a, b, c) => Ok([eval_num(a, line)?, eval_num(b, line)?, eval_num(c, line)?]),
        _ => Err(err(line, "E_TYPE", "期望 Vector3(x, y, z)".into(), "写 Vector3(0, 1, 2)".into())),
    }
}

/// v2.3: add_component 关键字参数的值 → JSON（有限子集，避免把运行时表达式塞进场景）
fn eval_param_value(e: &Expr, line: usize) -> Result<Value, CompileError> {
    match e {
        Expr::Num(n) => Ok(json!(n)),
        Expr::Str(s) => Ok(json!(s)),
        Expr::Bool(b) => Ok(json!(b)),
        Expr::Vector3(a, b, c) => Ok(json!([eval_num(a, line)?, eval_num(b, line)?, eval_num(c, line)?])),
        Expr::Array(items) => {
            let mut out = Vec::new();
            for it in items { out.push(eval_param_value(it, line)?); }
            Ok(json!(out))
        }
        _ => Err(err(line, "E_EXPR", "组件参数只支持数字/字符串/Vector3/数组".into(),
            "如 color=Vector3(1,0,0), radius=8".into())),
    }
}

pub struct Output {
    pub scene: Value,
    pub scripts: Vec<(f64, String, String)>, // (time, path, func)
    pub warnings: Vec<String>,
}

/// 编译：AST → Output（含 scene JSON + 时间轴脚本绑定）
/// registry: 模型注册名 → 路径/目录（读 tools/model_registry.json）
/// 引擎硬上限——AI 不声明预算时也按这个兜底，绝不让场景静默超限。
const HARD_MAX_ENTITIES: usize = 96;   // 与 tools/scene_model.py MAX_ENTITIES 同值
const HARD_MAX_PARTICLES: usize = 4096;

pub fn compile(stmts: &[Stmt], registry: &std::collections::HashMap<String, String>) -> Result<Output, CompileError> {
    let mut declared_budget_entities: Option<usize> = None;
    let mut declared_budget_particles: Option<usize> = None;
    let mut scene = json!({
        "name": "agx-scene",
        "description": "compiled from .agx",
        "camera": {"distance": 12.0, "height": 6.0, "target_y": 2.0, "fov": 50.0},
        "light": {"direction": [0.4, -1.0, 0.3], "color": [1.0, 0.95, 0.85], "intensity": 1.2},
        "fog": {"color": [0.68, 0.77, 0.84], "density": 0.015},
        "entities": [],
    });
    let mut scripts = Vec::new();
    let mut warnings = Vec::new();
    let mut entities: Vec<String> = Vec::new();

    // 收集函数体的普通语句；scene 头单独处理、at 块由 walk_at 单独处理，
    // 两者都不能进 flat，否则裸赋值被当 obj.prop、call 被重复计数。
    fn collect<'a>(ss: &'a [Stmt], out: &mut Vec<&'a Stmt>) {
        for s in ss {
            match &s.kind {
                // 只有 _ready 是静态入口需要摊平；其他函数：
                // 用户函数由 subst 内联调用，_update 交给运行时 VM——都不能进 flat，
                // 否则 _update 里的 bullet.position.x 会被当 obj.prop 校验误报。
                StmtKind::Func(name, _, body, _) if name == "_ready" => collect(body, out),
                StmtKind::Func(_, _, _, _) | StmtKind::Scene(_, _)
                | StmtKind::At(_, _) | StmtKind::Return(_) | StmtKind::While(_, _)
                | StmtKind::Persist(_, _, _) => {}
                _ => out.push(s),
            }
        }
    }
    let mut flat = Vec::new();
    collect(stmts, &mut flat);

    // scene 头元数据
    for s in stmts {
        if let StmtKind::Scene(name, body) = &s.kind {
            scene["name"] = json!(name);
            for item in body {
                if let StmtKind::Assign(path, e) = &item.kind {
                    let line = item.line;
                    match path.as_str() {
                        "subject" => {
                            let v = match e {
                                Expr::Ident(s) => s.clone(),
                                Expr::Str(s) => s.clone(),
                                _ => String::new(),
                            };
                            if v.is_empty() {
                                return Err(err(line, "E_VALUE", "subject 不能为空".into(),
                                    "subject eiffel-tower".into()));
                            }
                            scene["subject"] = json!(v);
                        }
                        "height" => {
                            scene["subject_height"] = json!(eval_num(e, line)?);
                        }
                        "mood" => {
                            let v = match e { Expr::Ident(s) => s.as_str(), _ => "" };
                            if !MOODS.contains(&v) {
                                return Err(err(line, "E_VALUE", format!("mood '{}' 非法", v),
                                    format!("合法 mood: {}", MOODS.join(" / "))));
                            }
                            // v1.8: mood 以前只校验不生效（假功能，AI 写 mood sunset 以为调了色调
                            // 其实画面没变）。现在翻译成渲染器真读的 sky/light 字段：
                            // time_of_day 驱动程序化天空的日照色调，procedural=true 开启天空着色。
                            // 用户后续 sky.time_of_day=... 赋值可覆盖（写在 _update/_ready 里）。
                            let (tod, pprocedural, sun) = match v {
                                "night"  => (22.0, true, [0.35, 0.45, 0.85]),
                                "sunset" => (18.5, true, [1.0, 0.62, 0.32]),
                                "studio" => (12.0, false, [1.0, 0.98, 0.95]),
                                _        => (12.0, true, [1.0, 0.95, 0.85]),  // day
                            };
                            scene["sky"]["procedural"] = json!(pprocedural);
                            scene["sky"]["time_of_day"] = json!(tod);
                            scene["light"]["color"] = json!(sun);
                            scene["mood"] = json!(v);  // 保留元信息，评分器/文档可读
                        }
                        "shot" => {
                            let v = match e { Expr::Ident(s) => s.as_str(), _ => "" };
                            if !SHOTS.contains(&v) {
                                return Err(err(line, "E_VALUE", format!("shot '{}' 非法", v),
                                    format!("合法 shot: {}", SHOTS.join(" / "))));
                            }
                        }
                        "quality" => {
                            let v = match e { Expr::Ident(s) => s.as_str(), _ => "" };
                            if !QUALITIES.contains(&v) {
                                return Err(err(line, "E_VALUE", format!("quality '{}' 非法", v),
                                    format!("合法 quality: {}", QUALITIES.join(" / "))));
                            }
                        }
                        "budget_entities" => {
                            let n = eval_num(e, line)?;
                            if n < 1.0 || n > HARD_MAX_ENTITIES as f64 {
                                return Err(err(line, "E_BUDGET",
                                    format!("budget_entities 必须 1..{}，得到 {}", HARD_MAX_ENTITIES, n),
                                    format!("引擎硬上限 {}；实体池按此预分配，超了会在运行时失败", HARD_MAX_ENTITIES)));
                            }
                            declared_budget_entities = Some(n as usize);
                            scene["budget_entities"] = json!(n);
                        }
                        "budget_particles" => {
                            let n = eval_num(e, line)?;
                            if n < 1.0 || n > HARD_MAX_PARTICLES as f64 {
                                return Err(err(line, "E_BUDGET",
                                    format!("budget_particles 必须 1..{}，得到 {}", HARD_MAX_PARTICLES, n),
                                    format!("引擎硬上限 {}", HARD_MAX_PARTICLES)));
                            }
                            declared_budget_particles = Some(n as usize);
                            scene["budget_particles"] = json!(n);
                        }
                        "capability_tier" => {
                            // AGX 超集定位的分层声明：core（默认）或 extended。
                            // 校验由 tiers::check 在 expand 前做；这里只记录到 scene JSON 供
                            // 运行时/胶囊/血缘读取，值非法也在这里挡住。
                            let v = match e {
                                Expr::Ident(s) | Expr::Str(s) => s.as_str(),
                                _ => "",
                            };
                            if v != "core" && v != "extended" {
                                return Err(err(line, "E_VALUE",
                                    format!("capability_tier '{}' 非法", v),
                                    "合法值: core / extended".into()));
                            }
                            scene["capability_tier"] = json!(v);
                        }
                        _ => {
                            return Err(err(line, "E_UNKNOWN_PROP",
                                format!("scene 没有属性 '{}'", path),
                                format!("scene 块可用: subject / mood / shot / quality / height / budget_entities / budget_particles / capability_tier")));
                        }
                    }
                }
            }
        }
    }

    // 主语句：赋值 + 调用
    for s in &flat {
        match &s.kind {
            StmtKind::Assign(path, e) => {
                let line = s.line;
                let parts: Vec<&str> = path.split('.').collect();
                if parts.len() != 2 {
                    return Err(err(line, "E_PATH", format!("赋值目标 '{}' 不是 obj.prop", path),
                        "写 camera.distance = 9.0 这种形式".into()));
                }
                let (obj, prop) = (parts[0], parts[1]);
                let props = OBJ_PROPS.iter().find(|(o, _)| *o == obj).map(|(_, p)| *p);
                if props.is_none() {
                    let objects: Vec<&str> = OBJ_PROPS.iter().map(|(o, _)| *o).collect();
                    let hint = suggest(obj, &objects)
                        .map(|s| format!("你是不是想写 '{}'？", s))
                        .unwrap_or_else(|| format!("可用对象: {}", objects.join(" / ")));
                    return Err(err(line, "E_UNKNOWN_OBJ", format!("未知对象 '{}'", obj), hint));
                }
                let props = props.unwrap();
                if !props.contains(&prop) {
                    let hint = suggest(prop, props)
                        .map(|s| format!("你是不是想写 '{}.{}'？", obj, s))
                        .unwrap_or_else(|| format!("{} 可用属性: {}", obj, props.join(" / ")));
                    return Err(err(line, "E_UNKNOWN_PROP", format!("{} 没有属性 '{}'", obj, prop), hint));
                }
                let val = match e {
                    Expr::Num(n) => json!(n),
                    Expr::Bool(b) => json!(b),
                    Expr::Str(s) => json!(s),
                    Expr::Vector3(a, b, c) => {
                        let v = eval_vec3(e, line)?;
                        let _ = (a, b, c);
                        json!(v)
                    }
                    Expr::Ident(name) => {
                        if !entities.contains(name) {
                            return Err(err(line, "E_REF", format!("引用了未定义实体 '{}'", name),
                                "先用 var x = add_model(...) 定义实体".into()));
                        }
                        json!(name)
                    }
                    Expr::Call(f, _) if f == "__func_error" => return Err(err(line, "E_RECURSION",
                        "函数调用失败（递归过深或参数不符）".into(),
                        "递归深度上限 16；检查参数个数和递归终止条件".into())),
                    Expr::Index(_, _) => return Err(err(line, "E_INDEX",
                        "下标访问求不出值（越界或 key 不存在）".into(),
                        "检查数组长度或字典 key；下标必须编译期可确定".into())),
                    // v2.3: post.pass_order 是唯一接受字符串数组的属性（后处理链编排）
                    Expr::Array(items) if obj == "post" && prop == "pass_order" => {
                        let mut arr = Vec::new();
                        for it in items {
                            match it {
                                Expr::Str(s) => arr.push(json!(s)),
                                _ => return Err(err(line, "E_EXPR",
                                    "pass_order 只接受字符串数组".into(),
                                    "post.pass_order = [\"fog\", \"ssr\"]".into())),
                            }
                        }
                        json!(arr)
                    }
                    Expr::Array(_) | Expr::Dict(_) => return Err(err(line, "E_EXPR",
                        "数组/字典不能直接赋给对象属性".into(),
                        "用 a[i] 或 d[\"k\"] 取出单个值再赋值（pass_order 除外）".into())),
                    _ => return Err(err(line, "E_EXPR", "这个表达式还不能用于属性赋值".into(),
                        "用数字/字符串/Vector3/已定义实体名".into())),
                };
                // 写入 scene：单值字段直接设；数组字段按需
                if obj == "post" {
                    if scene.get("post").is_none() { scene["post"] = json!({}); }
                    scene["post"][prop] = val;
                } else {
                    scene[obj][prop] = val;
                }
            }
            StmtKind::Var(name, Expr::Call(func, args), _) => {
                let line = s.line;
                if func == "add_model" {
                    if args.len() < 2 {
                        return Err(err(line, "E_ARGS", "add_model 需要至少 2 个参数".into(),
                            "add_model(\"id\", \"model\", target_height=33)".into()));
                    }
                    let id = match &args[0] { Expr::Str(s) => s.clone(), _ => "model".into() };
                    let model_key = match &args[1] { Expr::Str(s) => s.clone(), _ => "".into() };
                    // 模型名 → 真实路径；找不到就明确报错，不让 AI 编模型名
                    let model_path = registry.get(&model_key)
                        .cloned()
                        .unwrap_or_else(|| model_key.clone());
                    if !model_key.is_empty() && !registry.contains_key(&model_key)
                       && !model_key.ends_with(".glb") && !model_key.ends_with(".gltf") {
                        let keys: Vec<&String> = registry.keys().collect();
                        let hint = suggest(&model_key, &keys.iter().map(|s| s.as_str()).collect::<Vec<_>>())
                            .map(|s| format!("你是不是想写 '{}'？", s))
                            .unwrap_or_else(|| format!("可用模型: {}", keys.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(" / ")));
                        return Err(err(line, "E_MODEL", format!("找不到模型 '{}'", model_key), hint));
                    }
                    let mut ent = json!({
                        "id": id, "shape": "cube", "model": model_path,
                        "position": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]
                    });
                    if args.len() >= 3 {
                        // 位置参数 add_model(...,33) 或关键字 add_model(...,target_height=33)。
                        // v1.2 新增 scale=s：真正缩放模型（target_height 只用于编译期取景，
                        // 渲染器不认它——巨构放大必须用 scale）。
                        let h = match &args[2] {
                            Expr::Num(n) => Some(*n),
                            Expr::Call(f, kv) if f == "__kw" => {
                                let key = match kv.first() { Some(Expr::Str(s)) => s.as_str(), _ => "" };
                                if key == "scale" {
                                    if let Some(Expr::Num(n)) = kv.get(1) {
                                        ent["scale"] = json!([n, n, n]);
                                    }
                                    None
                                } else if key != "target_height" && key != "height"
                                    && key != "animation" && key != "animation_blend_to"
                                    && key != "animation_blend" && key != "animation_speed" {
                                    return Err(err(line, "E_ARGS",
                                        format!("add_model 不认识参数 '{}'", key),
                                        "用 scale / target_height / animation* 或位置参数".into()));
                                } else {
                                    match kv.get(1) { Some(Expr::Num(n)) => Some(*n), _ => None }
                                }
                            }
                            _ => None,
                        };
                        if let Some(h) = h { ent["target_height"] = json!(h); }
                    }
                    // v6.2: add_model 也接受动画关键字（不能静默丢弃——AI 以为生效其实没有）。
                    // 遍历所有 __kw，处理动画字段；scale/target_height/height 已在上面处理过。
                    for a in args.iter().skip(2) {
                        if let Expr::Call(f, kv) = a {
                            if f != "__kw" || kv.len() < 2 { continue; }
                            let key = match &kv[0] { Expr::Str(s) => s.as_str(), _ => continue };
                            match key {
                                "animation" | "animation_blend_to" => match &kv[1] {
                                    Expr::Str(s) => { ent[key] = json!(s); }
                                    _ => return Err(err(line, "E_TYPE",
                                        format!("{} 要写动画名字符串", key),
                                        format!("{}=\"Walk\"", key))),
                                },
                                "animation_blend" | "animation_speed" => {
                                    ent[key] = json!(eval_num(&kv[1], line)?);
                                }
                                "scale" | "target_height" | "height" => {}  // 已处理
                                _ => return Err(err(line, "E_ARGS",
                                    format!("add_model 不认识参数 '{}'", key),
                                    "可用: scale / target_height / animation / animation_blend_to / animation_blend / animation_speed".into())),
                            }
                        }
                    }
                    scene["entities"].as_array_mut().unwrap().push(ent);
                    entities.push(name.clone());
                } else {
                    return Err(err(line, "E_FUNC", format!("var 只支持 add_model(...)，实际 {}", func),
                        "写 var tower = add_model(\"tower\", \"eiffel-tower\")".into()));
                }
            }
            StmtKind::Call(name, args) => {
                let line = s.line;
                match name.as_str() {
                    "__py_call" => {
                        if args.len() == 2 {
                            if let (Expr::Str(p), Expr::Str(f)) = (&args[0], &args[1]) {
                                scripts.push((0.0, p.clone(), f.clone()));
                            }
                        }
                    }
                    "apply_camera_path" => {
                        // 相机路径关键帧由 Python 的 camera_path 预设表生成，Rust 侧不内联预设。
                        // 明确拒绝而不是写个引擎不认的字段假装生效——这正是压幻觉的原则。
                        return Err(err(line, "E_UNSUPPORTED",
                            "apply_camera_path 需要 Python 预设表，Rust 编译器暂不内联".into(),
                            "先用 compile_agx 编译场景，再调 apply_camera_path(name) MCP 工具装运镜".into()));
                    }
                    "add_entity" => {
                        // add_entity("id", "cube", Vector3(pos), size=1.0, color=Vector3(...))
                        // 编译期生成程序化几何——题库里网格/阵列/弹孔分布的表达手段
                        if args.len() < 2 {
                            return Err(err(line, "E_ARGS", "add_entity 需要 id 和 shape".into(),
                                "add_entity(\"e\", \"cube\", Vector3(0,0,0))".into()));
                        }
                        // id 必须编译期确定：字符串字面量，或 for 展开后由
                        // "bot" + str(i) 折叠出的字符串。求不出要明确报错，
                        // 不能静默塞 "entity"——那会让 N 个实体撞名、评分器找不到。
                        let id = match &args[0] {
                            Expr::Str(s) => s.clone(),
                            Expr::Ident(s) => s.clone(),
                            other => return Err(err(line, "E_ID",
                                format!("add_entity 的 id 必须是编译期确定的字符串，得到 {:?}", other),
                                "用 \"bot\" + str(i) 在 for 循环里生成唯一 id".into())),
                        };
                        let shape = match &args[1] {
                            Expr::Str(s) => s.clone(),
                            Expr::Ident(s) => s.clone(),
                            _ => String::new(),
                        };
                        if !SHAPES.contains(&shape.as_str()) {
                            let hint = suggest(&shape, SHAPES)
                                .map(|s| format!("你是不是想写 '{}'？", s))
                                .unwrap_or_else(|| format!("可用 shape: {}", SHAPES.join(" / ")));
                            return Err(err(line, "E_VALUE", format!("未知 shape '{}'", shape), hint));
                        }
                        let mut ent = serde_json::json!({
                            "id": id, "shape": shape,
                            "position": [0.0, 0.0, 0.0],
                            "scale": [1.0, 1.0, 1.0],
                            "color": [0.8, 0.8, 0.8],
                            "metallic": 0.0, "roughness": 0.5, "emissive": 0.0, "spin": 0.0,
                            // v6.2 动画混合树：默认字段必须存在，VM 运行时才能改 animation_blend
                            "animation_blend": 0.0,
                            // v9.0 实体生命周期：active 是一等存活状态。y=-100 仍兼容旧游戏，
                            // 但判定统一读 active，不再散落 y<-50 魔法数字。
                            "active": true,
                        });
                        if let Some(a) = args.get(2) {
                            if !matches!(a, Expr::Call(f, _) if f == "__kw") {
                                ent["position"] = json!(eval_vec3(a, line)?);
                            }
                        }
                        for a in args.iter().skip(2) {
                            if let Expr::Call(f, kv) = a {
                                if f != "__kw" || kv.len() < 2 { continue; }
                                let key = match &kv[0] { Expr::Str(s) => s.as_str(), _ => continue };
                                let val = match key {
                                    "position" | "color" | "scale" | "rotation" => json!(eval_vec3(&kv[1], line)?),
                                    // v5.5: pattern 是字符串名（checker/stripe/noise），其余数值参数照旧
                                    "pattern" => match &kv[1] {
                                        Expr::Str(s) if matches!(s.as_str(), "checker" | "stripe" | "noise") =>
                                            json!(s),
                                        Expr::Str(s) => return Err(err(line, "E_VALUE",
                                            format!("未知 pattern '{}'", s),
                                            "可选: checker / stripe / noise".into())),
                                        _ => return Err(err(line, "E_TYPE",
                                            "pattern 要写字符串".into(),
                                            "pattern=\"checker\"".into())),
                                    },
                                    // v6.3: 参数化材质配方——op 是字符串名
                                    "recipe" => match &kv[1] {
                                        Expr::Str(s) if matches!(s.as_str(),
                                            "noise" | "stripe" | "gradient" | "cells") => json!(s),
                                        Expr::Str(s) => return Err(err(line, "E_VALUE",
                                            format!("未知 recipe '{}'", s),
                                            "可选: noise / stripe / gradient / cells".into())),
                                        _ => return Err(err(line, "E_TYPE",
                                            "recipe 要写字符串".into(),
                                            "recipe=\"noise\"".into())),
                                    },
                                    // v6.2: 动画混合树——动画名都是字符串（走数字解析会 E_TYPE）
                                    "animation" | "animation_blend_to" => match &kv[1] {
                                        Expr::Str(s) => json!(s),
                                        _ => return Err(err(line, "E_TYPE",
                                            format!("{} 要写动画名字符串", key),
                                            "animation=\"Walk\"".into())),
                                    },
                                    // v5.6: 语义材质预设——一个名字出完整材质，AI 不用猜参数
                                    "material" => match &kv[1] {
                                        Expr::Str(s) if matches!(s.as_str(),
                                            "marble" | "brick" | "wood" | "terrazzo") => json!(s),
                                        Expr::Str(s) => return Err(err(line, "E_VALUE",
                                            format!("未知 material '{}'", s),
                                            "可选: marble / brick / wood / terrazzo".into())),
                                        _ => return Err(err(line, "E_TYPE",
                                            "material 要写字符串".into(),
                                            "material=\"marble\"".into())),
                                    },
                                    _ => json!(eval_num(&kv[1], line)?),
                                };
                                ent[key] = val;
                            }
                        }
                        if scene.get("entities").is_none() { scene["entities"] = json!([]); }
                        scene["entities"].as_array_mut().unwrap().push(ent);
                    }
                    "add_light" => {
                        // add_light(pos, color, radius, intensity) → scene.lights[]
                        // v1.9: 支持关键字参数 radius= / intensity=——两个都是数字，
                        // 位置写法写反不报错但效果完全不同（静默错误）。关键字写法顺序无关。
                        if args.len() < 2 {
                            return Err(err(line, "E_ARGS", "add_light 需要至少 pos 和 color".into(),
                                "add_light(Vector3(x,y,z), Vector3(r,g,b), radius=3, intensity=1)".into()));
                        }
                        let pos = eval_vec3(&args[0], line)?;
                        let color = eval_vec3(&args[1], line)?;
                        // 先按位置取默认值，再用 __kw 覆盖（顺序无关）
                        let mut radius = args.get(2).and_then(|a| match a {
                            Expr::Call(f, kv) if f == "__kw" => None,
                            _ => Some(eval_num(a, line).unwrap_or(1.0)),
                        }).unwrap_or(1.0);
                        let mut intensity = args.get(3).and_then(|a| match a {
                            Expr::Call(f, kv) if f == "__kw" => None,
                            _ => Some(eval_num(a, line).unwrap_or(1.0)),
                        }).unwrap_or(1.0);
                        for a in &args[2..] {
                            if let Expr::Call(f, kv) = a {
                                if f == "__kw" {
                                    let key = match kv.first() { Some(Expr::Str(s)) => s.as_str(), _ => "" };
                                    let val = kv.get(1).and_then(|v| eval_num(v, line).ok()).unwrap_or(1.0);
                                    match key {
                                        "radius" => radius = val,
                                        "intensity" => intensity = val,
                                        other => {
                                            // v2.2: 拼错关键字明确报错并给建议，不再静默落到默认值
                                            let hint = match suggest(other, &["radius", "intensity"]) {
                                                Some(s) => format!("用 {}=N（你是不是想写 '{}'？）", s, s),
                                                None => "用 radius=N / intensity=N".into(),
                                            };
                                            return Err(err(line, "E_ARGS",
                                                format!("add_light 不认识参数 '{}'", other), hint));
                                        }
                                    }
                                }
                            }
                        }
                        if scene.get("lights").is_none() { scene["lights"] = json!([]); }
                        let nlights = scene["lights"].as_array().unwrap().len();
                        if nlights >= 4 {
                            return Err(err(line, "E_LIMIT",
                                format!("点光源超过引擎上限 4（已有 {} 盏）", nlights),
                                "引擎最多 4 个点光源；用光强/半径调节，或减到 4 盏以内".into()));
                        }
                        scene["lights"].as_array_mut().unwrap().push(json!({
                            "position": pos, "color": color,
                            "radius": radius, "intensity": intensity,
                        }));
                    }
                    "add_component" => {
                        // v2.3: add_component("entity_id", "light"|"emitter", key=value...)
                        // 编译期展开到 scene.entities[].components[]；引擎加载时再展开成
                        // 场景级粒子/光源——AI 在 .agx 里就能挂组件，不必跳出语言用 MCP。
                        if args.len() < 2 {
                            return Err(err(line, "E_ARGS",
                                "add_component 需要宿主 id 和组件类型".into(),
                                "add_component(\"hero\", \"light\", color=Vector3(1,0,0), radius=8)".into()));
                        }
                        let eid = match &args[0] {
                            Expr::Str(s) => s.clone(),
                            _ => return Err(err(line, "E_TYPE", "宿主 id 要是字符串".into(),
                                "add_component(\"hero\", \"light\", ...)".into())),
                        };
                        let ctype = match &args[1] {
                            Expr::Str(s) if s == "light" || s == "emitter" => s.clone(),
                            Expr::Str(s) => return Err(err(line, "E_ARGS",
                                format!("未知组件类型 '{}'", s),
                                "可选: light / emitter".into())),
                            _ => return Err(err(line, "E_TYPE", "组件类型要是字符串".into(),
                                "add_component(\"hero\", \"light\", ...)".into())),
                        };
                        let mut comp = json!({"type": ctype});
                        for a in &args[2..] {
                            if let Expr::Call(f, kv) = a {
                                if f == "__kw" {
                                    let key = match kv.first() {
                                        Some(Expr::Str(s)) => s.clone(),
                                        _ => continue,
                                    };
                                    let v = kv.get(1).ok_or_else(||
                                        err(line, "E_ARGS", format!("组件参数 {} 缺值", key),
                                            "color=Vector3(1,0,0)".into()))?;
                                    comp[key] = eval_param_value(v, line)?;
                                }
                            } else {
                                return Err(err(line, "E_ARGS",
                                    "组件参数必须写关键字形式".into(),
                                    "用 color=Vector3(1,0,0) 而不是裸 Vector3".into()));
                            }
                        }
                        let entities = scene.get("entities").and_then(|v| v.as_array())
                            .ok_or_else(|| err(line, "E_ARGS",
                                "还没有实体可挂组件".into(),
                                "先 add_entity(\"hero\", ...) 再 add_component".into()))?;
                        let idx = entities.iter().position(|e|
                            e.get("id").and_then(|v| v.as_str()) == Some(eid.as_str()))
                            .ok_or_else(|| err(line, "E_ARGS",
                                format!("没有实体 '{}'", eid),
                                "用 add_entity 先建实体，或检查 id 拼写".into()))?;
                        let ent = &mut scene["entities"][idx];
                        if ent.get("components").is_none() { ent["components"] = json!([]); }
                        ent["components"].as_array_mut().unwrap().push(comp);
                    }
                    "frame_subject" => {
                        // 编译期取景：优先用 add_model 的 target_height，
                        // 其次用 scene 头的 height；精确取景仍需运行时 frame_subject 工具。
                        let mut th = scene.get("subject_height").and_then(|v| v.as_f64());
                        if th.is_none() {
                            if let Some(arr) = scene.get("entities").and_then(|v| v.as_array()) {
                                th = arr.first().and_then(|e| e.get("target_height")).and_then(|v| v.as_f64());
                            }
                        }
                        if let Some(h) = th {
                            scene["camera"]["target_y"] = json!(h * 0.5);
                        } else {
                            warnings.push("frame_subject 找不到模型高度（add_model 第三参数或 scene height），跳过取景".into());
                        }
                    }
                    "add_particles" => {
                        // add_particles("id", Vector3(pos), count=128, kind=0, ...)
                        // 默认值和 scene_model.new_emitter 对齐
                        if args.is_empty() {
                            return Err(err(line, "E_ARGS", "add_particles 至少要 id".into(),
                                "add_particles(\"snow\", Vector3(0,3,0), count=128)".into()));
                        }
                        let id = match &args[0] {
                            Expr::Str(s) => s.clone(),
                            _ => return Err(err(line, "E_TYPE", "粒子 id 要是字符串".into(),
                                "add_particles(\"snow\", ...)".into())),
                        };
                        let mut e = serde_json::json!({
                            "id": id,
                            "position": [0.0, 0.0, 0.0],
                            "count": 128, "lifetime": 2.0, "speed": 1.0, "speed_var": 0.3,
                            "direction": [0.0, 1.0, 0.0], "spread": 25.0, "gravity": 0.0,
                            "wind": [0.0, 0.0, 0.0], "size": 0.12, "size_end": 0.04,
                            "color": [1.0, 0.8, 0.4], "color_end": [0.4, 0.1, 0.02],
                            "intensity": 1.0, "kind": 0, "turbulence": 0.0,
                        });
                        // 位置参数 2：Vector3 pos
                        if let Some(a) = args.get(1) {
                            if !matches!(a, Expr::Call(f, _) if f == "__kw") {
                                e["position"] = json!(eval_vec3(a, line)?);
                            }
                        }
                        // v2.2: 关键字参数白名单——拼错立即报错并给建议。
                        // 旧行为会把未知字段静默写进 scene JSON、真实参数悄悄保持默认值，
                        // 和 v1.9 修掉的 add_light(intesity=) 是同一类静默错误。
                        const PARTICLE_KEYS: &[&str] = &[
                            "position", "direction", "wind", "color", "color_end",
                            "count", "kind", "steps", "lifetime", "speed", "speed_var",
                            "spread", "gravity", "size", "size_end", "intensity", "turbulence",
                        ];
                        for a in args.iter().skip(1) {
                            if let Expr::Call(f, kv) = a {
                                if f != "__kw" || kv.len() < 2 { continue; }
                                let key = match &kv[0] { Expr::Str(s) => s.as_str(), _ => continue };
                                if !PARTICLE_KEYS.contains(&key) {
                                    let hint = match suggest(key, PARTICLE_KEYS) {
                                        Some(s) => format!("用 {}=...（你是不是想写 '{}'？）", s, s),
                                        None => format!("可用字段: {}", PARTICLE_KEYS.join(" / ")),
                                    };
                                    return Err(err(line, "E_ARGS",
                                        format!("add_particles 不认识参数 '{}'", key), hint));
                                }
                                let val = match key {
                                    "position" | "direction" | "wind" | "color" | "color_end" =>
                                        json!(eval_vec3(&kv[1], line)?),
                                    "count" | "kind" | "steps" => {
                                        let n = eval_num(&kv[1], line)? as i64;
                                        json!(n)
                                    }
                                    _ => json!(eval_num(&kv[1], line)?),
                                };
                                e[key] = val;
                            }
                        }
                        // 预算校验：单发射器 ≤1024，全局 ≤4096
                        let count = e["count"].as_i64().unwrap_or(0);
                        if count < 1 || count > 1024 {
                            return Err(err(line, "E_LIMIT",
                                format!("粒子数 {} 超出单发射器范围 1..1024", count),
                                "count 用 1 到 1024 之间的数".into()));
                        }
                        let total: i64 = scene.get("particles")
                            .and_then(|v| v.as_array())
                            .map(|a| a.iter().filter_map(|p| p["count"].as_i64()).sum())
                            .unwrap_or(0);
                        if total + count > 4096 {
                            return Err(err(line, "E_LIMIT",
                                format!("粒子总数 {} 超过引擎上限 4096", total + count),
                                "减少发射器数量或 count".into()));
                        }
                        if scene.get("particles").is_none() { scene["particles"] = json!([]); }
                        scene["particles"].as_array_mut().unwrap().push(e);
                    }
                    "state_set" => {
                        // v8.0：编译期 no-op——状态在 VM vars["__state"]，运行时处理
                        if !matches!(args.first(), Some(Expr::Str(_))) {
                            return Err(err(line, "E_ARGS", "state_set 需要状态名字符串".into(),
                                           "state_set(\"menu\")".into()));
                        }
                    }
                    "random_seed" => {
                        // v7.8：编译期 no-op——随机状态在 VM vars["__rng_state"]，
                        // 编译后的场景 JSON 不受影响；运行时 _update 读到 seed 后推进序列。
                        // 把 seed 写进 scene 描述方便 AI 自查（不改渲染）。
                        if !matches!(args.first(), Some(Expr::Num(_))) {
                            return Err(err(line, "E_ARGS", "random_seed 需要数字种子".into(),
                                           "random_seed(42)".into()));
                        }
                    }
                    other => {
                        let hint = suggest(other, METHODS)
                            .map(|s| format!("你是不是想写 '{}'？", s))
                            .unwrap_or_else(|| format!("可用方法: {}", METHODS.join(" / ")));
                        return Err(err(line, "E_UNKNOWN_METHOD", format!("未知方法 '{}'", other), hint));
                    }
                }
            }
            _ => {}
        }
    }

    // 时间轴：at 块内的调用
    fn walk_at(ss: &[Stmt], scene: &mut Value, scripts: &mut Vec<(f64, String, String)>) {
        for s in ss {
            match &s.kind {
                StmtKind::At(e, body) => {
                    let t = match e { Expr::Num(n) => *n, _ => 0.0 };
                    scene["timeline"] = match scene.get("timeline") {
                        Some(Value::Array(a)) => Value::Array(a.clone()),
                        _ => json!([]),
                    };
                    scene["timeline"].as_array_mut().unwrap().push(json!({"t": t}));
                    for item in body {
                        if let StmtKind::Call(n, args) = &item.kind {
                            if n == "__py_call" && args.len() == 2 {
                                if let (Expr::Str(p), Expr::Str(f)) = (&args[0], &args[1]) {
                                    scripts.push((t, p.clone(), f.clone()));
                                }
                            }
                        }
                    }
                }
                StmtKind::Scene(_, b) | StmtKind::Func(_, _, b, _) => walk_at(b, scene, scripts),
                _ => {}
            }
        }
    }
    walk_at(stmts, &mut scene, &mut scripts);

    // 预算契约：静态计数实体数，超过声明预算或硬上限就拒绝。
    // for 循环已在 expand 阶段摊平，这里数的是确定数量，不是估计。
    let entity_count = scene.get("entities").and_then(|v| v.as_array())
        .map(|a| a.len()).unwrap_or(0);
    let limit = declared_budget_entities.unwrap_or(HARD_MAX_ENTITIES);
    if entity_count > limit {
        let line = stmts.first().map(|s| s.line).unwrap_or(1);
        return Err(err(line, "E_BUDGET",
            format!("实体数 {} 超过预算 {}（{}）", entity_count, limit,
                    if declared_budget_entities.is_some() { "scene 声明" } else { "引擎默认硬上限" }),
            format!("减少 add_entity / for 循环次数，或把预算调高到不超过 {}；\
                     也可用 pool_spawn 从预分配池复用实体", HARD_MAX_ENTITIES)));
    }
    if let Some(declared) = declared_budget_particles {
        let total_particles: usize = scene.get("particles").and_then(|v| v.as_array())
            .map(|a| a.iter().filter_map(|p| p.get("count").and_then(|c| c.as_u64()))
                 .sum::<u64>() as usize).unwrap_or(0);
        if total_particles > declared {
            let line = stmts.first().map(|s| s.line).unwrap_or(1);
            return Err(err(line, "E_BUDGET",
                format!("粒子数 {} 超过声明预算 {}", total_particles, declared),
                "减少 add_particles 的 count 或调高 budget_particles".into()));
        }
    }

    Ok(Output { scene, scripts, warnings })
}
