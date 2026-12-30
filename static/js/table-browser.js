// Sidebar table list and the table structure inspector (columns / indexes / DDL).

// ── Table Browser & Structure Inspector ────────────────

function setSidebarTab(tab) {
  if (sidebarCollapsed) setSidebarCollapsed(false);
  sidebarTab = ['conn', 'tables', 'history'].includes(tab) ? tab : 'conn';
  document.querySelectorAll('.sidebar-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === sidebarTab);
  });
  $('sidebar-pane-conn').hidden = sidebarTab !== 'conn';
  $('sidebar-pane-tables').hidden = sidebarTab !== 'tables';
  $('sidebar-pane-history').hidden = sidebarTab !== 'history';
  if (sidebarTab === 'tables') {
    renderTableList();
    if (session && !schema && !schemaLoading) loadSchema();
    setTimeout(() => $('table-search').focus(), 0);
  } else if (sidebarTab === 'history') {
    renderExecHistory();
    setTimeout(() => $('exec-hist-search').focus(), 0);
  }
}

function setTableTypeFilter(f) {
  tableTypeFilter = f;
  document.querySelectorAll('#table-type-pills .filter-pill').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.filter === f);
  });
  renderTableList();
}

function objTagInfo(type) {
  const t = String(type || 'TABLE').toUpperCase();
  if (t === 'VIEW') return { cls: 'view', short: '视', label: '视图' };
  if (t === 'MVIEW') return { cls: 'mview', short: '物', label: '物化视图' };
  if (t === 'PROCEDURE') return { cls: 'proc', short: '过', label: '存储过程' };
  if (t === 'FUNCTION') return { cls: 'func', short: '函', label: '函数' };
  if (t === 'PACKAGE' || t === 'PACKAGE BODY') return { cls: 'pkg', short: '包', label: '程序包' };
  if (t === 'TRIGGER') return { cls: 'trig', short: '触', label: '触发器' };
  return { cls: 'table', short: '表', label: '表' };
}

function isRoutineType(type) {
  return ['PROCEDURE', 'FUNCTION', 'PACKAGE', 'PACKAGE BODY', 'TRIGGER'].includes(String(type || '').toUpperCase());
}

function renderTableList() {
  const list = $('table-list');
  const meta = $('table-filter-meta');
  if (!session) {
    meta.textContent = '';
    list.innerHTML = '<div class="history-hint" style="padding:12px 6px">请先在「连接」页连接数据库。</div>';
    return;
  }
  if (schemaLoading && !schema) {
    meta.textContent = '加载中…';
    list.innerHTML = '<div class="history-hint" style="padding:12px 6px"><span class="spinner"></span>正在读取表、视图与程序对象…</div>';
    return;
  }
  const tables = ((schema && schema.tables) || []).map(t => ({ ...t, _isRoutine: false }));
  const routines = ((schema && schema.routines) || []).map(r => ({ ...r, _isRoutine: true }));
  const allObjs = [...tables, ...routines];
  if (!allObjs.length) {
    meta.textContent = '0 项';
    const hint = isMysqlSession() && !session.database
      ? '当前 MySQL 连接未指定数据库。请在左侧指定数据库，或在 SQL 编辑器写 库名.表名 后按 F4 查看表结构。'
      : '当前库下没有可见的表、视图或程序对象。';
    list.innerHTML = `<div class="history-hint" style="padding:12px 6px">${hint}</div>`;
    return;
  }

  const q = ($('table-search').value || '').trim().toLowerCase();
  const filtered = allObjs.filter(o => {
    if (tableTypeFilter === 'TABLE' && (o._isRoutine || o.type !== 'TABLE')) return false;
    if (tableTypeFilter === 'VIEW' && (o._isRoutine || (o.type !== 'VIEW' && o.type !== 'MVIEW'))) return false;
    if (tableTypeFilter === 'ROUTINE' && !o._isRoutine) return false;
    if (!q) return true;
    return o.name.toLowerCase().includes(q)
      || (o.comment || '').toLowerCase().includes(q)
      || objTagInfo(o.type).label.includes(q);
  });
  meta.textContent = q || tableTypeFilter !== 'ALL' ? `${filtered.length}/${allObjs.length}` : `共 ${allObjs.length}`;

  if (!filtered.length) {
    list.innerHTML = '<div class="history-hint" style="padding:12px 6px">没有匹配的对象。</div>';
    return;
  }

  const MAX_RENDER = 300;
  const shown = filtered.slice(0, MAX_RENDER);
  let html = shown.map(o => {
    const okey = `${o.type}:${o.name.toUpperCase()}${o.oid ? ':' + o.oid : ''}`;
    const active = selectedObjectKey && selectedObjectKey === okey;
    const tag = objTagInfo(o.type);
    const invalid = o.status && o.status !== 'VALID';
    const title = [
      `${tag.label} ${o.name}`,
      o.has_body ? '含包体 (PACKAGE BODY)' : '',
      invalid ? `状态: ${o.status}` : '',
      o.comment || '',
    ].filter(Boolean).join('\n');
    const opsHtml = o._isRoutine
      ? `<span class="op" data-insert="${esc(o.name)}" title="插入名称到编辑器">＋</span>
         <span class="op" data-copy="${esc(o.name)}" title="复制名称">⎘</span>`
      : `<span class="op" data-preview="${esc(o.name)}" title="预览前 100 行">▶</span>
         <span class="op" data-insert="${esc(o.name)}" title="插入表名到编辑器">＋</span>
         <span class="op" data-copy="${esc(o.name)}" title="复制表名">⎘</span>`;
    return `<div class="table-item${active ? ' active' : ''}" data-tname="${esc(o.name)}" data-otype="${esc(o.type)}" data-oid="${esc(o.oid || '')}" data-routine="${o._isRoutine ? '1' : '0'}" title="${esc(title)}">
      <div class="tinfo">
        <div class="tline">
          <span class="obj-tag ${tag.cls}">${tag.short}</span>
          <span class="tname">${esc(o.name)}</span>
          ${invalid ? '<span class="badge invalid">无效</span>' : ''}
        </div>
        ${o.comment ? `<div class="tcmt">${esc(o.comment)}</div>` : ''}
      </div>
      <span class="ops">${opsHtml}</span>
    </div>`;
  }).join('');
  if (filtered.length > MAX_RENDER) {
    html += `<div class="table-more-hint">仅显示前 ${MAX_RENDER} 项（共 ${filtered.length} 项），输入关键字可缩小范围</div>`;
  }
  list.innerHTML = html;
}

$('table-search').addEventListener('input', renderTableList);

$('table-list').addEventListener('click', async (e) => {
  const prev = e.target.closest('[data-preview]');
  if (prev) {
    e.stopPropagation();
    previewTable(prev.dataset.preview);
    return;
  }
  const ins = e.target.closest('[data-insert]');
  if (ins) {
    e.stopPropagation();
    replaceEditorRange(editor.selectionStart, editor.selectionEnd, ins.dataset.insert);
    toast(`已插入 ${ins.dataset.insert}`);
    return;
  }
  const cp = e.target.closest('[data-copy]');
  if (cp) {
    e.stopPropagation();
    if (await copyText(cp.dataset.copy)) toast(`已复制：${cp.dataset.copy}`);
    return;
  }
  const item = e.target.closest('.table-item');
  if (!item) return;
  if (item.dataset.routine === '1') {
    openObjectSource(item.dataset.tname, item.dataset.otype, item.dataset.oid || '');
  } else {
    openTableDetail(item.dataset.tname);
  }
});

function setBottomTab(tab) {
  bottomTab = tab === 'struct' && !$('tab-struct').hidden ? 'struct' : 'result';
  $('tab-result').classList.toggle('active', bottomTab === 'result');
  $('tab-struct').classList.toggle('active', bottomTab === 'struct');
  $('result-pane').hidden = bottomTab !== 'result';
  $('struct-pane').hidden = bottomTab !== 'struct';
  $('result-msg').hidden = bottomTab !== 'result';
  $('result-tools').hidden = bottomTab !== 'result' || !lastResult;
  $('struct-tools').hidden = bottomTab !== 'struct' || !currentTableDetail;
  $('source-tools').hidden = bottomTab !== 'struct' || !currentObjectSource;
  if (bottomTab === 'struct') hideColCommentPop(0);
}

function closeStructTab(e) {
  if (e) e.stopPropagation();
  selectedTableName = '';
  selectedObjectKey = '';
  currentTableDetail = null;
  currentObjectSource = null;
  structSubTab = 'columns';
  sourceSubTab = 'spec';
  $('tab-struct').hidden = true;
  setBottomTab('result');
  renderTableList();
}

function setStructSubTab(sub) {
  if (currentObjectSource) {
    sourceSubTab = sub;
    renderObjectSource();
    return;
  }
  structSubTab = sub;
  document.querySelectorAll('#struct-subtabs .sub-tab').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.sub === sub);
  });
  $('col-filter').hidden = sub !== 'columns';
  $('btn-copy-cols').hidden = sub !== 'columns';
  $('btn-copy-ddl').hidden = sub !== 'ddl' || !(currentTableDetail && currentTableDetail.ddl);
  renderTableDetailBody();
}

function focusStructColumn(colName) {
  if (!colName || !currentTableDetail) return;
  const upper = stripIdentQuotes(colName).toUpperCase();
  if (!upper) return;
  $('col-filter').value = '';
  structSubTab = 'columns';
  setStructSubTab('columns');
  const row = $('struct-body').querySelector(`tr[data-col-upper="${CSS.escape(upper)}"]`);
  if (!row) {
    toast(`表 ${currentTableDetail.name} 中未找到字段 ${colName}`);
    return;
  }
  row.classList.remove('col-jump-hit');
  void row.offsetWidth;
  row.classList.add('col-jump-hit');
  row.scrollIntoView({ block: 'center', behavior: 'smooth' });
  toast(`已定位字段：${currentTableDetail.name}.${row.dataset.colName || colName}`);
}

async function openTableDetail(tableName, { force = false, focusColumn = '' } = {}) {
  const name = String(tableName || '').trim();
  if (!name) return;
  if (!session && !(await ensureSession())) {
    toast('请先连接数据库');
    return;
  }
  currentObjectSource = null;
  $('src-errors').hidden = true;
  selectedTableName = name;
  $('tab-struct-label').textContent = '表结构 · ' + name;
  $('tab-struct').hidden = false;
  setBottomTab('struct');
  renderTableList();

  const cacheKey = `${session.session_id}:${name.toUpperCase()}`;
  if (!force && tableDetailCache[cacheKey]) {
    currentTableDetail = tableDetailCache[cacheKey];
    selectedObjectKey = `${currentTableDetail.type}:${currentTableDetail.name.toUpperCase()}`;
    if (focusColumn) {
      structSubTab = 'columns';
      $('col-filter').value = '';
    }
    renderTableDetail();
    renderTableList();
    if (focusColumn) focusStructColumn(focusColumn);
    return;
  }

  currentTableDetail = null;
  $('struct-tools').hidden = true;
  $('source-tools').hidden = true;
  $('struct-summary').hidden = true;
  $('struct-subbar').hidden = true;
  $('struct-body').className = 'result-body plain';
  $('struct-body').innerHTML = `<div class="state"><span class="spinner"></span>正在读取「${esc(name)}」的表结构、字段和索引…</div>`;

  const sid = session.session_id;
  try {
    const data = await api(`/api/table-detail?table=${encodeURIComponent(name)}&session_id=${encodeURIComponent(sid)}`);
    if (!session || session.session_id !== sid) return;
    tableDetailCache[cacheKey] = data;
    selectedTableName = data.name;
    selectedObjectKey = `${data.type}:${data.name.toUpperCase()}`;
    $('tab-struct-label').textContent = '表结构 · ' + data.name;
    currentTableDetail = data;
    $('col-filter').value = '';
    if (focusColumn) structSubTab = 'columns';
    renderTableDetail();
    renderTableList();
    if (focusColumn) focusStructColumn(focusColumn);
  } catch (e) {
    if (e.code === 'session_changed') {
      setSession(e.data.session);
      loadSchema();
    }
    $('struct-body').className = 'result-body plain';
    $('struct-body').innerHTML = `<div class="state-box error"><div class="title">读取表结构失败：${esc(e.message)}</div>${e.data && e.data.raw ? `<div class="raw">${esc(e.data.raw)}</div>` : ''}</div>`;
  }
}

function reloadCurrentTableDetail() {
  if (!currentTableDetail) return;
  const full = currentTableDetail.schema && currentTableDetail.name ? `${currentTableDetail.schema}.${currentTableDetail.name}` : currentTableDetail.name;
  openTableDetail(full, { force: true });
}

function renderTableDetail() {
  const d = currentTableDetail;
  if (!d) return;
  $('struct-tools').hidden = bottomTab !== 'struct';
  $('source-tools').hidden = true;
  $('src-errors').hidden = true;

  const tag = objTagInfo(d.type);
  const summaryEl = $('struct-summary');
  summaryEl.hidden = false;
  const metaHtml = (d.meta || []).map(m => `<span class="struct-meta-item">${esc(m.label)}<b>${esc(m.value)}</b></span>`).join('');
  summaryEl.innerHTML = `
    <div class="struct-summary-top">
      <span class="obj-tag ${tag.cls}">${tag.short}</span>
      <span class="struct-tname">${esc(d.name)}</span>
      ${d.schema ? `<span class="struct-schema">(${esc(d.schema)})</span>` : ''}
      ${d.comment ? `<span class="struct-tcmt">— ${esc(d.comment)}</span>` : '<span class="struct-tcmt muted">（无表备注）</span>'}
    </div>
    ${metaHtml ? `<div class="struct-meta">${metaHtml}</div>` : ''}
  `;

  $('struct-subbar').hidden = false;
  $('struct-subtabs').innerHTML = `
    <button type="button" class="sub-tab${structSubTab === 'columns' ? ' active' : ''}" data-sub="columns" onclick="setStructSubTab('columns')">字段 (${(d.columns || []).length})</button>
    <button type="button" class="sub-tab${structSubTab === 'indexes' ? ' active' : ''}" data-sub="indexes" onclick="setStructSubTab('indexes')">索引 (${(d.indexes || []).length})</button>
    <button type="button" class="sub-tab${structSubTab === 'ddl' ? ' active' : ''}" data-sub="ddl" onclick="setStructSubTab('ddl')">建表 DDL</button>
  `;
  setStructSubTab(structSubTab);
}

function renderTableDetailBody() {
  const d = currentTableDetail;
  const body = $('struct-body');
  if (!d) return;

  if (structSubTab === 'columns') {
    const q = ($('col-filter').value || '').trim().toLowerCase();
    const cols = (d.columns || []).filter(c =>
      !q || c.name.toLowerCase().includes(q) || (c.comment || '').toLowerCase().includes(q) || (c.type || '').toLowerCase().includes(q)
    );
    if (!cols.length) {
      body.className = 'result-body plain';
      body.innerHTML = '<div class="state center">没有匹配的字段。</div>';
      return;
    }
    const showExtra = (d.columns || []).some(c => c.extra);
    const keyBadge = k => {
      if (!k) return '';
      const cls = k === 'PK' ? 'pk' : (k === 'UK' ? 'uk' : 'idx');
      return `<span class="key-badge ${cls}">${k}</span>`;
    };
    let html = `<table class="struct-table"><thead><tr>
      <th style="width:40px;text-align:right">#</th>
      <th>字段名</th>
      <th>类型</th>
      <th>键</th>
      <th>可空</th>
      <th>默认值</th>
      ${showExtra ? '<th>额外</th>' : ''}
      <th>备注</th>
    </tr></thead><tbody>`;
    for (const c of cols) {
      html += `<tr data-col-upper="${esc(c.name.toUpperCase())}" data-col-name="${esc(c.name)}">
        <td class="muted" style="text-align:right">${c.pos}</td>
        <td class="col-name" data-copy-col="${esc(c.name)}" title="双击复制字段名">${esc(c.name)}</td>
        <td class="mono">${esc(c.type)}</td>
        <td>${keyBadge(c.key)}</td>
        <td>${c.nullable ? '<span class="null-yes">YES</span>' : '<span class="null-no">NOT NULL</span>'}</td>
        <td class="mono${c.default === null ? ' muted' : ''}">${c.default === null ? 'NULL' : esc(c.default)}</td>
        ${showExtra ? `<td class="mono muted">${esc(c.extra || '')}</td>` : ''}
        <td class="col-cmt">${c.comment ? esc(c.comment) : '<span class="muted">—</span>'}</td>
      </tr>`;
    }
    html += '</tbody></table>';
    body.className = 'result-body';
    body.innerHTML = html;
    return;
  }

  if (structSubTab === 'indexes') {
    const indexes = d.indexes || [];
    if (!indexes.length) {
      body.className = 'result-body plain';
      body.innerHTML = `<div class="state center">${d.type === 'VIEW' ? '视图没有索引。' : '这张表没有索引。'}</div>`;
      return;
    }
    const kindBadge = kind => {
      if (kind === 'PRIMARY') return '<span class="key-badge pk">主键</span>';
      if (kind === 'UNIQUE') return '<span class="key-badge uk">唯一</span>';
      if (kind === 'FULLTEXT') return '<span class="key-badge ft">全文</span>';
      if (kind === 'BITMAP') return '<span class="key-badge ft">位图</span>';
      return '<span class="key-badge idx">普通</span>';
    };
    let html = `<table class="struct-table"><thead><tr>
      <th>索引名</th>
      <th>类型</th>
      <th>字段（按顺序）</th>
      <th>方式</th>
      <th>${d.db_type === 'mysql' ? '基数' : '状态'}</th>
      <th>备注</th>
    </tr></thead><tbody>`;
    for (const idx of indexes) {
      const colsHtml = (idx.columns || []).map(c => `<span class="idx-col-pill">${esc(c)}</span>`).join('');
      const statVal = d.db_type === 'mysql'
        ? (idx.cardinality !== null && idx.cardinality !== undefined ? Number(idx.cardinality).toLocaleString() : '—')
        : (idx.status || '—');
      html += `<tr>
        <td class="mono" style="font-weight:600">${esc(idx.name)}</td>
        <td>${kindBadge(idx.kind)}</td>
        <td><div class="idx-cols">${colsHtml}</div></td>
        <td class="mono muted">${esc(idx.type || '')}</td>
        <td class="mono muted">${esc(statVal)}</td>
        <td class="col-cmt">${idx.comment ? esc(idx.comment) : '<span class="muted">—</span>'}</td>
      </tr>`;
    }
    html += '</tbody></table>';
    body.className = 'result-body';
    body.innerHTML = html;
    return;
  }

  // DDL sub-tab
  if (d.ddl) {
    body.className = 'result-body';
    body.innerHTML = `<pre class="ddl-code">${esc(d.ddl)}</pre>`;
  } else {
    body.className = 'result-body plain';
    body.innerHTML = `<div class="state-box info"><div class="title">未能获取建表 DDL</div>${d.ddl_error ? `<div class="raw">${esc(d.ddl_error)}</div>` : ''}</div>`;
  }
}

$('col-filter').addEventListener('input', renderTableDetailBody);

$('struct-body').addEventListener('dblclick', async (e) => {
  const td = e.target.closest('[data-copy-col]');
  if (!td) return;
  const col = td.dataset.copyCol;
  if (await copyText(col)) toast(`已复制字段：${col}`);
  window.getSelection && window.getSelection().removeAllRanges();
});

function qualifiedTableRef(d) {
  if (!d) return '';
  if (d.db_type === 'mysql') {
    const q = s => '`' + String(s).replace(/`/g, '``') + '`';
    const curDb = (session && session.database || '').toLowerCase();
    if (d.schema && d.schema.toLowerCase() !== curDb) return `${q(d.schema)}.${q(d.name)}`;
    return q(d.name);
  }
  if (d.db_type === 'postgres') {
    const q = s => '"' + String(s).replace(/"/g, '""') + '"';
    if (d.schema && d.schema !== 'public') return `${q(d.schema)}.${q(d.name)}`;
    return q(d.name);
  }
  const curUser = (session && session.user || '').toUpperCase();
  if (d.schema && d.schema.toUpperCase() !== curUser) return `${d.schema}.${d.name}`;
  return d.name;
}

function previewTable(tableName, detail) {
  if (!tableName) return;
  let ref = detail ? qualifiedTableRef(detail) : tableName;
  if (!detail) {
    if (isMysqlSession()) ref = '`' + tableName.replace(/`/g, '``') + '`';
    else if (isPostgresSession()) ref = '"' + tableName.replace(/"/g, '""') + '"';
  }
  const sql = (isMysqlSession() || isPostgresSession())
    ? `SELECT * FROM ${ref} LIMIT 100`
    : `SELECT * FROM ${ref} WHERE ROWNUM <= 100`;
  executeSql(1, { sql });
}

function previewCurrentTable() {
  if (!currentTableDetail) return;
  previewTable(currentTableDetail.name, currentTableDetail);
}

function insertSelectForCurrentTable() {
  const d = currentTableDetail;
  if (!d) return;
  const cols = (d.columns || []).map(c => c.name);
  const colList = cols.length ? cols.slice(0, 30).join(', ') + (cols.length > 30 ? ' /* ... */' : '') : '*';
  const tblRef = qualifiedTableRef(d);
  const limitClause = (isMysqlSession() || isPostgresSession()) ? '\nLIMIT 100;' : '\nWHERE ROWNUM <= 100;';
  const snippet = `SELECT ${colList}\nFROM ${tblRef}${limitClause}`;
  const prefix = editor.value.trim() ? '\n\n' : '';
  const pos = editor.value.length;
  replaceEditorRange(pos, pos, prefix + snippet);
  toast(`已生成 ${d.name} 的 SELECT 语句`);
}

async function copyCurrentTableName() {
  if (!currentTableDetail) return;
  if (await copyText(currentTableDetail.name)) toast(`已复制表名：${currentTableDetail.name}`);
}

async function copyColumnsTsv() {
  const d = currentTableDetail;
  if (!d || !d.columns) return;
  const lines = [['#', '字段名', '类型', '键', '可空', '默认值', '备注'].join('\t')];
  for (const c of d.columns) {
    lines.push([c.pos, c.name, c.type, c.key, c.nullable ? 'YES' : 'NOT NULL', c.default === null ? '' : c.default, c.comment].map(tsvCell).join('\t'));
  }
  if (await copyText(lines.join('\r\n'))) toast(`已复制 ${d.columns.length} 个字段定义，可直接粘贴到 Excel`);
}

async function copyCurrentDdl() {
  if (!currentTableDetail || !currentTableDetail.ddl) return;
  if (await copyText(currentTableDetail.ddl)) toast('已复制建表 DDL');
}

function wordUnderCursor() {
  const val = editor.value;
  let s = editor.selectionStart;
  let e = editor.selectionEnd;
  if (s !== e) return val.slice(s, e).trim();
  const isIdent = ch => /[A-Za-z0-9_$#.`"]/.test(ch);
  while (s > 0 && isIdent(val[s - 1])) s--;
  while (e < val.length && isIdent(val[e])) e++;
  return val.slice(s, e).trim();
}

function inspectTableFromEditor() {
  if (!session) { toast('请先连接数据库'); return; }
  // Prefer semantic token at cursor (supports jumping straight to exact column or table/alias)
  const pos = editor.selectionStart;
  const tok = findNavigableTokenAt(pos) || (pos > 0 ? findNavigableTokenAt(pos - 1) : null);
  if (tok && tok.refTable) {
    if (tok.kind === 'col') {
      openTableDetail(tok.refTable, { focusColumn: tok.refCol || stripIdentQuotes(tok.text) });
    } else {
      openTableDetail(tok.refTable);
    }
    return;
  }
  const token = wordUnderCursor();
  if (token) {
    if (token.includes('.')) {
      const [left, right] = token.split('.', 2);
      const aliases = parseTableAliases(editor.value);
      const resolvedLeft = aliases[stripIdentQuotes(left).toUpperCase()];
      if (resolvedLeft && schema && schema._tablesByUpper && schema._tablesByUpper[resolvedLeft]) {
        const tblName = schema._tablesByUpper[resolvedLeft].name;
        openTableDetail(tblName, right ? { focusColumn: stripIdentQuotes(right) } : {});
        return;
      }
      if (right) {
        openTableDetail(token);
        return;
      }
    }
    const resolved = resolveTableRef(token);
    if (resolved && schema && schema._tablesByUpper && schema._tablesByUpper[resolved]) {
      openTableDetail(schema._tablesByUpper[resolved].name);
      return;
    }
  }
  const picked = getExecutableSql();
  const tables = guessSqlTables((picked && picked.sql) || editor.value);
  if (tables.length) {
    const t = (schema && schema._tablesByUpper && schema._tablesByUpper[tables[0]]) ? schema._tablesByUpper[tables[0]].name : tables[0];
    openTableDetail(t);
    return;
  }
  setSidebarTab('tables');
  toast('在左侧选择一张表查看结构');
}
