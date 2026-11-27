/**
 * 质感预设库 —— 把 Fable 5.2 级视觉做成可调用能力。
 * AI 不写 shader，只选预设名 + 调参数。
 *
 * 每个预设返回一组配置对象，由 scene.js 解释成 three.js 对象。
 * 所有资产程序化生成，无外部文件。
 */

// ============ 氛围预设 ============
export const ATMOSPHERES = {
  'mist-mountain': {
    name: '雾锁山门·国风',
    sky: { top: '#1b2a3a', bottom: '#c8d4d0', horizonGlow: '#e8d9b8' },
    fog: { color: '#9fb0ad', near: 18, far: 85, type: 'exp2', density: 0.02 },
    sun: { color: '#ffeedd', intensity: 2.0, azimuth: 0.8, elevation: 0.55 },
    ambient: { color: '#8fa8c0', intensity: 0.65 },
    tone: { exposure: 1.05, bloom: 0.55, vignette: 0.35, contrast: 1.12 },
    palette: ['#2b3a42', '#5a7268', '#9fb0ad', '#e8d9b8'],
  },
  'rain-harbor': {
    name: '雨夜货港',
    sky: { top: '#080d16', bottom: '#1a2836', horizonGlow: '#2f4858' },
    fog: { color: '#16232e', near: 12, far: 70, type: 'exp2', density: 0.022 },
    sun: { color: '#7fa8c8', intensity: 0.9, azimuth: 2.1, elevation: 0.25 },
    ambient: { color: '#2a4a63', intensity: 0.8 },
    tone: { exposure: 1.15, bloom: 0.85, vignette: 0.45, contrast: 1.25 },
    palette: ['#0d1620', '#1f3545', '#3d6b82', '#e0a94f'],
    rain: { enabled: true, count: 1800, speed: 22 },
  },
  'dawn-valley': {
    name: '晨雾山谷',
    sky: { top: '#4a6fa5', bottom: '#f5d5b0', horizonGlow: '#ffb877' },
    fog: { color: '#d9c4b0', near: 30, far: 140, type: 'linear' },
    sun: { color: '#ffd9a0', intensity: 2.4, azimuth: 1.2, elevation: 0.35 },
    ambient: { color: '#b8c8d8', intensity: 0.75 },
    tone: { exposure: 1.0, bloom: 0.45, vignette: 0.25, contrast: 1.08 },
    palette: ['#3d5a4c', '#7fa07a', '#d9c4b0', '#ffb877'],
  },
  'neon-night': {
    name: '霓虹夜色',
    sky: { top: '#0a0618', bottom: '#2a1040', horizonGlow: '#ff2d95' },
    fog: { color: '#1a0a2e', near: 10, far: 60, type: 'exp2', density: 0.025 },
    sun: { color: '#a060ff', intensity: 0.8, azimuth: 0.5, elevation: 0.4 },
    ambient: { color: '#401a6a', intensity: 1.0 },
    tone: { exposure: 1.2, bloom: 1.2, vignette: 0.5, contrast: 1.3 },
    palette: ['#12081f', '#3a1050', '#ff2d95', '#00e5ff'],
  },
};

// ============ 地形预设 ============
export const TERRAINS = {
  'rolling-hills': {
    kind: 'heightfield', seed: 1, size: 120, segments: 96,
    amplitude: 8, frequency: 0.045, octaves: 4,
    colorLow: '#3d5a4c', colorHigh: '#9fb0ad', colorPeak: '#e8eef0',
    snowLine: 0.72, waterLevel: -2.5,
  },
  'island': {
    kind: 'radial', seed: 7, size: 100, segments: 80,
    amplitude: 10, falloff: 0.55,
    colorLow: '#c8b48c', colorHigh: '#6a8a5a', colorPeak: '#d8e0d0',
    waterLevel: 0,
  },
  'canyon': {
    kind: 'heightfield', seed: 13, size: 140, segments: 100,
    amplitude: 16, frequency: 0.03, octaves: 5, ridged: true,
    colorLow: '#8a5a3c', colorHigh: '#c99060', colorPeak: '#e8c8a0',
    waterLevel: -6,
  },
};

// ============ 水面预设 ============
export const WATERS = {
  'reflective': {
    size: 400, color: '#2a4658', opacity: 0.92,
    waveSpeed: 0.6, waveScale: 0.8, reflectivity: 0.85,
    normalStrength: 0.35,
  },
  'shallow': {
    size: 200, color: '#4a8a92', opacity: 0.78,
    waveSpeed: 1.0, waveScale: 1.4, reflectivity: 0.45,
    normalStrength: 0.6,
  },
  'mountain-lake': {
    size: 300, color: '#1e3a4a', opacity: 0.95,
    waveSpeed: 0.35, waveScale: 0.5, reflectivity: 0.95,
    normalStrength: 0.2,
  },
};

// ============ 植被预设 ============
export const FOLIAGE = {
  'wind-grass': {
    type: 'grass', count: 4000, height: 1.2,
    color: '#7fa07a', swaySpeed: 1.5, swayAmount: 0.28,
  },
  'pine-forest': {
    type: 'tree', count: 120, height: 8,
    color: '#3a5c46', swaySpeed: 0.6, swayAmount: 0.08,
  },
  'bamboo': {
    type: 'bamboo', count: 200, height: 6,
    color: '#6a8a4a', swaySpeed: 1.0, swayAmount: 0.18,
  },
};

// ============ 后处理预设 ============
export const POSTFX = {
  'cinematic': { exposure: 1.0, bloom: 0.6, bloomThreshold: 0.85, vignette: 0.4, contrast: 1.15, saturation: 1.05 },
  'ink-wash': { exposure: 1.05, bloom: 0.25, vignette: 0.3, contrast: 1.25, saturation: 0.65, grayscale: 0.2 },
  'vibrant': { exposure: 1.1, bloom: 0.8, vignette: 0.25, contrast: 1.1, saturation: 1.25 },
};

// ============ 手感预设（战斗/移动） ============
export const FEEL = {
  'action': {
    moveAccel: 32, moveMax: 9, friction: 0.82,
    camDamping: 0.12, camLookAhead: 2.5,
    attackWindup: 0.12, attackActive: 0.08, attackRecovery: 0.22,
    hitStopMs: 95, knockback: { light: 2, heavy: 5, finisher: 9 },
    dodgeInvuln: 0.35, dodgeDistance: 6,
    enemyStagger: 0.4, enemyAttackInterval: 1.8,
  },
  'explore': {
    moveAccel: 24, moveMax: 7, friction: 0.88,
    camDamping: 0.08, camLookAhead: 1.5,
    attackWindup: 0.15, attackActive: 0.1, attackRecovery: 0.25,
    hitStopMs: 70, knockback: { light: 1.5, heavy: 3, finisher: 5 },
    dodgeInvuln: 0.3, dodgeDistance: 4,
    enemyStagger: 0.5, enemyAttackInterval: 2.2,
  },
};

export function getPreset(group, name) {
  const table = { atmosphere: ATMOSPHERES, terrain: TERRAINS, water: WATERS, foliage: FOLIAGE, postfx: POSTFX, feel: FEEL }[group];
  if (!table) throw new Error(`未知预设组: ${group}`);
  if (!table[name]) throw new Error(`未知预设: ${group}/${name}，可选: ${Object.keys(table).join(', ')}`);
  return JSON.parse(JSON.stringify(table[name])); // 深拷贝，防止 AI 改污染预设
}

export function listPresets() {
  return {
    atmosphere: Object.keys(ATMOSPHERES),
    terrain: Object.keys(TERRAINS),
    water: Object.keys(WATERS),
    foliage: Object.keys(FOLIAGE),
    postfx: Object.keys(POSTFX),
    feel: Object.keys(FEEL),
  };
}
