//! AGX 语法分析器 —— token 流 → 语句 AST。
//! 递归下降，只覆盖搭场景必需的子集；错误带行号。

use super::lexer::{Tok, Token};

#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
pub enum Expr {
    Num(f64),
    Str(String),
    Bool(bool),
    Ident(String),
    Vector3(Box<Expr>, Box<Expr>, Box<Expr>),
    Call(String, Vec<Expr>),          // func(args)
    Bin(Box<Expr>, String, Box<Expr>), // a + b 等
    Array(Vec<Expr>),                 // [1, 2, 3]
    Dict(Vec<(String, Expr)>),        // {"k": v}
    Index(Box<Expr>, Box<Expr>),      // a[i] / d["k"]
    Path(String),                     // a.b.c 点分路径（运行时实体属性读取）
    // 运行时实体索引：enemy[i].position.y —— base 实体名前缀、index 运行时求值、
    // path 后续属性链。让 for 展开时生成一个实体数组，_update 里用变量索引。
    EntityIndex(String, Box<Expr>, String),
    Ternary(Box<Expr>, Box<Expr>, Box<Expr>),  // v0.7: a if cond else b —— (then, cond, else)
    Method(Box<Expr>, String, Vec<Expr>),     // v0.7: 字面量/表达式后的方法 "a,b".split(",")
    // v10.2 AGX 一等函数值：lambda 表达式 func(x): x * 2。
    // v10.4 扩展：可选名字（有界递归）+ 块体（局部绑定/if/return）。
    // 闭包仍编码成 JSON 值，不改 VM 的 Value 类型，Runtime/step 零侵入。
    Lambda(Option<String>, Vec<String>, Box<LambdaBody>),
}

/// v10.4 lambda 体：单行表达式，或受约束的语句块。
#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
pub enum LambdaBody {
    Expr(Box<Expr>),
    Block(Vec<Stmt>),
}

/// v1.0 类型标注：变量声明可带 `: int` 等，赋值时校验（函数注解仍容忍忽略）。
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
pub enum TypeSpec {
    Int, Float, Bool, Str, Array, Dict, Vector3,
}

impl TypeSpec {
    /// 从注解文本解析类型名；未知类型返回 None（保持容忍，不报错）
    pub fn from_name(s: &str) -> Option<TypeSpec> {
        match s {
            "int" | "integer" => Some(TypeSpec::Int),
            "float" | "real" | "double" => Some(TypeSpec::Float),
            "bool" | "boolean" => Some(TypeSpec::Bool),
            "String" | "string" | "str" => Some(TypeSpec::Str),
            "Array" | "array" | "List" => Some(TypeSpec::Array),
            "Dictionary" | "dict" | "Dict" => Some(TypeSpec::Dict),
            "Vector3" | "vec3" => Some(TypeSpec::Vector3),
            _ => None,  // 未知类型名：容忍，不校验（弱类型兼容）
        }
    }
}

/// 带行号的语句节点——编译器完备性的基础：任何语义错误都能定位到源码行。
#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
pub struct Stmt {
    pub line: usize,
    pub kind: StmtKind,
}

#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
pub enum StmtKind {
    // v10.3 AGX 方言声明（顶层）：compatible（默认，GDScript 兼容）/ agx-native（纯 AGX）
    Dialect(String),
    Scene(String, Vec<Stmt>),
    // v10.1 AGX 原生契约块（GDScript 没有的顶层声明）。
    // 子语句被归一化成普通 Assign（key 用现行字段名），执行路径零改动。
    Contract(Vec<Stmt>),
    // name, params, body, v0.9 默认参数表 (name, default_expr)
    Func(String, Vec<String>, Vec<Stmt>, Vec<(String, Expr)>),
    Return(Expr),
    Assign(String, Expr),
    Var(String, Expr, Option<TypeSpec>),      // v1.0: 第三项是类型注解（None=弱类型）
    // v10.5 解构赋值：parser 只产出这两个节点，desugar 在校验前降糖成普通 Var/ForEach。
    Destructure(Vec<String>, Expr),           // var a, b = expr
    ForEachDestructure(Vec<String>, Expr, Vec<Stmt>), // for k, v in pairs
    Persist(String, Expr, Option<TypeSpec>),  // 跨帧持久状态：只在首次执行时初始化（VM 专用）
    Try(Vec<Stmt>, Vec<Stmt>, Option<String>), // v1.0: try body / except body / err 绑定变量名
    Break,                  // v0.6 跳出循环
    Continue,               // v0.6 进入下一轮
    Call(String, Vec<Expr>),
    ForEach(String, Expr, Vec<Stmt>),            // v0.8: for x in arr / for k in dict
    // v0.8: match x: 1: ... _: ... ; v0.9: 每臂可选 when 守卫
    Match(Expr, Vec<(Vec<Expr>, Option<Expr>, Vec<Stmt>)>),
    Const(String, Expr, Option<TypeSpec>),      // v0.8: const NAME = expr; v1.0 带类型
    Assert(Expr),                               // v0.8: assert(cond)
    Signal(String),                            // v0.9: signal name —— 事件声明（编译期校验 emit）
    At(Expr, Vec<Stmt>),
    If(Expr, Vec<Stmt>, Vec<Stmt>),
    For(String, Expr, Vec<Stmt>),
    While(Expr, Vec<Stmt>),  // 运行时语句：编译期展开阶段拒绝，VM 执行
}

impl Stmt {
    pub fn at(line: usize, kind: StmtKind) -> Stmt { Stmt { line, kind } }
}

#[derive(Clone, Debug)]
pub struct ParseError {
    pub line: usize,
    pub msg: String,
}

pub struct Parser {
    toks: Vec<Token>,
    pos: usize,
}

impl Parser {
    pub fn new(toks: Vec<Token>) -> Self { Parser { toks, pos: 0 } }

    fn peek(&self) -> &Tok { &self.toks[self.pos].tok }
    fn line(&self) -> usize { self.toks[self.pos].line }
    fn advance(&mut self) -> Token {
        let t = self.toks[self.pos].clone();
        if self.pos + 1 < self.toks.len() { self.pos += 1; }
        t
    }
    fn err<T>(&self, msg: String) -> Result<T, ParseError> {
        Err(ParseError { line: self.line(), msg })
    }

    fn skip_newlines(&mut self) {
        while *self.peek() == Tok::Newline { self.advance(); }
    }

    fn expect(&mut self, want: &Tok) -> Result<(), ParseError> {
        if self.peek() == want { self.advance(); Ok(()) }
        else { self.err(format!("期望 {:?}，实际 {:?}", want, self.peek())) }
    }

    fn ident(&mut self) -> Result<String, ParseError> {
        match self.advance().tok {
            Tok::Ident(s) => Ok(s),
            other => Err(ParseError { line: self.line(), msg: format!("期望标识符，实际 {:?}", other) }),
        }
    }

    /// v1.0 类型注解：解析 `: int` / `: float` / `: Array[int]`，返回 TypeSpec。
    /// 已知类型名 → Some(spec)（变量声明会校验）；未知类型名 → None（容忍，弱类型兼容）。
    fn parse_type_annotation(&mut self) -> Result<Option<TypeSpec>, ParseError> {
        if *self.peek() != Tok::Colon { return Ok(None); }
        self.advance();
        if !matches!(self.peek(), Tok::Ident(_)) {
            return self.err("类型注解要写 : int 这样的形式".into());
        }
        let name = self.ident()?;
        // 多段类型名 A.B 取最后一段（如 Vector3.X 不常见，但容忍）
        let mut last = name;
        while *self.peek() == Tok::Dot { self.advance(); last = self.ident()?; }
        // 可选泛型 Array[int] / Dictionary[String, int]：吞掉，元素类型暂不校验
        if *self.peek() == Tok::LBracket {
            let mut depth = 0;
            loop {
                match self.peek() {
                    Tok::LBracket => { depth += 1; self.advance(); }
                    Tok::RBracket => { depth -= 1; self.advance(); if depth == 0 { break; } }
                    Tok::Eof | Tok::Newline => return self.err("类型注解的 [ ] 没闭合".into()),
                    _ => { self.advance(); }
                }
            }
        }
        Ok(TypeSpec::from_name(&last))  // 未知类型 → None（容忍）
    }

    /// v0.9 兼容：函数参数/返回类型的注解继续吞掉忽略（函数内联是编译期宏，不校验类型）
    fn skip_type_annotation(&mut self) -> Result<(), ParseError> {
        self.parse_type_annotation().map(|_| ())
    }

    /// 解析块：期望 Indent，然后若干语句，直到 Dedent。
    fn block(&mut self) -> Result<Vec<Stmt>, ParseError> {
        self.skip_newlines();
        self.expect(&Tok::Indent)?;
        let mut stmts = Vec::new();
        loop {
            self.skip_newlines();
            match self.peek() {
                Tok::Dedent => { self.advance(); break; }
                Tok::Eof => break,
                _ => {
                    if let Some(s) = self.statement()? { stmts.push(s); }
                }
            }
        }
        Ok(stmts)
    }

    /// v10.4 lambda 块体：只允许局部变量、if/return、纯调用。
    /// 闭包是纯计算值——不允许写场景属性 / 容器 / 持久状态，也不允许循环和副作用语句。
    /// 这层限制放在 parser，AI 写错当场拿到可执行提示，不用等到运行时才发现。
    fn lambda_block(&mut self) -> Result<Vec<Stmt>, ParseError> {
        let body = self.block()?;
        fn validate(stmts: &[Stmt]) -> Option<(usize, String)> {
            for s in stmts {
                let bad = match &s.kind {
                    StmtKind::Var(_, _, _) | StmtKind::Const(_, _, _)
                    | StmtKind::Return(_) | StmtKind::Assert(_) => None,
                    StmtKind::Assign(path, _) if !path.contains('.') && !path.contains('#') => None,
                    StmtKind::Call(name, _) if !name.contains('.') && !name.contains('#') => None,
                    StmtKind::If(_, then_b, else_b) => {
                        validate(then_b).or_else(|| validate(else_b))
                    }
                    _ => Some((s.line, format!("{:?}", s.kind))),
                };
                if let Some(bad) = bad { return Some(bad); }
            }
            None
        }
        if let Some((line, got)) = validate(&body) {
            return Err(ParseError { line,
                msg: format!("lambda 块体只支持局部变量 / if / return / 纯调用，得到 {}", got) });
        }
        Ok(body)
    }

    /// v10.1 AGX 原生契约块解析。
    /// 子声明归一化成普通 Assign（key 与 scene 裸赋值一致），
    /// 这样 codegen / tiers / 效果系统全部复用现行路径，零侵入。
    /// 支持的子声明：
    ///   tier extended|core          → capability_tier
    ///   budget entities N           → budget_entities
    ///   budget particles N          → budget_particles
    ///   effects steady_no_alloc     → effects（预留声明，本次只记录）
    fn contract_block(&mut self) -> Result<Vec<Stmt>, ParseError> {
        self.skip_newlines();
        self.expect(&Tok::Indent)?;
        let mut out = Vec::new();
        loop {
            self.skip_newlines();
            match self.peek() {
                Tok::Dedent => { self.advance(); break; }
                Tok::Eof => break,
                _ => {
                    let line = self.line();
                    let key = self.ident()?;
                    match key.as_str() {
                        "tier" => {
                            let v = self.ident()?;
                            // 值走 Ident（裸写 extended），兼容带引号
                            let val = if v == "core" || v == "extended" {
                                Expr::Ident(v)
                            } else {
                                Expr::Str(v)
                            };
                            out.push(Stmt::at(line, StmtKind::Assign("capability_tier".into(), val)));
                        }
                        "budget" => {
                            let kind = self.ident()?;
                            let n = match self.advance().tok {
                                Tok::Num(n) => n,
                                _ => return self.err("budget 后要写实体数，如 budget entities 64".into()),
                            };
                            let field = match kind.as_str() {
                                "entities" => "budget_entities",
                                "particles" => "budget_particles",
                                _ => return self.err(format!("budget 只支持 entities / particles，得到 '{}'", kind)),
                            };
                            out.push(Stmt::at(line, StmtKind::Assign(field.into(), Expr::Num(n))));
                        }
                        "effects" => {
                            let v = self.ident()?;
                            out.push(Stmt::at(line, StmtKind::Assign("effects".into(), Expr::Ident(v))));
                        }
                        _ => return self.err(format!("contract 块不支持 '{}'，可用: tier / budget / effects", key)),
                    }
                }
            }
        }
        Ok(out)
    }

    /// 解析 if 之后的 elif / else 链。
    /// elif 在 AST 层变成嵌套 If（作为 else_body 的唯一一条语句），
    /// 这样 codegen / vm / expand 都不用认识新语法，旧行为完全不变。
    fn parse_else_chain(&mut self) -> Result<Vec<Stmt>, ParseError> {
        self.skip_newlines();
        match self.peek().clone() {
            Tok::Ident(s) if s == "elif" => {
                let line = self.line();
                self.advance();
                let cond = self.expr()?;
                self.expect(&Tok::Colon)?;
                let then_body = self.block()?;
                // 递归接后续的 elif / else
                let else_body = self.parse_else_chain()?;
                Ok(vec![Stmt::at(line, StmtKind::If(cond, then_body, else_body))])
            }
            Tok::Ident(s) if s == "else" => {
                self.advance();
                self.expect(&Tok::Colon)?;
                self.block()
            }
            _ => Ok(Vec::new()),
        }
    }

    fn statement(&mut self) -> Result<Option<Stmt>, ParseError> {
        let line = self.line();
        match self.peek().clone() {
            // v10.3 方言声明：dialect agx-native / dialect compatible（顶层无冒号块）
            Tok::Ident(ref kw) if kw == "dialect" => {
                self.advance();
                let d = self.ident()?;
                if d != "agx-native" && d != "compatible" {
                    return self.err(format!("dialect 只支持 agx-native / compatible，得到 '{}'", d));
                }
                Ok(Some(Stmt::at(line, StmtKind::Dialect(d))))
            }
            Tok::Ident(ref kw) if kw == "scene" => {
                self.advance();
                let name = match self.advance().tok {
                    Tok::Str(s) => s,
                    _ => return self.err("scene 后要跟字符串名字：scene \"name\":".into()),
                };
                self.expect(&Tok::Colon)?;
                let body = self.block()?;
                Ok(Some(Stmt::at(line, StmtKind::Scene(name, body))))
            }
            // v10.1 AGX 原生契约块：contract: 顶层声明，GDScript 里没有这个结构。
            // 子声明归一化成普通 Assign，codegen/tiers 无需认识新执行路径。
            Tok::Ident(ref kw) if kw == "contract" => {
                self.advance();
                self.expect(&Tok::Colon)?;
                let body = self.contract_block()?;
                Ok(Some(Stmt::at(line, StmtKind::Contract(body))))
            }
            Tok::Ident(ref kw) if kw == "func" => {
                self.advance();
                let name = self.ident()?;
                self.expect(&Tok::LParen)?;
                let mut params = Vec::new();
                let mut defaults: Vec<(String, Expr)> = Vec::new();  // v0.9 默认参数
                if *self.peek() != Tok::RParen {
                    loop {
                        let p = self.ident()?;
                        self.skip_type_annotation()?;  // v0.9: func f(a: int)
                        // v0.9 默认参数：func f(a, b=2) —— b 的默认值 2
                        if *self.peek() == Tok::Equal {
                            self.advance();
                            let d = self.expr()?;
                            defaults.push((p.clone(), d));
                        } else if !defaults.is_empty() {
                            return self.err("默认参数必须排在参数表末尾：func f(a, b=2)".into());
                        }
                        params.push(p);
                        if *self.peek() == Tok::Comma { self.advance(); continue; }
                        break;
                    }
                }
                self.expect(&Tok::RParen)?;
                // v0.9 返回类型注解：-> int / -> float / -> void（GDScript 写法，VM 忽略）
                if *self.peek() == Tok::Minus {
                    self.advance();
                    if *self.peek() == Tok::Greater {
                        self.advance();
                        let _ = self.ident()?;  // 吞掉返回类型名
                    } else {
                        return self.err("返回类型要写 -> int 这样的形式".into());
                    }
                }
                self.expect(&Tok::Colon)?;
                let body = self.block()?;
                Ok(Some(Stmt::at(line, StmtKind::Func(name, params, body, defaults))))
            }
            Tok::Ident(ref kw) if kw == "return" => {
                self.advance();
                let e = self.expr()?;
                Ok(Some(Stmt::at(line, StmtKind::Return(e))))
            }
            // v0.6 循环控制：break / continue
            Tok::Ident(ref kw) if kw == "break" => {
                self.advance();
                Ok(Some(Stmt::at(line, StmtKind::Break)))
            }
            Tok::Ident(ref kw) if kw == "continue" => {
                self.advance();
                Ok(Some(Stmt::at(line, StmtKind::Continue)))
            }
            Tok::Ident(ref kw) if kw == "persist" => {
                self.advance();
                let name = self.ident()?;
                if *self.peek() == Tok::Comma {
                    return self.err("persist 暂不支持解构：写 persist m = {...}，再用 var a, b = m".into());
                }
                let ty = self.parse_type_annotation()?;  // v1.0: persist x: int = 1
                self.expect(&Tok::Equal)?;
                let e = self.expr()?;
                Ok(Some(Stmt::at(line, StmtKind::Persist(name, e, ty))))
            }
            Tok::Ident(ref kw) if kw == "var" => {
                self.advance();
                let name = self.ident()?;
                let ty = self.parse_type_annotation()?;  // v1.0: var x: int = 1
                // v10.5 解构：var a, b = expr。降糖交给 desugar，执行路径零侵入。
                if *self.peek() == Tok::Comma {
                    if ty.is_some() {
                        return self.err("解构赋值暂不支持类型注解：写 var a, b = expr".into());
                    }
                    let mut names = vec![name];
                    while *self.peek() == Tok::Comma {
                        self.advance();
                        if *self.peek() == Tok::Colon {
                            return self.err("解构赋值暂不支持类型注解：写 var a, b = expr".into());
                        }
                        names.push(self.ident()?);
                    }
                    self.expect(&Tok::Equal)?;
                    let e = self.expr()?;
                    return Ok(Some(Stmt::at(line, StmtKind::Destructure(names, e))));
                }
                self.expect(&Tok::Equal)?;
                let e = self.expr()?;
                Ok(Some(Stmt::at(line, StmtKind::Var(name, e, ty))))
            }
            Tok::Ident(ref kw) if kw == "at" => {
                self.advance();
                let e = self.expr()?;
                self.expect(&Tok::Colon)?;
                let body = self.block()?;
                Ok(Some(Stmt::at(line, StmtKind::At(e, body))))
            }
            Tok::Ident(ref kw) if kw == "call" => self.py_call(),
            Tok::Ident(ref kw) if kw == "if" => {
                self.advance();
                let cond = self.expr()?;
                self.expect(&Tok::Colon)?;
                let then_body = self.block()?;
                // 同级 elif / else：block() 吃掉 Dedent 后，遇到 Newline + elif/else。
                // elif 在 AST 层落成嵌套 If（放进 else_body），codegen/vm 无需改动。
                self.skip_newlines();
                let else_body = self.parse_else_chain()?;
                Ok(Some(Stmt::at(line, StmtKind::If(cond, then_body, else_body))))
            }
            Tok::Ident(ref kw) if kw == "for" => {
                self.advance();
                let name = self.ident()?;
                // v10.5 for 解构：for k, v in pairs: —— 降糖成临时源 + 逐项取对
                if *self.peek() == Tok::Comma {
                    self.advance();
                    let second = self.ident()?;
                    if *self.peek() == Tok::Comma {
                        return self.err("for 解构目前支持两个变量：for k, v in pairs".into());
                    }
                    if !matches!(self.peek(), Tok::Ident(s) if s == "in") {
                        return self.err("for 解构写法：for k, v in pairs:".into());
                    }
                    self.advance();
                    if matches!(self.peek(), Tok::Ident(s) if s == "range") {
                        return self.err("for 解构不支持 range()：用数组对 [[k,v], ...] 或字典".into());
                    }
                    let iterable = self.expr()?;
                    self.expect(&Tok::Colon)?;
                    let body = self.block()?;
                    return Ok(Some(Stmt::at(line,
                        StmtKind::ForEachDestructure(vec![name, second], iterable, body))));
                }
                // in range(n)
                if let Tok::Ident(s) = self.peek() { if s == "in" { self.advance(); } }
                else { return self.err("for 写法：for i in range(n):".into()); }
                // v0.8：先探测 in 后面是不是 range(...)；不是就当容器遍历 for x in arr
                let is_range = matches!(self.peek(), Tok::Ident(s) if s == "range");
                if is_range {
                    self.advance();
                    self.expect(&Tok::LParen)?;
                    let mut args = Vec::new();
                    if *self.peek() != Tok::RParen {
                        args.push(self.expr()?);
                        while *self.peek() == Tok::Comma {
                            self.advance();
                            args.push(self.expr()?);
                        }
                    }
                    self.expect(&Tok::RParen)?;
                    if args.is_empty() || args.len() > 3 {
                        return self.err("range 需要 1~3 个参数：range(n) / range(a,b) / range(a,b,step)".into());
                    }
                    let range_expr = if args.len() == 1 { args.remove(0) } else { Expr::Call("__range".into(), args) };
                    self.expect(&Tok::Colon)?;
                    let body = self.block()?;
                    Ok(Some(Stmt::at(line, StmtKind::For(name, range_expr, body))))
                } else {
                    // for x in arr / for key in dict —— GDScript 原生写法
                    let iterable = self.expr()?;
                    self.expect(&Tok::Colon)?;
                    let body = self.block()?;
                    Ok(Some(Stmt::at(line, StmtKind::ForEach(name, iterable, body))))
                }
            }
            Tok::Ident(ref kw) if kw == "while" => {
                self.advance();
                let cond = self.expr()?;
                self.expect(&Tok::Colon)?;
                let body = self.block()?;
                Ok(Some(Stmt::at(line, StmtKind::While(cond, body))))
            }
            // v0.8 assert(cond) —— 必须是语句特判，不能被当成普通 Call
            Tok::Ident(ref kw) if kw == "assert" => {
                self.advance();
                self.expect(&Tok::LParen)?;
                let e = self.expr()?;
                self.expect(&Tok::RParen)?;
                Ok(Some(Stmt::at(line, StmtKind::Assert(e))))
            }
            // v0.8 const NAME = expr
            // v1.0 try/except —— 运行时错误恢复
            Tok::Ident(ref kw) if kw == "try" => {
                self.advance();
                self.expect(&Tok::Colon)?;
                let try_body = self.block()?;
                self.skip_newlines();
                // except 必须紧跟（允许 except as e: 绑定错误变量）
                let is_except = matches!(self.peek(), Tok::Ident(s) if s == "except");
                if !is_except { return self.err("try 后必须有 except: 块".into()); }
                self.advance();
                let err_var = if matches!(self.peek(), Tok::Ident(s) if s == "as") {
                    self.advance();
                    Some(self.ident()?)
                } else { None };
                self.expect(&Tok::Colon)?;
                let except_body = self.block()?;
                Ok(Some(Stmt::at(line, StmtKind::Try(try_body, except_body, err_var))))
            }
            // v0.9 signal name —— 事件声明
            Tok::Ident(ref kw) if kw == "signal" => {
                self.advance();
                let name = self.ident()?;
                Ok(Some(Stmt::at(line, StmtKind::Signal(name))))
            }
            Tok::Ident(ref kw) if kw == "const" => {
                self.advance();
                let name = self.ident()?;
                let ty = self.parse_type_annotation()?;  // v1.0: const X: int = 5
                self.expect(&Tok::Equal)?;
                let e = self.expr()?;
                Ok(Some(Stmt::at(line, StmtKind::Const(name, e, ty))))
            }
            // v0.8 match x: pattern: ... _: ...
            Tok::Ident(ref kw) if kw == "match" => {
                self.advance();
                let subject = self.expr()?;
                self.expect(&Tok::Colon)?;
                self.skip_newlines();
                self.expect(&Tok::Indent)?;
                let mut arms = Vec::new();
                loop {
                    self.skip_newlines();
                    if *self.peek() == Tok::Dedent || *self.peek() == Tok::Eof { self.advance(); break; }
                    let mut pats = Vec::new();
                    loop {
                        // 模式：字面量 / 标识符（裸字面量或 _）/ 多模式用逗号分隔
                        match self.advance().tok {
                            Tok::Num(n) => pats.push(Expr::Num(n)),
                            Tok::Str(s) => pats.push(Expr::Str(s)),
                            Tok::Ident(s) => {
                                let p = if s == "true" { Expr::Bool(true) }
                                        else if s == "false" { Expr::Bool(false) }
                                        else { Expr::Ident(s) };  // _ 或裸字面量
                                pats.push(p);
                            }
                            other => return self.err(format!("match 模式不支持 {:?}", other)),
                        }
                        if *self.peek() == Tok::Comma { self.advance(); continue; }
                        break;
                    }
                    // v0.9 when 守卫：match x: n when n > 3: ...
                    let guard = if let Tok::Ident(s) = self.peek() {
                        if s == "when" {
                            self.advance();
                            Some(self.expr()?)
                        } else { None }
                    } else { None };
                    self.expect(&Tok::Colon)?;
                    let body = self.block()?;
                    arms.push((pats, guard, body));
                }
                Ok(Some(Stmt::at(line, StmtKind::Match(subject, arms))))
            }
            Tok::Newline => { self.advance(); Ok(None) }
            _ => {
                // 赋值 或 调用语句
                let first = self.ident()?;
                // 属性路径：camera.distance / tower.position / enemy[i].position.y
                // 索引段原样拼进 path（用括号标记），VM 执行时求值索引表达式。
                let mut path = first.clone();
                loop {
                    if *self.peek() == Tok::Dot {
                        self.advance();
                        path.push('.');
                        path.push_str(&self.ident()?);
                    } else if *self.peek() == Tok::LBracket {
                        // enemy[i] → enemy#(i)#，用 # 包裹避免与属性名冲突
                        self.advance();
                        path.push('#');
                        while *self.peek() != Tok::RBracket {
                            match self.advance().tok {
                                Tok::Ident(s) => path.push_str(&s),
                                Tok::Num(n) => path.push_str(&format!("{}", n)),
                                // v0.4：字符串 key 写容器 cache["tile_3"] = 1
                                Tok::Str(s) => { path.push('"'); path.push_str(&s); path.push('"'); }
                                Tok::Plus => path.push('+'), Tok::Minus => path.push('-'),
                                Tok::Star => path.push('*'), Tok::Slash => path.push('/'),
                                other => return self.err(format!("索引里不支持 {:?}", other)),
                            }
                        }
                        self.expect(&Tok::RBracket)?;
                        path.push('#');
                    } else { break; }
                }
                if *self.peek() == Tok::Equal {
                    self.advance();
                    let e = self.expr()?;
                    Ok(Some(Stmt::at(line, StmtKind::Assign(path, e))))
                } else if matches!(self.peek(), Tok::PlusEq | Tok::MinusEq | Tok::StarEq | Tok::SlashEq | Tok::PercentEq
                                  | Tok::AmpEq | Tok::PipeEq | Tok::CaretEq | Tok::ShlEq | Tok::ShrEq) {
                    // 复合赋值降糖：x += e → x = x + e（无新 AST 节点，旧 codegen/vm 全程复用）
                    // v0.9 加位复合 &= |= ^= <<= >>=
                    let op = match self.advance().tok {
                        Tok::PlusEq => "+", Tok::MinusEq => "-", Tok::StarEq => "*",
                        Tok::SlashEq => "/", Tok::PercentEq => "%",
                        Tok::AmpEq => "&", Tok::PipeEq => "|", Tok::CaretEq => "^",
                        Tok::ShlEq => "<<", Tok::ShrEq => ">>", _ => unreachable!(),
                    }.to_string();
                    // 读取左侧：普通变量用 Ident；obj.prop/entity.x 用 Path；容器索引不支持（避免静默错）
                    if path.contains('#') {
                        return self.err("容器索引不支持复合赋值，请写 cache[k] = cache[k] + 1".into());
                    }
                    let lhs = if path.contains('.') { Expr::Path(path.clone()) } else { Expr::Ident(path.clone()) };
                    let e = self.expr()?;
                    Ok(Some(Stmt::at(line, StmtKind::Assign(path, Expr::Bin(Box::new(lhs), op, Box::new(e))))))
                } else if *self.peek() == Tok::LParen {
                    let args = self.args()?;
                    // v0.6：带点的方法调用 arr.append(x) 要保留完整路径，
                    // 不带点仍是 Call(first)（add_entity / stream_load 等）
                    let call_name = if path.contains('.') { path } else { first };
                    Ok(Some(Stmt::at(line, StmtKind::Call(call_name, args))))
                } else if !path.contains('.') && matches!(self.peek(), Tok::Ident(_) | Tok::Str(_) | Tok::Num(_))
                           && matches!(path.as_str(), "subject" | "mood" | "shot" | "quality" | "height"
                                       | "budget_entities" | "budget_particles" | "capability_tier") {
                    // scene 头裸赋值：subject eiffel-tower / mood night / budget_entities 64（无等号）
                    // capability_tier extended → 显式开启扩展能力层（AGX 超集定位的分层声明）
                    let e = self.expr()?;
                    Ok(Some(Stmt::at(line, StmtKind::Assign(path, e))))
                } else if *self.peek() == Tok::DotDot {
                    // call "path.py"::func —— first 必须是 call，且已读到字符串？
                    // 实际形态：call "x.py"::f  →  ident(call) 后直接是 Str
                    self.err("call 语句写法：call \"path.py\"::func".into())
                } else {
                    self.err(format!("看不懂的语句（{} 后面是 {:?}）", path, self.peek()))
                }
            }
        }
    }

    /// 处理 call "path.py"::func —— 在语句层特判，因为第二个 token 是字符串。
    fn py_call(&mut self) -> Result<Option<Stmt>, ParseError> {
        let line = self.line();
        // 假设当前 peek 是 Ident("call")
        self.advance();
        let path = match self.advance().tok {
            Tok::Str(s) => s,
            _ => return self.err("call 后必须是字符串路径：call \"x.py\"::func".into()),
        };
        self.expect(&Tok::DotDot)?;
        let func = self.ident()?;
        Ok(Some(Stmt::at(line, StmtKind::Call("__py_call".into(), vec![Expr::Str(path), Expr::Str(func)]))))
    }

    fn args(&mut self) -> Result<Vec<Expr>, ParseError> {
        self.expect(&Tok::LParen)?;
        let mut v = Vec::new();
        if *self.peek() == Tok::RParen { self.advance(); return Ok(v); }
        loop {
            // 支持关键字参数 target_height=33 → Call("__kw", [Str("target_height"), Num(33)])
            if matches!(self.peek(), Tok::Ident(_)) {
                let save = self.pos;
                let key = self.ident()?;
                if *self.peek() == Tok::Equal && !matches!(key.as_str(), "true" | "false") {
                    self.advance();
                    let val = self.expr()?;
                    v.push(Expr::Call("__kw".into(), vec![Expr::Str(key), val]));
                } else {
                    self.pos = save;  // 不是关键字参数，回退正常解析
                    v.push(self.expr()?);
                }
            } else {
                v.push(self.expr()?);
            }
            if *self.peek() == Tok::Comma { self.advance(); continue; }
            break;
        }
        self.expect(&Tok::RParen)?;
        Ok(v)
    }

    /// 表达式优先级：三元 < or < and < 比较 < 加减 < 乘除 < atom
    fn expr(&mut self) -> Result<Expr, ParseError> {
        let cond_expr = self.parse_or()?;
        // v0.7 三元：a if cond else b —— 条件在中间（GDScript 语法）
        if let Tok::Ident(s) = self.peek() {
            if s == "if" {
                self.advance();
                let cond = self.parse_or()?;
                self.expect(&Tok::Ident("else".into()))?;
                let else_expr = self.expr()?;
                return Ok(Expr::Ternary(Box::new(cond_expr), Box::new(cond), Box::new(else_expr)));
            }
        }
        Ok(cond_expr)
    }

    fn parse_or(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_and()?;
        loop {
            let is_or = matches!(self.peek(), Tok::Ident(s) if s == "or");
            if !is_or { break; }
            self.advance();
            let right = self.parse_and()?;
            left = Expr::Bin(Box::new(left), "or".into(), Box::new(right));
        }
        Ok(left)
    }

    fn parse_and(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_not()?;
        loop {
            let is_and = matches!(self.peek(), Tok::Ident(s) if s == "and");
            if !is_and { break; }
            self.advance();
            let right = self.parse_not()?;
            left = Expr::Bin(Box::new(left), "and".into(), Box::new(right));
        }
        Ok(left)
    }

    /// not 作用于比较表达式：not 1 > 2 == not (1 > 2)
    fn parse_not(&mut self) -> Result<Expr, ParseError> {
        if let Tok::Ident(s) = self.peek() {
            if s == "not" {
                self.advance();
                let e = self.parse_not()?;  // 支持 not not x
                return Ok(Expr::Bin(Box::new(Expr::Bool(false)), "!".into(), Box::new(e)));
            }
        }
        self.parse_cmp()
    }

    fn parse_cmp(&mut self) -> Result<Expr, ParseError> {
        let left = self.parse_bitor()?;
        // v0.7 in 操作符：key in dict / x in arr / "sub" in string
        if let Tok::Ident(s) = self.peek() {
            if s == "in" {
                self.advance();
                let right = self.parse_bitor()?;
                return Ok(Expr::Bin(Box::new(left), "in".into(), Box::new(right)));
            }
        }
        let op = match self.peek() {
            Tok::Greater => ">", Tok::Less => "<", Tok::GreaterEq => ">=",
            Tok::LessEq => "<=", Tok::EqEq => "==", Tok::NotEq => "!=",
            _ => return Ok(left),
        }.to_string();
        self.advance();
        let right = self.parse_bitor()?;
        Ok(Expr::Bin(Box::new(left), op, Box::new(right)))
    }

    // v0.9 位运算优先级：or < and < 比较 < | < ^ < & < << >> < 加减 < 乘除 < 幂 < 一元
    fn parse_bitor(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_bitxor()?;
        while *self.peek() == Tok::Pipe {
            self.advance();
            let right = self.parse_bitxor()?;
            left = Expr::Bin(Box::new(left), "|".into(), Box::new(right));
        }
        Ok(left)
    }
    fn parse_bitxor(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_bitand()?;
        while *self.peek() == Tok::Caret {
            self.advance();
            let right = self.parse_bitand()?;
            left = Expr::Bin(Box::new(left), "^".into(), Box::new(right));
        }
        Ok(left)
    }
    fn parse_bitand(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_shift()?;
        while *self.peek() == Tok::Amp {
            self.advance();
            let right = self.parse_shift()?;
            left = Expr::Bin(Box::new(left), "&".into(), Box::new(right));
        }
        Ok(left)
    }
    fn parse_shift(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_add()?;
        while matches!(self.peek(), Tok::Shl | Tok::Shr) {
            let op = match self.advance().tok { Tok::Shl => "<<", Tok::Shr => ">>", _ => unreachable!() }.to_string();
            let right = self.parse_add()?;
            left = Expr::Bin(Box::new(left), op, Box::new(right));
        }
        Ok(left)
    }

    fn parse_add(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_mul()?;
        while matches!(self.peek(), Tok::Plus | Tok::Minus) {
            let op = match self.advance().tok { Tok::Plus => "+", Tok::Minus => "-", _ => unreachable!() }.to_string();
            let right = self.parse_mul()?;
            left = Expr::Bin(Box::new(left), op, Box::new(right));
        }
        Ok(left)
    }

    fn parse_mul(&mut self) -> Result<Expr, ParseError> {
        let mut left = self.parse_pow()?;
        while matches!(self.peek(), Tok::Star | Tok::Slash | Tok::Percent) {
            let op = match self.advance().tok { Tok::Star => "*", Tok::Slash => "/", Tok::Percent => "%", _ => unreachable!() }.to_string();
            let right = self.parse_pow()?;
            left = Expr::Bin(Box::new(left), op, Box::new(right));
        }
        Ok(left)
    }

    /// v0.9 幂运算：右结合（2 ** 3 ** 2 = 2 ** (3**2) = 512）
    fn parse_pow(&mut self) -> Result<Expr, ParseError> {
        let base = self.postfix()?;
        if *self.peek() == Tok::StarStar {
            self.advance();
            let exp = self.parse_pow()?;  // 右结合
            Ok(Expr::Bin(Box::new(base), "**".into(), Box::new(exp)))
        } else {
            Ok(base)
        }
    }

    /// 后缀：a[0] / d["k"] / a[1][2] / "str".length() —— 下标与方法调用，优先级高于算术
    fn postfix(&mut self) -> Result<Expr, ParseError> {
        let mut e = self.atom()?;
        loop {
            if *self.peek() == Tok::LBracket {
                self.advance();
                let idx = self.expr()?;
                self.expect(&Tok::RBracket)?;
                e = Expr::Index(Box::new(e), Box::new(idx));
            } else if *self.peek() == Tok::Dot {
                // v0.7：字面量/表达式后的方法调用，如 "a,b".split(",") / [1,2].sum()
                self.advance();
                let method = self.ident()?;
                if *self.peek() != Tok::LParen {
                    return self.err("方法调用要写 obj.method(args)".into());
                }
                let args = self.args()?;
                e = Expr::Method(Box::new(e), method, args);
            } else { break; }
        }
        Ok(e)
    }

    fn atom(&mut self) -> Result<Expr, ParseError> {
        // v10.2 lambda：func(x): x*2 —— 表达式层识别 func 关键字（语句层的 func 是函数定义，不冲突）
        // v10.4：func fact(n): ... 命名 lambda 可递归；冒号后换行缩进 → 块体。
        if matches!(self.peek(), Tok::Ident(s) if s == "func") {
            self.advance();  // func
            // 命名 lambda：func fact(n): ...（下一个 token 是 LParen 时是无名 func(x)）
            let name = if matches!(self.peek(), Tok::Ident(_))
                && matches!(self.toks.get(self.pos + 1).map(|t| &t.tok), Some(Tok::LParen)) {
                Some(self.ident()?)
            } else { None };
            self.expect(&Tok::LParen)?;
            let mut params = Vec::new();
            if *self.peek() != Tok::RParen {
                loop {
                    params.push(self.ident()?);
                    self.skip_type_annotation()?;  // func(x: int) 兼容类型注解
                    if *self.peek() == Tok::Comma { self.advance(); continue; }
                    break;
                }
            }
            self.expect(&Tok::RParen)?;
            self.expect(&Tok::Colon)?;
            let body = if *self.peek() == Tok::Newline {
                LambdaBody::Block(self.lambda_block()?)
            } else {
                // 表达式体单行：func(x): x*2。支持 return 前缀（GDScript 习惯）
                if matches!(self.peek(), Tok::Ident(s) if s == "return") { self.advance(); }
                LambdaBody::Expr(Box::new(self.expr()?))
            };
            return Ok(Expr::Lambda(name, params, Box::new(body)));
        }
        // 一元负号：AI 自然会写 -dx，不能只认 "-3" 字面量
        if *self.peek() == Tok::Minus {
            self.advance();
            let e = self.atom()?;
            return Ok(Expr::Bin(Box::new(Expr::Num(0.0)), "-".into(), Box::new(e)));
        }
        // v0.9 一元按位取反 ~x —— 编码成 ~x = -x-1（避免新 AST 节点）
        if *self.peek() == Tok::Tilde {
            self.advance();
            let e = self.atom()?;
            return Ok(Expr::Call("__bitnot".into(), vec![e]));
        }
        // 注意：not 在 parse_not 层处理（优先级低于比较），不在这里
        match self.advance().tok {
            Tok::LParen => {
                let e = self.expr()?;
                self.expect(&Tok::RParen)?;
                Ok(e)
            }
            Tok::Num(n) => Ok(Expr::Num(n)),
            Tok::Str(s) => Ok(Expr::Str(s)),
            Tok::Ident(s) if s == "true" => Ok(Expr::Bool(true)),
            Tok::Ident(s) if s == "false" => Ok(Expr::Bool(false)),
            Tok::Ident(s) if s == "Vector3" => {
                self.expect(&Tok::LParen)?;
                let a = self.expr()?;
                self.expect(&Tok::Comma)?;
                let b = self.expr()?;
                self.expect(&Tok::Comma)?;
                let c = self.expr()?;
                self.expect(&Tok::RParen)?;
                Ok(Expr::Vector3(Box::new(a), Box::new(b), Box::new(c)))
            }
            Tok::Ident(s) => {
                if *self.peek() == Tok::LParen {
                    let args = self.args()?;
                    Ok(Expr::Call(s, args))
                } else if *self.peek() == Tok::LBracket {
                    // 运行时实体索引 enemy[i].position.y 与数组下标 spots[i] 的
                    // 唯一区别：`]` 后跟 `.` 才是实体索引。先试解析、不是则回退，
                    // 让 postfix 按普通 Index 处理（否则数组访问会被误认成实体）。
                    let save = self.pos;
                    self.advance(); // '['
                    let idx = self.expr()?;
                    self.expect(&Tok::RBracket)?;
                    if *self.peek() == Tok::Dot {
                        let mut path = String::new();
                        while *self.peek() == Tok::Dot {
                            self.advance();
                            if !path.is_empty() { path.push('.'); }
                            path.push_str(&self.ident()?);
                        }
                        Ok(Expr::EntityIndex(s, Box::new(idx), path))
                    } else {
                        self.pos = save; // 回退到 '[' 前，交给 postfix 当 Expr::Index
                        Ok(Expr::Ident(s))
                    }
                } else if *self.peek() == Tok::Dot {
                    // 点分路径 a.b.c —— 运行时实体属性读取 / 全局对象读取
                    let mut path = s;
                    while *self.peek() == Tok::Dot {
                        self.advance();
                        path.push('.');
                        path.push_str(&self.ident()?);
                    }
                    // v0.7：点路径后跟 (...) → 方法调用表达式（s.length() / d.get(k,0)）
                    if *self.peek() == Tok::LParen {
                        let args = self.args()?;
                        Ok(Expr::Call(path, args))
                    } else {
                        Ok(Expr::Path(path))
                    }
                } else {
                    Ok(Expr::Ident(s))
                }
            }
            Tok::LBracket => {
                let mut v = Vec::new();
                if *self.peek() == Tok::RBracket { self.advance(); }
                else {
                    loop {
                        v.push(self.expr()?);
                        if *self.peek() == Tok::Comma { self.advance(); continue; }
                        break;
                    }
                    self.expect(&Tok::RBracket)?;
                }
                Ok(Expr::Array(v))
            }
            Tok::LBrace => {
                // 字典：{"k": v, "k2": v2} —— key 必须是字符串字面量
                let mut v = Vec::new();
                if *self.peek() == Tok::RBrace { self.advance(); }
                else {
                    loop {
                        let key = match self.advance().tok {
                            Tok::Str(s) => s,
                            Tok::Ident(s) => s,
                            _ => return self.err("字典 key 要是字符串或标识符".into()),
                        };
                        self.expect(&Tok::Colon)?;
                        let val = self.expr()?;
                        v.push((key, val));
                        if *self.peek() == Tok::Comma { self.advance(); continue; }
                        break;
                    }
                    self.expect(&Tok::RBrace)?;
                }
                Ok(Expr::Dict(v))
            }
            other => Err(ParseError { line: self.line(), msg: format!("期望表达式，实际 {:?}", other) }),
        }
    }

    pub fn parse(&mut self) -> Result<Vec<Stmt>, ParseError> {
        let mut stmts = Vec::new();
        loop {
            self.skip_newlines();
            match self.peek() {
                Tok::Eof => break,
                // call "x.py"::f 特判（第二个 token 是字符串，常规语句路径会误判）
                Tok::Ident(s) if s == "call" => {
                    if let Some(st) = self.py_call()? { stmts.push(st); }
                }
                _ => {
                    if let Some(s) = self.statement()? { stmts.push(s); }
                }
            }
        }
        Ok(stmts)
    }
}

pub fn parse(toks: Vec<Token>) -> Result<Vec<Stmt>, ParseError> {
    Parser::new(toks).parse()
}

/// v10.5 解构降糖——必须在 effects / tiers / expand 之前跑。
/// 把 `var a, b = expr` / `for k, v in pairs` 变成普通 Var / ForEach + 两个 VM 内建纯函数，
/// 这样执行路径（codegen / expand / Runtime::step）完全不用认识解构语法，零回归。
///
/// 表达式只求值一次：先存进 `__ds_N` 临时变量，再按索引/键取每个名字。
/// `__ds_get` / `__ds_pair` 在 vm.rs 里实现，数组和字典都能取。
pub fn lower_destructuring(stmts: &mut Vec<Stmt>) {
    fn lower_in(stmts: &mut Vec<Stmt>, n: &mut usize) {
        let mut out = Vec::new();
        for st in stmts.drain(..) {
            let line = st.line;
            match st.kind {
                StmtKind::Destructure(names, expr) => {
                    let tmp = format!("__ds_{}", *n);
                    *n += 1;
                    out.push(Stmt::at(line, StmtKind::Var(tmp.clone(), expr, None)));
                    for (i, name) in names.iter().enumerate() {
                        let get = Expr::Call("__ds_get".into(), vec![
                            Expr::Ident(tmp.clone()), Expr::Num(i as f64), Expr::Str(name.clone()),
                        ]);
                        out.push(Stmt::at(line, StmtKind::Var(name.clone(), get, None)));
                    }
                }
                StmtKind::ForEachDestructure(names, iterable, mut body) => {
                    lower_in(&mut body, n);
                    let src = format!("__ds_src_{}", *n);
                    let item = format!("__ds_item_{}", *n);
                    *n += 2;
                    // 源表达式只求值一次：先存 temp，循环体和取对都读它。
                    out.push(Stmt::at(line, StmtKind::Var(src.clone(), iterable, None)));
                    let mut inner = Vec::new();
                    for (i, name) in names.iter().enumerate() {
                        let pick = Expr::Call("__ds_pair".into(), vec![
                            Expr::Ident(item.clone()), Expr::Ident(src.clone()),
                            Expr::Num(i as f64), Expr::Str(name.clone()),
                        ]);
                        inner.push(Stmt::at(line, StmtKind::Var(name.clone(), pick, None)));
                    }
                    inner.extend(body);
                    out.push(Stmt::at(line, StmtKind::ForEach(item, Expr::Ident(src), inner)));
                }
                StmtKind::Scene(name, mut body) => {
                    lower_in(&mut body, n);
                    out.push(Stmt::at(line, StmtKind::Scene(name, body)));
                }
                StmtKind::Contract(mut body) => {
                    lower_in(&mut body, n);
                    out.push(Stmt::at(line, StmtKind::Contract(body)));
                }
                StmtKind::Func(name, params, mut body, defaults) => {
                    lower_in(&mut body, n);
                    out.push(Stmt::at(line, StmtKind::Func(name, params, body, defaults)));
                }
                StmtKind::Try(mut tb, mut eb, err) => {
                    lower_in(&mut tb, n);
                    lower_in(&mut eb, n);
                    out.push(Stmt::at(line, StmtKind::Try(tb, eb, err)));
                }
                StmtKind::For(name, range, mut body) => {
                    lower_in(&mut body, n);
                    out.push(Stmt::at(line, StmtKind::For(name, range, body)));
                }
                StmtKind::ForEach(name, it, mut body) => {
                    lower_in(&mut body, n);
                    out.push(Stmt::at(line, StmtKind::ForEach(name, it, body)));
                }
                StmtKind::While(cond, mut body) => {
                    lower_in(&mut body, n);
                    out.push(Stmt::at(line, StmtKind::While(cond, body)));
                }
                StmtKind::At(e, mut body) => {
                    lower_in(&mut body, n);
                    out.push(Stmt::at(line, StmtKind::At(e, body)));
                }
                StmtKind::If(cond, mut then_b, mut else_b) => {
                    lower_in(&mut then_b, n);
                    lower_in(&mut else_b, n);
                    out.push(Stmt::at(line, StmtKind::If(cond, then_b, else_b)));
                }
                StmtKind::Match(subject, arms) => {
                    let lowered = arms.into_iter().map(|(pats, guard, mut body)| {
                        lower_in(&mut body, n);
                        (pats, guard, body)
                    }).collect();
                    out.push(Stmt::at(line, StmtKind::Match(subject, lowered)));
                }
                other => out.push(Stmt::at(line, other)),
            }
        }
        *stmts = out;
    }
    let mut n = 0;
    lower_in(stmts, &mut n);
}
