// Read-only routine / package / trigger source viewer.

// ── Routine / Object Source Code Viewer ────────────────

function renderSourceCodeHtml(code, errorLineSet) {
  if (!code) return '<div class="state center">（源码为空或当前账号无权查看源码）</div>';
  const normalized = String(code).replace(/\r\n?/g, '\n');
  const toks = tokenizeSqlSemantic(normalized);
  const clsMap = {
    kw: 'tok-kw', table: 'tok-table', schema: 'tok-schema', alias: 'tok-alias',
    col: 'tok-col', fn: 'tok-fn', str: 'tok-str', num: 'tok-num', cmt: 'tok-cmt',
    op: 'tok-op', punct: 'tok-punct',
  };
  const lineHtmls = [''];
  for (const t of toks) {
    const cls = clsMap[t.kind];
    const parts = t.text.split('\n');
    for (let p = 0; p < parts.length; p++) {
      if (p > 0) lineHtmls.push('');
      const chunk = parts[p];
      if (!chunk) continue;
      lineHtmls[lineHtmls.length - 1] += cls ? `<span class="${cls}">${esc(chunk)}</span>` : esc(chunk);
    }
  }
  let html = '<div class="src-code-wrap">';
  for (let i = 0; i < lineHtmls.length; i++) {
    const ln = i + 1;
    const isErr = errorLineSet && errorLineSet.has(ln);
    html += `<div class="src-line${isErr ? ' err-line' : ''}"><span class="src-ln">${ln}</span><span class="src-txt">${lineHtmls[i] || ' '}</span></div>`;
  }
  html += '</div>';
  return html;
}

async function openObjectSource(name, objType, oid = '', { force = false } = {}) {
  const n = String(name || '').trim();
  if (!n) return;
  if (!session && !(await ensureSession())) {
    toast('请先连接数据库');
    return;
  }
  currentTableDetail = null;
  selectedTableName = '';
  selectedObjectKey = `${objType}:${n.toUpperCase()}${oid ? ':' + oid : ''}`;
  const tag = objTagInfo(objType);
  $('tab-struct-label').textContent = `${tag.label} · ${n}`;
  $('tab-struct').hidden = false;
  setBottomTab('struct');
  renderTableList();

  const cacheKey = `${session.session_id}:${selectedObjectKey}`;
  if (!force && objectSourceCache[cacheKey]) {
    currentObjectSource = objectSourceCache[cacheKey];
    sourceSubTab = 'spec';
    renderObjectSource();
    return;
  }

  currentObjectSource = null;
  $('struct-tools').hidden = true;
  $('source-tools').hidden = true;
  $('struct-summary').hidden = true;
  $('src-errors').hidden = true;
  $('struct-subbar').hidden = true;
  $('struct-body').className = 'result-body plain';
  $('struct-body').innerHTML = `<div class="state"><span class="spinner"></span>正在读取 ${esc(tag.label)}「${esc(n)}」的源码…</div>`;

  const sid = session.session_id;
  try {
    const qs = new URLSearchParams({ name: n, obj_type: objType || '', oid: oid || '', session_id: sid });
    const data = await api('/api/object-source?' + qs.toString());
    if (!session || session.session_id !== sid) return;
    objectSourceCache[cacheKey] = data;
    currentObjectSource = data;
    sourceSubTab = 'spec';
    renderObjectSource();
  } catch (e) {
    if (e.code === 'session_changed') {
      setSession(e.data.session);
      loadSchema();
    }
    $('struct-body').className = 'result-body plain';
    $('struct-body').innerHTML = `<div class="state-box error"><div class="title">读取对象源码失败：${esc(e.message)}</div>${e.data && e.data.raw ? `<div class="raw">${esc(e.data.raw)}</div>` : ''}</div>`;
  }
}

function reloadCurrentObjectSource() {
  if (!currentObjectSource) return;
  const oid = selectedObjectKey.split(':')[2] || '';
  openObjectSource(currentObjectSource.name, currentObjectSource.type, oid, { force: true });
}

function renderObjectSource() {
  const d = currentObjectSource;
  if (!d) return;
  $('struct-tools').hidden = true;
  $('source-tools').hidden = bottomTab !== 'struct';

  const tag = objTagInfo(d.type);
  const invalid = d.status && d.status !== 'VALID';
  const summaryEl = $('struct-summary');
  summaryEl.hidden = false;
  const metaHtml = (d.meta || []).map(m => `<span class="struct-meta-item">${esc(m.label)}<b>${esc(m.value)}</b></span>`).join('');
  summaryEl.innerHTML = `
    <div class="struct-summary-top">
      <span class="obj-tag ${tag.cls}">${tag.short}</span>
      <span class="struct-tname">${esc(d.name)}</span>
      ${d.schema ? `<span class="struct-schema">(${esc(d.schema)})</span>` : ''}
      <span class="badge ${invalid ? 'invalid' : 'valid'}">${esc(d.status || 'VALID')}</span>
      ${d.comment ? `<span class="struct-tcmt">— ${esc(d.comment)}</span>` : ''}
    </div>
    ${metaHtml ? `<div class="struct-meta">${metaHtml}</div>` : ''}
  `;

  // Compilation errors box (Oracle USER_ERRORS)
  const errEl = $('src-errors');
  const errs = d.errors || [];
  if (errs.length) {
    errEl.hidden = false;
    errEl.innerHTML = `<div class="err-head">⚠ 编译错误 / 警告（${errs.length} 条）</div>` +
      errs.map(er => `<div class="err-item">[${er.scope === 'BODY' ? '包体' : '源码'} 第 ${er.line} 行 第 ${er.position} 列] ${esc(er.text)}</div>`).join('');
  } else {
    errEl.hidden = true;
  }

  // Sub-tabs
  const hasBody = Boolean(d.body_source);
  const hasArgs = Boolean(d.arguments && d.arguments.length);
  if (sourceSubTab === 'body' && !hasBody) sourceSubTab = 'spec';
  if (sourceSubTab === 'args' && !hasArgs) sourceSubTab = 'spec';

  $('struct-subbar').hidden = false;
  $('col-filter').hidden = true;
  $('btn-copy-cols').hidden = true;
  $('btn-copy-ddl').hidden = true;

  const specLabel = d.type === 'PACKAGE' ? '包头 (SPEC)' : '源码';
  let tabsHtml = `<button type="button" class="sub-tab${sourceSubTab === 'spec' ? ' active' : ''}" data-sub="spec" onclick="setStructSubTab('spec')">${specLabel}</button>`;
  if (hasBody) {
    tabsHtml += `<button type="button" class="sub-tab${sourceSubTab === 'body' ? ' active' : ''}" data-sub="body" onclick="setStructSubTab('body')">包体 (BODY)</button>`;
  }
  if (hasArgs) {
    tabsHtml += `<button type="button" class="sub-tab${sourceSubTab === 'args' ? ' active' : ''}" data-sub="args" onclick="setStructSubTab('args')">参数 (${d.arguments.length})</button>`;
  }
  $('struct-subtabs').innerHTML = tabsHtml;

  const body = $('struct-body');
  if (sourceSubTab === 'args') {
    let html = `<table class="struct-table"><thead><tr>
      <th style="width:44px;text-align:right">#</th>
      <th>参数名</th>
      <th>方向</th>
      <th>类型</th>
      <th>有默认值</th>
    </tr></thead><tbody>`;
    for (const a of d.arguments) {
      const dirCls = a.in_out === 'RETURN' ? 'uk' : (a.in_out.includes('OUT') ? 'pk' : 'idx');
      html += `<tr>
        <td class="muted" style="text-align:right">${a.pos}</td>
        <td class="mono" style="font-weight:600">${esc(a.name)}</td>
        <td><span class="key-badge ${dirCls}">${esc(a.in_out)}</span></td>
        <td class="mono">${esc(a.type)}</td>
        <td class="muted">${a.defaulted ? 'YES' : 'NO'}</td>
      </tr>`;
    }
    html += '</tbody></table>';
    body.className = 'result-body';
    body.innerHTML = html;
    return;
  }

  const scope = sourceSubTab === 'body' ? 'BODY' : 'SPEC';
  const code = sourceSubTab === 'body' ? d.body_source : d.source;
  const errLines = new Set(errs.filter(er => er.scope === scope).map(er => er.line));
  body.className = 'result-body';
  body.innerHTML = renderSourceCodeHtml(code, errLines);
}

async function copyCurrentSourceCode() {
  const d = currentObjectSource;
  if (!d) return;
  const code = (sourceSubTab === 'body' && d.body_source) ? d.body_source : d.source;
  if (code && await copyText(code)) {
    toast(`已复制 ${d.name} ${sourceSubTab === 'body' ? '包体' : '源码'}`);
  }
}

async function copyCurrentObjectName() {
  if (!currentObjectSource) return;
  if (await copyText(currentObjectSource.name)) toast(`已复制：${currentObjectSource.name}`);
}
