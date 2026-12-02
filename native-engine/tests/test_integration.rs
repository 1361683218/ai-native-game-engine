//! v7.6 串联验收：AI 生成的 AGX 里的 audio_play → VM events → AudioPlayer 日志。
//! 这是"AI 写游戏自动带声"的核心链路——不是各能力分散。
//!
//! 用 quiet 模式（不真播系统播放器），验证事件确实被消费并记录。

#[cfg(test)]
mod tests {
    use engine_audio::player::AudioPlayer;
    use std::path::Path;

    #[test]
    fn audio_events_become_playback_log() {
        let sfx = Path::new(env!("CARGO_MANIFEST_DIR")).join("assets/sfx");
        let player = AudioPlayer::new(&sfx).quiet(true);

        // 模拟 VM 一帧吐出的事件（真实 AGX audio_play 的格式）
        let events = vec![
            serde_json::json!({"event": "audio_play", "sound": "coin",
                               "volume": 1.0, "distance": 0.0, "frame": 1, "time": 0.033}),
            serde_json::json!({"event": "audio_play", "sound": "level_up",
                               "volume": 1.0, "distance": 0.0, "frame": 1, "time": 0.033}),
            serde_json::json!({"event": "net_send", "seq": 1, "frame": 1}),  // 非音频应忽略
        ];
        player.consume(&events);

        let log = player.log();
        assert_eq!(log.len(), 2, "两条 audio_play 应被记录");
        let names: Vec<_> = log.iter().map(|l| l.sound.as_str()).collect();
        assert!(names.contains(&"gm_coin"), "coin 应解析到 gm_coin.wav");
        assert!(names.contains(&"gm_level_up"));
        assert!(log.iter().all(|l| l.path.exists()), "播放路径应指向真实 WAV");
    }

    #[test]
    fn distance_attenuation_recorded_but_logged() {
        let sfx = Path::new(env!("CARGO_MANIFEST_DIR")).join("assets/sfx");
        let player = AudioPlayer::new(&sfx).quiet(true);
        let events = vec![serde_json::json!({"event": "audio_play", "sound": "hit",
                                             "distance": 100.0, "volume": 1.0, "frame": 1})];
        player.consume(&events);
        // 播放器仍记录（忽略音量/距离，那是混音层的事）；节流保证不炸
        assert_eq!(player.log().len(), 1);
    }
}
