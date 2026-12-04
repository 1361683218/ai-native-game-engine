//! 能力层契约 —— AGX 从"GDScript 封闭子集"翻转为"GDScript 基底 + AGX 超集 + 分层能力"的第一层。
//!
//! 为什么需要它：
//! 旧定位是"封闭子集"——只认白名单里的 12 个方法，写别的当场报错。
//! 这让 AGX 永远看起来比 GDScript"少"，也把安全能力（效果/预算/生命周期）藏在"子集"叙事里。
//! 新定位：语法基底对齐 GDScript，保证层是 AGX 独有的超集，能力层分两级——
//!   - core（默认）：最小面、压幻觉最强、零回归
//!   - extended（scene 显式声明）：更多表达力，按需承担幻觉风险
//!
//! 关键：**破坏动词任何层都不存在**。分层不是放开安全，是分级发放"工具书"。
//! 这和工位状态机按需发工具、屋子比喻里"书很多但按需翻"是同一条线。
//!
//! 本模块做的正是"按需"的编译期部分：extended-only 能力必须显式声明才能用，
//! 像 effects.rs 拒绝 _update 里的 alloc 一样，带行号和可执行修复建议。

use crate::parser::{Expr, LambdaBody, Stmt, StmtKind};
use serde_json::{json, Value};

/// v10.3 AGX 方言：compatible（默认，GDScript 兼容基底）/ agx-native（纯 AGX 自有语法）。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Dialect {
    Compatible,
    AgxNative,
}

impl Dialect {
    pub fn as_str(self) -> &'static str {
        match self { Dialect::Compatible => "compatible", Dialect::AgxNative => "agx-native" }
    }
}

/// 检测顶层 dialect 声明，默认 compatible（零回归）。
pub fn detect_dialect(stmts: &[Stmt]) -> Dialect {
    for s in stmts {
        if let StmtKind::Dialect(d) = &s.kind {
            if d == "agx-native" { return Dialect::AgxNative; }
        }
    }
    Dialect::Compatible
}

/// 能力层。默认 Core。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tier {
    Core,
    Extended,
}

impl Tier {
    pub fn as_str(self) -> &'static str {
        match self { Tier::Core => "core", Tier::Extended => "extended" }
    }
}

/// extended 专属函数——VM 的 eval_call 标量分支已实现，纯计算零状态风险。
/// 都是 GDScript/游戏脚本常见函数，体现"在 GDScript 基础上优化"：
/// 不是删掉 GDScript 的能力，是把它没有的数学工具补进来。
pub const EXTENDED_FUNCS: &[&str] = &[
    "fract",    // 小数部分 x - floor(x)，GDScript 里要手写
    "fmod",     // 浮点取模（% 对浮点在 GDScript 里语义不一）
    "step",     // step(edge, x)：x >= edge ? 1 : 0，着色器/GDScript 常见
    "smoothstep", // smoothstep(a, b, x)：平滑插值，GDScript 无内建
    "pingpong", // pingpong(x, len)：往返，GDScript 无内建
    "apply", "map", "filter", "reduce",  // v10.2 高阶函数（lambda 才有意义）
];

/// lambda 本身是 extended 层能力（一等函数值是 AGX 相对 GDScript 的新增表达力）。
fn is_lambda_gated() -> bool { true }

/// 有效能力层。compatible 默认 core；agx-native 默认 extended（可显式 `tier core` 收窄）。
/// 归一化后 contract 子声明已合并进 scene，所以这里读 scene 块的 capability_tier 即可。
pub fn declared_tier(stmts: &[Stmt], dialect: Dialect) -> Tier {
    // 先找显式声明（contract 归一化后也在 scene body 里）
    for stmt in stmts {
        if let StmtKind::Scene(_, body) = &stmt.kind {
            for s in body {
                if let StmtKind::Assign(name, e) = &s.kind {
                    if name != "capability_tier" { continue; }
                    let v = match e {
                        Expr::Ident(v) | Expr::Str(v) => v.as_str(),
                        _ => "",
                    };
                    return match v {
                        "extended" => Tier::Extended,
                        "core" => Tier::Core,
                        _ => default_tier(dialect),
                    };
                }
            }
        }
    }
    default_tier(dialect)
}

fn default_tier(dialect: Dialect) -> Tier {
    match dialect {
        Dialect::Compatible => Tier::Core,
        Dialect::AgxNative => Tier::Extended,
    }
}

/// 分层违规（带行号 + 可执行修复建议，和 effects.rs 同源）。
#[derive(Clone, Debug)]
pub struct TierViolation {
    pub line: usize,
    pub func: String,
}

impl TierViolation {
    pub fn to_json(&self) -> Value {
        let (error, next) = if self.func == "lambda" {
            ("lambda（一等函数值）是 extended 层能力，当前是 core 层".to_string(),
             "在 scene 块加 'capability_tier extended'，或用 contract 块写 'tier extended' 开启扩展层".to_string())
        } else {
            (format!("{}() 是 extended 层能力，当前是 core 层", self.func),
             format!("在 scene 块加一行 'capability_tier extended' 开启扩展层；\n                                或改写为 core 层等价写法（如 fract(x) → x - floor(x)）"))
        };
        json!({
            "ok": false,
            "stage": "tier",
            "code": "E_TIER",
            "line": self.line,
            "error": error,
            "next": next,
        })
    }
}

/// 检查：core 层若用了 extended-only 能力，返回首个违规。
pub fn check(stmts: &[Stmt], dialect: Dialect) -> Option<TierViolation> {
    let tier = declared_tier(stmts, dialect);
    if tier == Tier::Extended {
        return None; // extended 层（native 默认或显式开启），放行
    }
    for stmt in stmts {
        if let Some(v) = check_stmt(stmt) {
            return Some(v);
        }
    }
    None
}

/// v10.3 native 方言纯净性：agx-native 下禁止 scene 块的"契约类"裸赋值 hack
/// （budget_entities / budget_particles / capability_tier）——它们有 contract 块等价写法。
/// 场景外观元数据（subject/mood/shot/quality/height）不是契约、无 contract 等价，
/// 两种方言都可用，不在此列。
const NATIVE_FORBIDDEN_IN_SCENE: &[&str] = &[
    "budget_entities", "budget_particles", "capability_tier",
];

#[derive(Clone, Debug)]
pub struct DialectViolation {
    pub line: usize,
    pub field: String,
}

impl DialectViolation {
    pub fn to_json(&self) -> Value {
        json!({
            "ok": false,
            "stage": "dialect",
            "code": "E_DIALECT",
            "line": self.line,
            "error": format!("agx-native 方言禁止 scene 块裸赋值 '{}'（GDScript 兼容写法）", self.field),
            "next": format!("改用 AGX 原生 contract 块声明：把 '{}' 写进 contract: 里；\n                            或去掉 'dialect agx-native' 声明回到 compatible 模式", self.field),
        })
    }
}

/// 检查 native 纯净性。必须在 normalize_contracts 之前调用——
/// 归一化会把 contract 子声明合并进 scene，那时就无法区分来源了。
pub fn check_native_purity(stmts: &[Stmt], dialect: Dialect) -> Option<DialectViolation> {
    if dialect != Dialect::AgxNative { return None; }
    for stmt in stmts {
        if let StmtKind::Scene(_, body) = &stmt.kind {
            for s in body {
                if let StmtKind::Assign(name, _) = &s.kind {
                    if NATIVE_FORBIDDEN_IN_SCENE.contains(&name.as_str()) {
                        return Some(DialectViolation { line: s.line, field: name.clone() });
                    }
                }
            }
        }
    }
    None
}

fn is_extended(name: &str) -> bool {
    EXTENDED_FUNCS.contains(&name)
}

/// 递归扫表达式里所有 Call——比 effects::top_call 更全，
/// 因为数学函数常嵌在 Bin/Ternary 里（如 smoothstep(a,b,x) * 2）。
fn check_expr(expr: &Expr) -> Option<TierViolation> {
    match expr {
        Expr::Call(name, args) => {
            // 先查自己
            if is_extended(name) {
                // 用行号占位——Expr 不带行号，调用方会用 stmt.line 覆盖
                return Some(TierViolation { line: 0, func: name.clone() });
            }
            for a in args {
                if let Some(mut v) = check_expr(a) {
                    if v.line == 0 { v.line = 0; }
                    return Some(v);
                }
            }
            None
        }
        Expr::Vector3(a, b, c) | Expr::Ternary(a, b, c) => {
            check_expr(a).or_else(|| check_expr(b)).or_else(|| check_expr(c))
        }
        Expr::Bin(a, _, b) => check_expr(a).or_else(|| check_expr(b)),
        Expr::Array(items) => items.iter().find_map(check_expr),
        Expr::Dict(pairs) => pairs.iter().find_map(|(_, e)| check_expr(e)),
        Expr::Index(a, i) => check_expr(a).or_else(|| check_expr(i)),
        Expr::EntityIndex(_, i, _) => check_expr(i),
        Expr::Method(obj, _, args) => {
            check_expr(obj).or_else(|| args.iter().find_map(check_expr))
        }
        Expr::Lambda(_, _, body) => {
            // lambda 本身是 extended 能力；同时递归扫 body 里的 extended 函数
            if is_lambda_gated() {
                return Some(TierViolation { line: 0, func: "lambda".into() });
            }
            match &**body {
                LambdaBody::Expr(e) => check_expr(e),
                LambdaBody::Block(stmts) => stmts.iter().find_map(check_stmt),
            }
        }
        _ => None,
    }
}

fn check_stmt(stmt: &Stmt) -> Option<TierViolation> {
    let line = stmt.line;
    let from_expr = |e: &Expr| -> Option<TierViolation> {
        check_expr(e).map(|mut v| { v.line = line; v })
    };
    match &stmt.kind {
        StmtKind::Scene(_, body) => body.iter().find_map(check_stmt),
        StmtKind::Func(_, _, body, defaults) => {
            let in_body = body.iter().find_map(check_stmt);
            if in_body.is_some() { return in_body; }
            defaults.iter().find_map(|(_, e)| from_expr(e))
        }
        StmtKind::Return(e) | StmtKind::Var(_, e, _) | StmtKind::Const(_, e, _)
        | StmtKind::Persist(_, e, _) | StmtKind::Assign(_, e) | StmtKind::Assert(e) => {
            from_expr(e)
        }
        StmtKind::Call(_, args) => args.iter().find_map(check_expr).map(|mut v| { v.line = line; v }),
        StmtKind::If(c, then_b, else_b) => {
            from_expr(c)
                .or_else(|| then_b.iter().find_map(check_stmt))
                .or_else(|| else_b.iter().find_map(check_stmt))
        }
        StmtKind::For(_, e, b) | StmtKind::ForEach(_, e, b) | StmtKind::While(e, b) => {
            from_expr(e).or_else(|| b.iter().find_map(check_stmt))
        }
        StmtKind::Try(b, eb, _) => {
            b.iter().find_map(check_stmt).or_else(|| eb.iter().find_map(check_stmt))
        }
        StmtKind::Match(e, arms) => from_expr(e).or_else(|| {
            arms.iter().find_map(|(pats, guard, body)| {
                pats.iter().find_map(check_expr)
                    .or_else(|| guard.as_ref().and_then(check_expr))
                    .or_else(|| body.iter().find_map(check_stmt))
            })
        }),
        StmtKind::At(e, b) => from_expr(e).or_else(|| b.iter().find_map(check_stmt)),
        _ => None,
    }
}

/// 归一化：把顶层 contract 块的子声明合并进第一个 scene 块，并移除 contract 节点。
/// 这样 codegen/tiers/effects 全部读到同一批 Assign，执行路径零改动。
/// 新写法优先：contract 子声明追加到 scene body 末尾，覆盖同名旧裸赋值
/// （codegen 顺序处理，后置值生效）。返回是否发生了合并（用于 warning）。
pub fn normalize_contracts(stmts: &mut Vec<Stmt>) -> bool {
    // 收集所有 contract 块的子声明（保留原行号，预算错误能精确定位）
    let mut merged: Vec<Stmt> = Vec::new();
    for s in stmts.iter() {
        if let StmtKind::Contract(body) = &s.kind {
            merged.extend(body.iter().cloned());
        }
    }
    if merged.is_empty() { return false; }

    // 合并进第一个 scene 块；没有 scene 则按现有机制会报场景缺失（保持原行为）
    let mut scene_body: Option<&mut Vec<Stmt>> = None;
    for s in stmts.iter_mut() {
        if let StmtKind::Scene(_, body) = &mut s.kind {
            scene_body = Some(body);
            break;
        }
    }
    if let Some(body) = scene_body {
        body.extend(merged);
    }

    // 移除 contract 节点（已消费）
    stmts.retain(|s| !matches!(s.kind, StmtKind::Contract(_)));
    true
}

/// 方言清单——给 capabilities() 暴露，AI 写之前就知道两种模式的规则。
pub fn dialect_capabilities() -> Value {
    json!({
        "default": "compatible",
        "syntax": "顶层写 'dialect agx-native' 或 'dialect compatible'（无冒号）",
        "modes": {
            "compatible": "默认：GDScript 语法基底，scene 裸赋值 + contract 块都可用，core 默认层",
            "agx-native": "纯 AGX：强制 contract 块（scene 裸赋值 → E_DIALECT），默认 extended 层，scene JSON 记录 dialect",
        },
        "native_forbidden_in_scene": NATIVE_FORBIDDEN_IN_SCENE,
        "why": "GDScript 兼容层变可选：AGX 自有语法成为主体，但保留兼容模式让旧游戏零回归",
        "rule": "方言只切换契约写法和能力层默认值；安全底线两种模式相同，均无破坏动词",
    })
}

/// 能力层清单——给 capabilities() 暴露，AI 写之前就知道哪些要声明。
pub fn capability_tiers() -> Value {
    json!({
        "default": "core",
        "levels": {
            "core": "默认层：最小能力面，压幻觉最强，旧语法零回归",
            "extended": "扩展层：scene 块写 capability_tier extended 显式开启；更多表达力，按需承担幻觉风险",
        },
        "extended_only_functions": EXTENDED_FUNCS,
        "syntax": "scene 块加一行 'capability_tier extended'（无等号裸赋值）",
        "why": "不是放开安全，是分级发工具：破坏动词(删文件/shell/任意网络)任何层都不存在",
        "rule": "core 层用 extended-only 函数 → 编译期 E_TIER 拒绝，带行号和等价改写建议",
    })
}
