// Connection form, sessions, saved-connection list and schema loading.

// ── Connection ─────────────────────────────────────────

function normDbType(x) {
  const s = String((x && x.db_type) || 'oracle').toLowerCase();
  if (s === 'mysql' || s === 'mariadb') return 'mysql';
  if (s === 'postgres' || s === 'postgresql' || s === 'pg') return 'postgres';
  return 'oracle';
}

function dbTypeLabel(dbType) {
  if (dbType === 'mysql') return 'MySQL';
  if (dbType === 'postgres') return 'PG';
  return 'Oracle';
}

function defaultPortFor(dbType) {
  if (dbType === 'mysql') return 3306;
  if (dbType === 'postgres') return 5432;
  return 1521;
}

function targetOf(x) {
  const db_type = normDbType(x);
  const host = ((x && x.host) || '').trim();
  const port = Number(x && x.port) || defaultPortFor(db_type);
  const user = ((x && x.user) || '').trim();
  if (db_type === 'mysql' || db_type === 'postgres') {
    let database = ((x && (x.database || x.sid)) || '').trim();
    if (db_type === 'postgres' && !database) database = 'postgres';
    return { db_type, host, port, database, sid: '', user };
  }
  const sid = ((x && (x.sid || x.database)) || '').trim();
  return { db_type, host, port, sid, database: '', user };
}

function targetKey(x) {
  const t = targetOf(x);
  if (t.db_type === 'mysql' || t.db_type === 'postgres') {
    return `${t.db_type}|${t.host}|${t.port}|${t.database}|${t.user}`;
  }
  return `oracle|${t.host}|${t.port}|${t.sid.toUpperCase()}|${t.user.toUpperCase()}`;
}

function sameTarget(a, b) {
  if (!a || !b) return false;
  return targetKey(a) === targetKey(b);
}

function addrOf(x) {
  const t = targetOf(x);
  if (t.db_type === 'mysql' || t.db_type === 'postgres') {
    return `${t.user}@${t.host}:${t.port}${t.database ? '/' + t.database : ''}`;
  }
  return `${t.user}@${t.host}:${t.port}/${t.sid}`;
}

function setDbType(type, { preservePort = false, fromUser = false } = {}) {
  const nextType = normDbType({ db_type: type });
  const changed = nextType !== formDbType;
  formDbType = nextType;
  document.querySelectorAll('#db-switch button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.type === nextType);
  });
  $('db-field-label').textContent = nextType === 'oracle' ? 'SID' : '数据库';
  if (nextType === 'mysql') {
    $('sid').placeholder = '例如 mydb（可留空）';
  } else if (nextType === 'postgres') {
    $('sid').placeholder = '例如 postgres（默认 postgres）';
  } else {
    $('sid').placeholder = '例如 orcl';
  }
  if (!preservePort) {
    const curPort = $('port').value.trim();
    if (!curPort || curPort === '1521' || curPort === '3306' || curPort === '5432') {
      $('port').value = String(defaultPortFor(nextType));
    }
  }
  if (fromUser && changed) {
    // Switching DB type on a pre-filled saved connection: clear the old saved name so it won't collide.
    const curName = $('conn-name').value.trim();
    if (curName && historyCache.some(h => h.name === curName && normDbType(h) !== nextType)) {
      $('conn-name').value = '';
    }
  }
  if (nextType === 'mysql' && serverInfo && serverInfo.mysql_error) {
    connMsg('未安装 PyMySQL 驱动，请先运行：python -m pip install -r requirements.txt', 'error');
  } else if (nextType === 'postgres' && serverInfo && serverInfo.postgres_error) {
    connMsg('未安装 psycopg 驱动，请先运行：python -m pip install "psycopg[binary]"', 'error');
  }
  refreshPasswordHint();
}

function togglePassword() {
  const el = $('password');
  const show = el.type === 'password';
  el.type = show ? 'text' : 'password';
  $('btn-toggle-pwd').textContent = show ? '🙈' : '👁';
  el.focus();
}

function checkPwdWhitespace() {
  const v = $('password').value;
  $('pwd-warn').hidden = !(v && v !== v.trim());
}

function refreshPasswordHint() {
  const info = getConnInfo();
  const saved = historyCache.find(x => sameTarget(x, info));
  $('password').placeholder = saved && saved.has_password ? '已保存，留空即可' : '密码';
}

function tryParseJdbcUrl(raw) {
  const text = String(raw || '').trim();
  if (!/^jdbc:/i.test(text)) return false;

  // jdbc:mysql://host[:port][/database][?params]
  const my = text.match(/^jdbc:(?:mysql|mariadb):\/\/([^\/:?#]+)(?::(\d+))?(?:\/([^?#]*))?/i);
  if (my) {
    setDbType('mysql', { preservePort: true, fromUser: true });
    $('host').value = my[1].trim();
    $('port').value = my[2] || '3306';
    $('sid').value = my[3] ? decodeURIComponent(my[3].trim()) : '';
    const info = getConnInfo();
    const curName = $('conn-name').value.trim();
    if (curName && historyCache.some(h => h.name === curName && !sameTarget(h, info))) {
      $('conn-name').value = '';
    }
    refreshPasswordHint();
    toast('已自动解析 MySQL JDBC 连接信息');
    if (!$('user').value.trim()) $('user').focus();
    else if (!$('password').value) $('password').focus();
    return true;
  }

  // jdbc:postgresql://host[:port][/database][?params]
  const pg = text.match(/^jdbc:postgresql:\/\/([^\/:?#]+)(?::(\d+))?(?:\/([^?#]*))?/i);
  if (pg) {
    setDbType('postgres', { preservePort: true, fromUser: true });
    $('host').value = pg[1].trim();
    $('port').value = pg[2] || '5432';
    $('sid').value = pg[3] ? decodeURIComponent(pg[3].trim()) : 'postgres';
    const info = getConnInfo();
    const curName = $('conn-name').value.trim();
    if (curName && historyCache.some(h => h.name === curName && !sameTarget(h, info))) {
      $('conn-name').value = '';
    }
    refreshPasswordHint();
    toast('已自动解析 PostgreSQL JDBC 连接信息');
    if (!$('user').value.trim()) $('user').focus();
    else if (!$('password').value) $('password').focus();
    return true;
  }

  // jdbc:oracle:thin:@[//]host[:port][:sid|/service]
  const ora = text.match(/^jdbc:oracle:thin:@(?:\/\/)?([^\/:?#]+)(?::(\d+))?(?:[:\/]([^?#]*))?/i);
  if (ora) {
    setDbType('oracle', { preservePort: true, fromUser: true });
    $('host').value = ora[1].trim();
    $('port').value = ora[2] || '1521';
    $('sid').value = ora[3] ? ora[3].trim() : '';
    const info = getConnInfo();
    const curName = $('conn-name').value.trim();
    if (curName && historyCache.some(h => h.name === curName && !sameTarget(h, info))) {
      $('conn-name').value = '';
    }
    refreshPasswordHint();
    toast('已自动解析 Oracle JDBC 连接信息');
    if (!$('user').value.trim()) $('user').focus();
    else if (!$('password').value) $('password').focus();
    return true;
  }
  return false;
}

function getConnInfo() {
  const dbVal = $('sid').value.trim();
  const defPort = defaultPortFor(formDbType);
  return {
    db_type: formDbType,
    name: $('conn-name').value.trim(),
    host: $('host').value.trim(),
    port: parseInt($('port').value, 10) || defPort,
    sid: formDbType === 'oracle' ? dbVal : '',
    database: formDbType === 'oracle' ? '' : (dbVal || (formDbType === 'postgres' ? 'postgres' : '')),
    user: $('user').value.trim(),
    password: $('password').value,
    read_only: $('read-only').checked,
  };
}

function fillForm(h) {
  const t = targetOf(h || { db_type: formDbType });
  setDbType(t.db_type, { preservePort: true });
  $('conn-name').value = (h && h.name) || '';
  $('host').value = t.host;
  $('port').value = String(t.port);
  $('sid').value = t.db_type === 'oracle' ? t.sid : t.database;
  $('user').value = t.user;
  $('password').value = '';
  $('password').type = 'password';
  $('btn-toggle-pwd').textContent = '👁';
  $('read-only').checked = Boolean(h && h.read_only);
  checkPwdWhitespace();
  refreshPasswordHint();
}

function toggleForm(open) {
  const sec = $('conn-form-section');
  const willOpen = open === undefined ? sec.classList.contains('collapsed') : open;
  sec.classList.toggle('collapsed', !willOpen);
}

function newConnection() {
  fillForm({ db_type: formDbType, port: defaultPortFor(formDbType) });
  toggleForm(true);
  $('host').focus();
}

function connMsg(text, cls, raw) {
  const el = $('conn-msg');
  if (!text) { el.innerHTML = ''; return; }
  el.className = 'conn-msg ' + (cls || '');
  el.innerHTML = esc(text) + (raw && raw !== text ? `<div class="raw">${esc(raw)}</div>` : '');
}

function updateEditorDbCtx() {
  const box = $('editor-db-ctx');
  const dot = $('ctx-dot');
  const tag = $('ctx-db-tag');
  const ro = $('ctx-ro-badge');
  const sel = $('ctx-conn-select');
  if (!box || !sel) return;

  box.classList.toggle('connected', Boolean(session));
  box.classList.toggle('busy', Boolean(connecting));
  dot.className = 'status-dot' + (connecting ? ' busy' : (session ? ' on' : ''));
  if (session) {
    tag.textContent = dbTypeLabel(session.db_type);
    tag.className = 'db-tag ' + session.db_type;
    tag.hidden = false;
    ro.hidden = !session.read_only;
    box.title = `当前操作：${session.name}（${addrOf(session)}）${session.read_only ? ' [只读]' : ''}\n点击下拉快速切换数据库`;
  } else {
    tag.hidden = true;
    ro.hidden = true;
    box.title = '未连接数据库（点击下拉快速选择已保存的连接）';
  }

  let selectedVal = '';
  const opts = [];
  if (!session) {
    opts.push('<option value="">未连接 — 选择数据库…</option>');
  } else {
    const activeKey = targetKey(session);
    const hasSaved = historyCache.some(h => targetKey(h) === activeKey);
    if (hasSaved) {
      selectedVal = activeKey;
    } else {
      opts.push(`<option value="__cur__">${esc(session.name)}</option>`);
      selectedVal = '__cur__';
    }
  }
  const groups = { oracle: [], mysql: [], postgres: [] };
  historyCache.forEach((h) => {
    const dt = normDbType(h);
    const label = `${h.name}${h.read_only ? ' (只读)' : ''}`;
    (groups[dt] || groups.oracle).push(`<option value="${esc(targetKey(h))}">${esc(label)}</option>`);
  });
  const nonEmptyTypes = ['oracle', 'mysql', 'postgres'].filter(dt => groups[dt].length > 0);
  if (nonEmptyTypes.length > 1) {
    for (const dt of nonEmptyTypes) {
      const grpLabel = dt === 'mysql' ? 'MySQL' : (dt === 'postgres' ? 'PostgreSQL' : 'Oracle');
      opts.push(`<optgroup label="${grpLabel}">${groups[dt].join('')}</optgroup>`);
    }
  } else if (nonEmptyTypes.length === 1) {
    opts.push(...groups[nonEmptyTypes[0]]);
  }
  sel.innerHTML = opts.join('');
  sel.value = selectedVal;
  sel.disabled = connecting || (!session && !historyCache.length);
}

async function onEditorConnChange(val) {
  if (!val || val === '__cur__') return;
  const h = historyCache.find(x => targetKey(x) === val);
  if (!h) { updateEditorDbCtx(); return; }
  if (session && sameTarget(h, session)) return;
  fillForm(h);
  if (!h.has_password) {
    setSidebarTab('conn');
    toggleForm(true);
    connMsg('这条连接没有保存密码，请输入密码后回车', 'error');
    $('password').focus();
    updateEditorDbCtx();
    return;
  }
  await connectWith({ ...h, password: '' });
}

function setSession(s) {
  const prevSid = session && session.session_id;
  session = s && s.session_id ? { ...s, db_type: normDbType(s) } : null;
  const nextSid = session && session.session_id;
  const dot = $('status-dot');
  const tag = $('status-db-tag');
  if (session) {
    dot.className = 'status-dot on';
    tag.textContent = dbTypeLabel(session.db_type);
    tag.className = 'db-tag ' + session.db_type;
    tag.hidden = false;
    $('status-ro-badge').hidden = !session.read_only;
    $('status-text').textContent = session.name;
    $('status-addr').textContent = addrOf(session);
    $('btn-disconnect').hidden = false;
    document.title = `${session.name} · DB Tool`;
    lsSet(LS.lastConn, JSON.stringify({ name: session.name, ...targetOf(session) }));
  } else {
    dot.className = 'status-dot';
    tag.hidden = true;
    $('status-ro-badge').hidden = true;
    $('status-text').textContent = '未连接';
    $('status-addr').textContent = '';
    $('btn-disconnect').hidden = true;
    document.title = 'DB Tool · Oracle / MySQL / PostgreSQL';
    schema = null;
  }
  if (prevSid !== nextSid) {
    const cachedSchema = session ? (schemaCache[targetKey(session)] || null) : null;
    schema = cachedSchema;
    schemaLoading = false;
    tableDetailCache = {};
    objectSourceCache = {};
    selectedTableName = '';
    selectedObjectKey = '';
    currentTableDetail = null;
    currentObjectSource = null;
    structSubTab = 'columns';
    sourceSubTab = 'spec';
    $('tab-struct').hidden = true;
    if (cachedSchema) {
      const cnt = (cachedSchema.tables || []).length + (cachedSchema.routines || []).length;
      $('schema-count').textContent = String(cnt);
      $('schema-count').hidden = false;
    } else {
      $('schema-count').hidden = true;
    }
    setBottomTab('result');
    if (!session) setSidebarTab('conn');
    renderTableList();
    syncEditorHighlight();
  }
  renderHistory(historyCache);
  updateEditorDbCtx();
}

/** Connection to restore: the last one used in this browser, else the most recently used one. */
function lastConnTarget() {
  const raw = lsGet(LS.lastConn);
  if (raw === null) return historyCache[0] || null;
  try {
    const last = JSON.parse(raw);
    return last && !last.none ? last : null;   // {none:true} = user disconnected on purpose
  } catch (_) {
    return null;
  }
}

function validateConnInfo(info) {
  const t = targetOf(info);
  if (t.db_type === 'oracle') {
    if (!t.host || !t.sid || !t.user) return '请填写主机、SID 和用户名';
  } else {
    if (!t.host || !t.user) return '请填写主机和用户名';
  }
  return '';
}

async function testConnection() {
  const info = getConnInfo();
  const err = validateConnInfo(info);
  if (err) {
    connMsg(err, 'error');
    return;
  }
  $('btn-test').disabled = true;
  connMsg('正在测试连接…');
  try {
    await api('/api/test-connection', { method: 'POST', body: info });
    connMsg('✓ 测试通过，可以连接', 'success');
  } catch (e) {
    connMsg('✗ ' + e.message, 'error', e.data && e.data.raw);
  }
  $('btn-test').disabled = false;
}

/** Connect; an empty password means "use the one saved for this target" (checked server-side). */
async function connectWith(info, { auto = false } = {}) {
  if (connecting) return false;
  const err = validateConnInfo(info);
  if (err) {
    toggleForm(true);
    connMsg(err, 'error');
    return false;
  }
  connecting = true;
  $('btn-connect').disabled = true;
  $('status-dot').className = 'status-dot busy';
  updateEditorDbCtx();
  const label = info.name || addrOf(info);
  connMsg(auto ? `正在恢复上次的连接：${label}…` : `正在连接 ${label}…`);
  renderHistory(historyCache, info);
  try {
    const data = await api('/api/connect', { method: 'POST', body: info });
    setSession(data);
    connMsg(auto ? `✓ 已自动连接上次的「${data.name}」` : `✓ 已连接「${data.name}」`, 'success');
    loadHistory();
    loadSchema();
    editor.focus();
    return true;
  } catch (e) {
    // A failed connect leaves the server's previous session as it was: show that one.
    let st = null;
    try { st = await api('/api/status'); } catch (_) { /* offline banner is shown */ }
    setSession(st && st.connected ? st : null);
    if (e.code === 'password_required') {
      toggleForm(true);
      $('password').focus();
    }
    connMsg((auto ? '自动连接上次的连接失败：' : '✗ ') + e.message, 'error', e.data && e.data.raw);
    return false;
  } finally {
    connecting = false;
    $('btn-connect').disabled = false;
    renderHistory(historyCache);
    updateEditorDbCtx();
  }
}

function doConnect() {
  return connectWith(getConnInfo());
}

async function doDisconnect() {
  try { await api('/api/disconnect', { method: 'POST' }); } catch (_) { /* already gone */ }
  schemaCache = {};
  lsSet(LS.lastConn, JSON.stringify({ none: true }));   // explicit disconnect: don't auto-reconnect
  setSession(null);
  connMsg('已断开');
}

/** Session lost (server restarted, etc.): reconnect to the last connection if its password is saved. */
async function ensureSession() {
  if (session) return true;
  const last = lastConnTarget();
  const entry = last && historyCache.find(h => sameTarget(h, last));
  if (!entry || !entry.has_password) return false;
  fillForm(entry);
  return connectWith({ ...entry, password: '' }, { auto: true });
}

function indexSchema(data) {
  const tablesByUpper = {};
  for (const t of (data && data.tables) || []) {
    tablesByUpper[t.name.toUpperCase()] = t;
  }
  const colsUpper = {};
  const colMapUpper = {};
  const colToTables = {};
  for (const [t, cols] of Object.entries((data && data.columns) || {})) {
    const tu = t.toUpperCase();
    colsUpper[tu] = cols;
    const cmap = {};
    for (const c of cols) {
      const cu = c.toUpperCase();
      cmap[cu] = c;
      if (!colToTables[cu]) colToTables[cu] = [];
      colToTables[cu].push(t);
    }
    colMapUpper[tu] = cmap;
  }
  const commentsUpper = {};
  for (const [t, map] of Object.entries((data && data.comments) || {})) {
    const upperMap = {};
    for (const [c, cmt] of Object.entries(map || {})) {
      upperMap[c.toUpperCase()] = cmt;
    }
    commentsUpper[t.toUpperCase()] = upperMap;
  }
  const colTypesUpper = {};
  for (const [t, map] of Object.entries((data && data.col_types) || {})) {
    const upperMap = {};
    for (const [c, tp] of Object.entries(map || {})) {
      upperMap[c.toUpperCase()] = tp;
    }
    colTypesUpper[t.toUpperCase()] = upperMap;
  }
  const colKeysUpper = {};
  for (const [t, map] of Object.entries((data && data.col_keys) || {})) {
    const upperMap = {};
    for (const [c, k] of Object.entries(map || {})) {
      upperMap[c.toUpperCase()] = k;
    }
    colKeysUpper[t.toUpperCase()] = upperMap;
  }
  return {
    ...data,
    _tablesByUpper: tablesByUpper,
    _colsUpper: colsUpper,
    _colMapUpper: colMapUpper,
    _colToTables: colToTables,
    _commentsUpper: commentsUpper,
    _colTypesUpper: colTypesUpper,
    _colKeysUpper: colKeysUpper,
  };
}

async function loadSchema({ force = false } = {}) {
  if (!session) return;
  const sid = session.session_id;
  const tKey = targetKey(session);
  if (!force && schemaCache[tKey]) {
    schema = schemaCache[tKey];
    const cnt = (schema.tables || []).length + (schema.routines || []).length;
    $('schema-count').textContent = String(cnt);
    $('schema-count').hidden = false;
    schemaLoading = false;
    renderTableList();
    syncEditorHighlight();
    return;
  }
  if (force) delete schemaCache[tKey];
  schemaLoading = true;
  renderTableList();
  try {
    const qs = 'session_id=' + encodeURIComponent(sid) + (force ? '&refresh=1' : '');
    const data = await api('/api/schema?' + qs);
    if (session && session.session_id === sid) {
      schema = indexSchema(data);
      schemaCache[tKey] = schema;
      const cnt = (schema.tables || []).length + (schema.routines || []).length;
      $('schema-count').textContent = String(cnt);
      $('schema-count').hidden = false;
    }
  } catch (_) {
    if (session && session.session_id === sid) schema = null;
  } finally {
    if (session && session.session_id === sid) {
      schemaLoading = false;
      renderTableList();
      syncEditorHighlight();
    }
  }
}

async function refreshSchema() {
  if (!session) { toast('请先连接数据库'); return; }
  tableDetailCache = {};
  objectSourceCache = {};
  await loadSchema({ force: true });
  toast('对象列表已刷新');
}

async function loadHistory() {
  try {
    historyCache = await api('/api/connection-history');
  } catch (_) {
    historyCache = [];
  }
  renderHistory(historyCache);
  updateEditorDbCtx();
}

function renderHistory(history, pending) {
  const sec = $('history-section');
  if (!history.length) {
    sec.innerHTML = '<div class="history-hint">还没有保存的连接。在下方填写连接信息，连接成功后会自动保存。</div>';
    return;
  }
  sec.innerHTML = history.map((h, i) => {
    const dbType = normDbType(h);
    const active = session && sameTarget(h, session);
    const isPending = pending && sameTarget(h, pending);
    return `<div class="history-item${active ? ' active' : ''}${isPending ? ' pending' : ''}" data-idx="${i}" title="点击连接 ${esc(addrOf(h))}">
      <div class="info">
        <span class="name"><span class="db-tag ${dbType}">${dbTypeLabel(dbType)}</span><span class="name-text">${esc(h.name)}</span>${active ? '<span class="badge current">当前</span>' : ''}${h.read_only ? '<span class="badge ro">只读</span>' : ''}${h.has_password ? '' : '<span class="badge nopwd">未存密码</span>'}</span>
        <span class="addr">${esc(addrOf(h))}</span>
      </div>
      <span class="ops">
        <span class="op" data-edit="${i}" title="编辑（填到下方表单，不连接）">✎</span>
        <span class="op del" data-del="${i}" title="删除">×</span>
      </span>
    </div>`;
  }).join('');
}

$('history-section').addEventListener('click', async (e) => {
  const del = e.target.closest('[data-del]');
  if (del) {
    e.stopPropagation();
    const index = parseInt(del.dataset.del, 10);
    const h = historyCache[index];
    if (!h || !confirm(`删除保存的连接「${h.name}」？\n（${addrOf(h)}，保存的密码也会一起删除）`)) return;
    try {
      await api(`/api/connection-history/${index}?name=${encodeURIComponent(h.name)}`, { method: 'DELETE' });
      toast(`已删除「${h.name}」`);
    } catch (err) {
      connMsg('✗ ' + err.message, 'error');
    }
    loadHistory();
    return;
  }
  const edit = e.target.closest('[data-edit]');
  if (edit) {
    e.stopPropagation();
    const h = historyCache[parseInt(edit.dataset.edit, 10)];
    if (!h) return;
    fillForm(h);
    toggleForm(true);
    connMsg(`正在编辑「${h.name}」：改完后点「连接」会覆盖保存`);
    $('password').focus();
    return;
  }
  const item = e.target.closest('.history-item');
  if (!item) return;
  const h = historyCache[parseInt(item.dataset.idx, 10)];
  if (!h) return;
  fillForm(h);
  if (!h.has_password) {
    toggleForm(true);
    connMsg('这条连接没有保存密码，请输入密码后回车', 'error');
    $('password').focus();
    return;
  }
  await connectWith({ ...h, password: '' });
});

['conn-name', 'host', 'port', 'sid', 'user', 'password'].forEach(id => {
  $(id).addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); doConnect(); }
  });
});

$('host').addEventListener('input', () => {
  if (!tryParseJdbcUrl($('host').value)) refreshPasswordHint();
});
$('password').addEventListener('input', checkPwdWhitespace);
['port', 'sid', 'user'].forEach(id => {
  $(id).addEventListener('input', refreshPasswordHint);
});
