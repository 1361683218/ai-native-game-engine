//! Studio 桌面端引导状态机 —— 读 agx/guide_questions.json（与 Python/MCP 单一数据源）。
//!
//! 用户洞察：stdio 设计不能跟别的 IDE 一样，第一个问题最好 AI 主动问，
//! 大部分人想不了那么远。这里让 Studio 一打开就在 Agent 面板问第一个封闭选择题。

use serde_json::{json, Value};

/// 问题库在编译期嵌入二进制——单一数据源仍是 agx/guide_questions.json，
/// 但打包成 .app 后不依赖运行时路径（CARGO_MANIFEST_DIR 在 bundle 里指向编译机，
/// 这是之前踩过的坑）。Python/MCP 侧读同一份文件，没有漂移。
const GUIDE_JSON: &str = include_str!("../../../agx/guide_questions.json");

/// 引导 session：当前阶段 + 已答 + 收敛后的 brief。
pub struct Guide {
    data: Value,
    stage: Option<String>,
    answers: serde_json::Map<String, Value>,
    freeform: String,
}

impl Guide {
    pub fn new() -> Self {
        let data = serde_json::from_str::<Value>(GUIDE_JSON)
            .ok()
            .unwrap_or_else(|| json!({
                "order": ["core_loop", "pace", "feedback", "extra"],
                "next": {"core_loop": "pace", "pace": "feedback",
                         "feedback": "extra", "extra": null},
                "skip_words": ["直接做", "随便", "都行", "skip", "auto", "默认"],
                "questions": {}
            }));
        let mut g = Guide {
            data,
            stage: None,
            answers: serde_json::Map::new(),
            freeform: String::new(),
        };
        g.stage = g.data["order"][0].as_str().map(|s| s.to_string());
        g
    }

    /// AI 主动问的第一个问题（带选项）。
    pub fn first_question(&self) -> Option<Value> {
        let first = self.data["order"][0].as_str()?;
        self.question_payload(first)
    }

    fn question_payload(&self, qid: &str) -> Option<Value> {
        let q = self.data["questions"].get(qid)?;
        let order = self.data["order"].as_array()?;
        let idx = order.iter().position(|v| v.as_str() == Some(qid)).unwrap_or(0) + 1;
        Some(json!({
            "id": qid,
            "ask": q.get("ask").cloned().unwrap_or(json!("")),
            "hint": q.get("hint").cloned().unwrap_or(json!("")),
            "options": q.get("options").cloned().unwrap_or(json!([])),
            "progress": format!("{}/{}", idx, order.len()),
        }))
    }

    /// 当前待答问题；None 表示收敛完成。
    pub fn current_question(&self) -> Option<Value> {
        match self.stage.as_deref() {
            None => None,
            Some("freeform") => Some(json!({
                "id": "freeform", "ask": "那就直接说说你脑子里的游戏吧——一句话就行",
                "hint": "", "options": [], "progress": "?"
            })),
            Some(s) => self.question_payload(s),
        }
    }

    fn is_skip(&self, v: &str) -> bool {
        self.data["skip_words"].as_array()
            .map(|a| a.iter().any(|x| x.as_str() == Some(v)))
            .unwrap_or(false)
    }

    /// 答一题：自动推进到下一问，返回 (status, 当前答案)。
    pub fn answer(&mut self, value: &str) -> (String, String) {
        let v = value.trim();
        if self.is_skip(v) {
            self.stage = None;
            return ("skipped".into(), self.brief());
        }
        match self.stage.as_deref() {
            None | Some("freeform") => {
                self.freeform = v.to_string();
                self.stage = None;
                return ("freeform".into(), self.brief());
            }
            Some(stage) => {
                self.answers.insert(stage.to_string(), json!(v));
                // 选了"我已有想法"→ 进入自由输入态
                let wants_freeform = self.data["questions"][stage]["options"]
                    .as_array()
                    .and_then(|opts| opts.iter().find(|o| o["id"].as_str() == Some(v)))
                    .and_then(|o| o.get("next").and_then(|n| n.as_str()))
                    == Some("freeform");
                if wants_freeform {
                    self.stage = Some("freeform".into());
                    return ("need_freeform".into(), "那就直接说说你脑子里的游戏吧".into());
                }
                self.stage = self.data["next"][stage].as_str().map(|s| s.to_string());
                ("answered".into(), v.to_string())
            }
        }
    }

    pub fn done(&self) -> bool {
        self.stage.is_none() && (!self.answers.is_empty() || !self.freeform.is_empty())
    }

    /// 收敛成一句话 brief，和 Python 版同构。
    pub fn brief(&self) -> String {
        if !self.freeform.is_empty() {
            return self.freeform.clone();
        }
        let get = |k: &str| self.answers.get(k).and_then(|v| v.as_str()).unwrap_or("");
        let mut parts: Vec<String> = Vec::new();
        let loop_desc = match get("core_loop") {
            "collect" => "到处跑着捡东西得分",
            "dodge" => "躲避追踪我的敌人",
            "survive" => "边捡东西边躲避敌人",
            _ => "跑动收集",
        };
        parts.push(loop_desc.to_string());
        match get("pace") {
            "chill" => parts.push("节奏舒缓".into()),
            "fast" => parts.push("节奏紧张快速".into()),
            _ => {}
        }
        match get("feedback") {
            "score_hp" => parts.push("显示分数和血量".into()),
            "score" => parts.push("屏幕显示分数".into()),
            "color" => parts.push("用颜色变化反馈，不要文字".into()),
            _ => {}
        }
        match get("extra") {
            "powerup" => parts.push("有加速道具".into()),
            "levels" => parts.push("分关卡逐渐变难".into()),
            _ => {}
        }
        format!("{}的 3D 小游戏", parts.join("，"))
    }

    /// 建议基因（给 gene_compose 参考）。
    pub fn suggested_genes(&self) -> Vec<String> {
        let mut genes: Vec<String> = Vec::new();
        for (qid, val) in &self.answers {
            let v = val.as_str().unwrap_or("");
            if let Some(opts) = self.data["questions"][qid]["options"].as_array() {
                for o in opts {
                    if o["id"].as_str() == Some(v) {
                        if let Some(gs) = o["genes"].as_array() {
                            for g in gs.iter().filter_map(|x| x.as_str()) {
                                let s = g.to_string();
                                if !genes.contains(&s) { genes.push(s); }
                            }
                        }
                    }
                }
            }
        }
        genes.sort();
        genes
    }
}

#[cfg(test)]
mod tests {
    use super::Guide;

    #[test]
    fn embedded_questions_not_empty() {
        // 打包成 .app 后也应读到完整问题库（编译期嵌入，不依赖运行时路径）
        let g = Guide::new();
        let q = g.first_question().expect("嵌入的问题库不能为空");
        assert_eq!(q["options"].as_array().unwrap().len(), 4);
        assert!(super::GUIDE_JSON.contains("agx-guide/1"));
    }

    #[test]
    fn ai_asks_first_closed_question() {
        let g = Guide::new();
        let q = g.first_question().unwrap();
        assert!(q["ask"].as_str().unwrap().contains("玩的感觉"));
        assert!(q["options"].as_array().unwrap().len() >= 4);
        assert_eq!(q["progress"], "1/4");
    }

    #[test]
    fn full_convergence() {
        let mut g = Guide::new();
        let _ = g.first_question();
        for ans in ["dodge", "fast", "score_hp", "none"] {
            g.answer(ans);
        }
        assert!(g.done());
        let brief = g.brief();
        assert!(brief.contains("躲"));
        assert!(brief.contains("血量"));
        assert!(g.suggested_genes().contains(&"core.chaser".to_string()));
    }

    #[test]
    fn skip_and_freeform() {
        let mut g = Guide::new();
        let _ = g.first_question();
        assert_eq!(g.answer("随便").0, "skipped");
        let mut g2 = Guide::new();
        let _ = g2.first_question();
        assert_eq!(g2.answer("free").0, "need_freeform");
        assert_eq!(g2.answer("太空射击").0, "freeform");
        assert_eq!(g2.brief(), "太空射击");
    }
}
