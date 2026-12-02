//! 音频子系统（v7.6）——纯 stdlib 的 WAV 解码 + 混音。
//!
//! 为什么不用 rodio/cpal：引擎是离屏/可导出架构，不绑定系统音频设备。
//! 本 crate 只做「音效 → PCM 样本」，播放交给 window/studio 层或导出到 WAV 文件。
//! 这样离屏渲染、AI 自检、视频导出都能用同一套音频逻辑。
//!
//! AI 侧：AGX 的 audio_play("coin") 进 VM events，由运行时消费本 crate 播放。

pub mod player;

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

/// 解码后的单声道 PCM（44.1kHz i16 归一化到 f32 [-1,1]）
#[derive(Clone, Debug)]
pub struct Sound {
    pub name: String,
    pub samples: Vec<f32>,
    pub sample_rate: u32,
}

impl Sound {
    pub fn duration(&self) -> f64 {
        self.samples.len() as f64 / self.sample_rate as f64
    }
}

/// 一次播放请求（AI 的 audio_play 事件 → 这里）
#[derive(Clone, Debug)]
pub struct PlayEvent {
    pub sound: String,
    /// 声源到听者的距离（空间衰减：distance=0 原音量，>=falloff 静音）
    pub distance: f32,
    pub volume: f32,
    pub falloff: f32,
}

impl PlayEvent {
    pub fn new(sound: impl Into<String>) -> Self {
        Self { sound: sound.into(), distance: 0.0, volume: 1.0, falloff: 20.0 }
    }
}

/// 音效库：从目录加载全部 WAV，按文件名（去扩展名）索引。
pub struct AudioLibrary {
    sounds: HashMap<String, Sound>,
    dir: PathBuf,
}

impl AudioLibrary {
    /// 加载目录（不存在时返回空库，不 panic——AI 自检要能优雅降级）
    pub fn load(dir: impl AsRef<Path>) -> Self {
        let dir = dir.as_ref().to_path_buf();
        let mut sounds = HashMap::new();
        if let Ok(entries) = fs::read_dir(&dir) {
            for e in entries.flatten() {
                let p = e.path();
                if p.extension().and_then(|x| x.to_str()) != Some("wav") { continue; }
                if let Some(name) = p.file_stem().and_then(|x| x.to_str()) {
                    if let Ok(s) = decode_wav(&p) {
                        sounds.insert(name.to_string(), s);
                    }
                }
            }
        }
        Self { sounds, dir }
    }

    pub fn names(&self) -> Vec<String> {
        let mut v: Vec<_> = self.sounds.keys().cloned().collect();
        v.sort();
        v
    }

    pub fn len(&self) -> usize { self.sounds.len() }
    pub fn is_empty(&self) -> bool { self.sounds.is_empty() }
    pub fn dir(&self) -> &Path { &self.dir }

    pub fn get(&self, name: &str) -> Option<&Sound> {
        // 支持 "coin" → "gm_coin" 的短名（AI 写游戏时更自然）
        self.sounds.get(name)
            .or_else(|| self.sounds.get(&format!("gm_{}", name)))
    }

    /// 把一组播放事件混成一段 PCM（空间衰减 + 限幅）。
    /// 返回 44.1kHz mono f32 样本；导出 WAV 用 write_wav()。
    pub fn mix(&self, events: &[PlayEvent], max_duration: f64) -> Vec<f32> {
        let rate = 44100usize;
        let n = (rate as f64 * max_duration.max(0.0)) as usize;
        let mut out = vec![0.0f32; n];
        for ev in events {
            let Some(s) = self.get(&ev.sound) else { continue };
            // 线性距离衰减：0 → 1.0，falloff → 0
            let atten = (1.0 - (ev.distance / ev.falloff.max(1e-3)).min(1.0)).max(0.0);
            let gain = ev.volume * atten;
            if gain <= 0.0 { continue; }
            let take = s.samples.len().min(out.len());
            // 重采样（库里都是 44.1k，预留其它采样率）
            let ratio = s.sample_rate as f64 / rate as f64;
            for i in 0..take {
                let src = ((i as f64 * ratio) as usize).min(s.samples.len() - 1);
                out[i] += s.samples[src] * gain;
            }
        }
        // 软限幅（tanh），避免多音效叠加削波
        for x in &mut out { *x = x.tanh(); }
        out
    }
}

/// 最小 WAV 解码：只支持 PCM 16-bit（库里全是这个格式）。
/// 不支持的格式返回 Err，不 panic——引擎不能因一个坏音频文件崩。
pub fn decode_wav(path: &Path) -> Result<Sound, String> {
    let b = fs::read(path).map_err(|e| format!("读 {} 失败: {}", path.display(), e))?;
    if b.len() < 44 || &b[0..4] != b"RIFF" || &b[8..12] != b"WAVE" {
        return Err("不是合法 WAV (RIFF/WAVE)".into());
    }
    let mut pos = 12usize;
    let mut channels = 1u16;
    let mut rate = 44100u32;
    let mut bits = 16u16;
    let mut data: Option<&[u8]> = None;
    while pos + 8 <= b.len() {
        let id = &b[pos..pos + 4];
        let len = u32::from_le_bytes([b[pos+4], b[pos+5], b[pos+6], b[pos+7]]) as usize;
        let body = &b[pos + 8..(pos + 8 + len).min(b.len())];
        match id {
            b"fmt " if body.len() >= 16 => {
                channels = u16::from_le_bytes([body[2], body[3]]);
                rate = u32::from_le_bytes([body[4], body[5], body[6], body[7]]);
                bits = u16::from_le_bytes([body[14], body[15]]);
            }
            b"data" => data = Some(body),
            _ => {}
        }
        pos += 8 + len + (len % 2);
    }
    let data = data.ok_or("WAV 缺 data chunk")?;
    if bits != 16 { return Err(format!("只支持 16-bit PCM，实际 {}", bits)); }
    let bytes_per_sample = 2 * channels as usize;
    let count = data.len() / bytes_per_sample;
    let mut samples = Vec::with_capacity(count);
    for i in 0..count {
        let off = i * bytes_per_sample;
        let v = i16::from_le_bytes([data[off], data[off + 1]]);
        // 多声道取平均转单声道
        let mut sum = 0i32;
        for c in 0..channels as usize {
            let o = off + c * 2;
            if o + 1 < data.len() {
                sum += i16::from_le_bytes([data[o], data[o + 1]]) as i32;
            }
        }
        let mono = sum / channels as i32;
        samples.push(mono as f32 / 32768.0);
    }
    let name = path.file_stem().and_then(|x| x.to_str()).unwrap_or("?").to_string();
    Ok(Sound { name, samples, sample_rate: rate })
}

/// 写 16-bit mono WAV（导出混音结果 / AI 自检听效果）
pub fn write_wav(path: &Path, samples: &[f32], rate: u32) -> Result<(), String> {
    let mut bytes = Vec::with_capacity(44 + samples.len() * 2);
    bytes.extend_from_slice(b"RIFF");
    let data_len = (samples.len() * 2) as u32;
    bytes.extend_from_slice(&(36 + data_len).to_le_bytes());
    bytes.extend_from_slice(b"WAVEfmt ");
    bytes.extend_from_slice(&16u32.to_le_bytes());  // fmt chunk size
    bytes.extend_from_slice(&1u16.to_le_bytes());   // PCM
    bytes.extend_from_slice(&1u16.to_le_bytes());   // mono
    bytes.extend_from_slice(&rate.to_le_bytes());
    bytes.extend_from_slice(&(rate * 2).to_le_bytes());
    bytes.extend_from_slice(&2u16.to_le_bytes());
    bytes.extend_from_slice(&16u16.to_le_bytes());
    bytes.extend_from_slice(b"data");
    bytes.extend_from_slice(&data_len.to_le_bytes());
    for &s in samples {
        let v = (s.clamp(-1.0, 1.0) * 32767.0) as i16;
        bytes.extend_from_slice(&v.to_le_bytes());
    }
    fs::write(path, bytes).map_err(|e| format!("写 {} 失败: {}", path.display(), e))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn load_library_and_get_short_name() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/sfx");
        let lib = AudioLibrary::load(&dir);
        assert!(lib.len() >= 8, "应有至少 8 个音效，实际 {}", lib.len());
        assert!(lib.get("coin").is_some(), "coin 应能解析到 gm_coin");
        assert!(lib.get("gm_jump").is_some());
    }

    #[test]
    fn decode_and_duration() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/sfx/gm_coin.wav");
        let s = decode_wav(&dir).unwrap();
        assert_eq!(s.sample_rate, 44100);
        assert!((s.duration() - 0.42).abs() < 0.05, "金币音效应约 0.42s");
    }

    #[test]
    fn mix_distance_attenuation() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/sfx");
        let lib = AudioLibrary::load(&dir);
        let near = vec![PlayEvent::new("coin")];
        let mut far = vec![PlayEvent::new("coin")];
        far[0].distance = 100.0; // 超出 falloff → 静音
        let a = lib.mix(&near, 0.5);
        let b = lib.mix(&far, 0.5);
        let peak = |v: &[f32]| v.iter().map(|x| x.abs()).fold(0.0f32, f32::max);
        assert!(peak(&a) > 0.1, "近处应有声");
        assert!(peak(&b) == 0.0, "远处应静音");
    }

    #[test]
    fn wav_roundtrip() {
        let samples = vec![0.0f32, 0.5, -0.5, 1.0, -1.0];
        let p = std::env::temp_dir().join("engine_audio_roundtrip.wav");
        write_wav(&p, &samples, 44100).unwrap();
        let s = decode_wav(&p).unwrap();
        assert_eq!(s.samples.len(), samples.len());
        for (a, b) in s.samples.iter().zip(samples.iter()) {
            assert!((a - b).abs() < 0.001);
        }
        let _ = fs::remove_file(p);
    }
}
