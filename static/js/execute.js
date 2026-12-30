// Running SQL, cancel, and the virtualized result grid with pagination.

// ── Execute ────────────────────────────────────────────

function onExecuteButton() {
  if (running) cancelRunning();
  else executeSql(1);
}

function setRunningUi(on) {
  const btn = $('btn-execute');
  if (on) {
    btn.textContent = '■ 取消';
    btn.className = 'btn btn-danger btn-sm';
    btn.title = '取消正在执行的语句';
  } else {
    btn.textContent = '▶ 执行';
    btn.className = 'btn btn-primary btn-sm';
    btn.title = 'Ctrl+Enter';
  }
}

function startRunning(sql, tabId) {
  setBottomTab('result');
  const requestId = Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  running = { requestId, tabId, startedAt: performance.now(), timer: null };
  setRunningUi(true);
  hideColCommentPop(0);
  $('result-tools').hidden = true;
  $('pagination-bar').hidden = true;
  resultMsg.textContent = '';
  resultWrap.className = 'result-body plain';
  resultWrap.innerHTML = `<div class="state"><span class="spinner"></span>执行中… <span id="run-elapsed">0.0</span> 秒
    <button class="btn btn-danger btn-xs" style="margin-left:8px" onclick="cancelRunning()">取消</button>
    <div class="state-box info"><div class="sql">${esc(sql.length > 600 ? sql.slice(0, 600) + '…' : sql)}</div></div></div>`;
  running.timer = setInterval(() => {
    const el = $('run-elapsed');
    if (el && running) el.textContent = ((performance.now() - running.startedAt) / 1000).toFixed(1);
  }, 100);
  return requestId;
}

function stopRunning() {
  if (running) clearInterval(running.timer);
  running = null;
  setRunningUi(false);
}

async function cancelRunning() {
  if (!running) return;
  const requestId = running.requestId;
  const el = $('run-elapsed');
  if (el) el.parentElement.insertAdjacentHTML('beforeend', '<span style="margin-left:8px">正在取消…</span>');
  try {
    await api('/api/cancel', { method: 'POST', body: { request_id: requestId } });
  } catch (e) {
    toast('取消失败：' + e.message);
  }
}

async function executeSql(page = 1, opts = {}) {
  if (running) { toast('还有语句在执行，可以先点「取消」'); return; }
  let sql = opts.sql;
  if (sql === undefined) {
    const picked = getExecutableSql();
    if (picked.error) { showResultState('info', picked.error); return; }
    sql = picked.sql;
  }
  if (!sql) { showResultState('info', '请先输入 SQL，或选中要执行的那一段。'); return; }

  if (!session && !(await ensureSession())) {
    if (!historyCache.length) toggleForm(true);
    showResultState('info', historyCache.length
      ? '当前标签页未连接数据库：请在右上角下拉框或左侧选择一个连接。'
      : '还没有连接数据库：在左侧填写连接信息后点「连接」。');
    return;
  }

  const execTabId = activeSqlTabId;
  const execSession = session;
  const execStartedAt = performance.now();
  const requestId = startRunning(sql, execTabId);
  let data;
  try {
    data = await api('/api/execute', {
      method: 'POST',
      body: {
        sql, page, page_size: currentPageSize,
        session_id: execSession.session_id, request_id: requestId, confirmed: !!opts.confirmed,
      },
    });
  } catch (e) {
    stopRunning();
    if (e.code === 'no_session' && !opts.retried) {
      // Server restarted or session expired: drop stale cache, reconnect this tab's DB, and retry once.
      const staleKey = targetKey(execSession);
      if (tabSessions[staleKey] && tabSessions[staleKey].session_id === execSession.session_id) {
        delete tabSessions[staleKey];
      }
      if (activeSqlTabId === execTabId) {
        setSession(null, { bindTab: false });
        if (await ensureSession()) return executeSql(page, { ...opts, sql, retried: true });
      }
      const msg = '连接已失效，并且没能自动重连：请在右上角下拉框或左侧重新选择连接。';
      tabResults[execTabId] = { kind: 'state', state: ['error', msg, e.data && e.data.raw, sql] };
      if (activeSqlTabId === execTabId) showResultState('error', msg, e.data && e.data.raw, sql);
      return;
    }
    if (e.code === 'session_changed') {
      setSession(e.data.session);
      loadSchema();
      showResultState('error', e.message, '', sql);
      return;
    }
    if (e.code === 'confirm_required' && !opts.confirmed) {
      if (confirm(e.message + '\n\n' + (sql.length > 300 ? sql.slice(0, 300) + '…' : sql))) {
        return executeSql(page, { ...opts, sql, confirmed: true });
      }
      tabResults[execTabId] = { kind: 'state', state: ['info', '已取消，没有执行。', '', sql] };
      if (activeSqlTabId === execTabId) showResultState('info', '已取消，没有执行。', '', sql);
      return;
    }
    if (e.code === 'cancelled' || (e.data && (e.data.ora === 'ORA-01013' || e.data.ora === 'MYSQL-1317' || e.data.ora === 'PG-57014'))) {
      if (page === 1) recordExecHistory({ sql, status: 'cancelled', summary: '已取消', elapsed_ms: 0, sess: execSession });
      tabResults[execTabId] = { kind: 'state', state: ['info', '已取消执行。', '', sql] };
      if (activeSqlTabId === execTabId) showResultState('info', '已取消执行。', '', sql);
      return;
    }
    if (page === 1) recordExecHistory({ sql, status: 'error', summary: e.message, elapsed_ms: 0, sess: execSession });
    tabResults[execTabId] = { kind: 'state', state: ['error', '执行失败：' + e.message, e.data && e.data.raw, sql] };
    if (activeSqlTabId === execTabId) showResultState('error', '执行失败：' + e.message, e.data && e.data.raw, sql);
    return;
  }
  stopRunning();
  if (page === 1) {
    const summary = data.kind === 'ddl'
      ? 'DDL 成功'
      : (data.kind === 'dml'
        ? `影响 ${data.affected} 行`
        : (data.total !== null && data.total !== undefined ? `共 ${data.total} 行` : `返回 ${data.row_count} 行`));
    recordExecHistory({ sql, status: 'ok', summary, elapsed_ms: data.elapsed_ms || 0, sess: execSession });
  }
  tabResults[execTabId] = { kind: 'data', data, sql };
  if (activeSqlTabId === execTabId) {
    lastSql = sql;
    renderResult(data, sql, { execStartedAt });
  } else {
    const doneTab = sqlTabs.find(t => t.id === execTabId);
    toast(`「${doneTab ? doneTab.title : '标签页'}」执行完成`);
  }
  if (data.schema_changed) {
    delete schemaCache[targetKey(execSession)];
    if (session && session.session_id === execSession.session_id) {
      tableDetailCache = {};
      objectSourceCache = {};
      loadSchema({ force: true });
    }
  }
}

function restoreTabResult(tabId) {
  if (running && running.tabId === tabId) return;
  const snap = tabResults[tabId];
  if (!snap) {
    lastSql = '';
    lastResult = null;
    currentPage = 1;
    hideColCommentPop(0);
    $('result-tools').hidden = true;
    $('pagination-bar').hidden = true;
    resultMsg.textContent = '';
    showEmptyResult();
    return;
  }
  if (snap.kind === 'state') {
    lastSql = '';
    showResultState(...snap.state);
    return;
  }
  if (snap.kind === 'data') {
    lastSql = snap.sql;
    renderResult(snap.data, snap.sql);
  }
}

function showResultState(kind, title, raw, sql) {
  setBottomTab('result');
  lastResult = null;
  resultVState = null;
  hideColCommentPop(0);
  $('result-tools').hidden = true;
  $('pagination-bar').hidden = true;
  resultMsg.textContent = '';
  resultWrap.className = 'result-body plain';
  resultWrap.innerHTML = `<div class="state-box ${kind}">
    <div class="title">${esc(title)}</div>
    ${raw && raw !== title ? `<div class="raw">${esc(raw)}</div>` : ''}
    ${sql ? `<div class="sql">${esc(sql.length > 600 ? sql.slice(0, 600) + '…' : sql)}</div>` : ''}
  </div>`;
}

function showEmptyResult() {
  resultVState = null;
  resultWrap.className = 'result-body plain';
  resultWrap.innerHTML = `<div class="state center">按 <kbd>Ctrl</kbd>+<kbd>Enter</kbd> 执行光标所在的语句，结果会显示在这里。<br>
    双击单元格复制内容，悬停列名查看字段备注。</div>`;
}

function textDisplayUnits(s, cap = 46) {
  let u = 0;
  for (let i = 0; i < s.length; i++) {
    u += s.charCodeAt(i) > 255 ? 2 : 1;
    if (u >= cap) return cap;
  }
  return u;
}

function computeResultColWidths(data) {
  const cols = data.columns || [];
  const rows = data.rows || [];
  const sampleN = Math.min(rows.length, 80);
  const maxRowNum = (data.offset || 0) + rows.length;
  const rowNumW = Math.max(46, String(maxRowNum).length * 8 + 22);
  const widths = new Array(cols.length);
  let totalWidth = rowNumW;

  for (let c = 0; c < cols.length; c++) {
    const hdrUnits = textDisplayUnits(String(cols[c] || ''), 46);
    let dataUnits = 0;
    for (let r = 0; r < sampleN; r++) {
      const v = rows[r][c];
      if (v === null || v === undefined) {
        if (4 > dataUnits) dataUnits = 4;
      } else {
        const u = textDisplayUnits(String(v), 46);
        if (u > dataUnits) {
          dataUnits = u;
          if (dataUnits >= 46) break;
        }
      }
    }
    // Bold uppercase headers need slightly wider per-char budget than cell text.
    const hdrPx = Math.ceil(hdrUnits * 8.8) + 26;
    const dataPx = Math.ceil(dataUnits * 7.8) + 24;
    const px = Math.max(72, Math.min(340, Math.max(hdrPx, dataPx)));
    widths[c] = px;
    totalWidth += px;
  }
  return { rowNumW, widths, totalWidth };
}

function renderVirtualResultRows(force = false) {
  const st = resultVState;
  if (!st) return;
  const tbody = $('result-tbody');
  if (!tbody) return;

  const totalRows = st.rows.length;
  const viewH = resultWrap.clientHeight || 420;
  const scrollTop = Math.max(0, resultWrap.scrollTop - 32);
  const visibleCount = Math.ceil(viewH / RESULT_ROW_HEIGHT) + 2;
  const start = Math.max(0, Math.floor(scrollTop / RESULT_ROW_HEIGHT) - RESULT_OVERSCAN);
  const end = Math.min(totalRows, start + visibleCount + RESULT_OVERSCAN * 2);

  if (!force && start === st.start && end === st.end) return;
  st.start = start;
  st.end = end;

  const colSpan = st.cols.length + 1;
  const topH = start * RESULT_ROW_HEIGHT;
  const botH = (totalRows - end) * RESULT_ROW_HEIGHT;
  const parts = [];

  if (topH > 0) {
    parts.push(`<tr class="vpad"><td colspan="${colSpan}" style="height:${topH}px"></td></tr>`);
  }
  const offset = st.offset;
  const numeric = st.numeric;
  const selectedRow = st.selectedRow;
  for (let r = start; r < end; r++) {
    const row = st.rows[r];
    parts.push(`<tr data-r="${r}"${r === selectedRow ? ' class="selected"' : ''}><td class="rownum">${offset + r + 1}</td>`);
    for (let c = 0; c < row.length; c++) {
      const val = row[c];
      if (val === null) {
        parts.push(`<td class="null" data-c="${c}">NULL</td>`);
      } else {
        const s = String(val);
        const title = s.length > 24 ? ` title="${esc(s.length > 1500 ? s.slice(0, 1500) + '…' : s)}"` : '';
        parts.push(`<td${numeric[c] ? ' class="num"' : ''} data-c="${c}"${title}>${esc(s)}</td>`);
      }
    }
    parts.push('</tr>');
  }
  if (botH > 0) {
    parts.push(`<tr class="vpad"><td colspan="${colSpan}" style="height:${botH}px"></td></tr>`);
  }
  tbody.innerHTML = parts.join('');
}

function renderResult(data, sql, timing) {
  hideColCommentPop(0);
  const elapsed = fmtElapsed(data.elapsed_ms || 0);

  if (data.kind === 'dml' || data.kind === 'ddl') {
    lastResult = null;
    resultVState = null;
    $('result-tools').hidden = true;
    $('pagination-bar').hidden = true;
    resultMsg.textContent = '耗时 ' + elapsed;
    resultWrap.className = 'result-body plain';
    resultWrap.innerHTML = `<div class="state-box ok"><div class="title">✓ ${esc(data.message)}${data.schema_changed ? '（已自动刷新表结构列表）' : ''}</div>
      <div class="sql">${esc(sql.length > 600 ? sql.slice(0, 600) + '…' : sql)}</div></div>`;
    return;
  }

  lastResult = data;
  currentPage = data.page || 1;
  const parts = [];
  if (data.total !== null && data.total !== undefined) {
    parts.push(`共 ${data.total} 行`);
    if ((data.total_pages || 0) > 1) parts.push(`第 ${currentPage}/${data.total_pages} 页`);
  } else {
    parts.push(`第 ${currentPage} 页${data.has_more ? '，后面还有' : ''}（未统计总行数）`);
  }
  parts.push('耗时 ' + elapsed);
  resultMsg.textContent = parts.join(' · ');
  $('result-tools').hidden = false;

  if (!data.rows.length) {
    resultVState = null;
    resultMsg.title = sql;
    resultWrap.className = 'result-body plain';
    resultWrap.innerHTML = `<div class="state center">没有数据（0 行）。列：${esc(data.columns.join(', '))}</div>`;
    renderPagination();
    return;
  }

  const numeric = data.numeric || [];
  const { rowNumW, widths, totalWidth } = computeResultColWidths(data);
  const colgroup = [`<col style="width:${rowNumW}px">`];
  const ths = ['<th class="rownum">#</th>'];
  for (let i = 0; i < data.columns.length; i++) {
    colgroup.push(`<col style="width:${widths[i]}px">`);
    ths.push(`<th data-idx="${i}" class="${numeric[i] ? 'num' : ''}">${esc(data.columns[i])}</th>`);
  }

  resultWrap.className = 'result-body';
  resultWrap.innerHTML = `<table class="result-table" style="width:${totalWidth}px"><colgroup>${colgroup.join('')}</colgroup><thead><tr>${ths.join('')}</tr></thead><tbody id="result-tbody"></tbody></table>`;
  resultWrap.scrollTop = 0;
  resultWrap.scrollLeft = 0;

  resultVState = {
    cols: data.columns,
    rows: data.rows,
    numeric,
    offset: data.offset || 0,
    start: -1,
    end: -1,
    selectedRow: -1,
    rafId: 0,
  };
  renderVirtualResultRows(true);

  if (timing && timing.execStartedAt) {
    const totalMs = Math.max(1, Math.round(performance.now() - timing.execStartedAt));
    resultMsg.title = `数据库 ${data.elapsed_ms || 0} ms · 端到端 ${totalMs} ms\n${sql}`;
  } else {
    resultMsg.title = sql;
  }
  renderPagination();
}

function renderPagination() {
  const bar = $('pagination-bar');
  const data = lastResult;
  if (!data) { bar.hidden = true; return; }
  const total = data.total_pages;
  const hasPages = (total !== null && total !== undefined) ? total > 1 : (currentPage > 1 || data.has_more);
  bar.hidden = !hasPages && currentPageSize === 100;
  $('page-size').value = String(currentPageSize);

  if (!hasPages) { $('page-btns').innerHTML = ''; return; }
  const btn = (label, page, disabled, primary) =>
    `<button class="btn btn-sm ${primary ? 'btn-primary' : 'btn-outline'}" onclick="goPage(${page})" ${disabled ? 'disabled' : ''}>${label}</button>`;

  let html = '';
  if (total !== null && total !== undefined) {
    html += btn('«', 1, currentPage === 1);
    html += btn('‹', currentPage - 1, currentPage === 1);
    const start = Math.max(1, currentPage - 3);
    const end = Math.min(total, currentPage + 3);
    for (let i = start; i <= end; i++) html += btn(String(i), i, false, i === currentPage);
    html += btn('›', currentPage + 1, currentPage === total);
    html += btn('»', total, currentPage === total);
  } else {
    html += btn('‹ 上一页', currentPage - 1, currentPage === 1);
    html += `<span style="padding:0 6px">第 ${currentPage} 页</span>`;
    html += btn('下一页 ›', currentPage + 1, !data.has_more);
  }
  $('page-btns').innerHTML = html;
}

function goPage(p) {
  if (p < 1 || !lastSql) return;
  const total = lastResult && lastResult.total_pages;
  if (total && p > total) return;
  executeSql(p, { sql: lastSql });
}

function onPageSizeChange() {
  currentPageSize = parseInt($('page-size').value, 10) || 100;
  lsSet(LS.pageSize, String(currentPageSize));
  if (lastSql) executeSql(1, { sql: lastSql });
}
