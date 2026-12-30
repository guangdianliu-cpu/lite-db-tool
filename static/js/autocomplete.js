// Autocomplete popup for keywords, tables and columns.

// ── Autocomplete ───────────────────────────────────────

let acIndex = -1;
let acItems = [];
let acCtx = null;

function currentStatementTables() {
  const picked = getExecutableSql();
  const stmtSql = (picked && picked.sql) || editor.value;
  return guessSqlTables(stmtSql);
}

function getCursorContext() {
  const pos = editor.selectionStart;
  const text = editor.value.substring(0, pos);

  const dotMatch = text.match(/(`[^`]+`|[A-Za-z_][\w$#]*)\.\s*([A-Za-z_][\w$#]*)?$/);
  if (dotMatch) {
    return {
      type: 'column',
      table: resolveTableRef(dotMatch[1]),
      prefix: (dotMatch[2] || '').toUpperCase(),
      replaceLen: (dotMatch[2] || '').length,
    };
  }

  const wordMatch = text.match(/([A-Za-z_][\w$#]*)$/);
  if (!wordMatch) return null;

  const prefix = wordMatch[1].toUpperCase();
  const before = text.slice(0, -wordMatch[1].length);
  const beforeTrim = before.replace(/\s+$/, '');

  if (TABLE_CONTEXT.test(beforeTrim)) {
    return { type: 'table', prefix, replaceLen: wordMatch[1].length };
  }

  if (before.trim() === '' || /[\s,;(=<>+\-*/]$/.test(before)) {
    return { type: 'all', prefix, replaceLen: wordMatch[1].length };
  }

  return null;
}

function colAcDetail(tableUpper, colName, includeTable) {
  const cu = colName.toUpperCase();
  const tp = schema && schema._colTypesUpper && schema._colTypesUpper[tableUpper] && schema._colTypesUpper[tableUpper][cu];
  const cmt = schema && schema._commentsUpper && schema._commentsUpper[tableUpper] && schema._commentsUpper[tableUpper][cu];
  const parts = [];
  if (includeTable) {
    const tObj = schema && schema._tablesByUpper && schema._tablesByUpper[tableUpper];
    parts.push(tObj ? tObj.name : tableUpper);
  }
  if (tp) parts.push(tp);
  if (cmt) parts.push(cmt);
  return parts.join(' · ');
}

function buildAcItems(ctx) {
  const items = [];
  const prefix = ctx.prefix || '';
  const seen = new Set();
  const push = (it) => {
    const k = `${it.badgeCls}:${it.text.toUpperCase()}`;
    if (seen.has(k)) return;
    seen.add(k);
    items.push(it);
  };

  if (ctx.type === 'column') {
    if (!schema) return items;
    const table = resolveTableRef(ctx.table);
    const cols = (table && schema._colsUpper && schema._colsUpper[table]) || null;
    if (!cols) return items;
    cols.filter(c => c.toUpperCase().startsWith(prefix))
      .forEach(c => push({ text: c, badge: '字段', badgeCls: 'col', detail: colAcDetail(table, c, false) }));
    return items.slice(0, 80);
  }

  if (ctx.type === 'table') {
    if (!schema) return items;
    schema.tables
      .filter(t => t.name.toUpperCase().startsWith(prefix) || (prefix.length >= 2 && (t.comment || '').toUpperCase().includes(prefix)))
      .forEach(t => push({
        text: t.name,
        badge: t.type === 'VIEW' ? '视' : '表',
        badgeCls: t.type === 'VIEW' ? 'view' : 'table',
        detail: t.comment || '',
      }));
    return items.slice(0, 80);
  }

  // DataGrip priority: 1) columns of tables in current statement, 2) keywords, 3) tables
  if (schema) {
    const stmtTables = currentStatementTables();
    const multi = stmtTables.length > 1;
    for (const tu of stmtTables) {
      const cols = schema._colsUpper && schema._colsUpper[tu];
      if (!cols) continue;
      cols.filter(c => c.toUpperCase().startsWith(prefix))
        .forEach(c => push({ text: c, badge: '字段', badgeCls: 'col', detail: colAcDetail(tu, c, multi) }));
    }
  }

  activeSqlKeywords()
    .filter(k => k.startsWith(prefix))
    .forEach(k => {
      const isFn = SQL_FUNCTION_NAMES.has(k);
      push({ text: k, badge: isFn ? 'FN' : 'KW', badgeCls: isFn ? 'fn' : 'kw', detail: '' });
    });

  if (schema) {
    schema.tables
      .filter(t => t.name.toUpperCase().startsWith(prefix))
      .forEach(t => push({
        text: t.name,
        badge: t.type === 'VIEW' ? '视' : '表',
        badgeCls: t.type === 'VIEW' ? 'view' : 'table',
        detail: t.comment || '',
      }));
  }
  return items.slice(0, 80);
}

function showAutocomplete(force) {
  let ctx = getCursorContext();
  if (!ctx && force) {
    ctx = { type: 'all', prefix: '', replaceLen: 0 };
  }
  if (!ctx) {
    hideAC();
    return;
  }
  showAutocompleteInternal(ctx);
}

function showAutocompleteInternal(ctx) {
  const items = buildAcItems(ctx);
  if (!items.length) {
    hideAC();
    return;
  }

  acItems = items;
  acCtx = ctx;
  acIndex = 0;

  autocomplete.innerHTML = items.map((item, i) =>
    `<div class="item${i === 0 ? ' active' : ''}" data-idx="${i}">
      <span class="ac-left">
        <span class="ac-badge ${item.badgeCls}">${item.badge}</span>
        <span class="ac-name">${esc(item.text)}</span>
      </span>
      ${item.detail ? `<span class="ac-detail" title="${esc(item.detail)}">${esc(item.detail)}</span>` : ''}
    </div>`
  ).join('');
  autocomplete.classList.add('show');
  positionAutocomplete();
}

function positionAutocomplete() {
  const wrap = editorBox.getBoundingClientRect();
  const gutterW = editorGutter.offsetWidth || 44;
  const lineH = 21;
  const paddingTop = 10;
  const paddingLeft = 12;

  const text = editor.value.substring(0, editor.selectionStart);
  const lines = text.split('\n');
  const row = lines.length - 1;
  const colText = lines[lines.length - 1];

  let top = paddingTop + row * lineH - editor.scrollTop + lineH + 4;
  let left = gutterW + paddingLeft + measureTextWidth(colText) - editor.scrollLeft;

  const maxLeft = Math.max(gutterW, wrap.width - 300);
  left = Math.max(gutterW + 4, Math.min(left, maxLeft));
  top = Math.max(8, Math.min(top, editorBox.clientHeight - 36));

  autocomplete.style.top = top + 'px';
  autocomplete.style.left = left + 'px';
  autocomplete.style.maxWidth = Math.min(460, wrap.width - gutterW - 12) + 'px';
}

function moveAC(dir) {
  if (!acItems.length) return;
  acIndex = (acIndex + dir + acItems.length) % acItems.length;
  const nodes = autocomplete.querySelectorAll('.item');
  nodes.forEach((el, i) => el.classList.toggle('active', i === acIndex));
  if (acIndex >= 0) nodes[acIndex].scrollIntoView({ block: 'nearest' });
}

function selectAC(idx) {
  if (typeof idx === 'number') acIndex = idx;
  if (acIndex < 0 || acIndex >= acItems.length) return;

  const item = acItems[acIndex];
  const ctx = acCtx || getCursorContext() || { type: 'all', replaceLen: 0 };
  const pos = editor.selectionStart;
  const replaceLen = ctx.replaceLen || 0;
  hideAC();
  replaceEditorRange(pos - replaceLen, pos, item.text);
}

function hideAC() {
  autocomplete.classList.remove('show');
  acItems = [];
  acIndex = -1;
  acCtx = null;
}

autocomplete.addEventListener('mousedown', (e) => {
  const item = e.target.closest('.item');
  if (!item) return;
  e.preventDefault();
  selectAC(parseInt(item.dataset.idx, 10));
});
