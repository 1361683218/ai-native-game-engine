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

use crate::parser::{Expr, LambdaBody, Stmt, StmtKind, TypeSpec};
use serde_json::{json, Value};
use std::collections::HashMap;

/// 静态类型与类型注解是否可能兼容。只报"确定不兼容"，拿不准返回 true 放过。
/// 对齐 VM 的 type_matches：Float 接受整数；Vector3 与长度3数组同形，故互相放行。
fn annotation_compatible(t: Ty, spec: &TypeSpec) -> bool {
    match spec {
        TypeSpec::Int | TypeSpec::Float => t == Ty::Num || t == Ty::Unknown,
        TypeSpec::Bool => t == Ty::Bool || t == Ty::Unknown,
        TypeSpec::Str => t == Ty::Str || t == Ty::Unknown,
        // Vector3 和 Array 都是 JSON 数组，静态不区分长度——互相放行
        TypeSpec::Array | TypeSpec::Vector3 => {
            matches!(t, Ty::Array | Ty::Vector | Ty::Unknown)
        }
        TypeSpec::Dict => t == Ty::Dict || t == Ty::Unknown,
    }
}

fn annotation_name(spec: &TypeSpec) -> &'static str {
    match spec {
        TypeSpec::Int => "Int", TypeSpec::Float => "Float", TypeSpec::Bool => "Bool",
        TypeSpec::Str => "String", TypeSpec::Array => "Array",
        TypeSpec::Dict => "Dictionary", TypeSpec::Vector3 => "Vector3",
    }
}

/// 实际类型的中文名——对齐 VM 的 type_name，AI 拿到错误能直接理解。
fn ty_name(t: Ty) -> &'static str {
    match t {
        Ty::Num => "数字", Ty::Str => "字符串", Ty::Bool => "布尔",
        Ty::Vector => "向量", Ty::Array => "数组", Ty::Dict => "字典",
        Ty::Unknown => "未知",
    }
}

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

/// 数值函数——参数必须是数字，传向量/字符串/数组/字典必炸。
fn numeric_fn(name: &str) -> bool {
    matches!(name,
        "sin" | "cos" | "tan" | "sqrt" | "abs" | "floor" | "ceil" | "round"
        | "rad" | "deg" | "asin" | "acos" | "atan" | "atan2" | "log2" | "log10"
        | "ln" | "exp" | "sign" | "hypot" | "pow" | "clamp" | "lerp" | "f32"
        | "min" | "max" | "fmod" | "step" | "pingpong" | "__bitnot")
}

/// 向量函数——参数必须是 Vector3，传数字/字符串必炸（as_vec3 失败）。
/// 注意：`length` 作为函数（非 `s.length()` 方法）走的是这里，不是数值函数。
fn vector_fn(name: &str) -> bool {
    matches!(name, "length" | "normalize" | "distance" | "dot" | "cross")
}

/// 类型是否确定不是数字（Unknown 放过——运行时兜底）。
fn definitely_non_num(t: Ty) -> bool {
    matches!(t, Ty::Str | Ty::Bool | Ty::Vector | Ty::Array | Ty::Dict)
}

/// 内建函数的固定参数个数。对齐 VM 的 `vals.len()` 校验——个数不对必炸。
/// 用户自定义 func 可遮蔽内建名，调用方会先排除被遮蔽的名字。
fn builtin_arity(name: &str) -> Option<usize> {
    match name {
        // 1 参
        "sin" | "cos" | "tan" | "sqrt" | "abs" | "floor" | "ceil" | "round"
        | "rad" | "deg" | "asin" | "acos" | "log2" | "log10" | "ln" | "exp"
        | "sign" | "f32" | "fract" | "length" | "normalize" => Some(1),
        // 2 参
        "min" | "max" | "hypot" | "atan2" | "pow" | "fmod" | "step" | "pingpong"
        | "distance" | "dot" | "cross" => Some(2),
        // 3 参
        "clamp" | "lerp" | "smoothstep" => Some(3),
        _ => None,
    }
}

/// 收集用户自定义函数名——它们遮蔽同名内建，arity/类型检查必须跳过。
fn collect_user_funcs(stmts: &[Stmt], out: &mut std::collections::HashSet<String>) {
    for st in stmts {
        match &st.kind {
            StmtKind::Func(name, _, body, _) => {
                out.insert(name.clone());
                collect_user_funcs(body, out);
            }
            StmtKind::Scene(_, body) | StmtKind::Contract(body) => collect_user_funcs(body, out),
            _ => {}
        }
    }
}

/// 检查上下文：变量类型 + 用户自定义函数名（遮蔽内建）。
struct Ctx<'a> {
    env: &'a HashMap<String, Ty>,
    user_funcs: &'a std::collections::HashSet<String>,
}

fn infer(e: &Expr, ctx: &Ctx) -> Ty {
    match e {
        Expr::Num(_) => Ty::Num,
        Expr::Str(_) => Ty::Str,
        Expr::Bool(_) => Ty::Bool,
        Expr::Vector3(_, _, _) => Ty::Vector,
        Expr::Array(_) => Ty::Array,
        Expr::Dict(_) => Ty::Dict,
        Expr::Ident(s) => ctx.env.get(s).copied().unwrap_or(Ty::Unknown),
        // 一元负号在 parser 里编码成 0 - x，结果必然是数字或向量——
        // 但 x 类型未知时保守返回 Unknown，不误伤。
        Expr::Bin(a, op, b) if op == "-" && matches!(**a, Expr::Num(_)) => infer(b, ctx),
        _ => Ty::Unknown,
    }
}

/// 检查一个表达式，返回首条确定错配。
fn check_expr(e: &Expr, ctx: &Ctx) -> Option<(String, String)> {
    match e {
        Expr::Bin(a, op, b) => {
            let (ta, tb) = (infer(a, ctx), infer(b, ctx));
            let str_arith = ta == Ty::Str || tb == Ty::Str;
            let vec_unsupported = ta == Ty::Vector || tb == Ty::Vector;
            // 数组支持 + - * /（VM 当向量逐元素算），但 % ** 和比较大小不支持。
            let array_unsupported = ta == Ty::Array || tb == Ty::Array;
            let container_like = vec_unsupported || array_unsupported || ta == Ty::Dict || tb == Ty::Dict;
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
                // 数组 % ** → VM "表达式求不出数字"
                "%" | "**" if array_unsupported => Some((
                    "数组不支持取模/幂运算".into(),
                    "数组只支持 + - * /（逐元素）；逐元素取模自己拆分量写".into(),
                )),
                // 向量/数组/字典比较大小 → VM "比较类型不对"
                ">" | "<" | ">=" | "<=" if container_like => Some((
                    "向量/数组/字典不能比较大小".into(),
                    "用 length(v) 转成数字，或比较单个分量/元素".into(),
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
                // 逻辑运算的操作数必须能求真假（数字/布尔）。not 编码成 Bool(false) ! x，
                // 左是常量不算，只查右；and/or 两边都查。
                "!" if matches!(tb, Ty::Str | Ty::Vector | Ty::Array | Ty::Dict) => Some((
                    "not 的操作数必须是布尔或数字".into(),
                    "用比较表达式如 not (i > 3)".into(),
                )),
                "and" | "or"
                    if matches!(ta, Ty::Str | Ty::Vector | Ty::Array | Ty::Dict)
                    || matches!(tb, Ty::Str | Ty::Vector | Ty::Array | Ty::Dict) => Some((
                    "and/or 的操作数必须是布尔或数字".into(),
                    "用比较表达式如 (i > 3) and (j < 5)".into(),
                )),
                _ => None,
            };
            if bad.is_some() {
                return bad;
            }
            // 递归：先左后右，子节点错配也要抓
            if let Some(x) = check_expr(a, ctx) { return Some(x); }
            check_expr(b, ctx)
        }
        Expr::Call(f, args) => {
            // 用户自定义 func 遮蔽内建时，按用户函数的签名（静态未知）放过，不按内建 arity 检查。
            let shadowed = ctx.user_funcs.contains(f);
            if !shadowed {
                if let Some(want) = builtin_arity(f) {
                    if args.len() != want {
                        return Some((
                            format!("函数 {} 需要 {} 个参数，实际给了 {}", f, want, args.len()),
                            format!("写成 {}({})", f,
                                    (0..want).map(|i| format!("a{}", i)).collect::<Vec<_>>().join(", ")),
                        ));
                    }
                }
            }
            // 数值函数：参数是数字，传向量/字符串/数组/字典 → VM "参数需要数字"
            if numeric_fn(f) && !shadowed {
                for a in args {
                    if definitely_non_num(infer(a, ctx)) {
                        return Some((
                            format!("函数 {} 的参数必须是数字", f),
                            "向量拆分量（v.x/v.y/v.z）或 length(v)；字符串转数字再传".into(),
                        ));
                    }
                }
            }
            // 向量函数：参数必须是 Vector3，传数字/字符串 → VM "期望 Vector3"。
            // 数组放行（长度 3 的数组就是 Vector3，静态无法确定长度，交给运行时）。
            if vector_fn(f) && !shadowed {
                for a in args {
                    let t = infer(a, ctx);
                    if matches!(t, Ty::Num | Ty::Str | Ty::Bool | Ty::Dict) {
                        return Some((
                            format!("函数 {} 的参数必须是 Vector3", f),
                            format!("用 Vector3(x, y, z) 构造，或传向量变量；当前是 {:?}", t),
                        ));
                    }
                }
            }
            for a in args {
                if let Some(x) = check_expr(a, ctx) { return Some(x); }
            }
            None
        }
        Expr::Index(a, b) => {
            let tb = infer(b, ctx);
            let ta = infer(a, ctx);
            // 字符串不支持下标访问（s[0] → VM "下标访问类型不对"）
            if ta == Ty::Str {
                return Some((
                    "字符串不支持下标访问".into(),
                    "用 substr(s, i, n) 或 split 取子串".into(),
                ));
            }
            // 数组下标只接受数字。bool 旧写法能写不能读（行为分裂），一并收紧。
            if ta == Ty::Array && matches!(tb, Ty::Str | Ty::Bool | Ty::Vector | Ty::Array | Ty::Dict) {
                return Some((
                    "数组下标必须是数字".into(),
                    "用 arr[i]，i 是整数变量；bool/字符串/向量都不能当下标".into(),
                ));
            }
            check_expr(a, ctx).or_else(|| check_expr(b, ctx))
        }
        Expr::Vector3(a, b, c) => {
            for x in [a, b, c] {
                if let Some(e) = check_expr(x, ctx) { return Some(e); }
            }
            None
        }
        Expr::Array(items) => {
            for x in items {
                if let Some(e) = check_expr(x, ctx) { return Some(e); }
            }
            None
        }
        Expr::Dict(items) => {
            for (_, x) in items {
                if let Some(e) = check_expr(x, ctx) { return Some(e); }
            }
            None
        }
        Expr::Ternary(a, b, c) => {
            for x in [a, b, c] {
                if let Some(e) = check_expr(x, ctx) { return Some(e); }
            }
            None
        }
        Expr::Method(base, _, args) => {
            if let Some(e) = check_expr(base, ctx) { return Some(e); }
            for a in args {
                if let Some(e) = check_expr(a, ctx) { return Some(e); }
            }
            None
        }
        Expr::EntityIndex(_, idx, _) => check_expr(idx, ctx),
        Expr::Lambda(_, _, body) => match body.as_ref() {
            LambdaBody::Expr(e) => check_expr(e, ctx),
            LambdaBody::Block(_) => None, // 块体内部局部绑定复杂，保守放过
        },
        _ => None,
    }
}

fn check_stmts(stmts: &[Stmt], env: &mut HashMap<String, Ty>,
               user_funcs: &std::collections::HashSet<String>) -> Option<TypeViolation> {
    for st in stmts {
        if let Some(v) = check_stmt(st, env, user_funcs) {
            return Some(v);
        }
        // 局部绑定进符号表——让 var d = Vector3(...) 后续 d % 2 被抓到
        let ctx = Ctx { env, user_funcs };
        match &st.kind {
            StmtKind::Var(name, e, _) | StmtKind::Persist(name, e, _) => {
                env.insert(name.clone(), infer(e, &ctx));
            }
            StmtKind::Const(name, e, _) => {
                env.insert(name.clone(), infer(e, &ctx));
            }
            _ => {}
        }
    }
    None
}

/// 检查单条语句。返回带真实行号的违规——递归进 Func/Scene 时保留内层语句自己的行，
/// 不能用外层定义行覆盖（否则 _update 里的错配总报到 func 那一行）。
fn check_stmt(st: &Stmt, env: &HashMap<String, Ty>,
              user_funcs: &std::collections::HashSet<String>) -> Option<TypeViolation> {
    let ctx = Ctx { env, user_funcs };
    let at = |msg: String, next: String| Some(TypeViolation { line: st.line, msg, next });
    match &st.kind {
        StmtKind::Var(_, e, ty) | StmtKind::Persist(_, e, ty) | StmtKind::Const(_, e, ty) => {
            if let Some(spec) = ty {
                let t = infer(e, &ctx);
                if !annotation_compatible(t, spec) {
                    return at(
                        format!("类型注解不符：声明为 {}，实际是 {}", annotation_name(spec), ty_name(t)),
                        format!("把值改成 {} 类型，或去掉类型注解", annotation_name(spec)),
                    );
                }
            }
            check_expr(e, &ctx).and_then(|(msg, next)| at(msg, next))
        }
        StmtKind::Assign(_, e) | StmtKind::Return(e) | StmtKind::Assert(e) => {
            check_expr(e, &ctx).and_then(|(msg, next)| at(msg, next))
        }
        StmtKind::Call(_, args) => {
            for a in args {
                if let Some(x) = check_expr(a, &ctx) { return at(x.0, x.1); }
            }
            None
        }
        // 循环体/分支里的绑定可能依赖运行时，符号表不完整——只检查已有的确定项，
        // 不往 env 写入循环变量，避免误伤。
        StmtKind::ForEach(_, e, _body) => check_expr(e, &ctx).and_then(|(msg, next)| at(msg, next)),
        StmtKind::Match(e, _) => check_expr(e, &ctx).and_then(|(msg, next)| at(msg, next)),
        // 深入函数体/场景体——错配绝大多数在 _update 里。
        // 用克隆 env：函数局部变量不污染外层；内层违规带自己的行号。
        StmtKind::Scene(_, body) | StmtKind::Contract(body) => {
            let mut inner = env.clone();
            check_stmts(body, &mut inner, user_funcs)
        }
        StmtKind::Func(_, params, body, defaults) => {
            let mut inner = env.clone();
            // 函数参数类型未知——遮蔽外层同名变量，避免误判
            for p in params {
                inner.insert(p.clone(), Ty::Unknown);
            }
            let inner_ctx = Ctx { env: &inner, user_funcs };
            for (_, e) in defaults {
                if let Some(x) = check_expr(e, &inner_ctx) { return at(x.0, x.1); }
            }
            check_stmts(body, &mut inner, user_funcs)
        }
        _ => None,
    }
}

/// 扫原始 AST，返回首条确定错配。调用方在 expand 之前跑。
pub fn check(ast: &[Stmt]) -> Option<TypeViolation> {
    // 用户自定义 func 可遮蔽内建名（如 func sqrt(a,b)），被遮蔽的名字不按内建 arity/类型检查。
    let mut user_funcs = std::collections::HashSet::new();
    collect_user_funcs(ast, &mut user_funcs);
    let mut env: HashMap<String, Ty> = HashMap::new();
    check_stmts(ast, &mut env, &user_funcs)
}
