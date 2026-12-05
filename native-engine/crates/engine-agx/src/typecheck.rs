//! 编译期轻量静态类型检查 —— 堵住"编译通过、运行才炸"的假成功。
//!
//! 为什么需要它：VM 的 `Expr::Bin` 在类型不对时运行时报"表达式求不出数字"，
//! AI 编译通过就以为能跑，自检失效。实测至少 9 种错配都是这个模式：
//! 字符串参与算术、向量参与 %/**/比较、数学函数收向量……
//!
//! 策略刻意保守：**只拦静态可确定、且必定运行失败的错配**。
//! - 类型只推断字面量与 `var x = <字面量>` 的局部绑定；查不到就是 Unknown → 放过。
//! - 不推断循环/函数返回/容器元素——那些交给运行时兜底，绝不误伤合法玩法。
//! - `+` 是合法字符串拼接，不拦；向量 `/` `*` 已支持，不拦。
//! 和 effects/tiers 一样扫原始 AST（expand 会丢掉 _update），错误带行号与正确写法。

use crate::parser::{Expr, LambdaBody, Stmt, StmtKind};
use serde_json::{json, Value};
use std::collections::HashMap;

/// 只表示能静态确定的字面类型；Unknown = 不拦。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Ty {
    Num,
    Str,
    Bool,
    Vector,
    Array,
    Dict,
    Unknown,
}

#[derive(Clone, Debug)]
pub struct TypeViolation {
    pub line: usize,
    pub msg: String,
    pub next: String,
}

impl TypeViolation {
    pub fn to_json(&self) -> Value {
        json!({
            "ok": false, "stage": "typecheck", "line": self.line,
            "error": self.msg, "next": self.next,
        })
    }
}

/// 单参/多参数学函数——这些参数必须是数字，传向量必炸且无意义。
fn numeric_fn(name: &str) -> bool {
    matches!(name,
        "sin" | "cos" | "tan" | "sqrt" | "abs" | "floor" | "ceil" | "round"
        | "rad" | "deg" | "asin" | "acos" | "atan" | "atan2" | "log2" | "log10"
        | "ln" | "exp" | "sign" | "hypot" | "pow" | "clamp" | "lerp" | "f32")
}

fn infer(e: &Expr, env: &HashMap<String, Ty>) -> Ty {
    match e {
        Expr::Num(_) => Ty::Num,
        Expr::Str(_) => Ty::Str,
        Expr::Bool(_) => Ty::Bool,
        Expr::Vector3(_, _, _) => Ty::Vector,
        Expr::Array(_) => Ty::Array,
        Expr::Dict(_) => Ty::Dict,
        Expr::Ident(s) => env.get(s).copied().unwrap_or(Ty::Unknown),
        // 一元负号在 parser 里编码成 0 - x，结果必然是数字或向量——
        // 但 x 类型未知时保守返回 Unknown，不误伤。
        Expr::Bin(a, op, b) if op == "-" && matches!(**a, Expr::Num(_)) => infer(b, env),
        _ => Ty::Unknown,
    }
}

/// 检查一个表达式，返回首条确定错配。
fn check_expr(e: &Expr, env: &HashMap<String, Ty>) -> Option<(String, String)> {
    match e {
        Expr::Bin(a, op, b) => {
            let (ta, tb) = (infer(a, env), infer(b, env));
            let str_arith = ta == Ty::Str || tb == Ty::Str;
            let vec_unsupported = ta == Ty::Vector || tb == Ty::Vector;
            let bad = match op.as_str() {
                // + 允许字符串拼接；字符串参与其余算术必炸
                "-" | "*" | "/" | "%" | "**" if str_arith => Some((
                    "字符串不能参与算术运算".into(),
                    "字符串只能 + 拼接；数值运算写数字变量".into(),
                )),
                // 向量只支持 + - * /（逐元素）。其余运算必炸。
                "%" | "**" if vec_unsupported => Some((
                    "向量不支持取模/幂运算".into(),
                    "向量只支持 + - * /；逐元素运算自己拆分量写".into(),
                )),
                ">" | "<" | ">=" | "<=" if vec_unsupported => Some((
                    "向量不能比较大小".into(),
                    "用 length(v) 转成数字再比较".into(),
                )),
                // 字符串和数字比较大小 → VM "比较类型不对"
                ">" | "<" | ">=" | "<=" if str_arith => Some((
                    "字符串不能和数字比较大小".into(),
                    "字符串只支持 == / !=；要排序先转数字".into(),
                )),
                // 字典参与算术：+ 也炸（只有字符串 + 合法）
                "+" | "-" | "*" | "/" | "%" | "**"
                    if ta == Ty::Dict || tb == Ty::Dict => Some((
                    "字典不能参与算术运算".into(),
                    "用 d[key] 取出值再运算".into(),
                )),
                _ => None,
            };
            if bad.is_some() {
                return bad;
            }
            // 递归：先左后右，子节点错配也要抓
            if let Some(x) = check_expr(a, env) { return Some(x); }
            check_expr(b, env)
        }
        Expr::Call(f, args) => {
            // 数学函数收到确定是向量的参数 → 必炸
            if numeric_fn(f) {
                for a in args {
                    if infer(a, env) == Ty::Vector {
                        return Some((
                            format!("函数 {} 的参数不能是向量", f),
                            "向量先拆成分量（v.x/v.y/v.z）再传，或用 length(v)".into(),
                        ));
                    }
                }
            }
            for a in args {
                if let Some(x) = check_expr(a, env) { return Some(x); }
            }
            None
        }
        Expr::Index(a, b) => check_expr(a, env).or_else(|| check_expr(b, env)),
        Expr::Vector3(a, b, c) => {
            for x in [a, b, c] {
                if let Some(e) = check_expr(x, env) { return Some(e); }
            }
            None
        }
        Expr::Array(items) => {
            for x in items {
                if let Some(e) = check_expr(x, env) { return Some(e); }
            }
            None
        }
        Expr::Dict(items) => {
            for (_, x) in items {
                if let Some(e) = check_expr(x, env) { return Some(e); }
            }
            None
        }
        Expr::Ternary(a, b, c) => {
            for x in [a, b, c] {
                if let Some(e) = check_expr(x, env) { return Some(e); }
            }
            None
        }
        Expr::Method(base, _, args) => {
            if let Some(e) = check_expr(base, env) { return Some(e); }
            for a in args {
                if let Some(e) = check_expr(a, env) { return Some(e); }
            }
            None
        }
        Expr::EntityIndex(_, idx, _) => check_expr(idx, env),
        Expr::Lambda(_, _, body) => match body.as_ref() {
            LambdaBody::Expr(e) => check_expr(e, env),
            LambdaBody::Block(_) => None, // 块体内部局部绑定复杂，保守放过
        },
        _ => None,
    }
}

fn check_stmts(stmts: &[Stmt], env: &mut HashMap<String, Ty>) -> Option<TypeViolation> {
    for st in stmts {
        if let Some((msg, next)) = check_expr_stmt(&st.kind, env) {
            return Some(TypeViolation { line: st.line, msg, next });
        }
        // 局部绑定进符号表——让 var d = Vector3(...) 后续 d % 2 被抓到
        match &st.kind {
            StmtKind::Var(name, e, _) | StmtKind::Persist(name, e, _) => {
                env.insert(name.clone(), infer(e, env));
            }
            StmtKind::Const(name, e, _) => {
                env.insert(name.clone(), infer(e, env));
            }
            _ => {}
        }
    }
    None
}

fn check_expr_stmt(kind: &StmtKind, env: &HashMap<String, Ty>) -> Option<(String, String)> {
    match kind {
        StmtKind::Var(_, e, _) | StmtKind::Persist(_, e, _) | StmtKind::Const(_, e, _)
        | StmtKind::Assign(_, e) | StmtKind::Return(e) | StmtKind::Assert(e) => check_expr(e, env),
        StmtKind::Call(_, args) => {
            for a in args {
                if let Some(x) = check_expr(a, env) { return Some(x); }
            }
            None
        }
        // 循环体/分支里的绑定可能依赖运行时，符号表不完整——只检查已有的确定项，
        // 不往 env 写入循环变量，避免误伤。
        StmtKind::ForEach(_, e, _body) => check_expr(e, env),
        StmtKind::Match(e, _) => check_expr(e, env),
        // 深入函数体/场景体——错配绝大多数在 _update 里。
        // 用克隆 env：函数局部变量不污染外层；不确定类型照旧放过。
        StmtKind::Scene(_, body) | StmtKind::Contract(body) => {
            let mut inner = env.clone();
            check_stmts(body, &mut inner).map(|v| (v.msg, v.next))
        }
        StmtKind::Func(_, params, body, defaults) => {
            let mut inner = env.clone();
            // 函数参数类型未知——遮蔽外层同名变量，避免误判
            for p in params {
                inner.insert(p.clone(), Ty::Unknown);
            }
            for (_, e) in defaults {
                if let Some(x) = check_expr(e, &inner) { return Some(x); }
            }
            check_stmts(body, &mut inner).map(|v| (v.msg, v.next))
        }
        _ => None,
    }
}

/// 扫原始 AST，返回首条确定错配。调用方在 expand 之前跑。
pub fn check(ast: &[Stmt]) -> Option<TypeViolation> {
    let mut env: HashMap<String, Ty> = HashMap::new();
    check_stmts(ast, &mut env)
}
