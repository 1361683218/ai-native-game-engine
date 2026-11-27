// AI 自测截图工具：打开 HTML，等待渲染，截图 + 回读诊断。
// 用法: node tools/capture.mjs <html路径> <输出png> [--wait=1500]
import { chromium } from 'playwright';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const [htmlPath, outPath, ...opts] = process.argv.slice(2);
const waitMs = Number(opts.find(o => o.startsWith('--wait='))?.split('=')[1] || 1800);

if (!htmlPath || !outPath) {
  console.error('用法: node tools/capture.mjs <html> <output.png> [--wait=ms]');
  process.exit(1);
}

const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const browser = await chromium.launch({
  headless: true,
  executablePath: CHROME,
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-webgl'],
});
const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1 });

const consoleErrors = [];
page.on('console', msg => { if (msg.type() === 'error') consoleErrors.push(msg.text()); });
page.on('pageerror', err => consoleErrors.push('PAGEERROR: ' + err.message));

try {
  await page.goto(pathToFileURL(path.resolve(htmlPath)).href, { waitUntil: 'load', timeout: 30000 });
  await page.waitForTimeout(waitMs);

  // 点击开始（如果有开始界面）
  const start = page.locator('#start');
  if (await start.count() && await start.isVisible()) {
    await start.click();
    await page.waitForTimeout(400);
  }

  // 截图
  await page.screenshot({ path: path.resolve(outPath) });

  // 读诊断
  const diag = await page.evaluate(() => {
    if (window.__diagnose) return window.__diagnose();
    return { errors: [], note: 'engine not ready' };
  });
  const ready = await page.evaluate(() => window.__ready === true);
  const loadingText = await page.locator('#loading').textContent().catch(() => '');

  console.log(JSON.stringify({
    ok: ready && consoleErrors.length === 0 && diag.errors?.length === 0,
    ready,
    screenshot: path.resolve(outPath),
    diagnostics: diag,
    consoleErrors,
    loadingText,
  }, null, 2));
} catch (e) {
  console.log(JSON.stringify({ ok: false, error: String(e), consoleErrors }, null, 2));
  process.exitCode = 1;
} finally {
  await browser.close();
}
