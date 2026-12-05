//! AGX 编译器 —— GDScript 子集 → scene JSON。
//! AI 写熟悉语法，Rust 编译成自己的引擎场景；封闭词汇表压幻觉。

pub mod lexer;
pub mod parser;
pub mod expand;
pub mod codegen;
pub mod effects;
pub mod tiers;
pub mod typecheck;
pub mod vm;

use serde_json::{json, Value};
use std::collections::HashMap;

/// 编译 .agx 源码 → JSON 结果（成功带 scene，失败带行号+建议）
/// registry_path: 模型注册表 JSON（注册名→路径）；为空则用内置最小集
pub fn compile_source_with_registry(src: &str, registry_path: Option<&str>) -> Value {
    let toks = match lexer::lex(src) {
        Ok(t) => t,
        Err(e) => return json!({
            "ok": false, "stage": "lex", "line": e.line,
            "error": e.msg, "next": "检查引号/缩进/非法字符"
        }),
    };
    let mut ast = match parser::parse(toks) {
        Ok(a) => a,
        Err(e) => return json!({
            "ok": false, "stage": "parse", "line": e.line,
            "error": e.msg, "next": "检查冒号/缩进/括号；参考 agx/AGX_LANG.md"
        }),
    };
    // v10.5 解构降糖：必须在 effects / tiers / expand 之前，
    // 让下游只看到普通 Var / ForEach，执行路径零侵入。
    parser::lower_destructuring(&mut ast);
    // v10.3 方言检测 + native 纯净性检查。必须在归一化之前：
    // agx-native 禁用 scene 块裸赋值 hack，归一化后 contract 子声明也进 scene，无法区分来源。
    let dialect = tiers::detect_dialect(&ast);
    if let Some(violation) = tiers::check_native_purity(&ast, dialect) {
        return violation.to_json();
    }
    // v10.1 AGX 原生契约块归一化：contract: 子声明合并进 scene，
    // 之后 codegen/tiers/effects 读到同一批 Assign，执行路径零改动。新写法优先。
    let had_contract = tiers::normalize_contracts(&mut ast);
    // 编译期展开 if/for —— 循环/条件不留到运行时，生成确定场景
    let expanded = match expand::expand(&ast) {
        Ok(e) => e,
        Err(e) => return json!({
            "ok": false, "stage": "expand", "line": e.line,
            "error": e.msg, "next": e.next,
        }),
    };
    // 资源效果契约：_update 是稳态作用域，禁止结构性分配。
    // 这不是提示词建议——编译期拒绝，带行号和修复建议。
    // 必须在 expand 之前跑：expand 只保留 _ready 入口，_update 会被丢掉。
    // check_stmt 已递归进 if/for/while/try/match，分支里的 alloc 一样抓得到。
    if let Some(violation) = effects::check_source(&ast) {
        return violation.to_json();
    }
    // 能力层契约：core 层默认最小面，extended-only 函数必须显式声明才可用。
    // 和 effects 一样扫原始 AST（expand 会丢掉 _update），带行号和等价改写建议。
    // 破坏动词任何层都不存在——分层不是放开安全，是分级发工具。
    if let Some(violation) = tiers::check(&ast, dialect) {
        return violation.to_json();
    }
    // 静态类型检查：拦"编译过但 VM 运行时才炸"的确定类型错配。
    // 只推断字面量与局部绑定，不确定的放过——和 effects/tiers 一样扫原始 AST。
    if let Some(violation) = typecheck::check(&ast) {
        return violation.to_json();
    }
    // 加载模型注册表：CLI 传入路径，或项目根 tools/model_registry.json
    let mut registry: HashMap<String, String> = HashMap::new();
    let candidates: Vec<String> = registry_path
        .map(|p| vec![p.to_string()])
        .unwrap_or_else(|| vec![
            "tools/model_registry.json".into(),
            "../tools/model_registry.json".into(),
        ]);
    for p in &candidates {
        if let Ok(txt) = std::fs::read_to_string(p) {
            if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&txt) {
                for (k, v) in map {
                    if let Some(s) = v.as_str() { registry.insert(k, s.to_string()); }
                }
                break;
            }
        }
    }
    // 内置兜底：保证编译器独立跑（如单测 cwd 不同）时最常见的地标仍可解析
    registry.entry("eiffel-tower".into())
        .or_insert_with(|| "assets/models/EiffelTower/eiffel-light.glb".into());

    match codegen::compile(&expanded, &registry) {
        Ok(out) => {
            let mut warnings = out.warnings;
            if had_contract {
                warnings.push("使用 AGX 原生 contract: 块声明契约（覆盖 scene 块同名旧写法）；\
                               建议统一用 contract: 块".into());
            }
            let mut scene = out.scene;
            // v10.3 方言记录进 scene JSON（供胶囊/血缘/玩家端读取）。compatible 不记录，零回归。
            if dialect == tiers::Dialect::AgxNative {
                scene["dialect"] = json!(dialect.as_str());
                // 有效能力层也写进 scene：native 默认 extended 时 codegen 没收到显式声明，
                // 这里补上，让胶囊/玩家端读到的是真实生效的层，而不是"没写"。
                if scene.get("capability_tier").is_none() {
                    scene["capability_tier"] = json!(tiers::declared_tier(&ast, dialect).as_str());
                }
            }
            json!({
                "ok": true,
                "scene": scene,
                "scripts": out.scripts.iter().map(|(t, p, f)| json!({"t": t, "path": p, "func": f})).collect::<Vec<_>>(),
                "warnings": warnings,
            })
        },
        Err(e) => json!({
            "ok": false, "stage": "semantic", "line": e.line, "code": e.code,
            "error": e.msg, "next": e.next,
        }),
    }
}

/// 默认编译（自动找注册表）
pub fn compile_source(src: &str) -> Value {
    compile_source_with_registry(src, None)
}

/// 引擎真实能力清单（AI 自查用，单一数据源）
pub fn capabilities() -> Value {
    codegen::capabilities()
}

#[cfg(test)]
mod tests {
    use super::compile_source;
    use super::vm;
    use serde_json::json;

    #[test]
    fn dialect_native_forbids_contract_hacks() {
        // agx-native 禁止 scene 块契约裸赋值（有 contract 等价写法）
        let src = "dialect agx-native\nscene \"d\":\n    budget_entities 8\nfunc _ready():\n    add_entity(\"p\",\"cube\",Vector3(0,1,0))";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert_eq!(r["stage"], "dialect");
        assert_eq!(r["code"], "E_DIALECT");
        assert_eq!(r["line"], 3);
        assert!(r["next"].as_str().unwrap().contains("contract"));

        // 场景外观元数据不算契约 hack，native 下仍可用
        let ok = "dialect agx-native\nscene \"d\":\n    quality draft\ncontract:\n    budget entities 8\nfunc _ready():\n    add_entity(\"p\",\"cube\",Vector3(0,1,0))";
        let ro = compile_source(ok);
        assert_eq!(ro["ok"], true, "外观元数据在 native 下应可用: {}", ro);
    }

    #[test]
    fn dialect_native_defaults_to_extended() {
        // native 默认 extended：不必写 tier 就能用 lambda / 高阶函数
        let src = "dialect agx-native\nscene \"d\":\n    quality draft\ncontract:\n    budget entities 8\nfunc _update(dt):\n    persist arr = [1,2,3]\n    persist doubled = map(arr, func(x): x * 2)";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "native 默认 extended 应放行 lambda: {}", r);
        assert_eq!(r["scene"]["dialect"], "agx-native");
        assert_eq!(r["scene"]["capability_tier"], "extended", "native 默认层写进 scene");
    }

    #[test]
    fn dialect_native_can_opt_back_to_core() {
        // native 可显式 tier core 收窄——此时 lambda 又被拒
        let src = "dialect agx-native\nscene \"d\":\n    quality draft\ncontract:\n    tier core\nfunc _update(dt):\n    var f = func(x): x * 2";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "native 下显式 tier core 应收窄: {}", r);
        assert_eq!(r["stage"], "tier");
    }

    #[test]
    fn dialect_compatible_is_zero_regression() {
        // compatible（默认）：旧 scene 裸赋值照常，core 默认层不变
        let old = "scene \"d\":\n    budget_entities 8\nfunc _ready():\n    add_entity(\"p\",\"cube\",Vector3(0,1,0))";
        let r = compile_source(old);
        assert_eq!(r["ok"], true, "旧写法零回归: {}", r);
        assert!(r["scene"].get("dialect").is_none(), "compatible 不记录 dialect");

        // 显式声明 compatible 也一样
        let explicit = format!("dialect compatible\n{}", old);
        let re = compile_source(&explicit);
        assert_eq!(re["ok"], true);
        assert!(re["scene"].get("dialect").is_none());

        // capabilities 暴露两种方言
        let caps = super::capabilities();
        assert_eq!(caps["dialects"]["default"], "compatible");
        assert_eq!(caps["dialects"]["native_forbidden_in_scene"].as_array().unwrap().len(), 3);
    }

    #[test]
    fn lambda_higher_order_functions() {
        // v10.2: lambda 一等函数值 + map/filter/reduce/apply 真跑通
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    persist arr = [1, 2, 3, 4]\n    persist doubled = map(arr, func(x): x * 2)\n    persist evens = filter(arr, func(x): x % 2 == 0)\n    persist total = reduce(arr, func(acc, x): acc + x, 0)\n    persist applied = apply(func(y): y + 100, 5)";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        rt.step(&body, 0.016).unwrap();
        assert_eq!(rt.vars["doubled"], json!([2.0, 4.0, 6.0, 8.0]));
        assert_eq!(rt.vars["evens"], json!([2.0, 4.0]));
        assert_eq!(rt.vars["total"], json!(10.0));
        assert_eq!(rt.vars["applied"], json!(105.0));
    }

    #[test]
    fn lambda_captures_definition_time_variables() {
        // 闭包捕获定义时的自由变量（快照语义）：base 在 lambda 定义时是 10
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    persist base = 10\n    var f = func(x): x + base\n    persist result = apply(f, 5)";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        rt.step(&body, 0.016).unwrap();
        assert_eq!(rt.vars["result"], json!(15.0), "捕获 base=10 → 5+10=15");
    }

    #[test]
    fn lambda_is_extended_only() {
        // core 层用 lambda → E_TIER（一等函数值是 extended 能力）
        let src = "scene \"l\":\n    quality draft\nfunc _update(dt):\n    var f = func(x): x * 2";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert_eq!(r["stage"], "tier");
        assert!(r["error"].as_str().unwrap().contains("lambda"), "{}", r);
    }

    #[test]
    fn lambda_body_cannot_allocate_in_update() {
        // 效果系统递归扫 lambda body：_update 里 map + lambda add_entity 必须拦住
        // （否则一帧内分配 N 个实体，正是单调增长的典型）
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    persist arr = [1, 2]\n    var f = func(x): add_entity(\"e\" + str(x), \"cube\", Vector3(0,0,0))\n    persist doubled = map(arr, f)";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "lambda body 里的 alloc 应被拒绝: {}", r);
        assert_eq!(r["code"], "E_EFFECT");
    }

    #[test]
    fn lambda_named_recursion_factorial() {
        // v10.4：命名 lambda 自引用 + 块体 return，真跑出阶乘。
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    persist fact = func fact(n):\n        if n <= 1:\n            return 1\n        return n * fact(n - 1)\n    persist result = apply(fact, 5)";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        rt.step(&body, 0.016).unwrap();
        assert_eq!(rt.vars["result"], json!(120.0), "fact(5) 应为 120");
    }

    #[test]
    fn lambda_block_body_local_binding_and_if() {
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    persist f = func(x):\n        var y = x * 2\n        if y > 10:\n            return y\n        return y + 1\n    persist small = apply(f, 3)\n    persist big = apply(f, 8)";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        rt.step(&body, 0.016).unwrap();
        assert_eq!(rt.vars["small"], json!(7.0), "3*2=6 不 >10 → 6+1");
        assert_eq!(rt.vars["big"], json!(16.0), "8*2=16 >10 → 直接返回");
    }

    #[test]
    fn lambda_recursion_is_bounded_at_runtime() {
        // 无限/过深递归不是提示词问题：运行时计数到上限带行号拒绝。
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    persist fact = func fact(n):\n        if n <= 0:\n            return 1\n        return n * fact(n - 1)\n    persist runaway = apply(fact, 40)";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        let err = rt.step(&body, 0.016).unwrap_err();
        assert!(err.msg.contains("递归超过"), "应被有界递归挡住，得到 {}", err.msg);
        assert!(err.next.contains("尾递归"), "修复建议要可执行，得到 {}", err.next);
    }

    #[test]
    fn lambda_block_rejects_scene_write_at_parse_time() {
        // 闭包是纯计算值：parser 就把场景属性写挡在门外，不等运行时污染长驻进程。
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    var f = func(x):\n        camera.distance = x\n        return x";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "块体写场景应被拒绝: {}", r);
        assert_eq!(r["stage"], "parse");
        assert!(r["error"].as_str().unwrap().contains("lambda 块体"), "{}", r);
    }

    #[test]
    fn lambda_block_body_alloc_still_rejected() {
        // 递归/块体不是解锁模式：_update 里的结构性分配照旧 E_EFFECT。
        let src = "scene \"l\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    var f = func(x):\n        var e = add_entity(\"e\" + str(x), \"cube\", Vector3(0,0,0))\n        return e\n    persist out = apply(f, 1)";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "块体里的 alloc 应被拒绝: {}", r);
        assert_eq!(r["code"], "E_EFFECT");
    }

    #[test]
    fn capabilities_expose_bounded_recursion_and_block_rules() {
        let caps = super::capabilities();
        assert_eq!(caps["lambda"]["recursion_limit"], 24);
        let block = caps["lambda"]["block_rule"].as_str().unwrap();
        assert!(block.contains("纯计算") && block.contains("禁止写场景属性"), "{}", block);
        let named = caps["lambda"]["named_recursive"].as_str().unwrap();
        assert!(named.contains("func fact(n)"), "{}", named);
    }

    #[test]
    fn destructure_array_and_dict() {
        // v10.5：数组按下标、字典按变量名取同名键；右侧都是字面量，VM 直接跑。
        let src = "scene \"d\":\n    quality draft\nfunc _update(dt):\n    var a, b = [10, 20]\n    var x, y = {\"x\": 3, \"y\": 4}";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        rt.step(&body, 0.016).unwrap();
        assert_eq!(rt.vars["a"], json!(10.0));
        assert_eq!(rt.vars["b"], json!(20.0));
        assert_eq!(rt.vars["x"], json!(3.0));
        assert_eq!(rt.vars["y"], json!(4.0));
    }

    #[test]
    fn destructure_for_pairs_and_dict() {
        let src = "scene \"d\":\n    quality draft\nfunc _update(dt):\n    persist pairs = [[1, 10], [2, 20]]\n    var ks = []\n    var vs = []\n    for k, v in pairs:\n        ks.append(k)\n        vs.append(v)\n    persist dict = {\"p\": 100, \"q\": 200}\n    var dks = []\n    var dvs = []\n    for dk, dv in dict:\n        dks.append(dk)\n        dvs.append(dv)";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        rt.step(&body, 0.016).unwrap();
        assert_eq!(rt.vars["ks"], json!([1.0, 2.0]));
        assert_eq!(rt.vars["vs"], json!([10.0, 20.0]));
        assert_eq!(rt.vars["dks"].as_array().unwrap().len(), 2, "字典遍历应拿到两个键");
        assert_eq!(rt.vars["dvs"].as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).sum::<f64>(), 300.0);
    }

    #[test]
    fn destructure_evaluates_rhs_once() {
        // 降糖结构：一条临时 Var 存右侧，再两条 Var 从临时值取——不是三次求值。
        let src = "scene \"d\":\n    quality draft\nfunc _update(dt):\n    var a, b = [1, 2]";
        let toks = crate::lexer::lex(src).unwrap();
        let mut ast = crate::parser::parse(toks).unwrap();
        crate::parser::lower_destructuring(&mut ast);
        let body = vm::find_update(&ast).unwrap();
        assert_eq!(body.len(), 3, "应降成 1 条临时 Var + 2 条绑定 Var");
        match &body[0].kind {
            crate::parser::StmtKind::Var(name, _, _) => assert_eq!(name, "__ds_0"),
            other => panic!("第一条应是临时 Var，得到 {:?}", other),
        }
        for (i, st) in body[1..].iter().enumerate() {
            match &st.kind {
                crate::parser::StmtKind::Var(name, crate::parser::Expr::Call(f, _), _) => {
                    assert_eq!(f, "__ds_get");
                    assert_eq!(name, if i == 0 { "a" } else { "b" });
                }
                other => panic!("绑定应是 __ds_get 调用，得到 {:?}", other),
            }
        }
    }

    #[test]
    fn destructure_rejects_unsupported_forms() {
        for (src, hint) in [
            ("scene \"d\":\n    quality draft\nfunc _update(dt):\n    var a: int, b = [1,2]", "类型注解"),
            ("scene \"d\":\n    quality draft\nfunc _update(dt):\n    persist a, b = [1,2]", "persist 暂不支持解构"),
            ("scene \"d\":\n    quality draft\nfunc _update(dt):\n    for a, b in range(3):\n        var x = a", "range"),
        ] {
            let r = compile_source(src);
            assert_eq!(r["ok"], false, "应拒绝: {}", src);
            assert_eq!(r["stage"], "parse", "{}", r);
            assert!(r["error"].as_str().unwrap().contains(hint), "{}", r);
        }
    }

    #[test]
    fn destructure_out_of_range_is_loud() {
        let src = "scene \"d\":\n    quality draft\nfunc _update(dt):\n    var a, b = [1]";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        let err = rt.step(&body, 0.016).unwrap_err();
        assert!(err.msg.contains("越界"), "应给出越界错误，得到 {}", err.msg);
        assert!(err.msg.contains("b"), "错误要指出哪个变量，得到 {}", err.msg);
    }

    #[test]
    fn capabilities_expose_destructuring() {
        let caps = super::capabilities();
        let ds = &caps["destructuring"];
        assert!(ds["array"].as_str().unwrap().contains("按下标"));
        assert!(ds["for_dict"].as_str().unwrap().contains("k=键"));
        assert!(ds["limits"].as_str().unwrap().contains("persist"));
    }

    #[test]
    fn tier_core_rejects_extended_function() {
        // core 是默认层：用 extended-only 的 smoothstep 必须声明，否则编译期拒绝
        let src = "scene \"t\":\n    quality draft\nfunc _update(dt):\n    var x = smoothstep(0, 1, 0.5)";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "core 层用 extended 函数应被拒绝: {}", r);
        assert_eq!(r["stage"], "tier");
        assert_eq!(r["code"], "E_TIER");
        assert!(r["next"].as_str().unwrap().contains("capability_tier extended"),
                "修复建议应告诉 AI 如何声明: {}", r["next"]);
    }

    #[test]
    fn tier_extended_declaration_unlocks() {
        // 显式声明 extended 后放行，且 scene JSON 记录层供胶囊/血缘读取
        let src = "scene \"t\":\n    capability_tier extended\n    quality draft\nfunc _update(dt):\n    var x = smoothstep(0, 1, 0.5)";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "extended 声明后应放行: {}", r);
        assert_eq!(r["scene"]["capability_tier"], "extended");
    }

    #[test]
    fn tier_nested_and_math_functions() {
        // 嵌套在表达式里的 extended 函数也抓得到；5 个函数都应VM可执行
        let nested = "scene \"t\":\n    quality draft\nfunc _update(dt):\n    var x = fract(1.5) * 2";
        let r = compile_source(nested);
        assert_eq!(r["stage"], "tier", "嵌套在 Bin 里的 fract 也应被拦: {}", r);

        let src = "scene \"t\":\n    capability_tier extended\n    quality draft\nfunc _update(dt):\n    persist a = fract(1.5)\n    persist b = fmod(7, 3)\n    persist c = step(1, 2)\n    persist d = smoothstep(0, 2, 1)\n    persist e = pingpong(3, 2)";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);
        for _ in 0..2 { rt.step(&body, 0.016).unwrap(); }
        assert_eq!(rt.vars["a"], json!(0.5), "fract(1.5)=0.5");
        assert_eq!(rt.vars["b"], json!(1.0), "fmod(7,3)=1");
        assert_eq!(rt.vars["c"], json!(0.0), "step(1,2)=0");
        assert_eq!(rt.vars["d"], json!(0.5), "smoothstep(0,2,1)=0.5");
        assert_eq!(rt.vars["e"], json!(1.0), "pingpong(3,2)=1");
    }

    #[test]
    fn tier_capabilities_exposed_and_no_destructive_verbs() {
        let caps = super::capabilities();
        let tiers = &caps["capability_tiers"];
        assert_eq!(tiers["default"], "core");
        assert_eq!(tiers["extended_only_functions"].as_array().unwrap().len(), 9);
        // 安全底线：实际可执行的方法清单里不含破坏动词（说明文字里出现"shell"是在声明它不存在，不算）
        let methods: String = caps["methods"].to_string().to_lowercase();
        let vm_funcs: String = serde_json::to_string(&tiers["extended_only_functions"]).unwrap().to_lowercase();
        let exec_surface = format!("{}{}", methods, vm_funcs);
        for verb in ["shell", "exec", "remove", "unlink", "delete"] {
            assert!(!exec_surface.contains(verb), "可执行清单不该暴露破坏动词 '{}'", verb);
        }
    }

    #[test]
    fn contract_block_equivalent_to_scene_hack() {
        // AGX 原生 contract: 块与旧 scene 裸赋值等价——生成相同 scene JSON 契约字段
        let new_style = "scene \"b\":\n    quality draft\ncontract:\n    budget entities 3\n    budget particles 512\nfunc _ready():\n    add_entity(\"a\",\"cube\",Vector3(0,0,0))\n    add_entity(\"b\",\"cube\",Vector3(1,0,0))";
        let r = compile_source(new_style);
        assert_eq!(r["ok"], true, "contract 块应正常编译: {}", r);
        assert_eq!(r["scene"]["budget_entities"].as_f64(), Some(3.0), "contract budget 生效");
        assert_eq!(r["scene"]["budget_particles"].as_f64(), Some(512.0));
        assert!(r["warnings"].as_array().unwrap().iter().any(|w| w.as_str().unwrap().contains("contract")),
                "用新写法应给统一提示: {}", r["warnings"]);

        let old_style = "scene \"b\":\n    quality draft\n    budget_entities 3\n    budget_particles 512\nfunc _ready():\n    add_entity(\"a\",\"cube\",Vector3(0,0,0))\n    add_entity(\"b\",\"cube\",Vector3(1,0,0))";
        let ro = compile_source(old_style);
        assert_eq!(ro["scene"]["budget_entities"], r["scene"]["budget_entities"], "新旧写法等价");
        assert_eq!(ro["scene"]["budget_particles"], r["scene"]["budget_particles"]);
    }

    #[test]
    fn contract_tier_unlocks_extended() {
        // contract 块声明 tier extended → 解锁 extended 函数（和旧 capability_tier 等价）
        let src = "scene \"t\":\n    quality draft\ncontract:\n    tier extended\nfunc _update(dt):\n    var x = smoothstep(0, 1, 0.5)";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "contract tier extended 应解锁: {}", r);
        assert_eq!(r["scene"]["capability_tier"], "extended");

        // 只在 contract 声明，没在 scene 写旧写法 → 也能解锁
        assert!(r["warnings"].as_array().unwrap().len() > 0);
    }

    #[test]
    fn contract_overrides_scene_hack() {
        // 新旧并存时新写法优先：contract budget 1 覆盖 scene budget 3 → 2 实体超预算
        let src = "scene \"b\":\n    budget_entities 3\ncontract:\n    budget entities 1\nfunc _ready():\n    add_entity(\"a\",\"cube\",Vector3(0,0,0))\n    add_entity(\"b\",\"cube\",Vector3(1,0,0))";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "contract 覆盖 scene 后预算 1，2 实体应超预算: {}", r);
        assert_eq!(r["code"], "E_BUDGET");
    }

    #[test]
    fn budget_declared_and_enforced() {
        let src = "scene \"b\":\n    budget_entities 3\nfunc _ready():\n    add_entity(\"a\",\"cube\",Vector3(0,0,0))\n    add_entity(\"b\",\"cube\",Vector3(1,0,0))";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "2 实体在预算 3 内: {}", r);
        assert_eq!(r["scene"]["budget_entities"].as_f64(), Some(3.0));
        let over = "scene \"b\":\n    budget_entities 1\nfunc _ready():\n    add_entity(\"a\",\"cube\",Vector3(0,0,0))\n    add_entity(\"b\",\"cube\",Vector3(1,0,0))";
        let r = compile_source(over);
        assert_eq!(r["ok"], false);
        assert_eq!(r["code"], "E_BUDGET");
        assert!(r["error"].as_str().unwrap().contains("超过预算"), "{}", r);
    }

    #[test]
    fn budget_expanded_for_loop_counted() {
        // for 循环在 expand 摊平后必须按展开数量计数——不能只数语句条数
        let src = "scene \"b\":\n    budget_entities 2\nfunc _ready():\n    for i in range(5):\n        add_entity(\"e\" + str(i),\"cube\",Vector3(0,0,0))";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "5 个展开实体超预算 2 必须拒绝: {}", r);
        assert_eq!(r["code"], "E_BUDGET");
    }

    #[test]
    fn budget_hard_cap_without_declaration() {
        // 不声明预算也要有兜底硬上限（96），防止 AI 静默堆满实体
        let mut src = String::from("scene \"b\":\n    quality draft\nfunc _ready():\n");
        for i in 0..97 {
            src.push_str(&format!("    add_entity(\"e{}\",\"cube\",Vector3(0,0,0))\n", i));
        }
        let r = compile_source(&src);
        assert_eq!(r["ok"], false, "97 实体超硬上限 96: {}", r);
        assert_eq!(r["code"], "E_BUDGET");
    }

    #[test]
    fn budget_value_cannot_exceed_hard_cap() {
        let src = "scene \"b\":\n    budget_entities 9999\nfunc _ready():\n    var x = 0";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "预算值本身不能超过引擎硬上限: {}", r);
        assert_eq!(r["code"], "E_BUDGET");
    }

    #[test]
    fn effect_system_rejects_alloc_in_update() {
        // 端到端验收抓过的真 bug：add_entity 写进 _update，
        // 编译过、90 帧过、350 帧崩 '__kw'。现在编译期就拒绝。
        let src = "func _update(dt):\n    add_entity(\"x\", \"cube\", Vector3(0,0,0))";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert_eq!(r["stage"], "effects");
        assert_eq!(r["code"], "E_EFFECT");
        assert_eq!(r["line"], 2, "错误必须带真实行号");
        assert!(r["next"].as_str().unwrap().contains("_ready"),
                "修复建议必须可执行: {}", r);
    }

    #[test]
    fn effect_system_catches_alloc_nested_in_if() {
        let src = "func _update(dt):\n    if input_space == 1:\n        add_entity(\"x\", \"cube\", Vector3(0,0,0))";
        let r = compile_source(src);
        assert_eq!(r["stage"], "effects", "展开后 if 里的 alloc 也要抓住");
    }

    #[test]
    fn effect_system_allows_transient_and_io_in_update() {
        // 不误伤合法玩法：移动实体 / HUD / 音效 / 事件 / 存档 都在 _update 里正常
        let src = "func _update(dt):\n    player.position.x = player.position.x + dt\n    hud_text(\"s\", \"hi\", 0.0, 0.0)\n    audio_play(\"coin\")\n    save_set(\"best\", 1)";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "瞬态和 IO 效果在稳态作用域合法: {}", r);
    }

    #[test]
    fn effect_system_allows_alloc_in_ready() {
        let src = "func _ready():\n    add_entity(\"x\", \"cube\", Vector3(0,0,0))\n    add_light(Vector3(0,1,0), Vector3(1,1,1), 3, 1)";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "_ready 是分配作用域: {}", r);
    }

    #[test]
    fn lifecycle_compiles_active_default_true() {
        // v9.0: 编译期每个实体带 active=true（一等存活状态）
        let src = "scene \"life\":\n    quality draft\nfunc _ready():\n    add_entity(\"e0\",\"cube\",Vector3(0,1,0))";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "编译应成功: {}", r);
        let e = &r["scene"]["entities"][0];
        assert_eq!(e["active"], true, "新实体默认 active=true");
    }

    #[test]
    fn lifecycle_kill_revive_reset() {
        // 三个动词：kill 置 active=false+y=-100，revive 恢复初始位置，reset 整份快照。
        let src = "scene \"life\":\n    quality draft\nfunc _ready():\n    add_entity(\"e0\",\"cube\",Vector3(2,3,4))\nfunc _update(dt):\n    var a = 0";
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.unwrap();
        let mut rt = vm::Runtime::new(scene);

        // 初始：存活
        let e0 = rt.scene["entities"][0].clone();
        assert_eq!(e0["active"], true);
        assert_eq!(e0["position"][1], 3.0);

        // kill：active=false，y=-100，实体数不变
        let kill = crate::parser::Stmt::at(1, crate::parser::StmtKind::Call(
            "kill_entity".into(), vec![crate::parser::Expr::Str("e0".into())]));
        rt.step(&[kill], 0.016).unwrap();
        assert_eq!(rt.scene["entities"].as_array().unwrap().len(), 1, "kill 不减实体数");
        assert_eq!(rt.scene["entities"][0]["active"], false);
        assert_eq!(rt.scene["entities"][0]["position"][1], -100.0);

        // revive：恢复 active=true + 初始位置(2,3,4)
        let revive = crate::parser::Stmt::at(2, crate::parser::StmtKind::Call(
            "revive_entity".into(), vec![crate::parser::Expr::Str("e0".into())]));
        rt.step(&[revive], 0.016).unwrap();
        assert_eq!(rt.scene["entities"][0]["active"], true);
        assert_eq!(rt.scene["entities"][0]["position"][0], 2.0, "revive 恢复初始 x");
        assert_eq!(rt.scene["entities"][0]["position"][1], 3.0, "revive 恢复初始 y");
        assert_eq!(rt.scene["entities"][0]["position"][2], 4.0, "revive 恢复初始 z");

        // 改动实体位置后 reset_scene：确定性回到快照
        rt.scene["entities"][0]["position"][1] = json!(99.0);
        let reset = crate::parser::Stmt::at(3, crate::parser::StmtKind::Call(
            "reset_scene".into(), vec![]));
        rt.step(&[reset], 0.016).unwrap();
        assert_eq!(rt.scene["entities"][0]["position"][1], 3.0, "reset 恢复快照位置");
        assert_eq!(rt.scene["entities"][0]["active"], true, "reset 恢复快照 active");
    }

    #[test]
    fn lifecycle_is_active_and_old_verbs_sync() {
        // is_active 读 active；旧动词 pool_clear/hide_all 写时同步 active（混用不矛盾）。
        let src = "scene \"life\":\n    quality draft\nfunc _ready():\n    add_entity(\"e0\",\"cube\",Vector3(0,1,0))\nfunc _update(dt):\n    var a = 0";
        let (scene, _body) = vm::prepare(src).unwrap();
        let mut rt = vm::Runtime::new(scene);

        let is_active = crate::parser::Stmt::at(1, crate::parser::StmtKind::Var(
            "alive".into(),
            crate::parser::Expr::Call("is_active".into(), vec![crate::parser::Expr::Str("e0".into())]),
            None));
        rt.step(&[is_active.clone()], 0.016).unwrap();
        assert_eq!(rt.vars["alive"], json!(1), "初始 is_active=1");

        // hide_all 同步 active=false
        let hide = crate::parser::Stmt::at(2, crate::parser::StmtKind::Call(
            "hide_all".into(), vec![crate::parser::Expr::Str("e".into())]));
        rt.step(&[hide], 0.016).unwrap();
        assert_eq!(rt.scene["entities"][0]["active"], false, "hide_all 同步 active=false");
        rt.vars.remove("alive");
        rt.step(&[is_active.clone()], 0.016).unwrap();
        assert_eq!(rt.vars["alive"], json!(0), "hide_all 后 is_active=0");

        // show_all 同步 active=true
        let show = crate::parser::Stmt::at(3, crate::parser::StmtKind::Call(
            "show_all".into(), vec![crate::parser::Expr::Str("e".into())]));
        rt.step(&[show], 0.016).unwrap();
        rt.vars.remove("alive");
        rt.step(&[is_active.clone()], 0.016).unwrap();
        assert_eq!(rt.vars["alive"], json!(1), "show_all 后 is_active=1");
    }

    #[test]
    fn lifecycle_long_run_no_growth() {
        // 长跑 10 万次 kill/revive：实体数恒定，active 正确，无残留。
        let src = "scene \"life\":\n    quality draft\nfunc _ready():\n    add_entity(\"e0\",\"cube\",Vector3(0,1,0))\nfunc _update(dt):\n    var a = 0";
        let (scene, _body) = vm::prepare(src).unwrap();
        let kill = crate::parser::Stmt::at(1, crate::parser::StmtKind::Call(
            "kill_entity".into(), vec![crate::parser::Expr::Str("e0".into())]));
        let revive = crate::parser::Stmt::at(2, crate::parser::StmtKind::Call(
            "revive_entity".into(), vec![crate::parser::Expr::Str("e0".into())]));
        let mut rt = vm::Runtime::new(scene);
        for _ in 0..100_000 {
            rt.step(&[kill.clone()], 0.016).unwrap();
            rt.step(&[revive.clone()], 0.016).unwrap();
        }
        assert_eq!(rt.scene["entities"].as_array().unwrap().len(), 1, "10万次循环实体数恒为1");
        assert_eq!(rt.scene["entities"][0]["active"], true, "循环结束状态正确");
    }

    #[test]
    fn long_running_logs_do_not_grow() {
        // 持续运行模式：每帧 emit + print 后回收，队列长度恒定，累计条数递增。
        // 这是"游戏是长驻进程"和"出片是有限批处理"的分水岭。
        let src = "signal tick\nfunc _update(dt):\n    emit(\"tick\", 1)\n    print(\"running\")";
        let (scene, body) = vm::prepare(src).unwrap();
        let mut rt = vm::Runtime::new(scene);
        let body = body.unwrap();
        for _ in 0..1000 {
            rt.step(&body, 0.016).unwrap();
            rt.recycle_frame_logs();
        }
        assert_eq!(rt.events.len(), 0, "回收后事件队列必须为空");
        assert_eq!(rt.prints.len(), 0, "回收后打印队列必须为空");
        assert_eq!(rt.resource_signature()["log_recycled"], 2000,
                   "累计回收条数应记录 1000 事件 + 1000 打印");
    }

    #[test]
    fn offline_trace_keeps_cumulative_snapshot() {
        // 离线评分模式：不调用回收，trace 仍是截至该帧的累积快照（零回归）。
        let src = "func _update(dt):\n    print(\"frame\")";
        let r = vm::run_frames(src, 4, 0.1).unwrap();
        let ts = r["trace"].as_array().unwrap();
        assert_eq!(ts[0]["prints"].as_array().unwrap().len(), 1);
        assert_eq!(ts[3]["prints"].as_array().unwrap().len(), 4, "离线 trace 保持累积语义");
    }

    #[test]
    fn resource_signature_exposes_growth() {
        let src = "signal tick\nfunc _update(dt):\n    emit(\"tick\", 1)";
        let (scene, body) = vm::prepare(src).unwrap();
        let mut rt = vm::Runtime::new(scene);
        let body = body.unwrap();
        for _ in 0..5 { rt.step(&body, 0.1).unwrap(); }
        let sig = rt.resource_signature();
        assert_eq!(sig["frame"], 5);
        assert_eq!(sig["events_len"], 5, "未回收时资源签名暴露累积");
        assert_eq!(sig["log_recycled"], 0);
        rt.recycle_frame_logs();
        let sig2 = rt.resource_signature();
        assert_eq!(sig2["events_len"], 0, "回收后队列归零");
        assert_eq!(sig2["log_recycled"], 5, "回收计入累计条数");
    }

    #[test]
    fn compiles_basic_scene() {
        let src = r#"
scene "night-tower":
    subject eiffel-tower
    mood night
    quality draft

func _ready():
    var tower = add_model("tower", "eiffel-tower", 33)
    camera.distance = 9.0
    sky.time_of_day = 22.0
    fog.density = 0.012
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["name"], "night-tower");
        assert_eq!(r["scene"]["entities"][0]["id"], "tower");
        assert_eq!(r["scene"]["camera"]["distance"], 9.0);
    }

    #[test]
    fn rejects_wrong_property_with_suggestion() {
        let src = "func _ready():\n    camera.distnace = 9.0\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert_eq!(r["code"], "E_UNKNOWN_PROP");
        assert!(r["next"].as_str().unwrap().contains("distance"), "{}", r);
    }

    #[test]
    fn rejects_wrong_mood() {
        let src = "scene \"x\":\n    mood rainy\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert!(r["error"].as_str().unwrap().contains("mood"));
    }

    #[test]
    fn compiles_python_call_and_timeline() {
        let src = r#"
func _ready():
    at 0.0:
        call "scripts/reveal.py"::on_start
    at 3.0:
        call "scripts/reveal.py"::on_end
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scripts"].as_array().unwrap().len(), 2);
        assert_eq!(r["scripts"][0]["func"], "on_start");
    }

    #[test]
    fn mood_condition_selects_correct_branch() {
        // 关键回归：AI 最自然写 `if mood == night`，不能恒假静默输出错场景
        let src = r#"
scene "x":
    subject eiffel-tower
    mood night
func _ready():
    if mood == night:
        fog.density = 0.008
    else:
        fog.density = 0.02
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["fog"]["density"], 0.008, "mood 条件应选中夜景分支: {}", r);

        let day = src.replace("mood night", "mood day");
        let r2 = compile_source(&day);
        assert_eq!(r2["scene"]["fog"]["density"], 0.02, "白天应选 else: {}", r2);
    }

    #[test]
    fn supports_keyword_args_and_parens() {
        // AI 自然会写关键字参数和括号表达式——都得支持，否则算语法坑
        let src = r#"
scene "x":
    subject eiffel-tower
    mood night
func _ready():
    var tower = add_model("tower", "eiffel-tower", target_height=33)
    if (22 >= 18):
        fog.density = 0.008
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["entities"][0]["target_height"], 33.0);
        assert_eq!(r["scene"]["fog"]["density"], 0.008);
    }

    #[test]
    fn add_light_generates_lights_array() {
        let src = r#"
func _ready():
    for i in range(3):
        add_light(Vector3(i, 0, 0), Vector3(1, 1, 1), 8.0, 1.0)
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["lights"].as_array().unwrap().len(), 3, "{}", r);
        assert_eq!(r["scene"]["lights"][2]["position"][0], 2.0);
    }

    #[test]
    fn semantic_errors_carry_real_line_number() {
        // 编译器完备性：错误必须定位到源码行，不能恒为 0
        let src = "\n\nscene \"x\":\n    subject eiffel-tower\n    mood night\n\nfunc _ready():\n    camera.distance = 9.0\n    camera.distnace = 3.0\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert_eq!(r["line"], 9, "拼写错误应在第 9 行: {}", r);

        // 未定义引用也要带行号
        let src2 = "func _ready():\n    var t = add_model(\"t\", \"eiffel-tower\", 33)\n    camera.target = ghost\n";
        let r2 = compile_source(src2);
        assert_eq!(r2["line"], 3, "未定义引用应在第 3 行: {}", r2);
    }

    #[test]
    fn rejects_unbound_condition_instead_of_silent_false() {
        // 最危险的静默失败：拼错变量名时条件恒假、ok=true 但场景是错的
        let src = "func _ready():\n    if modd == night:\n        fog.density = 0.008\n    else:\n        fog.density = 0.02\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "未绑定标识符必须报错，不能静默选 else: {}", r);
        assert_eq!(r["stage"], "expand");
        assert!(r["error"].as_str().unwrap().contains("modd"), "{}", r);
        assert_eq!(r["line"], 2, "错误要带行号: {}", r);

        // 带引号的字面量仍是合法写法
        let ok = "func _ready():\n    if \"night\" == night:\n        fog.density = 0.008\n";
        let r2 = compile_source(ok);
        assert_eq!(r2["ok"], true, "{}", r2);
    }

    #[test]
    fn user_functions_with_params_and_return() {
        // _ready 在前、辅助函数在后——预收集保证调用顺序无关
        let src = r#"
func _ready():
    camera.distance = double(4) + triple(3)
    sky.time_of_day = clamp01(15)

func double(x):
    return x * 2

func triple(x):
    return x * 3

func clamp01(x):
    if x > 12:
        return 12
    else:
        return x
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["camera"]["distance"], 17.0, "8+9=17: {}", r);
        assert_eq!(r["scene"]["sky"]["time_of_day"], 12.0, "clamp01(15)=12: {}", r);
    }

    #[test]
    fn recursion_compiles_at_compile_time() {
        // 递归：斐波那契——题库 O2 四叉树/Dijkstra 递归遍历的基础能力
        let src = r#"
func _ready():
    camera.distance = fib(8)

func fib(n):
    if n <= 1:
        return n
    else:
        return fib(n - 1) + fib(n - 2)
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["camera"]["distance"], 21.0, "fib(8)=21: {}", r);
    }

    #[test]
    fn vm_input_drives_movement() {
        let src = r#"
scene "input":
    mood day
func _ready():
    add_entity("player", "cube", Vector3(0, 0, 0))
func _update(dt):
    player.position.x = player.position.x + input_d * dt * 10
"#;
        // 不按键：input_d 默认 0
        let off = vm::run_frames(src, 3, 0.1).unwrap();
        assert_eq!(off["scene"]["entities"][0]["position"][0], 0.0, "{}", off);
        // 按住 D：3 帧 × 0.1 × 10 = 3
        let (scene, body) = vm::prepare(src).unwrap();
        let mut rt = vm::Runtime::new(scene);
        for _ in 0..3 { rt.set_input("d", true); rt.step(body.as_ref().unwrap(), 0.1).unwrap(); }
        assert_eq!(rt.scene["entities"][0]["position"][0], 3.0, "{}", rt.scene);
    }

    #[test]
    fn vm_toplevel_var_is_persistent() {
        // 关键：可玩游戏需要跨帧状态——persist 只初始化一次，score 每帧 +1
        let src = r#"
scene "score":
    mood day
func _ready():
    var dummy = 0
func _update(dt):
    persist score = 0
    score = score + 1
    camera.distance = score
"#;
        let r = vm::run_frames(src, 5, 0.1).unwrap();
        assert_eq!(r["frames"], 5);
        assert_eq!(r["scene"]["camera"]["distance"], 5.0,
            "顶层 var score 跨帧累加到 5: {}", r);
        let scores: Vec<f64> = r["trace"].as_array().unwrap().iter()
            .map(|t| t["vars"]["score"].as_f64().unwrap()).collect();
        assert_eq!(scores, vec![1.0, 2.0, 3.0, 4.0, 5.0], "逐帧分数: {}", r);
    }

    #[test]
    fn vm_nested_var_is_temporary() {
        // 嵌套块里的 var 是临时变量，每帧重置（while 计数器不会跨帧累积）
        let src = r#"
scene "temp":
    mood day
func _ready():
    var dummy = 0
func _update(dt):
    if time >= 0:
        var n = 0
        n = n + 3
        camera.height = n
"#;
        let r = vm::run_frames(src, 3, 0.1).unwrap();
        assert_eq!(r["scene"]["camera"]["height"], 3.0,
            "嵌套 var 每帧重置为 0+3=3，不是 9: {}", r);
    }

    #[test]
    fn vm_maintains_state_across_frames() {
        // 题库 F2 后坐累积：每帧累加 spread，跨帧保留状态
        let src = r#"
scene "recoil":
    mood night
func _ready():
    add_entity("gun", "cube", Vector3(0, 0, 0))
func _update(dt):
    persist spread = 0.5
    if time > 0:
        spread = spread + dt * 2.0
    camera.distance = spread
"#;
        // persist spread 跨帧保留：0.5 → 1.5 → 2.5 → 3.5（后坐累积的正确语义）
        let r = vm::run_frames(src, 3, 0.5).unwrap();
        assert_eq!(r["frames"], 3, "{}", r);
        let trace = r["trace"].as_array().unwrap();
        assert_eq!(trace[0]["vars"]["dt"], 0.5);
        assert_eq!(trace[2]["vars"]["time"], 1.5);
        assert_eq!(r["scene"]["camera"]["distance"], 3.5,
            "后坐累积 0.5→1.5→2.5→3.5: {}", r);
    }

    #[test]
    fn vm_runs_while_loop() {
        // 题库 R1 A* 的基础：while 循环逐帧逼近
        let src = r#"
scene "while-test":
    mood day
func _ready():
    var dummy = 0
func _update(dt):
    var n = 0
    while n < 5:
        n = n + 1
    camera.height = n
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["scene"]["camera"]["height"], 5.0, "while 跑到 5: {}", r);
    }

    #[test]
    fn vm_updates_entity_position() {
        // 题库 R4 boids / 弹丸逐帧飞行：VM 能改实体位置
        let src = r#"
scene "move":
    mood day
func _ready():
    add_entity("bullet", "sphere", Vector3(0, 0, 0))
func _update(dt):
    bullet.position.x = bullet.position.x + dt * 10
"#;
        let r = vm::run_frames(src, 3, 0.1).unwrap();
        assert_eq!(r["scene"]["entities"][0]["position"][0], 3.0,
            "3 帧 × 0.1s × 10 = 3.0: {}", r);
    }

    #[test]
    fn while_rejected_at_compile_time_with_runtime_hint() {
        // while 是运行时语句：编译期必须拒绝并引导到 _update(dt)
        let r = compile_source("func _ready():\n    var i = 0\n    while i < 5:\n        i = i + 1\n");
        assert_eq!(r["ok"], false, "{}", r);
        assert!(r["error"].as_str().unwrap().contains("while"), "{}", r);
        assert!(r["next"].as_str().unwrap().contains("_update"), "应引导到运行时 VM: {}", r);
    }

    #[test]
    fn infinite_recursion_rejected_not_crash() {
        // 关键安全测试：AI 写 loop(n)=loop(n+1) 不能栈溢出崩掉 MCP server
        let src = "func _ready():\n    camera.distance = loop(1)\n\nfunc loop(n):\n    return loop(n + 1)\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "无限递归必须拒绝: {}", r);
        assert_eq!(r["code"], "E_RECURSION", "{}", r);
    }

    #[test]
    fn arrays_and_dicts_index_at_compile_time() {
        // SLG 地形代价表：数组下标 + 字典 key 访问，编译期求确定值
        let src = r#"
func _ready():
    var terrain = [1, 2, 3, 4]
    var costs = {"plain": 1, "hill": 5, "water": 9}
    camera.distance = terrain[2] * 3
    sky.time_of_day = costs["hill"] + costs["plain"]
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["camera"]["distance"], 9.0, "terrain[2]=3 → 9: {}", r);
        assert_eq!(r["scene"]["sky"]["time_of_day"], 6.0, "hill+plain=5+1=6: {}", r);
    }

    #[test]
    fn array_out_of_bounds_gives_clear_error() {
        let r = compile_source("func _ready():\n    var a = [1, 2]\n    camera.distance = a[9]\n");
        assert_eq!(r["ok"], false);
        assert!(r["error"].as_str().unwrap().contains("下标") ||
                r["error"].as_str().unwrap().contains("越界"), "{}", r);
    }

    #[test]
    fn loops_can_read_array_elements() {
        // 用数组当查找表，for 循环逐个读出——L3 的"桶查询"编译期版
        let src = r#"
func _ready():
    var slots = [2, 4, 6, 8]
    for i in range(4):
        add_entity("slot", "cube", Vector3(slots[i], 0, 0))
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        let ents = r["scene"]["entities"].as_array().unwrap();
        assert_eq!(ents.len(), 4);
        assert_eq!(ents[3]["position"][0], 8.0, "slots[3]=8: {}", r);
    }

    #[test]
    fn math_library_folds_at_compile_time() {
        // 连续圆形散布：不再需要整点近似，sin/cos 编译期折叠成确定坐标
        let src = r#"
func _ready():
    camera.distance = abs(0 - 9)
    sky.time_of_day = min(22, max(6, 30))
    add_entity("a", "sphere", Vector3(sin(rad(90)), cos(rad(180)), sqrt(16)))
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["camera"]["distance"], 9.0);
        assert_eq!(r["scene"]["sky"]["time_of_day"], 22.0);
        let pos = &r["scene"]["entities"][0]["position"];
        assert!((pos[0].as_f64().unwrap() - 1.0).abs() < 1e-9, "sin(90°)=1: {}", r);
        assert!((pos[1].as_f64().unwrap() - (-1.0)).abs() < 1e-9, "cos(180°)=-1: {}", r);
        assert!((pos[2].as_f64().unwrap() - 4.0).abs() < 1e-9, "sqrt(16)=4: {}", r);
    }

    #[test]
    fn add_entity_builds_grid_at_compile_time() {
        // 题库里的典型 L2：for 循环编译期生成网格阵列
        let src = r#"
func _ready():
    for x in range(4):
        for y in range(3):
            add_entity("cell", "cube", Vector3(x, y, 0), color=Vector3(1, 0, 0))
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        let ents = r["scene"]["entities"].as_array().unwrap();
        assert_eq!(ents.len(), 12, "4x3 网格应生成 12 个实体: {}", r);
        assert_eq!(ents[5]["position"][0], 1.0);
        assert_eq!(ents[5]["position"][1], 2.0);
    }

    #[test]
    fn add_entity_dynamic_id_from_str_and_concat() {
        // 实测缺口修复：id 以前只吃字符串字面量，"bot"+str(i) 被吞成默认 "entity"。
        // 现在编译期支持 str() + 字符串拼接，for 循环能生成唯一 id。
        let src = r#"
func _ready():
    for i in range(3):
        add_entity("bot" + str(i), "cube", Vector3(i, 0, 0), color=Vector3(1, 0, 0))
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        let ents = r["scene"]["entities"].as_array().unwrap();
        let ids: Vec<&str> = ents.iter().map(|e| e["id"].as_str().unwrap()).collect();
        assert_eq!(ids, vec!["bot0", "bot1", "bot2"], "唯一 id: {}", r);
    }

    #[test]
    fn runtime_entity_index_read_write() {
        // v0.3：运行时实体索引 enemy[i].position.y —— 大场面批量驱动的核心。
        let src = r#"
func _ready():
    for i in range(3):
        add_entity("enemy" + str(i), "cube", Vector3(i,0,0), color=Vector3(1,0,0))
func _update(dt):
    var i = 1
    enemy[i].position.y = 2.0
    var out = enemy[i].position.y
"#;
        let r = crate::vm::run_frames(src, 2, 0.016);
        assert!(r.is_ok(), "实体索引应能跑: {:?}", r.err());
        let v = r.unwrap();
        assert_eq!(v["trace"][1]["vars"]["out"], 2.0, "写入后应读回 2.0: {}", v);
    }

    #[test]
    fn array_index_not_confused_with_entity_index() {
        // 回归守护：spots[i] 是数组访问（只读），不能被误认成实体索引 spots+i。
        // 曾经误伤过 snake/tetris 答案，导致 2 道题挂掉。
        let src = r#"
func _ready():
    add_entity("food", "sphere", Vector3(0,0,0))
func _update(dt):
    var spots = [4, 0, 5, -4]
    var idx = 1
    food.position.x = spots[idx]
"#;
        let r = crate::vm::run_frames(src, 2, 0.016);
        assert!(r.is_ok(), "数组下标应正常工作: {:?}", r.err());
        let v = r.unwrap();
        assert_eq!(v["trace"][1]["vars"].get("food.position.x").cloned(), None);
        // 实体真实位置应从 scene 读
        assert_eq!(v["scene"]["entities"][0]["position"][0], 0.0, "food.x 应来自 spots[1]=0");
    }

    #[test]
    fn vector_array_component_read_write() {
        // v3.1：压轴题（布料/SDF）逼出的语言缺口——persist 向量数组的分量读写。
        // parser 把 `arr[i].x` 编码成 EntityIndex，VM 要在实体找不到时回退成
        // 「数组元素 + 分量」；普通变量 `v.y` 也要能读写。两条路都必须通。
        let src = r#"
func _ready():
    add_entity("marker", "cube", Vector3(0,0,0))
func _update(dt):
    persist arr = [Vector3(1,2,3), Vector3(4,5,6)]
    var i = 1
    var a = arr[i].y         # 数组元素分量读（EntityIndex 回退）
    arr[i].x = 9.0           # 数组元素分量写
    var v = arr[0]
    v.y = 8.0                # 变量分量写
    arr[0] = v
    var b = arr[0].y
"#;
        let r = crate::vm::run_frames(src, 2, 0.016);
        assert!(r.is_ok(), "向量数组分量读写应能跑: {:?}", r.err());
        let v = r.unwrap();
        let vars = &v["trace"][1]["vars"];
        assert_eq!(vars["a"], 5.0, "arr[1].y 应读到 5: {}", vars);
        assert_eq!(vars["b"], 8.0, "v.y=8 后 arr[0].y 应读到 8: {}", vars);
        assert_eq!(vars["arr"][1][0], 9.0, "arr[1].x=9 应写回数组: {}", vars);
    }

    #[test]
    fn vector_component_type_errors_are_loud() {
        // 压幻觉：分量写入必须要求「目标是向量、值是数字」，读必须要求元素是向量。
        // 静默接受会把 arr[i].x = Vector3(...) 写成整个元素替换，难以发现。
        let write_bad_value = r#"
func _ready():
    add_entity("m", "cube", Vector3(0,0,0))
func _update(dt):
    var arr = [Vector3(1,2,3)]
    arr[0].x = Vector3(9,9,9)
"#;
        let r = crate::vm::run_frames(write_bad_value, 1, 0.016);
        assert!(r.is_err(), "分量写非数字应明确报错，而不是静默覆盖元素");

        let read_bad_elem = r#"
func _ready():
    add_entity("m", "cube", Vector3(0,0,0))
func _update(dt):
    var arr = [42]
    var out = arr[0].x
"#;
        let r = crate::vm::run_frames(read_bad_elem, 1, 0.016);
        assert!(r.is_err(), "从标量读分量应明确报错");

        let write_bad_elem = r#"
func _ready():
    add_entity("m", "cube", Vector3(0,0,0))
func _update(dt):
    var arr = [42]
    arr[0].y = 5.0
"#;
        let r = crate::vm::run_frames(write_bad_elem, 1, 0.016);
        assert!(r.is_err(), "给标量写分量应明确报错");
    }

    #[test]
    fn str_folds_math_into_id() {
        // str() 编译期折叠数字：str(sqrt(2)) → 字符串 id（不是吞成 "entity"）
        let r = compile_source("func _ready():\n    add_entity(str(sqrt(2)), \"cube\", Vector3(0,0,0))\n");
        assert_eq!(r["ok"], true, "str(sqrt(2)) 应能折叠: {}", r);
        assert_eq!(r["scene"]["entities"][0]["id"], "1.4142135623730951");
    }

    #[test]
    fn elif_compiles_as_nested_if() {
        // 实测缺口修复：以前 elif 解析报错，多阶段状态机要嵌套 else+if。
        // 现在 elif 在 AST 层落成嵌套 If，codegen/vm 无需改动。
        let src = r#"
func _ready():
    add_entity("core", "cube", Vector3(0,0,0), color=Vector3(1,0,0))
func _update(dt):
    persist phase = 0
    if phase == 0:
        phase = 1
    elif phase == 1:
        phase = 2
    else:
        phase = 0
    var out = phase
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "elif 应能编译: {}", r);
    }

    #[test]
    fn add_entity_rejects_bad_shape_with_suggestion() {
        let r = compile_source("func _ready():\n    add_entity(\"e\", \"cub\", Vector3(0,0,0))\n");
        assert_eq!(r["ok"], false);
        assert!(r["next"].as_str().unwrap().contains("cube"), "{}", r);
    }

    #[test]
    fn add_particles_generates_and_checks_budget() {
        let src = r#"
func _ready():
    add_particles("snow", Vector3(0, 3, 0), count=128, kind=3)
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        let p = &r["scene"]["particles"][0];
        assert_eq!(p["id"], "snow");
        assert_eq!(p["count"], 128);
        assert_eq!(p["kind"], 3);
        assert_eq!(p["position"][1], 3.0);

        // 超预算要明确拒绝
        let bad = "func _ready():\n    add_particles(\"x\", count=9999)\n";
        let r2 = compile_source(bad);
        assert_eq!(r2["ok"], false);
        assert_eq!(r2["code"], "E_LIMIT");
    }

    #[test]
    fn add_particles_keyword_order_is_independent() {
        let src = r#"
func _ready():
    add_particles("snow", Vector3(0, 3, 0), kind=3, count=64)
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["particles"][0]["count"], 64);
        assert_eq!(r["scene"]["particles"][0]["kind"], 3);
    }

    #[test]
    fn add_particles_rejects_misspelled_keyword_with_suggestion() {
        let r = compile_source("func _ready():\n    add_particles(\"x\", Vector3(0,0,0), coun=64)\n");
        assert_eq!(r["ok"], false);
        assert_eq!(r["code"], "E_ARGS", "{}", r);
        assert!(r["next"].as_str().unwrap().contains("count"), "{}", r);
    }

    #[test]
    fn add_light_rejects_misspelled_keyword_with_suggestion() {
        let r = compile_source(
            "func _ready():\n    add_light(Vector3(0,0,0), Vector3(1,1,1), intesity=9)\n",
        );
        assert_eq!(r["ok"], false);
        assert_eq!(r["code"], "E_ARGS", "{}", r);
        assert!(r["next"].as_str().unwrap().contains("intensity"), "{}", r);
    }

    #[test]
    fn rejects_undefined_entity_ref() {
        let src = "func _ready():\n    camera.target = ghost\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert_eq!(r["code"], "E_REF");
    }

    // ============ v0.4 无缝大世界能力 ============

    #[test]
    fn v04_compile_time_sphere_math_folds() {
        // 球面/LOD 数学必须在编译期折叠，供 _ready 静态摆位用
        let src = r#"
func _ready():
    camera.distance = clamp(floor(log2(128)), 0, 5)
    sky.time_of_day = deg(atan2(1, 1)) / 45.0
    fog.density = abs(f32(0.1) - 0.1) * 1000.0
"#;
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "{}", r);
        assert_eq!(r["scene"]["camera"]["distance"], 5.0, "log2(128)=7 clamp→5: {}", r);
        assert!((r["scene"]["sky"]["time_of_day"].as_f64().unwrap() - 1.0).abs() < 1e-9,
            "atan2(1,1)=45° /45=1: {}", r);
    }

    #[test]
    fn v04_runtime_mutable_dict_and_string_key() {
        // 可变容器：persist cache = {} / cache["tile_3"] = lod / 动态 key 读取
        let src = r#"
func _update(dt):
    persist cache = {}
    cache["tile_3"] = 2
    var k = "tile_3"
    cache[k] = 5
    var read = cache[k]
    var n = len(cache)
"#;
        let r = vm::run_frames(src, 2, 0.1).unwrap();
        let vars = &r["trace"][1]["vars"];
        assert_eq!(vars["read"], 5.0, "动态 key 写入后读回 5: {}", vars);
        assert_eq!(vars["n"], 1.0, "同一 key 覆盖，字典长度 1: {}", vars);
    }

    #[test]
    fn v04_runtime_dynamic_string_concat() {
        // "chunk_" + str(i)：tile id 生成的核心，且不能把数字加法变字符串（回归守护）
        let src = r#"
func _update(dt):
    persist score = 0
    score = score + 1
    var id = "chunk_" + str(score)
    var id2 = "x" + str(floor(2.9))
"#;
        let r = vm::run_frames(src, 3, 0.1).unwrap();
        let vars = &r["trace"][2]["vars"];
        assert_eq!(vars["score"], 3.0, "数字加法必须仍是数字: {}", vars);
        assert_eq!(vars["id"], "chunk_3", "字符串拼接: {}", vars);
        assert_eq!(vars["id2"], "x2", "str(floor(2.9)): {}", vars);
    }

    #[test]
    fn v04_runtime_vector_math() {
        let src = r#"
func _update(dt):
    var a = Vector3(3, 0, 4)
    var b = Vector3(0, 0, 0)
    var l = length(a)
    var d = distance(a, b)
    var nm = normalize(Vector3(2, 0, 0))
    var dp = dot(a, b)
    var sum = a + Vector3(1, 2, 3)
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let vars = &r["trace"][0]["vars"];
        assert_eq!(vars["l"], 5.0, "length(3,0,4)=5: {}", vars);
        assert_eq!(vars["d"], 5.0, "distance: {}", vars);
        assert_eq!(vars["nm"][0], 1.0, "normalize(2,0,0)=(1,0,0): {}", vars);
        assert_eq!(vars["dp"], 0.0, "dot: {}", vars);
        assert_eq!(vars["sum"][2], 7.0, "向量加法: {}", vars);
    }

    #[test]
    fn vector_division_elementwise_and_divzero() {
        // 向量 / 标量、向量 / 向量、标量 / 向量都逐元素；压轴题不必再写 d * (1 / s)
        let src = r#"
func _update(dt):
    var d = Vector3(6, 4, 2)
    var e = Vector3(2, 2, 4)
    var by_scalar = d / 2
    var by_vec = d / e
    var scalar_by_vec = 12 / d
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let vars = &r["trace"][0]["vars"];
        assert_eq!(vars["by_scalar"][0], 3.0, "6/2: {}", vars);
        assert_eq!(vars["by_scalar"][2], 1.0, "2/2: {}", vars);
        assert_eq!(vars["by_vec"][0], 3.0, "6/2: {}", vars);
        assert_eq!(vars["by_vec"][2], 0.5, "2/4: {}", vars);
        assert_eq!(vars["scalar_by_vec"][0], 2.0, "12/6: {}", vars);
        assert_eq!(vars["scalar_by_vec"][2], 6.0, "12/2: {}", vars);

        // 除零带行号拒绝，不产生 inf/NaN 污染后续帧
        let bad = r#"
func _update(dt):
    var d = Vector3(6, 4, 2)
    var z = Vector3(1, 0, 3)
    var n = d / z
"#;
        let err = vm::run_frames(bad, 1, 0.1).unwrap_err();
        assert!(err.msg.contains("除数为零"), "{}", err.msg);
        assert!(err.line > 0, "除零错误要带行号");
    }

    #[test]
    fn typecheck_rejects_runtime_type_errors_at_compile_time() {
        // 编译期拦确定错配——不再让 AI 编译通过却在 VM 运行时炸
        let bad = [
            ("字符串乘", "var x = \"a\" * 2", "字符串不能参与算术"),
            ("字符串比较", "var x = \"a\" > 2", "字符串不能和数字比较"),
            ("向量取模", "var d = Vector3(6,4,2)\n    var x = d % 2", "向量不支持取模"),
            ("向量比较", "var a = Vector3(1,2,3)\n    var b = Vector3(4,5,6)\n    var x = a > b", "不能比较大小"),
            ("字典算术", "var d = {\"a\":1}\n    var x = d + 2", "字典不能参与算术"),
            ("数学函数收向量", "var v = Vector3(1,2,3)\n    var x = sin(v)", "参数必须是数字"),
        ];
        for (name, body, want) in bad {
            let src = format!("scene \"d\":\n    quality draft\nfunc _update(dt):\n    {}\n", body);
            let r = crate::compile_source(&src);
            assert_eq!(r["ok"], false, "{} 应编译期拒绝", name);
            assert_eq!(r["stage"], "typecheck", "{} 应停在类型检查: {}", name, r);
            assert!(r["error"].as_str().unwrap_or("").contains(want),
                    "{} 错误信息应含 '{}': {}", name, want, r);
            assert!(r["line"].as_u64().unwrap_or(0) > 0, "{} 要带行号", name);
        }

        // 合法写法不误伤：字符串拼接/相等、向量加法/除法、数字比较
        let good = [
            "var x = \"a\" + \"b\"",
            "var x = \"a\" == \"b\"",
            "var d = Vector3(1,2,3)\n    var x = d + Vector3(4,5,6)",
            "var d = Vector3(6,4,2)\n    var x = d / 2",
            "var x = 1 > 2",
        ];
        for body in good {
            let src = format!("scene \"d\":\n    quality draft\nfunc _update(dt):\n    {}\n", body);
            let r = crate::compile_source(&src);
            assert_eq!(r["ok"], true, "合法写法被误伤: {} → {}", body, r);
        }
    }

    #[test]
    fn typecheck_catches_second_tier_type_mismatches() {
        // 第二梯队：容器运算/比较、函数参数方向、类型注解、下标类型——
        // 全是编译期可确定、VM 必炸的错配（实测过）。
        let bad = [
            ("数组取模", "var a = [1,2,3]\n    var x = a % 2", "数组不支持取模"),
            ("数组比大小", "var a = [1,2,3]\n    var x = a > 2", "不能比较大小"),
            ("字典比大小", "var d = {\"a\":1}\n    var x = d > 2", "不能比较大小"),
            ("length收数字", "var x = length(3)", "参数必须是 Vector3"),
            ("length收字符串", "var s = \"abc\"\n    var x = length(s)", "参数必须是 Vector3"),
            ("sqrt收字符串", "var x = sqrt(\"a\")", "参数必须是数字"),
            ("注解不符-字符串", "var x: int = \"a\"", "类型注解不符"),
            ("注解不符-向量", "var x: int = Vector3(1,2,3)", "类型注解不符"),
            ("数组字符串下标", "var a = [1,2,3]\n    var x = a[\"a\"]", "数组下标必须是数字"),
            ("字符串下标", "var s = \"abc\"\n    var x = s[0]", "字符串不支持下标"),
        ];
        for (name, body, want) in bad {
            let src = format!("scene \"d\":\n    quality draft\nfunc _update(dt):\n    {}\n", body);
            let r = crate::compile_source(&src);
            assert_eq!(r["ok"], false, "{} 应编译期拒绝: {}", name, r);
            assert_eq!(r["stage"], "typecheck", "{} 应停在 typecheck: {}", name, r);
            assert!(r["error"].as_str().unwrap_or("").contains(want),
                    "{} 错误应含 '{}': {}", name, want, r);
        }

        // 合法写法零误伤：数组四则当向量、length 向量/字符串方法、
        // Float 接受整数、Vector3/Array 注解、数字下标、cloth 风格 length 差分
        let good = [
            "var a = [1,2,3]\n    var x = a * 2",
            "var a = [1,2,3]\n    var x = a / 2",
            "var s = \"abc\"\n    var x = s.length()",
            "var v = Vector3(1,2,3)\n    var x = length(v)",
            "var x: float = 1",
            "var x: Vector3 = Vector3(1,2,3)",
            "var x: Array = Vector3(1,2,3)",
            "var a = [1,2,3]\n    a[1] = 9",
            "var d = {\"a\":1}\n    var x = d[\"a\"]",
            "var a = Vector3(1,2,3)\n    var b = Vector3(4,5,6)\n    var x = length(a - b)",
        ];
        for body in good {
            let src = format!("scene \"d\":\n    quality draft\nfunc _update(dt):\n    {}\n", body);
            let r = crate::compile_source(&src);
            assert_eq!(r["ok"], true, "合法写法被误伤: {} → {}", body, r);
        }
    }

    #[test]
    fn typecheck_catches_builtin_arity_and_logic_operands() {
        // 内建函数参数个数：`sqrt()` / `sqrt(1,2)` / `pow(2)` / `clamp(2,0)`
        // 全是编译过运行才炸，AI 编译通过就误以为能跑。
        let bad = [
            ("sqrt 无参", "var x = sqrt()", "需要 1 个参数"),
            ("sqrt 两参", "var x = sqrt(1, 2)", "需要 1 个参数"),
            ("pow 一参", "var x = pow(2)", "需要 2 个参数"),
            ("clamp 两参", "var x = clamp(2, 0)", "需要 3 个参数"),
            ("length 无参", "var x = length()", "需要 1 个参数"),
            ("distance 一参", "var x = distance(Vector3(1,2,3))", "需要 2 个参数"),
            ("not 向量", "var a = Vector3(1,2,3)\n    var x = not a", "not 的操作数"),
            ("向量 and 数字", "var a = Vector3(1,2,3)\n    var x = a and 1", "and/or 的操作数"),
            ("字符串 or 数字", "var x = \"s\" or 1", "and/or 的操作数"),
        ];
        for (name, body, want) in bad {
            let src = format!("scene \"d\":\n    quality draft\nfunc _update(dt):\n    {}\n", body);
            let r = crate::compile_source(&src);
            assert_eq!(r["ok"], false, "{} 应编译期拒绝: {}", name, r);
            assert_eq!(r["stage"], "typecheck", "{} 应停在 typecheck: {}", name, r);
            assert!(r["error"].as_str().unwrap_or("").contains(want),
                    "{} 错误应含 '{}': {}", name, want, r);
        }

        // 合法写法零误伤：正确 arity、数字逻辑、用户顶层 func 遮蔽内建名
        let good = [
            "func _update(dt):\n    var x = sqrt(4)\n    var y = pow(2, 3)\n    var z = clamp(5, 0, 1)",
            "func _update(dt):\n    var x = not 3\n    var y = 1 and 2",
            "func sqrt(a, b):\n    return a + b\nfunc _update(dt):\n    persist r = sqrt(1, 2)",
            "func length(x):\n    return x\nfunc _update(dt):\n    persist r = length(3)",
        ];
        for body in good {
            let r = crate::compile_source(body);
            assert_eq!(r["ok"], true, "合法写法被误伤: {} → {}", body, r);
        }
    }

    #[test]
    fn array_bool_index_rejected_consistently() {
        // 读写下标语义统一：旧代码 a[flag]=9 能把 bool 当 1/0 写进去，
        // 但 a[flag] 读不出来——同样的下标写进去读不出，静默行为分裂。
        // 现在两条路径都拒绝，且错误明确"数组下标必须是数字"。
        let bad = [
            ("字面量写", "var a = [1,2,3]\n    a[true] = 9"),
            ("变量写", "var a = [1,2,3]\n    var flag = true\n    a[flag] = 9"),
            ("字面量读", "var a = [1,2,3]\n    var x = a[true]"),
            ("变量读", "var a = [1,2,3]\n    var flag = true\n    var x = a[flag]"),
            ("字符串写", "var a = [1,2,3]\n    a[\"x\"] = 9"),
        ];
        for (name, body) in bad {
            let src = format!("scene \"d\":\n    quality draft\nfunc _update(dt):\n    {}\n", body);
            let r = vm::run_frames(&src, 1, 0.1).unwrap_err();
            assert!(r.msg.contains("数组下标必须是数字"),
                    "{} 应明确拒绝 bool/字符串下标: {}", name, r.msg);
            assert!(r.line > 0, "{} 要带行号", name);
        }

        // 合法下标不受影响：数字、数字变量、算术、字典字符串 key
        let src = r#"
scene "d":
    quality draft
func _update(dt):
    var a = [1, 2, 3]
    a[1] = 9
    var i = 2
    a[i] = 7
    a[i + 0] = 8
    var d = {"k": 1}
    d["k"] = 5
    persist r1 = a[1]
    persist r2 = a[2]
    persist r3 = d["k"]
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let vars = &r["trace"][0]["vars"];
        assert_eq!(vars["r1"], 9.0, "数字下标写: {}", vars);
        assert_eq!(vars["r2"], 8.0, "变量/算术下标写: {}", vars);
        assert_eq!(vars["r3"], 5.0, "字典 key 写: {}", vars);
    }

    #[test]
    fn v04_stream_ledger_budget_and_trace() {
        // 虚拟流送账本：预算上限、拒绝计数、逐帧 trace 快照——评分器全靠这些断言
        let src = r#"
func _update(dt):
    stream_capacity(2)
    var a = stream_load("t0", 0, 1)
    var b = stream_load("t1", 1, 1)
    var c = stream_load("t2", 2, 1)   # 超预算 → 0 + rejects
    var dup = stream_load("t0", 0, 1) # 已常驻 → 0（不算拒绝）
    var res = stream_resident()
    var used = stream_used()
    var rej = stream_rejects()
    stream_unload("t1")
    var res2 = stream_resident()
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let vars = &r["trace"][0]["vars"];
        assert_eq!(vars["a"], 1.0);
        assert_eq!(vars["b"], 1.0);
        assert_eq!(vars["c"], 0.0, "超预算必须拒绝: {}", vars);
        assert_eq!(vars["dup"], 0.0, "重复加载不重复计数: {}", vars);
        assert_eq!(vars["res"], 2.0, "常驻上限 2: {}", vars);
        assert_eq!(vars["used"], 2.0);
        assert_eq!(vars["rej"], 1.0, "只有真超预算才计拒绝: {}", vars);
        assert_eq!(vars["res2"], 1.0, "卸载后常驻 1: {}", vars);
        // trace 自带 stream 快照，评分器无需依赖 AI 暴露变量
        assert_eq!(r["trace"][0]["stream"]["resident"], 1);
        assert_eq!(r["trace"][0]["stream"]["rejects"], 1.0);
    }

    #[test]
    fn v04_f32_exposes_precision_loss() {
        // 大坐标下 f32 量化误差 > 0；用原点重定位得到的小坐标误差极小
        let src = r#"
func _update(dt):
    var big = 6371000.3
    var small = 0.5
    var big_err = abs(big - f32(big))
    var small_err = abs(small - f32(small))
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let vars = &r["trace"][0]["vars"];
        assert!(vars["big_err"].as_f64().unwrap() > 0.1,
            "大坐标 f32 量化误差应明显: {}", vars);
        assert_eq!(vars["small_err"], 0.0, "小坐标精确: {}", vars);
    }

    #[test]
    fn v04_rejects_unknown_stream_function() {
        // 幻觉拦截：写错函数名不能静默通过
        let src = "func _update(dt):\n    var x = stream_laod(\"t0\", 0, 1)\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "未知 stream 函数必须报错: {:?}", r.ok());
        assert!(r.err().unwrap().msg.contains("stream_laod"));
    }

    // ============ v0.5 运行时用户函数 ============

    #[test]
    fn v05_user_functions_callable_in_update() {
        // v0.4 最痛的边界：辅助函数只在编译期内联，_update 里想用 lod_for() 只能手写内联。
        // v0.5：prepare 收集纯表达式函数，在 _update AST 层替换参数后内联。
        let src = r#"
func _update(dt):
    persist d = 0.0
    d = d + dt * 10
    var lod = lod_for(d)
    var k = tile_id(2, 3)

func lod_for(dist):
    return clamp(floor(log2(max(dist, 1) / 4)), 0, 5)

func tile_id(x, y):
    return "chunk_" + str(x) + "_" + str(y)
"#;
        let r = vm::run_frames(src, 3, 0.5).unwrap();
        let vars = &r["trace"][2]["vars"];
        assert_eq!(vars["k"], "chunk_2_3", "字符串拼接函数: {}", vars);
        // d: 5 → 10 → 15，log2(15/4)=1.9 → floor=1 → clamp=1
        assert_eq!(vars["lod"], 1.0, "lod_for(15) 应=1: {}", vars);
    }

    #[test]
    fn v05_nested_user_function_calls() {
        let src = r#"
func _update(dt):
    var v = outer(3)
func outer(x):
    return inner(x) * 2
func inner(y):
    return y + 1
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["v"], 8.0, "outer(3)=(3+1)*2=8");
    }

    #[test]
    fn v05_rejects_non_pure_user_function() {
        // 负向：带副作用/多语句的函数在 VM 里不能内联——明确报错，不静默展开成错的
        let src = r#"
func _update(dt):
    var v = bad(3)
func bad(x):
    var y = x + 1
    return y
"#;
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "非纯表达式函数必须拒绝: {:?}", r.ok());
        let e = r.err().unwrap();
        assert!(e.msg.contains("不是纯表达式函数"), "{}", e.msg);
    }

    #[test]
    fn v05_old_inline_expressions_still_work() {
        // 回归守护：v0.4 的内联写法（不用用户函数）必须继续工作
        let src = r#"
func _update(dt):
    var lod = clamp(floor(log2(max(15, 1) / 4)), 0, 5)
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["lod"], 1.0);
    }

    // ============ v0.6 语法扩充 ============

    #[test]
    fn v06_compound_assignment() {
        let src = r#"
func _update(dt):
    persist score = 1
    score += 2
    score *= 3
    score -= 1
    var out = score
"#;
        let r = vm::run_frames(src, 2, 0.1).unwrap();
        // (1+2)*3-1 = 8，第二帧从 8 开始 → (8+2)*3-1 = 29
        assert_eq!(r["trace"][0]["vars"]["out"], 8.0, "{}", r["trace"][0]["vars"]);
        assert_eq!(r["trace"][1]["vars"]["out"], 29.0, "跨帧 persist 仍生效: {}", r["trace"][1]["vars"]);
    }

    #[test]
    fn v06_break_and_continue() {
        let src = r#"
func _update(dt):
    var total = 0
    for i in range(1, 6):
        if i == 2:
            continue
        if i >= 5:
            break
        total += i
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        // 1,2(skip),3,4,5(break) → 1+3+4=8
        assert_eq!(r["trace"][0]["vars"]["total"], 8.0, "break/continue: {}", r["trace"][0]["vars"]);
    }

    #[test]
    fn v06_break_in_while() {
        let src = r#"
func _update(dt):
    var n = 0
    var acc = 0
    while n < 100:
        n += 1
        if n == 4:
            break
        acc += n
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["acc"], 6.0, "while break: 1+2+3=6");
    }

    #[test]
    fn v06_rejects_naked_break() {
        // 负向：break 不在循环里必须报错，不能静默当 no-op
        let src = "func _update(dt):\n    break\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "裸 break 必须报错: {:?}", r.ok());
        assert!(r.err().unwrap().msg.contains("不在循环里"));
    }

    #[test]
    fn v06_range_step() {
        let src = r#"
func _update(dt):
    var a = 0
    for i in range(0, 10, 3):
        a += i
    var b = 0
    for j in range(5, 0, -2):
        b += j
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let vars = &r["trace"][0]["vars"];
        assert_eq!(vars["a"], 18.0, "0+3+6+9=18: {}", vars);
        assert_eq!(vars["b"], 9.0, "range(5,0,-2)=5,3,1 → 9: {}", vars);
    }

    #[test]
    fn v06_container_methods() {
        let src = r#"
func _update(dt):
    var arr = []
    arr.append(10)
    arr.append(20)
    arr.append(30)
    arr.erase(0)
    var l1 = len(arr)
    arr.pop_back()
    var l2 = len(arr)
    var d = {"a": 1, "b": 2}
    d.erase("a")
    var dl = len(d)
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let vars = &r["trace"][0]["vars"];
        assert_eq!(vars["l1"], 2.0, "erase 后 2 个: {}", vars);
        assert_eq!(vars["l2"], 1.0, "pop_back 后 1 个: {}", vars);
        assert_eq!(vars["dl"], 1.0, "字典 erase 后 1 个: {}", vars);
    }

    #[test]
    fn v06_rejects_unknown_container_method() {
        // v0.9 起 sort 变成合法原地方法，改用真正未知的方法 shuffle 作负向
        let src = "func _update(dt):\n    var arr = []\n    arr.shuffle()\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "未知容器方法必须报错: {:?}", r.ok());
        assert!(r.err().unwrap().msg.contains("没有方法"));
    }

    // ============ v0.7 表达式层 ============

    #[test]
    fn v07_short_circuit_and_or() {
        // 语义正确性：has(d,k) and d[k] > 0 在 key 不存在时不能崩（短路）
        let src = r#"
func _update(dt):
    var d = {"a": 1}
    var s1 = has(d, "z") and d["z"] > 0
    var s2 = not has(d, "z") or d["z"] > 0
    var s3 = has(d, "a") and d["a"] > 0
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["s1"], false, "key 不存在，短路后不碰 d[z]: {}", v);
        assert_eq!(v["s2"], true, "not has 为真，or 短路: {}", v);
        assert_eq!(v["s3"], true, "key 存在且 >0: {}", v);
    }

    #[test]
    fn v07_in_operator() {
        let src = r#"
func _update(dt):
    var d = {"a": 1}
    var arr = [10, 20]
    var i1 = "a" in d
    var i2 = 10 in arr
    var i3 = "ell" in "hello"
    var i4 = "z" in d
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["i1"], true); assert_eq!(v["i2"], true);
        assert_eq!(v["i3"], true); assert_eq!(v["i4"], false);
    }

    #[test]
    fn v07_ternary_lazy() {
        // 惰性：cond 假时不求值 then 分支（否则 d["z"] 会崩）
        let src = r#"
func _update(dt):
    var d = {"a": 1}
    var t1 = 1 if has(d, "a") else 2
    var t2 = 9 if has(d, "z") else d["a"]
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["t1"], 1.0, "cond 真取 then: {}", v);
        assert_eq!(v["t2"], 1.0, "cond 假取 else（then 里的 d[z] 没被求值）: {}", v);
    }

    #[test]
    fn v07_string_methods() {
        let src = r#"
func _update(dt):
    var s = "hello"
    var l = s.length()
    var sub = s.substr(1, 3)
    var f = s.find("ll")
    var c = s.contains("ell")
    var u = s.upper()
    var parts = "a,b,c".split(",")
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["l"], 5.0); assert_eq!(v["sub"], "ell");
        assert_eq!(v["f"], 2.0); assert_eq!(v["c"], true);
        assert_eq!(v["u"], "HELLO");
    }

    #[test]
    fn v07_array_and_dict_methods() {
        let src = r#"
func _update(dt):
    var arr = [1, 2, 3]
    var sm = arr.sum()
    var mx = arr.max()
    var d = {"a": 1}
    var missing = d.get("z", 99)
    var present = d.get("a", 99)
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["sm"], 6.0); assert_eq!(v["mx"], 3.0);
        assert_eq!(v["missing"], 99.0, "get 默认值: {}", v);
        assert_eq!(v["present"], 1.0);
    }

    #[test]
    fn v07_rejects_unknown_method() {
        let src = "func _update(dt):\n    var s = \"hi\"\n    var x = s.nope()\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "未知方法必须报错: {:?}", r.ok());
        assert!(r.err().unwrap().msg.contains("没有方法"));
    }

    // ============ v0.8 GDScript 对齐 ============

    #[test]
    fn v08_foreach_array_and_dict() {
        let src = r#"
func _update(dt):
    var arr = [10, 20, 30]
    var sum = 0
    for x in arr:
        sum += x
    var d = {"a": 1, "b": 2, "c": 3}
    var ks = ""
    for k in d:
        ks = ks + k
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["sum"], 60.0, "for x in arr: {}", v);
        // 字典 key 顺序按插入序（serde_json Map 默认 BTreeMap 排序）
        assert_eq!(v["ks"], "abc", "for k in dict: {}", v);
    }

    #[test]
    fn v08_match_with_wildcard_and_multipattern() {
        let src = r#"
func _update(dt):
    var state = 2
    var label = ""
    match state:
        1:
            label = "one"
        2, 3:
            label = "two-three"
        _:
            label = "other"
    var other = 99
    var lab2 = ""
    match other:
        1:
            lab2 = "one"
        _:
            lab2 = "fallback"
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["label"], "two-three", "多模式匹配: {}", v);
        assert_eq!(v["lab2"], "fallback", "wildcard 兜底: {}", v);
    }

    #[test]
    fn v08_const_and_assert() {
        let src = r#"
func _update(dt):
    const MAX = 5
    var x = 3
    assert(x <= MAX)
    var out = MAX
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["out"], 5.0);
    }

    #[test]
    fn v08_assert_failure_has_line_number() {
        let src = "func _update(dt):\n    var x = 1\n    assert(x == 2)\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "assert 假必须报错: {:?}", r.ok());
        let e = r.err().unwrap();
        assert_eq!(e.line, 3, "assert 要带真实行号: {:?}", e);
        assert!(e.msg.contains("assert"));
    }

    #[test]
    fn v08_print_goes_to_trace() {
        let src = r#"
func _update(dt):
    var x = 7
    print("value", x)
"#;
        let r = vm::run_frames(src, 2, 0.1).unwrap();
        assert_eq!(r["trace"][0]["prints"][0], "value 7", "print 进 trace: {}", r["trace"][0]);
    }

    #[test]
    fn v08_toplevel_const_visible_in_vm() {
        // GDScript const 是类成员（顶层），VM 里必须可见——考生实测踩到
        let src = "const MAX = 10\nfunc _update(dt):\n    var x = MAX\n";
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["x"], 10.0, "顶层 const 在 _update 可见: {}", r["trace"][0]);
    }

    #[test]
    fn v08_foreach_break() {
        let src = r#"
func _update(dt):
    var arr = [1, 2, 3, 4, 5]
    var acc = 0
    for x in arr:
        if x >= 4:
            break
        acc += x
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["acc"], 6.0, "1+2+3=6: {}", r["trace"][0]["vars"]);
    }

    // ============ v0.9 运算符 / 函数 / 事件 ============

    #[test]
    fn v09_power_and_bitwise() {
        let src = r#"
func _update(dt):
    var p = 2 ** 10
    var pr = 2 ** 3 ** 2
    var a = 12 & 10
    var o = 12 | 10
    var x = 12 ^ 10
    var s = 1 << 4
    var r = 256 >> 3
    var n = ~5
    var f = 0
    f |= 4
    f |= 8
    f &= 12
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["p"], 1024.0, "2^10: {}", v);
        assert_eq!(v["pr"], 512.0, "2^(3^2): {}", v);
        assert_eq!(v["a"], 8.0); assert_eq!(v["o"], 14.0); assert_eq!(v["x"], 6.0);
        assert_eq!(v["s"], 16.0); assert_eq!(v["r"], 32.0); assert_eq!(v["n"], -6.0);
        assert_eq!(v["f"], 12.0, "复合位赋值: {}", v);
    }

    #[test]
    fn v09_type_annotations_ignored() {
        let src = r#"
func _update(dt):
    var count: int = 3
    var tags: Array[int] = [1, 2]
    var ratio: float = 0.5
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["count"], 3.0); assert_eq!(v["ratio"], 0.5);
        assert_eq!(v["tags"][1], 2.0, "类型注解被忽略但值正确: {}", v);
    }

    #[test]
    fn v09_default_params() {
        let src = r#"
func _update(dt):
    var a = scale(5)
    var b = scale(5, 3)
    var c = greet("tile")
func scale(x, factor=2):
    return x * factor
func greet(name, prefix="c_"):
    return prefix + name
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["a"], 10.0, "scale(5)=10: {}", v);
        assert_eq!(v["b"], 15.0, "scale(5,3)=15: {}", v);
        assert_eq!(v["c"], "c_tile", "greet 默认前缀: {}", v);
    }

    #[test]
    fn v09_match_when_guard() {
        let src = r#"
func _update(dt):
    persist energy = 0
    energy += 3
    var state = 5
    var action = "none"
    match state:
        5 when energy > 10:
            action = "big"
        5:
            action = "small"
        _:
            action = "other"
"#;
        let r = vm::run_frames(src, 4, 0.1).unwrap();
        let actions: Vec<&str> = r["trace"].as_array().unwrap().iter()
            .map(|t| t["vars"]["action"].as_str().unwrap()).collect();
        assert_eq!(actions, vec!["small", "small", "small", "big"],
            "energy 3/6/9/12 → small/small/small/big: {:?}", actions);
    }

    #[test]
    fn v09_string_and_array_methods() {
        let src = r#"
func _update(dt):
    var s = "Hello,World"
    var rp = s.replace("o", "0")
    var bw = s.begins_with("He")
    var ew = s.ends_with("rld")
    var jn = ",".join(["a", "b"])
    var arr = [3, 1, 2, 1]
    var fd = arr.find(2)
    var ct = arr.count(1)
    var sd = arr.sorted()
    arr.sort()
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["rp"], "Hell0,W0rld");
        assert_eq!(v["bw"], true); assert_eq!(v["ew"], true);
        assert_eq!(v["jn"], "a,b");
        assert_eq!(v["fd"], 2.0); assert_eq!(v["ct"], 2.0);
        assert_eq!(v["sd"][0], 1.0); assert_eq!(v["sd"][3], 3.0);
        assert_eq!(v["arr"][0], 1.0, "原地 sort: {}", v);
    }

    #[test]
    fn v09_events_and_timers() {
        let src = r#"
signal damage
func _update(dt):
    persist fired = 0
    if after(0.5) and fired == 0:
        emit("damage", 10)
        fired = 1
    if frame == 1:
        timer("burst", 0.3)
    var done = timer_done("burst")
    var dc = emit_count("damage")
    var sig = 0
    if dc > 0:
        sig = sig_damage
"#;
        let r = vm::run_frames(src, 8, 0.1).unwrap();
        let ts = r["trace"].as_array().unwrap();
        // f5: time=0.5 → after 触发 damage
        assert_eq!(ts[4]["vars"]["dc"], 1.0, "after 触发一次: {}", ts[4]["vars"]);
        assert_eq!(ts[4]["vars"]["sig"], 10.0, "payload 写进 sig_damage: {}", ts[4]["vars"]);
        assert_eq!(ts[4]["events"][0]["event"], "damage", "事件进 trace: {}", ts[4]);
        assert_eq!(ts[4]["vars"]["done"], true, "timer 到期: {}", ts[4]["vars"]);
    }

    #[test]
    fn v09_rejects_undeclared_emit() {
        let src = "func _update(dt):\n    emit(\"ghost\", 1)\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "未声明事件必须报错: {:?}", r.ok());
        assert!(r.err().unwrap().msg.contains("未声明"));
    }

    #[test]
    fn v09_rejects_negative_every() {
        let src = "func _update(dt):\n    var x = every(0)\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "every(0) 必须报错: {:?}", r.ok());
        assert!(r.err().unwrap().msg.contains("必须 > 0"));
    }

    // ============ v1.0 类型系统 + 错误恢复 ============

    #[test]
    fn v10_type_annotations_valid() {
        let src = r#"
func _update(dt):
    var count: int = 42
    var ratio: float = 0.5
    var name: String = "tile"
    var tags: Array = [1, 2]
    var cfg: Dictionary = {"a": 1}
    var ok: bool = true
    var pos: Vector3 = Vector3(1, 2, 3)
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let v = &r["trace"][0]["vars"];
        assert_eq!(v["count"], 42.0); assert_eq!(v["ratio"], 0.5);
        assert_eq!(v["name"], "tile"); assert_eq!(v["tags"][1], 2.0);
        assert_eq!(v["cfg"]["a"], 1.0); assert_eq!(v["ok"], true);
        assert_eq!(v["pos"][2], 3.0, "全部合法类型通过: {}", v);
    }

    #[test]
    fn v10_type_float_accepts_int() {
        // Float 向上兼容整数（GDScript：int 可赋给 float）
        let src = "func _update(dt):\n    var x: float = 5\n";
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["x"], 5.0);
    }

    #[test]
    fn v10_type_mismatch_rejected() {
        let src = "func _update(dt):\n    var bad: int = \"oops\"\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err());
        let e = r.err().unwrap();
        // 类型不符现在可能在编译期 typecheck 就被拦（更早、更明确），
        // 也可能在 VM check_type 拦——两条路径都要含期望类型 + 实际类型 + 行号。
        assert!(e.msg.contains("Int") || e.msg.contains("int"), "错误信息含期望类型: {}", e.msg);
        assert!(e.msg.contains("字符串"), "错误信息含实际类型: {}", e.msg);
        assert_eq!(e.line, 2, "错误带真实行号");
    }

    #[test]
    fn v10_int_rejects_fraction() {
        let src = "func _update(dt):\n    var x: int = 1.5\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "int 不能接受小数: {:?}", r.ok());
        assert!(r.err().unwrap().msg.contains("float"));
    }

    #[test]
    fn v10_try_catches_type_error() {
        let src = r#"
func _update(dt):
    var caught = "none"
    try:
        var bad: int = "oops"
        caught = "no_error"
    except as e:
        caught = e
    var em = errmsg
    var el = errline
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        let t = &r["trace"][0];
        let v = &t["vars"];
        assert_eq!(v["caught"], v["em"], "except 绑定 = errmsg: {}", v);
        assert_eq!(v["el"], 5.0, "errline 指向出错行: {}", v);
        assert!(v["caught"].as_str().unwrap().contains("Int"));
        assert_eq!(t["errors"].as_array().unwrap().len(), 1, "错误进 trace.errors: {}", t);
        assert_eq!(t["errors"][0]["line"], 5.0);
    }

    #[test]
    fn v10_try_catches_runtime_error_and_continues() {
        // try 捕获除零/读不到变量后，后续代码继续执行
        let src = r#"
func _update(dt):
    persist survived = 0
    try:
        var x = undefined_var
    except:
        survived += 1
    survived += 1
"#;
        let r = vm::run_frames(src, 2, 0.1).unwrap();
        let survived: Vec<f64> = r["trace"].as_array().unwrap().iter()
            .map(|t| t["vars"]["survived"].as_f64().unwrap()).collect();
        assert_eq!(survived, vec![2.0, 4.0], "每帧 survived +2: {:?}", survived);
    }

    #[test]
    fn v10_uncaught_error_still_terminates() {
        // 压幻觉：没有被 try 包住的错误仍然终止整帧
        let src = r#"
func _update(dt):
    var x = 1
    var bad: int = "oops"
    var y = 2
"#;
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "未捕获错误必须终止: {:?}", r.ok());
    }

    #[test]
    fn v10_try_requires_except() {
        // 编译期：try 后必须有 except
        let src = "func _update(dt):\n    try:\n        var x = 1\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert!(r["error"].as_str().unwrap().contains("except"));
    }

    #[test]
    fn v10_try_block_inlines_user_function() {
        // 回归守护：try 块里的用户函数必须被内联（v0.9 踩过 Match/ForEach 的坑）
        let src = r#"
func _update(dt):
    var v = 0
    try:
        v = boost(5)
    except:
        v = -1
func boost(x, factor=2):
    return x * factor
"#;
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["trace"][0]["vars"]["v"], 10.0, "try 块内用户函数内联: {}", r["trace"][0]["vars"]);
    }

    // ============ v1.2 运行时自由相机 ============

    #[test]
    fn v12_runtime_camera_position_look_at() {
        let src = r#"
func _update(dt):
    persist t = 0
    t += dt
    camera.position = Vector3(0, 4 + t, 20 - t)
    camera.look_at = Vector3(0, 9, -10)
    camera.fov = 68
    camera.far = 3000
"#;
        let r = vm::run_frames(src, 3, 0.1).unwrap();
        let s = &r["scene"];
        let p = s["camera"]["position"].as_array().unwrap();
        let la = s["camera"]["look_at"].as_array().unwrap();
        assert_eq!(p[0], 0.0);
        assert!((p[1].as_f64().unwrap() - 4.3).abs() < 1e-6, "y=4+0.3: {}", p[1]);
        assert!((p[2].as_f64().unwrap() - 19.7).abs() < 1e-6, "z=20-0.3: {}", p[2]);
        assert_eq!(la[1], 9.0);
        assert_eq!(s["camera"]["fov"], 68.0);
        assert_eq!(s["camera"]["far"], 3000.0, "camera.far 白名单: {}", s["camera"]);
    }

    #[test]
    fn v12_add_model_scale() {
        // scale 是真缩放（target_height 只用于编译期取景，渲染器不认）
        let src = "func _ready():\n    var m = add_model(\"m\", \"cube.glb\", scale=12)\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "add_model scale 应合法: {}", r);
        let ent = &r["scene"]["entities"][0];
        assert_eq!(ent["scale"][0], 12.0, "scale 写进实体: {}", ent);
    }

    #[test]
    fn v12_rejects_unknown_camera_prop() {
        // 编译期（_ready）严格校验白名单；v1.3 起运行时也校验（见 v13_* 测试）
        let src = "func _ready():\n    camera.nope = 1\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false);
        assert!(r["error"].as_str().unwrap().contains("没有属性"));
    }

    // ===== v1.3：运行时赋值压幻觉（全局对象 + 实体属性）=====

    #[test]
    fn v13_runtime_rejects_unknown_global_prop() {
        let src = "func _update(dt):\n    camera.nope = 1\n";
        let r = vm::run_frames(src, 1, 0.1);
        assert!(r.is_err(), "运行时编造属性必须报错: {:?}", r.ok());
        let e = r.err().unwrap();
        assert!(e.msg.contains("没有属性 'nope'"), "错误信息: {}", e.msg);
        assert!(e.next.contains("你是不是想写"), "要给拼写建议: {}", e.next);
    }

    #[test]
    fn v13_runtime_typo_suggests_correct_prop() {
        let src = "func _update(dt):\n    fog.densit = 0.01\n";
        let e = vm::run_frames(src, 1, 0.1).err().unwrap();
        assert!(e.msg.contains("fog 没有属性 'densit'"), "{}", e.msg);
        assert!(e.next.contains("fog.density"), "拼写建议要指向真属性: {}", e.next);
    }

    #[test]
    fn v13_runtime_rejects_unknown_entity_prop() {
        let src = "scene \"e\":\n    subject cube\n    quality draft\n\
func _ready():\n    add_entity(\"p\", \"cube\", Vector3(0,0,0))\n\
func _update(dt):\n    p.positon.x = 3\n";
        let e = vm::run_frames(src, 1, 0.1).err().unwrap();
        assert!(e.msg.contains("没有属性 'positon'"), "{}", e.msg);
        assert!(e.next.contains("p.position"), "拼写建议: {}", e.next);
    }

    #[test]
    fn v13_runtime_rejects_unknown_axis() {
        let src = "scene \"e\":\n    subject cube\n    quality draft\n\
func _ready():\n    add_entity(\"p\", \"cube\", Vector3(0,0,0))\n\
func _update(dt):\n    p.position.w = 3\n";
        let e = vm::run_frames(src, 1, 0.1).err().unwrap();
        assert!(e.msg.contains("没有轴 'w'"), "{}", e.msg);
        assert!(e.next.contains("x / y / z"), "可写轴建议: {}", e.next);
    }

    #[test]
    fn v13_runtime_valid_assignments_still_work() {
        let src = "scene \"e\":\n    subject cube\n    quality draft\n\
func _ready():\n    add_entity(\"p\", \"cube\", Vector3(0,0,0))\n\
func _update(dt):\n    camera.fov = 72\n    fog.density = 0.02\n    post.exposure = 1.4\n    p.position.x = 3\n    p.position.z = 5\n";
        let r = vm::run_frames(src, 1, 0.1).unwrap();
        assert_eq!(r["scene"]["camera"]["fov"], 72.0);
        assert_eq!(r["scene"]["fog"]["density"], 0.02);
        assert_eq!(r["scene"]["post"]["exposure"], 1.4);
        let ent = &r["scene"]["entities"][0];
        assert_eq!(ent["position"][0], 3.0, "合法轴写入: {}", ent);
        assert_eq!(ent["position"][2], 5.0, "合法轴写入: {}", ent);
    }

    // ===== v1.9：方法签名可发现性 + add_light 关键字参数 =====

    #[test]
    fn v19_capabilities_exposes_method_signatures() {
        let c = super::codegen::capabilities();
        assert!(c.get("method_signatures").is_some(), "能力清单要暴露方法签名");
        let sigs = &c["method_signatures"];
        let al = &sigs["add_light"];
        assert!(al["args"].as_array().unwrap().len() >= 4);
        assert!(al["note"].as_str().unwrap().contains("radius"), "要提示易混参数顺序");
        assert!(c.get("methods").is_some(), "旧 methods 数组保留向后兼容");
    }

    #[test]
    fn v19_add_light_keyword_args_order_independent() {
        let src = "scene \"lt\":\n    subject cube\n    quality draft\n\
func _ready():\n    add_light(Vector3(0,5,0), Vector3(1,1,1), intensity=9.9, radius=3.2)\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], true, "关键字参数倒序应合法: {}", r);
        let l = &r["scene"]["lights"][0];
        assert_eq!(l["radius"], 3.2, "radius 不受参数顺序影响: {}", l);
        assert_eq!(l["intensity"], 9.9, "intensity 不受参数顺序影响: {}", l);
    }

    #[test]
    fn v19_add_light_positional_still_works() {
        let src = "scene \"lt\":\n    subject cube\n    quality draft\n\
func _ready():\n    add_light(Vector3(0,5,0), Vector3(1,1,1), 3.2, 9.9)\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], true);
        let l = &r["scene"]["lights"][0];
        assert_eq!(l["radius"], 3.2);
        assert_eq!(l["intensity"], 9.9);
    }

    #[test]
    fn v19_add_light_rejects_typo_keyword() {
        let src = "scene \"lt\":\n    subject cube\n    quality draft\n\
func _ready():\n    add_light(Vector3(0,5,0), Vector3(1,1,1), intesity=9.9)\n";
        let r = compile_source(src);
        assert_eq!(r["ok"], false, "拼错关键字必须报错: {}", r);
        assert!(r["error"].as_str().unwrap().contains("不认识参数"));
    }

    // v1.4 协程：yield_wait 真正挂起函数体，到期后从下一行恢复
    #[test]
    fn vm_yield_wait_suspends_and_resumes() {
        let src = r#"
scene "yield":
    mood day
func _update(dt):
    print("A")
    yield_wait(1.0)
    print("B")
"#;
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.expect("应有 _update body");
        let mut rt = vm::Runtime::new(scene);
        // 0.1s/帧：yield 在第 1 帧(t=0.1)执行，到期 t=1.1（第 11 帧）
        for _ in 0..10 { rt.step(&body, 0.1).unwrap(); }
        assert_eq!(rt.prints.iter().filter(|p| *p == "A").count(), 1, "A 只执行一次");
        assert_eq!(rt.prints.iter().filter(|p| *p == "B").count(), 0, "挂起期间不应有 B");
        // 第 11 帧 t≈1.1 到期：从 yield 下一句恢复，打印 B
        rt.step(&body, 0.1).unwrap();
        assert_eq!(rt.prints.iter().filter(|p| *p == "B").count(), 1,
                   "到期后应恢复执行 B; prints={:?}; time={}", rt.prints, rt.time);
        // 后续帧不再重跑 A/B（协程已结束）
        for _ in 0..3 { rt.step(&body, 0.1).unwrap(); }
        assert_eq!(rt.prints.len(), 2, "协程结束后不应重复打印: {:?}", rt.prints);
    }

    #[test]
    fn vm_yield_wait_zero_resumes_next_frame() {
        let src = r#"
scene "yield0":
    mood day
func _update(dt):
    print("X")
    yield_wait(0)
    print("Y")
"#;
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.expect("应有 _update body");
        let mut rt = vm::Runtime::new(scene);
        rt.step(&body, 0.1).unwrap();
        assert_eq!(rt.prints, vec!["X"], "yield_wait(0) 当帧也应挂起");
        rt.step(&body, 0.1).unwrap();
        assert_eq!(rt.prints, vec!["X", "Y"], "下一帧恢复");
    }

    #[test]
    fn vm_yield_wait_rejects_negative() {
        let src = r#"
scene "yieldneg":
    mood day
func _update(dt):
    yield_wait(-1.0)
"#;
        let (scene, body) = vm::prepare(src).unwrap();
        let body = body.expect("应有 _update body");
        let mut rt = vm::Runtime::new(scene);
        let err = rt.step(&body, 0.1).unwrap_err();
        assert!(err.msg.contains("不能为负"), "负秒数应报错: {}", err.msg);
    }
}
