// WebAssembly 运行时验证：在 Node 里加载 wasm 内核，对比原生/Python 基准哈希。
// 运行: node tests/wasm_parity.mjs
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const WASM = path.join(ROOT, 'target/wasm32-unknown-unknown/release/ai_engine_wasm_bridge.wasm');
const VECTORS = path.join(ROOT, '../ai-engine/tests/parity_vectors.json');

// Python 端导出的基准哈希（与 parity_vectors.json 一致）
const EXPECTED = {
  fresh_seed_1: '8b3cfbbdc5de42cc',
  fresh_seed_42: '8760c7af55ae06fc1e4f3c71a8fa02324e4ea8b1a56334add33e7e177b88a8db',
  right_100_s1: '20887339c0725b02',
  jump_cycle_s1: '9255eb8385eb5134',
  bot_win_s1: 'dbb7b764f39551a321eb233032775e69d0fcc6fe8244f7ed0338464e2647a9b5',
};

if (!fs.existsSync(WASM)) {
  console.error('请先运行: cargo build --release --target wasm32-unknown-unknown -p ai-engine-wasm-bridge');
  process.exit(1);
}
if (!fs.existsSync(VECTORS)) {
  console.error(`缺少向量文件: ${VECTORS}`);
  process.exit(1);
}

const bytes = fs.readFileSync(WASM);
const { instance } = await WebAssembly.instantiate(bytes, {
  env: {},
  wasi_snapshot_preview1: {},
});
const ex = instance.exports;

const HASH_BUF = 64; // 线性内存里选定的一块可写区域
function currentHash() {
  const len = ex.engine_hash(HASH_BUF);
  const mem = new Uint8Array(ex.memory.buffer, HASH_BUF, len);
  return new TextDecoder().decode(mem);
}

function runScenario(name, seed, stepFn) {
  ex.engine_init(BigInt(seed));
  stepFn();
  const hash = currentHash();
  const tick = Number(ex.engine_tick());
  const status = ex.engine_status();
  return { name, hash, tick, status };
}

const scenarios = [
  runScenario('fresh_seed_1', 1, () => {}),
  runScenario('fresh_seed_42', 42, () => {}),
  runScenario('right_100_s1', 1, () => { for (let i = 0; i < 100; i++) ex.engine_step(2); }),
  runScenario('jump_cycle_s1', 1, () => {
    for (let i = 0; i < 240; i++) ex.engine_step(i % 48 < 4 ? 6 : 2);
  }),
  runScenario('bot_win_s1', 1, () => {
    for (let i = 0; i < 1200; i++) {
      if (ex.engine_status() !== 0) break;
      ex.engine_step(i % 48 < 4 ? 6 : 2);
    }
  }),
];

// 从 Python 向量文件交叉核对每个场景的完整哈希
const vectors = JSON.parse(fs.readFileSync(VECTORS, 'utf8'));
const byName = Object.fromEntries(vectors.map(v => [v.name, v]));

let failed = 0;
console.log('=== WebAssembly 运行时状态哈希验证 ===\n');
for (const s of scenarios) {
  const expected = byName[s.name]?.state_hash;
  const ok = expected === s.hash;
  if (!ok) failed++;
  const statusName = ['running', 'won', 'dead'][s.status];
  console.log(`  ${ok ? 'PASS' : 'FAIL'} ${s.name.padEnd(16)} tick=${String(s.tick).padStart(4)} ${statusName} ${s.hash.slice(0, 16)}...`);
  if (!ok) {
    console.log(`       expected: ${expected}`);
    console.log(`       actual:   ${s.hash}`);
  }
}

console.log(`\n结果: ${scenarios.length - failed}/${scenarios.length} 通过`);
process.exit(failed ? 1 : 0);
