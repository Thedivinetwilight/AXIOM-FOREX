const chromium = require('@sparticuz/chromium');
const puppeteer = require('puppeteer-core');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { pathToFileURL } = require('url');

const URL = pathToFileURL(path.resolve(__dirname, '..', 'index.html')).href;
const OUT = process.env.AXIOM_SHOTS || path.join(os.tmpdir(), 'axiom-ui-shots');
fs.mkdirSync(OUT, { recursive: true });
const routes = ['overview','account','market','strategy','risk','orders','live','activity','settings'];

(async () => {
  const browser = await puppeteer.launch({
    args: [...chromium.args, '--no-sandbox', '--disable-setuid-sandbox', '--font-render-hinting=none'],
    executablePath: await chromium.executablePath(),
    headless: 'shell',
    defaultViewport: { width: 1440, height: 900, deviceScaleFactor: 1 },
  });
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push('pageerror: ' + e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push('console: ' + m.text()); });

  async function go(route) {
    await page.evaluate(r => { location.hash = '#/' + r; }, route);
    await new Promise(r => setTimeout(r, 120));
  }
  async function scenario(name) {
    await page.evaluate(() => {
      const close = document.querySelector('[data-action="close-dialog"]');
      if (close) close.click();
    });
    await new Promise(r => setTimeout(r, 100));
    await page.click('[data-action="open-drawer"]');
    await new Promise(r => setTimeout(r, 80));
    await page.evaluate(n => {
      const el = document.querySelector(`[data-proto="scenario"][value="${n}"]`);
      el.checked = true;
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }, name);
    await new Promise(r => setTimeout(r, 120));
    await page.click('[data-action="close-drawer"]');
    await new Promise(r => setTimeout(r, 100));
  }
  async function setOutcome(value) {
    await page.click('[data-action="open-drawer"]');
    await new Promise(r => setTimeout(r, 80));
    await page.evaluate(v => {
      const el = document.querySelector(`[data-proto="outcome"][value="${v}"]`);
      el.checked = true;
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }, value);
    await new Promise(r => setTimeout(r, 100));
    await page.click('[data-action="close-drawer"]');
    await new Promise(r => setTimeout(r, 100));
  }
  async function shot(name, full = false) {
    await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: full });
  }
  async function waitDialog(match, timeout = 12000) {
    await page.waitForFunction(
      text => {
        const dialog = document.querySelector('.dialog');
        return !!(dialog && dialog.innerText.indexOf(text) >= 0);
      },
      { timeout },
      match
    );
    /* let the 180 ms dialog-in animation finish before capturing */
    await new Promise(r => setTimeout(r, 350));
  }

  await page.goto(URL, { waitUntil: 'load' });
  await new Promise(r => setTimeout(r, 400));

  // all routes, mismatch baseline
  for (const r of routes) {
    await go(r);
    await shot('1440-' + r, false);
    await shot('full-1440-' + r, true);
  }

  // account states
  for (const s of ['match','mismatch-server','unverified','disconnected','empty']) {
    await scenario(s);
    await go('account');
    await shot('account-' + s, true);
  }
  await scenario('mismatch-login');
  await go('account');

  // switch confirmation + password + progress + outcomes
  await page.click('[data-action="open-switch"]');
  await new Promise(r => setTimeout(r, 150));
  await shot('dialog-switch-confirm');
  await page.evaluate(() => {
    const cb = document.querySelector('#provide-password');
    cb.checked = true;
    cb.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await new Promise(r => setTimeout(r, 100));
  await shot('dialog-switch-password');
  await page.click('[data-action="close-dialog"]');
  await new Promise(r => setTimeout(r, 100));

  await page.click('[data-action="open-switch"]');
  await new Promise(r => setTimeout(r, 100));
  await page.click('[data-action="confirm-switch"]');
  await new Promise(r => setTimeout(r, 500));
  await shot('dialog-switch-progress');
  await waitDialog('Switch verified');
  await shot('dialog-switch-success');
  await page.click('[data-action="close-dialog"]');
  await new Promise(r => setTimeout(r, 200));
  await shot('account-after-switch-success', true);
  await go('live');
  await shot('live-after-switch-success', true);

  // failed outcome
  await scenario('mismatch-login');
  await setOutcome('failed');
  await go('account');
  await page.click('[data-action="open-switch"]');
  await new Promise(r => setTimeout(r, 100));
  await page.click('[data-action="confirm-switch"]');
  await waitDialog('Switch not verified');
  await shot('dialog-switch-failed');
  await page.click('[data-action="close-dialog"]');
  await new Promise(r => setTimeout(r, 200));
  await shot('account-after-switch-failed', true);
  await setOutcome('success');

  // ambiguous outcome
  await scenario('mismatch-login');
  await setOutcome('ambiguous');
  await go('account');
  await page.click('[data-action="open-switch"]');
  await new Promise(r => setTimeout(r, 100));
  await page.click('[data-action="confirm-switch"]');
  await waitDialog('Switch result unknown');
  await shot('dialog-switch-ambiguous');
  await page.click('[data-action="close-dialog"]');
  await new Promise(r => setTimeout(r, 200));
  await shot('account-after-switch-ambiguous', true);

  // connect
  await scenario('mismatch-login');
  await go('account');
  await page.click('[data-action="open-connect"]');
  await new Promise(r => setTimeout(r, 100));
  await shot('dialog-connect');
  await page.click('[data-action="confirm-connect"]');
  await waitDialog('Accounts do not match');
  await shot('dialog-connect-result');

  // mode confirm (unconfirmed state on Live controls)
  await page.evaluate(() => { const c = document.querySelector('[data-action="close-dialog"]'); if (c) c.click(); });
  await new Promise(r => setTimeout(r, 100));
  await page.click('[data-action="open-drawer"]').catch(()=>{});
  await new Promise(r => setTimeout(r, 80));
  await page.evaluate(() => {
    const el = document.querySelector('[data-proto="live"][value="unconfirmed"]');
    el.checked = true;
    el.dispatchEvent(new Event('change', { bubbles: true }));
  });
  await new Promise(r => setTimeout(r, 120));
  await page.click('[data-action="close-drawer"]');
  await new Promise(r => setTimeout(r, 120));
  await go('live');
  await page.click('[data-action="open-mode-prompt"]');
  await new Promise(r => setTimeout(r, 120));
  await shot('dialog-mode');
  await page.evaluate(() => document.querySelector('[data-action="close-dialog"]').click());
  await new Promise(r => setTimeout(r, 80));

  // live presets
  await go('live');
  for (const p of ['blocked','unconfirmed','disarmed','ready']) {
    await page.click('[data-action="open-drawer"]');
    await new Promise(r => setTimeout(r, 60));
    await page.evaluate(v => {
      const el = document.querySelector(`[data-proto="live"][value="${v}"]`);
      el.checked = true;
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }, p);
    await new Promise(r => setTimeout(r, 100));
    await page.click('[data-action="close-drawer"]');
    await new Promise(r => setTimeout(r, 120));
    await shot('live-' + p, true);
    if (p === 'disarmed') {
      await page.click('[data-action="open-arm"]').catch(()=>{});
      await new Promise(r => setTimeout(r, 120));
      await shot('dialog-arm');
      await page.click('[data-action="close-dialog"]').catch(()=>{});
      await new Promise(r => setTimeout(r, 80));
    }
  }

  // dialogs on other pages
  await go('market');
  await page.click('[data-action="open-map-symbol"]').catch(()=>{});
  await new Promise(r => setTimeout(r, 120));
  await shot('dialog-map-symbol');
  await page.keyboard.press('Escape');

  await go('orders');
  await page.click('[data-action="open-read-broker"]').catch(()=>{});
  await new Promise(r => setTimeout(r, 120));
  await shot('dialog-read-broker');
  await page.keyboard.press('Escape');

  await go('activity');
  await page.click('[data-action="open-evidence"]').catch(()=>{});
  await new Promise(r => setTimeout(r, 120));
  await shot('dialog-evidence');
  await page.keyboard.press('Escape');

  // responsive widths with account page and overview
  await scenario('mismatch-login');
  for (const w of [1200, 1100, 1024, 900, 768, 390]) {
    await page.setViewport({ width: w, height: 900, deviceScaleFactor: 1 });
    await go('overview');
    await shot(`w${w}-overview`, false);
    await go('account');
    await shot(`w${w}-account`, true);
    await go('orders');
    await shot(`w${w}-orders`, false);
  }

  // audits at 1440
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
  const audit = {};
  for (const r of routes) {
    await go(r);
    audit[r] = await page.evaluate(() => {
      const vis = el => {
        const s = getComputedStyle(el);
        return s.display !== 'none' && s.visibility !== 'hidden' && el.offsetParent !== null;
      };
      const controls = [...document.querySelectorAll('button, input, select, textarea, a[href]')].filter(vis);
      const unlabeled = controls.filter(el => {
        if (el.getAttribute('aria-label')) return false;
        if (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) return false;
        if (el.closest('label')) return false;
        if ((el.textContent || '').trim()) return false;
        return true;
      }).map(el => el.outerHTML.slice(0, 120));
      const nameless = [...document.querySelectorAll('button, a[href]')].filter(vis)
        .filter(el => !(el.textContent || '').trim() && !el.getAttribute('aria-label'))
        .map(el => el.outerHTML.slice(0, 120));
      const ids = [...document.querySelectorAll('[id]')].map(e => e.id);
      const dup = ids.filter((id, i) => ids.indexOf(id) !== i);
      const small = [...document.querySelectorAll('button, a.btn, a.nav-item')].filter(vis)
        .map(el => ({ t: (el.textContent || '').trim().slice(0, 30), h: Math.round(el.getBoundingClientRect().height) }))
        .filter(x => x.h > 0 && x.h < 32);
      const overflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
      const tables = [...document.querySelectorAll('table')].filter(vis).map(t => {
        const p = t.parentElement;
        return { inScroller: !!t.closest('.table-scroll, .table-wrap'), escape: t.scrollWidth > (p ? p.clientWidth : 0) + 2 };
      });
      const h1s = [...document.querySelectorAll('h1')].filter(vis).map(e => e.textContent.trim());
      const pods = [...document.querySelectorAll('.pods > .pod')];
      const podData = pods.map(el => ({ cls: el.className, display: getComputedStyle(el).display, w: Math.round(el.getBoundingClientRect().width), min: getComputedStyle(el).minWidth }));
      return { unlabeled, nameless, dup, small, overflow, tables, h1s, podData, podScroll: { sw: document.querySelector('.pods').scrollWidth, cw: document.querySelector('.pods').clientWidth } };
    });
  }

  // contrast audit
  await go('overview');
  const contrast = await page.evaluate(() => {
    function lum(c) {
      const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null;
      const p = m[1].split(',').map(x => parseFloat(x));
      if (p.length === 4 && p[3] === 0) return null;
      const rgb = p.slice(0,3).map(v => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); });
      return 0.2126*rgb[0] + 0.7152*rgb[1] + 0.0722*rgb[2];
    }
    function bg(el) {
      let n = el;
      while (n && n !== document.documentElement) {
        const c = getComputedStyle(n).backgroundColor;
        if (c && !/rgba\([^)]*,\s*0\)/.test(c) && c !== 'transparent') return c;
        n = n.parentElement;
      }
      return 'rgb(255,255,255)';
    }
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node, seen = new Set();
    while ((node = walker.nextNode())) {
      const t = node.textContent.trim();
      if (!t) continue;
      const el = node.parentElement;
      if (!el || seen.has(el)) continue;
      seen.add(el);
      if (el.closest('[hidden], .sr-only, script, style')) continue;
      if (el.offsetParent === null) continue;
      const s = getComputedStyle(el);
      const fg = s.color, b = bg(el);
      const l1 = lum(fg), l2 = lum(b);
      if (l1 == null || l2 == null) continue;
      const ratio = (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05);
      const size = parseFloat(s.fontSize), weight = parseInt(s.fontWeight, 10) || 400;
      const large = size >= 24 || (size >= 18.66 && weight >= 700);
      if (ratio < (large ? 3 : 4.5)) {
        out.push({ text: t.slice(0,40), fg, bg: b, size, weight, ratio: Math.round(ratio*100)/100 });
      }
    }
    return out;
  });

  fs.writeFileSync(`${OUT}/audit.json`, JSON.stringify({ audit, contrast, errors }, null, 1));
  console.log('PAGE ERRORS', errors.length ? errors : 'none');
  console.log('AUDIT');
  for (const r of routes) {
    const a = audit[r];
    console.log(r, 'overflow', a.overflow, 'dup', a.dup.length, 'unlabeled', a.unlabeled.length, 'nameless', a.nameless.length, 'small', a.small.length, 'h1', a.h1s.join('|'), 'tables', JSON.stringify(a.tables));
    console.log('  pods', JSON.stringify(a.podData), 'scroll', JSON.stringify(a.podScroll));
    if (a.small.length) console.log('  small:', a.small.slice(0,5));
  }
  console.log('CONTRAST FAILURES', contrast.length);
  console.log(contrast.slice(0, 25));
  await browser.close();
})().catch(e => { console.error('FATAL', e); process.exit(1); });
