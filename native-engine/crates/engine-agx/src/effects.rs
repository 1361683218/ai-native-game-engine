//! 资源效果系统 —— AGX 的第二层契约（Rust 所有权思想的游戏化版本）。
//!
//! 为什么需要它：
//! 常规引擎把"什么时候能分配资源"交给开发者自觉，提示词约束靠不住。
//! 端到端验收实测过：LLM 把 add_entity 写进 _update，编译过、90 帧过，
//! 350 帧才崩 '__kw' —— 短评估全绿，运行时事故。
//!
//! 这里把资源责任变成编译期契约：每个内置方法有 effect 标签，
//! 每个函数有分配作用域。AI 不需要"记得不在 _update 里建实体"，
//! 语言层根本不让它写——和 Rust 借用检查器同一个思路。

use crate::parser::{Expr, LambdaBody, Stmt, StmtKind};
use serde_json::{json, Value};

/// 资源效果标签
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Effect {
    /// 结构性分配：创建长期存活的实体/光源/粒子发射器。只能在 _ready。
    Alloc,
    /// 每帧瞬态：写变量、移动实体、HUD、事件。_update 的主战场。
    Transient,
    /// 副作用但受控：音效、网络、存档。允许在 _update，但进事件队列由运行时消费。
    Io,
}

/// 方法 → 效果。未列出的默认 Transient（保守：不误伤已有玩法）。
pub fn effect_of(method: &str) -> Effect {
    match method {
        "add_model" | "add_entity" | "add_light" | "add_particles"
        | "add_component" | "frame_subject" => Effect::Alloc,
        "audio_play" | "net_send" | "save_set" | "save_get" | "emit"
        | "print" | "audio_stop" => Effect::Io,
        // 生命周期动词：复用槽位/恢复快照，不增加实体总数，稳态期合法。
        "kill_entity" | "revive_entity" | "reset_scene" | "is_active" => Effect::Transient,
        _ => Effect::Transient,
    }
}

/// IO 类函数（VM 内置，不在 codegen 的 METHODS 白名单里）——
/// 给能力发现用，让 AI 知道 _update 里哪些副作用是合法的。
pub const IO_FUNCTIONS: &[&str] = &[
    "audio_play", "audio_stop", "net_send", "net_peer", "net_alive",
    "save_set", "save_get", "emit", "print",
];

/// v9.0 实体生命周期动词：显式登记为 Transient（_update 合法）。
/// 它们只改已有实体的状态位，不新增实体，所以不破坏"实体数编译期固定"。
pub const LIFECYCLE_FUNCTIONS: &[&str] = &[
    "kill_entity", "revive_entity", "reset_scene", "is_active",
];

/// 作用域：_ready 是分配期，_update 是稳态期。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Scope {
    AllocPhase,
    SteadyPhase,
}

/// 效果违规（带行号 + 可执行修复建议，和封闭词汇表报错同源）
#[derive(Clone, Debug)]
pub struct EffectViolation {
    pub line: usize,
    pub method: String,
    pub scope: Scope,
}

impl EffectViolation {
    pub fn to_json(&self) -> Value {
        let scope = match self.scope {
            Scope::AllocPhase => "_ready",
            Scope::SteadyPhase => "_update",
        };
        json!({
            "ok": false,
            "stage": "effects",
            "code": "E_EFFECT",
            "line": self.line,
            "error": format!("{}() 是结构性分配(alloc)，写在 {} 里会在长跑时产生单调增长",
                             self.method, scope),
            "next": format!("把 {}() 移到 _ready；_update 里用实体池现有 id 改位置/颜色/显隐，\
                             例如把实体移到 y=-100 隐藏，或用 pool_spawn 从预分配池取",
                            self.method),
        })
    }
}

/// 扫描一个函数体，返回首个违规。递归进 if/for/while/try/match/foreach。
pub fn check_scope(body: &[Stmt], scope: Scope) -> Option<EffectViolation> {
    for stmt in body {
        if let Some(v) = check_stmt(stmt, scope) {
            return Some(v);
        }
    }
    None
}

/// 顶层调用名——AGX 的 alloc 方法都是语句或 var 初始化，不做深层嵌套，
/// 所以只识别 Expr::Call 本身即可（保守：不误伤已有合法玩法）。
fn top_call(expr: &Expr) -> Option<&str> {
    match expr {
        Expr::Call(name, _) => Some(name),
        _ => None,
    }
}

/// v10.2：递归检查表达式里的 lambda body 是否含 alloc。
/// lambda 在 map/filter 里会对每个元素调用一次——若 body 含 add_entity，
/// 稳态期（_update）会一帧内分配 N 个实体，正是效果系统要防的单调增长。
fn check_lambda_body(expr: &Expr, scope: Scope, line: usize) -> Option<EffectViolation> {
    if scope != Scope::SteadyPhase { return None; }  // _ready 是分配期，lambda 里 alloc 也合法
    match expr {
        Expr::Lambda(_, _, body) => match &**body {
            LambdaBody::Expr(expr) => {
                // lambda body 顶层就是 alloc 调用
                if let Some(name) = top_call(expr) {
                    if effect_of(name) == Effect::Alloc {
                        return Some(EffectViolation { line, method: name.to_string(), scope });
                    }
                }
                check_lambda_body(expr, scope, line)
            }
            // v10.4 块体：复用语句扫描器，if/局部 var 里的 alloc 一样抓得到
            LambdaBody::Block(stmts) => check_scope(stmts, scope),
        },
        Expr::Call(_, args) | Expr::Method(_, _, args) => {
            args.iter().find_map(|a| check_lambda_body(a, scope, line))
        }
        Expr::Vector3(a, b, c) | Expr::Ternary(a, b, c) => {
            check_lambda_body(a, scope, line)
                .or_else(|| check_lambda_body(b, scope, line))
                .or_else(|| check_lambda_body(c, scope, line))
        }
        Expr::Bin(a, _, b) => check_lambda_body(a, scope, line)
            .or_else(|| check_lambda_body(b, scope, line)),
        Expr::Array(items) => items.iter().find_map(|x| check_lambda_body(x, scope, line)),
        Expr::Dict(pairs) => pairs.iter().find_map(|(_, v)| check_lambda_body(v, scope, line)),
        Expr::Index(a, i) => check_lambda_body(a, scope, line)
            .or_else(|| check_lambda_body(i, scope, line)),
        Expr::EntityIndex(_, i, _) => check_lambda_body(i, scope, line),
        _ => None,
    }
}

fn check_stmt(stmt: &Stmt, scope: Scope) -> Option<EffectViolation> {
    let line = stmt.line;
    let mut violation_from = |name: &str| -> Option<EffectViolation> {
        if scope == Scope::SteadyPhase && effect_of(name) == Effect::Alloc {
            Some(EffectViolation { line, method: name.to_string(), scope })
        } else {
            None
        }
    };

    match &stmt.kind {
        StmtKind::Call(name, args) => violation_from(name)
            .or_else(|| args.iter().find_map(|a| check_lambda_body(a, scope, line))),
        StmtKind::Var(_, expr, _) | StmtKind::Const(_, expr, _) | StmtKind::Return(expr)
        | StmtKind::Assert(expr) | StmtKind::Persist(_, expr, _) | StmtKind::Assign(_, expr) => {
            top_call(expr).and_then(violation_from)
                .or_else(|| check_lambda_body(expr, scope, line))
        }
        StmtKind::If(_, then_body, else_body) => {
            check_scope(then_body, scope).or_else(|| check_scope(else_body, scope))
        }
        StmtKind::For(_, _, body) | StmtKind::ForEach(_, _, body) | StmtKind::While(_, body) => {
            check_scope(body, scope)
        }
        StmtKind::Try(body, except_body, _) => {
            check_scope(body, scope).or_else(|| check_scope(except_body, scope))
        }
        StmtKind::Match(_, arms) => arms.iter()
            .find_map(|(_, _, body)| check_scope(body, scope)),
        StmtKind::At(_, body) => check_scope(body, scope),
        // 用户函数内联后会在 _update 体内展开，这里保守起见也检查
        StmtKind::Func(_, _, body, _) => check_scope(body, scope),
        _ => None,
    }
}

/// 顶层入口：找所有 _update 函数，检查稳态作用域。
pub fn check_source(stmts: &[Stmt]) -> Option<EffectViolation> {
    for stmt in stmts {
        if let StmtKind::Func(name, _, body, _) = &stmt.kind {
            if name == "_update" {
                if let Some(v) = check_scope(body, Scope::SteadyPhase) {
                    return Some(v);
                }
            }
        }
    }
    None
}
