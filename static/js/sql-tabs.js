// Multi-tab SQL editor state and local execution history.

// ── Multi-Tab SQL Editor & Execution History ───────────

function makeSqlTab(title, sql = '', connTarget = undefined) {
  return {
    id: 't_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
    title,
    sql,
    cursorStart: sql.length,
    cursorEnd: sql.length,
    scrollTop: 0,
    connTarget,
  };
}

function nextSqlTabTitle() {
  const used = new Set(sqlTabs.map(t => t.title));
  let n = sqlTabs.length + 1;
  while (used.has(`查询 ${n}`)) n++;
  return `查询 ${n}`;
}

function saveSqlTabs() {
  const cur = sqlTabs.find(t => t.id === activeSqlTabId);
  if (cur) {
    cur.sql = editor.value;
    cur.cursorStart = editor.selectionStart;
    cur.cursorEnd = editor.selectionEnd;
    cur.scrollTop = editor.scrollTop;
  }
  lsSet(LS.tabs, JSON.stringify(sqlTabs));
  lsSet(LS.activeTabId, activeSqlTabId);
  if (cur) lsSet(LS.sql, cur.sql);
}

function loadSqlTabs() {
  let loaded = null;
  try {
    const raw = lsGet(LS.tabs);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length) {
        loaded = parsed.map((t, i) => ({
          id: String(t.id || ('t_' + i)),
          title: String(t.title || `查询 ${i + 1}`),
          sql: String(t.sql || ''),
          cursorStart: Number(t.cursorStart) || 0,
          cursorEnd: Number(t.cursorEnd) || 0,
          scrollTop: Number(t.scrollTop) || 0,
          connTarget: t.connTarget === null
            ? null
            : (t.connTarget && t.connTarget.host ? connSnapshot(t.connTarget) : undefined),
        }));
      }
    }
  } catch (_) { /* fallback below */ }

  if (!loaded) {
    const legacySql = lsGet(LS.sql) || '';
    loaded = [makeSqlTab('查询 1', legacySql)];
  }
  sqlTabs = loaded;
  const savedActive = lsGet(LS.activeTabId);
  const hit = sqlTabs.find(t => t.id === savedActive) || sqlTabs[0];
  activeSqlTabId = hit.id;
  editor.value = hit.sql;
  renderSqlTabs();
}

function renderSqlTabs() {
  const bar = $('sql-tabs-bar');
  const canClose = sqlTabs.length > 1;
  bar.innerHTML = sqlTabs.map(t => {
    const active = t.id === activeSqlTabId;
    const ct = t.connTarget;
    const dt = ct ? normDbType(ct) : '';
    const connBadge = ct
      ? `<span class="sql-tab-dot ${dt}" title="${esc(dbTypeLabel(dt))}"></span>`
      : '';
    const connLabel = ct && ct.name
      ? `<span class="sql-tab-conn">${esc(ct.name)}</span>`
      : '';
    const tip = ct
      ? `${t.title} · ${ct.name || addrOf(ct)}（${addrOf(ct)}）\n双击重命名，右键批量操作`
      : `${t.title}（双击重命名，右键批量操作）`;
    return `<div class="sql-tab${active ? ' active' : ''}" data-tab-id="${esc(t.id)}" title="${esc(tip)}">
      ${connBadge}
      <span class="sql-tab-title">${esc(t.title)}</span>
      ${connLabel}
      ${canClose ? `<span class="sql-tab-close" data-close-tab="${esc(t.id)}" title="关闭标签页">×</span>` : ''}
    </div>`;
  }).join('');
}

function getTabSql(tab) {
  if (!tab) return '';
  return tab.id === activeSqlTabId ? editor.value : (tab.sql || '');
}

function applyActiveTabToEditor(tab, { syncConn = true } = {}) {
  activeSqlTabId = tab.id;
  editor.value = tab.sql;
  renderSqlTabs();
  syncEditorHighlight();
  const pos = Math.min(tab.cursorStart || 0, editor.value.length);
  const end = Math.min(tab.cursorEnd || pos, editor.value.length);
  editor.focus();
  editor.setSelectionRange(pos, end);
  editor.scrollTop = tab.scrollTop || 0;
  syncEditorScroll();
  syncEditorCaret();
  if (typeof restoreTabResult === 'function') restoreTabResult(tab.id);
  if (syncConn && typeof activateTabConnection === 'function') activateTabConnection(tab);
}

function switchSqlTab(id) {
  if (id === activeSqlTabId) return;
  saveSqlTabs();
  const target = sqlTabs.find(t => t.id === id);
  if (!target) return;
  applyActiveTabToEditor(target);
  saveSqlTabs();
}

function addSqlTab(initialSql = '', customTitle = '', connTarget = undefined) {
  saveSqlTabs();
  const cur = getActiveSqlTab();
  const inherited = connTarget !== undefined
    ? connTarget
    : (cur && cur.connTarget ? connSnapshot(cur.connTarget) : (session ? connSnapshot(session) : undefined));
  const tab = makeSqlTab(customTitle || nextSqlTabTitle(), initialSql, inherited);
  sqlTabs.push(tab);
  applyActiveTabToEditor(tab);
  saveSqlTabs();
  const bar = $('sql-tabs-bar');
  bar.scrollLeft = bar.scrollWidth;
}

function duplicateSqlTab(id) {
  saveSqlTabs();
  const tab = sqlTabs.find(t => t.id === id);
  if (!tab) return;
  const copyConn = tab.connTarget ? connSnapshot(tab.connTarget) : tab.connTarget;
  const copy = makeSqlTab(nextSqlTabTitle(), tab.sql || '', copyConn);
  const idx = sqlTabs.findIndex(t => t.id === id);
  sqlTabs.splice(idx + 1, 0, copy);
  applyActiveTabToEditor(copy);
  saveSqlTabs();
}

function closeSqlTab(id) {
  if (sqlTabs.length <= 1) return;
  const idx = sqlTabs.findIndex(t => t.id === id);
  if (idx < 0) return;
  const tab = sqlTabs[idx];
  const curSql = getTabSql(tab);
  if (curSql.trim() && !confirm(`关闭标签页「${tab.title}」？其中的 SQL 将不再保留。`)) return;
  sqlTabs.splice(idx, 1);
  delete tabResults[id];
  if (activeSqlTabId === id) {
    const next = sqlTabs[Math.max(0, idx - 1)] || sqlTabs[0];
    applyActiveTabToEditor(next);
  } else {
    renderSqlTabs();
  }
  saveSqlTabs();
}

function closeSqlTabsBatch(idsToClose, preferredActiveId = '') {
  saveSqlTabs();
  const closeSet = new Set(idsToClose);
  const victims = sqlTabs.filter(t => closeSet.has(t.id));
  if (!victims.length) return;
  if (victims.length >= sqlTabs.length) {
    closeAllSqlTabs();
    return;
  }
  const nonEmpty = victims.filter(t => (t.sql || '').trim()).length;
  if (nonEmpty > 0) {
    const detail = nonEmpty === victims.length
      ? `均包含 SQL 内容`
      : `其中 ${nonEmpty} 个包含 SQL 内容`;
    if (!confirm(`即将关闭 ${victims.length} 个标签页（${detail}），关闭后不再保留。确定继续吗？`)) return;
  }
  const oldActiveIdx = sqlTabs.findIndex(t => t.id === activeSqlTabId);
  sqlTabs = sqlTabs.filter(t => !closeSet.has(t.id));
  for (const id of closeSet) delete tabResults[id];
  if (closeSet.has(activeSqlTabId)) {
    const next = sqlTabs.find(t => t.id === preferredActiveId)
      || sqlTabs[Math.min(oldActiveIdx, sqlTabs.length - 1)]
      || sqlTabs[0];
    applyActiveTabToEditor(next);
  } else {
    renderSqlTabs();
  }
  saveSqlTabs();
  toast(`已关闭 ${victims.length} 个标签页`);
}

function closeOtherSqlTabs(id) {
  const ids = sqlTabs.filter(t => t.id !== id).map(t => t.id);
  closeSqlTabsBatch(ids, id);
}

function closeLeftSqlTabs(id) {
  const idx = sqlTabs.findIndex(t => t.id === id);
  if (idx <= 0) return;
  closeSqlTabsBatch(sqlTabs.slice(0, idx).map(t => t.id), id);
}

function closeRightSqlTabs(id) {
  const idx = sqlTabs.findIndex(t => t.id === id);
  if (idx < 0 || idx >= sqlTabs.length - 1) return;
  closeSqlTabsBatch(sqlTabs.slice(idx + 1).map(t => t.id), id);
}

function closeEmptySqlTabs() {
  saveSqlTabs();
  const emptyTabs = sqlTabs.filter(t => !(t.sql || '').trim());
  if (!emptyTabs.length) {
    toast('没有空白标签页');
    return;
  }
  // Keep at least one tab (prefer active tab if all tabs are empty).
  let victims = emptyTabs;
  if (emptyTabs.length === sqlTabs.length) {
    victims = emptyTabs.filter(t => t.id !== activeSqlTabId);
    if (!victims.length) {
      toast('仅剩 1 个空白标签页');
      return;
    }
  }
  closeSqlTabsBatch(victims.map(t => t.id), activeSqlTabId);
}

function closeAllSqlTabs() {
  saveSqlTabs();
  const nonEmpty = sqlTabs.filter(t => (t.sql || '').trim()).length;
  if (sqlTabs.length === 1 && nonEmpty === 0) {
    toast('已是单个空白标签页');
    return;
  }
  if (nonEmpty > 0) {
    if (!confirm(`即将关闭全部 ${sqlTabs.length} 个标签页（其中 ${nonEmpty} 个包含 SQL 内容），并新建空白标签页。确定继续吗？`)) return;
  }
  const cur = getActiveSqlTab();
  const keepConn = cur && cur.connTarget !== undefined ? cur.connTarget : (session ? connSnapshot(session) : undefined);
  const fresh = makeSqlTab('查询 1', '', keepConn);
  sqlTabs = [fresh];
  tabResults = {};
  applyActiveTabToEditor(fresh, { syncConn: false });
  saveSqlTabs();
  toast('已关闭全部标签页');
}

function renameSqlTab(id) {
  const tab = sqlTabs.find(t => t.id === id);
  if (!tab) return;
  const next = prompt('重命名查询标签页：', tab.title);
  if (next === null) return;
  const trimmed = next.trim();
  if (!trimmed) return;
  tab.title = trimmed.slice(0, 32);
  renderSqlTabs();
  saveSqlTabs();
}

let sqlTabMenuTargetId = '';
let sqlTabMenuOpenFromBtn = false;

function closeSqlTabMenu() {
  const menu = $('sql-tab-menu');
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  sqlTabMenuTargetId = '';
  sqlTabMenuOpenFromBtn = false;
  const btn = $('btn-sql-tabs-menu');
  if (btn) {
    btn.classList.remove('open');
    btn.setAttribute('aria-expanded', 'false');
  }
}

function openSqlTabMenu(targetTabId, x, y, { fromButton = false } = {}) {
  saveSqlTabs();
  const idx = sqlTabs.findIndex(t => t.id === targetTabId);
  if (idx < 0) return;
  const total = sqlTabs.length;
  const leftCount = idx;
  const rightCount = total - 1 - idx;
  const otherCount = total - 1;
  const emptyTabs = sqlTabs.filter(t => !(t.sql || '').trim());
  const closableEmpty = emptyTabs.length === total ? Math.max(0, total - 1) : emptyTabs.length;
  const canCloseAll = total > 1 || Boolean((sqlTabs[0].sql || '').trim());

  sqlTabMenuTargetId = targetTabId;
  sqlTabMenuOpenFromBtn = fromButton;

  const menu = $('sql-tab-menu');
  const item = (action, label, { count = null, disabled = false, danger = false } = {}) =>
    `<button type="button" class="tab-ctx-item${danger ? ' danger' : ''}" role="menuitem" data-tab-action="${action}"${disabled ? ' disabled' : ''}><span>${label}</span>${count !== null ? `<span class="tab-ctx-count">${count}</span>` : ''}</button>`;

  menu.innerHTML = [
    item('rename', '重命名标签页'),
    item('duplicate', '复制标签页'),
    '<div class="tab-ctx-sep"></div>',
    item('close', fromButton ? '关闭当前标签' : '关闭此标签', { disabled: total <= 1 }),
    item('close-others', '关闭其他标签', { count: otherCount, disabled: otherCount === 0 }),
    item('close-left', '关闭左侧标签', { count: leftCount, disabled: leftCount === 0 }),
    item('close-right', '关闭右侧标签', { count: rightCount, disabled: rightCount === 0 }),
    item('close-empty', '关闭空白标签', { count: closableEmpty, disabled: closableEmpty === 0 }),
    '<div class="tab-ctx-sep"></div>',
    item('close-all', '关闭全部标签', { count: total, disabled: !canCloseAll, danger: true }),
  ].join('');

  menu.hidden = false;
  const pad = 8;
  const mw = menu.offsetWidth || 190;
  const mh = menu.offsetHeight || 260;
  const left = Math.max(pad, Math.min(x, window.innerWidth - mw - pad));
  const top = Math.max(pad, Math.min(y, window.innerHeight - mh - pad));
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';

  const btn = $('btn-sql-tabs-menu');
  if (btn) {
    btn.classList.toggle('open', fromButton);
    btn.setAttribute('aria-expanded', fromButton ? 'true' : 'false');
  }
}

function toggleSqlTabMenuFromButton(e) {
  e.stopPropagation();
  const menu = $('sql-tab-menu');
  if (!menu.hidden && sqlTabMenuOpenFromBtn) {
    closeSqlTabMenu();
    return;
  }
  const rect = e.currentTarget.getBoundingClientRect();
  openSqlTabMenu(activeSqlTabId, rect.left, rect.bottom + 4, { fromButton: true });
}

$('sql-tabs-bar').addEventListener('click', (e) => {
  const closeBtn = e.target.closest('[data-close-tab]');
  if (closeBtn) {
    e.stopPropagation();
    closeSqlTab(closeBtn.dataset.closeTab);
    return;
  }
  const tabEl = e.target.closest('.sql-tab');
  if (tabEl) switchSqlTab(tabEl.dataset.tabId);
});

$('sql-tabs-bar').addEventListener('dblclick', (e) => {
  const tabEl = e.target.closest('.sql-tab');
  if (tabEl) renameSqlTab(tabEl.dataset.tabId);
});

$('sql-tabs-bar').addEventListener('contextmenu', (e) => {
  const tabEl = e.target.closest('.sql-tab');
  if (!tabEl) return;
  e.preventDefault();
  openSqlTabMenu(tabEl.dataset.tabId, e.clientX, e.clientY);
});

$('sql-tab-menu').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-tab-action]');
  if (!btn || btn.disabled) return;
  const action = btn.dataset.tabAction;
  const targetId = sqlTabMenuTargetId;
  closeSqlTabMenu();
  if (action === 'rename') renameSqlTab(targetId);
  else if (action === 'duplicate') duplicateSqlTab(targetId);
  else if (action === 'close') closeSqlTab(targetId);
  else if (action === 'close-others') closeOtherSqlTabs(targetId);
  else if (action === 'close-left') closeLeftSqlTabs(targetId);
  else if (action === 'close-right') closeRightSqlTabs(targetId);
  else if (action === 'close-empty') closeEmptySqlTabs();
  else if (action === 'close-all') closeAllSqlTabs();
});

document.addEventListener('click', (e) => {
  const menu = $('sql-tab-menu');
  if (menu.hidden) return;
  if (!menu.contains(e.target) && !e.target.closest('#btn-sql-tabs-menu')) {
    closeSqlTabMenu();
  }
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeSqlTabMenu();
});
$('sql-tabs-bar').addEventListener('scroll', closeSqlTabMenu);
window.addEventListener('resize', closeSqlTabMenu);

function loadExecHistory() {
  try {
    const raw = lsGet(LS.execHistory);
    const parsed = raw ? JSON.parse(raw) : [];
    execHistory = Array.isArray(parsed) ? parsed.slice(0, EXEC_HISTORY_LIMIT) : [];
  } catch (_) {
    execHistory = [];
  }
  updateExecHistoryBadge();
}

function saveExecHistory() {
  lsSet(LS.execHistory, JSON.stringify(execHistory.slice(0, EXEC_HISTORY_LIMIT)));
  updateExecHistoryBadge();
}

function updateExecHistoryBadge() {
  const el = $('exec-hist-count');
  el.textContent = String(execHistory.length);
  el.hidden = execHistory.length === 0;
}

function recordExecHistory({ sql, status, summary, elapsed_ms, sess = null }) {
  if (!sql || !sql.trim()) return;
  const s = sess || session;
  const dbType = s ? normDbType(s) : 'oracle';
  const connName = s ? s.name : '';
  const entry = {
    id: 'h_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
    ts: Date.now(),
    db_type: dbType,
    connName,
    sql: sql.trim(),
    status,
    summary: summary || '',
    elapsed_ms: elapsed_ms || 0,
  };
  // Merge if identical to most recent entry on same connection
  if (execHistory.length && execHistory[0].sql === entry.sql && execHistory[0].connName === entry.connName) {
    execHistory[0] = entry;
  } else {
    execHistory.unshift(entry);
    if (execHistory.length > EXEC_HISTORY_LIMIT) execHistory.length = EXEC_HISTORY_LIMIT;
  }
  saveExecHistory();
  if (sidebarTab === 'history') renderExecHistory();
}

function fmtHistTime(ts) {
  const d = new Date(ts);
  const now = new Date();
  const pad = n => String(n).padStart(2, '0');
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  if (d.toDateString() === now.toDateString()) return hm;
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function renderExecHistory() {
  const list = $('exec-hist-list');
  const meta = $('exec-hist-meta');
  const q = ($('exec-hist-search').value || '').trim().toLowerCase();
  const filtered = execHistory.filter(h =>
    !q || h.sql.toLowerCase().includes(q) || (h.connName || '').toLowerCase().includes(q) || (h.summary || '').toLowerCase().includes(q)
  );
  meta.textContent = execHistory.length
    ? (q ? `${filtered.length}/${execHistory.length} 条` : `共 ${execHistory.length} 条（本地保存）`)
    : '仅保存在本机浏览器';

  if (!filtered.length) {
    list.innerHTML = `<div class="history-hint" style="padding:12px 6px">${execHistory.length ? '没有匹配的执行记录。' : '还没有 SQL 执行记录，执行查询后会自动记录在这里。'}</div>`;
    return;
  }

  list.innerHTML = filtered.map(h => {
    const dbType = normDbType(h);
    const metaText = [h.summary, h.elapsed_ms ? fmtElapsed(h.elapsed_ms) : ''].filter(Boolean).join(' · ');
    return `<div class="exec-hist-item" data-hid="${esc(h.id)}" title="点击载入到编辑器">
      <div class="exec-hist-top">
        <span class="exec-hist-left">
          <span class="exec-hist-dot ${esc(h.status || 'ok')}"></span>
          <span class="db-tag ${dbType}">${dbTypeLabel(dbType)}</span>
          <span class="exec-hist-conn">${esc(h.connName || '未命名')}</span>
        </span>
        <span class="exec-hist-time">${esc(fmtHistTime(h.ts))}</span>
      </div>
      <div class="exec-hist-sql">${esc(h.sql)}</div>
      <div class="exec-hist-foot">
        <span>${esc(metaText)}</span>
        <span class="exec-hist-ops">
          <span class="op" data-h-tab="${esc(h.id)}" title="在新标签页打开">新页</span>
          <span class="op" data-h-insert="${esc(h.id)}" title="追加到当前编辑器">插入</span>
          <span class="op" data-h-copy="${esc(h.id)}" title="复制 SQL">复制</span>
          <span class="op del" data-h-del="${esc(h.id)}" title="删除">×</span>
        </span>
      </div>
    </div>`;
  }).join('');
}

function clearExecHistory() {
  if (!execHistory.length) return;
  if (!confirm(`确定清空全部 ${execHistory.length} 条本地 SQL 执行历史吗？`)) return;
  execHistory = [];
  saveExecHistory();
  renderExecHistory();
  toast('已清空执行历史');
}

$('exec-hist-search').addEventListener('input', renderExecHistory);

$('exec-hist-list').addEventListener('click', async (e) => {
  const findItem = id => execHistory.find(h => h.id === id);
  const del = e.target.closest('[data-h-del]');
  if (del) {
    e.stopPropagation();
    execHistory = execHistory.filter(h => h.id !== del.dataset.hDel);
    saveExecHistory();
    renderExecHistory();
    return;
  }
  const cp = e.target.closest('[data-h-copy]');
  if (cp) {
    e.stopPropagation();
    const h = findItem(cp.dataset.hCopy);
    if (h && await copyText(h.sql)) toast('已复制历史 SQL');
    return;
  }
  const ins = e.target.closest('[data-h-insert]');
  if (ins) {
    e.stopPropagation();
    const h = findItem(ins.dataset.hInsert);
    if (!h) return;
    const prefix = editor.value.trim() ? '\n\n' : '';
    const pos = editor.value.length;
    replaceEditorRange(pos, pos, prefix + h.sql + ';');
    toast('已追加到当前编辑器');
    return;
  }
  const histConnFor = (h) => {
    if (!h || !h.connName) return undefined;
    const hit = historyCache.find(x => x.name === h.connName && normDbType(x) === normDbType(h));
    return hit ? connSnapshot(hit) : undefined;
  };
  const newTab = e.target.closest('[data-h-tab]');
  if (newTab) {
    e.stopPropagation();
    const h = findItem(newTab.dataset.hTab);
    if (h) addSqlTab(h.sql, '', histConnFor(h));
    return;
  }
  const item = e.target.closest('.exec-hist-item');
  if (!item) return;
  const h = findItem(item.dataset.hid);
  if (!h) return;
  if (!editor.value.trim()) {
    replaceEditorRange(0, editor.value.length, h.sql);
  } else {
    addSqlTab(h.sql, '', histConnFor(h));
    toast('已在新查询标签页中打开');
  }
});
