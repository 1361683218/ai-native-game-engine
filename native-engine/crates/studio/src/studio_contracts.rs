//! 轻量 AGX 契约库：生成前按需求挑 Pattern，评审时照契约找问题。
//!
//! 参照 VibeGame 的 contracts/index.md：契约是显式的、可增长的，
//! 不是塞进一个大 prompt 里让模型自由发挥。anti_patterns 来自真实翻车案例。
//! 数据驱动（agx/contracts.json），加新契约不用改 Rust 代码。

use serde_json::Value;

const CONTRACTS_JSON: &str = include_str!("../../../agx/contracts.json");

#[derive(Clone, Debug)]
pub struct Contract {
    pub id: String,
    pub name: String,
    pub when: String,
    pub rules: Vec<String>,
    pub anti_patterns: Vec<String>,
    pub checks: Vec<String>,
    pub keywords: Vec<String>,
}

fn strings(v: Option<&Value>) -> Vec<String> {
    v.and_then(|x| x.as_array())
        .map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())
        .unwrap_or_default()
}

pub fn all() -> Vec<Contract> {
    let data: Value = match serde_json::from_str(CONTRACTS_JSON) {
        Ok(v) => v,
        Err(_) => return Vec::new(),
    };
    data.get("patterns")
        .and_then(|p| p.as_array())
        .map(|arr| {
            arr.iter()
                .map(|p| Contract {
                    id: p.get("id").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                    name: p.get("name").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                    when: p.get("when").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                    rules: strings(p.get("rules")),
                    anti_patterns: strings(p.get("anti_patterns")),
                    checks: strings(p.get("checks")),
                    keywords: strings(p.get("keywords")),
                })
                .collect()
        })
        .unwrap_or_default()
}

/// 按 prompt 关键词选契约。保守策略：宁可多选也不要漏——多读几条契约的
/// 成本远低于漏掉一条导致 HUD 文案和按键对不上。
/// 同义词走数据里的 keywords（"重开"/"重新开始"/"restart" 都要命中 restart-key），
/// 不能靠从 when 句子里切词——那样会漏掉用户换了个说法的情况。
pub fn select(prompt: &str) -> Vec<Contract> {
    let lower = prompt.to_lowercase();
    all().into_iter()
        .filter(|c| {
            c.keywords.iter().any(|k| lower.contains(&k.to_lowercase()))
                || lower.contains(&c.id.replace('-', " "))
                || lower.contains(&c.id)
        })
        .collect()
}

/// 注入生成器 system prompt 的契约段。显式列出规则 + 反例，
/// 让模型照抄而不是发明。
pub fn as_generation_prompt(selected: &[Contract]) -> String {
    if selected.is_empty() {
        return String::new();
    }
    let mut out = String::from("\n## 本次必须遵守的游戏契约（按需求选中，不要自己发明同类做法）\n");
    for c in selected {
        out.push_str(&format!("\n### {} [{}]\n", c.name, c.id));
        for r in &c.rules {
            out.push_str(&format!("- 必须：{}\n", r));
        }
        for a in &c.anti_patterns {
            out.push_str(&format!("- 禁止：{}\n", a));
        }
    }
    out
}

/// 给 reviewer 的盲评 prompt。刻意不告诉它源码是谁写的、用了什么模型，
/// 只给源码 + 契约验收问题，让它按契约找问题。
pub fn as_review_prompt(selected: &[Contract], source: &str) -> String {
    let mut out = String::from(
        "你是 AGX 游戏源码的独立评审员。下面是一段待评源码，你不知道它是谁写的。\n\
         只按契约逐条检查，找真实存在的错误，不要泛泛夸奖。\n\
         AGX 语义前提（不要误报）：persist 变量就写在 _update 里，每次执行保留上次的值，这是标准写法；\n\
         hide_all(id) 隐藏单个实体、show_all(prefix) 按 id 前缀批量恢复，都是引擎内建能力。\n\
         输出 JSON：{\"ok\": bool, \"issues\": [{\"contract\":\"契约id\",\"problem\":\"具体问题\",\"fix\":\"怎么改\"}]}\n\
         issues 只放真正发现了问题的条目；通过的契约不要塞进 issues，哪怕想说明它通过了。\n\
         没有问题就输出 {\"ok\":true,\"issues\":[]}。\n\n## 契约验收清单\n"
    );
    for c in selected {
        out.push_str(&format!("\n### {}\n", c.id));
        for check in &c.checks {
            out.push_str(&format!("- {}\n", check));
        }
        for a in &c.anti_patterns {
            out.push_str(&format!("- 特别检查是否犯了：{}\n", a));
        }
    }
    out.push_str("\n## 待评源码\n```agx\n");
    out.push_str(source);
    out.push_str("\n```\n只输出 JSON，不要解释。");
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn contracts_load_and_select() {
        let all = all();
        assert!(all.len() >= 5, "契约库至少 5 条");
        assert!(all.iter().any(|c| c.id == "restart-key"));
        let picked = select("做一个打砖块，有分数和胜利，按空格重开");
        let ids: Vec<&str> = picked.iter().map(|c| c.id.as_str()).collect();
        assert!(ids.contains(&"hud-score"), "有分数应选中 hud-score: {:?}", ids);
        assert!(ids.contains(&"restart-key"), "有重开应选中 restart-key: {:?}", ids);
        assert!(ids.contains(&"win-lose-state"), "有胜利应选中 win-lose-state: {:?}", ids);
    }

    #[test]
    fn synonyms_select_restart_contract() {
        // 用户换说法也要选中：上次 prompt 写"按 R 键重新开始"却漏了 restart-key，
        // 导致评审根本没查最容易翻车的按键一致性。
        for p in ["按 R 键重新开始", "按空格重开", "restart 游戏", "游戏结束再来一局"] {
            let ids: Vec<&str> = select(p).iter().map(|c| c.id.as_str()).collect();
            assert!(ids.contains(&"restart-key"), "prompt '{}' 应选中 restart-key: {:?}", p, ids);
        }
    }

    #[test]
    fn generation_prompt_has_real_cases() {
        let picked = select("按 R 重开的收集游戏");
        let prompt = as_generation_prompt(&picked);
        assert!(prompt.contains("禁止"), "契约 prompt 必须含反例");
        assert!(prompt.contains("PRESS R"), "必须把真实翻车案例写进去");
    }

    #[test]
    fn review_prompt_is_blind_and_structured() {
        let picked = select("有分数重开");
        let prompt = as_review_prompt(&picked, "scene \"x\":\nfunc _ready():\n");
        assert!(prompt.contains("不知道它是谁写的"), "必须盲评");
        assert!(prompt.contains("issues"), "必须要求结构化输出");
        assert!(prompt.contains("scene \"x\""), "必须带源码");
    }
}
