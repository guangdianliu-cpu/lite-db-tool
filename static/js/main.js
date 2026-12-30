// Draggable editor/result splitter and application startup.

// ── Layout: sidebar collapse & editor/result splitter ──

function setSidebarCollapsed(collapsed, save = true) {
  sidebarCollapsed = Boolean(collapsed);
  const ws = $('workspace');
  if (ws) ws.classList.toggle('sidebar-collapsed', sidebarCollapsed);
  if (save) lsSet(LS.sidebarCollapsed, sidebarCollapsed ? '1' : '0');
  setEditorHeight(editorBox.offsetHeight, false);
}

function toggleSidebar(force) {
  setSidebarCollapsed(typeof force === 'boolean' ? force : !sidebarCollapsed, true);
}

window.addEventListener('keydown', (e) => {
  if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.key === '\\' || e.code === 'Backslash')) {
    e.preventDefault();
    toggleSidebar();
  }
});

const MIN_EDITOR = 90;
const MIN_RESULT = 180;

function setEditorHeight(h, save) {
  const editorCard = editorBox.closest('.editor-card');
  const chrome = editorCard.offsetHeight - editorBox.offsetHeight;   // title + shortcuts + padding
  const max = Math.max(MIN_EDITOR, mainEl.clientHeight - 24 - 12 - chrome - MIN_RESULT);
  const height = Math.round(Math.min(Math.max(h, MIN_EDITOR), max));
  editorBox.style.height = height + 'px';
  if (save) lsSet(LS.editorHeight, String(height));
  if (resultVState) renderVirtualResultRows(false);
}

(function initSplitter() {
  const splitter = $('splitter');
  let startY = 0;
  let startH = 0;
  const onMove = (e) => setEditorHeight(startH + e.clientY - startY, false);
  const onUp = () => {
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
    document.body.classList.remove('resizing');
    splitter.classList.remove('dragging');
    lsSet(LS.editorHeight, String(editorBox.offsetHeight));
  };
  splitter.addEventListener('mousedown', (e) => {
    e.preventDefault();
    startY = e.clientY;
    startH = editorBox.offsetHeight;
    document.body.classList.add('resizing');
    splitter.classList.add('dragging');
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
  });
  splitter.addEventListener('dblclick', () => setEditorHeight(Math.round(mainEl.clientHeight * 0.38), true));
  window.addEventListener('resize', () => setEditorHeight(editorBox.offsetHeight, false));
})();

// ── Startup ────────────────────────────────────────────

(async function init() {
  if (lsGet(LS.sidebarCollapsed) === '1') setSidebarCollapsed(true, false);
  loadSqlTabs();
  loadExecHistory();
  const savedH = parseInt(lsGet(LS.editorHeight) || '', 10);
  setEditorHeight(savedH > 0 ? savedH : Math.round(mainEl.clientHeight * 0.38), false);
  const savedSize = parseInt(lsGet(LS.pageSize) || '', 10);
  if ([50, 100, 200, 500, 1000].includes(savedSize)) currentPageSize = savedSize;
  $('page-size').value = String(currentPageSize);
  showEmptyResult();
  syncEditorHighlight();
  editor.focus();
  editor.setSelectionRange(editor.value.length, editor.value.length);
  syncEditorCaret();

  await loadHistory();
  try {
    serverInfo = await api('/api/status');
  } catch (_) {
    return;   // banner already explains how to start the service
  }
  if (serverInfo.client_error) {
    showBanner('Oracle Instant Client 没有加载成功，Oracle 11g 等老版本会连不上（不影响 MySQL / PostgreSQL）：' + serverInfo.client_error, 'warn');
  }

  const activeTab = getActiveSqlTab();
  if (activeTab && activeTab.connTarget) {
    if (serverInfo.connected && sameTarget(serverInfo, activeTab.connTarget)) {
      setSession(serverInfo, { bindTab: true });
      fillForm(serverInfo);
      loadSchema();
      return;
    }
    await activateTabConnection(activeTab);
    return;
  }
  if (activeTab && activeTab.connTarget === null) {
    updateEditorDbCtx();
    return;
  }
  if (serverInfo.connected) {
    setSession(serverInfo, { bindTab: true });
    fillForm(serverInfo);
    loadSchema();
    return;
  }
  if (!historyCache.length) {
    toggleForm(true);
    return;
  }
  await ensureSession();
})();
