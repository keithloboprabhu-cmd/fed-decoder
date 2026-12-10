// Rate Staircase overlays (bands + ghost projections) on the demo page.
// Start the demo first (from the repo root):
//   streamlit run fed_decoder/ui/staircase/demo.py --server.port 8599 --server.headless true
// Streamlit serves static/ from next to the *main script*, so run that way the fonts 404 and the console check
// fails; to serve them, launch a one-line runpy wrapper that sits beside a symlink to the repo's static/.
// Usage: node tests/e2e/staircase_overlays.js [base_url] [screenshot_dir]   (exit 1 on failure)
let pw;
try { pw = require('playwright'); } catch { pw = require('/opt/node22/lib/node_modules/playwright'); }
const { chromium, devices } = pw;
const path = require('path');

const BASE = process.argv[2] || 'http://localhost:8599';
const OUT = process.argv[3] || '.';
const PAD_L = 40, PAD_R = 14, PAD_T = 24, PAD_B = 22, H = 172;
const NAMES = ['plain', 'bands', 'ghosts'];
let failures = 0;
const check = (ok, msg) => { console.log(`${ok ? 'PASS' : 'FAIL'} ${msg}`); if (!ok) failures++; };

async function frames(page) {
  const out = [];
  for (const el of await page.$$('iframe')) {
    const f = await el.contentFrame();
    if (f && /staircase/.test(f.url())) out.push({ el, f });
  }
  return out;
}

async function geometry(f) {
  return f.evaluate(() => {
    const svg = document.getElementById('chart'), W = svg.clientWidth;
    const rect = (e) => { const b = e.getBBox(); return { x: b.x, y: b.y, w: b.width, h: b.height }; };
    return {
      W,
      bands: [...svg.querySelectorAll('rect.ovb')].map(rect),
      bandLabels: [...svg.querySelectorAll('text.ovb-lbl')].map((e) => Object.assign(rect(e), { t: e.textContent })),
      ghosts: [...svg.querySelectorAll('polyline.gh')].map((e) => ({ em: e.classList.contains('em'), label: e.dataset.label,
        pts: e.getAttribute('points').trim().split(/\s+/).map((p) => p.split(',').map(Number)) })),
      ghostLabels: [...svg.querySelectorAll('text.gh-lbl')].map((e) => Object.assign(rect(e), { t: e.textContent })),
      years: [...svg.querySelectorAll('text.axis')].map((e) => e.textContent).filter((s) => /^\d{4}$/.test(s)),
      aria: svg.getAttribute('aria-label'),
      legend: (document.querySelector('.bar .legend') || {}).textContent || null,
      hint: (document.querySelector('.bar .hint') || {}).textContent || null,
      barOverlap: (() => {
        const lg = document.querySelector('.bar .legend'); if (!lg || getComputedStyle(lg).display === 'none') return false;
        const lr = lg.getBoundingClientRect(), bs = [...document.querySelectorAll('.bar button')].map((b) => b.getBoundingClientRect());
        return (lr.width > 0 && bs.some((b) => b.right > lr.left + 0.5)) || lr.right > innerWidth + 0.5;
      })(),
      overflowX: document.documentElement.scrollWidth > innerWidth + 1 || svg.getBoundingClientRect().right > innerWidth + 1,
    };
  });
}

const inside = (W, r) => r.x >= PAD_L - 0.5 && r.x + r.w <= W - PAD_R + 0.5 && r.y >= PAD_T - 1 && r.y + r.h <= H - PAD_B + 1;
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

async function run(browser, label, ctxOpts) {
  console.log(`--- ${label}`);
  const ctx = await browser.newContext(ctxOpts);
  const page = await ctx.newPage();
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('response', (r) => { if (r.status() >= 400) errors.push(`${r.status()} ${r.url()}`); });
  await page.goto(BASE);
  await page.waitForFunction(() => document.querySelectorAll('iframe').length >= 3, null, { timeout: 60000 });
  let fr = await frames(page);
  for (const { f } of fr) await f.waitForSelector('#chart path.flat', { state: 'attached', timeout: 30000 });
  await page.waitForTimeout(1500);
  check(fr.length === 3, `${label}: three staircase instances (${fr.length})`);

  const heights = [];
  for (const { el } of fr) heights.push((await el.boundingBox()).height);
  check(heights.every((h) => h === heights[0]) && heights[0] === 30 + H + 4, `${label}: iframe heights identical (${heights.join(', ')})`);

  const [gp, gb, gg] = await Promise.all(fr.map(({ f }) => geometry(f)));
  // plain instance unchanged
  check(gp.bands.length === 0 && gp.ghosts.length === 0, `${label}: plain has no overlays`);
  check(gp.hint === 'Drag or ← →', `${label}: plain keeps the hint`);
  // bands
  check(gb.bands.length === 2, `${label}: 2 band rects (${gb.bands.length})`);
  check(gb.bands.every((r) => inside(gb.W, r) && r.w >= 3 && r.h > 100),
    `${label}: band rects inside plot, >=3px wide, full height ${JSON.stringify(gb.bands.map((r) => [Math.round(r.x), Math.round(r.w)]))}`);
  check(gb.bandLabels.every((r) => inside(gb.W, r)) && !gb.bandLabels.some((a, i) => gb.bandLabels.some((b, j) => j > i && overlap(a, b))),
    `${label}: band labels inside plot, no collisions (${gb.bandLabels.map((l) => l.t).join(' | ') || 'none shown'})`);
  check(/Shaded bands mark/.test(gb.aria) && /transitory/.test(gb.aria), `${label}: aria-label mentions bands`);
  check(!!gb.legend && !gb.barOverlap, `${label}: band legend shown without colliding (${gb.legend})`);
  // ghosts
  check(gg.ghosts.length === 5 && gg.ghosts.filter((g) => g.em).length === 1, `${label}: 5 ghost polylines, 1 emphasized (${gg.ghosts.length})`);
  const allPts = [].concat(...gg.ghosts.map((g) => g.pts));
  check(allPts.length > 0 && allPts.every(([x, y]) => x >= PAD_L - 0.5 && x <= gg.W - PAD_R + 0.5 && y >= PAD_T - 0.5 && y <= H - PAD_B + 0.5),
    `${label}: all ghost points inside plot`);
  const em = gg.ghosts.find((g) => g.em);
  check(!!em && em.pts.length >= 3, `${label}: emphasized ghost has its points (${em && em.pts.length})`);
  check(gg.ghostLabels.some((l) => l.t === 'Dec 2021') && gg.ghostLabels.every((r) => r.x >= PAD_L - 1 && r.x + r.w <= gg.W - PAD_R + 1),
    `${label}: emphasized ghost labelled inside plot`);
  check(gg.years.length > 0, `${label}: x axis years ${gg.years.join(',')}`);
  check(/Dashed lines show/.test(gg.aria), `${label}: aria-label mentions projections`);
  check(!!gg.legend && !gg.barOverlap, `${label}: ghost legend shown without colliding (${gg.legend})`);
  check(![gp, gb, gg].some((g) => g.overflowX), `${label}: no horizontal overflow`);

  // hover: inside the second band, then on the emphasized ghost's third point
  {
    const { el, f } = fr[1]; await el.scrollIntoViewIfNeeded(); const box = await el.boundingBox(); const r = gb.bands[1];
    await page.mouse.move(box.x + r.x + r.w / 2, box.y + 30 + 120);
    await page.waitForTimeout(200);
    const txt = await f.evaluate(() => document.querySelector('#ghost text').textContent);
    check(/transitory/.test(txt) && /2021/.test(txt), `${label}: band hover label "${txt}"`);
  }
  {
    const { el, f } = fr[2]; await el.scrollIntoViewIfNeeded(); const box = await el.boundingBox(); const p = em.pts[Math.min(2, em.pts.length - 1)];
    await page.mouse.move(box.x + p[0] + 1, box.y + 30 + p[1] + 1);
    await page.waitForTimeout(200);
    const txt = await f.evaluate(() => document.querySelector('#ghost text').textContent);
    check(/^Dec 2021: \d/.test(txt), `${label}: ghost hover label "${txt}"`);
  }
  await page.mouse.move(1, 1);
  await page.waitForTimeout(200);
  await page.screenshot({ path: path.join(OUT, `staircase_${label}_page.png`), fullPage: true });
  for (let i = 0; i < fr.length; i++) await fr[i].el.screenshot({ path: path.join(OUT, `staircase_${label}_${NAMES[i]}.png`) });

  // keyboard on the plain instance: ArrowLeft twice, one debounced commit
  {
    await fr[0].el.scrollIntoViewIfNeeded();
    await fr[0].f.focus('#chart');
    await fr[0].f.press('#chart', 'ArrowLeft'); await fr[0].f.press('#chart', 'ArrowLeft');
    try {
      await page.waitForFunction(() => /"n": 1\}/.test((document.querySelector('[data-sel="plain"]') || {}).textContent || ''), null, { timeout: 15000 });
      check(true, `${label}: keyboard commit ${await page.$eval('[data-sel="plain"]', (e) => e.textContent)}`);
    } catch { check(false, `${label}: keyboard commit`); }
    await page.waitForTimeout(800);
  }

  // presets still work after a requested view; "2022 hikes" ends 2023-12-31 but its projections stretch the axis
  {
    fr = await frames(page);
    const f = fr[2].f;
    await f.click('.bar button:has-text("2022 hikes")');
    await page.waitForTimeout(300);
    const r = await geometry(f);
    const on = await f.$eval('.bar button.on', (b) => b.textContent).catch(() => null);
    check(on === '2022 hikes' && r.years.includes('2025'), `${label}: preset after view lights up and axis extends (${on}; ${r.years.join(',')})`);
    check(r.ghosts.length >= 1 && [].concat(...r.ghosts.map((g) => g.pts)).every(([x]) => x <= r.W - PAD_R + 0.5), `${label}: ghosts clipped to the extended plot`);
    await fr[2].el.screenshot({ path: path.join(OUT, `staircase_${label}_ghosts_2022preset.png`) });
  }

  // click a point in each instance; the selection must come back to Python
  for (let i = 0; i < 3; i++) {
    fr = await frames(page);
    await fr[i].el.scrollIntoViewIfNeeded();
    const box = await fr[i].el.boundingBox();
    await page.mouse.click(box.x + box.width * 0.45, box.y + 30 + 90);
    try {
      await page.waitForFunction(([n, k]) => new RegExp(`"date": "\\d{4}-\\d\\d-\\d\\d", "n": ${k}\\}`).test((document.querySelector(`[data-sel="${n}"]`) || {}).textContent || ''),
        [NAMES[i], i === 0 ? 2 : 1], { timeout: 15000 });
      const t = await page.$eval(`[data-sel="${NAMES[i]}"]`, (e) => e.textContent);
      check(true, `${label}: click round-trip ${t}`);
    } catch { check(false, `${label}: click round-trip for ${NAMES[i]}`); }
    await page.waitForTimeout(800);
  }
  fr = await frames(page);
  const hAfter = [];
  for (const { el } of fr) hAfter.push((await el.boundingBox()).height);
  check(hAfter.every((h) => h === heights[0]), `${label}: heights unchanged after selection (${hAfter.join(', ')})`);
  await page.screenshot({ path: path.join(OUT, `staircase_${label}_after_click.png`), fullPage: true });
  check(errors.length === 0, `${label}: no console errors${errors.length ? ' ' + JSON.stringify(errors) : ''}`);
  await ctx.close();
}

(async () => {
  const browser = await chromium.launch();
  await run(browser, 'desktop', { viewport: { width: 1440, height: 900 } });
  const { defaultBrowserType, ...iphone } = devices['iPhone 13'];
  await run(browser, 'iphone13', iphone);
  await browser.close();
  console.log(failures ? `${failures} check(s) failed` : 'all checks passed');
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
