//! 世界状态：ECS 容器 + 规范化导出 + SHA256 状态哈希。
//!
//! 与 Python 版 state.py 的协议完全一致：
//! - 实体按 id 排序
//! - JSON 键按字母序（serde_json 默认 BTreeMap 排序）
//! - 紧凑分隔符 (",", ":")
//! - 所有数字是 i64（Python 的 int），不用浮点
//!
//! 只要两边对同一输入算出同一哈希，就证明状态协议是语言无关的。

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

use crate::rng;

#[derive(Clone, Debug)]
pub struct Entity {
    pub id: i64,
    pub components: Map<String, Value>,
}

impl Entity {
    fn new(id: i64, components: Map<String, Value>) -> Self {
        Self { id, components }
    }

    pub fn get(&self, key: &str) -> Option<&Value> {
        self.components.get(key)
    }

    pub fn get_i64(&self, key: &str) -> i64 {
        self.components
            .get(key)
            .and_then(Value::as_i64)
            .unwrap_or(0)
    }

    pub fn get_bool(&self, key: &str) -> bool {
        self.components
            .get(key)
            .and_then(Value::as_bool)
            .unwrap_or(false)
    }

    pub fn set(&mut self, key: &str, value: Value) {
        self.components.insert(key.to_string(), value);
    }

    pub fn set_i64(&mut self, key: &str, value: i64) {
        self.set(key, json!(value));
    }

    pub fn set_bool(&mut self, key: &str, value: bool) {
        self.set(key, json!(value));
    }

    pub fn to_value(&self) -> Value {
        let mut obj = Map::new();
        obj.insert("id".to_string(), json!(self.id));
        for (k, v) in &self.components {
            obj.insert(k.clone(), v.clone());
        }
        Value::Object(obj)
    }
}

pub struct World {
    pub seed: i64,
    pub rng_state: u32,
    pub tick: i64,
    pub status: String,
    entities: Vec<Entity>,
    next_id: i64,
}

impl World {
    pub fn new(seed: i64) -> Self {
        // Python 版: seed & 0xFFFFFFFF
        let masked = (seed as u64 & rng::MASK as u64) as i64;
        Self {
            seed: masked,
            rng_state: masked as u32,
            tick: 0,
            status: "running".to_string(),
            entities: Vec::new(),
            next_id: 1,
        }
    }

    pub fn spawn(&mut self, components: Map<String, Value>) -> i64 {
        let id = self.next_id;
        self.next_id += 1;
        self.entities.push(Entity::new(id, components));
        id
    }

    pub fn destroy(&mut self, entity_id: i64) {
        self.entities.retain(|e| e.id != entity_id);
    }

    /// 清空所有实体并重置计时，用于加载生成的关卡。
    pub fn clear(&mut self) {
        self.entities.clear();
        self.next_id = 1;
        self.tick = 0;
        self.status = "running".to_string();
        // 与 Python World(seed) 一致：RNG 状态回到种子初值
        self.rng_state = self.seed as u32;
    }

    pub fn all(&self, kind: Option<&str>) -> Vec<&Entity> {
        let mut found: Vec<&Entity> = self
            .entities
            .iter()
            .filter(|e| kind.map_or(true, |k| {
                e.get("kind").and_then(Value::as_str) == Some(k)
            }))
            .collect();
        found.sort_by_key(|e| e.id);
        found
    }

    pub fn first(&self, kind: &str) -> Option<&Entity> {
        self.all(Some(kind)).first().copied()
    }

    pub fn first_mut(&mut self, kind: &str) -> Option<&mut Entity> {
        let id = self.first(kind).map(|e| e.id)?;
        self.entities.iter_mut().find(|e| e.id == id)
    }

    pub fn entities_iter_mut(&mut self) -> impl Iterator<Item = &mut Entity> {
        self.entities.iter_mut()
    }

    pub fn random_int(&mut self, low: i64, high: i64) -> i64 {
        let (value, new_state) = rng::next_int(self.rng_state, low, high);
        self.rng_state = new_state;
        value
    }

    pub fn entity_count(&self) -> usize {
        self.entities.len()
    }

    pub fn export(&self) -> Value {
        let mut root = Map::new();
        root.insert("tick".to_string(), json!(self.tick));
        root.insert("seed".to_string(), json!(self.seed));
        root.insert("rng_state".to_string(), json!(self.rng_state));
        root.insert("status".to_string(), json!(self.status));
        root.insert("next_id".to_string(), json!(self.next_id));
        let entities: Vec<Value> = self.all(None).iter().map(|e| e.to_value()).collect();
        root.insert("entities".to_string(), Value::Array(entities));
        Value::Object(root)
    }

    pub fn state_bytes(&self) -> Vec<u8> {
        // serde_json::to_string produces compact output with sorted keys
        // because Map is a BTreeMap underneath.
        serde_json::to_string(&self.export())
            .expect("state must serialize")
            .into_bytes()
    }

    pub fn state_hash(&self) -> String {
        let mut hasher = Sha256::new();
        hasher.update(self.state_bytes());
        format!("{:x}", hasher.finalize())
    }
}
