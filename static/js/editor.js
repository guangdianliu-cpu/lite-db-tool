// Editor key bindings, autosave and SQL formatting commands.

// ── Editor ─────────────────────────────────────────────

/** Ctrl+/ — DataGrip toggle line comments on current line or selected lines */
function toggleLineComments() {
  hideAC();
  const val = editor.value;
  const selStart = editor.selectionStart;
  const selEnd = editor.selectionEnd;
  const lineStart = val.lastIndexOf('\n', selStart - 1) + 1;
  const endProbe = (selEnd > selStart && val[selEnd - 1] === '\n') ? selEnd - 1 : selEnd;
  const nextNl = val.indexOf('\n', endProbe);
  const lineEnd = nextNl < 0 ? val.length : nextNl;
  const block = val.slice(lineStart, lineEnd);
  const lines = block.split('\n');
  const allCommented = lines.every(l => !l.trim() || /^\s*--/.test(l));
  const hadSelection = selStart !== selEnd;
  const updated = lines.map(l => {
    if (!l.trim()) return l;
    if (allCommented) return l.replace(/^(\s*)--\s?/, '$1');
    return '-- ' + l;
  }).join('\n');
  replaceEditorRange(lineStart, lineEnd, updated);
  if (hadSelection) {
    editor.setSelectionRange(lineStart, lineStart + updated.length);
  } else {
    const delta = updated.length - block.length;
    const nextPos = Math.max(lineStart, Math.min(lineStart + updated.length, selStart + delta));
    editor.setSelectionRange(nextPos, nextPos);
  }
  syncEditorCaret();
}

/** Ctrl+D — DataGrip duplicate current line or selection */
function duplicateLineOrSelection() {
  hideAC();
  const val = editor.value;
  const start = editor.selectionStart;
  const end = editor.selectionEnd;
  if (start !== end) {
    const sel = val.slice(start, end);
    replaceEditorRange(end, end, sel);
    editor.setSelectionRange(end, end + sel.length);
    syncEditorCaret();
    return;
  }
  const lineStart = val.lastIndexOf('\n', start - 1) + 1;
  const nl = val.indexOf('\n', start);
  const lineEnd = nl < 0 ? val.length : nl;
  const line = val.slice(lineStart, lineEnd);
  const col = start - lineStart;
  replaceEditorRange(lineEnd, lineEnd, '\n' + line);
  const newCaret = lineEnd + 1 + col;
  editor.setSelectionRange(newCaret, newCaret);
  syncEditorCaret();
}

editor.addEventListener('keydown', e => {
  if (e.ctrlKey && e.key === 'Enter') {
    e.preventDefault();
    hideAC();
    executeSql(1);
    return;
  }
  if (e.key === 'F4' && !e.ctrlKey && !e.altKey && !e.shiftKey) {
    e.preventDefault();
    hideAC();
    inspectTableFromEditor();
    return;
  }
  // Ctrl+Alt+T: New SQL query tab
  if (e.ctrlKey && e.altKey && !e.shiftKey && (e.key === 't' || e.key === 'T' || e.code === 'KeyT')) {
    e.preventDefault();
    addSqlTab();
    return;
  }
  // DataGrip: Ctrl+B Go to Declaration (Table / Column)
  if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.key === 'b' || e.key === 'B' || e.code === 'KeyB')) {
    e.preventDefault();
    hideAC();
    inspectTableFromEditor();
    return;
  }
  // DataGrip: Ctrl+/ Toggle Line Comment
  if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.key === '/' || e.code === 'Slash')) {
    e.preventDefault();
    toggleLineComments();
    return;
  }
  // DataGrip: Ctrl+D Duplicate Line / Selection
  if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.key === 'd' || e.key === 'D' || e.code === 'KeyD')) {
    e.preventDefault();
    duplicateLineOrSelection();
    return;
  }
  if (e.ctrlKey && e.key === ' ') {
    e.preventDefault();
    showAutocomplete(true);
    return;
  }
  // DataGrip: Join Lines
  if (e.ctrlKey && e.shiftKey && (e.key === 'J' || e.key === 'j' || e.code === 'KeyJ')) {
    e.preventDefault();
    joinSqlLines();
    return;
  }
  // DataGrip: Reformat Code
  if (e.ctrlKey && e.altKey && (e.code === 'KeyL' || e.key === 'l' || e.key === 'L')) {
    e.preventDefault();
    formatSqlLines();
    return;
  }
  if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.key === 'l' || e.key === 'L' || e.code === 'KeyL')) {
    e.preventDefault();
    clearEditor();
    return;
  }

  if (autocomplete.classList.contains('show')) {
    if (e.key === 'ArrowDown') { e.preventDefault(); moveAC(1); return; }
    if (e.key === 'ArrowUp') { e.preventDefault(); moveAC(-1); return; }
    if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); selectAC(); return; }
    if (e.key === 'Escape') { hideAC(); return; }
  }

  if (e.key === 'Tab' && !e.ctrlKey && !e.altKey && !e.shiftKey) {
    e.preventDefault();
    replaceEditorRange(editor.selectionStart, editor.selectionEnd, '  ');
  }
});

let saveTimer = null;
function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSqlTabs, 300);
}
window.addEventListener('pagehide', saveSqlTabs);

editor.addEventListener('input', () => {
  scheduleSave();
  syncEditorHighlight();
  if (suppressAutocomplete) return;
  const pos = editor.selectionStart;
  const before = editor.value.substring(0, pos);

  // alias. / table. → column hints
  const dotMatch = before.match(/(`[^`]+`|[A-Za-z_][\w$#]*)\.$/);
  if (dotMatch) {
    const table = resolveTableRef(dotMatch[1]);
    if (schema && table && schema._colsUpper && schema._colsUpper[table]) {
      showAutocompleteInternal({
        type: 'column',
        table,
        prefix: '',
        replaceLen: 0,
      });
      return;
    }
  }

  const ctx = getCursorContext();
  if (ctx && (ctx.prefix.length >= 1 || ctx.type === 'column')) {
    showAutocompleteInternal(ctx);
  } else if (autocomplete.classList.contains('show')) {
    hideAC();
  }
});

editor.addEventListener('blur', () => {
  // Delay so mousedown on AC can fire first
  setTimeout(() => {
    if (!autocomplete.contains(document.activeElement)) hideAC();
  }, 150);
});

/** Replace a range through the browser's edit stack, so Ctrl+Z can undo it. */
function replaceEditorRange(from, to, text) {
  if (from === to && !text) return;
  suppressAutocomplete = true;
  editor.focus();
  editor.setSelectionRange(from, to);
  let ok = false;
  try {
    ok = text ? document.execCommand('insertText', false, text) : document.execCommand('delete');
  } catch (_) {
    ok = false;
  }
  if (!ok) {
    editor.setRangeText(text, from, to, 'end');
    scheduleSave();
  }
  suppressAutocomplete = false;
  syncEditorHighlight();
}

function clearEditor() {
  hideAC();
  if (!editor.value) { editor.focus(); return; }
  replaceEditorRange(0, editor.value.length, '');
  toast('已清空，按 Ctrl+Z 可以恢复');
}

/** Ctrl+Shift+J — join selection (or current + next line) into one line */
function joinSqlLines() {
  hideAC();
  const val = editor.value;
  let from = editor.selectionStart;
  let to = editor.selectionEnd;

  if (from === to) {
    const lineStart = val.lastIndexOf('\n', from - 1) + 1;
    const nl = val.indexOf('\n', from);
    if (nl < 0) return;
    const nextEnd = val.indexOf('\n', nl + 1);
    from = lineStart;
    to = nextEnd < 0 ? val.length : nextEnd;
  }

  const cleaned = val.slice(from, to).replace(/\s*\n\s*/g, ' ').replace(/[ \t]{2,}/g, ' ');
  replaceEditorRange(from, to, cleaned);
}

/** Ctrl+Alt+L — format SQL onto multiple lines (DataGrip-style light format) */
function formatSqlLines() {
  hideAC();
  const val = editor.value;
  let from = editor.selectionStart;
  let to = editor.selectionEnd;
  if (from === to) {
    from = 0;
    to = val.length;
  }
  const raw = val.slice(from, to);
  if (!raw.trim()) return;
  const formatted = formatSql(raw);
  if (formatted !== raw) replaceEditorRange(from, to, formatted);
}

function formatSql(sql) {
  // Strings and comments stay verbatim. A line comment keeps its line break (__NL__):
  // joining lines would otherwise swallow the code after it into the comment.
  const strings = [];
  const tokenRe = isMysqlSession()
    ? /'(?:\\.|[^'\\]|'')*'|"(?:\\.|[^"\\]|"")*"|`(?:[^`]|``)*`|\/\*[\s\S]*?\*\/|(?:--|#)[^\n]*/g
    : /'(?:[^']|'')*'|"(?:[^"]|"")*"|`(?:[^`]|``)*`|\/\*[\s\S]*?\*\/|--[^\n]*/g;
  let s = String(sql).replace(tokenRe, (m) => {
    strings.push(m);
    const token = `__STR${strings.length - 1}__`;
    return (m.startsWith('--') || m.startsWith('#')) ? ` ${token} __NL__ ` : token;
  });

  s = s.replace(/\s+/g, ' ').trim();
  if (!s) return sql;

  const breakBefore = [
    'UNION ALL', 'LEFT OUTER JOIN', 'RIGHT OUTER JOIN', 'FULL OUTER JOIN',
    'LEFT JOIN', 'RIGHT JOIN', 'INNER JOIN', 'FULL JOIN', 'CROSS JOIN',
    'GROUP BY', 'ORDER BY', 'PARTITION BY', 'START WITH', 'CONNECT BY',
    'UNION', 'INTERSECT', 'MINUS',
    'SELECT', 'FROM', 'WHERE', 'HAVING', 'JOIN', 'SET', 'VALUES', 'INTO',
    'LIMIT', 'OFFSET',
    'WITH', 'MERGE', 'WHEN', 'ELSE', 'END',
  ];
  for (const kw of breakBefore) {
    const parts = kw.split(' ').map(p => p.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
    const re = new RegExp('\\s+(' + parts + ')\\b', 'gi');
    s = s.replace(re, '\n$1');
  }

  // AND / OR on own lines
  s = s.replace(/\s+\b(AND|OR)\b\s+/gi, '\n$1 ');

  // ON after JOIN
  s = s.replace(/\s+\b(ON)\b\s+/gi, '\n  $1 ');

  // Commas between SELECT and FROM → newline (paren-depth aware)
  s = breakSelectCommas(s);

  const lines = s.split(/\n|__NL__/).map(l => l.trim()).filter(l => l.length);
  const out = [];
  for (const line of lines) {
    const u = line.toUpperCase();
    if (line.startsWith('__IND__')) {
      const rest = line.slice('__IND__'.length).trim();
      if (rest) out.push('  ' + rest);
    } else if (/^(AND|OR)\b/.test(u) || /^ON\b/.test(u)) {
      out.push('  ' + line);
    } else if (/^WHEN\b/.test(u) || /^ELSE\b/.test(u)) {
      out.push('  ' + line);
    } else {
      out.push(line);
    }
  }

  s = out.join('\n');
  s = s.replace(/__STR(\d+)__/g, (_, i) => strings[Number(i)]);
  return s;
}

function breakSelectCommas(sql) {
  const parts = [];
  let buf = '';
  let depth = 0;
  let inSelectList = false;

  const tokens = sql.split(/(\n)/);
  const text = tokens.join('');
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '(') depth++;
    if (ch === ')') depth = Math.max(0, depth - 1);

    const rest = text.slice(i);
    if (depth === 0 && /^(SELECT)\b/i.test(rest)) {
      inSelectList = true;
    }
    if (depth === 0 && /^(FROM|WHERE|GROUP|ORDER|HAVING|UNION|INTERSECT|MINUS|CONNECT|START)\b/i.test(rest)) {
      inSelectList = false;
    }

    if (ch === ',' && depth === 0 && inSelectList) {
      buf += ',';
      parts.push(buf);
      buf = '';
      // skip following spaces
      while (text[i + 1] === ' ') i++;
      continue;
    }
    buf += ch;
  }
  if (buf) parts.push(buf);

  // Rejoin: first chunk keeps SELECT ..., subsequent chunks start on a new line marked for indent
  if (parts.length <= 1) return sql;
  return parts.map((p, idx) => {
    p = p.trim();
    if (idx === 0) return p;
    return '\n__IND__' + p;
  }).join('');
}
