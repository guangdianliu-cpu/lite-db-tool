// Multi-tab SQL editor state and local execution history.

// ── Multi-Tab SQL Editor & Execution History ───────────

function makeSqlTab(title, sql = '') {
  return {
    id: 't_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
    title,
    sql,
    cursorStart: sql.length,
    cursorEnd: sql.length,
    scrollTop: 0,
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
    return `<div class="sql-tab${active ? ' active' : ''}" data-tab-id="${esc(t.id)}" title="${esc(t.title)}（双击重命名）">
      <span class="sql-tab-title">${esc(t.title)}</span>
      ${canClose ? `<span class="sql-tab-close" data-close-tab="${esc(t.id)}" title="关闭标签页">×</span>` : ''}
    </div>`;
  }).join('') + `<button type="button" class="sql-tab-add" onclick="addSqlTab()" title="新建查询标签页（Ctrl+Alt+T）">＋</button>`;
}

function switchSqlTab(id) {
  if (id === activeSqlTabId) return;
  saveSqlTabs();
  const target = sqlTabs.find(t => t.id === id);
  if (!target) return;
  activeSqlTabId = target.id;
  editor.value = target.sql;
  renderSqlTabs();
  syncEditorHighlight();
  const pos = Math.min(target.cursorStart || 0, editor.value.length);
  const end = Math.min(target.cursorEnd || pos, editor.value.length);
  editor.focus();
  editor.setSelectionRange(pos, end);
  editor.scrollTop = target.scrollTop || 0;
  syncEditorScroll();
  syncEditorCaret();
  saveSqlTabs();
}

function addSqlTab(initialSql = '', customTitle = '') {
  saveSqlTabs();
  const tab = makeSqlTab(customTitle || nextSqlTabTitle(), initialSql);
  sqlTabs.push(tab);
  activeSqlTabId = tab.id;
  editor.value = tab.sql;
  renderSqlTabs();
  syncEditorHighlight();
  editor.focus();
  editor.setSelectionRange(tab.sql.length, tab.sql.length);
  editor.scrollTop = 0;
  syncEditorScroll();
  syncEditorCaret();
  saveSqlTabs();
  const bar = $('sql-tabs-bar');
  bar.scrollLeft = bar.scrollWidth;
}

function closeSqlTab(id) {
  if (sqlTabs.length <= 1) return;
  const idx = sqlTabs.findIndex(t => t.id === id);
  if (idx < 0) return;
  const tab = sqlTabs[idx];
  const curSql = tab.id === activeSqlTabId ? editor.value : tab.sql;
  if (curSql.trim() && !confirm(`关闭标签页「${tab.title}」？其中的 SQL 将不再保留。`)) return;
  sqlTabs.splice(idx, 1);
  if (activeSqlTabId === id) {
    const next = sqlTabs[Math.max(0, idx - 1)] || sqlTabs[0];
    activeSqlTabId = next.id;
    editor.value = next.sql;
    syncEditorHighlight();
    editor.focus();
    editor.setSelectionRange(Math.min(next.cursorStart || 0, editor.value.length), Math.min(next.cursorEnd || 0, editor.value.length));
    syncEditorCaret();
  }
  renderSqlTabs();
  saveSqlTabs();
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

function recordExecHistory({ sql, status, summary, elapsed_ms }) {
  if (!sql || !sql.trim()) return;
  const dbType = session ? normDbType(session) : 'oracle';
  const connName = session ? session.name : '';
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
  const newTab = e.target.closest('[data-h-tab]');
  if (newTab) {
    e.stopPropagation();
    const h = findItem(newTab.dataset.hTab);
    if (h) addSqlTab(h.sql);
    return;
  }
  const item = e.target.closest('.exec-hist-item');
  if (!item) return;
  const h = findItem(item.dataset.hid);
  if (!h) return;
  if (!editor.value.trim()) {
    replaceEditorRange(0, editor.value.length, h.sql);
  } else {
    addSqlTab(h.sql);
    toast('已在新查询标签页中打开');
  }
});
