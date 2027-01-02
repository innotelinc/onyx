#!/usr/bin/env node
// Prism web UI smoke check (docker/onyx-web/index.html).
//
// The UI is one hand-written inline script with no build step, so a typo or a
// bad edit is only caught by a browser. This runs that script for real in a VM
// with a minimal DOM stub and asserts the behaviour that has actually broken
// before: capacity rendering for a visible pool, a pool that is mounted but
// invisible to onyx-api, a host with no storage, the presence of the cloud
// provider configuration in the Shares tab, and the v0.4 platform pages (apps,
// VMs, objects) actually rendering what the API returns.
//
// Run directly (`node scripts/web-ui-check.js`) or through `make check`.
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const uiPath = path.join(__dirname, '..', 'docker', 'onyx-web', 'index.html');
const html = fs.readFileSync(uiPath, 'utf8');

// The page has a small pre-paint theme snippet and the theme switch in the
// head; the application is the last inline script. Taking the first one would
// instrument the theme decision rather than the console.
const start = html.lastIndexOf('<script>');
const end = html.indexOf('</script>', start);
if (start < 0 || end < 0) {
  console.error('web-ui-check: no inline <script> found in ' + uiPath);
  process.exit(1);
}
const code = html.slice(start + '<script>'.length, end);

// The app is an IIFE; expose the functions under test before it closes.
const hook =
  '\n    globalThis.__onyx = { loadStorageOverview: loadStorageOverview, formatBytes: formatBytes,' +
  ' viewShares: viewShares, viewStorage: viewStorage, viewFiles: viewFiles,' +
  ' viewDashboard: viewDashboard, viewScrub: viewScrub, shareConnections: shareConnections,' +
  ' viewApps: viewApps, viewVMs: viewVMs, viewObjects: viewObjects, loadBuckets: loadBuckets,' +
  ' loadUsers: loadUsers, viewUsers: viewUsers, userSambaPanel: userSambaPanel,' +
  ' shareAccessPanel: shareAccessPanel, shareAuditPanel: shareAuditPanel,' +
  ' userCleanupWarnings: userCleanupWarnings,' +
  ' apiJSON: apiJSON, apiFetch: apiFetch, submitApiLogin: submitApiLogin,' +
  ' apiOpen: apiOpen, apiDownload: apiDownload, apiFileName: apiFileName,' +
  ' viewAudit: viewAudit, views: VIEWS };\n';
const instrumented = code.replace(/\}\)\(\);\s*$/, hook + '  })();\n');

function element(id) {
  return {
    id: id || '', innerHTML: '', textContent: '', value: '', checked: false,
    disabled: false, style: {}, dataset: {}, parentNode: null, tagName: '', clicked: 0,
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    setAttribute() {}, getAttribute() { return null; }, removeAttribute() {}, toggleAttribute() {},
    closest() { return null; }, scrollIntoView() {},
    addEventListener() {}, querySelectorAll: () => [], querySelector: () => null,
    appendChild(child) { if (child) child.parentNode = this; return child; },
    removeChild(child) { if (child) child.parentNode = null; return child; },
    insertAdjacentHTML() {}, focus() {},
    click() { this.clicked++; if (this.onclick) this.onclick(); },
  };
}

const elements = {};
const store = {};
const sessionStore = { 'onyx.apiAuth': 'Basic dGVzdDp0ZXN0' };
const sessionStorage = {
  getItem: (k) => (k in sessionStore ? sessionStore[k] : null),
  setItem: (k, v) => { sessionStore[k] = String(v); },
  removeItem: (k) => { delete sessionStore[k]; },
};
let payloadFor = () => ({});
let lastFetch = null;
let fetchHandler = null;
const createdElements = [];
const blobURLs = [];
let nextWindow = null;
const openedWindows = [];

const sandbox = {
  console: { log() {}, warn() {}, error() {} },
  document: {
    getElementById: (id) => (elements[id] || (elements[id] = element(id))),
    querySelectorAll: () => [], querySelector: () => null,
    documentElement: {
      dataset: {},
      setAttribute() {}, getAttribute() { return null; }, removeAttribute() {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    },
    addEventListener() {},
    createElement: (tag) => { const node = element(''); node.tagName = String(tag || '').toUpperCase(); createdElements.push(node); return node; },
    body: Object.assign(element('body'), { classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } } }),
  },
  window: {
    location: { hash: '', hostname: 'localhost' }, addEventListener() {}, prompt() {},
    open(url, target) {
      if (nextWindow === false) return null;
      const win = nextWindow || { location: url || '', opener: 'opener', closed: false, close() { this.closed = true; } };
      win.openArgs = [url || '', target || ''];
      openedWindows.push(win);
      return win;
    },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    sessionStorage,
  },
  location: { hash: '', hostname: 'localhost', reload() {} },
  localStorage: {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  },
  sessionStorage,
  URL: {
    createObjectURL: (blob) => {
      const url = 'blob:onyx-test/' + (blobURLs.length + 1);
      blobURLs.push({ url, blob });
      return url;
    },
    revokeObjectURL: () => {},
  },
  btoa: (s) => Buffer.from(String(s), 'binary').toString('base64'),
  fetch: (url, options) => {
    const record = { url: String(url), options: options || {} };
    lastFetch = record;
    if (fetchHandler) return fetchHandler(record);
    const target = String(url).replace(/^.*\/api\/v1/, '');
    const body = payloadFor(target);
    if (body === undefined) {
      return Promise.resolve({ ok: false, json: () => Promise.resolve({ error: { message: 'no stub for ' + target } }) });
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve(body) });
  },
  setTimeout, clearTimeout, setInterval: () => 0, clearInterval: () => {},
  requestAnimationFrame: (fn) => setTimeout(fn, 0),
  Promise, Date, Math, Number, String, Object, Array, JSON,
  parseInt, parseFloat, isNaN, encodeURIComponent, decodeURIComponent,
  FormData: class {}, alert() {}, confirm: () => true, navigator: {},
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);

try {
  vm.runInContext(instrumented, sandbox, { filename: 'onyx-web-inline.js' });
} catch (err) {
  // The bootstrap paints the initial route; a stub DOM can refuse parts of it
  // without invalidating the functions under test.
  console.error('web-ui-check: bootstrap threw: ' + err.message);
}
if (!sandbox.__onyx) {
  console.error('web-ui-check: the inline script did not define its functions (syntax error?)');
  process.exit(1);
}
const ui = sandbox.__onyx;
const el = (id) => (elements[id] || (elements[id] = element(id)));

const failures = [];
let checkCount = 0;
function check(name, ok, detail) {
  checkCount++;
  if (ok) return;
  failures.push(name + (detail ? ': ' + detail : ''));
}

const storageCard = el('storage-card');
const warning = el('file-storage-warning');

const cases = [
  {
    name: 'visible pool shows its own capacity',
    payload: {
      storage_root: '/mnt/onyx', warnings: [],
      primary: { name: 'main-pool', total_bytes: 2199023255552, free_bytes: 103079215104 },
      entries: [{ name: 'main-pool', visible: true, mounted: true }],
    },
    expect: (card, warn) =>
      card.includes('2.00 TB') && card.includes('main-pool') && card.includes('96.00 GB free') && warn === '',
  },
  {
    name: 'a mounted but invisible pool is not reported as "no storage"',
    payload: {
      storage_root: '/mnt/onyx',
      warnings: ['main-pool is mounted at /mnt/onyx/main-pool by the data plane but is not visible to onyx-api: the mount namespace is not shared. Run `mount --make-shared /mnt/onyx` on the host and restart the stack.'],
      primary: null,
      entries: [{ name: 'main-pool', visible: false, mounted: true }],
    },
    expect: (card, warn) => card.includes('Mounted') && warn.includes('mount --make-shared'),
  },
  {
    name: 'no storage is reported plainly',
    payload: {
      storage_root: '/mnt/onyx',
      warnings: ['No storage is mounted under /mnt/onyx. Create a pool from the Storage page or attach a device.'],
      primary: null, entries: [],
    },
    expect: (card, warn) => card.includes('No pool mounted') && warn.includes('No storage is mounted'),
  },
];

(async () => {
  for (const c of cases) {
    payloadFor = (target) => (target === '/storage/overview' ? c.payload : {});
    storageCard.innerHTML = '';
    warning.innerHTML = '';
    await ui.loadStorageOverview();
    check(c.name, c.expect(storageCard.innerHTML, warning.innerHTML),
      'card=' + storageCard.innerHTML + ' warning=' + warning.innerHTML);
  }

  lastFetch = null;
  payloadFor = () => ({});
  await ui.apiJSON('/pools');
  check('API calls carry the stored Basic Auth login',
    !!lastFetch && !!lastFetch.options.headers && lastFetch.options.headers.Authorization === 'Basic dGVzdDp0ZXN0',
    JSON.stringify(lastFetch));
  check('the console has an API login dialog', html.includes('id="api-login-form"') && html.includes('id="api-login-password"'));

  const shares = ui.viewShares();
  check('Shares tab configures cloud providers', shares.includes('id="share-remote"'));
  check('Shares tab has the provider picker', shares.includes('id="remote-provider"'));
  check('Shares tab can clone to a target', shares.includes('id="remote-clone"'));
  check('cloud configuration sits above the share list',
    shares.indexOf('id="share-remote"') < shares.indexOf('id="share-list"'));

  const storage = ui.viewStorage();
  check('Storage page has a capacity card', storage.includes('id="storage-card"'));
  check('Storage page has a working refresh control', storage.includes('id="storage-refresh"'));
  check('Storage page reaches scrub maintenance', storage.includes('id="storage-scrub"'));
  check('Files page has room for the storage notice', ui.viewFiles().includes('id="file-storage-warning"'));

  // --- the redesigned shell -------------------------------------------------
  // The console wears the shared Unity theme, and its left rail is the only
  // navigation and the only collapse control. The old right-hand activity rail
  // was hard-coded placeholder text, so its absence is as important as the new
  // overview's presence.
  check('the console serves the shared Unity theme', html.includes('/unity-theme.css') && html.includes('/unity-theme.js'));
  check('ONYX wears the operations scheme', html.includes('data-scheme="operations"'));
  check('the rail is the only collapse control', html.includes('id="rail-toggle"') && !html.includes('id="collapse"'));
  check('the stale activity rail is gone', !html.includes('aria-label="Activity"') && !html.includes('System status endpoint connected'));

  const dashboard = ui.viewDashboard();
  check('Overview leads with capacity', dashboard.includes('id="overview-capacity-ring"') && dashboard.includes('id="overview-capacity-pct"'));
  check('Overview has a needs-attention queue', dashboard.includes('id="overview-attention"'));
  check('Overview reads the access trail', dashboard.includes('id="overview-activity"'));
  check('Overview lists pools and services', dashboard.includes('id="overview-pools"') && dashboard.includes('id="overview-services"'));
  check('the stale safety-plane card is gone', !dashboard.includes('Safety plane') && !dashboard.includes('Obsidian'));

  const scrub = ui.viewScrub();
  check('Scrub page lists pools rather than asking for a name', scrub.includes('id="scrub-pools"') && !scrub.includes('id="scrub-configure"'));

  // Connection strings are built per protocol. A malformed map here used to
  // return undefined and throw in the Shares list, so the count is pinned.
  const connections = ui.shareConnections({ name: 'media', path: '/mnt/onyx/main-pool/media', protocols: ['SHARE_PROTOCOL_SMB', 'SHARE_PROTOCOL_NFS'] });
  check('share connections cover every protocol', connections.length === 3, JSON.stringify(connections));
  check('share connections use the protocol names', connections.map((pair) => pair[0]).join(',').includes('SMB (macOS / Linux)') && connections.map((pair) => pair[1]).join(',').includes('smb://'), JSON.stringify(connections));

  // --- Shares: who can reach a share, and whether SMB will actually let them ---
  // A grant is rendered into smb.conf's `valid users`, and Samba treats a name
  // with no account of its own as nobody: the share is granted and still
  // refuses them, which is the confusing case the panel has to name.
  payloadFor = (target) => {
    if (target === '/shares/media/access') return { access: [{ share: 'media', username: 'alex', mode: 'read' }], samba_accounts: ['dana'] };
    if (target === '/users') return { users: [{ id: 'u1', username: 'alex' }, { id: 'u2', username: 'dana' }] };
    return {};
  };
  const detail = el('share-detail');
  detail.innerHTML = '';
  await ui.shareAccessPanel('media');
  check('the access panel offers a save', detail.innerHTML.includes('id="share-grant-save"'), detail.innerHTML);
  check('the access panel lists every user', detail.innerHTML.includes('data-share-grant="alex"') && detail.innerHTML.includes('data-share-grant="dana"'), detail.innerHTML);
  check('a grant with no SMB account is called out', detail.innerHTML.includes('SMB sign-in needed') && detail.innerHTML.includes('no SMB account'), detail.innerHTML);
  check('a grant with an account is not called out', (detail.innerHTML.match(/no SMB account/g) || []).length === 1, detail.innerHTML);
  check('the access panel links to the trail', detail.innerHTML.includes('id="share-grant-history"'), detail.innerHTML);

  payloadFor = (target) => (target === '/audit/access?share=media' ? {
    events: [
      { kind: 'denied', username: 'mallory', method: 'PUT', detail: 'PUT not granted', ts: '2026-09-19T10:00:00Z' },
      { kind: 'grant', username: 'dana', mode: 'read-write', actor: 'ada', ts: '2026-09-19T09:00:00Z' },
    ],
  } : {});
  detail.innerHTML = '';
  await ui.shareAuditPanel('media');
  check('the trail shows a refusal with its method', detail.innerHTML.includes('mallory') && detail.innerHTML.includes('refused') && detail.innerHTML.includes('PUT'), detail.innerHTML);
  check('the trail shows a grant with its mode and actor', detail.innerHTML.includes('dana') && detail.innerHTML.includes('read-write') && detail.innerHTML.includes('by ada'), detail.innerHTML);

  // --- Users: the SMB side of an account ---
  payloadFor = (target) => {
    if (target === '/users') return { users: [{ id: 'u1', username: 'alex', role: 'user' }, { id: 'u2', username: 'dana', role: 'user' }], authentik: { enabled: true } };
    if (target === '/samba/accounts') return { available: true, accounts: ['dana'] };
    return {};
  };
  const users = el('user-list');
  users.innerHTML = '';
  await ui.loadUsers();
  check('a user with a Samba account is marked SMB ready', users.innerHTML.includes('SMB ready'), users.innerHTML);
  check('SMB readiness is per user, not per page', (users.innerHTML.match(/SMB ready/g) || []).length === 1, users.innerHTML);
  check('every user can be given an SMB password', (users.innerHTML.match(/SMB password/g) || []).length === 2, users.innerHTML);
  check('an existing SMB account can be removed', users.innerHTML.includes('data-user-smb-remove="u2"'), users.innerHTML);
  check('the Users page has room for the password form', ui.viewUsers().includes('id="user-detail"'));

  // A removal that succeeds can still leave a permission behind. That is the
  // case worth warning about, and a clean removal must stay quiet.
  check('a left-behind SMB account is warned about',
    ui.userCleanupWarnings({ samba_account: 'onyx-core is not reachable' }, 'dana').some((m) => m.includes('still has an SMB account')),
    JSON.stringify(ui.userCleanupWarnings({ samba_account: 'onyx-core is not reachable' }, 'dana')));
  check('uncleared share grants are warned about',
    ui.userCleanupWarnings({ grants_error: 'boom' }, 'dana').some((m) => m.includes('could not be cleared')),
    JSON.stringify(ui.userCleanupWarnings({ grants_error: 'boom' }, 'dana')));
  check('a clean removal warns about nothing',
    ui.userCleanupWarnings({ samba_account: 'removed', grants_removed: 2 }, 'dana').length === 0,
    JSON.stringify(ui.userCleanupWarnings({ samba_account: 'removed', grants_removed: 2 }, 'dana')));
  check('a missing Samba half is not an error',
    ui.userCleanupWarnings({ samba_account: 'skipped' }, 'dana').length === 0,
    JSON.stringify(ui.userCleanupWarnings({ samba_account: 'skipped' }, 'dana')));

  const userDetail = el('user-detail');
  userDetail.innerHTML = '';
  ui.userSambaPanel('u1', 'alex');
  check('the SMB password form asks twice', userDetail.innerHTML.includes('id="smb-password"') && userDetail.innerHTML.includes('id="smb-password-repeat"'), userDetail.innerHTML);

  // v0.4 "Jade" platform pages. The Apps page used to be a placeholder saying
  // the app store would land later; these checks are what keep it from quietly
  // becoming one again when someone reverts a render branch.
  const apps = ui.viewApps();
  check('Apps page renders the catalog', apps.includes('id="app-catalog"'));
  check('Apps page renders installed apps', apps.includes('id="app-installed"'));
  check('Apps page renders containers', apps.includes('id="app-containers"'));
  check('Apps page is no longer a placeholder', !apps.includes('land in v0.4'));

  const vms = ui.viewVMs();
  check('VMs page has a create form', vms.includes('id="vm-create"'));
  check('VMs page lists machines', vms.includes('id="vm-list"'));

  const objects = ui.viewObjects();
  check('Objects page creates buckets', objects.includes('id="bucket-create"'));
  check('Objects page offers configured remotes as targets', objects.includes('id="bucket-remotes"'));
  check('Objects page lists buckets', objects.includes('id="bucket-list"'));

  const navIDs = (ui.views || []).map((view) => view.id);
  check('the nav offers the VMs and Objects pages', navIDs.includes('vms') && navIDs.includes('objects'), 'ids=' + navIDs);
  check('the nav starts at the Overview', navIDs[0] === 'overview', 'ids=' + navIDs);
  check('Scrub is a storage action, not a top-level destination', !navIDs.includes('scrub'), 'ids=' + navIDs);

  // A tiered bucket has to show the remote it mirrors to and its eviction
  // policy; a local bucket must not claim a cloud target it does not have.
  const bucketCases = [
    {
      name: 'a tiered bucket shows its target and eviction age',
      payload: {
        buckets: [{
          name: 'documents', tier: 'TIERED', cloudTarget: 'b2-archive:',
          localObjects: '4', cloudObjects: '4', lastSyncAt: '2026-09-18T01:00:00Z', evictAfterDays: 30,
        }],
      },
      expect: (htmlOut) =>
        htmlOut.includes('documents') && htmlOut.includes('b2-archive:') &&
        htmlOut.includes('evict after 30 days') && htmlOut.includes('4 objects in the cloud') &&
        htmlOut.includes('data-bucket-sync=') && htmlOut.includes('data-bucket-evict='),
    },
    {
      name: 'a local bucket shows no cloud target',
      payload: { buckets: [{ name: 'local-data', tier: 'LOCAL', localObjects: '1' }] },
      expect: (htmlOut) =>
        htmlOut.includes('local-data') && htmlOut.includes('1 object local') &&
        !htmlOut.includes('data-bucket-sync=') && !htmlOut.includes('data-bucket-evict=') &&
        !htmlOut.includes('in the cloud'),
    },
  ];
  for (const c of bucketCases) {
    payloadFor = (target) => (target === '/buckets' ? c.payload : target === '/storage/remotes' ? { remotes: ['b2-archive'] } : {});
    const list = el('bucket-list');
    list.innerHTML = '';
    await ui.loadBuckets();
    check(c.name, c.expect(list.innerHTML), 'list=' + list.innerHTML);
  }

  // --- API login, authenticated downloads, and retry after a stale login ----
  const flush = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setTimeout(r, 0)); };
  const basic = (user, pass) => 'Basic ' + Buffer.from(user + ':' + pass).toString('base64');
  const goodAuth = basic('onyx-api', 'correct');
  const staleAuth = basic('onyx-api', 'stale');

  delete sessionStore['onyx.apiAuth'];
  el('api-login').dataset.open = 'false';
  el('api-login-error').textContent = '';
  let loginVerifications = [];
  fetchHandler = (req) => {
    if (req.url.endsWith('/system/status')) {
      const auth = req.options.headers && req.options.headers.authorization;
      loginVerifications.push(auth);
      if (auth === goodAuth) return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ status: 'ok' }) });
      return Promise.reject(new TypeError('Failed to fetch'));
    }
    if (req.url.endsWith('/api/v1/pools')) return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ pools: [] }) });
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
  };
  lastFetch = null;
  const pendingPools = ui.apiJSON('/pools');
  await flush();
  check('a missing login opens the dialog before calling the API',
    el('api-login').dataset.open === 'true' && loginVerifications.length === 0 && lastFetch === null,
    'open=' + el('api-login').dataset.open + ' verifications=' + JSON.stringify(loginVerifications));
  el('api-login-user').value = 'onyx-api';
  el('api-login-password').value = 'wrong';
  ui.submitApiLogin({ preventDefault() {} });
  await flush();
  check('a refused login keeps the dialog open and saves nothing',
    el('api-login').dataset.open === 'true' && !sessionStore['onyx.apiAuth'] && el('api-login-error').textContent.includes('Login failed'),
    'open=' + el('api-login').dataset.open + ' error=' + el('api-login-error').textContent);
  el('api-login-password').value = 'correct';
  ui.submitApiLogin({ preventDefault() {} });
  const poolsData = await pendingPools;
  check('a good login saves the header and releases the waiting request',
    sessionStore['onyx.apiAuth'] === goodAuth && el('api-login').dataset.open === 'false' && Array.isArray(poolsData.pools),
    'stored=' + sessionStore['onyx.apiAuth'] + ' open=' + el('api-login').dataset.open);
  check('the released request carries the new login',
    !!lastFetch && lastFetch.url.endsWith('/api/v1/pools') && lastFetch.options.headers.Authorization === goodAuth,
    JSON.stringify(lastFetch && lastFetch.options.headers));

  // Two requests hit a stale saved login at once. Both must wait on one login
  // dialog and both must retry with the new header.
  sessionStore['onyx.apiAuth'] = staleAuth;
  el('api-login').dataset.open = 'false';
  el('api-login-error').textContent = '';
  const pathAuths = [];
  fetchHandler = (req) => {
    const auth = req.options.headers && (req.options.headers.Authorization || req.options.headers.authorization);
    if (req.url.endsWith('/system/status')) {
      if (auth === goodAuth) return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
      return Promise.reject(new TypeError('Failed to fetch'));
    }
    pathAuths.push([req.url, auth]);
    if (auth === staleAuth) return Promise.reject(new TypeError('Failed to fetch'));
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
  };
  const staleOne = ui.apiJSON('/pools');
  const staleTwo = ui.apiJSON('/files');
  await flush();
  check('stale saved logins open one login dialog and clear the bad header',
    el('api-login').dataset.open === 'true' && !sessionStore['onyx.apiAuth'] && el('api-login-error').textContent.includes('not accepted'),
    'open=' + el('api-login').dataset.open + ' stored=' + sessionStore['onyx.apiAuth'] + ' error=' + el('api-login-error').textContent);
  el('api-login-user').value = 'onyx-api';
  el('api-login-password').value = 'correct';
  ui.submitApiLogin({ preventDefault() {} });
  await Promise.all([staleOne, staleTwo]);
  const goodRetries = pathAuths.filter((pair) => pair[1] === goodAuth).map((pair) => pair[0]);
  check('concurrent stale requests both retry with the new login',
    goodRetries.some((u) => u.endsWith('/api/v1/pools')) && goodRetries.some((u) => u.endsWith('/api/v1/files')) && el('api-login').dataset.open === 'false',
    JSON.stringify(pathAuths));

  // Downloads and file views used to be plain links, which cannot carry the
  // Authorization header. They must fetch with the login, then use a blob.
  sessionStore['onyx.apiAuth'] = goodAuth;
  fetchHandler = () => Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({}),
    blob: () => Promise.resolve({ size: 5, type: 'text/plain' }),
  });
  lastFetch = null;
  const beforeDownloads = createdElements.length;
  await ui.apiDownload('/files/content?download=1&path=a%2Fb.txt', ui.apiFileName('a/b.txt'));
  const anchor = createdElements.slice(beforeDownloads).filter((node) => node.tagName === 'A').pop();
  const dlBlob = blobURLs[blobURLs.length - 1];
  check('download fetches with the API login',
    !!lastFetch && lastFetch.url.endsWith('/api/v1/files/content?download=1&path=a%2Fb.txt') && lastFetch.options.headers.Authorization === goodAuth,
    JSON.stringify(lastFetch && { url: lastFetch.url, auth: lastFetch.options.headers.Authorization }));
  check('download saves the blob under the file name',
    !!anchor && anchor.download === 'b.txt' && !!dlBlob && anchor.href === dlBlob.url && anchor.clicked === 1 && anchor.parentNode === sandbox.document.body,
    JSON.stringify(anchor && { href: anchor.href, download: anchor.download, clicked: anchor.clicked, parent: !!anchor.parentNode }));

  const viewWin = { location: 'about:blank', opener: 'opener', closed: false, close() { this.closed = true; } };
  nextWindow = viewWin;
  lastFetch = null;
  await ui.apiOpen('/files/content?path=a%2Fb.txt');
  const viewBlob = blobURLs[blobURLs.length - 1];
  check('view opens a blob URL with the API login',
    !!viewBlob && viewWin.location === viewBlob.url && viewWin.opener === null &&
      openedWindows.includes(viewWin) && !!lastFetch &&
      lastFetch.url.endsWith('/api/v1/files/content?path=a%2Fb.txt') &&
      lastFetch.options.headers.Authorization === goodAuth,
    JSON.stringify({ location: viewWin.location, opener: viewWin.opener, url: lastFetch && lastFetch.url }));
  nextWindow = null;
  check('the console has no unauthenticated API links left',
    (code.match(/window\.open\(API \+|href="' \+ API \+/g) || []).length === 0,
    JSON.stringify(code.match(/window\.open\(API \+|href="' \+ API \+/g)));
  check('viewAudit renders a download button, not a direct API link',
    ui.viewAudit().includes('id="audit-csv"') && !ui.viewAudit().includes('/audit?format=csv'));

  if (failures.length) {
    console.error('web-ui-check: ' + failures.length + ' check(s) failed');
    for (const f of failures) console.error('  - ' + f);
    process.exit(1);
  }
  process.stdout.write('web-ui-check: ok (' + (cases.length + bucketCases.length) + ' render cases + ' + checkCount + ' checks)\n');
  process.exit(0);
})();
