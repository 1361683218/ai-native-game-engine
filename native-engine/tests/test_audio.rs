//! 音频子系统集成测试：AGX audio_play → VM events → engine-audio 混音 → WAV。
//! 这是"AI 写游戏能出声"的端到端链路，不只是 crate 单测。
//!
//! 由于 Rust 单测不能直接调 Python 工具层，这里测两段：
//! 1) engine-audio 能解码资产库的音效并混音导出
//! 2) VM 的 audio_play 语句进 events（在 tests/test_audio_integration.py 用 agxc 验）

#[cfg(test)]
mod tests {
    use std::path::Path;

    #[test]
    fn audio_library_from_project_assets() {
        // 用绝对路径兜底：cargo test 的 cwd 可能是 crate 目录
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("assets/sfx");
        let lib = engine_audio::AudioLibrary::load(&dir);
        assert!(!lib.is_empty(), "音效库应在 assets/sfx");
        assert!(lib.get("coin").is_some());
    }

    #[test]
    fn mix_respects_events_and_exports() {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("assets/sfx");
        let lib = engine_audio::AudioLibrary::load(&dir);
        let mut ev = engine_audio::PlayEvent::new("coin");
        ev.distance = 100.0; // 衰减到静音
        let pcm = lib.mix(&[ev], 0.5);
        assert!(pcm.iter().all(|&x| x == 0.0), "超距应静音");

        let wav = std::env::temp_dir().join("engine_audio_integration.wav");
        engine_audio::write_wav(&wav, &pcm, 44100).unwrap();
        assert!(wav.exists());
        let _ = std::fs::remove_file(wav);
    }
}
