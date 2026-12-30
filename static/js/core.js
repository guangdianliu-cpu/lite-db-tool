// Global state, DOM handles, small utilities and the api() fetch wrapper.

const $ = id => document.getElementById(id);
const APP_ID = 'oracledb-tool';
const LS = {
  sql: APP_ID + '.sql',
  tabs: APP_ID + '.sqlTabs',
  activeTabId: APP_ID + '.activeTabId',
  execHistory: APP_ID + '.execHistory',
  editorHeight: APP_ID + '.editorHeight',
  pageSize: APP_ID + '.pageSize',
  lastConn: APP_ID + '.lastConn',
  sidebarCollapsed: APP_ID + '.sidebarCollapsed',
};

const EXEC_HISTORY_LIMIT = 100;

let schema = null;
let schemaLoading = false;
let schemaCache = {};        // targetKey -> indexed schema (instant DB switching)
let session = null;          // { session_id, db_type, name, host, port, sid, database, user }
let resultVState = null;     // virtualized result table state
const RESULT_ROW_HEIGHT = 28;
const RESULT_OVERSCAN = 15;
let serverInfo = null;
let formDbType = 'oracle';
let sidebarTab = 'conn';     // 'conn' | 'tables' | 'history'
let sidebarCollapsed = false;
let tableTypeFilter = 'ALL'; // 'ALL' | 'TABLE' | 'VIEW'
let bottomTab = 'result';    // 'result' | 'struct'
let structSubTab = 'columns';// 'columns' | 'indexes' | 'ddl'
let selectedTableName = '';
let selectedObjectKey = '';  // e.g. 'TABLE:orders' or 'PROCEDURE:ATEST'
let currentTableDetail = null;
let currentObjectSource = null;
let sourceSubTab = 'spec';   // 'spec' | 'body' | 'args'
let tableDetailCache = {};   // tableName -> detail payload (cleared on session change / refresh)
let objectSourceCache = {};  // key -> source payload
let sqlTabs = [];            // [{ id, title, sql, cursorStart, cursorEnd, scrollTop, connTarget }]
let activeSqlTabId = '';
let tabSessions = {};        // targetKey -> live backend session object (instant per-tab switching)
let tabResults = {};         // tabId -> { kind, data, sql, state }
let execHistory = [];        // [{ id, ts, db_type, connName, sql, status, summary, elapsed_ms }]
let historyCache = [];
let connecting = false;
let running = null;          // { requestId, startedAt, timer }
let lastSql = '';
let lastResult = null;
let currentPage = 1;
let currentPageSize = 100;
let commentHideTimer = null;
let suppressAutocomplete = false;

const editor = $('sql-editor');
const editorBox = $('editor-box');
const editorGutter = $('editor-gutter');
const editorBackdrop = $('editor-backdrop');
const editorActiveLine = $('editor-active-line');
const editorDocPop = $('editor-doc-pop');
const autocomplete = $('autocomplete');
const resultWrap = $('result-wrap');
const resultMsg = $('result-msg');
const mainEl = $('main');

// ── Small utilities ────────────────────────────────────

function lsGet(key) {
  try { return localStorage.getItem(key); } catch (_) { return null; }
}
function lsSet(key, value) {
  try {
    if (value === null || value === undefined) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch (_) { /* private mode etc.: just don't persist */ }
}

function esc(s) {
  if (s === null || s === undefined) return '';
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

let toastTimer = null;
function toast(msg, ms = 2200) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), ms);
}

let bannerKind = '';
function showBanner(msg, cls, kind) {
  const el = $('banner');
  bannerKind = msg ? (kind || '') : '';
  if (!msg) { el.hidden = true; return; }
  el.className = 'banner ' + (cls || 'warn');
  el.textContent = msg;
  el.hidden = false;
}

function fmtElapsed(ms) {
  if (ms < 1000) return Math.max(1, Math.round(ms)) + ' 毫秒';
  return (ms / 1000).toFixed(ms < 10000 ? 2 : 1) + ' 秒';
}

class ApiError extends Error {
  constructor(message, code, data, status) {
    super(message);
    this.code = code || '';
    this.data = data || {};
    this.status = status || 0;
  }
}

function offlineMessage() {
  const dir = serverInfo && serverInfo.base_dir ? serverInfo.base_dir + '\\start.bat' : '工具目录下的 start.bat';
  return `连不上本地服务（可能已停止）。双击 ${dir} 重新启动后刷新页面。`;
}

async function api(path, { method = 'GET', body } = {}) {
  const init = { method, headers: { 'X-Requested-With': APP_ID } };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (_) {
    showBanner(offlineMessage(), 'error', 'offline');
    throw new ApiError(offlineMessage(), 'offline');
  }
  if (bannerKind === 'offline') showBanner(null);
  let data = null;
  try { data = await res.json(); } catch (_) { /* non-JSON error page */ }
  if (!res.ok) {
    const detail = data && typeof data.detail === 'string' ? data.detail : `请求失败（HTTP ${res.status}）`;
    throw new ApiError(detail, data && data.code, data, res.status);
  }
  return data;
}
