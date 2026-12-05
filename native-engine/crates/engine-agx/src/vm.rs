//! AGX 运行时 VM —— 解释执行 `func _update(dt):`，维护跨帧可变状态。
//!
//! 和编译期的区别：
//! - 编译期 expand 把 if/for 摊平成确定场景（静态布置）
//! - 运行时 VM 逐帧执行 _update，变量跨帧保留（动态逻辑）
//!
//! v0.4 新增「无缝大世界」考点所需能力：
//! - 可变容器：persist cache = {} / cache["k"] = v / cache[k]（运行时读写）
//! - 球面数学：atan2 / log2 / clamp / sign / f32（精度验证）
//! - 向量运算：length / distance / normalize / dot / cross / v1+v2
//! - 字符串：str(x) / "a" + "b"（动态 tile id）
//! - 虚拟流送账本 stream_*：有预算、有常驻上限、有拒绝计数——纯记账，
//!   不碰真实 IO/线程，但足以让评分器断言「加载策略真的算过」。

use std::collections::HashMap;
use serde_json::{json, Value};
use super::parser::{Expr, LambdaBody, Stmt, StmtKind, TypeSpec};
use super::codegen::{OBJ_PROPS, suggest};  // v1.3: 运行时属性校验与编译期共用白名单/拼写建议

#[derive(Clone, Debug)]
pub struct VmError {
    pub line: usize,
    pub msg: String,
    pub next: String,
}

fn verr(line: usize, msg: String, next: String) -> VmError {
    VmError { line, msg, next }
}

/// v10.4 有界递归：lambda 自调用最多 24 层。
/// 递归上限是语言/运行时契约，不靠 AI 自觉——超了直接带行号拒绝，
/// 避免一帧内无限展开把长驻进程卡死。24 层足够小游戏算法，且在 debug 栈下也安全。
const MAX_LAMBDA_DEPTH: usize = 24;

/// v1.0 类型校验：检查 Value 是否符合 TypeSpec。返回 (是否匹配, 实际类型名)。
/// 规则：Float 接受整数（向上兼容）；Int 要求整数值；Vector3 是长度 3 的数组。
fn type_matches(v: &Value, ty: &TypeSpec) -> (bool, &'static str) {
    match ty {
        TypeSpec::Int => match v.as_f64() {
            Some(x) if x.fract() == 0.0 => (true, "int"),
            Some(_) => (false, "float"),
            None => (false, type_name(v)),
        },
        TypeSpec::Float => match v.as_f64() {
            Some(_) => (true, "float"),
            None => (false, type_name(v)),
        },
        TypeSpec::Bool => (v.is_boolean(), if v.is_boolean() { "bool" } else { type_name(v) }),
        TypeSpec::Str => (v.is_string(), if v.is_string() { "String" } else { type_name(v) }),
        TypeSpec::Array => (v.is_array(), if v.is_array() { "Array" } else { type_name(v) }),
        TypeSpec::Dict => (v.is_object(), if v.is_object() { "Dictionary" } else { type_name(v) }),
        TypeSpec::Vector3 => {
            let ok = v.as_array().map(|a| a.len() == 3).unwrap_or(false);
            (ok, if ok { "Vector3" } else { type_name(v) })
        }
    }
}

fn check_type(v: &Value, ty: &Option<TypeSpec>, name: &str, line: usize) -> Result<(), VmError> {
    if let Some(t) = ty {
        let (ok, actual) = type_matches(v, t);
        if !ok {
            return Err(verr(line,
                format!("变量 '{}' 声明为 {:?}，但赋值类型是 {}", name, t, actual),
                format!("把值改成 {:?} 类型，或去掉类型注解", t)));
        }
    }
    Ok(())
}

/// 虚拟流送账本：模拟 chunk 加载/卸载的预算约束。
/// 不是真实 IO——是确定性的资源记账，可被逐帧 trace 断言。
#[derive(Clone, Debug, Default)]
pub struct StreamLedger {
    /// tile_id -> (lod, bytes)
    pub tiles: HashMap<String, (f64, f64)>,
    pub used: f64,
    pub capacity: f64,
    pub rejects: f64,
    pub loads: f64,
    pub unloads: f64,
}

impl StreamLedger {
    pub fn snapshot(&self) -> Value {
        json!({
            "resident": self.tiles.len(),
            "used": self.used,
            "capacity": self.capacity,
            "rejects": self.rejects,
            "loads": self.loads,
            "unloads": self.unloads,
        })
    }
}

/// 用户函数（v0.5）：仅在 prepare 阶段把 `_update` 里的调用内联成表达式。
/// 只支持「纯表达式函数」——函数体形如 `return expr`（可含嵌套 if/for 的编译期结构由 expand 处理）。
/// 含 while/多语句/副作用的函数在 VM 里明确拒绝，不静默展开成错的东西。
#[derive(Clone, Debug)]
pub struct UserFunc {
    pub params: Vec<String>,
    pub return_expr: Option<Expr>,
    pub defaults: HashMap<String, Expr>,  // v0.9 默认参数：调用时缺的参数用这里补
}

/// 协程挂起点：在 Stmt.line 处 yield_wait，下一帧从 resume_line 继续。
#[derive(Clone, Debug)]
struct Suspend {
    resume_index: usize,  // body 数组里的下一句索引（不依赖行号）
    until_time: f64,      // 绝对时间，到点才恢复
}

/// 运行时状态：变量表 + 场景数据（实体属性可读写）+ 流送账本
#[derive(Clone, Debug)]
pub struct Runtime {
    pub vars: HashMap<String, Value>,
    suspend: Option<Suspend>,  // v1.4: 协程挂起点（yield_wait）
    current_index: usize,      // step 循环当前语句索引（yield_wait 记录恢复点用）
    coroutine_done: bool,      // yield 恢复后跑完剩余语句 → 一次性脚本结束，后续帧不再重跑
    pub scene: Value,
    pub frame: usize,
    pub time: f64,
    pub ledger: StreamLedger,
    pub prints: Vec<String>,   // v0.8: print() 输出，进 trace 可调试/可评分
    pub events: Vec<Value>,    // v0.9: emit() 触发的事件，进 trace 可评分
    pub timers: HashMap<String, f64>,  // v0.9: 命名定时器到期时间（绝对 time）
    pub errors: Vec<Value>,    // v1.0: try 捕获的错误，进 trace 可评分
    // 持续运行模式：累计产生的日志条数（回收后仍保留计数，用来算资源斜率）
    log_recycled: usize,
    // v9.0 实体生命周期作用域：编译后场景的快照。reset_scene() 确定性恢复到这里，
    // 关卡切换零残留。存 scene 的深拷贝，不含 vars（persist 由游戏自己决定清不清）。
    initial_scene: Value,
}

impl Runtime {
    pub fn new(scene: Value) -> Runtime {
        let initial_scene = scene.clone();  // v9.0: 作用域快照，reset_scene 恢复到这里
        Runtime {
            vars: HashMap::new(),
            suspend: None,
            current_index: 0,
            coroutine_done: false,
            scene,
            frame: 0,
            time: 0.0,
            ledger: StreamLedger::default(),
            prints: Vec::new(),
            events: Vec::new(),
            timers: HashMap::new(),
            errors: Vec::new(),
            log_recycled: 0,
            initial_scene,
        }
    }

    /// 持续运行模式专用：本帧日志已被消费后调用，清空队列防止单调增长。
    ///
    /// 离线评分（run_frames / 考试）**不要调用**——那里依赖"截至该帧的累积快照"语义。
    /// 窗口 / daemon 这类长驻进程每帧消费事件后调用，队列长度恒等于单帧产量。
    /// 累计条数记在 log_recycled，供 resource_signature 算资源斜率。
    pub fn recycle_frame_logs(&mut self) {
        self.log_recycled += self.prints.len() + self.events.len() + self.errors.len();
        self.prints.clear();
        self.events.clear();
        self.errors.clear();
    }

    /// 资源签名：给准入验证用。队列长度 + 累计回收量，暴露单调增长。
    pub fn resource_signature(&self) -> Value {
        json!({
            "frame": self.frame,
            "prints_len": self.prints.len(),
            "events_len": self.events.len(),
            "errors_len": self.errors.len(),
            "log_recycled": self.log_recycled,
            "vars": self.vars.len(),
            "entities": self.scene.get("entities")
                .and_then(|v| v.as_array()).map(|a| a.len()).unwrap_or(0),
        })
    }

    /// 写入输入状态：VM 脚本用 `input_w == 1` 判断按键。
    /// key 用小写字母/空格，如 w/a/s/d/space/shift。
    pub fn set_input(&mut self, key: &str, pressed: bool) {
        self.vars.insert(format!("input_{}", key.to_ascii_lowercase()),
                         json!(if pressed { 1.0 } else { 0.0 }));
    }

    /// 清空所有输入（每帧开始调用，window 会重新注入当前按键状态）
    pub fn clear_inputs(&mut self) {
        let keys: Vec<String> = self.vars.keys()
            .filter(|k| k.starts_with("input_")).cloned().collect();
        for k in keys { self.vars.insert(k, json!(0.0)); }
    }

    /// 执行一帧 _update body
    pub fn step(&mut self, body: &[Stmt], dt: f64) -> Result<(), VmError> {
        self.time += dt;
        self.frame += 1;
        self.vars.insert("dt".into(), json!(dt));
        self.vars.insert("time".into(), json!(self.time));
        self.vars.insert("frame".into(), json!(self.frame));
        // 一次性协程：yield 恢复并跑完后，后续帧不再重头执行
        if self.coroutine_done { return Ok(()); }
        // 协程：挂起未到期就整帧跳过；到期则从 yield 的下一句恢复执行
        let resuming = self.suspend.is_some();
        let resume_index = match &self.suspend {
            // 1e-9 容差：0.1 累加 10 次 = 0.9999999999999999，不能因浮点误差多挂一帧
            Some(sus) if self.time + 1e-9 < sus.until_time => return Ok(()),
            Some(sus) => { let i = sus.resume_index; self.suspend = None; Some(i) }
            None => None,
        };
        let mut flow = Flow::Normal;
        for (i, s) in body.iter().enumerate() {
            if let Some(r) = resume_index {
                if i < r { continue; }  // 跳过 yield 之前已执行过的语句
            }
            self.current_index = i;
            self.exec_stmt(s, &mut flow)?;
            if self.suspend.is_some() { break; }  // yield_wait 挂起：本帧到此为止
            if !matches!(flow, Flow::Normal) { break; }
        }
        if matches!(flow, Flow::Break | Flow::Continue) {
            return Err(verr(0, "break/continue 不在循环里".into(),
                "break/continue 只能写在 while / for 循环体内".into()));
        }
        // 恢复帧跑完剩余语句（且没再次 yield）→ 一次性协程结束
        if resuming && self.suspend.is_none() {
            self.coroutine_done = true;
        }
        Ok(())
    }

    fn exec_stmt(&mut self, s: &Stmt, flow: &mut Flow) -> Result<(), VmError> {
        match &s.kind {
            StmtKind::Var(name, e, ty) => {
                // var 每帧重算（符合脚本直觉：var px = player.position.x 读到最新位置）
                let v = eval_expr(e, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                check_type(&v, ty, name, s.line)?;  // v1.0 类型校验
                self.vars.insert(name.clone(), v);
            }
            StmtKind::Persist(name, e, ty) => {
                // persist 跨帧持久：只在首次执行时初始化（score/高分行状态）
                if !self.vars.contains_key(name) {
                    let v = eval_expr(e, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                    check_type(&v, ty, name, s.line)?;
                    self.vars.insert(name.clone(), v);
                }
            }
            StmtKind::Assign(path, e) => {
                let v = eval_expr(e, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                self.assign(path, v, s.line)?;
            }
            // v1.0 try/except：捕获 try body 里的 VmError，写进 errors + errmsg，执行 except body。
            // flow（break/continue/return）不被捕获——它们不是错误，正常传播。
            StmtKind::Try(try_body, except_body, err_var) => {
                let mut caught: Option<VmError> = None;
                for st in try_body {
                    match self.exec_stmt(st, flow) {
                        Ok(()) => {
                            if !matches!(flow, Flow::Normal) { break; }
                        }
                        Err(e) => { caught = Some(e); break; }
                    }
                }
                if let Some(e) = caught {
                    self.errors.push(json!({"msg": e.msg, "line": e.line, "frame": self.frame}));
                    self.vars.insert("errmsg".into(), json!(e.msg));
                    self.vars.insert("errline".into(), json!(e.line));
                    if let Some(var) = err_var {
                        self.vars.insert(var.clone(), json!(e.msg));
                    }
                    let mut except_flow = Flow::Normal;
                    for st in except_body {
                        self.exec_stmt(st, &mut except_flow)?;
                        if !matches!(except_flow, Flow::Normal) { break; }
                    }
                    // except 里的 flow 传播到外层（如 break 外层循环）
                    if !matches!(except_flow, Flow::Normal) { *flow = except_flow; }
                }
            }
            StmtKind::If(cond, then, els) => {
                if eval_bool(cond, &mut self.vars, &self.scene, &mut self.ledger, s.line)? {
                    for st in then { self.exec_stmt(st, flow)?; if !matches!(flow, Flow::Normal) { break; } }
                } else {
                    for st in els { self.exec_stmt(st, flow)?; if !matches!(flow, Flow::Normal) { break; } }
                }
            }
            StmtKind::While(cond, body) => {
                let mut guard = 0;
                while eval_bool(cond, &mut self.vars, &self.scene, &mut self.ledger, s.line)? {
                    guard += 1;
                    if guard > 1024 {
                        return Err(verr(s.line, "while 超过 1024 次".into(),
                            "检查循环终止条件；或降低每帧迭代量".into()));
                    }
                    for st in body {
                        self.exec_stmt(st, flow)?;
                        if !matches!(flow, Flow::Normal) { break; }
                    }
                    match flow {
                        Flow::Break => { *flow = Flow::Normal; break; }       // 跳出循环，继续后续语句
                        Flow::Continue => { *flow = Flow::Normal; continue; } // 进入下一轮
                        Flow::Return => break,
                        Flow::Normal => {}
                    }
                }
            }
            StmtKind::For(name, range, body) => {
                let (start, count, step) = match range {
                    Expr::Call(f, args) if f == "__range" => {
                        let vals: Vec<f64> = args.iter()
                            .map(|a| eval_num(a, &mut self.vars, &self.scene, &mut self.ledger, s.line))
                            .collect::<Result<_, _>>()?;
                        let (a, b, st) = match vals.len() {
                            2 => (vals[0], vals[1], 1.0),
                            3 => (vals[0], vals[1], vals[2]),
                            _ => return Err(verr(s.line, "range 参数个数不对".into(), "range(a,b) 或 range(a,b,step)".into())),
                        };
                        if st == 0.0 { return Err(verr(s.line, "range step 不能为 0".into(), "step 用非 0 数字".into())); }
                        let cnt = if st > 0.0 { ((b - a) / st).ceil() } else { ((a - b) / (-st)).ceil() };
                        (a, cnt.max(0.0) as i64, st)
                    }
                    _ => {
                        let n = eval_num(range, &mut self.vars, &self.scene, &mut self.ledger, s.line)? as i64;
                        (0.0, n, 1.0)
                    }
                };
                for i in 0..count.clamp(0, 512) {
                    self.vars.insert(name.clone(), json!(start + i as f64 * step));
                    for st in body {
                        self.exec_stmt(st, flow)?;
                        if !matches!(flow, Flow::Normal) { break; }
                    }
                    match flow {
                        Flow::Break => { *flow = Flow::Normal; break; }
                        Flow::Continue => { *flow = Flow::Normal; continue; }
                        Flow::Return => break,
                        Flow::Normal => {}
                    }
                }
            }
            StmtKind::Return(_) => {
                // 运行时 return 提前结束当前帧执行（值暂不使用）
                *flow = Flow::Return;
            }
            StmtKind::Break => { *flow = Flow::Break; }
            StmtKind::Continue => { *flow = Flow::Continue; }
            // v0.8 for x in arr / for k in dict（运行时遍历）
            StmtKind::ForEach(name, iterable, body) => {
                let obj = eval_expr(iterable, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                let items: Vec<Value> = match obj {
                    Value::Array(a) => a,
                    Value::Object(m) => m.keys().map(|k| Value::String(k.clone())).collect(),
                    Value::String(s) => s.chars().map(|c| Value::String(c.to_string())).collect(),
                    _ => return Err(verr(s.line, "for in 只能遍历数组/字典/字符串".into(),
                        "用 for x in arr / for k in dict".into())),
                };
                for item in items.into_iter().take(512) {
                    self.vars.insert(name.clone(), item);
                    for st in body {
                        self.exec_stmt(st, flow)?;
                        if !matches!(flow, Flow::Normal) { break; }
                    }
                    match flow {
                        Flow::Break => { *flow = Flow::Normal; break; }
                        Flow::Continue => { *flow = Flow::Normal; continue; }
                        Flow::Return => break,
                        Flow::Normal => {}
                    }
                }
            }
            // v0.8 match：第一个匹配分支执行；_ 兜底
            StmtKind::Match(subject, arms) => {
                let sub = eval_expr(subject, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                let mut chosen: Option<&Vec<Stmt>> = None;
                let mut wildcard: Option<&Vec<Stmt>> = None;
                for (pats, guard, body) in arms {
                    for p in pats {
                        // wildcard 必须先识别再求值——`_` 不是变量，eval_expr 会因未定义报错
                        if let Expr::Ident(name) = p {
                            if name == "_" { wildcard = Some(body); continue; }
                        }
                        let pv = eval_expr(p, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                        // v0.9 when 守卫：模式命中后还要满足 guard
                        let guard_ok = match guard {
                            Some(g) => eval_bool(g, &mut self.vars, &self.scene, &mut self.ledger, s.line)?,
                            None => true,
                        };
                        if value_equal(&sub, &pv) && guard_ok { chosen = Some(body); break; }
                    }
                    if chosen.is_some() { break; }
                }
                if let Some(b) = chosen.or(wildcard) {
                    for st in b {
                        self.exec_stmt(st, flow)?;
                        if !matches!(flow, Flow::Normal) { break; }
                    }
                }
            }
            // v0.8 const：运行时等价于一次性 var（编译期已注入 env）
            StmtKind::Const(name, e, _ty) => {
                if !self.vars.contains_key(name) {
                    let v = eval_expr(e, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                    self.vars.insert(name.clone(), v);
                }
            }
            // v0.8 assert：条件为假立即报错（带行号），压幻觉
            StmtKind::Assert(e) => {
                if !eval_bool(e, &mut self.vars, &self.scene, &mut self.ledger, s.line)? {
                    return Err(verr(s.line, "assert 失败".into(),
                        "断言条件为假；检查不变量是否成立".into()));
                }
            }
            StmtKind::Call(name, args) => {
                // 运行时调用：inc/dec（累加器）+ stream 副作用函数
                let vals: Vec<Value> = args.iter()
                    .map(|a| eval_expr(a, &mut self.vars, &self.scene, &mut self.ledger, s.line))
                    .collect::<Result<_, _>>()?;
                match name.as_str() {
                    "inc" => { if let Some(k) = vals.first().and_then(|v| v.as_str()) { self.inc(k, 1.0); } }
                    "dec" => { if let Some(k) = vals.first().and_then(|v| v.as_str()) { self.inc(k, -1.0); } }
                    "stream_capacity" => {
                        if let Some(n) = vals.first().and_then(|v| v.as_f64()) { self.ledger.capacity = n; }
                    }
                    "stream_clear" => { self.ledger.tiles.clear(); self.ledger.used = 0.0; }
                    // v7.6 音频：audio_play("coin") → events，由运行时 engine-audio 消费
                    "audio_play" | "audio_stop" => {
                        let sound = vals.first().and_then(|v| v.as_str()).ok_or_else(|| {
                            let c = if name == "audio_play" { "play" } else { "stop" };
                            verr(s.line, format!("audio_{} 需要音效名字符串", c),
                                 format!("audio_{}(\"coin\")", c))
                        })?.to_string();
                        self.events.push(json!({
                            "event": name, "sound": sound,
                            "volume": vals.get(1).and_then(|v| v.as_f64()).unwrap_or(1.0),
                            "distance": vals.get(2).and_then(|v| v.as_f64()).unwrap_or(0.0),
                            "frame": self.frame, "time": self.time
                        }));
                    }
                    // v7.9 实体池：从预分配的隐藏实体(y=-100)里激活/回收，
                    // 不破坏"实体数编译期固定"约束，AI 能写真实堆叠/增长/刷怪。
                    "pool_spawn" => {
                        let prefix = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                            verr(s.line, "pool_spawn 需要 id 前缀".into(),
                                 "pool_spawn(\"enemy\", 0, 1, 0)".into()))?;
                        let get = |i: usize| vals.get(i).and_then(|v| v.as_f64()).unwrap_or(0.0);
                        let pos = [get(1), get(2), get(3)];
                        let mut spawned = -1.0;
                        if let Some(ents) = self.scene["entities"].as_array_mut() {
                            for (i, e) in ents.iter_mut().enumerate() {
                                if !e["id"].as_str().map(|id| id.starts_with(prefix)).unwrap_or(false) { continue; }
                                let hidden = e["position"].as_array().and_then(|p| p.get(1))
                                    .and_then(|v| v.as_f64()).map(|y| y < -50.0).unwrap_or(false);
                                if hidden {
                                    if let Some(p) = e["position"].as_array_mut() {
                                        for k in 0..3.min(p.len()) { p[k] = json!(pos[k]); }
                                    }
                                    e["active"] = json!(true);  // v9.0: 同步生命周期状态
                                    spawned = i as f64;
                                    break;
                                }
                            }
                        }
                        self.vars.insert("__last_spawn".into(), json!(spawned));
                    }
                    "pool_free" => {
                        let prefix = vals.first().and_then(|v| v.as_str()).unwrap_or("");
                        let idx = vals.get(1).and_then(|v| v.as_f64()).unwrap_or(-1.0) as isize;
                        if let Some(ents) = self.scene["entities"].as_array_mut() {
                            let mut n = 0isize;
                            for e in ents.iter_mut() {
                                if !e["id"].as_str().map(|id| id.starts_with(prefix)).unwrap_or(false) { continue; }
                                if n == idx {
                                    if let Some(p) = e["position"].as_array_mut() {
                                        if p.len() > 1 { p[1] = json!(-100.0); }
                                    }
                                    e["active"] = json!(false);  // v9.0: 同步生命周期状态
                                    break;
                                }
                                n += 1;
                            }
                        }
                    }
                    "pool_clear" => {
                        let prefix = vals.first().and_then(|v| v.as_str()).unwrap_or("");
                        if let Some(ents) = self.scene["entities"].as_array_mut() {
                            for e in ents.iter_mut() {
                                if !e["id"].as_str().map(|id| id.starts_with(prefix)).unwrap_or(false) { continue; }
                                if let Some(p) = e["position"].as_array_mut() {
                                    if p.len() > 1 { p[1] = json!(-100.0); }
                                }
                                e["active"] = json!(false);  // v9.0: 同步生命周期状态
                            }
                        }
                    }
                    // v9.0 实体生命周期作用域：一等存活状态，替代 y=-100 魔法数字。
                    // kill 不减实体数（编译期固定），只置 active=false + 移出场外（渲染兼容）。
                    "kill_entity" => {
                        let id = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                            verr(s.line, "kill_entity 需要实体 id".into(),
                                 "kill_entity(\"enemy0\")".into()))?;
                        let mut found = false;
                        if let Some(ents) = self.scene["entities"].as_array_mut() {
                            for e in ents.iter_mut() {
                                if e["id"].as_str() == Some(id) {
                                    e["active"] = json!(false);
                                    if let Some(p) = e["position"].as_array_mut() {
                                        if p.len() > 1 { p[1] = json!(-100.0); }
                                    }
                                    found = true;
                                    break;
                                }
                            }
                        }
                        if !found {
                            return Err(verr(s.line, format!("kill_entity 找不到实体 '{}'", id),
                                "用 scene_state 看实体 id；先 add_entity 再 kill".into()));
                        }
                    }
                    // revive 复用槽位：active=true + 恢复初始位置（从快照按 id 找）。
                    "revive_entity" => {
                        let id = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                            verr(s.line, "revive_entity 需要实体 id".into(),
                                 "revive_entity(\"enemy0\")".into()))?;
                        let home = self.initial_scene["entities"].as_array()
                            .and_then(|es| es.iter().find(|e| e["id"].as_str() == Some(id)))
                            .and_then(|e| e["position"].as_array().cloned());
                        let mut found = false;
                        if let Some(ents) = self.scene["entities"].as_array_mut() {
                            for e in ents.iter_mut() {
                                if e["id"].as_str() == Some(id) {
                                    e["active"] = json!(true);
                                    if let Some(pos) = &home { e["position"] = json!(pos); }
                                    found = true;
                                    break;
                                }
                            }
                        }
                        if !found {
                            return Err(verr(s.line, format!("revive_entity 找不到实体 '{}'", id),
                                "用 scene_state 看实体 id；先 add_entity 再 revive".into()));
                        }
                    }
                    // reset_scene：作用域边界，确定性恢复整份场景快照 + 清 timers/逐帧日志。
                    // persist 变量（vars）不动——分数是否跨关保留由游戏语义决定，引擎不替 AI 做主。
                    "reset_scene" => {
                        self.scene = self.initial_scene.clone();
                        self.timers.clear();
                        self.prints.clear();
                        self.events.clear();
                        self.errors.clear();
                        self.suspend = None;
                        self.coroutine_done = false;
                        self.current_index = 0;
                    }
                    // v7.8 批量实体：按 id 前缀操作，AI 写 tetris/invaders 不用逐个手搓
                    "move_all" | "hide_all" | "show_all" | "reset_all" => {
                        let prefix = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                            verr(s.line, format!("{} 需要 id 前缀", name),
                                 format!("{}(\"enemy\", 0, 1, 0)", name)))?;
                        let hidden = -100.0f64;  // 引擎实体数编译期固定，移出场外=隐藏
                        if let Some(ents) = self.scene["entities"].as_array_mut() {
                            for e in ents.iter_mut() {
                                if !e["id"].as_str().map(|id| id.starts_with(prefix)).unwrap_or(false) { continue; }
                                match name.as_str() {
                                    "move_all" => {
                                        let get = |i: usize| vals.get(i + 1).and_then(|v| v.as_f64()).unwrap_or(0.0);
                                        if let Some(p) = e["position"].as_array_mut() {
                                            for axis in 0..3.min(p.len()) {
                                                if let Some(v) = p[axis].as_f64() { p[axis] = json!(v + get(axis)); }
                                            }
                                        }
                                    }
                                    "hide_all" => {
                                        if let Some(p) = e["position"].as_array_mut() {
                                            if p.len() > 1 { p[1] = json!(hidden); }
                                        }
                                        e["active"] = json!(false);  // v9.0: 同步生命周期状态
                                    }
                                    "show_all" | "reset_all" => {
                                        // show_all 回原位：从 _ready 初始快照取；简化为回到 y=1
                                        if let Some(p) = e["position"].as_array_mut() {
                                            if p.len() > 1 { p[1] = json!(1.0); }
                                        }
                                        e["active"] = json!(true);  // v9.0: 同步生命周期状态
                                    }
                                    _ => {}
                                }
                            }
                        }
                    }
                    // v8.0 HUD：hud_text(id, "文字", x, y) / hud_bar(id, 值, 上限, x, y)
                    // 写进 scene["hud"]，renderer 在 composite 后叠加渲染。
                    "hud_text" | "hud_bar" | "hud_clear" => {
                        if name == "hud_clear" {
                            self.scene["hud"] = json!([]);
                        } else {
                            let id = vals.first().and_then(|v| v.as_str()).unwrap_or("text").to_string();
                            let (label, x, y) = if name == "hud_text" {
                                let txt = vals.get(1).and_then(|v| v.as_str()).unwrap_or("").to_string();
                                (txt, vals.get(2).and_then(|v| v.as_f64()).unwrap_or(0.02),
                                      vals.get(3).and_then(|v| v.as_f64()).unwrap_or(0.04))
                            } else {
                                let cur = vals.get(1).and_then(|v| v.as_f64()).unwrap_or(0.0);
                                let max = vals.get(2).and_then(|v| v.as_f64()).unwrap_or(1.0).max(1.0);
                                let filled = (cur / max * 10.0).round().max(0.0).min(10.0) as usize;
                                let label = format!("{} [{}{}] {}/{}",
                                    id.to_uppercase(), "#".repeat(filled),
                                    "-".repeat(10 - filled), cur as i64, max as i64);
                                (label, vals.get(3).and_then(|v| v.as_f64()).unwrap_or(0.02),
                                      vals.get(4).and_then(|v| v.as_f64()).unwrap_or(0.04))
                            };
                            if !self.scene["hud"].is_array() { self.scene["hud"] = json!([]); }
                            let arr = self.scene["hud"].as_array_mut().unwrap();
                            // 同 id 覆盖
                            if let Some(existing) = arr.iter_mut().find(|e| e["id"].as_str() == Some(id.as_str())) {
                                existing["text"] = json!(label);
                                existing["x"] = json!(x);
                                existing["y"] = json!(y);
                            } else {
                                arr.push(json!({"id": id, "text": label, "x": x, "y": y,
                                                "scale": 2, "color": [1.0, 1.0, 1.0], "bg": true}));
                            }
                        }
                    }
                    // v8.0 状态机：state_set(name) 改当前状态（存 vars["__state"]）
                    "state_set" => {
                        let n = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                            verr(s.line, "state_set 需要状态名".into(),
                                 "state_set(\"playing\")".into()))?.to_string();
                        self.vars.insert("__state".into(), json!(n));
                        // 进入状态时记录帧，供 state_time() 用
                        self.vars.insert("__state_frame".into(), json!(self.frame));
                        self.vars.insert("__state_time".into(), json!(self.time));
                    }
                    // v7.8 确定性随机：random_seed(n) 设种子（AI 自检可复现）
                    "random_seed" => {
                        let n = vals.first().and_then(|v| v.as_f64()).unwrap_or(12345.0) as u64;
                        self.vars.insert("__rng_state".into(), json!(n.max(1)));
                    }
                    // v7.6 网络：net_send(seq) → events，运行时 engine-net 广播位置
                    "net_send" => {
                        let seq = vals.first().and_then(|v| v.as_f64()).unwrap_or(0.0) as u64;
                        self.events.push(json!({
                            "event": "net_send", "seq": seq,
                            "frame": self.frame, "time": self.time
                        }));
                    }
                    // v0.9 emit：事件进 trace.events，同时设 sig_<name> 变量供脚本读取
                    "emit" => {
                        let ev = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                            verr(s.line, "emit 需要事件名字符串".into(), "emit(\"event_name\", payload)".into()))?.to_string();
                        let payload = vals.get(1).cloned().unwrap_or(Value::Bool(true));
                        self.events.push(json!({"event": ev, "payload": payload, "frame": self.frame, "time": self.time}));
                        self.vars.insert(format!("sig_{}", ev), payload.clone());
                        // 同步到 vars 供查询函数读取（eval_call 无 Runtime 引用）
                        let ck = format!("__event_count_{}", ev);
                        let cnt = self.vars.get(&ck).and_then(|v| v.as_f64()).unwrap_or(0.0) + 1.0;
                        self.vars.insert(ck, json!(cnt));
                        self.vars.insert(format!("__event_frame_{}", ev), json!(self.frame));
                    }
                    // v0.9 timer(name, sec)：命名定时器，到期时间 = 当前 time + sec
                    "timer" => {
                        let tname = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                            verr(s.line, "timer 需要名字".into(), "timer(\"name\", 2.0)".into()))?.to_string();
                        let sec = vals.get(1).and_then(|v| v.as_f64()).ok_or_else(||
                            verr(s.line, "timer 需要秒数".into(), "timer(\"name\", 2.0)".into()))?;
                        self.timers.insert(tname.clone(), self.time + sec);
                        self.vars.insert(format!("__timer_{}", tname), json!(self.time + sec));
                    }
                    // v1.4 yield_wait(sec)：协程挂起——本帧停在这里，sec 秒后从下一行继续。
                    // 与 timer 的区别：timer 只是查询（逻辑仍每帧跑完整 body）；
                    // yield_wait 真正跳过后续语句，让 AI 能写"等 2 秒 → 再做 B"的顺序脚本。
                    "yield_wait" => {
                        let sec = vals.first().and_then(|v| v.as_f64()).ok_or_else(||
                            verr(s.line, "yield_wait 需要秒数".into(), "yield_wait(2.0)".into()))?;
                        if sec < 0.0 {
                            return Err(verr(s.line, "yield_wait 秒数不能为负".into(),
                                "yield_wait(0) 表示下一帧继续".into()));
                        }
                        self.suspend = Some(Suspend {
                            resume_index: self.current_index + 1,
                            until_time: self.time + sec,
                        });
                    }
                    // v0.8 print：把参数拼成字符串记进 trace，可调试也可评分
                    "print" => {
                        let text: Vec<String> = vals.iter().map(|v| value_as_str(v).unwrap_or_else(|| format!("{:?}", v))).collect();
                        self.prints.push(text.join(" "));
                    }
                    // 语句形式调用（忽略返回值）；表达式形式 var ok = stream_load(...) 走 eval_call
                    "stream_load" | "stream_unload" => {
                        let _ = eval_call(name, &vals, &mut self.vars, &self.scene, &mut self.ledger, s.line)?;
                    }
                    // v0.6 容器方法：arr.append(x) / arr.pop_back() / d.erase(k)
                    name if name.contains('.') => {
                        self.container_method(name, &vals, s.line)?;
                    }
                    other => return Err(verr(s.line, format!("运行时不支持调用 '{}'", other),
                        "运行时可用: inc/dec, stream_*, arr.append/pop_back/erase；查询用 stream_*() 表达式".into())),
                }
            }
            StmtKind::Scene(_, _) | StmtKind::Func(_, _, _, _) | StmtKind::At(_, _) | StmtKind::Signal(_)
            | StmtKind::Contract(_) | StmtKind::Dialect(_) => {
                // 这些是编译期结构，不进 _update body（contract 在 compile_source 归一化时已消费）
            }
            StmtKind::Destructure(_, _) | StmtKind::ForEachDestructure(_, _, _) => {
                // 只可能出现在忘记降糖的调用路径：给可执行的内部错误，不静默执行错语义。
                return Err(verr(s.line, "解构语法必须先降糖".into(),
                    "确认编译管线调用了 parser::lower_destructuring".into()));
            }
        }
        Ok(())
    }

    /// v0.6 容器方法：arr.append(x) / arr.pop_back() / arr.erase(i) / d.erase(k)。
    /// 只操作 vars 里的用户容器；未知方法明确报错（压幻觉）。
    fn container_method(&mut self, name: &str, vals: &[Value], line: usize) -> Result<(), VmError> {
        let dot = name.rfind('.').ok_or_else(|| verr(line, "容器方法写法不对".into(),
            "用 arr.append(x) / arr.pop_back() / d.erase(k)".into()))?;
        let (base, method) = (&name[..dot], &name[dot + 1..]);
        if !self.vars.contains_key(base) {
            return Err(verr(line, format!("容器 '{}' 未定义", base),
                "先用 var arr = [] / persist cache = {} 定义".into()));
        }
        match method {
            "append" | "push" => {
                let v = vals.first().cloned().ok_or_else(|| verr(line, "append 需要 1 个参数".into(),
                    "arr.append(value)".into()))?;
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => {
                        if a.len() >= 512 { return Err(verr(line, "数组超过 512 元素上限".into(),
                            "用 pop_back/erase 及时淘汰；或缩小数据集".into())); }
                        a.push(v); Ok(())
                    }
                    _ => Err(verr(line, format!("'{}' 不是数组", base), "append 只能用于数组".into())),
                }
            }
            "pop_back" | "pop" => {
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => {
                        a.pop();
                        Ok(())
                    }
                    _ => Err(verr(line, format!("'{}' 不是数组", base), "pop_back 只能用于数组".into())),
                }
            }
            "erase" | "remove" => {
                let key = vals.first().ok_or_else(|| verr(line, "erase 需要 1 个参数".into(),
                    "arr.erase(i) / d.erase(\"k\")".into()))?;
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => {
                        let i = key.as_f64().ok_or_else(|| verr(line, "数组 erase 需要数字下标".into(),
                            "arr.erase(0)".into()))? as usize;
                        if i < a.len() { a.remove(i); }
                        Ok(())
                    }
                    Some(Value::Object(m)) => {
                        m.remove(&value_key(key));
                        Ok(())
                    }
                    _ => Err(verr(line, format!("'{}' 不是容器", base), "erase 用于数组或字典".into())),
                }
            }
            "clear" => {
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => { a.clear(); Ok(()) }
                    Some(Value::Object(m)) => { m.clear(); Ok(()) }
                    _ => Err(verr(line, format!("'{}' 不是容器", base), "clear 用于数组或字典".into())),
                }
            }
            // v0.9 原地容器方法（GDScript 对齐）
            "sort" => {
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => {
                        let mut nums: Vec<f64> = a.iter().filter_map(|v| v.as_f64()).collect();
                        nums.sort_by(|x, y| x.partial_cmp(y).unwrap_or(std::cmp::Ordering::Equal));
                        *a = nums.into_iter().map(|x| json!(x)).collect();
                        Ok(())
                    }
                    _ => Err(verr(line, format!("'{}' 不是数组", base), "sort 只能用于数字数组".into())),
                }
            }
            "reverse" => {
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => { a.reverse(); Ok(()) }
                    _ => Err(verr(line, format!("'{}' 不是数组", base), "reverse 只能用于数组".into())),
                }
            }
            "pop_front" => {
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => { if !a.is_empty() { a.remove(0); } Ok(()) }
                    _ => Err(verr(line, format!("'{}' 不是数组", base), "pop_front 只能用于数组".into())),
                }
            }
            "insert" => {
                let i = vals.first().and_then(|v| v.as_f64()).ok_or_else(|| verr(line, "insert 需要下标".into(),
                    "arr.insert(index, value)".into()))? as usize;
                let v = vals.get(1).cloned().ok_or_else(|| verr(line, "insert 需要值".into(),
                    "arr.insert(index, value)".into()))?;
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => {
                        let at = i.min(a.len());
                        a.insert(at, v);
                        Ok(())
                    }
                    _ => Err(verr(line, format!("'{}' 不是数组", base), "insert 只能用于数组".into())),
                }
            }
            "remove_at" => {
                let i = vals.first().and_then(|v| v.as_f64()).ok_or_else(|| verr(line, "remove_at 需要下标".into(),
                    "arr.remove_at(index)".into()))? as usize;
                match self.vars.get_mut(base) {
                    Some(Value::Array(a)) => { if i < a.len() { a.remove(i); } Ok(()) }
                    _ => Err(verr(line, format!("'{}' 不是数组", base), "remove_at 只能用于数组".into())),
                }
            }
            "merge" => {
                // d.merge(other) —— 原地合并（other 覆盖同名 key）
                if let Some(Value::Object(other)) = vals.first() {
                    match self.vars.get_mut(base) {
                        Some(Value::Object(m)) => {
                            for (k, v) in other { m.insert(k.clone(), v.clone()); }
                            Ok(())
                        }
                        _ => Err(verr(line, format!("'{}' 不是字典", base), "merge 只能用于字典".into())),
                    }
                } else {
                    Err(verr(line, "merge 需要字典参数".into(), "d.merge({\"k\": v})".into()))
                }
            }
            other => Err(verr(line, format!("容器 '{}' 没有方法 '{}'", base, other),
                "可用: append/push, pop_back/pop/pop_front, erase/remove/remove_at, clear, sort, reverse, insert, merge".into())),
        }
    }

    fn inc(&mut self, key: &str, d: f64) {
        let cur = self.vars.get(key).and_then(|v| v.as_f64()).unwrap_or(0.0);
        self.vars.insert(key.into(), json!(cur + d));
    }

    /// 赋值：区分 ①用户变量/容器 ②场景全局对象 ③实体属性
    fn assign(&mut self, path: &str, v: Value, line: usize) -> Result<(), VmError> {
        // 索引写入：cache["k"] / cache[i] / arr[i] = v（v0.4 可变容器）
        // 路径形态：cache#(key)#，其中 key 可能是 变量 / 数字 / 字符串 / 简单算式。
        // 若 base 是 vars 里的 Array/Object → 写容器；否则退回实体索引 enemy[i].x。
        let mut resolved = path.to_string();
        let mut indexed: Option<(String, Value)> = None;
        if let Some(open) = path.find('#') {
            if let Some(rel) = path[open + 1..].find('#') {
                let end = open + 1 + rel;
                let expr_text = &path[open + 1..end];
                let key = eval_index_val(expr_text, &self.vars)
                    .ok_or_else(|| verr(line, format!("索引 '{}' 求不出值", expr_text),
                        "用变量/数字/字符串，如 i / \"tile_3\"".into()))?;
                let base = path[..open].to_string();
                let tail = &path[end + 1..];
                // 只有 base 确实是用户容器变量时才走容器写入；
                // 否则维持旧的实体索引语义：enemy[1].position.y → enemy1.position.y
                if matches!(self.vars.get(&base), Some(Value::Array(_)) | Some(Value::Object(_))) {
                    resolved = format!("{}{}", base, tail);
                    indexed = Some((base, key));
                } else {
                    resolved = format!("{}{}{}", base, value_key(&key), tail);
                }
            }
        }

        if let Some((base, key)) = indexed {
            // v3.1: arr[i].x = v 的 tail 是 ".x"——容器写入时要落到元素内的分量，
            // 不能把整个 Vector3 元素替换成标量（曾把 arr[1] 变成 9.0）。
            let comp = resolved.strip_prefix(&base).and_then(|r| r.strip_prefix('.'))
                .and_then(|c| match c {
                    "x" | "r" | "0" => Some(0usize),
                    "y" | "g" | "1" => Some(1usize),
                    "z" | "b" | "2" => Some(2usize),
                    _ => None,
                });
            if let Some(container) = self.vars.get_mut(&base) {
                match container {
                    Value::Array(arr) => {
                        // 下标只接受数字。旧代码把 bool 当 1/0（a[flag]=9 能写），
                        // 但读路径 Expr::Index 只认 Number——同样的 a[flag] 写进去读不出，
                        // 行为分裂。统一收紧：bool 下标明确拒绝，不给静默死代码。
                        let i = match &key {
                            Value::Number(n) => n.as_f64().unwrap_or(0.0) as isize,
                            _ => return Err(verr(line, "数组下标必须是数字".into(),
                                "用 arr[i] = v，i 是数字变量；bool 不能当下标".into())),
                        };
                        if i < 0 || i as usize >= arr.len() {
                            return Err(verr(line, format!("数组下标越界: {}", i),
                                format!("数组长度 {}，先 var {} = [0, 0, ...] 预分配", arr.len(), base)));
                        }
                        if let Some(c) = comp {
                            // 分量写入是严格操作：目标元素必须是向量、写入值必须是数字。
                            // 含糊接受会静默吞掉类型错误（压幻觉原则）。
                            let n = match &v {
                                Value::Number(n) => n.as_f64().unwrap_or(0.0),
                                _ => return Err(verr(line,
                                    format!("分量 {} 只能写数字，收到 {}", c, value_key(&v)),
                                    "写 arr[i].x = 1.0 这样的数字".into())),
                            };
                            let elem = &mut arr[i as usize];
                            match elem {
                                Value::Array(vec) if c < vec.len() => vec[c] = json!(n),
                                _ => return Err(verr(line, format!("'{}[{}]' 不是向量，没有分量 {}", base, i, c),
                                    "先用 Vector3(...) 初始化数组元素".into())),
                            }
                        } else {
                            arr[i as usize] = v;
                        }
                        return Ok(());
                    }
                    Value::Object(map) => {
                        let k = value_key(&key);
                        map.insert(k, v);
                        return Ok(());
                    }
                    _ => {}
                }
            }
        }

        let path = resolved.as_str();
        let parts: Vec<&str> = path.split('.').collect();
        let head = parts[0];
        // 用户变量（单段，或无点）
        if parts.len() == 1 {
            self.vars.insert(head.into(), v);
            return Ok(());
        }
        // v3.1: 变量是 Vector3 数组时允许 q.y = 0.1 / q[1] = 0.1 形式的分量写入。
        // 只在 head 确实是 var/persist 数组时生效，不影响实体/全局对象路径。
        if parts.len() == 2 {
            if let Some(Value::Array(arr)) = self.vars.get_mut(parts[0]) {
                let c = match parts[1] {
                    "x" | "r" | "0" => Some(0usize),
                    "y" | "g" | "1" => Some(1usize),
                    "z" | "b" | "2" => Some(2usize),
                    _ => None,
                };
                if let Some(i) = c {
                    if i >= arr.len() {
                        return Err(verr(line, format!("向量分量越界: {}", i),
                            "Vector3 只有 x/y/z 三个分量".into()));
                    }
                    arr[i] = v;
                    return Ok(());
                }
            }
        }
        // 场景全局对象：camera.distance / sky.time_of_day / fog.density ...
        // v1.3 压幻觉：运行时也校验属性名（原来只认 head，camera.nope 会静默写入 JSON）。
        // 与编译期共用 OBJ_PROPS 单一数据源——不出现"编译期拦得住、运行时放过去"的分裂。
        if let Some((_, props)) = OBJ_PROPS.iter().find(|(o, _)| *o == head) {
            let prop = parts[1];
            if !props.contains(&prop) {
                let hint = suggest(prop, props)
                    .map(|s| format!("你是不是想写 '{}.{}'？", head, s))
                    .unwrap_or_else(|| format!("{} 可用属性: {}", head, props.join(" / ")));
                return Err(verr(line, format!("{} 没有属性 '{}'", head, prop), hint));
            }
            let mut cur = &mut self.scene[head];
            for p in &parts[1..parts.len()-1] { cur = &mut cur[*p]; }
            cur[parts[parts.len()-1]] = v;
            return Ok(());
        }
        // 实体属性：tower.position.x / e.color.r 等
        // v1.3 压幻觉：属性名必须在实体已定义字段里（原来会给不存在的字段插入 null 再失败），
        // 轴名必须是 x/y/z 或 r/g/b（原来 `_ => 0` 让 position.w 静默改 x）。
        if let Some(ent) = self.scene["entities"].as_array_mut() {
            if let Some(target) = ent.iter_mut().find(|e| e["id"].as_str() == Some(head)) {
                let prop = *parts.get(1).unwrap_or(&"position");
                if target.get(prop).is_none() {
                    let pool: Vec<String> = target.as_object()
                        .map(|m| m.keys().cloned().collect()).unwrap_or_default();
                    let pool_refs: Vec<&str> = pool.iter().map(String::as_str).collect();
                    let hint = suggest(prop, &pool_refs)
                        .map(|s| format!("你是不是想写 '{}.{}'？", head, s))
                        .unwrap_or_else(|| format!("实体 '{}' 可用属性: {}", head, pool_refs.join(" / ")));
                    return Err(verr(line, format!("实体 '{}' 没有属性 '{}'", head, prop), hint));
                }
                let cur = &mut target[prop];
                if parts.len() > 2 {
                    let axis = *parts.get(2).unwrap_or(&"x");
                    let idx = match axis {
                        "x" | "r" | "0" => 0, "y" | "g" | "1" => 1,
                        "z" | "b" | "2" => 2,
                        _ => return Err(verr(line,
                            format!("实体 '{}' 的 {} 没有轴 '{}'", head, prop, axis),
                            format!("{} 可用轴: x / y / z（颜色用 r / g / b）", prop))),
                    };
                    if let Some(arr) = cur.as_array_mut() {
                        if idx < arr.len() { arr[idx] = v; return Ok(()); }
                    }
                } else {
                    *cur = v;
                    return Ok(());
                }
            }
        }
        Err(verr(line, format!("找不到实体 '{}' 或属性 '{}'", head, path),
            "先用 add_model/add_entity 定义实体；或用 camera/sky/fog/light/post 的字段".into()))
    }
}

#[derive(Clone, Debug)]
enum Flow { Normal, Return, Break, Continue }

/// 把索引求值成 Value（数字 / 字符串 / 变量引用）
fn eval_index_val(text: &str, vars: &HashMap<String, Value>) -> Option<Value> {
    let text = text.trim();
    // 字符串字面量 "tile_3"
    if text.len() >= 2 && text.starts_with('"') && text.ends_with('"') {
        return Some(Value::String(text[1..text.len()-1].to_string()));
    }
    if text == "true" { return Some(json!(true)); }
    if text == "false" { return Some(json!(false)); }
    if let Ok(n) = text.parse::<f64>() { return Some(json!(n)); }
    if let Some(v) = vars.get(text) { return Some(v.clone()); }
    // 简单二元 + - * /：i+1 / "tile"+str(i)（str 已折叠为字符串）
    for op in ['+', '-', '*', '/'] {
        if let Some(pos) = text.rfind(op) {
            let a = eval_index_val(&text[..pos], vars)?;
            let b = eval_index_val(&text[pos + 1..], vars)?;
            if op == '+' {
                // 只有真实字符串才拼接——数字必须走算术，否则 score+1 变 "01"（回归 bug）
                if a.is_string() || b.is_string() {
                    return Some(Value::String(format!("{}{}", value_as_str(&a)?, value_as_str(&b)?)));
                }
                if let (Some(x), Some(y)) = (a.as_f64(), b.as_f64()) { return Some(json!(x + y)); }
                return None;
            }
            if let (Some(x), Some(y)) = (a.as_f64(), b.as_f64()) {
                return Some(json!(match op { '-' => x - y, '*' => x * y, '/' => x / y, _ => unreachable!() }));
            }
        }
    }
    None
}

fn type_name(v: &Value) -> &'static str {
    match v { Value::String(_) => "字符串", Value::Array(_) => "数组", Value::Object(_) => "字典",
              Value::Number(_) => "数字", Value::Bool(_) => "布尔", _ => "值" }
}

/// v0.7 查询类方法：返回 Some(Value) 表示已处理；None 表示未知方法（继续其他分派）
fn method_value(container: &Value, method: &str, args: &[Value], _line: usize) -> Result<Option<Value>, VmError> {
    let num = |i: usize, default: f64| -> f64 {
        args.get(i).and_then(|v| v.as_f64()).unwrap_or(default)
    };
    match container {
        Value::String(s) => match method {
            "length" | "size" => Ok(Some(json!(s.chars().count()))),
            "substr" => {
                let start = num(0, 0.0) as isize;
                let len = num(1, s.chars().count() as f64) as usize;
                let cs: Vec<char> = s.chars().collect();
                let st = start.max(0) as usize;
                let en = (st + len).min(cs.len());
                Ok(Some(Value::String(if st < en { cs[st..en].iter().collect() } else { String::new() })))
            }
            "find" => {
                let needle = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                let p = s.find(&needle).map(|i| s[..i].chars().count() as f64).unwrap_or(-1.0);
                Ok(Some(json!(p)))
            }
            "contains" | "has" => {
                let needle = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                Ok(Some(json!(s.contains(&needle))))
            }
            "rfind" => {
                let needle = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                let p = s.rfind(&needle).map(|i| s[..i].chars().count() as f64).unwrap_or(-1.0);
                Ok(Some(json!(p)))
            }
            "begins_with" | "starts_with" => {
                let p = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                Ok(Some(json!(s.starts_with(&p))))
            }
            "ends_with" => {
                let p = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                Ok(Some(json!(s.ends_with(&p))))
            }
            "replace" => {
                let from = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                let to = args.get(1).and_then(|v| value_as_str(v)).unwrap_or_default();
                Ok(Some(Value::String(s.replace(&from, &to))))
            }
            "join" => {
                // 数组.join(sep) 或 sep.join(数组) —— 这里处理 sep 是字符串、参数是数组
                let sep = s.as_str();
                let parts: Vec<String> = args.first()
                    .and_then(|v| v.as_array())
                    .map(|a| a.iter().map(|x| value_as_str(x).unwrap_or_default()).collect())
                    .unwrap_or_default();
                Ok(Some(Value::String(parts.join(sep))))
            }
            "strip" | "strip_edges" | "trim" => Ok(Some(Value::String(s.trim().to_string()))),
            "left" => {
                let n = num(0, 0.0) as usize;
                Ok(Some(Value::String(s.chars().take(n).collect())))
            }
            "right" => {
                let n = num(0, 0.0) as usize;
                let cs: Vec<char> = s.chars().collect();
                Ok(Some(Value::String(if n >= cs.len() { s.clone() } else { cs[cs.len()-n..].iter().collect() })))
            }
            "repeat" => {
                let n = num(0, 0.0).max(0.0) as usize;
                Ok(Some(Value::String(s.repeat(n.min(1024)))))
            }
            "upper" | "to_upper" => Ok(Some(Value::String(s.to_uppercase()))),
            "lower" | "to_lower" => Ok(Some(Value::String(s.to_lowercase()))),
            "split" => {
                let sep = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                let parts: Vec<Value> = if sep.is_empty() {
                    s.chars().map(|c| Value::String(c.to_string())).collect()
                } else {
                    s.split(&sep).map(|x| Value::String(x.to_string())).collect()
                };
                Ok(Some(Value::Array(parts)))
            }
            "split_floats" => {
                let sep = args.first().and_then(|v| value_as_str(v)).unwrap_or_default();
                let parts: Vec<Value> = if sep.is_empty() { vec![] } else {
                    s.split(&sep).filter_map(|x| x.trim().parse::<f64>().ok()).map(|x| json!(x)).collect()
                };
                Ok(Some(Value::Array(parts)))
            }
            _ => Ok(None),
        },
        Value::Array(a) => match method {
            "length" | "size" => Ok(Some(json!(a.len()))),
            "sum" => Ok(Some(json!(a.iter().filter_map(|v| v.as_f64()).sum::<f64>()))),
            "min" => Ok(Some(json!(a.iter().filter_map(|v| v.as_f64()).fold(f64::INFINITY, f64::min)))),
            "max" => Ok(Some(json!(a.iter().filter_map(|v| v.as_f64()).fold(f64::NEG_INFINITY, f64::max)))),
            "get" => {
                let i = num(0, 0.0) as isize;
                let d = args.get(1).cloned().unwrap_or(Value::Null);
                Ok(Some(if i >= 0 && (i as usize) < a.len() { a[i as usize].clone() } else { d }))
            }
            "has" => {
                let i = num(0, -1.0) as isize;
                Ok(Some(json!(i >= 0 && (i as usize) < a.len())))
            }
            "find" => {
                let needle = args.first().cloned().unwrap_or(Value::Null);
                let p = a.iter().position(|v| value_equal(v, &needle)).map(|i| i as f64).unwrap_or(-1.0);
                Ok(Some(json!(p)))
            }
            "count" => {
                let needle = args.first().cloned().unwrap_or(Value::Null);
                Ok(Some(json!(a.iter().filter(|v| value_equal(v, &needle)).count())))
            }
            "slice" => {
                // GDScript: arr.slice(start, end) —— [start, end)
                let st = num(0, 0.0) as isize;
                let en = if args.len() > 1 { num(1, a.len() as f64) as isize } else { a.len() as isize };
                let lo = st.max(0) as usize;
                let hi = (en.max(0) as usize).min(a.len());
                Ok(Some(Value::Array(if lo < hi { a[lo..hi].to_vec() } else { vec![] })))
            }
            "duplicate" | "clone" => Ok(Some(Value::Array(a.clone()))),
            "sorted" => {
                let mut nums: Vec<f64> = a.iter().filter_map(|v| v.as_f64()).collect();
                nums.sort_by(|x, y| x.partial_cmp(y).unwrap_or(std::cmp::Ordering::Equal));
                Ok(Some(Value::Array(nums.into_iter().map(|x| json!(x)).collect())))
            }
            "reversed" => {
                let mut out = a.clone(); out.reverse();
                Ok(Some(Value::Array(out)))
            }
            "flatten" => {
                let mut out = Vec::new();
                for v in a {
                    if let Some(sub) = v.as_array() { out.extend(sub.iter().cloned()); }
                    else { out.push(v.clone()); }
                }
                Ok(Some(Value::Array(out)))
            }
            _ => Ok(None),
        },
        Value::Object(m) => match method {
            "length" | "size" => Ok(Some(json!(m.len()))),
            "get" => {
                let k = args.first().map(value_key).unwrap_or_default();
                let d = args.get(1).cloned().unwrap_or(Value::Null);
                Ok(Some(m.get(&k).cloned().unwrap_or(d)))
            }
            "has" | "contains" => {
                let k = args.first().map(value_key).unwrap_or_default();
                Ok(Some(json!(m.contains_key(&k))))
            }
            "keys" => Ok(Some(Value::Array(m.keys().map(|k| Value::String(k.clone())).collect()))),
            "values" => Ok(Some(Value::Array(m.values().cloned().collect()))),
            "duplicate" | "clone" => Ok(Some(Value::Object(m.clone()))),
            "merged" => {
                // d.merged(other) —— 返回合并后的新字典（other 覆盖同名 key）
                let mut out = m.clone();
                if let Some(Value::Object(other)) = args.first() {
                    for (k, v) in other { out.insert(k.clone(), v.clone()); }
                }
                Ok(Some(Value::Object(out)))
            }
            _ => Ok(None),
        },
        _ => Ok(None),
    }
}

/// v0.7：容器/字符串 in 判断用的宽松相等（数字与字符串分别比）
fn value_equal(a: &Value, b: &Value) -> bool {
    if let (Some(x), Some(y)) = (a.as_f64(), b.as_f64()) {
        return (x - y).abs() < 1e-9;
    }
    a == b
}

fn value_key(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => format!("{}", n.as_f64().unwrap_or(0.0) as i64),
        Value::Bool(b) => b.to_string(),
        _ => format!("{:?}", v),
    }
}

/// 实体是否存活（v9.0 生命周期单一判定点）。
/// 新实体有 active 布尔字段，优先读它；旧场景 JSON 没有该字段时回退 y>=-50 魔法数字，
/// 保证历史游戏/考试答案零回归。所有存活判定（is_active/pool_active）都走这里，
/// 消除 y<-50 散落多处的漂移风险。
// ---------- v10.2 lambda 一等函数值 ----------
// 闭包值用 JSON 表示：{"__lambda": {"params":[...], "body":<Expr JSON>, "captured":{name:value}}}
// 这样不用改 Value 类型（serde_json::Value），eval_expr/eval_call 纯函数签名保持不变。

/// 收集表达式里引用的自由变量名（排除参数绑定、Call 的函数名、内置常量）。
fn collect_free_idents(e: &Expr, bound: &std::collections::HashSet<String>,
                       out: &mut std::collections::HashSet<String>) {
    match e {
        Expr::Ident(s) => { if !bound.contains(s) { out.insert(s.clone()); } }
        Expr::Call(f, args) => {
            // 函数名不是变量；但如果是调用一个变量里的函数值，f 会被内联阶段处理，这里保守跳过
            let _ = f;
            for a in args { collect_free_idents(a, bound, out); }
        }
        Expr::Vector3(a, b, c) | Expr::Ternary(a, b, c) => {
            collect_free_idents(a, bound, out);
            collect_free_idents(b, bound, out);
            collect_free_idents(c, bound, out);
        }
        Expr::Bin(a, _, b) => { collect_free_idents(a, bound, out); collect_free_idents(b, bound, out); }
        Expr::Array(items) => for x in items { collect_free_idents(x, bound, out); },
        Expr::Dict(pairs) => for (_, v) in pairs { collect_free_idents(v, bound, out); },
        Expr::Index(a, i) => { collect_free_idents(a, bound, out); collect_free_idents(i, bound, out); }
        Expr::EntityIndex(_, i, _) => collect_free_idents(i, bound, out),
        Expr::Path(_) => {}
        Expr::Method(obj, _, args) => {
            collect_free_idents(obj, bound, out);
            for a in args { collect_free_idents(a, bound, out); }
        }
        Expr::Lambda(name, params, body) => {
            // 内层 lambda：外层参数 + 内层参数 + 自身名字都算 bound
            let mut inner = bound.clone();
            for p in params { inner.insert(p.clone()); }
            if let Some(n) = name { inner.insert(n.clone()); }
            collect_free_in_lambda_body(body, &inner, out);
        }
        _ => {}
    }
}

/// v10.4：按语句顺序收集块体自由变量。
/// 块内 `var y = ...` 之后的 y 算局部，不该意外捕获外层同名变量。
fn collect_free_in_lambda_stmts(stmts: &[Stmt], bound: &std::collections::HashSet<String>,
                                out: &mut std::collections::HashSet<String>) {
    let mut inner = bound.clone();
    for s in stmts {
        match &s.kind {
            StmtKind::Var(n, e, _) | StmtKind::Const(n, e, _) => {
                collect_free_idents(e, &inner, out);
                inner.insert(n.clone());
            }
            StmtKind::Assign(p, e) => {
                collect_free_idents(e, &inner, out);
                if !p.contains('.') && !p.contains('#') { inner.insert(p.clone()); }
            }
            StmtKind::Return(e) | StmtKind::Assert(e) => collect_free_idents(e, &inner, out),
            StmtKind::Call(_, args) => {
                for a in args { collect_free_idents(a, &inner, out); }
            }
            StmtKind::If(cond, then_b, else_b) => {
                collect_free_idents(cond, &inner, out);
                collect_free_in_lambda_stmts(then_b, &inner, out);
                collect_free_in_lambda_stmts(else_b, &inner, out);
            }
            _ => {}
        }
    }
}

fn collect_free_in_lambda_body(body: &LambdaBody, bound: &std::collections::HashSet<String>,
                               out: &mut std::collections::HashSet<String>) {
    match body {
        LambdaBody::Expr(e) => collect_free_idents(e, bound, out),
        LambdaBody::Block(stmts) => collect_free_in_lambda_stmts(stmts, bound, out),
    }
}

/// 构造闭包值：捕获 body 引用的自由变量（定义时快照）。
fn make_lambda(name: Option<&str>, params: &[String], body: &LambdaBody,
               vars: &HashMap<String, Value>, depth: usize) -> Result<Value, VmError> {
    let mut bound: std::collections::HashSet<String> = params.iter().cloned().collect();
    if let Some(n) = name { bound.insert(n.to_string()); }
    let mut free = std::collections::HashSet::new();
    collect_free_in_lambda_body(body, &bound, &mut free);
    let mut captured = serde_json::Map::new();
    for name in free {
        // 只捕获当前存在的变量；input_* / 未定义的不捕获（运行时自然为 0/报错）
        if let Some(v) = vars.get(&name) {
            captured.insert(name, v.clone());
        }
    }
    Ok(json!({
        "__lambda": {
            "name": name,
            "depth": depth,
            "params": params,
            "body": serde_json::to_value(body).unwrap_or(Value::Null),
            "captured": captured,
        }
    }))
}

/// 从 Value 里取出 lambda 内容。
fn as_lambda(v: &Value) -> Option<&serde_json::Map<String, Value>> {
    v.get("__lambda").and_then(|x| x.as_object())
}

/// v10.4 执行 lambda 块体：局部绑定 + if/return + 纯调用。
/// 返回 (最后值, 显式 return 值)——显式 return 要穿透嵌套 if。
fn exec_lambda_block(stmts: &[Stmt], vars: &mut HashMap<String, Value>, scene: &Value,
                     ledger: &mut StreamLedger, _line: usize) -> Result<(Value, Option<Value>), VmError> {
    let mut last = Value::Null;
    for s in stmts {
        match &s.kind {
            StmtKind::Var(n, e, ty) | StmtKind::Const(n, e, ty) => {
                let v = eval_expr(e, vars, scene, ledger, s.line)?;
                check_type(&v, ty, n, s.line)?;
                vars.insert(n.clone(), v.clone());
                last = v;
            }
            StmtKind::Assign(path, e) => {
                // parser 已拦住带点/容器下标的写；运行时再挡一层，防止手写 AST 绕过
                if path.contains('.') || path.contains('#') {
                    return Err(verr(s.line, "lambda 块体不能写场景属性或容器".into(),
                        "闭包只做纯计算；把状态写回放到 _update 主体里".into()));
                }
                let v = eval_expr(e, vars, scene, ledger, s.line)?;
                vars.insert(path.clone(), v.clone());
                last = v;
            }
            StmtKind::Return(e) => {
                return Ok((last, Some(eval_expr(e, vars, scene, ledger, s.line)?)));
            }
            StmtKind::Assert(e) => { eval_expr(e, vars, scene, ledger, s.line)?; last = Value::Null; }
            StmtKind::Call(name, args) => {
                last = eval_expr(&Expr::Call(name.clone(), args.clone()), vars, scene, ledger, s.line)?;
            }
            StmtKind::If(cond, then_b, else_b) => {
                let c = eval_expr(cond, vars, scene, ledger, s.line)?;
                let truthy = c.as_bool().unwrap_or_else(|| c.as_f64().map(|n| n != 0.0).unwrap_or(false));
                let branch = if truthy { then_b } else { else_b };
                let (b_last, b_ret) = exec_lambda_block(branch, vars, scene, ledger, s.line)?;
                if let Some(v) = b_ret { return Ok((b_last, Some(v))); }
                last = b_last;
            }
            _ => return Err(verr(s.line, "lambda 块体不支持这条语句".into(),
                "块体只支持 var / const / 赋值 / if / return / 纯调用".into())),
        }
    }
    Ok((last, None))
}

/// 调用闭包：captured + 参数绑定进临时 vars，求值表达式体或块体。
/// 临时 vars 不污染全局；命名 lambda 把自身（depth+1）注入临时 vars 实现有界递归。
fn call_lambda(lambda_v: &Value, args: &[Value], scene: &Value,
               ledger: &mut StreamLedger, line: usize) -> Result<Value, VmError> {
    let lam = as_lambda(lambda_v).ok_or_else(|| verr(line,
        "调用的值不是函数".into(), "用 func(x): ... 定义 lambda".into()))?;
    let depth = lam.get("depth").and_then(|d| d.as_u64()).unwrap_or(0) as usize;
    if depth >= MAX_LAMBDA_DEPTH {
        return Err(verr(line,
            format!("lambda 递归超过 {} 层上限", MAX_LAMBDA_DEPTH),
            "递归是运行时有界契约；改成循环/尾递归，或减小输入规模".into()));
    }
    let params: Vec<String> = lam.get("params")
        .and_then(|p| p.as_array()).map(|a| a.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).collect())
        .unwrap_or_default();
    if args.len() != params.len() {
        return Err(verr(line, format!("lambda 需要 {} 个参数，给了 {}", params.len(), args.len()),
                        "检查 func(x,y): ... 的参数个数".into()));
    }
    let mut local: HashMap<String, Value> = HashMap::new();
    if let Some(cap) = lam.get("captured").and_then(|c| c.as_object()) {
        for (k, v) in cap { local.insert(k.clone(), v.clone()); }
    }
    for (p, a) in params.iter().zip(args.iter()) { local.insert(p.clone(), a.clone()); }
    // 自引用不进 captured（定义时名字还没绑定），调用时才注入，并带深度计数。
    if let Some(name) = lam.get("name").and_then(|n| n.as_str()) {
        let mut self_v = lambda_v.clone();
        self_v["__lambda"]["depth"] = json!(depth + 1);
        local.insert(name.to_string(), self_v.clone());
        local.insert("self".into(), self_v);
    }
    let body: LambdaBody = serde_json::from_value(lam.get("body").cloned().unwrap_or(Value::Null))
        .map_err(|_| verr(line, "lambda body 损坏".into(), "重新编译源码".into()))?;
    match body {
        LambdaBody::Expr(e) => eval_expr(&e, &mut local, scene, ledger, line),
        LambdaBody::Block(stmts) => {
            let (_, ret) = exec_lambda_block(&stmts, &mut local, scene, ledger, line)?;
            Ok(ret.unwrap_or(Value::Null))
        }
    }
}

fn entity_alive(e: &Value) -> bool {
    if let Some(a) = e.get("active") {
        return a.as_bool().unwrap_or(false);
    }
    e["position"].as_array().and_then(|p| p.get(1)).and_then(|v| v.as_f64())
        .map(|y| y >= -50.0).unwrap_or(false)
}

fn value_as_str(v: &Value) -> Option<String> {
    match v {
        Value::String(s) => Some(s.clone()),
        Value::Number(n) => {
            let x = n.as_f64()?;
            Some(if x.fract() == 0.0 { format!("{}", x as i64) } else { format!("{}", x) })
        }
        Value::Bool(b) => Some(b.to_string()),
        _ => None,
    }
}

fn as_vec3(v: &Value, line: usize) -> Result<[f64; 3], VmError> {
    let arr = v.as_array().ok_or_else(|| verr(line, "期望 Vector3".into(),
        "用 Vector3(x,y,z) 或 [x,y,z]".into()))?;
    if arr.len() != 3 { return Err(verr(line, "Vector3 必须 3 个分量".into(), "用 Vector3(x,y,z)".into())); }
    Ok([arr[0].as_f64().unwrap_or(0.0), arr[1].as_f64().unwrap_or(0.0), arr[2].as_f64().unwrap_or(0.0)])
}

fn eval_expr(
    e: &Expr,
    vars: &mut HashMap<String, Value>,
    scene: &Value,
    ledger: &mut StreamLedger,
    line: usize,
) -> Result<Value, VmError> {
    match e {
        Expr::Num(n) => Ok(json!(n)),
        Expr::Str(s) => Ok(json!(s)),
        Expr::Bool(b) => Ok(json!(b)),
        Expr::Ident(s) => {
            if let Some(v) = vars.get(s) { return Ok(v.clone()); }
            // input_* 是保留命名空间：没注入过 = 没按下 = 0（AI 写任意键都不报错）
            if s.starts_with("input_") { return Ok(json!(0.0)); }
            Err(verr(line, format!("运行时变量 '{}' 未定义", s),
                "先用 var x = ... 定义，或用 dt/time/input_w".into()))
        },
        Expr::Vector3(a, b, c) => Ok(json!([
            eval_num(a, vars, scene, ledger, line)?, eval_num(b, vars, scene, ledger, line)?, eval_num(c, vars, scene, ledger, line)?
        ])),
        Expr::Array(items) => {
            let mut out = Vec::new();
            for x in items { out.push(eval_expr(x, vars, scene, ledger, line)?); }
            Ok(Value::Array(out))
        }
        Expr::Dict(pairs) => {
            let mut m = serde_json::Map::new();
            for (k, v) in pairs { m.insert(k.clone(), eval_expr(v, vars, scene, ledger, line)?); }
            Ok(Value::Object(m))
        }
        Expr::Path(p) => read_path(p, vars, scene, line),
        // 运行时实体索引：enemy[i].position.y
        Expr::EntityIndex(base, idx, path) => {
            let n = eval_num(idx, vars, scene, ledger, line)?;
            if n < 0.0 { return Err(verr(line, "实体索引不能为负".into(), "用 >=0 的整数".into())); }
            if let Some(ent) = entity_at(base, n as usize, scene) {
                return read_entity_prop(ent, path, line, &format!("{}[{}].{}", base, n as usize, path));
            }
            // v3.1 回退：parser 把 `arr[i].x` 也编码成 EntityIndex（] 后跟点）。
            // 若没有同名实体、但 base 是用户数组变量且 path 是单分量，就按
            // 「数组元素 + Vector3 分量」解释——布料/SDF 这类数组向量题必需。
            let comp = match path.as_str() {
                "x" | "r" | "0" => Some(0usize),
                "y" | "g" | "1" => Some(1usize),
                "z" | "b" | "2" => Some(2usize),
                _ => None,
            };
            if let (Some(c), Some(Value::Array(arr))) = (comp, vars.get(base)) {
                match arr.get(n as usize) {
                    Some(Value::Array(vec)) if c < vec.len() => return Ok(vec[c].clone()),
                    Some(Value::Array(_)) => return Err(verr(line,
                        format!("分量 {} 超出向量长度", c), "Vector3 只有 0/1/2 三个分量".into())),
                    Some(_) => return Err(verr(line,
                        format!("'{}[{}]' 不是向量，读不到分量 {}", base, n as usize, c),
                        "先确认数组元素是 Vector3(...)".into())),
                    None => {}
                }
            }
            Err(verr(line,
                format!("找不到实体 '{}{}'，且 '{}' 不是可用的数组变量", base, n as usize, base),
                "实体索引用 add_entity(\"enemy\"+str(i))；数组分量用 arr[i][0/1/2]".into()))
        }
        Expr::Index(a, i) => {
            let base = eval_expr(a, vars, scene, ledger, line)?;
            let key = eval_expr(i, vars, scene, ledger, line)?;
            match base {
                Value::Array(arr) => {
                    let idx = match &key {
                        Value::Number(n) => n.as_f64().unwrap_or(0.0) as isize,
                        _ => return Err(verr(line, "数组下标必须是数字".into(), "用 arr[i]".into())),
                    };
                    arr.get(idx.max(0) as usize).cloned().ok_or_else(|| verr(line,
                        format!("数组下标越界: {}", idx), "检查数组长度".into()))
                }
                Value::Object(m) => {
                    let k = value_key(&key);
                    m.get(&k).cloned().ok_or_else(|| verr(line,
                        format!("字典 key '{}' 不存在", k),
                        "用 has(d, k) 先判断；或 d[k] = v 写入".into()))
                }
                _ => Err(verr(line, "下标访问类型不对".into(), "数组用数字下标，字典用字符串 key".into())),
            }
        }
        // v0.7 方法调用："a,b".split(",") / [1,2].sum() —— base 求值后调 method_value
        Expr::Method(base, method, args) => {
            let obj = eval_expr(base, vars, scene, ledger, line)?;
            let vals: Vec<Value> = args.iter()
                .map(|a| eval_expr(a, vars, scene, ledger, line)).collect::<Result<_,_>>()?;
            method_value(&obj, method, &vals, line)?
                .ok_or_else(|| verr(line, format!("'{}' 没有方法 '{}'", type_name(&obj), method),
                    "字符串: length/substr/find/contains/upper/lower/split；数组: sum/min/max/get；字典: get/has/keys".into()))
        }
        // v0.7 三元：只求值选中的分支（惰性），cond 假时不会碰 else 里不存在的变量
        Expr::Ternary(then_e, cond_e, else_e) => {
            if eval_bool(cond_e, vars, scene, ledger, line)? {
                eval_expr(then_e, vars, scene, ledger, line)
            } else {
                eval_expr(else_e, vars, scene, ledger, line)
            }
        }
        Expr::Call(f, args) => {
            // 先求值所有参数为 Value——stream_load 第一个参数是字符串 id
            let vals: Vec<Value> = args.iter()
                .map(|a| eval_expr(a, vars, scene, ledger, line))
                .collect::<Result<_, _>>()?;
            eval_call(f, &vals, vars, scene, ledger, line)
        }
        Expr::Bin(a, op, b) => {
            match op.as_str() {
                // v0.7 in 操作符：key in dict / x in arr / "sub" in string
                "in" => {
                    let needle = eval_expr(a, vars, scene, ledger, line)?;
                    let hay = eval_expr(b, vars, scene, ledger, line)?;
                    let found = match hay {
                        Value::Object(m) => m.contains_key(&value_key(&needle)),
                        Value::Array(arr) => arr.iter().any(|v| value_equal(v, &needle)),
                        Value::String(s) => value_as_str(&needle).map(|k| s.contains(&k)).unwrap_or(false),
                        _ => false,
                    };
                    return Ok(json!(found));
                }
                // v0.7 短路求值：has(d,k) and d[k] > 0 这种守卫写法不该在 key 不存在时崩
                "and" => {
                    let left = eval_bool(a, vars, scene, ledger, line)?;
                    Ok(json!(if left { eval_bool(b, vars, scene, ledger, line)? } else { false }))
                }
                "or" => {
                    let left = eval_bool(a, vars, scene, ledger, line)?;
                    Ok(json!(if left { true } else { eval_bool(b, vars, scene, ledger, line)? }))
                }
                "!" => Ok(json!(!eval_bool(b, vars, scene, ledger, line)?)),
                ">" | "<" | ">=" | "<=" | "==" | "!=" => {
                    let (x, y) = (eval_num(a, vars, scene, ledger, line), eval_num(b, vars, scene, ledger, line));
                    if let (Ok(x), Ok(y)) = (x, y) {
                        let r = match op.as_str() {
                            ">" => x > y, "<" => x < y, ">=" => x >= y, "<=" => x <= y,
                            "==" => (x - y).abs() < 1e-9, "!=" => (x - y).abs() >= 1e-9,
                            _ => unreachable!(),
                        };
                        Ok(json!(r))
                    } else {
                        // 字符串/布尔比较
                        let sx = format!("{:?}", eval_expr(a, vars, scene, ledger, line)?);
                        let sy = format!("{:?}", eval_expr(b, vars, scene, ledger, line)?);
                        Ok(json!(match op.as_str() {
                            "==" => sx == sy, "!=" => sx != sy,
                            _ => return Err(verr(line, "比较类型不对".into(), "用数字比较".into())),
                        }))
                    }
                }
                "+" | "-" | "*" | "/" => {
                    let va = eval_expr(a, vars, scene, ledger, line)?;
                    let vb = eval_expr(b, vars, scene, ledger, line)?;
                    // 字符串拼接："tile_" + str(i) —— 动态 tile id 的核心
                    if op == "+" && (va.is_string() || vb.is_string()) {
                        let sa = value_as_str(&va).ok_or_else(|| verr(line, "字符串拼接类型不对".into(), "字符串 + 字符串/数字".into()))?;
                        let sb = value_as_str(&vb).ok_or_else(|| verr(line, "字符串拼接类型不对".into(), "字符串 + 字符串/数字".into()))?;
                        return Ok(Value::String(format!("{}{}", sa, sb)));
                    }
                    // 向量 ± 向量 / 向量 * 标量 / 向量 / 标量（逐元素）
                    if va.is_array() || vb.is_array() {
                        let xa = if va.is_array() { as_vec3(&va, line)? } else {
                            let s = va.as_f64().ok_or_else(|| verr(line, "向量运算类型不对".into(), "向量 + 向量 或 向量 * 数字 / 向量 / 数字".into()))?;
                            [s, s, s]
                        };
                        let xb = if vb.is_array() { as_vec3(&vb, line)? } else {
                            let s = vb.as_f64().ok_or_else(|| verr(line, "向量运算类型不对".into(), "向量 + 向量 或 向量 * 数字 / 向量 / 数字".into()))?;
                            [s, s, s]
                        };
                        let out = match op.as_str() {
                            "+" => [xa[0]+xb[0], xa[1]+xb[1], xa[2]+xb[2]],
                            "-" => [xa[0]-xb[0], xa[1]-xb[1], xa[2]-xb[2]],
                            "*" => [xa[0]*xb[0], xa[1]*xb[1], xa[2]*xb[2]],
                            "/" => {
                                // 逐元素除；除零带行号明确拒绝，不产生 inf/NaN 污染后续帧
                                if xb.iter().any(|v| v.abs() < 1e-12) {
                                    return Err(verr(line, "向量除法除数为零".into(),
                                        "检查分母，或给一个很小的正数（如 1e-6）".into()));
                                }
                                [xa[0]/xb[0], xa[1]/xb[1], xa[2]/xb[2]]
                            }
                            _ => unreachable!(),
                        };
                        return Ok(json!(out));
                    }
                    let (x, y) = (eval_num(a, vars, scene, ledger, line)?, eval_num(b, vars, scene, ledger, line)?);
                    Ok(json!(match op.as_str() {
                        "+" => x + y, "-" => x - y, "*" => x * y,
                        "/" => { if y.abs() < 1e-12 { return Err(verr(line, "除数为零".into(), "检查分母".into())); } x / y },
                        _ => unreachable!(),
                    }))
                }
                // v0.9 幂运算：浮点 pow，右结合由 parser 保证
                "**" => {
                    let x = eval_num(a, vars, scene, ledger, line)?;
                    let y = eval_num(b, vars, scene, ledger, line)?;
                    Ok(json!(x.powf(y)))
                }
                // v0.9 位运算：操作数截断为 i64（GDScript 语义）
                "&" | "|" | "^" | "<<" | ">>" => {
                    let x = eval_num(a, vars, scene, ledger, line)? as i64;
                    let y = eval_num(b, vars, scene, ledger, line)? as i64;
                    Ok(json!(match op.as_str() {
                        "&" => (x & y) as f64,
                        "|" => (x | y) as f64,
                        "^" => (x ^ y) as f64,
                        "<<" => ((x as u64).wrapping_shl(y as u32)) as i64 as f64,
                        ">>" => (x.wrapping_shr(y as u32)) as f64,
                        _ => unreachable!(),
                    }))
                }
                _ => {
                    let (x, y) = (eval_num(a, vars, scene, ledger, line)?, eval_num(b, vars, scene, ledger, line)?);
                    Ok(json!(match op.as_str() {
                        "%" => x % y,
                        _ => return Err(verr(line, format!("未知运算符 '{}'", op), "用 + - * / % ** & | ^ << >>".into())),
                    }))
                }
            }
        }
        // v10.2 lambda → 一等闭包值（捕获定义时的自由变量）
        // v10.4 命名 lambda 带自引用深度计数；顶层定义 depth=0。
        Expr::Lambda(name, params, body) => make_lambda(name.as_deref(), params, body, vars, 0),
    }
}

/// 函数调用分发：数学 / 向量 / 字符串 / 容器 / 流送账本
fn eval_call(
    f: &str,
    vals: &[Value],
    vars: &mut HashMap<String, Value>,
    scene: &Value,
    ledger: &mut StreamLedger,
    line: usize,
) -> Result<Value, VmError> {
    // v10.2 直接调用变量里的函数值：var f = func(x): x*2  →  f(3)
    // 优先级最高：lambda 变量遮蔽同名内置函数（符合 GDScript 直觉）
    if let Some(fun) = vars.get(f) {
        if as_lambda(fun).is_some() {
            return call_lambda(fun, vals, scene, ledger, line);
        }
    }
    // v0.7 方法调用：s.length() / d.get(k,0) / arr.sum() 等查询类方法
    if let Some(dot) = f.rfind('.') {
        let (base, method) = (&f[..dot], &f[dot+1..]);
        // v10.2 容器方法形式：arr.map(f) / arr.filter(f) / arr.reduce(f, init)
        // 把 base 数组塞到参数前面，复用下面的高阶函数分支。
        if matches!(method, "map" | "filter" | "reduce") {
            if let Some(arr) = vars.get(base) {
                let mut hi_args = vec![arr.clone()];
                hi_args.extend(vals.iter().cloned());
                return eval_call(method, &hi_args, vars, scene, ledger, line);
            }
        }
        if let Some(container) = vars.get(base) {
            let r = method_value(container, method, vals, line)?;
            if let Some(v) = r { return Ok(v); }
        }
    }
    // v10.2 一等函数值：apply / map / filter / reduce 高阶函数（纯计算无副作用）。
    // lambda  body 只能求值表达式，效果系统在编译期禁止 alloc，运行时不可能增资源。
    match f {
        "apply" => {
            if vals.is_empty() { return Err(verr(line, "apply 需要函数值".into(), "apply(func(x): x*2, 5)".into())); }
            let fun = vals[0].clone();
            return call_lambda(&fun, &vals[1..], scene, ledger, line);
        }
        "map" | "filter" | "reduce" => {
            if vals.len() < 2 {
                return Err(verr(line, format!("{} 需要数组和函数值", f), format!("{}(arr, func(x): ...) ", f).into()));
            }
            let arr = vals[0].as_array().ok_or_else(|| verr(line,
                format!("{} 第一个参数必须是数组", f), "先构造数组变量".into()))?;
            let fun = vals[1].clone();
            match f {
                "map" => {
                    let mut out = Vec::new();
                    for x in arr { out.push(call_lambda(&fun, std::slice::from_ref(x), scene, ledger, line)?); }
                    return Ok(Value::Array(out));
                }
                "filter" => {
                    let mut out = Vec::new();
                    for x in arr {
                        let keep = call_lambda(&fun, std::slice::from_ref(x), scene, ledger, line)?;
                        // 真值判定：布尔 true / 数字非 0
                        let truthy = keep.as_bool().unwrap_or_else(|| keep.as_f64().map(|n| n != 0.0).unwrap_or(false));
                        if truthy { out.push(x.clone()); }
                    }
                    return Ok(Value::Array(out));
                }
                "reduce" => {  // reduce(arr, func(acc,x): ..., init)
                    if vals.len() != 3 { return Err(verr(line, "reduce 需要 3 个参数".into(), "reduce(arr, func(acc,x): ..., init)".into())); }
                    let mut acc = vals[2].clone();
                    for x in arr {
                        acc = call_lambda(&fun, &[acc, x.clone()], scene, ledger, line)?;
                    }
                    return Ok(acc);
                }
                _ => unreachable!(),
            }
        }
        // v10.5 解构内建：parser 降糖后用它们从数组/字典取值。
        // 纯查询零副作用；错误带可执行提示，不让 AI 猜"为什么 b 是 null"。
        "__ds_get" => {
            if vals.len() != 3 { return Err(verr(line, "__ds_get 需要 3 个参数".into(), "重新编译源码".into())); }
            let container = &vals[0];
            let idx = vals[1].as_f64().unwrap_or(0.0) as usize;
            let name = vals[2].as_str().unwrap_or("?");
            if let Some(arr) = container.as_array() {
                return arr.get(idx).cloned().ok_or_else(|| verr(line,
                    format!("解构变量 '{}' 越界：数组只有 {} 项，取第 {}", name, arr.len(), idx + 1),
                    "检查右侧数组长度，或给变量少写几个名字".into()));
            }
            if let Some(obj) = container.as_object() {
                return obj.get(name).cloned().ok_or_else(|| verr(line,
                    format!("解构变量 '{}' 在字典里找不到对应键", name),
                    format!("字典要写 {{\"{}\": ...}}，或改用数组按下标解构", name)));
            }
            return Err(verr(line, "解构右侧只能是数组或字典".into(),
                "写 var a, b = [1,2] 或 var a, b = {\"a\":1,\"b\":2}".into()))
        }
        "__ds_pair" => {
            if vals.len() != 4 { return Err(verr(line, "__ds_pair 需要 4 个参数".into(), "重新编译源码".into())); }
            let item = &vals[0];
            let source = &vals[1];
            let idx = vals[2].as_f64().unwrap_or(0.0) as usize;
            let name = vals[3].as_str().unwrap_or("?");
            // 数组对：[[k,v], ...] —— 每项本身就是数组。
            if let Some(pair) = item.as_array() {
                return pair.get(idx).cloned().ok_or_else(|| verr(line,
                    format!("for 解构 '{}' 越界：数组对只有 {} 项", name, pair.len()),
                    "for k, v in [[k1,v1], [k2,v2]] 每组要写两个值".into()));
            }
            // 字典：VM 遍历给的是 key 字符串，第 0 个变量拿 key，第 1 个拿 value。
            if let (Some(key), Some(obj)) = (item.as_str(), source.as_object()) {
                if idx == 0 { return Ok(Value::String(key.to_string())); }
                return obj.get(key).cloned().ok_or_else(|| verr(line,
                    format!("for 解构 '{}' 找不到字典键 '{}'", name, key),
                    "字典遍历写法：for k, v in dict".into()));
            }
            return Err(verr(line, "for 解构只支持数组对或字典".into(),
                "写 for k, v in [[1,10],[2,20]] 或 for k, v in dict".into()))
        }
        _ => {}
    }
    // 惰性取数字参数：向量函数/字符串函数的参数不是数字，不能提前强转。
    let num = |i: usize| -> Result<f64, VmError> {
        vals.get(i).and_then(|v| v.as_f64()).ok_or_else(||
            verr(line, format!("函数 '{}' 第 {} 个参数需要数字", f, i + 1), "检查参数类型".into()))
    };
    // v0.9 一元按位取反 ~x（parser 编码成 __bitnot(x)）
    if f == "__bitnot" {
        let x = num(0)? as i64;
        return Ok(json!((!x) as f64));
    }
    // v0.9 事件/定时器查询函数（读 vars 里的隐藏状态 + time）
    match f {
        "emit_count" => {
            let ev = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                verr(line, "emit_count 需要事件名".into(), "emit_count(\"name\")".into()))?;
            return Ok(json!(vars.get(&format!("__event_count_{}", ev)).and_then(|v| v.as_f64()).unwrap_or(0.0)));
        }
        "pending" => {
            // 本帧是否 emit 过该事件（对比 event_frame 与当前 frame）
            let ev = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                verr(line, "pending 需要事件名".into(), "pending(\"name\")".into()))?;
            let ef = vars.get(&format!("__event_frame_{}", ev)).and_then(|v| v.as_f64()).unwrap_or(-1.0);
            let frame = vars.get("frame").and_then(|v| v.as_f64()).unwrap_or(-1.0);
            return Ok(json!((ef - frame).abs() < 0.5));
        }
        "timer_done" => {
            let tn = vals.first().and_then(|v| v.as_str()).ok_or_else(||
                verr(line, "timer_done 需要名字".into(), "timer_done(\"name\")".into()))?;
            let due = vars.get(&format!("__timer_{}", tn)).and_then(|v| v.as_f64());
            let now = vars.get("time").and_then(|v| v.as_f64()).unwrap_or(0.0);
            return Ok(json!(due.map(|d| now >= d).unwrap_or(false)));
        }
        "after" => {
            // after(sec)：从脚本启动起经过 sec 秒后为真
            let sec = num(0)?;
            let now = vars.get("time").and_then(|v| v.as_f64()).unwrap_or(0.0);
            return Ok(json!(now >= sec));
        }
        "every" => {
            // every(sec)：每 sec 秒触发一帧（无状态：比较 time/sec 与 (time-dt)/sec 的整数部分）
            let sec = num(0)?;
            if sec <= 0.0 { return Err(verr(line, "every 的间隔必须 > 0".into(), "every(1.0)".into())); }
            let now = vars.get("time").and_then(|v| v.as_f64()).unwrap_or(0.0);
            let dt = vars.get("dt").and_then(|v| v.as_f64()).unwrap_or(0.0);
            let fire = (now / sec).floor() > ((now - dt) / sec).floor();
            return Ok(json!(fire));
        }
        // v8.0 状态机查询：state() 当前状态名；state_is(n) 是否；state_time() 进入当前状态多久
        "state" => { return Ok(json!(vars.get("__state").and_then(|v| v.as_str()).unwrap_or("start"))); }
        "state_is" => {
            if vals.len() != 1 {
                return Err(verr(line, "state_is 需要状态名".into(), "state_is(\"menu\")".into()));
            }
            let cur = vars.get("__state").and_then(|v| v.as_str()).unwrap_or("start");
            return Ok(json!((cur == vals[0].as_str().unwrap_or("")) as u8));
        }
        "state_time" => {
            let t = vars.get("__state_time").and_then(|v| v.as_f64()).unwrap_or(0.0);
            return Ok(json!((vars.get("time").and_then(|v| v.as_f64()).unwrap_or(0.0) - t).max(0.0)));
        }
        // v9.0 单个实体存活查询：is_active(id) → 1/0。编译期新实体有 active 字段；
        // 旧场景 JSON 没有 active 时回退 y>=-50，保证历史游戏零回归。
        "is_active" => {
            if vals.len() != 1 {
                return Err(verr(line, "is_active 需要实体 id".into(), "is_active(\"enemy0\")".into()));
            }
            let id = vals[0].as_str().unwrap_or("");
            let alive = scene["entities"].as_array().and_then(|es| {
                es.iter().find(|e| e["id"].as_str() == Some(id))
            }).map(|e| entity_alive(e)).unwrap_or(false);
            return Ok(json!(if alive { 1 } else { 0 }));
        }
        // v7.9 实体池活跃数：pool_active(prefix) → 存活实体数（active 优先，y 兜底）
        "pool_active" => {
            if vals.len() != 1 {
                return Err(verr(line, "pool_active 需要 id 前缀".into(), "pool_active(\"enemy\")".into()));
            }
            let prefix = vals[0].as_str().unwrap_or("");
            let n = scene["entities"].as_array().map(|es| es.iter().filter(|e| {
                let idok = e["id"].as_str().map(|id| id.starts_with(prefix)).unwrap_or(false);
                idok && entity_alive(e)
            }).count()).unwrap_or(0);
            return Ok(json!(n));
        }
        // v7.8 批量统计：count_alive(prefix, yLine) → 场上实体数（y >= yLine 算存活）
        "count_alive" => {
            if vals.len() != 2 {
                return Err(verr(line, "count_alive 需要 prefix,yLine".into(),
                                "count_alive(\"enemy\", -50)".into()));
            }
            let prefix = vals[0].as_str().unwrap_or("");
            let yline = num(1)?;
            let n = scene["entities"].as_array()
                .map(|es| es.iter().filter(|e| {
                    let idok = e["id"].as_str().map(|id| id.starts_with(prefix)).unwrap_or(false);
                    let y = e["position"].as_array().and_then(|p| p.get(1)).and_then(|v| v.as_f64()).unwrap_or(0.0);
                    idok && y >= yline
                }).count()).unwrap_or(0);
            return Ok(json!(n));
        }
        // v7.8 确定性随机：LCG，状态存在 vars["__rng_state"]，同种子同序列（AI 自检可复现）
        "rand" | "rand_range" | "rand_int" => {
            let state = vars.entry("__rng_state".to_string())
                .or_insert_with(|| json!(12345u64));
            let cur = state.as_u64().unwrap_or(12345);
            // LCG: x = x*6364136223846793005 + 1442695040888963407 (PCG 常数)
            let next = cur.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            *state = json!(next);
            let u = (next >> 33) as f64 / (1u64 << 31) as f64;  // [0,1)
            if f == "rand" { return Ok(json!(u)); }
            if f == "rand_range" {
                if vals.len() != 2 {
                    return Err(verr(line, "rand_range 需要 lo,hi".into(), "rand_range(0,10)".into()));
                }
                return Ok(json!(num(0)? + u * (num(1)? - num(0)?)));
            }
            if vals.len() != 2 {
                return Err(verr(line, "rand_int 需要 lo,hi".into(), "rand_int(0,9)".into()));
            }
            let lo = num(0)? as i64; let hi = num(1)? as i64;
            return Ok(json!(lo + ((u * (hi - lo + 1) as f64) as i64)));
        }
        // v7.6 网络查询：运行时把远端 peer 位置注入 vars（__net_peer_<id>_x 等）
        "net_peer" => {
            if vals.len() != 1 {
                return Err(verr(line, "net_peer 需要 peer id".into(), "net_peer(\"bob\")".into()));
            }
            let id = vals[0].as_str().ok_or_else(||
                verr(line, "net_peer 的 id 要是字符串".into(), "net_peer(\"bob\")".into()))?;
            let get = |axis: &str| vars.get(&format!("__net_peer_{}_{}", id, axis))
                .and_then(|v| v.as_f64()).unwrap_or(0.0);
            return Ok(json!([get("x"), get("y"), get("z")]));
        }
        "net_alive" => {
            if vals.len() != 1 {
                return Err(verr(line, "net_alive 需要 peer id".into(), "net_alive(\"bob\")".into()));
            }
            let id = vals[0].as_str().unwrap_or("");
            return Ok(json!(vars.contains_key(&format!("__net_peer_{}_x", id))));
        }
        // v7.5 重力辅助（纯函数）：AI 维护 persist vy，用这两个函数做积分+落地
        "fall_y" => {
            if vals.len() != 4 {
                return Err(verr(line, "fall_y 需要 4 个参数".into(),
                                "fall_y(y, vy, dt, floor)".into()));
            }
            let y = num(0)?; let vy = num(1)?; let dt = num(2)?; let floor = num(3)?;
            let next = y + vy * dt;
            return Ok(json!(if next < floor { floor } else { next }));
        }
        "landed" => {
            if vals.len() != 2 {
                return Err(verr(line, "landed 需要 2 个参数".into(), "landed(y, floor)".into()));
            }
            return Ok(json!(num(0)? <= num(1)? + 1e-4));
        }
        // v7.5 物理查询（只读 scene，纯函数）：碰撞/距离，AI 写玩法不用手搓包围盒
        "overlap" | "dist" => {
            if vals.len() != 2 {
                return Err(verr(line, format!("{} 需要 2 个实体 id", f),
                                format!("{}(\"player\", \"item1\")", f)));
            }
            let id_a = vals[0].as_str().ok_or_else(||
                verr(line, format!("{} 第一个参数要是实体 id 字符串", f),
                     format!("{}(\"player\", \"item1\")", f)))?;
            let id_b = vals[1].as_str().ok_or_else(||
                verr(line, format!("{} 第二个参数要是实体 id 字符串", f),
                     format!("{}(\"player\", \"item1\")", f)))?;
            let ents = scene["entities"].as_array();
            let a = ents.and_then(|es| es.iter().find(|e| e["id"].as_str() == Some(id_a)));
            let b = ents.and_then(|es| es.iter().find(|e| e["id"].as_str() == Some(id_b)));
            if a.is_none() || b.is_none() {
                return Err(verr(line,
                    format!("找不到实体 {} 或 {}", id_a, id_b),
                    "用 scene_state 看实体 id；先 add_entity 再 overlap".into()));
            }
            let (a, b) = (a.unwrap(), b.unwrap());
            let ap = a["position"].as_array().and_then(|v| {
                Some([v.first()?.as_f64()?, v.get(1)?.as_f64()?, v.get(2)?.as_f64()?])
            }).unwrap_or([0.0; 3]);
            let bp = b["position"].as_array().and_then(|v| {
                Some([v.first()?.as_f64()?, v.get(1)?.as_f64()?, v.get(2)?.as_f64()?])
            }).unwrap_or([0.0; 3]);
            let dx = ap[0] - bp[0]; let dy = ap[1] - bp[1]; let dz = ap[2] - bp[2];
            if f == "dist" {
                return Ok(json!((dx*dx + dy*dy + dz*dz).sqrt()));
            }
            // AABB 半尺寸：cube/sphere 用 scale×0.5，与渲染包围盒同源
            let half = |e: &Value| -> [f64; 3] {
                let sc = e["scale"].as_array();
                let base = |i: usize| sc.and_then(|v| v.get(i)).and_then(|v| v.as_f64()).unwrap_or(1.0);
                let kind = e["shape"].as_str().unwrap_or("cube");
                if kind == "plane" {
                    let sz = e["size"].as_f64().unwrap_or(10.0);
                    [sz, 0.1, sz]
                } else if kind == "sphere" {
                    let r = e["radius"].as_f64().unwrap_or(base(0) * 0.5);
                    [r, r, r]
                } else {
                    [base(0) * 0.5, base(1) * 0.5, base(2) * 0.5]
                }
            };
            let ha = half(a); let hb = half(b);
            let hit = dx.abs() <= ha[0] + hb[0]
                   && dy.abs() <= ha[1] + hb[1]
                   && dz.abs() <= ha[2] + hb[2];
            return Ok(json!(if hit { 1.0 } else { 0.0 }));
        }
        _ => {}
    }
    let scalar = match f {
        "sin" | "cos" | "tan" | "sqrt" | "abs" | "floor" | "ceil" | "round"
        | "rad" | "deg" | "asin" | "acos" | "log2" | "log10" | "ln" | "exp" | "sign" | "f32" => {
            if vals.len() != 1 { return Err(verr(line, format!("{} 需要 1 个参数", f), "如 sqrt(16)".into())); }
            let x = num(0)?;
            Some(match f {
                "sin" => x.sin(), "cos" => x.cos(), "tan" => x.tan(),
                "sqrt" => x.sqrt(), "abs" => x.abs(), "floor" => x.floor(),
                "ceil" => x.ceil(), "round" => x.round(),
                "rad" => x.to_radians(), "deg" => x.to_degrees(),
                "asin" => x.asin(), "acos" => x.acos(),
                "log2" => x.log2(), "log10" => x.log10(), "ln" => x.ln(),
                "exp" => x.exp(), "sign" => x.signum(),
                "f32" => (x as f32) as f64,   // float32 量化：验证原点重定位的必要性
                _ => unreachable!(),
            })
        }
        "min" | "max" | "hypot" | "atan2" | "pow" | "fmod" | "step" | "pingpong" => {
            if vals.len() != 2 { return Err(verr(line, format!("{} 需要 2 个参数", f), "如 atan2(y, x)".into())); }
            let (x, y) = (num(0)?, num(1)?);
            Some(match f {
                "min" => x.min(y), "max" => x.max(y), "hypot" => x.hypot(y),
                "atan2" => x.atan2(y), "pow" => x.powf(y),
                // extended 层：GDScript/着色器常见但 GDScript 无内建的纯计算函数。
                "fmod" => x % y,
                "step" => if x >= y { 1.0 } else { 0.0 },  // step(edge=x, value=y)
                "pingpong" => {
                    // pingpong(t, len)：0→len→0 往返；len>0 保护避免除零
                    let len = y.abs();
                    if len == 0.0 { 0.0 } else {
                        let period = 2.0 * len;
                        let m = x.rem_euclid(period);
                        if m <= len { m } else { period - m }
                    }
                }
                _ => unreachable!(),
            })
        }
        // extended 层：fract / smoothstep（纯计算，无状态）
        "fract" => {
            if vals.len() != 1 { return Err(verr(line, "fract 需要 1 个参数".into(), "fract(x)".into())); }
            let x = num(0)?;
            Some(x - x.floor())
        }
        "smoothstep" => {
            if vals.len() != 3 { return Err(verr(line, "smoothstep 需要 3 个参数".into(), "smoothstep(a, b, x)".into())); }
            let (a, b, x) = (num(0)?, num(1)?, num(2)?);
            let t = if b == a { 0.0 } else { ((x - a) / (b - a)).clamp(0.0, 1.0) };
            Some(t * t * (3.0 - 2.0 * t))
        }
        "clamp" => {
            if vals.len() != 3 { return Err(verr(line, "clamp 需要 3 个参数".into(), "clamp(x, lo, hi)".into())); }
            Some(num(0)?.clamp(num(1)?, num(2)?))
        }
        "lerp" => {
            if vals.len() != 3 { return Err(verr(line, "lerp 需要 3 个参数".into(), "lerp(a, b, t)".into())); }
            let (a, b, t) = (num(0)?, num(1)?, num(2)?);
            Some(a + (b - a) * t)
        }
        "pi" => Some(std::f64::consts::PI),
        _ => None,
    };
    if let Some(v) = scalar { return Ok(json!(v)); }

    // 字符串 / 容器 / 向量 / 账本函数——参数可能是字符串或数组，不能在上面就拒绝
    match f {
        "str" => {
            if vals.len() != 1 { return Err(verr(line, "str 需要 1 个参数".into(), "str(x)".into())); }
            return Ok(Value::String(value_as_str(&vals[0])
                .ok_or_else(|| verr(line, "str 参数类型不支持".into(), "str(数字/字符串/布尔)".into()))?));
        }
        "len" => {
            if vals.len() != 1 { return Err(verr(line, "len 需要 1 个参数".into(), "len(arr) / len(dict)".into())); }
            let n = match &vals[0] {
                Value::Array(a) => a.len(), Value::Object(m) => m.len(),
                Value::String(s) => s.chars().count(),
                _ => return Err(verr(line, "len 不支持这个类型".into(), "len(arr) / len(dict) / len(\"str\")".into())),
            };
            return Ok(json!(n));
        }
        "has" => {
            if vals.len() != 2 { return Err(verr(line, "has 需要 2 个参数".into(), "has(dict, key)".into())); }
            let k = value_key(&vals[1]);
            let ok = match &vals[0] {
                Value::Object(m) => m.contains_key(&k),
                Value::Array(a) => vals[1].as_f64().map(|i| i >= 0.0 && (i as usize) < a.len()).unwrap_or(false),
                _ => false,
            };
            return Ok(json!(ok));
        }
        "keys" => {
            if vals.len() != 1 { return Err(verr(line, "keys 需要 1 个参数".into(), "keys(dict)".into())); }
            let ks: Vec<Value> = match &vals[0] {
                Value::Object(m) => m.keys().map(|k| Value::String(k.clone())).collect(),
                _ => return Err(verr(line, "keys 只支持字典".into(), "keys(dict)".into())),
            };
            return Ok(Value::Array(ks));
        }
        "length" | "normalize" | "distance" | "dot" | "cross" => {
            let vec_arg = |i: usize| -> Result<[f64;3], VmError> {
                vals.get(i).ok_or_else(|| verr(line, format!("{} 缺参数", f), "检查参数个数".into()))
                    .and_then(|v| as_vec3(v, line))
            };
            return match f {
                "length" => Ok(json!(vec_arg(0)?.iter().map(|x| x*x).sum::<f64>().sqrt())),
                "normalize" => {
                    let v = vec_arg(0)?;
                    let l = v.iter().map(|x| x*x).sum::<f64>().sqrt();
                    if l < 1e-12 { return Err(verr(line, "normalize 零向量".into(), "检查向量长度".into())); }
                    Ok(json!([v[0]/l, v[1]/l, v[2]/l]))
                }
                "distance" => {
                    let (a, b) = (vec_arg(0)?, vec_arg(1)?);
                    Ok(json!(((a[0]-b[0]).powi(2)+(a[1]-b[1]).powi(2)+(a[2]-b[2]).powi(2)).sqrt()))
                }
                "dot" => {
                    let (a, b) = (vec_arg(0)?, vec_arg(1)?);
                    Ok(json!(a[0]*b[0]+a[1]*b[1]+a[2]*b[2]))
                }
                "cross" => {
                    let (a, b) = (vec_arg(0)?, vec_arg(1)?);
                    Ok(json!([a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]))
                }
                _ => unreachable!(),
            };
        }
        // 虚拟流送账本：加载 / 查询 / 预算
        "stream_load" => {
            // stream_load(id, lod, bytes) → 1 成功 / 0 拒绝（预算不足或已常驻）
            let id = value_as_str(vals.get(0).unwrap_or(&Value::Null))
                .ok_or_else(|| verr(line, "stream_load 的 id 要是字符串".into(), "stream_load(\"tile_3\", lod, bytes)".into()))?;
            let lod = vals.get(1).and_then(|v| v.as_f64()).unwrap_or(0.0);
            let bytes = vals.get(2).and_then(|v| v.as_f64()).unwrap_or(0.0);
            if ledger.tiles.contains_key(&id) { return Ok(json!(0)); }
            if ledger.used + bytes > ledger.capacity && ledger.capacity > 0.0 {
                ledger.rejects += 1.0;
                return Ok(json!(0));
            }
            ledger.tiles.insert(id, (lod, bytes));
            ledger.used += bytes;
            ledger.loads += 1.0;
            return Ok(json!(1));
        }
        "stream_unload" => {
            let id = value_as_str(vals.get(0).unwrap_or(&Value::Null)).unwrap_or_default();
            if let Some((_, bytes)) = ledger.tiles.remove(&id) {
                ledger.used -= bytes;
                ledger.unloads += 1.0;
                return Ok(json!(1));
            }
            return Ok(json!(0));
        }
        "stream_has" => {
            let id = value_as_str(vals.get(0).unwrap_or(&Value::Null)).unwrap_or_default();
            return Ok(json!(ledger.tiles.contains_key(&id)));
        }
        "stream_lod" => {
            let id = value_as_str(vals.get(0).unwrap_or(&Value::Null)).unwrap_or_default();
            return Ok(json!(ledger.tiles.get(&id).map(|(l, _)| *l).unwrap_or(-1.0)));
        }
        "stream_resident" => return Ok(json!(ledger.tiles.len())),
        "stream_used" => return Ok(json!(ledger.used)),
        "stream_rejects" => return Ok(json!(ledger.rejects)),
        "stream_loads" => return Ok(json!(ledger.loads)),
        "stream_unloads" => return Ok(json!(ledger.unloads)),
        _ => {}
    }

    if f.contains('.') {
        return Err(verr(line, format!("'{}' 没有方法 '{}'", f.split('.').next().unwrap_or("?"),
            f.rsplit('.').next().unwrap_or("?")),
            "字符串: length/substr/find/contains/upper/lower/split；数组: sum/min/max/get；字典: get/has/keys".into()));
    }
    Err(verr(line, format!("运行时不支持函数 '{}'", f),
        "数学: sin/cos/atan2/log2/clamp/lerp/f32；向量: length/distance/normalize/dot/cross；账本: stream_*".into()))
}

fn entity_at<'a>(base: &str, idx: usize, scene: &'a Value) -> Option<&'a Value> {
    let id = format!("{}{}", base, idx);
    let id = id.as_str();
    scene["entities"].as_array()?.iter().find(|e| e["id"].as_str() == Some(id))
}

/// 从实体里读属性链（path 形如 "position.y" / "color.r"）
fn read_entity_prop(ent: &Value, path: &str, line: usize, full: &str) -> Result<Value, VmError> {
    let parts: Vec<&str> = path.split('.').filter(|p| !p.is_empty()).collect();
    if parts.is_empty() { return Ok(ent.clone()); }
    let cur = &ent[*parts.get(0).unwrap_or(&"position")];
    if parts.len() > 1 {
        let idx = match parts[1] {
            "x" | "r" | "0" => 0, "y" | "g" | "1" => 1,
            "z" | "b" | "2" => 2, _ => 0,
        };
        if let Some(arr) = cur.as_array() {
            if let Some(v) = arr.get(idx) { return Ok(v.clone()); }
        }
    } else {
        return Ok(cur.clone());
    }
    Err(verr(line, format!("读不到实体属性 '{}'", full), "检查属性名和分量".into()))
}

/// 读取点分路径：先查变量表，再查 scene 全局对象，最后查实体属性
fn read_path(path: &str, vars: &HashMap<String, Value>, scene: &Value, line: usize) -> Result<Value, VmError> {
    let parts: Vec<&str> = path.split('.').collect();
    let head = parts[0];
    // 全局对象 camera/sky/fog/light/post
    if matches!(head, "camera" | "sky" | "fog" | "light" | "post") {
        let mut cur = &scene[head];
        for p in &parts[1..] { cur = &cur[*p]; }
        if cur.is_null() {
            return Err(verr(line, format!("字段 '{}' 不存在", path), "检查属性名".into()));
        }
        return Ok(cur.clone());
    }
    // 实体属性
    if let Some(ents) = scene["entities"].as_array() {
        if let Some(ent) = ents.iter().find(|e| e["id"].as_str() == Some(head)) {
            let cur = &ent[*parts.get(1).unwrap_or(&"position")];
            if parts.len() > 2 {
                let idx = match parts[2] {
                    "x" | "r" | "0" => 0, "y" | "g" | "1" => 1,
                    "z" | "b" | "2" => 2, _ => 0,
                };
                if let Some(arr) = cur.as_array() { if let Some(v) = arr.get(idx) { return Ok(v.clone()); } }
            } else {
                return Ok(cur.clone());
            }
        }
    }
    // 变量表里带点的键（少见）
    if let Some(v) = vars.get(path) { return Ok(v.clone()); }
    // v3.1: 数组变量的分量访问 pos.y / pos.x —— Vector3 在 VM 里就是 [x,y,z]。
    // 布料/SDF 这类题要把 persist pos 当向量数组用，不能只靠实体属性路径。
    if parts.len() == 2 {
        if let Some(Value::Array(arr)) = vars.get(parts[0]) {
            let c = match parts[1] {
                "x" | "r" | "0" => Some(0usize),
                "y" | "g" | "1" => Some(1usize),
                "z" | "b" | "2" => Some(2usize),
                _ => None,
            };
            if let Some(i) = c {
                if let Some(v) = arr.get(i) { return Ok(v.clone()); }
            }
        }
    }
    Err(verr(line, format!("读不到 '{}'", path),
        "用 camera/sky/fog/light/post 字段、已定义实体的属性，或先 var 定义".into()))
}

fn eval_num(e: &Expr, vars: &mut HashMap<String, Value>, scene: &Value, ledger: &mut StreamLedger, line: usize) -> Result<f64, VmError> {
    match eval_expr(e, vars, scene, ledger, line)? {
        Value::Number(n) => n.as_f64().ok_or_else(|| verr(line, "不是数字".into(), "用数字".into())),
        Value::Bool(b) => Ok(if b { 1.0 } else { 0.0 }),
        _ => Err(verr(line, "表达式求不出数字".into(), "用数字或返回数字的表达式".into())),
    }
}

fn eval_bool(e: &Expr, vars: &mut HashMap<String, Value>, scene: &Value, ledger: &mut StreamLedger, line: usize) -> Result<bool, VmError> {
    match eval_expr(e, vars, scene, ledger, line)? {
        Value::Bool(b) => Ok(b),
        Value::Number(n) => Ok(n.as_f64().unwrap_or(0.0) != 0.0),
        _ => Err(verr(line, "条件求不出真假".into(), "用比较表达式如 i < 5".into())),
    }
}

/// 提取纯表达式函数体：只允许函数体里出现一条 `return expr`（前面可有注释吞掉的空语句）。
/// 其他写法（while / 多语句副作用）明确报错——避免 VM 内联出静默错误。
fn pure_return_expr(body: &[Stmt], name: &str) -> Result<Option<Expr>, VmError> {
    if body.len() == 1 {
        if let StmtKind::Return(e) = &body[0].kind {
            return Ok(Some(e.clone()));
        }
    }
    Err(verr(0,
        format!("运行时函数 '{}' 不是纯表达式函数", name),
        "_update 里调用的用户函数必须只有一条 return expr（如 func lod_for(d): return log2(d)）；
  含 while/多语句的逻辑请直接写在 _update 里".into()))
}

/// 用参数绑定替换表达式里的 Ident（仅替换参数名，不动其他变量）
fn subst_param(e: &Expr, bindings: &HashMap<String, Expr>) -> Expr {
    match e {
        Expr::Num(n) => Expr::Num(*n),
        Expr::Str(s) => Expr::Str(s.clone()),
        Expr::Bool(b) => Expr::Bool(*b),
        Expr::Ident(s) => bindings.get(s).cloned().unwrap_or_else(|| Expr::Ident(s.clone())),
        Expr::Vector3(a, b, c) => Expr::Vector3(
            Box::new(subst_param(a, bindings)), Box::new(subst_param(b, bindings)), Box::new(subst_param(c, bindings))),
        Expr::Call(f, args) => Expr::Call(f.clone(), args.iter().map(|a| subst_param(a, bindings)).collect()),
        Expr::Bin(a, op, b) => Expr::Bin(Box::new(subst_param(a, bindings)), op.clone(), Box::new(subst_param(b, bindings))),
        Expr::Array(items) => Expr::Array(items.iter().map(|x| subst_param(x, bindings)).collect()),
        Expr::Dict(pairs) => Expr::Dict(pairs.iter().map(|(k, v)| (k.clone(), subst_param(v, bindings))).collect()),
        Expr::Index(a, i) => Expr::Index(Box::new(subst_param(a, bindings)), Box::new(subst_param(i, bindings))),
        Expr::Path(p) => Expr::Path(p.clone()),
        Expr::EntityIndex(base, idx, path) => Expr::EntityIndex(base.clone(), Box::new(subst_param(idx, bindings)), path.clone()),
        Expr::Ternary(t, c, f) => Expr::Ternary(
            Box::new(subst_param(t, bindings)), Box::new(subst_param(c, bindings)), Box::new(subst_param(f, bindings))),
        Expr::Method(base, m, args) => Expr::Method(Box::new(subst_param(base, bindings)), m.clone(),
            args.iter().map(|a| subst_param(a, bindings)).collect()),
        // lambda 的参数遮蔽外部绑定：编译期用户函数内联不深入 lambda body，保留原样
        Expr::Lambda(_, _, _) => e.clone(),
    }
}

/// 递归内联表达式里的用户函数调用（嵌套调用也支持，深度上限 16）
fn inline_expr(e: &Expr, funcs: &HashMap<String, UserFunc>, depth: usize) -> Expr {
    if depth > 16 { return e.clone(); }
    match e {
        Expr::Call(f, args) => {
            let inlined_args: Vec<Expr> = args.iter().map(|a| inline_expr(a, funcs, depth + 1)).collect();
            if let Some(uf) = funcs.get(f) {
                if let Some(ret) = &uf.return_expr {
                    // v0.9 默认参数：必填 = 总参数 - 默认值数；实参数量须在 [必填, 总数]
                    let required = uf.params.len() - uf.defaults.len();
                    if inlined_args.len() >= required && inlined_args.len() <= uf.params.len() {
                        let mut bindings: HashMap<String, Expr> = uf.params.iter().cloned()
                            .zip(inlined_args.iter().cloned()).collect();
                        // 缺失的参数用默认值表达式填（默认值里的 Ident 可能被前面参数替换，
                        // 但 GDScript 默认值一般是字面量，这里直接内联即可）
                        for p in uf.params.iter().skip(inlined_args.len()) {
                            if let Some(d) = uf.defaults.get(p) {
                                bindings.insert(p.clone(), d.clone());
                            }
                        }
                        return inline_expr(&subst_param(ret, &bindings), funcs, depth + 1);
                    }
                }
            }
            Expr::Call(f.clone(), inlined_args)
        }
        Expr::Vector3(a, b, c) => Expr::Vector3(
            Box::new(inline_expr(a, funcs, depth+1)), Box::new(inline_expr(b, funcs, depth+1)), Box::new(inline_expr(c, funcs, depth+1))),
        Expr::Bin(a, op, b) => Expr::Bin(Box::new(inline_expr(a, funcs, depth+1)), op.clone(), Box::new(inline_expr(b, funcs, depth+1))),
        Expr::Array(items) => Expr::Array(items.iter().map(|x| inline_expr(x, funcs, depth+1)).collect()),
        Expr::Dict(pairs) => Expr::Dict(pairs.iter().map(|(k, v)| (k.clone(), inline_expr(v, funcs, depth+1))).collect()),
        Expr::Index(a, i) => Expr::Index(Box::new(inline_expr(a, funcs, depth+1)), Box::new(inline_expr(i, funcs, depth+1))),
        Expr::EntityIndex(base, idx, path) => Expr::EntityIndex(base.clone(), Box::new(inline_expr(idx, funcs, depth+1)), path.clone()),
        other => other.clone(),
    }
}

/// 递归遍历 _update body，内联所有表达式里的用户函数调用
fn inline_user_calls_in_body(body: &[Stmt], funcs: &HashMap<String, UserFunc>) -> Vec<Stmt> {
    fn inline_stmt(s: &Stmt, f: &HashMap<String, UserFunc>) -> Stmt {
        let kind = match &s.kind {
            StmtKind::Var(n, e, ty) => StmtKind::Var(n.clone(), inline_expr(e, f, 0), ty.clone()),
            StmtKind::Persist(n, e, ty) => StmtKind::Persist(n.clone(), inline_expr(e, f, 0), ty.clone()),
            StmtKind::Assign(p, e) => StmtKind::Assign(p.clone(), inline_expr(e, f, 0)),
            StmtKind::Call(n, args) => StmtKind::Call(n.clone(), args.iter().map(|a| inline_expr(a, f, 0)).collect()),
            StmtKind::If(c, then, els) => StmtKind::If(inline_expr(c, f, 0),
                then.iter().map(|s| inline_stmt(s, f)).collect(), els.iter().map(|s| inline_stmt(s, f)).collect()),
            StmtKind::While(c, b) => StmtKind::While(inline_expr(c, f, 0), b.iter().map(|s| inline_stmt(s, f)).collect()),
            StmtKind::For(n, r, b) => StmtKind::For(n.clone(), inline_expr(r, f, 0), b.iter().map(|s| inline_stmt(s, f)).collect()),
            // v0.9 修复：v0.8 加 Match/ForEach 时漏了这里，导致块内用户函数不内联
            StmtKind::ForEach(n, it, b) => StmtKind::ForEach(n.clone(), inline_expr(it, f, 0),
                b.iter().map(|s| inline_stmt(s, f)).collect()),
            StmtKind::Match(sub, arms) => StmtKind::Match(inline_expr(sub, f, 0),
                arms.iter().map(|(pats, guard, b)| (
                    pats.iter().map(|p| inline_expr(p, f, 0)).collect(),
                    guard.as_ref().map(|g| inline_expr(g, f, 0)),
                    b.iter().map(|s| inline_stmt(s, f)).collect(),
                )).collect()),
            StmtKind::Return(e) => StmtKind::Return(inline_expr(e, f, 0)),
            // v1.0 Try 块内也要内联用户函数（v0.9 踩过 Match/ForEach 的坑，这次主动补）
            StmtKind::Try(tb, eb, ev) => StmtKind::Try(
                tb.iter().map(|s| inline_stmt(s, f)).collect(),
                eb.iter().map(|s| inline_stmt(s, f)).collect(),
                ev.clone()),
            other => other.clone(),
        };
        Stmt::at(s.line, kind)
    }
    body.iter().map(|s| inline_stmt(s, funcs)).collect()
}

/// 从 AST 里找 `_update` 函数体（没有则返回 None）
pub fn find_update(ast: &[Stmt]) -> Option<&[Stmt]> {
    ast.iter().find_map(|s| match &s.kind {
        StmtKind::Func(name, _, body, _) if name == "_update" => Some(body.as_slice()),
        _ => None,
    })
}

/// v0.9：递归校验 emit 的事件名必须在 signal 声明里（压幻觉）。
/// 允许 emit(name_var) 的动态形式——运行时名字无法静态确认，跳过校验。
fn validate_emits(body: &[Stmt], signals: &std::collections::HashSet<String>, line: usize) -> Result<(), VmError> {
    fn walk(stmts: &[Stmt], signals: &std::collections::HashSet<String>, line: usize) -> Result<(), VmError> {
        for s in stmts {
            match &s.kind {
                StmtKind::Call(name, args) if name == "emit" => {
                    if let Some(Expr::Str(ev)) = args.first() {
                        if !signals.contains(ev) {
                            return Err(verr(line, format!("emit 了未声明的事件 '{}'", ev),
                                format!("先在顶层写 signal {} 声明事件", ev)));
                        }
                    }
                    // 动态名字（Ident/拼接）跳过静态校验
                }
                StmtKind::If(_, t, e) => { walk(t, signals, line)?; walk(e, signals, line)?; }
                StmtKind::While(_, b) | StmtKind::For(_, _, b) | StmtKind::ForEach(_, _, b) => walk(b, signals, line)?,
                StmtKind::Match(_, arms) => { for (_, _, b) in arms { walk(b, signals, line)?; } }
                _ => {}
            }
        }
        Ok(())
    }
    walk(body, signals, line)
}

/// 准备 VM：从 .agx 源码得到 (真实初始 scene JSON, _update body)。
/// scene 走完整编译器（model/light/粒子齐全）；_update body 从原始 AST 取（绕开编译期展开）。
/// run_frames 和窗口主循环共用这个函数，保证 VM 和渲染看到同一份场景。
pub fn prepare(src: &str) -> Result<(Value, Option<Vec<Stmt>>), VmError> {
    use super::lexer;
    use super::parser;

    // 1) 静态编译出真实 scene（_update 是 Func 非 _ready，不会被展开执行；
    //    但 while 只会出现在 _update 里，编译期 expand 不碰它——安全）
    let compiled = super::compile_source(src);
    if compiled["ok"] != true {
        // 编译期错误（typecheck/tiers/effects）自带行号——别丢，
        // 否则跑 VM 路径时 AI 拿到 line=0，定位不到出错的源码行。
        let line = compiled["line"].as_u64().unwrap_or(0) as usize;
        return Err(verr(line,
            compiled["error"].as_str().unwrap_or("编译失败").to_string(),
            compiled["next"].as_str().unwrap_or("检查 .agx 语法").to_string()));
    }
    let scene = compiled["scene"].clone();

    // 2) 从原始 AST 提取 _update body（需要跨帧执行）
    let toks = lexer::lex(src).map_err(|e| verr(e.line, e.msg, "检查语法".into()))?;
    let mut ast = parser::parse(toks).map_err(|e| verr(e.line, e.msg, "检查语法".into()))?;
    // v10.5：raw AST 也要降糖，否则 _update body 里的解构节点 VM 不认识。
    parser::lower_destructuring(&mut ast);
    let mut body = find_update(&ast).map(|b| b.to_vec());
    // v0.8：顶层 const 是类成员（GDScript 语义），VM 里要可见——
    // 把它们作为 Const 语句前置注入 _update body（VM 的 Const 只初始化一次）。
    if let Some(b) = &mut body {
        let mut consts = Vec::new();
        for st in &ast {
            if let StmtKind::Const(name, e, ty) = &st.kind {
                consts.push(Stmt::at(st.line, StmtKind::Const(name.clone(), e.clone(), ty.clone())));
            }
        }
        consts.append(b);
        *b = consts;
    }
    // v0.5：从 AST 收集纯表达式用户函数（func foo(a,b): return expr），
    // 把 _update body 里的 foo(args) 内联成替换参数后的 expr。
    // 这样 AI 能写可读的辅助函数，VM 仍是纯表达式解释器——无调用栈、无副作用泄漏。
    let mut funcs = std::collections::HashMap::new();
    for st in &ast {
        if let StmtKind::Func(name, params, fbody, defaults) = &st.kind {
            if name != "_ready" && name != "_update" {
                let ret = pure_return_expr(fbody, name)?;
                let def_map: HashMap<String, Expr> = defaults.iter().cloned().collect();
                funcs.insert(name.clone(), UserFunc { params: params.clone(), return_expr: ret, defaults: def_map });
            }
        }
    }
    let body = body.map(|b| inline_user_calls_in_body(&b, &funcs));
    // v0.9：收集 signal 声明，校验 emit 目标名（压幻觉：未声明的事件当场报错）
    let mut signals: std::collections::HashSet<String> = std::collections::HashSet::new();
    for st in &ast {
        if let StmtKind::Signal(name) = &st.kind { signals.insert(name.clone()); }
    }
    if let Some(b) = &body {
        validate_emits(b, &signals, 0)?;
    }
    Ok((scene, body))
}

/// 跑 N 帧的便捷入口：输入 .agx 源码 → 输出最终 scene + 每帧状态轨迹。
/// trace 里带 `stream` 快照，评分器据此断言加载策略（不依赖 AI 是否主动暴露变量）。
pub fn run_frames(src: &str, frames: usize, dt: f64) -> Result<Value, VmError> {
    let (scene, body) = prepare(src)?;
    let mut rt = Runtime::new(scene);
    let mut trace = Vec::new();
    if let Some(body) = &body {
        for _ in 0..frames {
            rt.step(body, dt)?;
            trace.push(json!({"frame": rt.frame, "time": rt.time,
                              "vars": rt.vars, "stream": rt.ledger.snapshot(),
                              "prints": rt.prints, "events": rt.events, "errors": rt.errors}));
        }
    }
    Ok(json!({"ok": true, "scene": rt.scene, "trace": trace,
              "frames": rt.frame}))
}
