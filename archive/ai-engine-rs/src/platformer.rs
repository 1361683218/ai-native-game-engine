//! 2D 平台跳跃 —— 与 Python 版 platformer.py 逻辑完全一致。
//!
//! 注意 Python 的 `//` 是 floor 除法（对负数向下取整），Rust 的 `/` 向零截断。
//! 本关卡里 jitter 可能为负，所以 `jitter // 2` 必须用 floor_div 复现。

use serde_json::{json, Map, Value};

use crate::state::{Entity, World};

pub const SCALE: i64 = 256;
pub const WORLD_W: i64 = 320 * SCALE;
pub const WORLD_H: i64 = 180 * SCALE;

pub const GRAVITY: i64 = 18;
pub const MAX_FALL: i64 = 300;
pub const JUMP_VY: i64 = -220;
pub const MOVE_VX: i64 = 90;
pub const COYOTE_FRAMES: i64 = 4;
pub const JUMP_BUFFER: i64 = 4;

const PLAYER_W: i64 = 10 * SCALE;
const PLAYER_H: i64 = 14 * SCALE;

/// Python floor division: a // b
fn floor_div(a: i64, b: i64) -> i64 {
    let q = a / b;
    let r = a % b;
    if r != 0 && ((r < 0) != (b < 0)) {
        q - 1
    } else {
        q
    }
}

fn comp(pairs: Vec<(&str, Value)>) -> Map<String, Value> {
    pairs
        .into_iter()
        .map(|(k, v)| (k.to_string(), v))
        .collect()
}

pub fn build_level(world: &mut World) {
    let ground_y = 156 * SCALE;

    world.spawn(comp(vec![
        ("kind", json!("platform")),
        ("x", json!(0)),
        ("y", json!(ground_y)),
        ("w", json!(WORLD_W)),
        ("h", json!(24 * SCALE)),
        ("solid", json!(true)),
    ]));

    for (i, base_x) in [60i64, 130, 205].iter().enumerate() {
        let jitter = world.random_int(-8, 9) * SCALE / 4;
        world.spawn(comp(vec![
            ("kind", json!("platform")),
            ("x", json!(base_x * SCALE + jitter)),
            ("y", json!((120 - (i as i64) * 6) * SCALE + floor_div(jitter, 2))),
            ("w", json!(42 * SCALE)),
            ("h", json!(4 * SCALE)),
            ("solid", json!(true)),
        ]));
    }

    let goal_x = 288 * SCALE;
    world.spawn(comp(vec![
        ("kind", json!("goal")),
        ("x", json!(goal_x)),
        ("y", json!(ground_y - 18 * SCALE)),
        ("w", json!(16 * SCALE)),
        ("h", json!(18 * SCALE)),
    ]));

    world.spawn(comp(vec![
        ("kind", json!("player")),
        ("x", json!(12 * SCALE)),
        ("y", json!(ground_y - PLAYER_H)),
        ("w", json!(PLAYER_W)),
        ("h", json!(PLAYER_H)),
        ("vx", json!(0)),
        ("vy", json!(0)),
        ("on_ground", json!(true)),
        ("coyote", json!(COYOTE_FRAMES)),
        ("jump_buffer", json!(0)),
        ("facing", json!(1)),
    ]));

    world.status = "running".to_string();
    world.tick = 0;
}

/// 轻量几何体。物理循环只处理这 4 个 i64，不碰 serde_json::Map，
/// 因此不需要克隆整个实体，也没有每帧的字符串键哈希开销。
#[derive(Clone, Copy, Default)]
struct Geom {
    x: i64,
    y: i64,
    w: i64,
    h: i64,
}

impl Geom {
    fn of(entity: &Entity) -> Self {
        Self {
            x: entity.get_i64("x"),
            y: entity.get_i64("y"),
            w: entity.get_i64("w"),
            h: entity.get_i64("h"),
        }
    }

    fn overlaps(self, other: Geom) -> bool {
        self.x < other.x + other.w
            && self.x + self.w > other.x
            && self.y < other.y + other.h
            && self.y + self.h > other.y
    }
}

struct MoveResult {
    geom: Geom,
    vx: i64,
    vy: i64,
    on_ground: bool,
    coyote: i64,
}

fn move_axis(geom: Geom, solids: &[Geom], axis: &str, delta: i64, state: &mut MoveResult) {
    let mut g = geom;
    if axis == "x" {
        g.x += delta;
    } else {
        g.y += delta;
    }

    for solid in solids {
        if !g.overlaps(*solid) {
            continue;
        }
        if axis == "x" {
            if delta > 0 {
                g.x = solid.x - g.w;
            } else if delta < 0 {
                g.x = solid.x + solid.w;
            }
            state.vx = 0;
        } else if delta > 0 {
            g.y = solid.y - g.h;
            state.vy = 0;
            state.on_ground = true;
            state.coyote = COYOTE_FRAMES;
        } else if delta < 0 {
            g.y = solid.y + solid.h;
            state.vy = 0;
        }
    }
    state.geom = g;
}

#[derive(Clone, Copy, Default, Debug)]
pub struct Inputs {
    pub left: bool,
    pub right: bool,
    pub jump: bool,
}

pub fn step(world: &mut World, inputs: Inputs) {
    if world.status != "running" {
        return;
    }
    if world.first("player").is_none() {
        world.status = "dead".to_string();
        return;
    }

    // 平台几何快照：这是一个小数组（本关卡 4 个平台），用栈上 Vec 即可，
    // 绝对避免克隆 serde_json::Map（那是之前性能倒退的根源）。
    let solids: Vec<Geom> = world
        .all(Some("platform"))
        .iter()
        .filter(|e| e.get_bool("solid"))
        .map(|e| Geom::of(e))
        .collect();

    let player_id = world.first("player").expect("player checked above").id;
    let goal = world.first("goal").map(Geom::of);

    // 取出玩家的可变引用，全程只操作这一个实体
    let player = world
        .entities_iter_mut()
        .find(|e| e.id == player_id)
        .expect("player still exists");

    let mut state = MoveResult {
        geom: Geom::of(player),
        vx: player.get_i64("vx"),
        vy: player.get_i64("vy"),
        on_ground: player.get_bool("on_ground"),
        coyote: player.get_i64("coyote"),
    };
    let mut facing = player.get_i64("facing");
    let mut jump_buffer = player.get_i64("jump_buffer");

    // --- 输入 ---
    if inputs.right && !inputs.left {
        state.vx = MOVE_VX;
        facing = 1;
    } else if inputs.left && !inputs.right {
        state.vx = -MOVE_VX;
        facing = -1;
    } else {
        state.vx = 0;
    }

    if inputs.jump {
        jump_buffer = JUMP_BUFFER;
    } else {
        jump_buffer = (jump_buffer - 1).max(0);
    }

    let can_jump = state.on_ground || state.coyote > 0;
    if jump_buffer > 0 && can_jump {
        state.vy = JUMP_VY;
        jump_buffer = 0;
        state.coyote = 0;
        state.on_ground = false;
    }

    // --- 物理 ---
    state.on_ground = false;
    state.coyote = (state.coyote - 1).max(0);
    state.vy = (state.vy + GRAVITY).min(MAX_FALL);

    let vx = state.vx;
    let vy = state.vy;
    move_axis(state.geom, &solids, "x", vx, &mut state);
    move_axis(state.geom, &solids, "y", vy, &mut state);

    // --- 写回 ---
    player.set_i64("x", state.geom.x);
    player.set_i64("y", state.geom.y);
    player.set_i64("vx", state.vx);
    player.set_i64("vy", state.vy);
    player.set_bool("on_ground", state.on_ground);
    player.set_i64("coyote", state.coyote);
    player.set_i64("jump_buffer", jump_buffer);
    player.set_i64("facing", facing);

    // --- 边界与胜负 ---
    if state.geom.y > WORLD_H + 8 * SCALE {
        world.status = "dead".to_string();
        return;
    }

    if let Some(goal_geom) = goal {
        if state.geom.overlaps(goal_geom) {
            world.status = "won".to_string();
        }
    }

    world.tick += 1;
}
