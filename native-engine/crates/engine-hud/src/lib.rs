//! HUD 文本层（v8.0）——为"中等游戏"提供分数/血量/关卡的可见反馈。
//! 不用外部字体文件：内置 5×7 位图字模（ASCII 32-126），零依赖、跨平台一致。
//! 输出 RGBA 覆盖层，renderer 在 composite 后以 LoadOp::Load 叠加。

use serde_json::Value;
use std::collections::BTreeMap;

/// 一条 HUD 文本
#[derive(Clone, Debug)]
pub struct HudText {
    pub id: String,
    pub text: String,
    pub x: f32,   // 归一化 0..1（左上原点）
    pub y: f32,
    pub scale: f32,
    pub color: [f32; 3],
    pub bg: bool,  // 是否画半透明底板（提升可读性）
}

impl HudText {
    pub fn new(id: impl Into<String>, text: impl Into<String>, x: f32, y: f32) -> Self {
        Self { id: id.into(), text: text.into(), x, y, scale: 2.0,
               color: [1.0, 1.0, 1.0], bg: true }
    }
}

/// HUD 状态：id → 文本。VM 的 hud_text/hud_bar 写入，renderer 读取渲染。
#[derive(Clone, Debug, Default)]
pub struct HudState {
    texts: BTreeMap<String, HudText>,
}

impl HudState {
    pub fn set(&mut self, t: HudText) { self.texts.insert(t.id.clone(), t); }
    pub fn remove(&mut self, id: &str) { self.texts.remove(id); }
    pub fn get(&self, id: &str) -> Option<&HudText> { self.texts.get(id) }
    pub fn items(&self) -> Vec<&HudText> { self.texts.values().collect() }
    pub fn len(&self) -> usize { self.texts.len() }
    pub fn is_empty(&self) -> bool { self.texts.is_empty() }

    pub fn to_json(&self) -> Value {
        serde_json::json!(self.texts.values().map(|t| serde_json::json!({
            "id": t.id, "text": t.text, "x": t.x, "y": t.y,
            "scale": t.scale, "color": t.color, "bg": t.bg,
        })).collect::<Vec<_>>())
    }
}

/// 5×7 位图字体：每个字符 7 行，每行 5 bit（高位在左）。
/// 只覆盖游戏 HUD 常用字符：空格、0-9、A-Z、少量符号。
pub mod font {
    pub const WIDTH: usize = 5;
    pub const HEIGHT: usize = 7;

    /// 返回字符的 7 行位图（每行 5 bit）；不支持的字符返回 '?'。
    pub fn glyph(c: u8) -> [u8; 7] {
        let c = c.to_ascii_uppercase();
        match c {
            b' ' => [0,0,0,0,0,0,0],
            b'0' => [0x0E,0x11,0x13,0x15,0x19,0x11,0x0E],
            b'1' => [0x04,0x0C,0x04,0x04,0x04,0x04,0x0E],
            b'2' => [0x0E,0x11,0x01,0x02,0x04,0x08,0x1F],
            b'3' => [0x1F,0x02,0x04,0x02,0x01,0x11,0x0E],
            b'4' => [0x02,0x06,0x0A,0x12,0x1F,0x02,0x02],
            b'5' => [0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E],
            b'6' => [0x06,0x08,0x10,0x1E,0x11,0x11,0x0E],
            b'7' => [0x1F,0x01,0x02,0x04,0x08,0x08,0x08],
            b'8' => [0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E],
            b'9' => [0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C],
            b'A' => [0x0E,0x11,0x11,0x1F,0x11,0x11,0x11],
            b'B' => [0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E],
            b'C' => [0x0E,0x11,0x10,0x10,0x10,0x11,0x0E],
            b'D' => [0x1E,0x11,0x11,0x11,0x11,0x11,0x1E],
            b'E' => [0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F],
            b'F' => [0x1F,0x10,0x10,0x1E,0x10,0x10,0x10],
            b'G' => [0x0E,0x11,0x10,0x17,0x11,0x11,0x0E],
            b'H' => [0x11,0x11,0x11,0x1F,0x11,0x11,0x11],
            b'I' => [0x0E,0x04,0x04,0x04,0x04,0x04,0x0E],
            b'J' => [0x07,0x02,0x02,0x02,0x02,0x12,0x0C],
            b'K' => [0x11,0x12,0x14,0x18,0x14,0x12,0x11],
            b'L' => [0x10,0x10,0x10,0x10,0x10,0x10,0x1F],
            b'M' => [0x11,0x1B,0x15,0x15,0x11,0x11,0x11],
            b'N' => [0x11,0x19,0x15,0x13,0x11,0x11,0x11],
            b'O' => [0x0E,0x11,0x11,0x11,0x11,0x11,0x0E],
            b'P' => [0x1E,0x11,0x11,0x1E,0x10,0x10,0x10],
            b'Q' => [0x0E,0x11,0x11,0x11,0x15,0x12,0x0D],
            b'R' => [0x1E,0x11,0x11,0x1E,0x14,0x12,0x11],
            b'S' => [0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E],
            b'T' => [0x1F,0x04,0x04,0x04,0x04,0x04,0x04],
            b'U' => [0x11,0x11,0x11,0x11,0x11,0x11,0x0E],
            b'V' => [0x11,0x11,0x11,0x11,0x11,0x0A,0x04],
            b'W' => [0x11,0x11,0x11,0x15,0x15,0x1B,0x11],
            b'X' => [0x11,0x11,0x0A,0x04,0x0A,0x11,0x11],
            b'Y' => [0x11,0x11,0x0A,0x04,0x04,0x04,0x04],
            b'Z' => [0x1F,0x01,0x02,0x04,0x08,0x10,0x1F],
            b':' => [0x00,0x04,0x04,0x00,0x04,0x04,0x00],
            b'/' => [0x01,0x01,0x02,0x04,0x08,0x10,0x10],
            b'-' => [0x00,0x00,0x00,0x1F,0x00,0x00,0x00],
            b'.' => [0x00,0x00,0x00,0x00,0x00,0x0C,0x0C],
            b'!' => [0x04,0x04,0x04,0x04,0x04,0x00,0x04],
            b'%' => [0x19,0x19,0x02,0x04,0x08,0x13,0x13],
            b'+' => [0x00,0x04,0x04,0x1F,0x04,0x04,0x00],
            b'#' => [0x0A,0x1F,0x0A,0x0A,0x1F,0x0A,0x00],
            _ => [0x11,0x11,0x1F,0x11,0x11,0x11,0x0E], // '?'
        }
    }
}

/// 把一条文本渲染成 RGBA 像素（CPU 端，供 renderer 上传纹理或测试用）。
/// 返回 (宽, 高, RGBA bytes)，透明背景。
pub fn render_text(text: &str, scale: usize, color: [u8; 3]) -> (usize, usize, Vec<u8>) {
    let chars: Vec<u8> = text.bytes().filter(|&c| c >= 32 && c <= 126).collect();
    let cw = font::WIDTH * scale;
    let ch = font::HEIGHT * scale;
    let gap = scale;
    let w = if chars.is_empty() { 0 } else { chars.len() * (cw + gap) - gap };
    let h = ch;
    let mut px = vec![0u8; w * h * 4];
    for (i, c) in chars.iter().enumerate() {
        let g = font::glyph(*c);
        for row in 0..font::HEIGHT {
            for col in 0..font::WIDTH {
                if g[row] & (1 << (font::WIDTH - 1 - col)) == 0 { continue; }
                for sy in 0..scale {
                    for sx in 0..scale {
                        let x = i * (cw + gap) + col * scale + sx;
                        let y = row * scale + sy;
                        if x >= w || y >= h { continue; }
                        let o = (y * w + x) * 4;
                        px[o] = color[0]; px[o+1] = color[1]; px[o+2] = color[2];
                        px[o+3] = 255;
                    }
                }
            }
        }
    }
    (w, h, px)
}

/// 把多条 HUD 合成到一张 RGBA canvas（归一化坐标 → 像素）。
/// renderer 一次上传一次 draw，避免每条文字一个 pass。
pub fn compose_canvas(texts: &[HudText], width: usize, height: usize,
                      scale: usize) -> Vec<u8> {
    let mut px = vec![0u8; width * height * 4];
    for t in texts {
        let color = [(t.color[0].clamp(0.0,1.0) * 255.0) as u8,
                     (t.color[1].clamp(0.0,1.0) * 255.0) as u8,
                     (t.color[2].clamp(0.0,1.0) * 255.0) as u8];
        let (w, h, glyphs) = render_text(&t.text, scale, color);
        let ox = (t.x.clamp(0.0, 1.0) * width as f32) as usize;
        let oy = (t.y.clamp(0.0, 1.0) * height as f32) as usize;
        // 半透明底板：让文字在亮背景上也看得清（用户可选 bg=false 关掉）
        if t.bg && w > 0 && h > 0 {
            let pad = scale;
            for y in oy.saturating_sub(pad)..(oy + h + pad).min(height) {
                for x in ox.saturating_sub(pad)..(ox + w + pad).min(width) {
                    let o = (y * width + x) * 4;
                    px[o] = 12; px[o+1] = 14; px[o+2] = 18; px[o+3] = 170;
                }
            }
        }
        for y in 0..h.min(height.saturating_sub(oy)) {
            for x in 0..w.min(width.saturating_sub(ox)) {
                let src = (y * w + x) * 4;
                if glyphs[src + 3] == 0 { continue; }
                let dst = ((oy + y) * width + (ox + x)) * 4;
                px[dst] = glyphs[src];
                px[dst+1] = glyphs[src+1];
                px[dst+2] = glyphs[src+2];
                px[dst+3] = 255;
            }
        }
    }
    px
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn glyph_covers_digits_and_letters() {
        for c in b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ:/-+ ".iter() {
            let g = font::glyph(*c);
            assert_eq!(g.len(), 7);
            assert!(g.iter().any(|&row| row != 0) || *c == b' ');
        }
    }

    #[test]
    fn render_text_produces_rgba() {
        let (w, h, px) = render_text("SCORE 42", 2, [255, 255, 255]);
        assert_eq!(h, font::HEIGHT * 2);
        assert!(w > 0);
        assert_eq!(px.len(), w * h * 4);
        assert!(px.iter().any(|&v| v == 255), "应有可见像素");
    }

    #[test]
    fn hud_state_set_remove() {
        let mut s = HudState::default();
        s.set(HudText::new("score", "SCORE 0", 0.02, 0.02));
        assert_eq!(s.len(), 1);
        s.set(HudText::new("score", "SCORE 1", 0.02, 0.02));
        assert_eq!(s.len(), 1, "同 id 应覆盖");
        assert_eq!(s.get("score").unwrap().text, "SCORE 1");
        s.remove("score");
        assert!(s.is_empty());
    }

    #[test]
    fn compose_canvas_blends_texts() {
        let mut s = HudState::default();
        s.set(HudText::new("a", "SCORE 1", 0.05, 0.1));
        s.set(HudText::new("b", "HP 3", 0.05, 0.2));
        let items: Vec<_> = s.items().into_iter().cloned().collect();
        let px = compose_canvas(&items, 640, 360, 2);
        assert_eq!(px.len(), 640 * 360 * 4);
        assert!(px.iter().any(|&v| v == 255), "应有文字像素");
    }

    #[test]
    fn hud_state_serializes() {
        let mut s = HudState::default();
        s.set(HudText::new("hp", "HP 3/5", 0.02, 0.08));
        let j = s.to_json();
        assert_eq!(j[0]["id"], "hp");
        assert_eq!(j[0]["text"], "HP 3/5");
    }
}
