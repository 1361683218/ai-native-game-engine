//! AGX 控制流展开 —— 编译期把 if/for 摊平成确定语句。
//! 场景是数据，引擎是解释器：不能留运行时分支，所以循环/条件在编译时求值。
//! 这样 AI 写 for 循环摆 8 盏灯，编译出来就是 8 条确定赋值——没有运行时不确定性。

use std::collections::HashMap;
use super::parser::{Expr, Stmt, StmtKind};

/// GDScript 风格裸词字面量：这些 Ident 没加引号也算字符串常量。
/// 除此之外未绑定的 Ident 一律视为错误，绝不静默当字面量比较（那会导致恒假的隐形 bug）。
const BARE_LITERALS: &[&str] = &[
    "night", "day", "sunset", "studio",                       // mood
    "hero", "closeup", "establish", "orbit", "steady",        // shot
    "draft", "final",                                          // quality
];

fn is_bare_literal(s: &str) -> bool {
    BARE_LITERALS.contains(&s)
}

#[derive(Clone, Debug)]
pub struct ExpandError {
    pub line: usize,
    pub msg: String,
    pub next: String,
}

/// 环境值：数字或字符串。scene 头的 mood/shot 是字符串常量，
/// 不存进去的话 `if mood == night` 会把两边当裸 Ident 直接比字符串，永远为假。
#[derive(Clone, Debug)]
enum Val {
    Num(f64),
    Str(String),
    Array(Vec<Expr>),
    Dict(Vec<(String, Expr)>),
    Func(Vec<String>, Vec<Stmt>),  // 用户函数：参数名 + 函数体
}
type Env = HashMap<String, Val>;

/// 把表达式里的变量（Ident）替换成环境里的数值
fn subst(e: &Expr, env: &Env) -> Expr {
    match e {
        Expr::Num(n) => Expr::Num(*n),
        Expr::Str(s) => Expr::Str(s.clone()),
        Expr::Bool(b) => Expr::Bool(*b),
        Expr::Ident(s) => match env.get(s) {
            Some(Val::Num(n)) => Expr::Num(*n),
            Some(Val::Str(v)) => Expr::Str(v.clone()),
            Some(Val::Array(a)) => Expr::Array(a.clone()),
            Some(Val::Dict(d)) => Expr::Dict(d.clone()),
            Some(Val::Func(_, _)) => Expr::Ident(s.clone()),  // 函数引用保留
            None => Expr::Ident(s.clone()),
        },
        Expr::Vector3(a, b, c) => Expr::Vector3(
            Box::new(subst(a, env)), Box::new(subst(b, env)), Box::new(subst(c, env))),
        Expr::Call(f, args) => {
            // 用户函数：内联展开，return 值折叠进表达式。
            // 失败（递归过深/参数不符）绝不 fallback 成普通 Call——那会让 eval_num 再次调用，无限循环。
            if let Some(Val::Func(params, body)) = env.get(f) {
                match call_user_func(f, args, params, body, env) {
                    Some(ret) => return subst(&ret, env),
                    None => return Expr::Call("__func_error".into(), vec![Expr::Str(f.clone())]),
                }
            }
            let sa: Vec<Expr> = args.iter().map(|a| subst(a, env)).collect();
            // 数学函数：参数确定就折叠成数字（AI 写 sin/cos/sqrt 做连续散布）
            let folded = Expr::Call(f.clone(), sa.clone());
            if matches!(f.as_str(), "sin"|"cos"|"tan"|"sqrt"|"floor"|"ceil"|"round"|"abs"
                       |"rad"|"deg"|"min"|"max"|"pow"|"pi"|"atan2"|"asin"|"acos"
                       |"log2"|"log10"|"ln"|"exp"|"clamp"|"lerp"|"sign"|"hypot"|"f32") {
                if let Some(n) = eval_num(&folded, env) { return Expr::Num(n); }
            }
            // str(x)：编译期数字/字符串 → 字符串。让 for 循环能生成唯一实体名：
            //   add_entity("bot" + str(i), ...)  →  bot0 / bot1 / bot2
            if f == "str" && sa.len() == 1 {
                let s = match &sa[0] {
                    Expr::Num(n) => Some(if n.fract() == 0.0 { format!("{}", *n as i64) } else { format!("{}", n) }),
                    Expr::Str(s) => Some(s.clone()),
                    Expr::Bool(b) => Some(b.to_string()),
                    _ => None,
                };
                if let Some(s) = s { return Expr::Str(s); }
            }
            folded
        }
        Expr::Array(items) => Expr::Array(items.iter().map(|x| subst(x, env)).collect()),
        Expr::Dict(pairs) => Expr::Dict(pairs.iter().map(|(k, v)| (k.clone(), subst(v, env))).collect()),
        Expr::Path(p) => Expr::Path(p.clone()),  // 点分路径是运行时概念，编译期保留
        // 实体索引：base/path 是名字，只有 index 里的循环变量需要替换。
        Expr::EntityIndex(base, idx, path) => Expr::EntityIndex(base.clone(), Box::new(subst(idx, env)), path.clone()),
        Expr::Ternary(t, c, f) => Expr::Ternary(
            Box::new(subst(t, env)), Box::new(subst(c, env)), Box::new(subst(f, env))),
        Expr::Method(base, m, args) => Expr::Method(Box::new(subst(base, env)), m.clone(),
            args.iter().map(|a| subst(a, env)).collect()),
        Expr::Index(a, i) => {
            let sa = subst(a, env);
            let si = subst(i, env);
            // 常量下标折叠：a[2] / d["k"] 在编译期求出值
            match eval_index(&sa, &si, env) {
                Some(Expr::Num(n)) => Expr::Num(n),
                Some(Expr::Str(s)) => Expr::Str(s),
                Some(Expr::Bool(b)) => Expr::Bool(b),
                _ => Expr::Index(Box::new(sa), Box::new(si)),
            }
        }
        Expr::Bin(a, op, b) => {
            let sa = subst(a, env);
            let sb = subst(b, env);
            // 常量折叠：2 * i(循环变量) → 确定数字，让场景完全静态
            if op == "+" || op == "-" || op == "*" || op == "/" || op == "%" {
                if let (Some(x), Some(y)) = (eval_num(&sa, env), eval_num(&sb, env)) {
                    let v = match op.as_str() {
                        "+" => x + y, "-" => x - y, "*" => x * y,
                        "/" if y != 0.0 => x / y,
                        "%" if y != 0.0 => x % y,
                        _ => return Expr::Bin(Box::new(sa), op.clone(), Box::new(sb)),
                    };
                    return Expr::Num(v);
                }
                // 字符串拼接："bot" + str(i) → "bot0"。用于 for 展开生成唯一 id。
                if op == "+" {
                    if let (Expr::Str(x), Expr::Str(y)) = (&sa, &sb) {
                        return Expr::Str(format!("{}{}", x, y));
                    }
                }
            }
            Expr::Bin(Box::new(sa), op.clone(), Box::new(sb))
        }
        // lambda 参数遮蔽循环变量：编译期展开不深入 lambda body，保留原样
        Expr::Lambda(_, _, _) => e.clone(),
    }
}

// 函数内联递归深度保护——AI 写无限递归不该炸编译器
thread_local! {
    /// 函数内联递归深度保护——AI 写无限递归不该炸编译器
    static CALL_DEPTH: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

fn call_user_func(
    _name: &str,
    args: &[Expr],
    params: &[String],
    body: &[Stmt],
    env: &Env,
) -> Option<Expr> {
    // 深度保护：进入 +1，退出 -1（用 guard 保证 panic 也不泄漏）
    let depth = CALL_DEPTH.with(|d| { let n = d.get() + 1; d.set(n); n });
    struct Guard;
    impl Drop for Guard { fn drop(&mut self) { CALL_DEPTH.with(|d| d.set(d.get().saturating_sub(1))); } }
    let _guard = Guard;
    // 16 层足够表达四叉树/斐波那契等真实递归；再深在 Rust 栈上会溢出
    if depth > 16 { return None; }
    if args.len() != params.len() { return None; }
    let mut local = env.clone();
    for (p, a) in params.iter().zip(args.iter()) {
        let v = subst(a, env);
        let val = match v {
            Expr::Num(n) => Val::Num(n),
            Expr::Str(s) => Val::Str(s),
            Expr::Array(a) => Val::Array(a),
            Expr::Dict(d) => Val::Dict(d),
            other => Val::Str(format!("{:?}", other)),
        };
        local.insert(p.clone(), val);
    }
    // 展开函数体（会处理内部的 if/for/递归），找到 return
    let expanded = expand_with(body, &mut local, 0).ok()?;
    find_return(&expanded)
}

/// 从展开后的语句里找 return 表达式（取第一个）
fn find_return(ss: &[Stmt]) -> Option<Expr> {
    for s in ss {
        match &s.kind {
            StmtKind::Return(e) => return Some(e.clone()),
            StmtKind::If(_, then, els) => {
                if let Some(e) = find_return(then) { return Some(e); }
                if let Some(e) = find_return(els) { return Some(e); }
            }
            _ => {}
        }
    }
    None
}

/// 下标访问求值：数组按数字索引，字典按字符串 key。
/// 返回 None 表示求不出（越界/key 不存在/类型不对），由调用方决定报错。
fn eval_index(base: &Expr, idx: &Expr, env: &Env) -> Option<Expr> {
    // base 在 subst 后已是字面量（数组/字典变量已展开）
    match base {
        Expr::Array(items) => {
            let i = eval_num(idx, env)? as isize;
            if i < 0 || i as usize >= items.len() { return None; }
            Some(items[i as usize].clone())
        }
        Expr::Dict(pairs) => {
            let key = match idx {
                Expr::Str(s) => s.clone(),
                Expr::Ident(s) => env.get(s).and_then(|v| match v { Val::Str(x) => Some(x.clone()), _ => None }).unwrap_or_else(|| s.clone()),
                _ => return None,
            };
            pairs.iter().find(|(k, _)| *k == key).map(|(_, v)| v.clone())
        }
        _ => None,
    }
}

fn eval_num(e: &Expr, env: &Env) -> Option<f64> {
    match e {
        Expr::Num(n) => Some(*n),
        Expr::Ident(s) => match env.get(s) { Some(Val::Num(n)) => Some(*n), _ => None },
        Expr::Bin(a, op, b) => {
            let (x, y) = (eval_num(a, env)?, eval_num(b, env)?);
            match op.as_str() {
                "+" => Some(x + y), "-" => Some(x - y),
                "*" => Some(x * y), "/" if y != 0.0 => Some(x / y),
                "%" if y != 0.0 => Some(x % y),
                _ => None,
            }
        }
        // 数学库：编译期常量折叠，让 AI 能写连续圆形/锥形散布，不必用整点近似
        Expr::Call(f, args) => {
            // 用户函数优先：env 里存着 Val::Func 的就是 AI 自己定义的函数
            if let Some(Val::Func(params, body)) = env.get(f) {
                if let Some(ret) = call_user_func(f, args, params, body, env) {
                    return eval_num(&ret, env);
                }
                return None;
            }
            let f = f.as_str();
            let unary = |args: &Vec<Expr>| -> Option<f64> {
                if args.len() != 1 { return None; }
                let x = eval_num(&args[0], env)?;
                Some(match f {
                    "sin" => x.sin(), "cos" => x.cos(), "tan" => x.tan(),
                    "sqrt" => x.sqrt(), "floor" => x.floor(), "ceil" => x.ceil(),
                    "round" => x.round(), "abs" => x.abs(),
                    "rad" => x.to_radians(), "deg" => x.to_degrees(),
                    "asin" => x.asin(), "acos" => x.acos(),
                    "log2" => x.log2(), "log10" => x.log10(), "ln" => x.ln(),
                    "exp" => x.exp(), "sign" => x.signum(),
                    "f32" => (x as f32) as f64,   // 模拟 float32 量化，验证原点重定位
                    _ => return None,
                })
            };
            match f {
                "sin" | "cos" | "tan" | "sqrt" | "floor" | "ceil" | "round" | "abs" | "rad" | "deg"
                | "asin" | "acos" | "log2" | "log10" | "ln" | "exp" | "sign" | "f32" => unary(args),
                "min" | "max" | "hypot" | "atan2" | "pow" => {
                    if args.len() != 2 { return None; }
                    let (x, y) = (eval_num(&args[0], env)?, eval_num(&args[1], env)?);
                    Some(match f {
                        "min" => x.min(y), "max" => x.max(y),
                        "hypot" => x.hypot(y), "atan2" => x.atan2(y),
                        "pow" => x.powf(y), _ => unreachable!(),
                    })
                }
                "clamp" => {
                    if args.len() != 3 { return None; }
                    Some(eval_num(&args[0], env)?.clamp(eval_num(&args[1], env)?, eval_num(&args[2], env)?))
                }
                "lerp" => {
                    if args.len() != 3 { return None; }
                    let (a, b, t) = (eval_num(&args[0], env)?, eval_num(&args[1], env)?, eval_num(&args[2], env)?);
                    Some(a + (b - a) * t)
                }
                "pi" => Some(std::f64::consts::PI),
                _ => None,
            }
        }
        _ => None,
    }
}

fn eval_bool(e: &Expr, env: &Env) -> Option<bool> {
    match e {
        Expr::Bool(b) => Some(*b),
        Expr::Num(n) => Some(*n != 0.0),
        Expr::Ident(s) => match env.get(s) {
            Some(Val::Num(n)) => Some(*n != 0.0),
            // 裸词字符串（如 mood==night 里的 night）当真值：非空即真
            Some(Val::Str(v)) => Some(!v.is_empty()),
            Some(Val::Array(a)) => Some(!a.is_empty()),
            Some(Val::Dict(d)) => Some(!d.is_empty()),
            Some(Val::Func(_, _)) => None,
            None => None,
        },
        Expr::Bin(a, op, b) => {
            match op.as_str() {
                "and" => Some(eval_bool(a, env)? && eval_bool(b, env)?),
                "or" => Some(eval_bool(a, env)? || eval_bool(b, env)?),
                "!" => Some(!eval_bool(b, env)?),
                ">" | "<" | ">=" | "<=" | "==" | "!=" => {
                    // 先试数值比较
                    if let (Some(x), Some(y)) = (eval_num(a, env), eval_num(b, env)) {
                        return Some(match op.as_str() {
                            ">" => x > y, "<" => x < y, ">=" => x >= y, "<=" => x <= y,
                            "==" => (x - y).abs() < 1e-9, "!=" => (x - y).abs() >= 1e-9,
                            _ => unreachable!(),
                        });
                    }
                    // 再试字符串比较（mood == night 这类）
                    // 关键：Ident 先查 env（mood 是 scene 头注入的字符串常量），
                    // 查不到才当裸字面量（night 没加引号也是合法写法）。
                    fn as_str<'a>(e: &'a Expr, env: &'a Env) -> Option<String> {
                        match e {
                            Expr::Str(s) => Some(s.clone()),
                            Expr::Ident(s) => match env.get(s) {
                                Some(Val::Str(v)) => Some(v.clone()),
                                _ => Some(s.clone()),  // 裸字面量
                            },
                            _ => None,
                        }
                    }
                    if let (Some(x), Some(y)) = (as_str(a, env), as_str(b, env)) {
                        return Some(match op.as_str() {
                            "==" => x == y, "!=" => x != y,
                            _ => false,
                        });
                    }
                    None
                }
                _ => None,
            }
        }
        _ => None,
    }
}

/// 找出表达式里未绑定的标识符（不在 env、也不是裸字面量）。
/// 用来在编译期拦下 `if foo == bar` 这类静默假——AI 拼错变量名时最危险。
fn find_unbound<'a>(e: &'a Expr, env: &Env, out: &mut Vec<&'a str>) {
    match e {
        Expr::Ident(s) => {
            if !env.contains_key(s) && !is_bare_literal(s) && !matches!(s.as_str(), "true" | "false") {
                out.push(s);
            }
        }
        Expr::Vector3(a, b, c) => { find_unbound(a, env, out); find_unbound(b, env, out); find_unbound(c, env, out); }
        Expr::Call(f, args) => {
            // __kw 的第一个参数是键名（字符串），不是变量；其余参数要查
            if *f == "__kw" {
                for a in args.iter().skip(1) { find_unbound(a, env, out); }
            } else {
                for a in args { find_unbound(a, env, out); }
            }
        }
        Expr::Bin(a, _, b) => { find_unbound(a, env, out); find_unbound(b, env, out); }
        Expr::Array(items) => for x in items { find_unbound(x, env, out); },
        Expr::Dict(pairs) => for (_, v) in pairs { find_unbound(v, env, out); },
        Expr::Index(a, i) => { find_unbound(a, env, out); find_unbound(i, env, out); }
        Expr::Path(_) => {}  // 运行时路径读取，编译期不检查
        Expr::EntityIndex(_, idx, _) => find_unbound(idx, env, out),
        _ => {}
    }
}

/// 递归展开语句列表，摊平控制流。
pub fn expand(ss: &[Stmt]) -> Result<Vec<Stmt>, ExpandError> {
    let mut env = Env::new();
    // 先预收集所有用户函数——不管定义顺序，_ready 里都能调用后面的辅助函数
    for s in ss {
        if let StmtKind::Func(name, params, body, _) = &s.kind {
            if name != "_ready" {
                env.insert(name.clone(), Val::Func(params.clone(), body.clone()));
            }
        }
    }
    // 先扫全部 scene 头，把 mood/shot/quality/subject 注入环境。
    // 必须在展开 Func 之前做——If 条件在 Func 里，引用 scene 头的常量。
    for s in ss {
        if let StmtKind::Scene(_, body) = &s.kind {
            for item in body {
                if let StmtKind::Assign(path, e) = &item.kind {
                    if matches!(path.as_str(), "mood" | "shot" | "quality" | "subject") {
                        let v = match e {
                            Expr::Str(v) | Expr::Ident(v) => Some(v.clone()),
                            _ => None,
                        };
                        if let Some(v) = v { env.insert(path.clone(), Val::Str(v)); }
                    }
                }
            }
        }
    }
    expand_with(ss, &mut env, 0)
}

fn expand_with(ss: &[Stmt], env: &mut Env, depth: usize) -> Result<Vec<Stmt>, ExpandError> {
    let mut out = Vec::new();
    for s in ss {
        match &s.kind {
            // contract 块在 compile_source 归一化阶段已合并进 scene，这里不应再出现；
            // 保守丢弃，避免 expand 后的 AST 残留声明节点。
            StmtKind::Contract(_) | StmtKind::Dialect(_) => {}
            // 解构应在 compile_source 早期降糖成普通 Var/ForEach；残留说明管线漏了一步。
            StmtKind::Destructure(_, _) | StmtKind::ForEachDestructure(_, _, _) => {
                return Err(ExpandError {
                    line: s.line,
                    msg: "解构语法必须先降糖".into(),
                    next: "确认编译管线调用了 parser::lower_destructuring".into(),
                });
            }
            StmtKind::Scene(name, body) => {
                out.push(Stmt::at(s.line, StmtKind::Scene(name.clone(), expand_with(body, env, depth)?)));
            }
            StmtKind::Func(name, params, body, defaults) => {
                if name == "_ready" {
                    // 入口函数：body 正常展开，摊平到顶层执行
                    out.push(Stmt::at(s.line, StmtKind::Func(name.clone(), params.clone(),
                        expand_with(body, env, depth)?, defaults.clone())));
                } else {
                    // 用户函数：存进环境供调用时内联，不在这里执行
                    env.insert(name.clone(), Val::Func(params.clone(), body.clone()));
                }
            }
            StmtKind::Persist(name, e, _ty) => {
                // persist 是 VM 专用：跨帧状态，编译期保留不执行
                out.push(Stmt::at(s.line, StmtKind::Persist(name.clone(), subst(e, env), None)));
            }
            StmtKind::Return(e) => {
                // 保留 return（求值后），调用时 find_return 从这里取；codegen 会忽略它
                out.push(Stmt::at(s.line, StmtKind::Return(subst(e, env))));
            }
            StmtKind::While(_, _) | StmtKind::Break | StmtKind::Continue | StmtKind::Try(_, _, _) => {
                // while/break/continue/try 是运行时语句，编译期不能展开成确定场景——明确拒绝，
                // 引导 AI 用 _update(dt) 里的运行时逻辑（VM），不静默忽略。
                return Err(ExpandError {
                    line: s.line,
                    msg: "while/break/continue/try 不能在编译期展开（会生成不确定场景）".into(),
                    next: "把它们放进 func _update(dt): 由运行时 VM 逐帧执行；静态重复用 for i in range(n)".into(),
                });
            }
            StmtKind::At(e, body) => {
                out.push(Stmt::at(s.line, StmtKind::At(subst(e, env), expand_with(body, env, depth)?)));
            }
            StmtKind::If(cond, then, els) => {
                // 静默假的根源：条件里有未绑定标识符。必须当场报错，不猜 false。
                let substituted = subst(cond, env);
                let mut unbound = Vec::new();
                find_unbound(&substituted, env, &mut unbound);
                if !unbound.is_empty() {
                    return Err(ExpandError {
                        line: s.line,
                        msg: format!("条件里有未定义的标识符: {}", unbound.join(", ")),
                        next: "用 scene 头定义的常量（如 mood）、带引号字面量（如 'night'）或已定义变量".into(),
                    });
                }
                let c = eval_bool(&substituted, env).ok_or_else(|| ExpandError {
                    line: s.line,
                    msg: "条件求不出真假".into(),
                    next: "条件用数字比较或字符串比较（如 22 >= 18 / mood == night）".into(),
                })?;
                let chosen = if c { then } else { els };
                out.extend(expand_with(chosen, env, depth)?);
            }
            StmtKind::For(name, range, body) => {
                let substituted = subst(range, env);
                let mut unbound = Vec::new();
                find_unbound(&substituted, env, &mut unbound);
                if !unbound.is_empty() {
                    return Err(ExpandError {
                        line: s.line,
                        msg: format!("range 里有未定义的标识符: {}", unbound.join(", ")),
                        next: "range 用数字或已定义变量，如 range(4)".into(),
                    });
                }
                // v0.6 range(a,b,step)：编译期展开 start..<end 步长 step
                let (start, n, step) = match &substituted {
                    Expr::Call(f, args) if f == "__range" => {
                        let nums: Option<Vec<f64>> = args.iter().map(|a| eval_num(a, env)).collect();
                        let nums = nums.ok_or_else(|| ExpandError {
                            line: s.line, msg: "range 参数求不出数字".into(),
                            next: "range(1, 5, 2) 的参数都要是数字或已定义变量".into(),
                        })?;
                        let (a, b, st) = match nums.len() {
                            2 => (nums[0], nums[1], 1.0),
                            3 => (nums[0], nums[1], nums[2]),
                            _ => return Err(ExpandError { line: s.line, msg: "range 参数个数不对".into(),
                                next: "range(a,b) 或 range(a,b,step)".into() }),
                        };
                        if st == 0.0 { return Err(ExpandError { line: s.line, msg: "range step 不能为 0".into(),
                            next: "step 用正数或负数".into() }); }
                        let cnt = if st > 0.0 { ((b - a) / st).ceil() } else { ((a - b) / (-st)).ceil() };
                        (a, cnt.max(0.0) as i64, st)
                    }
                    _ => {
                        let n = eval_num(&substituted, env).ok_or_else(|| ExpandError {
                            line: s.line, msg: "range 求不出次数".into(),
                            next: "写 range(4) 这样的数字".into(),
                        })? as i64;
                        (0.0, n, 1.0)
                    }
                };
                // 上限保护：AI 写 range(100000) 不该炸编译器
                let n = n.clamp(0, 512);
                for i in 0..n {
                    env.insert(name.clone(), Val::Num(start + i as f64 * step));
                    out.extend(expand_with(body, env, depth)?);
                }
                env.remove(name);
            }
            // v0.8 const：编译期常量，注入 env 供后续表达式引用
            StmtKind::Const(name, e, _ty) => {
                let e2 = subst(e, env);
                match &e2 {
                    Expr::Num(n) => { env.insert(name.clone(), Val::Num(*n)); }
                    Expr::Str(v) => { env.insert(name.clone(), Val::Str(v.clone())); }
                    Expr::Bool(b) => { env.insert(name.clone(), Val::Num(if *b { 1.0 } else { 0.0 })); }
                    _ => {}
                }
                out.push(Stmt::at(s.line, StmtKind::Const(name.clone(), e2, None)));
            }
            // v0.9 signal：编译期声明，运行时无需执行——直接丢弃
            StmtKind::Signal(_) => {}
            // v0.8 match：编译期求值 subject，选中第一个匹配分支展开
            StmtKind::Match(subject, arms) => {
                let sub = subst(subject, env);
                let mut chosen: Option<&Vec<Stmt>> = None;
                let mut wildcard: Option<&Vec<Stmt>> = None;
                for (pats, guard, body) in arms {
                    for p in pats {
                        if let Expr::Ident(s) = p {
                            if s == "_" { wildcard = Some(body); continue; }
                        }
                        let pv = subst(p, env);
                        let hit = match (&sub, &pv) {
                            (Expr::Num(a), Expr::Num(b)) => (a - b).abs() < 1e-9,
                            (Expr::Str(a), Expr::Str(b)) => a == b,
                            (Expr::Bool(a), Expr::Bool(b)) => a == b,
                            _ => false,
                        };
                        // v0.9 when 守卫：模式命中后还要满足 guard（编译期求值）
                        let guard_ok = match guard {
                            Some(g) => match eval_num(&subst(g, env), env) {
                                Some(v) => v != 0.0,
                                None => false,  // 求不出就当不满足（编译期保守）
                            },
                            None => true,
                        };
                        if hit && guard_ok { chosen = Some(body); break; }
                    }
                    if chosen.is_some() { break; }
                }
                let body = chosen.or(wildcard);
                if let Some(b) = body { out.extend(expand_with(b, env, depth)?); }
            }
            // v0.8 for x in arr：编译期展开（数组常量）；运行时的交给 VM
            StmtKind::ForEach(name, iterable, body) => {
                let it = subst(iterable, env);
                match it {
                    Expr::Array(items) => {
                        for item in items {
                            env.insert(name.clone(), match item {
                                Expr::Num(n) => Val::Num(n), Expr::Str(s) => Val::Str(s),
                                other => Val::Str(format!("{:?}", other)),
                            });
                            out.extend(expand_with(body, env, depth)?);
                        }
                        env.remove(name);
                    }
                    other => {
                        // 运行时容器：保留 ForEach 给 VM
                        out.push(Stmt::at(s.line, StmtKind::ForEach(name.clone(), other,
                            expand_with(body, env, depth)?)));
                    }
                }
            }
            // v0.8 assert：编译期能求就验，求不出保留给运行时
            StmtKind::Assert(e) => {
                let e2 = subst(e, env);
                if let Some(ok) = eval_bool(&e2, env) {
                    if !ok {
                        return Err(ExpandError {
                            line: s.line, msg: "assert 失败（编译期求值为假）".into(),
                            next: "检查断言条件；assert 用于校验不变量".into(),
                        });
                    }
                } else {
                    out.push(Stmt::at(s.line, StmtKind::Assert(e2)));
                }
            }
            StmtKind::Assign(path, e) => {
                out.push(Stmt::at(s.line, StmtKind::Assign(path.clone(), subst(e, env))));
            }
            StmtKind::Var(name, e, _ty) => {
                let e2 = subst(e, env);
                // 数字/字符串/数组/字典都记进环境，供后续下标访问或表达式引用
                match &e2 {
                    Expr::Num(n) => { env.insert(name.clone(), Val::Num(*n)); }
                    Expr::Str(v) => { env.insert(name.clone(), Val::Str(v.clone())); }
                    Expr::Array(a) => { env.insert(name.clone(), Val::Array(a.clone())); }
                    Expr::Dict(d) => { env.insert(name.clone(), Val::Dict(d.clone())); }
                    _ => {}
                }
                out.push(Stmt::at(s.line, StmtKind::Var(name.clone(), e2, None)));
            }
            StmtKind::Call(name, args) => {
                out.push(Stmt::at(s.line, StmtKind::Call(name.clone(), args.iter().map(|a| subst(a, env)).collect())));
            }
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::expand;
    use crate::{lexer, parser};

    fn parse(src: &str) -> Vec<parser::Stmt> {
        parser::parse(lexer::lex(src).unwrap()).unwrap()
    }
    fn count_calls(ss: &[parser::Stmt]) -> usize {
        ss.iter().filter(|s| matches!(&s.kind, parser::StmtKind::Call(_, _))).count()
    }

    #[test]
    fn expands_for_loop() {
        let src = "func _ready():\n    for i in range(4):\n        call \"x.py\"::f\n";
        let ast = parse(src);
        let out = expand(&ast).unwrap();
        fn count(ss: &[parser::Stmt]) -> usize {
            ss.iter().map(|s| match &s.kind {
                parser::StmtKind::Func(_, _, b, _) => count(b),
                parser::StmtKind::Call(_, _) => 1,
                _ => 0,
            }).sum()
        }
        assert_eq!(count(&out), 4);
    }

    #[test]
    fn expands_if_true_and_false() {
        let t = parse("func _ready():\n    if 2 > 1:\n        call \"a.py\"::f\n    else:\n        call \"b.py\"::g\n");
        let out = expand(&t).unwrap();
        assert_eq!(count_calls(&out), 0); // call 在 func body 里，要看嵌套
        fn names(ss: &[parser::Stmt]) -> Vec<String> {
            ss.iter().flat_map(|s| match &s.kind {
                parser::StmtKind::Func(_, _, b, _) => names(b),
                parser::StmtKind::Call(n, a) => {
                    let f = a.first().and_then(|x| if let parser::Expr::Str(s) = x { Some(s.clone()) } else { None }).unwrap_or_default();
                    vec![format!("{}:{}", n, f)]
                }
                _ => vec![],
            }).collect()
        }
        let n = names(&out);
        assert_eq!(n.len(), 1);
        assert!(n[0].contains("a.py"), "{:?}", n);

        let f = parse("func _ready():\n    if 1 > 2:\n        call \"a.py\"::f\n    else:\n        call \"b.py\"::g\n");
        let out2 = expand(&f).unwrap();
        let n2 = names(&out2);
        assert_eq!(n2.len(), 1);
        assert!(n2[0].contains("b.py"), "{:?}", n2);
    }

    #[test]
    fn substitutes_loop_var_in_expression() {
        let ast = parse("func _ready():\n    for i in range(3):\n        camera.distance = 2 * i\n");
        let out = expand(&ast).unwrap();
        fn dists(ss: &[parser::Stmt]) -> Vec<f64> {
            ss.iter().flat_map(|s| match &s.kind {
                parser::StmtKind::Func(_, _, b, _) => dists(b),
                parser::StmtKind::Assign(p, parser::Expr::Num(n)) if p == "camera.distance" => vec![*n],
                _ => vec![],
            }).collect()
        }
        let d = dists(&out);
        assert_eq!(d, vec![0.0, 2.0, 4.0], "{:?}", d);
    }
}

