const { JSDOM } = require('jsdom');
const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const files = ['data.js','ui.js','pages.js','dialogs.js','app.js'];

function boot() {
  const dom = new JSDOM(html, {
    url: 'http://localhost/design/index.html',
    runScripts: 'outside-only',
    pretendToBeVisual: true,
  });
  const w = dom.window;
  w.matchMedia = w.matchMedia || function(){ return { matches:false, addListener(){}, removeListener(){}, addEventListener(){}, removeEventListener(){} }; };
  w.HTMLElement.prototype.scrollIntoView = function(){};
  w.scrollTo = function(){};
  const realSetTimeout = w.setTimeout.bind(w);
  w.setTimeout = (fn, ms, ...args) => realSetTimeout(fn, Math.min(ms||0, 12), ...args);
  const realSetInterval = w.setInterval.bind(w);
  w.setInterval = (fn, ms, ...args) => realSetInterval(fn, Math.min(ms||0, 12), ...args);
  w.eval(files.map(f => fs.readFileSync(path.join(root,'assets',f),'utf8')).join('\n;\n'));
  return dom;
}

const wait = ms => new Promise(r => setTimeout(r, ms));
let failures = [];
function ok(cond, name) {
  if (cond) console.log('PASS', name);
  else { console.log('FAIL', name); failures.push(name); }
}
function text(doc) { return doc.body.textContent.replace(/\s+/g,' ').trim(); }
function click(doc, sel) {
  const el = doc.querySelector(sel);
  if (!el) throw new Error('missing selector ' + sel);
  el.dispatchEvent(new doc.defaultView.MouseEvent('click', { bubbles: true, cancelable: true }));
}
function change(doc, sel, value) {
  const el = doc.querySelector(sel);
  if (!el) throw new Error('missing selector ' + sel);
  if (value !== undefined) el.value = value;
  el.checked = true;
  el.dispatchEvent(new doc.defaultView.Event('change', { bubbles: true }));
}

(async () => {
  let dom = boot();
  let doc = dom.window.document;
  await wait(20);

  ok(doc.querySelectorAll('.nav-item').length === 9, 'nine sidebar destinations');
  ok(doc.querySelector('h1').textContent === 'Overview', 'overview heading');
  ok(doc.querySelectorAll('.pod').length === 4, 'four top bar status pods');
  ok(/Account mismatch/i.test(text(doc)), 'overview shows mismatch');
  ok(/LIVE trading is blocked/i.test(text(doc)), 'overview blocks LIVE');
  ok(/35••••659/.test(text(doc)), 'masked active login visible');
  ok(!/35659659|35659118|62104043/.test(doc.documentElement.outerHTML), 'no full account identifiers');
  ok(doc.querySelectorAll('[id]').length === new Set([...doc.querySelectorAll('[id]')].map(e=>e.id)).size, 'unique ids on overview');

  // account page
  click(doc, 'a[href="#/account"]');
  await wait(30);
  ok(/Account & terminal/.test(doc.querySelector('h1').textContent), 'account heading');
  ok(/Account mismatch/.test(text(doc)), 'account hero mismatch');
  ok(/mt5_account_mismatch/.test(text(doc)), 'structured mismatch code');
  ok(doc.querySelectorAll('.identity').length === 2, 'two identity cards');
  ok(/Differs/.test(text(doc)), 'comparison highlights a differing field');
  ok(/Switch MT5 to this account/.test(text(doc)), 'explicit switch label');

  // open switch confirmation
  click(doc, '[data-action="open-switch"]');
  await wait(20);
  ok(/Request account switch\?/.test(text(doc)), 'switch confirmation sheet');
  ok(/Current MT5 identity/.test(text(doc)) && /Requested identity/.test(text(doc)), 'confirm shows both identities');
  ok(/Request account switch/.test(text(doc)), 'confirmation button label');
  ok(/saved for this terminal/.test(text(doc)), 'saved credentials path explained');
  const pw = doc.querySelector('#provide-password');
  pw.checked = true; pw.dispatchEvent(new dom.window.Event('change',{bubbles:true}));
  ok(!doc.querySelector('#password-field').hidden, 'one-time password optional field appears');
  ok(/never saved, logged, or included/i.test(text(doc)), 'one-time password handling explained');
  // close and reopen so no secret is carried
  click(doc, '[data-action="close-dialog"]');
  await wait(10);
  click(doc, '[data-action="open-switch"]');
  await wait(10);
  ok(/Request account switch\?/.test(text(doc)), 'confirmation reopens cleanly');

  click(doc, '[data-action="confirm-switch"]');
  await wait(10);
  ok(/Requesting account switch/.test(text(doc)), 'blocking progress state');
  ok(doc.querySelectorAll('[data-stage]').length === 4, 'four switch stages');
  ok(!doc.querySelector('[data-action="close-dialog"]'), 'progress cannot be closed');
  await wait(500);
  ok(/Switch verified/.test(text(doc)), 'verified success result');
  ok(/Verified by MT5 readback/.test(text(doc)), 'success sourced from readback');
  click(doc, '[data-action="close-dialog"]');
  await wait(20);
  ok(/Accounts match/.test(text(doc)), 'account page updates to verified match');
  ok(/Mode unconfirmed/.test(text(doc)), 'top bar requires mode confirmation');
  ok(/Switch verified at/.test(text(doc)), 'persistent success panel');

  // mode confirmation flow
  click(doc, '[data-action="open-mode-prompt"]');
  await wait(10);
  ok(/Confirm trading mode/.test(text(doc)), 'mode confirmation dialog');
  const liveRadio = doc.querySelector('input[name="confirm-mode"][value="LIVE"]');
  liveRadio.checked = true;
  click(doc, '[data-action="confirm-mode"]');
  await wait(10);
  ok(!doc.querySelector('#mode-error').hidden, 'LIVE requires acknowledgement');
  doc.querySelector('#mode-live-ack').checked = true;
  click(doc, '[data-action="confirm-mode"]');
  await wait(20);
  ok(/LIVE mode confirmed/.test(text(doc)), 'LIVE mode confirmation reported honestly');
  ok(/LIVE controls remain blocked/.test(text(doc)), 'LIVE remains blocked after mode confirmation');

  // failure path
  dom = boot(); doc = dom.window.document; await wait(20);
  click(doc, '[data-action="open-drawer"]'); await wait(10);
  change(doc, '[data-proto="outcome"][value="failed"]');
  click(doc, '[data-action="close-drawer"]'); await wait(10);
  click(doc, 'a[href="#/account"]'); await wait(20);
  click(doc, '[data-action="open-switch"]'); await wait(10);
  click(doc, '[data-action="confirm-switch"]'); await wait(500);
  ok(/Switch not verified/.test(text(doc)), 'failed switch result');
  ok(/does not assume MT5 stayed on the previous account/i.test(text(doc)), 'failure never claims terminal stayed');
  ok(/Not read/.test(text(doc)), 'failed switch shows no unverified identity');
  click(doc, '[data-action="review-account-after-switch"]'); await wait(20);
  ok(/Unable to verify account/.test(text(doc)), 'account page reflects unverified readback');
  ok(!/35659659/.test(doc.documentElement.outerHTML), 'no full login in failure state');

  // recovery read resolves the identity
  click(doc, '[data-action="read-mt5"]'); await wait(300);
  ok(/MT5 read completed/.test(text(doc)), 'read after failure completes');
  ok(/Earlier switch not verified/.test(text(doc)), 'earlier failure retained after resolving read');
  ok(/Accounts match/.test(text(doc)), 'read verifies the requested account');

  // ambiguous path
  dom = boot(); doc = dom.window.document; await wait(20);
  click(doc, '[data-action="open-drawer"]'); await wait(10);
  change(doc, '[data-proto="outcome"][value="ambiguous"]');
  click(doc, '[data-action="close-drawer"]'); await wait(10);
  click(doc, 'a[href="#/account"]'); await wait(20);
  click(doc, '[data-action="open-switch"]'); await wait(10);
  click(doc, '[data-action="confirm-switch"]'); await wait(500);
  ok(/Switch result unknown/.test(text(doc)), 'ambiguous switch result');
  ok(/two readbacks disagreed/i.test(text(doc)), 'ambiguous result names the inconsistency');
  click(doc, '[data-action="review-account-after-switch"]'); await wait(20);
  ok(/Unable to verify account/.test(text(doc)), 'ambiguous keeps account unverified');

  // connect semantics
  dom = boot(); doc = dom.window.document; await wait(20);
  click(doc, 'a[href="#/account"]'); await wait(20);
  click(doc, '[data-action="open-connect"]'); await wait(10);
  ok(/Connect does not switch accounts/.test(text(doc)), 'connect explains it does not switch');
  click(doc, '[data-action="confirm-connect"]'); await wait(400);
  ok(/Accounts do not match/.test(text(doc)), 'connect reports mismatch');
  ok(/terminal was not changed/.test(text(doc)), 'connect does not change terminal');

  // selection preview
  dom = boot(); doc = dom.window.document; await wait(20);
  click(doc, 'a[href="#/account"]'); await wait(20);
  change(doc, '[data-radio="account"][value="a3"]');
  await wait(20);
  ok(/Selected in AXIOM \(preview\)/.test(text(doc)), 'selector updates AXIOM preview');
  ok(/Preview only/.test(text(doc)), 'preview does not claim MT5 changed');
  ok(/Accounts match/.test(text(doc)) === false, 'preview alone does not resolve mismatch');
  click(doc, '[data-action="save-selection"]'); await wait(20);
  ok(/AXIOM selection saved/.test(text(doc)), 'save selection only is explicit');
  ok(/MT5 still reports/.test(text(doc)) || /MT5 was not changed/.test(text(doc)), 'save selection does not claim a switch');

  // filters and empty states
  dom = boot(); doc = dom.window.document; await wait(20);
  click(doc, 'a[href="#/orders"]'); await wait(20);
  click(doc, '[data-action="set-order-tab"][data-value="positions"]'); await wait(20);
  ok(/No open positions/.test(text(doc)), 'empty position state');
  click(doc, '[data-action="set-order-tab"][data-value="unresolved"]'); await wait(20);
  ok(/Unknown outcome/.test(text(doc)), 'unresolved order prominent');
  click(doc, 'a[href="#/market"]'); await wait(20);
  const sel = doc.querySelector('[data-filter="symbol-status"]'); sel.value='missing'; sel.dispatchEvent(new dom.window.Event('change',{bubbles:true}));
  await wait(20);
  ok(/EURGBP.a/.test(text(doc)), 'symbol filter works');
  click(doc, 'a[href="#/activity"]'); await wait(20);
  const input = doc.querySelector('[data-filter="activity-search"]'); input.value='zzzz'; input.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
  await wait(20);
  ok(/No activity matches/.test(text(doc)), 'activity search empty state');

  // settings
  dom = boot(); doc = dom.window.document; await wait(20);
  click(doc, 'a[href="#/settings"]'); await wait(20);
  ok(/Session-only values/.test(text(doc)), 'settings separates saved and session state');
  ok(/Secrets are never shown/.test(text(doc)) || /No password, token/.test(text(doc)), 'settings does not expose secrets');
  const pathInput = doc.querySelector('[data-setting="terminalPath"]');
  pathInput.value='C:\\MT5\\terminal64.exe'; pathInput.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
  ok(!doc.querySelector('#save-bar').hidden, 'unsaved changes bar appears');
  click(doc, '[data-action="save-settings"]'); await wait(20);
  ok(/Settings saved/.test(text(doc)), 'settings save confirms');
  ok(/MT5 was not changed/.test(text(doc)), 'settings save does not imply terminal change');

  // accessibility sweep on all routes
  dom = boot(); doc = dom.window.document; await wait(20);
  const routes = ['overview','account','market','strategy','risk','orders','live','activity','settings'];
  for (const r of routes) {
    dom.window.location.hash = '#/' + r;
    await wait(25);
    const ids = [...doc.querySelectorAll('[id]')].map(e=>e.id);
    ok(ids.length === new Set(ids).size, r + ': unique ids');
    ok(doc.querySelectorAll('h1').length === 1, r + ': one h1');
    ok(!doc.querySelector('a[href="#"]'), r + ': no placeholder links');
    const controls = [...doc.querySelectorAll('button, input, select, textarea')];
    const unlabeled = controls.filter(el => {
      if (el.getAttribute('aria-label')) return false;
      if (el.id && doc.querySelector('label[for="'+el.id+'"]')) return false;
      if (el.closest('label')) return false;
      if (el.textContent.trim()) return false;
      return true;
    });
    ok(unlabeled.length === 0, r + ': form controls labelled');
    const nameless = [...doc.querySelectorAll('button')].filter(b => !b.textContent.trim() && !b.getAttribute('aria-label'));
    ok(nameless.length === 0, r + ': buttons named');
  }

  console.log('\nFAILURES:', failures.length ? failures.join(' | ') : 'none');
  process.exit(failures.length ? 1 : 0);
})().catch(e => { console.error('ERROR', e); process.exit(2); });
