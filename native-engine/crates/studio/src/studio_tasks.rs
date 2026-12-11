//! AI Game Studio 后台任务：LLM 生成 / 编译 / VM / 预览。
//! 全部在线程里跑，通过 mpsc 回传结果给 egui UI（不卡界面）。

use crate::studio_app::TaskResult;
use serde_json::{json, Value};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::mpsc::Sender;

const SYSTEM_PROMPT: &str = r#"你是 AGX 游戏引擎的专家程序员。输出**完整可编译的 .agx 源码**。

## 语言要点（严格遵守）
- `scene "name":` + `func _ready():` 搭场景：`add_entity(id, shape, Vector3(...), color=Vector3(r,g,b))`、`add_model`
  - **灯光签名（写错就编译失败）**：`add_light(Vector3(x,y,z), Vector3(r,g,b), radius=3, intensity=1)`。
    第 1 个是位置 Vector3、第 2 个是颜色 Vector3，**没有 id、没有方向参数**；radius/intensity 是数字。
    错误写法 `add_light("sun", Vector3(...), intensity=1.2)` 会把字符串当位置，编译期报"期望 Vector3"。
    最多 4 盏灯。
- `func _update(dt):` 每帧逻辑：
  - `persist x = 0` 跨帧持久（分数/速度/方向）；`var x = expr` 每帧重算
  - 实体读写：`player.position.x = player.position.x + ...`、`gem.color.r`
  - 按键 `input_w/a/s/d/space/shift`（按住=1）；内置 `dt`、`time`
  - 数学 `sin/cos/sqrt/abs/floor/ceil/round/min/max/pow`；`if/else`、`while`、只读数组 `a[i]`
  - **物理（v7.5，优先用！）**：`overlap("a","b")` AABB碰撞返回0/1（吃金币判定）；
    `dist("a","b")` 两实体距离；`fall_y(y,vy,dt,floor)` 重力积分+落地夹紧；`landed(y,floor)` 是否着地。
    重力模式：`persist vy = 0` → `vy = vy - 9.8 * dt` → `player.position.y = fall_y(player.position.y, vy, dt, 1)` → `if landed(player.position.y, 1): vy = 0`
  - **状态机（v8.0，可选模板，不是强制框架）**：如果你有自己的小巧思或更简单的写法，完全可以不套这套；
    下面只是给需要清晰流程的游戏准备的脚手架。`_update` 首帧用 `persist started=0` + `if started==0: state_set("menu"); started=1` 初始化。
    `state_set("playing")` 切换状态；`state_is("playing")` 判断（返回1/0）；`state_time()` 查进入当前状态多久。
    用状态管菜单/游玩/暂停/胜利/失败，不要靠一堆散落的 if 标志。
  - **HUD（v8.0，可选模板）**：需要显示分数/血量时用；也可以用你自己的方式表达状态（如颜色、音效、镜头）。
    `hud_text("score", "SCORE " + str(score), 0.02, 0.02)` 显示文字；
    `hud_bar("hp", hp, 5, 0.02, 0.08)` 显示血条（自动画 [#####-----] 3/5）；`hud_clear()` 清空。
    坐标是归一化 0..1（左上原点）。分数/血量/关卡/提示必须写进 HUD。
  - **音效（v7.6，必须加！好游戏要有声）**：`audio_play("coin")` / `audio_play("jump")` /
    `audio_play("hit")` / `audio_play("laser")` / `audio_play("explosion")` / `audio_play("level_up")` /
    `audio_play("powerup")` / `audio_play("select")`。吃到金币时 audio_play("coin")，跳跃时 audio_play("jump")，
    得分里程碑用 audio_play("level_up")。同名音效 30ms 节流不会炸耳。
  - **多人（v7.6，可选）**：`net_send(seq)` 广播本帧位置；`net_peer("bob")` 读远端位置数组 [x,y,z]；
    `net_alive("bob")` 查是否在线。做双人游戏时用远端位置驱动另一个实体。
  - **确定性随机（v7.8，刷怪/掉落必用）**：`_ready` 里 `random_seed(42)` 设一次种子；
    `_update` 里 `rand()` → [0,1)、`rand_range(0,10)`、`rand_int(1,6)`。同种子序列完全可复现，
    不要手搓坐标表伪随机。
  - **批量实体（v7.8，写 tetris/弹幕必用）**：`move_all("enemy", dx,dy,dz)` 按 id 前缀批量平移；
    `hide_all("enemy0")` 移出场外(y=-100)；`show_all("enemy")` 回场；
    `count_alive("enemy", -50)` 数还活着的。实体数编译期固定，用隐藏模拟删除。
  - **实体池（v7.9，真堆叠/增长/刷怪！）**：`_ready` 里预分配隐藏实体：
    `for i in range(20): add_entity("stack"+str(i), "cube", Vector3(0,-100,0))`。
    `_update` 里 `pool_spawn("stack", x,y,z)` 激活一个（返回 index 到 `__last_spawn`），
    `pool_free("stack", i)` 回收第 i 个，`pool_clear("stack")` 全回收，`pool_active("stack")` 数活跃数。
    这样能写真实俄罗斯方块堆叠、贪吃蛇增长、刷怪——不再只能覆盖最近一个。
  - **状态机/事件（UE 风格）**：顶层 `signal hit` 声明事件；`_update` 里 `emit("hit", 伤害值)`
    触发（payload 自动进 `sig_hit` 变量、进 trace 可评分）；`timer("burst", 0.5)` 设定时器，
    `timer_done("burst")` 查是否到期。做技能冷却/刷怪节奏/连击窗口用这套，不要手搓时间比较。
  - 用户函数 `func f(a,b): return a+b`（内联，递归≤16）
- **边界（别写错）**：不能运行时增删实体（数量编译期固定，用"移出场外 z=100"模拟消失）；数组只读不可写；无 random()（用坐标表伪随机）；相机 `camera.distance/height/target_y`、雾 `fog.density`、天空 `sky.time_of_day`
- 每个游戏都要有：移动、碰撞/判定、计分（persist score）、重置、视觉反馈（camera.height 随分数）

## 参考可玩示例
```agx
scene "collector":
    subject eiffel-tower
    mood day
func _ready():
    add_entity("ground", "plane", Vector3(0, -0.5, 0), scale=Vector3(20, 1, 20), color=Vector3(0.3, 0.38, 0.34))
    add_entity("player", "cube", Vector3(0, 0.6, 0), color=Vector3(0.1, 0.3, 0.95))
    add_entity("gem", "sphere", Vector3(4, 0.6, 0), color=Vector3(0.1, 0.9, 0.25))
    camera.distance = 24
    camera.height = 18
func _update(dt):
    persist score = 0
    var px = player.position.x
    var pz = player.position.z
    player.position.x = px + (input_d - input_a) * dt * 7
    player.position.z = pz + (input_s - input_w) * dt * 7
    if overlap("player", "gem") == 1:
        audio_play("coin")
        score = score + 1
        gem.position.x = 0 - (score % 3) * 4
    camera.height = 18 + score
```

## 输出要求
只输出一个 ```agx 代码块，里面是完整源码，不要解释。
"#;

fn extract_agx(text: &str) -> String {
    if let (Some(a), Some(b)) = (text.find("```"), text.rfind("```")) {
        if b > a {
            let inner = &text[a + 3..b];
            let inner = inner.strip_prefix("agx").or_else(|| inner.strip_prefix("gdscript"))
                .or_else(|| inner.strip_prefix("python")).unwrap_or(inner);
            return inner.trim().trim_start_matches('\n').trim().to_string();
        }
    }
    text.trim().to_string()
}

/// 是否运行在 .app bundle 里（Contents/MacOS/studio → 上有 Info.plist）
pub fn in_bundle() -> bool { resources_dir().is_some() }

/// .app 的 Contents/Resources 路径；非 bundle 返回 None
fn resources_dir() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let macos = exe.parent()?;              // Contents/MacOS
    let contents = macos.parent()?;         // Contents
    let r = contents.join("Resources");
    (contents.join("Info.plist").exists()).then_some(r)
}

/// 资源根：bundle 下是 Contents/Resources（含 bin/ assets/ scenes/），
/// 源码运行时是 workspace 根。CARGO_MANIFEST_DIR 在打包后指向不存在的编译机路径，
/// 所以必须运行时检测。
fn root() -> PathBuf {
    if let Some(r) = resources_dir() { return r; }
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent().and_then(|p| p.parent()).unwrap_or_else(|| Path::new(".")).to_path_buf()
}

/// 用户可写的工作目录（AI 生成的 .agx 落这里）
pub fn work_dir_cli() -> PathBuf {
    let p = if in_bundle() {
        std::env::var("HOME").map(PathBuf::from).unwrap_or_else(|_| root())
            .join("Library/Application Support/AI Game Studio/work")
    } else {
        root().join("studio").join("work")
    };
    let _ = std::fs::create_dir_all(&p);
    p
}

fn work_dir() -> PathBuf { work_dir_cli() }

/// 二进制路径：bundle 里在 Contents/Resources/bin/，源码运行时在 target/release/
pub fn agxc() -> PathBuf {
    if in_bundle() { resources_dir().unwrap().join("bin/agxc") }
    else { root().join("target/release/agxc") }
}
pub fn engine() -> PathBuf {
    if in_bundle() { resources_dir().unwrap().join("bin/native-engine") }
    else { root().join("target/release/native-engine") }
}

/// AI 生成游戏源码（mock 模式用内置模板）
pub fn generate(
    tx: Sender<TaskResult>, provider: String, base_url: String, model: String,
    api_key: String, name: String, prompt: String,
) {
    use std::time::Instant;

    let step = |id: &str| {
        let _ = tx.send(TaskResult::StepStart { id: id.into(), label: id.into() });
        Instant::now()
    };
    let done = |id: &str, label: &str, ok: bool, detail: String, t0: Instant| {
        let _ = tx.send(TaskResult::StepDone { id: id.into(), label: label.into(),
            ok, detail, ms: t0.elapsed().as_millis() });
    };

    if provider == "mock" {
        let t0 = step("生成");
        let mut src = include_str!("../../../games/collector.agx").to_string();
        src = src.replacen("scene \"collector\":", &format!("scene \"{}\":", name), 1);
        done("生成", "生成（演示模板）", true, format!("{} 字符", src.len()), t0);
        let _ = std::fs::write(work_dir().join(format!("{}.agx", name)), &src);
        let _ = tx.send(TaskResult::Generated(src));
        return;
    }
    if api_key.is_empty() {
        let _ = tx.send(TaskResult::Log("[AI] ✗ 请先填 API Key（或选演示模式）".into()));
        let _ = tx.send(TaskResult::Done);
        return;
    }

    let url = if provider == "anthropic" {
        format!("{}/messages", base_url.trim_end_matches('/'))
    } else {
        format!("{}/chat/completions", base_url.trim_end_matches('/'))
    };
    // 契约驱动：按需求选 Pattern，写进 system prompt。模型照规则写，不自由发挥。
    let contracts = crate::studio_contracts::select(&prompt);
    let contract_prompt = crate::studio_contracts::as_generation_prompt(&contracts);
    let _ = tx.send(TaskResult::Log(format!("[契约] 本次选中 {} 条：{}",
        contracts.len(),
        contracts.iter().map(|c| c.id.as_str()).collect::<Vec<_>>().join(", "))));
    let sys = format!("{}\n{}\n用户需求：{}\n游戏名：{}", SYSTEM_PROMPT, contract_prompt, prompt, name);
    // OpenAI 兼容（DeepSeek 属于此类）走 SSE 流式；Anthropic 暂用一次性响应。
    let stream = provider != "anthropic";
    let body = if provider == "anthropic" {
        json!({"model": model, "max_tokens": 4096, "system": sys,
               "messages": [{"role":"user","content":"请输出 .agx 源码"}]})
    } else {
        json!({"model": model, "temperature": 0.7, "stream": stream,
               "messages": [{"role":"system","content":sys},
                            {"role":"user","content":"请输出 .agx 源码"}]})
    };

    let t_http = step("连接模型");
    let client = match reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(120)).build() {
        Ok(c) => c,
        Err(e) => {
            done("连接模型", "连接模型", false, e.to_string(), t_http);
            let _ = tx.send(TaskResult::Done);
            return;
        }
    };
    let mut req = client.post(&url);
    if provider == "anthropic" {
        req = req.header("x-api-key", &api_key).header("anthropic-version", "2023-06-01");
    } else {
        req = req.header("authorization", format!("Bearer {}", api_key));
    }
    let resp = match req.json(&body).send() {
        Ok(r) => r,
        Err(e) => {
            done("连接模型", "连接模型", false, e.to_string(), t_http);
            let _ = tx.send(TaskResult::Done);
            return;
        }
    };
    let status = resp.status();
    if !status.is_success() {
        let mut buf = String::new();
        let _ = resp.take(400).read_to_string(&mut buf);
        done("连接模型", "连接模型", false, format!("HTTP {} {}", status, buf), t_http);
        let _ = tx.send(TaskResult::Done);
        return;
    }
    done("连接模型", "连接模型", true, format!("HTTP {} · {}", status, model), t_http);

    let t_gen = step("AI 生成代码");
    let result = if stream { stream_agx(resp, &tx) } else { oneshot_agx(resp, provider) };
    match result {
        Ok((src, chunks)) => {
            done("AI 生成代码", "AI 生成代码", true,
                 format!("{} 字符 / {} 段流式输出", src.len(), chunks), t_gen);
            let t_write = step("写入源码");
            let _ = std::fs::write(work_dir().join(format!("{}.agx", name)), &src);
            done("写入源码", "写入源码", true, format!("{}.agx", name), t_write);

            // 对抗评审：第二个请求，盲评。实现和评审分离——生成器不知道评审规则，
            // 评审器不知道源码是谁写的。这一步能拦住"HUD 写 PRESS R、代码认 space"这类错。
            if !contracts.is_empty() && !api_key.is_empty() {
                let t_review = step("对抗评审");
                let verdict = review(&base_url, &model, &api_key, &contracts, &src);
                match &verdict {
                    Ok(v) if v.get("ok") == Some(&json!(true)) => {
                        done("对抗评审", "对抗评审", true, "契约全部通过".into(), t_review);
                    }
                    Ok(v) => {
                        let issues = v.get("issues").and_then(|x| x.as_array()).map(|a| a.len()).unwrap_or(0);
                        done("对抗评审", "对抗评审", false,
                             format!("发现 {} 个问题（见对话区）", issues), t_review);
                        if let Some(arr) = v.get("issues").and_then(|x| x.as_array()) {
                            for issue in arr {
                                let problem = issue.get("problem").and_then(|x| x.as_str()).unwrap_or("未知问题");
                                let fix = issue.get("fix").and_then(|x| x.as_str()).unwrap_or("");
                                let cid = issue.get("contract").and_then(|x| x.as_str()).unwrap_or("");
                                let _ = tx.send(TaskResult::Log(format!(
                                    "[评审] ✗ [{}] {} → 建议：{}", cid, problem, fix)));
                            }
                            // 结构化落盘：评审问题不自动进契约库（会污染），
                            // 先留证据，人工确认后 contract_evolve(promote) 才生效。
                            let review_path = work_dir().join("last_review.json");
                            let record = json!({
                                "schema": "agx-review/1",
                                "game": name,
                                "model": model,
                                "at": std::time::SystemTime::now()
                                    .duration_since(std::time::UNIX_EPOCH)
                                    .map(|d| d.as_secs()).unwrap_or(0),
                                "verdict": v,
                            });
                            if std::fs::write(&review_path,
                                serde_json::to_string_pretty(&record).unwrap_or_default()).is_ok() {
                                let _ = tx.send(TaskResult::Log(format!(
                                    "[评审] 证据已存 {}；确认问题真实后可用 python3 tools/contract_evolve.py record --issues @{} 回流契约",
                                    review_path.display(), review_path.display())));
                            }
                        }
                    }
                    Err(e) => {
                        // 评审失败不阻断交付，但要诚实告知——不能假装评过了。
                        done("对抗评审", "对抗评审", false, e.clone(), t_review);
                        let _ = tx.send(TaskResult::Log(format!("[评审] ⚠ 评审未完成：{}", e)));
                    }
                }
            }
            let _ = tx.send(TaskResult::Generated(src));
        }
        Err(e) => {
            done("AI 生成代码", "AI 生成代码", false, e.clone(), t_gen);
            let _ = tx.send(TaskResult::Log(format!("[AI] ✗ {}", e)));
            let _ = tx.send(TaskResult::Done);
        }
    }
}

/// 读 OpenAI 兼容的 SSE 流：每段 delta 立刻推给 UI，最后拼回完整文本。
fn stream_agx(mut resp: reqwest::blocking::Response,
              tx: &Sender<TaskResult>) -> Result<(String, usize), String> {
    let mut raw = String::new();
    let mut out = String::new();
    let mut chunks = 0usize;
    loop {
        let mut buf = [0u8; 4096];
        let n = resp.read(&mut buf).map_err(|e| format!("读取流失败: {}", e))?;
        if n == 0 { break; }
        raw.push_str(&String::from_utf8_lossy(&buf[..n]));
        // 按行处理完整的 data: 行，残留留到下一轮。
        while let Some(pos) = raw.find('\n') {
            let line: String = raw.drain(..=pos).collect();
            let line = line.trim();
            if !line.starts_with("data:") { continue; }
            let payload = line[5..].trim();
            if payload == "[DONE]" { continue; }
            let data: Value = match serde_json::from_str(payload) {
                Ok(v) => v,
                Err(_) => continue,  // 心跳/注释行，跳过
            };
            let delta = data.pointer("/choices/0/delta/content").and_then(|v| v.as_str())
                .or_else(|| data.pointer("/choices/0/message/content").and_then(|v| v.as_str()))
                .unwrap_or("");
            if delta.is_empty() { continue; }
            chunks += 1;
            out.push_str(delta);
            let _ = tx.send(TaskResult::AiDelta(delta.to_string()));
        }
    }
    if out.is_empty() {
        // 服务端没给流式内容（可能忽略了 stream:true）——回退解析整段。
        return oneshot_agx_text(&raw, "openai").map(|s| (s, 0));
    }
    Ok((extract_agx(&out), chunks))
}

/// 对抗评审：独立的第二个请求，只给源码 + 契约验收清单，不给生成上下文。
/// 返回解析后的 JSON（ok / issues），失败原因原样回传，不假装评过。
fn review(
    base_url: &str, model: &str, api_key: &str,
    contracts: &[crate::studio_contracts::Contract], source: &str,
) -> Result<Value, String> {
    let sys = crate::studio_contracts::as_review_prompt(contracts, source);
    let body = json!({"model": model, "temperature": 0.0,
        "messages": [{"role":"system","content":sys},
                     {"role":"user","content":"按契约评审，输出 JSON"}]});
    let url = format!("{}/chat/completions", base_url.trim_end_matches('/'));
    let client = reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(90)).build()
        .map_err(|e| format!("HTTP 客户端失败: {}", e))?;
    let text = client.post(&url)
        .header("authorization", format!("Bearer {}", api_key))
        .json(&body).send()
        .map_err(|e| format!("评审请求失败: {}", e))?
        .text().map_err(|e| format!("读取评审响应失败: {}", e))?;
    let data: Value = serde_json::from_str(&text).map_err(|e| format!("评审响应解析失败: {}", e))?;
    let raw = data.pointer("/choices/0/message/content").and_then(|v| v.as_str())
        .ok_or_else(|| "评审响应没有内容".to_string())?
        .trim();
    // 模型可能裹 ```json，剥掉再解析。
    let raw = raw.trim_start_matches("```json").trim_start_matches("```")
        .trim_end_matches("```").trim();
    let verdict: Value = serde_json::from_str(raw)
        .map_err(|e| format!("评审不是合法 JSON: {}", e))?;
    Ok(verdict)
}

fn oneshot_agx(resp: reqwest::blocking::Response, provider: String)
    -> Result<(String, usize), String> {
    let text = resp.text().map_err(|e| format!("读取响应失败: {}", e))?;
    oneshot_agx_text(&text, &provider).map(|s| (s, 0))
}

fn oneshot_agx_text(text: &str, provider: &str) -> Result<String, String> {
    let data: Value = serde_json::from_str(text).map_err(|e| format!("解析响应失败: {}", e))?;
    let content = if provider == "anthropic" {
        data.get("content").and_then(|c| c.as_array())
            .and_then(|a| a.first()).and_then(|x| x.get("text")).and_then(|t| t.as_str())
    } else {
        data.pointer("/choices/0/message/content").and_then(|c| c.as_str())
    }.ok_or_else(|| "响应里没有内容".to_string())?;
    Ok(extract_agx(content))
}

fn run_cmd(cmd: &mut Command) -> Result<Value, String> {
    let out = cmd.current_dir(root()).output().map_err(|e| e.to_string())?;
    let s = String::from_utf8_lossy(&out.stdout);
    serde_json::from_str(s.trim()).map_err(|_| {
        if !out.stderr.is_empty() { String::from_utf8_lossy(&out.stderr).chars().take(200).collect() }
        else { format!("命令失败 (code {:?})", out.status.code()) }
    })
}

pub fn compile(tx: Sender<TaskResult>, source: String) {
    use std::time::Instant;
    let _ = tx.send(TaskResult::StepStart { id: "编译".into(), label: "编译".into() });
    let t0 = Instant::now();
    let p = work_dir().join("current.agx");
    let _ = std::fs::write(&p, &source);
    let r = run_cmd(Command::new(agxc()).arg(&p));
    let ms = t0.elapsed().as_millis();
    match r {
        Ok(v) if v.get("ok") == Some(&json!(true)) => {
            let n = v.pointer("/scene/entities").and_then(|x| x.as_array()).map(|a| a.len()).unwrap_or(0);
            let _ = tx.send(TaskResult::StepDone { id: "编译".into(), label: "编译".into(),
                ok: true, detail: format!("{} 个实体", n), ms });
            let _ = tx.send(TaskResult::Compiled(Ok(v)));
        }
        Ok(v) => {
            let e = v.get("error").and_then(|x| x.as_str()).unwrap_or("编译失败").to_string();
            let _ = tx.send(TaskResult::StepDone { id: "编译".into(), label: "编译".into(),
                ok: false, detail: e.clone(), ms });
            let _ = tx.send(TaskResult::Compiled(Err(e)));
        }
        Err(e) => {
            let _ = tx.send(TaskResult::StepDone { id: "编译".into(), label: "编译".into(),
                ok: false, detail: e.clone(), ms });
            let _ = tx.send(TaskResult::Compiled(Err(e)));
        }
    }
}

pub fn vm(tx: Sender<TaskResult>, source: String, frames: usize) {
    use std::time::Instant;
    let _ = tx.send(TaskResult::StepStart { id: "VM 验证".into(), label: "VM 验证".into() });
    let t0 = Instant::now();
    let p = work_dir().join("current.agx");
    let _ = std::fs::write(&p, &source);
    let r = run_cmd(Command::new(agxc()).arg("--vm").arg(&p)
        .arg("--frames").arg(frames.to_string()).arg("--dt").arg("0.1"));
    let ms = t0.elapsed().as_millis();
    match r {
        Ok(v) if v.get("ok") == Some(&json!(true)) => {
            let f = v.get("frames").and_then(|x| x.as_u64()).unwrap_or(0);
            let _ = tx.send(TaskResult::StepDone { id: "VM 验证".into(), label: "VM 验证".into(),
                ok: true, detail: format!("{} 帧", f), ms });
            let _ = tx.send(TaskResult::VmDone(Ok(v)));
        }
        Ok(v) => {
            let e = v.get("error").and_then(|x| x.as_str()).unwrap_or("VM 失败").to_string();
            let _ = tx.send(TaskResult::StepDone { id: "VM 验证".into(), label: "VM 验证".into(),
                ok: false, detail: e.clone(), ms });
            let _ = tx.send(TaskResult::VmDone(Err(e)));
        }
        Err(e) => {
            let _ = tx.send(TaskResult::StepDone { id: "VM 验证".into(), label: "VM 验证".into(),
                ok: false, detail: e.clone(), ms });
            let _ = tx.send(TaskResult::VmDone(Err(e)));
        }
    }
}

pub fn preview(tx: Sender<TaskResult>, source: String, frames: usize) {
    use std::time::Instant;
    let _ = tx.send(TaskResult::StepStart { id: "渲染预览".into(), label: "渲染预览".into() });
    let t0 = Instant::now();
    let p = work_dir().join("current.agx");
    let _ = std::fs::write(&p, &source);
    let png = work_dir().join("preview.png");
    let out = Command::new(engine()).arg(&png).arg(&p).arg("1.0")
        .arg("--frames").arg(frames.to_string())
        .current_dir(root()).output();
    let ms = t0.elapsed().as_millis();
    match out {
        Ok(o) if o.status.success() => {
            let _ = tx.send(TaskResult::StepDone { id: "渲染预览".into(), label: "渲染预览".into(),
                ok: true, detail: format!("{} 帧", frames), ms });
            let _ = tx.send(TaskResult::Preview(Ok(png)));
        }
        Ok(o) => {
            // 安全截断：stdout 可能为空（错误在 stderr），直接 [..200] 会 panic
            let so = String::from_utf8_lossy(&o.stdout);
            let se = String::from_utf8_lossy(&o.stderr);
            let msg = if so.trim().is_empty() { se } else { so };
            let msg: String = msg.chars().take(200).collect();
            let _ = tx.send(TaskResult::StepDone { id: "渲染预览".into(), label: "渲染预览".into(),
                ok: false, detail: msg.clone(), ms });
            let _ = tx.send(TaskResult::Preview(Err(format!("渲染失败: {}", msg))));
        }
        Err(e) => {
            let _ = tx.send(TaskResult::StepDone { id: "渲染预览".into(), label: "渲染预览".into(),
                ok: false, detail: e.to_string(), ms });
            let _ = tx.send(TaskResult::Preview(Err(e.to_string())));
        }
    }
}

pub fn play(name: &str) -> Result<(), String> {
    let mut p = work_dir().join(format!("{}.agx", name));
    if !p.exists() { p = work_dir().join("current.agx"); }
    if !p.exists() { return Err("还没有游戏文件".into()); }
    if !engine().exists() { return Err("引擎未编译".into()); }
    Command::new(engine()).arg("--window").arg(&p).current_dir(root())
        .spawn().map_err(|e| e.to_string())?;
    Ok(())
}
