//! 运行时自适应画质 —— 帧率掉了自动关高成本 pass，恢复了再逐级开回来。
//!
//! 借鉴 UE 的 Dynamic Res / Screen Percentage 思路，但作用在 pass 开关而非分辨率：
//! - 滑动窗口平滑帧时间，避免单帧抖动误触发
//! - 迟滞（hysteresis）：降级阈值 33ms、升级阈值 16ms，中间带不动
//! - cooldown：切换后 90 帧内不再切，防止震荡
//!
//! 只在窗口模式启用：离屏渲染是单帧累积，自适应会破坏回归确定性。

use engine_scene::Scene;
use std::time::Instant;

const WINDOW: usize = 60;          // 滑动窗口帧数
const DOWN_MS: f32 = 33.0;         // 低于 30fps 持续一段时间 → 降级
const UP_MS: f32 = 16.0;           // 高于 60fps 持续一段时间 → 升级
const COOLDOWN_FRAMES: u32 = 90;   // 切换后冷却帧数（约 1.5 秒 @60fps）
const TRIGGER_FRAMES: u32 = 30;    // 连续满足阈值多少帧才触发

#[derive(Debug, Clone, Copy)]
pub struct AdaptiveQuality {
    enabled: bool,
    tier: u8,               // 0=full, 1=medium, 2=low
    frames_since_change: u32,
    down_streak: u32,
    up_streak: u32,
    sample_idx: usize,
    samples: [f32; WINDOW],
    sample_count: usize,
    last_change: Option<Instant>,
    // 场景原始开关值：首次 apply 时捕获，升级时恢复到这里（而非硬编码默认值）
    // auto_exposure / bloom 也纳入 —— 实测这两条链路占 demo 场景 ~12ms GPU 时间，
    // 是最贵的降级项（比 SSGI/DOF 加起来还多），不进 baseline 就降不干净也升不回来。
    baseline: Option<(f32, f32, bool, bool, bool, bool, f32)>,
    //              ssr  ssgi  dof  motion_blur  contact_shadow  auto_exposure  bloom
}

impl AdaptiveQuality {
    pub fn new(enabled: bool) -> Self {
        Self {
            enabled, tier: 0, frames_since_change: 0, down_streak: 0, up_streak: 0,
            sample_idx: 0, sample_count: 0, samples: [0.0; WINDOW], last_change: None, baseline: None,
        }
    }

    #[allow(dead_code)] // 测试/诊断用
    pub fn enabled(&self) -> bool { self.enabled }
    #[allow(dead_code)] // 测试/诊断用
    pub fn tier(&self) -> u8 { self.tier }

    /// 每帧调用，传入本帧 CPU 帧时间（毫秒）。返回 tier 是否变化。
    pub fn tick(&mut self, frame_ms: f32) -> bool {
        if !self.enabled || frame_ms <= 0.0 { return false; }
        self.samples[self.sample_idx] = frame_ms;
        self.sample_idx = (self.sample_idx + 1) % WINDOW;
        self.sample_count = self.sample_count.max(self.sample_idx + 1).min(WINDOW);
        self.frames_since_change += 1;

        // 冷却期内只积累统计，不切换
        if self.frames_since_change < COOLDOWN_FRAMES { return false; }
        // 窗口未填满时不判断（启动初期帧时间不稳定）
        if self.sample_count < WINDOW { return false; }

        let avg: f32 = self.samples.iter().sum::<f32>() / WINDOW as f32;
        let new_tier = if avg > DOWN_MS && self.tier < 2 {
            self.down_streak += 1;
            self.up_streak = 0;
            if self.down_streak >= TRIGGER_FRAMES { self.tier + 1 } else { self.tier }
        } else if avg < UP_MS && self.tier > 0 {
            self.up_streak += 1;
            self.down_streak = 0;
            if self.up_streak >= TRIGGER_FRAMES { self.tier - 1 } else { self.tier }
        } else {
            // 中间带：滞回区，不切换
            self.down_streak = 0;
            self.up_streak = 0;
            self.tier
        };

        if new_tier != self.tier {
            self.tier = new_tier;
            self.frames_since_change = 0;
            self.down_streak = 0;
            self.up_streak = 0;
            self.last_change = Some(Instant::now());
            return true;
        }
        false
    }

    /// 把当前档位应用到场景：只改运行时 pass 开关，不改场景文件本身。
    pub fn apply(&mut self, scene: &mut Scene) {
        if !self.enabled { return; }
        // 首次捕获场景原始开关（升级时恢复到它，而非硬编码）
        let base = *self.baseline.get_or_insert((
            scene.ssr_intensity, scene.ssgi_intensity, scene.dof_enabled,
            scene.motion_blur_enabled, scene.contact_shadow_enabled,
            scene.auto_exposure, scene.bloom_intensity,
        ));
        match self.tier {
            0 => {
                scene.ssr_intensity = base.0;
                scene.ssgi_intensity = base.1;
                scene.dof_enabled = base.2;
                scene.motion_blur_enabled = base.3;
                scene.contact_shadow_enabled = base.4;
                scene.auto_exposure = base.5;
                scene.bloom_intensity = base.6;
            }
            1 => {
                // medium：关掉贵且画面损失小的效果。
                // auto_exposure 关掉后 fs_adapt 用固定曝光，renderer 跳过 Luminance pass
                // ——实测省 ~4ms，比 SSGI+DOF 加起来还多；固定曝光画面变化可控。
                scene.ssgi_intensity = 0.0;
                scene.dof_enabled = false;
                scene.auto_exposure = false;
                scene.ssr_intensity = base.0;
                scene.motion_blur_enabled = base.3;
                scene.contact_shadow_enabled = base.4;
                scene.bloom_intensity = base.6; // bloom 留到 low 档再关（画面损失大）
            }
            _ => {
                // low：只保留核心 PBR + 阴影 + 雾。
                // bloom 关掉省 ~8ms（Bright+BlurH + BlurV），此时画质已让位于帧率。
                scene.ssgi_intensity = 0.0;
                scene.ssr_intensity = 0.0;
                scene.dof_enabled = false;
                scene.motion_blur_enabled = false;
                scene.contact_shadow_enabled = false;
                scene.auto_exposure = false;
                scene.bloom_intensity = 0.0;
            }
        }
    }

    pub fn to_json(&self) -> String {
        let avg = if self.sample_count == 0 { 0.0 } else {
            self.samples[..self.sample_count].iter().sum::<f32>() / self.sample_count as f32
        };
        let since = self.last_change.map(|_| self.frames_since_change).unwrap_or(0);
        format!("{{\"enabled\":{},\"tier\":{},\"avg_frame_ms\":{:.2},\"samples\":{},\"since_change\":{},\"down_streak\":{},\"up_streak\":{}}}",
                self.enabled, self.tier, avg, self.sample_count, since, self.down_streak, self.up_streak)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tier_stays_full_on_fast_frames() {
        let mut a = AdaptiveQuality::new(true);
        for _ in 0..200 { a.tick(10.0); }
        assert_eq!(a.tier(), 0);
    }

    #[test]
    fn downgrades_on_sustained_slow_frames() {
        let mut a = AdaptiveQuality::new(true);
        for _ in 0..90 { a.tick(25.0); }  // 填窗口 + 过冷却
        let mut changed = false;
        for _ in 0..100 { changed |= a.tick(50.0); }
        assert!(changed, "持续 50ms 应触发降级");
        assert_eq!(a.tier(), 1);
    }

    #[test]
    fn cooldown_prevents_flapping() {
        let mut a = AdaptiveQuality::new(true);
        for _ in 0..90 { a.tick(25.0); }
        for _ in 0..100 { a.tick(50.0); }
        assert_eq!(a.tier(), 1);
        // 冷却期内即使很快也不升级
        for _ in 0..30 { a.tick(5.0); }
        assert_eq!(a.tier(), 1, "冷却期内不应升级");
    }

    #[test]
    fn hysteresis_ignores_middle_band() {
        let mut a = AdaptiveQuality::new(true);
        for _ in 0..200 { a.tick(25.0); } // 16~33ms 中间带
        assert_eq!(a.tier(), 0, "中间带不应触发切换");
    }

    #[test]
    fn disabled_never_changes_tier() {
        let mut a = AdaptiveQuality::new(false);
        for _ in 0..300 { a.tick(100.0); }
        assert_eq!(a.tier(), 0);
    }

    #[test]
    fn upgrade_restores_baseline() {
        let mut a = AdaptiveQuality::new(true);
        let mut scene = Scene::load(&std::path::Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("scenes/demo.json")).unwrap();
        scene.ssr_intensity = 0.35; // 场景原本就偏弱
        a.apply(&mut scene); // tier 0 → 捕获 baseline
        assert_eq!(scene.ssr_intensity, 0.35);
        for _ in 0..90 { a.tick(25.0); }
        for _ in 0..100 { a.tick(50.0); }
        assert_eq!(a.tier(), 1);
        a.apply(&mut scene);
        assert_eq!(scene.ssr_intensity, 0.35, "medium 档应保留原 SSR 值");
    }

    #[test]
    fn expensive_post_fx_degrade_and_restore() {
        // 实测 auto_exposure + bloom 链路占 demo 场景 ~12ms GPU 时间，
        // 是最贵的降级项。验证 medium 关自动曝光、low 再关 bloom，
        // 且升级回 tier 0 时精确恢复场景原值（不硬编码默认值）。
        let mut a = AdaptiveQuality::new(true);
        let mut scene = Scene::load(&std::path::Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("scenes/demo.json")).unwrap();
        scene.auto_exposure = true;
        scene.bloom_intensity = 0.7;
        a.apply(&mut scene); // tier 0 捕获 baseline
        assert!(scene.auto_exposure);
        assert_eq!(scene.bloom_intensity, 0.7);

        // 触发降级到 medium
        for _ in 0..90 { a.tick(25.0); }
        for _ in 0..100 { a.tick(50.0); }
        assert_eq!(a.tier(), 1);
        a.apply(&mut scene);
        assert!(!scene.auto_exposure, "medium 应关自动曝光（省 Luminance pass）");
        assert_eq!(scene.bloom_intensity, 0.7, "bloom 留到 low 档再关");

        // 再降级到 low
        for _ in 0..90 { a.tick(25.0); }
        for _ in 0..100 { a.tick(50.0); }
        assert_eq!(a.tier(), 2);
        a.apply(&mut scene);
        assert_eq!(scene.bloom_intensity, 0.0, "low 应关 bloom（省两个全屏 pass）");

        // 升级回 full：恢复场景原值
        for _ in 0..90 { a.tick(25.0); }
        for _ in 0..100 { a.tick(5.0); }
        assert_eq!(a.tier(), 1);
        a.apply(&mut scene);
        assert_eq!(scene.bloom_intensity, 0.7, "升级应恢复原 bloom 值");
        for _ in 0..90 { a.tick(25.0); }
        for _ in 0..100 { a.tick(5.0); }
        assert_eq!(a.tier(), 0);
        a.apply(&mut scene);
        assert!(scene.auto_exposure, "回 full 应恢复原 auto_exposure");
        assert_eq!(scene.bloom_intensity, 0.7);
    }
}
