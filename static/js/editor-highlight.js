// Editor overlay: highlighting, caret/bracket sync, Ctrl+hover navigation and doc popover.

let editorTokens = [];
let editorLineStarts = [0];
let editorStmtRanges = [];
let ctrlKeyDown = false;
let lastMousePos = null;       // { clientX, clientY } when cursor is inside editor
let hoveredTokIdx = -1;
let measureCanvasCtx = null;

function findMatchingBracket(tokens, caret) {
  let targetIdx = -1;
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.lex === 'punct' && (t.text === '(' || t.text === ')')) {
      if (t.start === caret || t.end === caret) {
        targetIdx = i;
        if (t.start === caret) break;
      }
    }
  }
  if (targetIdx < 0) return null;
  const open = tokens[targetIdx].text === '(';
  let depth = 0;
  const step = open ? 1 : -1;
  for (let i = targetIdx; i >= 0 && i < tokens.length; i += step) {
    const t = tokens[i];
    if (t.lex !== 'punct') continue;
    if (t.text === '(') depth += open ? 1 : -1;
    else if (t.text === ')') depth += open ? -1 : 1;
    if (depth === 0) return new Set([targetIdx, i]);
  }
  return null;
}

function syncEditorHighlight() {
  const sql = editor.value;
  editorTokens = tokenizeSqlSemantic(sql);
  editorLineStarts = computeLineStarts(sql);
  editorStmtRanges = splitSqlStatements(sql);
  hoveredTokIdx = -1;

  const matchedBrackets = findMatchingBracket(editorTokens, editor.selectionStart);
  const parts = [];
  for (let i = 0; i < editorTokens.length; i++) {
    const t = editorTokens[i];
    if (t.kind === 'ws') {
      parts.push(esc(t.text));
      continue;
    }
    const clsMap = {
      kw: 'tok-kw',
      table: 'tok-table',
      schema: 'tok-schema',
      alias: 'tok-alias',
      col: 'tok-col',
      fn: 'tok-fn',
      str: 'tok-str',
      num: 'tok-num',
      cmt: 'tok-cmt',
      op: 'tok-op',
      punct: 'tok-punct',
    };
    let cls = clsMap[t.kind] || '';
    if (matchedBrackets && matchedBrackets.has(i)) {
      cls = cls ? cls + ' tok-bracket-match' : 'tok-bracket-match';
    }
    const nav = isTokenNavigable(t);
    if (cls || nav) {
      parts.push(`<span${cls ? ` class="${cls}"` : ''}${nav ? ` data-ti="${i}"` : ''}>${esc(t.text)}</span>`);
    } else {
      parts.push(esc(t.text));
    }
  }
  // Trailing newline keeps final empty line height identical to textarea
  editorBackdrop.innerHTML = parts.join('') + '\n';
  syncEditorCaret();
  syncEditorScroll();
  if (ctrlKeyDown && lastMousePos) updateCtrlHover();
}

function syncEditorScroll() {
  editorBackdrop.scrollTop = editor.scrollTop;
  editorBackdrop.scrollLeft = editor.scrollLeft;
  editorGutter.scrollTop = editor.scrollTop;
  const activeLine = lineOfOffset(editorLineStarts, editor.selectionStart);
  editorActiveLine.style.top = (10 + activeLine * 21 - editor.scrollTop) + 'px';
}

function syncEditorCaret() {
  const caret = editor.selectionStart;
  const activeLine = lineOfOffset(editorLineStarts, caret);
  editorActiveLine.style.top = (10 + activeLine * 21 - editor.scrollTop) + 'px';

  // Find active statement line range for DataGrip-style left accent bar
  let stmtFromLine = -1, stmtToLine = -1;
  if (editorStmtRanges.length) {
    let hit = editorStmtRanges.find(s => caret >= s.from && caret <= s.to);
    if (!hit) {
      hit = [...editorStmtRanges].reverse().find(s => caret >= s.to) || editorStmtRanges.find(s => caret <= s.from) || editorStmtRanges[0];
    }
    if (hit) {
      stmtFromLine = lineOfOffset(editorLineStarts, hit.from);
      stmtToLine = lineOfOffset(editorLineStarts, Math.max(hit.from, hit.to - 1));
    }
  }

  const lineCount = editorLineStarts.length;
  let gHtml = '';
  for (let i = 0; i < lineCount; i++) {
    const cls = ['gline'];
    if (i === activeLine) cls.push('active');
    if (i >= stmtFromLine && i <= stmtToLine) cls.push('in-stmt');
    gHtml += `<div class="${cls.join(' ')}">${i + 1}</div>`;
  }
  editorGutter.innerHTML = gHtml;
  editorGutter.scrollTop = editor.scrollTop;

  // Update bracket highlight on caret move (cheap re-mark without full re-lex)
  updateBracketClasses();
}

function updateBracketClasses() {
  editorBackdrop.querySelectorAll('.tok-bracket-match').forEach(el => el.classList.remove('tok-bracket-match'));
  const matched = findMatchingBracket(editorTokens, editor.selectionStart);
  if (!matched) return;
  // Re-render only if brackets exist and changed (tiny cost since SQL scripts are short)
  const spans = editorBackdrop.childNodes;
  // Simple safe approach: only toggle via data-ti or quick re-highlight if needed
  for (const idx of matched) {
    const t = editorTokens[idx];
    if (!t) continue;
    // Fast lookup by finding span with matching offset when needed
    let curOff = 0;
    for (let n = 0; n < spans.length; n++) {
      const node = spans[n];
      const len = (node.textContent || '').length;
      if (curOff === t.start && node.nodeType === 1) {
        node.classList.add('tok-bracket-match');
        break;
      }
      curOff += len;
    }
  }
}

function isTokenNavigable(t) {
  if (!t || t.isCte) return false;
  if (t.kind === 'table' && t.refTable) return true;
  if (t.kind === 'alias' && t.refTable) return true;
  if (t.kind === 'col' && t.refTable) return true;
  return false;
}

function findNavigableTokenAt(offset) {
  if (offset < 0) return null;
  for (let i = 0; i < editorTokens.length; i++) {
    const t = editorTokens[i];
    if (offset >= t.start && offset < t.end) {
      return isTokenNavigable(t) ? { ...t, index: i } : null;
    }
    if (t.start > offset) break;
  }
  return null;
}

function getMeasureCtx() {
  if (!measureCanvasCtx) {
    measureCanvasCtx = document.createElement('canvas').getContext('2d');
  }
  const style = window.getComputedStyle(editor);
  measureCanvasCtx.font = `${style.fontSize} ${style.fontFamily}`;
  return measureCanvasCtx;
}

function expandTabsForMeasure(line) {
  // Match CSS tab-size: 2
  let out = '';
  let vis = 0;
  for (let i = 0; i < line.length; i++) {
    if (line[i] === '\t') {
      const pad = 2 - (vis % 2);
      out += ' '.repeat(pad);
      vis += pad;
    } else {
      out += line[i];
      vis++;
    }
  }
  return out;
}

function measureTextWidth(s) {
  return getMeasureCtx().measureText(expandTabsForMeasure(s)).width;
}

function offsetFromMousePoint(clientX, clientY) {
  const rect = editor.getBoundingClientRect();
  if (clientX < rect.left || clientX > rect.right - 14 || clientY < rect.top || clientY > rect.bottom - 14) {
    return -1;
  }
  const lineH = 21;
  const padTop = 10;
  const padLeft = 12;
  const relY = clientY - rect.top - padTop + editor.scrollTop;
  const relX = clientX - rect.left - padLeft + editor.scrollLeft;
  if (relY < 0 || relX < 0) return -1;

  const row = Math.floor(relY / lineH);
  if (row < 0 || row >= editorLineStarts.length) return -1;

  const sql = editor.value;
  const lineStart = editorLineStarts[row];
  const lineEnd = row + 1 < editorLineStarts.length ? editorLineStarts[row + 1] - 1 : sql.length;
  const lineText = sql.slice(lineStart, lineEnd);
  if (!lineText) return -1;

  const totalW = measureTextWidth(lineText);
  if (relX > totalW + 2) return -1;

  // Binary search exact character index (handles mixed ASCII + CJK Chinese accurately)
  let lo = 0, hi = lineText.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (measureTextWidth(lineText.slice(0, mid + 1)) <= relX) lo = mid + 1;
    else hi = mid;
  }
  return lineStart + lo;
}

function showEditorDocPop(tok, clientX, clientY) {
  if (!tok || !session) { hideEditorDocPop(); return; }
  const tu = (tok.refTableUpper || bareTableName(tok.refTable)).toUpperCase();
  const tMeta = schema && schema._tablesByUpper && schema._tablesByUpper[tu];
  const cols = schema && schema._colsUpper && schema._colsUpper[tu];

  let html = '';
  if (tok.kind === 'col') {
    const cu = stripIdentQuotes(tok.refCol || tok.text).toUpperCase();
    const colName = (schema && schema._colMapUpper && schema._colMapUpper[tu] && schema._colMapUpper[tu][cu]) || tok.refCol || stripIdentQuotes(tok.text);
    const colType = (schema && schema._colTypesUpper && schema._colTypesUpper[tu] && schema._colTypesUpper[tu][cu]) || '';
    const colKey = (schema && schema._colKeysUpper && schema._colKeysUpper[tu] && schema._colKeysUpper[tu][cu]) || '';
    const colCmt = (schema && schema._commentsUpper && schema._commentsUpper[tu] && schema._commentsUpper[tu][cu]) || '';
    const keyHtml = colKey ? `<span class="key-badge ${colKey === 'PK' ? 'pk' : (colKey === 'UK' ? 'uk' : 'idx')}">${colKey}</span>` : '';
    html = `
      <div class="editor-doc-head">
        <span class="ac-badge col">字段</span>
        <span class="editor-doc-name">${esc(colName)}</span>
        ${keyHtml}
        ${colType ? `<span class="editor-doc-type">${esc(colType)}</span>` : ''}
      </div>
      <div class="editor-doc-sub">表：${esc(tok.refTable)}${tMeta && tMeta.comment ? '（' + esc(tMeta.comment) + '）' : ''}</div>
      <div class="editor-doc-cmt">${colCmt ? esc(colCmt) : '<span class="muted">（无字段备注）</span>'}</div>
      <div class="editor-doc-hint">Ctrl+点击 定位到表结构中的该字段</div>
    `;
  } else if (tok.kind === 'alias') {
    const isView = tMeta && tMeta.type === 'VIEW';
    html = `
      <div class="editor-doc-head">
        <span class="ac-badge ${isView ? 'view' : 'table'}">别名</span>
        <span class="editor-doc-name">${esc(stripIdentQuotes(tok.text))} → ${esc(tok.refTable)}</span>
        ${cols ? `<span class="editor-doc-type">${cols.length} 列</span>` : ''}
      </div>
      ${tMeta && tMeta.comment ? `<div class="editor-doc-cmt">${esc(tMeta.comment)}</div>` : ''}
      <div class="editor-doc-hint">Ctrl+点击 查看表结构与索引</div>
    `;
  } else {
    const isView = tMeta && tMeta.type === 'VIEW';
    html = `
      <div class="editor-doc-head">
        <span class="ac-badge ${isView ? 'view' : 'table'}">${isView ? '视图' : '表'}</span>
        <span class="editor-doc-name">${esc(tok.refTable)}</span>
        ${cols ? `<span class="editor-doc-type">${cols.length} 列</span>` : ''}
      </div>
      <div class="editor-doc-cmt">${tMeta && tMeta.comment ? esc(tMeta.comment) : '<span class="muted">（无表备注）</span>'}</div>
      <div class="editor-doc-hint">Ctrl+点击 查看表结构、字段、索引与 DDL</div>
    `;
  }

  editorDocPop.innerHTML = html;
  editorDocPop.classList.add('show');
  const popW = editorDocPop.offsetWidth || 260;
  const popH = editorDocPop.offsetHeight || 100;
  let left = clientX + 12;
  let top = clientY + 18;
  if (left + popW > window.innerWidth - 10) left = Math.max(10, window.innerWidth - popW - 10);
  if (top + popH > window.innerHeight - 10) top = Math.max(10, clientY - popH - 12);
  editorDocPop.style.left = left + 'px';
  editorDocPop.style.top = top + 'px';
}

function hideEditorDocPop() {
  editorDocPop.classList.remove('show');
}

function clearCtrlHover() {
  if (hoveredTokIdx >= 0) {
    const prev = editorBackdrop.querySelector(`span[data-ti="${hoveredTokIdx}"]`);
    if (prev) prev.classList.remove('tok-ctrl-link');
    hoveredTokIdx = -1;
  }
  editor.classList.remove('ctrl-pointer');
  hideEditorDocPop();
}

function updateCtrlHover() {
  if (!ctrlKeyDown || !lastMousePos || !session) {
    clearCtrlHover();
    return;
  }
  const off = offsetFromMousePoint(lastMousePos.clientX, lastMousePos.clientY);
  const tok = findNavigableTokenAt(off);
  if (!tok) {
    clearCtrlHover();
    return;
  }
  if (hoveredTokIdx !== tok.index) {
    if (hoveredTokIdx >= 0) {
      const prev = editorBackdrop.querySelector(`span[data-ti="${hoveredTokIdx}"]`);
      if (prev) prev.classList.remove('tok-ctrl-link');
    }
    const cur = editorBackdrop.querySelector(`span[data-ti="${tok.index}"]`);
    if (cur) cur.classList.add('tok-ctrl-link');
    hoveredTokIdx = tok.index;
  }
  editor.classList.add('ctrl-pointer');
  showEditorDocPop(tok, lastMousePos.clientX, lastMousePos.clientY);
}

editor.addEventListener('mousemove', (e) => {
  lastMousePos = { clientX: e.clientX, clientY: e.clientY };
  ctrlKeyDown = e.ctrlKey;
  if (ctrlKeyDown) updateCtrlHover();
  else if (hoveredTokIdx >= 0) clearCtrlHover();
});

editor.addEventListener('mouseleave', () => {
  lastMousePos = null;
  clearCtrlHover();
});

editor.addEventListener('mousedown', (e) => {
  if (e.ctrlKey && e.button === 0 && session) {
    const off = offsetFromMousePoint(e.clientX, e.clientY);
    const tok = findNavigableTokenAt(off);
    if (tok && tok.refTable) {
      e.preventDefault();
      clearCtrlHover();
      if (tok.kind === 'col') {
        openTableDetail(tok.refTable, { focusColumn: tok.refCol || stripIdentQuotes(tok.text) });
      } else {
        openTableDetail(tok.refTable);
      }
      return;
    }
  }
  setTimeout(syncEditorCaret, 0);
});

editor.addEventListener('scroll', () => {
  syncEditorScroll();
  if (ctrlKeyDown && lastMousePos) updateCtrlHover();
});

editor.addEventListener('keyup', syncEditorCaret);
editor.addEventListener('click', syncEditorCaret);

window.addEventListener('keydown', (e) => {
  if (e.key === 'Control' && !ctrlKeyDown) {
    ctrlKeyDown = true;
    if (lastMousePos) updateCtrlHover();
  }
});
window.addEventListener('keyup', (e) => {
  if (e.key === 'Control') {
    ctrlKeyDown = false;
    clearCtrlHover();
  }
});
window.addEventListener('blur', () => {
  ctrlKeyDown = false;
  lastMousePos = null;
  clearCtrlHover();
});
