// Result grid interactions: copy, CSV export, column comment popover.

// ── Result interactions: copy, export, comments ────────

function cellValue(td) {
  if (!lastResult || !td || td.dataset.c === undefined) return null;
  const tr = td.closest('tr');
  const row = lastResult.rows[parseInt(tr.dataset.r, 10)];
  return row ? row[parseInt(td.dataset.c, 10)] : null;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  }
}

resultWrap.addEventListener('scroll', () => {
  if (!resultVState || resultVState.rafId) return;
  resultVState.rafId = requestAnimationFrame(() => {
    if (resultVState) {
      resultVState.rafId = 0;
      renderVirtualResultRows(false);
    }
  });
}, { passive: true });

resultWrap.addEventListener('click', (e) => {
  const tr = e.target.closest('tbody tr[data-r]');
  if (!tr) return;
  if (resultVState) resultVState.selectedRow = parseInt(tr.dataset.r, 10);
  resultWrap.querySelectorAll('tr.selected').forEach(x => x.classList.remove('selected'));
  tr.classList.add('selected');
});

resultWrap.addEventListener('dblclick', async (e) => {
  const td = e.target.closest('td[data-c]');
  if (!td) return;
  const v = cellValue(td);
  const text = v === null ? '' : String(v);
  if (await copyText(text)) {
    toast(v === null ? '已复制（NULL → 空）' : `已复制：${text.length > 40 ? text.slice(0, 40) + '…' : text}`);
  }
  window.getSelection && window.getSelection().removeAllRanges();
});

function tsvCell(v) {
  if (v === null || v === undefined) return '';
  const s = String(v);
  return /[\t\r\n"]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

async function copyPage() {
  if (!lastResult) return;
  const lines = [lastResult.columns.map(tsvCell).join('\t')];
  lastResult.rows.forEach(r => lines.push(r.map(tsvCell).join('\t')));
  if (await copyText(lines.join('\r\n'))) {
    toast(`已复制 ${lastResult.rows.length} 行（含表头），可以直接粘贴到 Excel`);
  }
}

async function exportCsv() {
  if (!lastSql || !session) return;
  const btn = $('btn-export');
  btn.disabled = true;
  btn.textContent = '导出中…';
  try {
    const res = await fetch('/api/export', {
      method: 'POST',
      headers: { 'X-Requested-With': APP_ID, 'Content-Type': 'application/json' },
      body: JSON.stringify({ sql: lastSql, session_id: session.session_id }),
    });
    if (!res.ok) {
      let detail = `导出失败（HTTP ${res.status}）`;
      try { detail = (await res.json()).detail || detail; } catch (_) { /* keep default */ }
      throw new Error(detail);
    }
    const blob = await res.blob();
    const disp = res.headers.get('Content-Disposition') || '';
    const m = disp.match(/filename="([^"]+)"/);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = m ? m[1] : 'query.csv';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    const rows = res.headers.get('X-Row-Count');
    toast(res.headers.get('X-Truncated') === '1'
      ? `已导出前 ${rows} 行（超过上限，后面的没导出）`
      : `已导出 ${rows} 行`, 3000);
  } catch (e) {
    toast('✗ ' + e.message, 4000);
  } finally {
    btn.disabled = false;
    btn.textContent = '导出 CSV';
  }
}

function findColComment(colName) {
  if (!schema || !schema._commentsUpper) return '';
  const col = stripIdentQuotes(colName).toUpperCase();
  const sql = lastSql || editor.value;
  const aliases = parseTableAliases(sql);
  const ordered = [...new Set([...guessSqlTables(sql), ...Object.values(aliases)])];

  for (const t of ordered) {
    const map = schema._commentsUpper[t];
    if (map && map[col]) return map[col];
  }
  for (const map of Object.values(schema._commentsUpper)) {
    if (map && map[col]) return map[col];
  }
  return '';
}

function showColCommentPop(th, idx) {
  clearTimeout(commentHideTimer);
  if (!lastResult) return;
  const colName = lastResult.columns[idx];
  const pop = $('col-comment-pop');
  const cmt = findColComment(colName);
  $('col-comment-title').textContent = colName;
  $('col-comment-type').textContent = (lastResult.types && lastResult.types[idx]) || '';
  $('col-comment-text').value = cmt || '（无备注）';

  const rect = th.getBoundingClientRect();
  pop.classList.add('show');
  const popW = pop.offsetWidth || 280;
  const popH = pop.offsetHeight || 140;
  let left = rect.left;
  let top = rect.bottom + 6;
  if (left + popW > window.innerWidth - 8) left = window.innerWidth - popW - 8;
  if (left < 8) left = 8;
  if (top + popH > window.innerHeight - 8) top = Math.max(8, rect.top - popH - 6);
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
}

function hideColCommentPop(delay = 120) {
  clearTimeout(commentHideTimer);
  commentHideTimer = setTimeout(() => {
    $('col-comment-pop').classList.remove('show');
  }, delay);
}

resultWrap.addEventListener('mouseover', (e) => {
  const th = e.target.closest('th[data-idx]');
  if (!th || !resultWrap.contains(th)) return;
  showColCommentPop(th, parseInt(th.dataset.idx, 10));
});

resultWrap.addEventListener('mouseout', (e) => {
  const th = e.target.closest('th[data-idx]');
  if (!th || !resultWrap.contains(th)) return;
  const related = e.relatedTarget;
  if (related && (th.contains(related) || $('col-comment-pop').contains(related))) return;
  hideColCommentPop();
});

$('col-comment-pop').addEventListener('mouseenter', () => clearTimeout(commentHideTimer));
$('col-comment-pop').addEventListener('mouseleave', () => hideColCommentPop());
