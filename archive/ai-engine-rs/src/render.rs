//! ASCII 渲染层 —— 与 Python render.py 逐字符一致。
//!
//! 纯函数，只读世界状态，不修改实体，不参与状态哈希。
//! 世界 320x180 定点单位 → 80x24 字符网格。

use crate::state::World;

pub const GRID_W: usize = 80;
pub const GRID_H: usize = 24;
const WORLD_W: i64 = 320;
const WORLD_H: i64 = 180;

const CHAR_PLAYER: char = '@';
const CHAR_PLATFORM: char = '#';
const CHAR_GOAL: char = 'G';
const CHAR_EMPTY: char = '.';

fn priority(c: char) -> u8 {
    match c {
        CHAR_PLAYER => 3,
        CHAR_GOAL => 2,
        CHAR_PLATFORM => 1,
        _ => 0,
    }
}

fn cell(x: i64, y: i64) -> (usize, usize) {
    let col = (x * GRID_W as i64 / (WORLD_W * 256)) as usize;
    let row = (y * GRID_H as i64 / (WORLD_H * 256)) as usize;
    (col, row)
}

fn draw(grid: &mut [Vec<char>], char: char, x: i64, y: i64, w: i64, h: i64) {
    let (mut col0, mut row0) = cell(x, y);
    let (mut col1, mut row1) = cell(x + w, y + h);
    col0 = col0.min(GRID_W - 1);
    col1 = col1.clamp(col0 + 1, GRID_W);
    row0 = row0.min(GRID_H - 1);
    row1 = row1.clamp(row0 + 1, GRID_H);

    for row in row0..row1 {
        for col in col0..col1 {
            if priority(char) >= priority(grid[row][col]) {
                grid[row][col] = char;
            }
        }
    }
}

pub fn render(world: &World) -> String {
    let mut grid = vec![vec![CHAR_EMPTY; GRID_W]; GRID_H];

    for entity in world.all(Some("platform")) {
        draw(
            &mut grid,
            CHAR_PLATFORM,
            entity.get_i64("x"),
            entity.get_i64("y"),
            entity.get_i64("w"),
            entity.get_i64("h"),
        );
    }
    for entity in world.all(Some("goal")) {
        draw(
            &mut grid,
            CHAR_GOAL,
            entity.get_i64("x"),
            entity.get_i64("y"),
            entity.get_i64("w"),
            entity.get_i64("h"),
        );
    }
    for entity in world.all(Some("player")) {
        draw(
            &mut grid,
            CHAR_PLAYER,
            entity.get_i64("x"),
            entity.get_i64("y"),
            entity.get_i64("w"),
            entity.get_i64("h"),
        );
    }

    grid.into_iter()
        .map(|row| row.into_iter().collect::<String>())
        .collect::<Vec<_>>()
        .join("\n")
}

const ANSI_PLAYER: &str = "\x1b[36m";
const ANSI_PLATFORM: &str = "\x1b[34m";
const ANSI_GOAL: &str = "\x1b[33m";
const ANSI_EMPTY: &str = "\x1b[90m";
const ANSI_RESET: &str = "\x1b[0m";

fn ansi_color(c: char) -> &'static str {
    match c {
        CHAR_PLAYER => ANSI_PLAYER,
        CHAR_PLATFORM => ANSI_PLATFORM,
        CHAR_GOAL => ANSI_GOAL,
        _ => ANSI_EMPTY,
    }
}

/// 彩色 ANSI 渲染。按连续段批量上色，避免每字符一次颜色切换。
/// 仍然是纯函数、只读状态、不进入状态哈希。
pub fn render_ansi(world: &World) -> String {
    let plain = render(world);
    let mut out = String::new();
    for line in plain.lines() {
        let mut current: Option<char> = None;
        let mut buffer = String::new();
        for c in line.chars() {
            if Some(c) != current {
                if !buffer.is_empty() {
                    out.push_str(ansi_color(current.unwrap_or(CHAR_EMPTY)));
                    out.push_str(&buffer);
                    out.push_str(ANSI_RESET);
                    buffer.clear();
                }
                current = Some(c);
            }
            buffer.push(c);
        }
        if !buffer.is_empty() {
            out.push_str(ansi_color(current.unwrap_or(CHAR_EMPTY)));
            out.push_str(&buffer);
            out.push_str(ANSI_RESET);
        }
        out.push('\n');
    }
    // 去掉最后多出的换行
    out.pop();
    out
}
