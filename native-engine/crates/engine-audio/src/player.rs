//! 音效播放器：用系统播放器播放 WAV，零 cpal/alsa 依赖。
//! macOS: afplay / Linux: aplay 或 paplay / Windows: powershell SoundPlayer。
//! 找不到播放器时静默降级（离屏/CI 不崩），并可通过 AudioPlayer::last_error() 查。

use super::{AudioLibrary, PlayEvent};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Instant;

#[derive(Clone, Debug)]
pub struct PlaybackLog {
    pub sound: String,
    pub path: PathBuf,
    pub at: Instant,
}

/// 音效播放器：持有库 + 播放日志（AI 自检可查"到底响没响"）
pub struct AudioPlayer {
    lib: AudioLibrary,
    log: Arc<Mutex<Vec<PlaybackLog>>>,
    last_error: Arc<Mutex<Option<String>>>,
    quiet: bool,
}

impl AudioPlayer {
    pub fn new(dir: impl AsRef<Path>) -> Self {
        Self {
            lib: AudioLibrary::load(dir),
            log: Arc::new(Mutex::new(Vec::new())),
            last_error: Arc::new(Mutex::new(None)),
            quiet: false,
        }
    }

    /// 静音模式（CI/离屏自检：只记日志不真播）
    pub fn quiet(mut self, q: bool) -> Self { self.quiet = q; self }

    /// 处理一帧的 audio_play / audio_stop 事件。同名音效有节流（30ms 内不重复播）。
    pub fn consume(&self, events: &[serde_json::Value]) {
        for ev in events {
            let kind = ev.get("event").and_then(|v| v.as_str()).unwrap_or("");
            if kind != "audio_play" { continue; }
            let Some(name) = ev.get("sound").and_then(|v| v.as_str()) else { continue };
            let Some(sound) = self.lib.get(name) else { continue };
            // 找原始 WAV 路径（库里文件名带 gm_ 前缀）
            let file = self.lib.dir().join(format!("{}.wav", sound.name));
            if !file.exists() { continue; }
            // 节流：同一音效 30ms 内不重复（防止 _update 每帧 audio_play 炸耳）
            if let Ok(mut log) = self.log.lock() {
                if log.last().map(|l| l.sound == sound.name && l.at.elapsed().as_millis() < 30).unwrap_or(false) {
                    continue;
                }
                log.push(PlaybackLog { sound: sound.name.clone(), path: file.clone(), at: Instant::now() });
                if log.len() > 64 { log.remove(0); }
            }
            if self.quiet { continue; }
            spawn_system_player(&file, self.last_error.clone());
        }
    }

    pub fn log(&self) -> Vec<PlaybackLog> {
        self.log.lock().map(|l| l.clone()).unwrap_or_default()
    }

    /// 导出播放日志到 JSON（AI 自检"音效到底响没响"用）
    pub fn dump(&self, path: impl AsRef<Path>) -> Result<(), String> {
        let log: Vec<serde_json::Value> = self.log().iter().map(|l| serde_json::json!({
            "sound": l.sound, "path": l.path.to_string_lossy(),
            "ago_ms": l.at.elapsed().as_millis(),
        })).collect();
        let obj = serde_json::json!({
            "plays": log,
            "count": log.len(),
            "last_error": self.last_error(),
        });
        let p = path.as_ref();
        if let Some(dir) = p.parent() { let _ = std::fs::create_dir_all(dir); }
        std::fs::write(p, serde_json::to_string_pretty(&obj).unwrap_or_default())
            .map_err(|e| format!("写播放日志失败: {}", e))
    }
    pub fn last_error(&self) -> Option<String> {
        self.last_error.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }
    pub fn library(&self) -> &AudioLibrary { &self.lib }
}

/// 后台进程播放，不阻塞游戏帧。失败写 last_error 但绝不 panic。
fn spawn_system_player(file: &Path, err: Arc<Mutex<Option<String>>>) {
    let f = file.to_path_buf();
    std::thread::spawn(move || {
        let (cmd, args): (&str, Vec<String>) = if cfg!(target_os = "macos") {
            ("afplay", vec![f.to_string_lossy().into_owned()])
        } else if cfg!(target_os = "windows") {
            ("powershell", vec!["-c".to_string(), format!(
                "(New-Object Media.SoundPlayer '{}').PlaySync()", f.display())])
        } else {
            ("aplay", vec![f.to_string_lossy().into_owned()])
        };
        match std::process::Command::new(cmd).args(&args).output() {
            Ok(o) if o.status.success() => {}
            Ok(o) => {
                let mut e = err.lock().unwrap_or_else(|e| e.into_inner());
                *e = Some(format!("{} 播放失败: {}", cmd,
                    String::from_utf8_lossy(&o.stderr).chars().take(120).collect::<String>()));
            }
            Err(e) => {
                let mut last = err.lock().unwrap_or_else(|e| e.into_inner());
                *last = Some(format!("找不到 {}（音效已记录但没声音）: {}", cmd, e));
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    #[test]
    fn quiet_player_logs_without_spawning() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/sfx");
        let p = AudioPlayer::new(&dir).quiet(true);
        let ev = serde_json::json!({"event": "audio_play", "sound": "coin"});
        p.consume(&[ev]);
        let log = p.log();
        assert_eq!(log.len(), 1);
        assert_eq!(log[0].sound, "gm_coin");
    }

    #[test]
    fn throttle_prevents_spam() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/sfx");
        let p = AudioPlayer::new(&dir).quiet(true);
        let ev = serde_json::json!({"event": "audio_play", "sound": "coin"});
        p.consume(&[ev.clone(), ev.clone(), ev]);
        assert_eq!(p.log().len(), 1, "30ms 内重复应节流");
    }

    #[test]
    fn unknown_sound_ignored() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/sfx");
        let p = AudioPlayer::new(&dir).quiet(true);
        p.consume(&[serde_json::json!({"event": "audio_play", "sound": "nope"})]);
        assert!(p.log().is_empty());
    }
}
