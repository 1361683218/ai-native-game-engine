/**
 * Web Engine 运行时 —— 把声明式场景清单解释成 three.js 场景。
 *
 * AI 通过 EngineAPI 调用；不直接碰 three.js。
 * 所有资产程序化生成；内置手感/自测/诊断。
 */
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { getPreset, listPresets } from './presets.js';

// ============ 工具函数 ============
function mulberry32(seed) {
  let s = seed >>> 0;
  return () => {
    s |= 0; s = (s + 0x6D2B79F5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// 值噪声（确定性，程序化地形/贴图共用）
function valueNoise2D(x, y, seed) {
  const xi = Math.floor(x), yi = Math.floor(y);
  const xf = x - xi, yf = y - yi;
  const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
  const rand = (a, b) => {
    let h = Math.imul(a, 374761393) + Math.imul(b, 668265263) + Math.imul(seed, 1274126177);
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
  };
  const a = rand(xi, yi), b = rand(xi + 1, yi), c = rand(xi, yi + 1), d = rand(xi + 1, yi + 1);
  return (a * (1 - u) + b * u) * (1 - v) + (c * (1 - u) + d * u) * v;
}

function fbm(x, y, seed, octaves, ridged) {
  let sum = 0, amp = 0.5, freq = 1, norm = 0;
  for (let i = 0; i < octaves; i++) {
    let n = valueNoise2D(x * freq, y * freq, seed + i * 101);
    if (ridged) n = 1 - Math.abs(n * 2 - 1);
    sum += n * amp; norm += amp; amp *= 0.5; freq *= 2;
  }
  return sum / norm;
}

function lerpColor(a, b, t) {
  return new THREE.Color(a).lerp(new THREE.Color(b), t);
}

// ============ 自定义着色器 ============
const SKY_VERT = `varying vec3 vWorld; void main(){ vWorld=position; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0); }`;
const SKY_FRAG = `
uniform vec3 top; uniform vec3 bottom; uniform vec3 glow; varying vec3 vWorld;
void main(){
  float h = normalize(vWorld).y;
  // 更陡的渐变：地平线附近快速过渡到顶部深色，避免大面积灰白
  vec3 col = mix(bottom, top, smoothstep(-0.05, 0.35, h));
  float horizon = exp(-pow((h-0.0)*10.0, 2.0));
  col = mix(col, glow, horizon*0.45);
  gl_FragColor = vec4(col, 1.0);
}`;

const WATER_VERT = `
uniform float time; uniform float waveSpeed; uniform float waveScale;
varying vec2 vUv; varying vec3 vWorld; varying float vWave;
void main(){
  vUv=uv;
  vec3 p=position;
  float w=sin(p.x*0.12*waveScale+time*waveSpeed)*0.35
         +cos(p.y*0.15*waveScale+time*waveSpeed*0.8)*0.25
         +sin((p.x+p.y)*0.07*waveScale-time*waveSpeed*1.2)*0.2;
  p.z+=w; vWave=w;
  vec4 world=modelMatrix*vec4(p,1.0); vWorld=world.xyz;
  gl_Position=projectionMatrix*viewMatrix*world;
}`;
const WATER_FRAG = `
uniform vec3 color; uniform float opacity; uniform float reflectivity;
uniform vec3 skyColor; uniform float time;
varying vec2 vUv; varying vec3 vWorld; varying float vWave;
void main(){
  vec3 viewDir=normalize(cameraPosition-vWorld);
  float fresnel=pow(1.0-max(dot(viewDir,vec3(0.0,1.0,0.0)),0.0),3.0);
  vec3 col=mix(color,skyColor,fresnel*reflectivity);
  float glint=pow(max(vWave,0.0),3.0)*0.5;
  col+=glint;
  float ripple=sin(vWorld.x*0.5+time*2.0)*sin(vWorld.z*0.5-time*1.5)*0.03;
  col+=ripple;
  gl_FragColor=vec4(col,opacity);
}`;

const GRASS_VERT = `
uniform float time; uniform float swaySpeed; uniform float swayAmount;
attribute float phase; attribute float height;
varying float vH;
void main(){
  vH=height;
  vec3 p=position;
  float sway=sin(time*swaySpeed+phase)*swayAmount*height;
  p.x+=sway; p.z+=cos(time*swaySpeed*0.7+phase)*swayAmount*0.5*height;
  gl_Position=projectionMatrix*modelViewMatrix*vec4(p,1.0);
}`;
const GRASS_FRAG = `
uniform vec3 color; varying float vH;
void main(){
  vec3 c=mix(color*0.6,color*1.15,vH);
  gl_FragColor=vec4(c,1.0);
}`;

const VIGNETTE_SHADER = {
  uniforms: { tDiffuse: { value: null }, amount: { value: 0.4 }, contrast: { value: 1.1 }, saturation: { value: 1.0 } },
  vertexShader: `varying vec2 vUv; void main(){ vUv=uv; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0); }`,
  fragmentShader: `
    uniform sampler2D tDiffuse; uniform float amount; uniform float contrast; uniform float saturation;
    varying vec2 vUv;
    void main(){
      vec4 c=texture2D(tDiffuse,vUv);
      vec2 uv=vUv-0.5;
      float vig=1.0-dot(uv,uv)*amount*2.0;
      c.rgb*=vig;
      c.rgb=(c.rgb-0.5)*contrast+0.5;
      float l=dot(c.rgb,vec3(0.299,0.587,0.114));
      c.rgb=mix(vec3(l),c.rgb,saturation);
      gl_FragColor=c;
    }`,
};

// ============ 引擎类 ============
export class WebGameEngine {
  constructor(container, options = {}) {
    this.container = container;
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(55, 1, 0.1, 1000);
    this.camera.position.set(0, 18, 28);
    this.camera.lookAt(0, 2, 0);

    this.renderer = new THREE.WebGLRenderer({ antialias: options.antialias !== false, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, options.maxPixelRatio || 2));
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.0;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    container.appendChild(this.renderer.domElement);

    this.composer = new EffectComposer(this.renderer);
    this.composer.addPass(new RenderPass(this.scene, this.camera));
    this.bloomPass = new UnrealBloomPass(new THREE.Vector2(1, 1), 0.5, 0.6, 0.85);
    this.composer.addPass(this.bloomPass);
    this.vignettePass = new ShaderPass(VIGNETTE_SHADER);
    this.composer.addPass(this.vignettePass);
    this.composer.addPass(new OutputPass());

    this.clock = new THREE.Clock();
    this.uniforms = [];       // 需要每帧更新 time 的材质
    this.entities = new Map();
    this.state = { tick: 0, status: 'running' };
    this.diagnostics = { errors: [], warnings: [] };
    this.quality = options.quality || 'auto';
    this._updaters = [];
    this._running = false;
    this._sceneParams = { clearRadius: options.clearRadius || 10 };

    this._setupResize();
    this._setupErrorCapture();
  }

  _setupResize() {
    const resize = () => {
      const w = this.container.clientWidth || window.innerWidth;
      const h = this.container.clientHeight || window.innerHeight;
      this.camera.aspect = w / h;
      this.camera.updateProjectionMatrix();
      this.renderer.setSize(w, h);
      this.composer.setSize(w, h);
    };
    window.addEventListener('resize', resize);
    resize();
  }

  _setupErrorCapture() {
    window.addEventListener('error', (e) => {
      this.diagnostics.errors.push(String(e.message));
      this._showError(e.message);
    });
    window.addEventListener('unhandledrejection', (e) => {
      this.diagnostics.errors.push(String(e.reason));
      this._showError(String(e.reason));
    });
  }

  _showError(msg) {
    let el = document.getElementById('web-engine-error');
    if (!el) {
      el = document.createElement('div');
      el.id = 'web-engine-error';
      el.style.cssText = 'position:fixed;top:0;left:0;right:0;background:#a11;color:#fff;padding:12px;font:14px monospace;z-index:9999;white-space:pre-wrap';
      document.body.appendChild(el);
    }
    el.textContent = '引擎启动错误: ' + msg;
  }

  // ---------- 声明式场景构建 ----------
  setAtmosphere(presetName, overrides = {}) {
    const p = Object.assign(getPreset('atmosphere', presetName), overrides);
    this._sceneParams.atmosphere = p;

    // 天空球
    const sky = new THREE.Mesh(
      new THREE.SphereGeometry(500, 32, 16),
      new THREE.ShaderMaterial({
        vertexShader: SKY_VERT, fragmentShader: SKY_FRAG, side: THREE.BackSide, depthWrite: false,
        uniforms: { top: { value: new THREE.Color(p.sky.top) }, bottom: { value: new THREE.Color(p.sky.bottom) }, glow: { value: new THREE.Color(p.sky.horizonGlow) } },
      })
    );
    if (this._sky) this.scene.remove(this._sky);
    this._sky = sky; this.scene.add(sky);

    // 雾
    if (p.fog.type === 'exp2') this.scene.fog = new THREE.FogExp2(p.fog.color, p.fog.density);
    else this.scene.fog = new THREE.Fog(p.fog.color, p.fog.near, p.fog.far);
    this.scene.background = new THREE.Color(p.sky.bottom);

    // 光照
    if (this._sun) this.scene.remove(this._sun);
    if (this._ambient) this.scene.remove(this._ambient);
    // 雾：exp2 密度适当提高，确保远景空气透视明显（Fable5.2 质感关键）
    const sun = new THREE.DirectionalLight(p.sun.color, p.sun.intensity);
    sun.position.set(Math.cos(p.sun.azimuth) * 60, Math.sin(p.sun.elevation) * 80, Math.sin(p.sun.azimuth) * 60);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.left = -70; sun.shadow.camera.right = 70;
    sun.shadow.camera.top = 70; sun.shadow.camera.bottom = -70;
    sun.shadow.camera.far = 250;
    this._sun = sun; this.scene.add(sun);
    const ambient = new THREE.HemisphereLight(p.ambient.color, '#2b2b2b', p.ambient.intensity);
    this._ambient = ambient; this.scene.add(ambient);

    // 色调
    this.renderer.toneMappingExposure = p.tone.exposure;
    this.bloomPass.strength = p.tone.bloom;
    this.vignettePass.uniforms.amount.value = p.tone.vignette;
    this.vignettePass.uniforms.contrast.value = p.tone.contrast;

    if (p.rain?.enabled) this._addRain(p.rain);
    return this;
  }

  _addRain(cfg) {
    const count = this.quality === 'low' ? Math.floor(cfg.count / 3) : cfg.count;
    const positions = new Float32Array(count * 3);
    const rnd = mulberry32(42);
    for (let i = 0; i < count; i++) {
      positions[i * 3] = (rnd() - 0.5) * 120;
      positions[i * 3 + 1] = rnd() * 60;
      positions[i * 3 + 2] = (rnd() - 0.5) * 120;
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    const mat = new THREE.PointsMaterial({ color: '#aaccee', size: 0.18, transparent: true, opacity: 0.55 });
    const rain = new THREE.Points(geo, mat);
    this._updaters.push((dt) => {
      const pos = geo.attributes.position.array;
      for (let i = 0; i < count; i++) {
        pos[i * 3 + 1] -= cfg.speed * dt;
        if (pos[i * 3 + 1] < 0) pos[i * 3 + 1] = 60;
      }
      geo.attributes.position.needsUpdate = true;
    });
    this.scene.add(rain);
  }

  addTerrain(presetName, overrides = {}) {
    const p = Object.assign(getPreset('terrain', presetName), overrides);
    this._sceneParams.terrainParams = p;  // 供植被采样高度 / 水面定位
    const { size, segments } = p;
    const geo = new THREE.PlaneGeometry(size, size, segments, segments);
    geo.rotateX(-Math.PI / 2);
    const pos = geo.attributes.position;
    const colors = [];
    const cLow = new THREE.Color(p.colorLow), cHigh = new THREE.Color(p.colorHigh), cPeak = new THREE.Color(p.colorPeak);
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i), z = pos.getZ(i);
      let h;
      if (p.kind === 'radial') {
        const d = Math.sqrt(x * x + z * z) / (size * 0.5);
        h = Math.max(0, 1 - d * p.falloff) * p.amplitude * (0.6 + fbm(x * 0.05, z * 0.05, p.seed, 4, false) * 0.8);
      } else {
        h = (fbm(x * p.frequency, z * p.frequency, p.seed, p.octaves, p.ridged) - 0.5) * 2 * p.amplitude;
      }
      pos.setY(i, h);
      // clamp 到 [0,1]，避免 t 越界导致 lerp 外插出深红等脏色
      const t = Math.max(0, Math.min(1, (h + p.amplitude) / (2 * p.amplitude)));
      let c;
      if (t < 0.55) c = cLow.clone().lerp(cHigh, t / 0.55);
      else c = cHigh.clone().lerp(cPeak, (t - 0.55) / 0.45);
      if (p.snowLine && t > p.snowLine) c.lerp(new THREE.Color(p.colorPeak), (t - p.snowLine) / (1 - p.snowLine));
      colors.push(c.r, c.g, c.b);
    }
    geo.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
    geo.computeVertexNormals();
    const mat = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.92, metalness: 0.02, flatShading: false });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.receiveShadow = true;
    this.scene.add(mesh);
    this._terrain = mesh;
    return mesh;
  }

  addWater(presetName, overrides = {}) {
    const p = Object.assign(getPreset('water', presetName), overrides);
    const atm = this._sceneParams.atmosphere;
    const mat = new THREE.ShaderMaterial({
      vertexShader: WATER_VERT, fragmentShader: WATER_FRAG,
      transparent: true, side: THREE.DoubleSide,
      uniforms: {
        time: { value: 0 }, waveSpeed: { value: p.waveSpeed }, waveScale: { value: p.waveScale },
        color: { value: new THREE.Color(p.color) }, opacity: { value: p.opacity },
        reflectivity: { value: p.reflectivity }, skyColor: { value: new THREE.Color(atm?.sky?.bottom || '#8fa8b0') },
      },
    });
    this.uniforms.push(mat);
    const geo = new THREE.PlaneGeometry(p.size, p.size, 64, 64);
    geo.rotateX(-Math.PI / 2);
    const water = new THREE.Mesh(geo, mat);
    // 放在地形低洼处（最低点上方一段），保证可见又像湖水
    if (this._terrain) {
      this._terrain.geometry.computeBoundingBox();
      const minY = this._terrain.geometry.boundingBox.min.y;
      const amp = this._sceneParams.terrainParams?.amplitude || 8;
      water.position.y = minY + amp * 0.4;
    }
    this.scene.add(water);
    return water;
  }

  addFoliage(presetName, overrides = {}) {
    const p = Object.assign(getPreset('foliage', presetName), overrides);
    if (p.type === 'grass') return this._addGrass(p);
    return this._addTrees(p);
  }

  _addGrass(p) {
    const count = this.quality === 'low' ? Math.floor(p.count / 3) : p.count;
    const positions = [], phases = [], heights = [];
    const rnd = mulberry32(99);
    const spread = 60;
    for (let i = 0; i < count; i++) {
      const x = (rnd() - 0.5) * spread, z = (rnd() - 0.5) * spread;
      let y = 0;
      if (this._terrain) {
        // 采样地形高度（近似）
        y = this._sampleTerrainHeight(x, z);
      }
      const h = p.height * (0.6 + rnd() * 0.8);
      positions.push(x, y, z, x, y + h, z);
      phases.push(rnd() * Math.PI * 2, rnd() * Math.PI * 2);
      heights.push(0, 1);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
    geo.setAttribute('phase', new THREE.Float32BufferAttribute(phases, 1));
    geo.setAttribute('height', new THREE.Float32BufferAttribute(heights, 1));
    const mat = new THREE.ShaderMaterial({
      vertexShader: GRASS_VERT, fragmentShader: GRASS_FRAG, side: THREE.DoubleSide,
      uniforms: { time: { value: 0 }, swaySpeed: { value: p.swaySpeed }, swayAmount: { value: p.swayAmount }, color: { value: new THREE.Color(p.color) } },
    });
    this.uniforms.push(mat);
    const grass = new THREE.LineSegments(geo, mat);
    this.scene.add(grass);
    return grass;
  }

  _addTrees(p) {
    const count = this.quality === 'low' ? Math.floor(p.count / 2) : p.count;
    const trunkGeo = new THREE.CylinderGeometry(0.2, 0.35, p.height * 0.4, 6);
    const crownGeo = new THREE.ConeGeometry(p.height * 0.28, p.height * 0.75, 7);
    const trunkMat = new THREE.MeshStandardMaterial({ color: '#3a2a1a', roughness: 1 });
    // 自发光微量：避免暗部被 tone mapping + vignette 压成暗红/死黑
    const crownMat = new THREE.MeshStandardMaterial({
      color: p.color, roughness: 0.9,
      emissive: new THREE.Color(p.color).multiplyScalar(0.18),
    });
    const rnd = mulberry32(17);
    // 避开"玩家↔相机"的视线走廊：玩家周围 + 相机后方都不能有树
    // （Fable 踩坑清单：镜头被植被遮挡会产生大块暗色）
    const clear = this._sceneParams.clearRadius || 10;
    const player = this.entities.get('player');
    const px = player?.position.x || 0, pz = player?.position.z || 0;
    const camZ = pz + 16;  // 相机在玩家后方
    const blocked = (x, z) => {
      if (Math.hypot(x - px, z - pz) < clear) return true;
      // 玩家到相机之间的矩形走廊
      if (Math.abs(x - px) < clear * 0.7 && z > pz - 2 && z < camZ + 6) return true;
      return false;
    };
    for (let i = 0; i < count; i++) {
      let x, z, tries = 0;
      do {
        x = (rnd() - 0.5) * 90; z = (rnd() - 0.5) * 90; tries++;
      } while (blocked(x, z) && tries < 20);
      const y = this._terrain ? this._sampleTerrainHeight(x, z) : 0;
      const g = new THREE.Group();
      const trunk = new THREE.Mesh(trunkGeo, trunkMat);
      trunk.position.y = p.height * 0.2;
      const crown = new THREE.Mesh(crownGeo, crownMat);
      crown.position.y = p.height * 0.65;
      crown.castShadow = true;
      g.add(trunk, crown);
      g.position.set(x, y, z);
      const s = 0.7 + rnd() * 0.7;
      g.scale.setScalar(s);
      this.scene.add(g);
    }
  }

  _sampleTerrainHeight(x, z) {
    const p = this._sceneParams.terrainParams;
    if (!p) return 0;
    if (p.kind === 'radial') {
      const d = Math.sqrt(x * x + z * z) / (p.size * 0.5);
      return Math.max(0, 1 - d * p.falloff) * p.amplitude * (0.6 + fbm(x * 0.05, z * 0.05, p.seed, 4, false) * 0.8);
    }
    return (fbm(x * p.frequency, z * p.frequency, p.seed, p.octaves, p.ridged) - 0.5) * 2 * p.amplitude;
  }

  // ---------- 实体 ----------
  addEntity(id, spec) {
    const group = new THREE.Group();
    const color = spec.color || '#d8a878';
    if (spec.shape === 'humanoid' || !spec.shape) {
      const body = new THREE.Mesh(new THREE.CapsuleGeometry(0.5, 1.2, 4, 8), new THREE.MeshStandardMaterial({ color, roughness: 0.7 }));
      body.position.y = 1.2; body.castShadow = true;
      const head = new THREE.Mesh(new THREE.SphereGeometry(0.42, 12, 10), new THREE.MeshStandardMaterial({ color: '#e8c9a0', roughness: 0.8 }));
      head.position.y = 2.2; head.castShadow = true;
      group.add(body, head);
    } else if (spec.shape === 'orb') {
      const orb = new THREE.Mesh(new THREE.IcosahedronGeometry(spec.radius || 0.6, 2), new THREE.MeshStandardMaterial({ color, emissive: color, emissiveIntensity: 0.6, roughness: 0.3 }));
      group.add(orb);
    }
    group.position.set(spec.x || 0, spec.y || 0, spec.z || 0);
    group.userData = { id, spec, vel: new THREE.Vector3(), facing: 1 };
    this.scene.add(group);
    this.entities.set(id, group);
    return group;
  }

  moveEntity(id, x, y, z) {
    const e = this.entities.get(id);
    if (e) e.position.set(x, y, z);
    return this;
  }

  // ---------- 玩法系统 ----------
  enableGameplay(cfg = {}) {
    this._gameplay = Object.assign({
      playerId: 'player', accel: 28, maxSpeed: 9, friction: 0.85,
      collectRadius: 2.5, goalId: 'goal_orb',
    }, cfg);
    this._keys = new Set();
    this._velocity = new THREE.Vector3();
    this.state.score = 0;
    this.state.collected = 0;

    window.addEventListener('keydown', e => this._keys.add(e.code));
    window.addEventListener('keyup', e => this._keys.delete(e.code));
    return this;
  }

  _updateGameplay(dt) {
    const g = this._gameplay;
    if (!g || this.state.status !== 'running') return;
    const player = this.entities.get(g.playerId);
    if (!player) return;

    // 输入 → 加速度 → 摩擦
    const dir = new THREE.Vector3();
    if (this._keys.has('KeyW') || this._keys.has('ArrowUp')) dir.z -= 1;
    if (this._keys.has('KeyS') || this._keys.has('ArrowDown')) dir.z += 1;
    if (this._keys.has('KeyA') || this._keys.has('ArrowLeft')) dir.x -= 1;
    if (this._keys.has('KeyD') || this._keys.has('ArrowRight')) dir.x += 1;
    if (dir.lengthSq() > 0) dir.normalize();

    this._velocity.x += dir.x * g.accel * dt;
    this._velocity.z += dir.z * g.accel * dt;
    this._velocity.multiplyScalar(dir.lengthSq() > 0 ? 1 : g.friction);
    const max = g.maxSpeed;
    if (this._velocity.length() > max) this._velocity.setLength(max);

    player.position.x += this._velocity.x * dt;
    player.position.z += this._velocity.z * dt;
    // 朝向
    if (Math.abs(this._velocity.x) > 0.1) player.rotation.y = Math.atan2(-this._velocity.x, -this._velocity.z);

    // 收集判定
    for (const [id, e] of this.entities) {
      if (id === g.playerId || e.userData.collected) continue;
      if (e.userData.spec?.shape === 'orb' || id === g.goalId) {
        const dist = player.position.distanceTo(e.position);
        if (dist < g.collectRadius) {
          e.userData.collected = true;
          e.visible = false;
          this.state.collected++;
          this.state.score += 100;
          if (id === g.goalId) {
            this.state.status = 'won';
            window.dispatchEvent(new Event('game-won'));
          }
        }
      }
    }
  }

  // ---------- 相机 ----------
  setCamera(preset, overrides = {}) {
    const cfg = Object.assign({
      mode: 'follow', target: null, distance: 16, height: 8,
      damping: 0.1, lookAhead: 1.5,
    }, overrides);
    this._cameraCfg = cfg;
    if (cfg.target && this.entities.has(cfg.target)) {
      const e = this.entities.get(cfg.target);
      this.camera.position.set(e.position.x, e.position.y + cfg.height, e.position.z + cfg.distance);
      this.camera.lookAt(e.position.x, e.position.y + 1, e.position.z);
    }
    return this;
  }

  _updateCamera(dt) {
    const cfg = this._cameraCfg;
    if (!cfg || !cfg.target) return;
    const e = this.entities.get(cfg.target);
    if (!e) return;
    const desired = new THREE.Vector3(
      e.position.x - cfg.lookAhead,
      e.position.y + cfg.height,
      e.position.z + cfg.distance
    );
    this.camera.position.lerp(desired, 1 - Math.pow(1 - cfg.damping, dt * 60));
    const look = new THREE.Vector3(e.position.x, e.position.y + 1.2, e.position.z);
    if (!this._camLook) this._camLook = look.clone();
    this._camLook.lerp(look, 1 - Math.pow(1 - cfg.damping, dt * 60));
    this.camera.lookAt(this._camLook);
  }

  // ---------- 自测接口 ----------
  screenshot() {
    return this.renderer.domElement.toDataURL('image/png');
  }

  diagnose() {
    return {
      errors: [...this.diagnostics.errors],
      warnings: [...this.diagnostics.warnings],
      tick: this.state.tick,
      entityCount: this.entities.size,
      drawCalls: this._frameStats?.calls ?? this.renderer.info.render.calls,
      triangles: this._frameStats?.triangles ?? this.renderer.info.render.triangles,
      quality: this.quality,
    };
  }

  stepFrame(dt = 1 / 60) {
    this._update(dt);
    this.composer.render();
    this.state.tick++;
    return this.state.tick;
  }

  _update(dt) {
    const t = this.clock.getElapsedTime();
    for (const mat of this.uniforms) {
      if (mat.uniforms?.time) mat.uniforms.time.value = t;
    }
    for (const fn of this._updaters) fn(dt);
    this._updateGameplay(dt);
    this._updateCamera(dt);
  }

  start() {
    if (this._running) return;
    this._running = true;
    const loop = () => {
      if (!this._running) return;
      this._update(Math.min(this.clock.getDelta(), 0.05));
      this.composer.render();
      this._frameStats = { calls: this.renderer.info.render.calls, triangles: this.renderer.info.render.triangles };
      this.state.tick++;
      requestAnimationFrame(loop);
    };
    loop();
  }

  stop() { this._running = false; }
}

// ============ AI 调用接口 ============
export function createEngine(container, options) {
  return new WebGameEngine(container, options);
}
export { listPresets, getPreset };
