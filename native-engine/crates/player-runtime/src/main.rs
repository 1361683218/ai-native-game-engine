//! P1 玩家端瘦运行时 —— 只做两件事：验胶囊、跑 AGX VM。
//!
//! 双峰架构的游玩峰：不链接 Studio / LLM / MCP / 网络 / 渲染器。
//! 依赖只有 engine-agx（VM + 编译器）、serde_json、sha2。
//! 长驻语义：每帧回收日志，暴露资源签名，防止 prints/events/errors 单调增长。

use engine_agx::vm::{self, Runtime};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::env;
use std::fs;
use std::process;

const SCHEMA: &str = "agx-capsule/1";
const ENGINE_VERSION: &str = "v8.0";

#[derive(Clone, Debug)]
struct Profile {
    dialects: Vec<String>,
    tiers: Vec<String>,
}

impl Default for Profile {
    fn default() -> Self {
        Self {
            dialects: vec!["compatible".into(), "agx-native".into()],
            tiers: vec!["core".into(), "extended".into()],
        }
    }
}

impl Profile {
    fn from_value(v: Option<&Value>) -> Self {
        let mut p = Self::default();
        let Some(v) = v else { return p; };
        if let Some(arr) = v.get("supported_dialects").and_then(Value::as_array) {
            let got: Vec<String> = arr.iter().filter_map(|x| x.as_str().map(str::to_string)).collect();
            if !got.is_empty() { p.dialects = got; }
        }
        if let Some(arr) = v.get("supported_tiers").and_then(Value::as_array) {
            let got: Vec<String> = arr.iter().filter_map(|x| x.as_str().map(str::to_string)).collect();
            if !got.is_empty() { p.tiers = got; }
        }
        p
    }

    fn to_json(&self) -> Value {
        json!({"supported_dialects": self.dialects, "supported_tiers": self.tiers})
    }
}

fn sha256_hex(s: &str) -> String {
    format!("{:x}", Sha256::digest(s.as_bytes()))
}

/// serde_json::Map 默认是 BTreeMap —— 序列化即按键排序，和 Python canonical(json) 一致。
fn canonical(v: &Value) -> String {
    serde_json::to_string(v).unwrap_or_default()
}

fn digest_of(capsule: &Value) -> String {
    let mut obj = capsule.clone();
    if let Some(m) = obj.as_object_mut() { m.remove("digest"); }
    sha256_hex(&canonical(&obj))
}

/// 胶囊加载前的门禁：字节完整性 + 血缘 + 行为证书 + 方言/能力层协商。
/// 和 tools/capsule.py::verify 同规则；这里不 spawn Python，玩家端不依赖创作工具链。
fn verify_capsule(capsule: &Value, profile: &Profile,
                  check_capabilities: bool) -> Result<Value, Vec<String>> {
    let mut errors = Vec::new();

    if capsule.get("schema").and_then(Value::as_str) != Some(SCHEMA) {
        errors.push(format!("schema 必须为 {}", SCHEMA));
    }

    let stored = capsule.get("digest").and_then(Value::as_str).unwrap_or("");
    if stored.is_empty() {
        errors.push("缺 digest".into());
    } else {
        let recomputed = digest_of(capsule);
        if recomputed != stored {
            errors.push(format!("胶囊摘要不符：存 {} 算 {}", &stored[..12.min(stored.len())],
                                &recomputed[..12]));
        }
    }

    let source = capsule.get("source").and_then(Value::as_str).unwrap_or("");
    let source_digest = sha256_hex(source);
    let lineage_edges = capsule.get("lineage").and_then(|v| v.get("edges")).and_then(Value::as_object);
    if lineage_edges.map(|m| m.contains_key(&source_digest)).unwrap_or(false) == false {
        errors.push("血缘 DAG 没有指向本胶囊源码 digest 的边".into());
    }

    let cert = capsule.get("certificate");
    if !cert.and_then(|c| c.get("verified")).and_then(Value::as_bool).unwrap_or(false) {
        errors.push("行为证书未通过验证".into());
    }
    if let Some(short) = cert.and_then(|c| c.get("source_sha12")).and_then(Value::as_str) {
        let own = &source_digest[..12];
        if short != own {
            errors.push("行为证书的 source_sha12 与源码不符".into());
        }
    }

    let lock = capsule.get("version_lock");
    if check_capabilities {
        if lock.and_then(|v| v.get("engine_version")).and_then(Value::as_str) != Some(ENGINE_VERSION) {
            errors.push(format!("引擎版本不符：胶囊需要 {:?}，玩家端是 {}",
                lock.and_then(|v| v.get("engine_version")), ENGINE_VERSION));
        }
        let want = lock.and_then(|v| v.get("capabilities_sha256")).and_then(Value::as_str).unwrap_or("");
        let have = sha256_hex(&canonical(&engine_agx::capabilities()));
        if want != have {
            errors.push("引擎能力清单不符，拒收（兼容=验证，不做兼容层）".into());
        }
    }

    // 旧胶囊缺语言字段 → compatible/core，零回归；不满足画像直接拒收，不静默降级。
    let dialect = lock.and_then(|v| v.get("dialect")).and_then(Value::as_str)
        .unwrap_or("compatible").to_string();
    let tier = lock.and_then(|v| v.get("capability_tier")).and_then(Value::as_str)
        .unwrap_or("core").to_string();
    if !profile.dialects.contains(&dialect) {
        errors.push(format!("玩家端不支持方言 {}（胶囊需要），拒收", dialect));
    }
    if !profile.tiers.contains(&tier) {
        errors.push(format!("玩家端不支持能力层 {}（胶囊需要），拒收", tier));
    }

    if !errors.is_empty() { return Err(errors); }

    Ok(json!({
        "dialect": dialect,
        "capability_tier": tier,
        "player": profile.to_json(),
    }))
}

/// 长驻运行：每帧 step 后回收日志，输出首/尾资源签名供验收。
fn run_capsule(source: &str, frames: usize, dt: f64,
               with_trace: bool) -> Result<Value, String> {
    let (scene, body) = vm::prepare(source)
        .map_err(|e| format!("line {}: {}", e.line, e.msg))?;
    let mut rt = Runtime::new(scene);
    let first = rt.resource_signature();
    let mut trace = Vec::new();

    if let Some(body) = body {
        for _ in 0..frames {
            rt.step(&body, dt).map_err(|e| format!("line {}: {}", e.line, e.msg))?;
            if with_trace {
                trace.push(json!({
                    "frame": rt.frame,
                    "time": rt.time,
                    "vars": rt.vars,
                    "resource": rt.resource_signature(),
                    "stream": rt.ledger.snapshot(),
                }));
            }
            // 玩家端是长驻进程：日志每帧回收，不能跨帧累积。
            rt.recycle_frame_logs();
        }
    }

    let mut out = json!({
        "frames": frames,
        "resource_first": first,
        "resource_last": rt.resource_signature(),
        "vars": rt.vars,
    });
    if with_trace { out["trace"] = json!(trace); }
    Ok(out)
}

fn cli() -> i32 {
    let mut args = env::args().skip(1);
    let Some(path) = args.next() else {
        println!("{}", json!({"ok": false, "error": "用法: player-runtime <capsule.json> [--frames N] [--dt 0.016] [--player JSON] [--check-capabilities] [--trace]"}));
        return 2;
    };
    let mut frames = 60usize;
    let mut dt = 0.016f64;
    let mut with_trace = false;
    let mut check_capabilities = false;
    let mut profile_json: Option<Value> = None;
    while let Some(a) = args.next() {
        match a.as_str() {
            "--frames" => match args.next().and_then(|x| x.parse::<usize>().ok()) {
                Some(n) => frames = n,
                None => { println!("{}", json!({"ok": false, "error": "--frames 需要正整数"})); return 2; }
            },
            "--dt" => match args.next().and_then(|x| x.parse::<f64>().ok()) {
                Some(x) => dt = x,
                None => { println!("{}", json!({"ok": false, "error": "--dt 需要数字"})); return 2; }
            },
            "--player" => match args.next().and_then(|x| serde_json::from_str::<Value>(&x).ok()) {
                Some(v) => profile_json = Some(v),
                None => { println!("{}", json!({"ok": false, "error": "--player 需要合法 JSON"})); return 2; }
            },
            "--check-capabilities" => check_capabilities = true,
            "--trace" => with_trace = true,
            other => { println!("{}", json!({"ok": false, "error": format!("未知参数 {}", other)})); return 2; }
        }
    }

    let text = match fs::read_to_string(&path) {
        Ok(t) => t,
        Err(e) => { println!("{}", json!({"ok": false, "error": format!("读胶囊失败: {}", e)})); return 2; }
    };
    let capsule: Value = match serde_json::from_str(&text) {
        Ok(v) => v,
        Err(e) => { println!("{}", json!({"ok": false, "error": format!("胶囊 JSON 非法: {}", e)})); return 2; }
    };
    let profile = Profile::from_value(profile_json.as_ref());
    let language = match verify_capsule(&capsule, &profile, check_capabilities) {
        Ok(v) => v,
        Err(errors) => {
            println!("{}", serde_json::to_string_pretty(&json!({
                "ok": false, "stage": "capsule", "errors": errors,
                "next": "换用完整引擎，或让作者收窄到 compatible/core 重封胶囊",
            })).unwrap());
            return 2;
        }
    };
    let source = capsule.get("source").and_then(Value::as_str).unwrap_or("");
    match run_capsule(source, frames, dt, with_trace) {
        Ok(mut run) => {
            run["ok"] = json!(true);
            run["name"] = capsule.get("name").cloned().unwrap_or(json!("capsule"));
            run["digest"] = capsule.get("digest").cloned().unwrap_or(json!(null));
            run["language"] = language;
            run["boundary"] = json!("验证仅证明字节未篡改、引擎曾验证该行为且玩家端可加载；不证明游戏价值或安全性");
            println!("{}", serde_json::to_string_pretty(&run).unwrap());
            0
        }
        Err(e) => {
            println!("{}", serde_json::to_string_pretty(&json!({
                "ok": false, "stage": "runtime", "error": e,
                "next": "检查胶囊源码和玩家端能力层",
            })).unwrap());
            2
        }
    }
}

fn main() {
    process::exit(cli());
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    fn demo() -> Value {
        let p = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../capsules/demo_capsule.capsule.json");
        let text = fs::read_to_string(p).expect("demo capsule 应存在");
        serde_json::from_str(&text).expect("demo capsule 应是合法 JSON")
    }

    fn resign(c: &mut Value) {
        let d = digest_of(c);
        c.as_object_mut().unwrap().insert("digest".into(), json!(d));
    }

    #[test]
    fn demo_capsule_passes_thin_player() {
        let c = demo();
        let thin = Profile { dialects: vec!["compatible".into()], tiers: vec!["core".into()] };
        let lang = verify_capsule(&c, &thin, false).expect("demo 应能被瘦玩家端加载");
        assert_eq!(lang["dialect"], "compatible");
        assert_eq!(lang["capability_tier"], "core");
    }

    #[test]
    fn tampered_capsule_rejected() {
        let mut c = demo();
        let src = c["source"].as_str().unwrap().to_string();
        c["source"] = json!(format!("x{}", &src[1..]));
        let errs = verify_capsule(&c, &Profile::default(), false).unwrap_err();
        assert!(errs.iter().any(|e| e.contains("摘要不符")), "{:?}", errs);
    }

    #[test]
    fn native_and_extended_rejected_by_thin_player() {
        let mut c = demo();
        c["version_lock"]["dialect"] = json!("agx-native");
        c["version_lock"]["capability_tier"] = json!("extended");
        resign(&mut c);
        let thin = Profile { dialects: vec!["compatible".into()], tiers: vec!["core".into()] };
        let errs = verify_capsule(&c, &thin, false).unwrap_err();
        assert!(errs.iter().any(|e| e.contains("方言")), "{:?}", errs);
        assert!(errs.iter().any(|e| e.contains("能力层")), "{:?}", errs);
    }

    #[test]
    fn old_capsule_without_language_fields_defaults() {
        let mut c = demo();
        c["version_lock"].as_object_mut().unwrap().remove("dialect");
        c["version_lock"].as_object_mut().unwrap().remove("capability_tier");
        resign(&mut c);
        let thin = Profile { dialects: vec!["compatible".into()], tiers: vec!["core".into()] };
        assert!(verify_capsule(&c, &thin, false).is_ok(), "旧胶囊应零回归");
    }

    #[test]
    fn long_run_recycles_logs_and_keeps_entities() {
        let c = demo();
        let src = c["source"].as_str().unwrap();
        let out = run_capsule(src, 50, 0.016, false).expect("胶囊源码应能跑");
        assert_eq!(out["frames"], 50);
        assert_eq!(out["resource_last"]["frame"], 50);
        assert_eq!(out["resource_last"]["prints_len"], 0);
        assert_eq!(out["resource_last"]["events_len"], 0);
        assert_eq!(out["resource_last"]["errors_len"], 0);
        assert_eq!(out["resource_first"]["entities"], out["resource_last"]["entities"],
                   "长驻不应增减实体数");
    }
}
