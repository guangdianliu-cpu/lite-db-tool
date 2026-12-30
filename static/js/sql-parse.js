// SQL keyword lists, table-alias parsing and statement splitting.

// ── SQL helpers (aliases / statements) ─────────────────

const COMMON_SQL_KEYWORDS = [
  'SELECT', 'FROM', 'WHERE', 'AND', 'OR', 'NOT', 'IN', 'LIKE', 'BETWEEN', 'IS', 'NULL',
  'AS', 'ON', 'JOIN', 'INNER JOIN', 'LEFT JOIN', 'RIGHT JOIN', 'CROSS JOIN',
  'ORDER BY', 'GROUP BY', 'HAVING', 'UNION', 'UNION ALL',
  'INSERT', 'UPDATE', 'DELETE', 'SET', 'VALUES', 'INTO',
  'CASE', 'WHEN', 'THEN', 'ELSE', 'END', 'COALESCE',
  'DISTINCT', 'ALL', 'ANY', 'EXISTS', 'SOME',
  'ASC', 'DESC', 'COUNT', 'SUM', 'AVG', 'MAX', 'MIN', 'ROUND',
  'LENGTH', 'REPLACE', 'TRIM', 'UPPER', 'LOWER', 'LPAD', 'RPAD',
  'WITH', 'COMMIT', 'ROLLBACK',
];

const ORACLE_SQL_KEYWORDS = [
  ...COMMON_SQL_KEYWORDS,
  'FULL JOIN', 'INTERSECT', 'MINUS', 'MERGE',
  'DECODE', 'NVL', 'NVL2', 'TRUNC', 'TO_CHAR', 'TO_DATE', 'TO_NUMBER',
  'SUBSTR', 'INSTR', 'NULLS FIRST', 'NULLS LAST',
  'SYSDATE', 'SYSTIMESTAMP', 'ROWNUM', 'ROWID', 'DUAL',
  'CONNECT BY', 'START WITH', 'PRIOR',
];

const MYSQL_SQL_KEYWORDS = [
  ...COMMON_SQL_KEYWORDS,
  'LIMIT', 'OFFSET', 'SHOW TABLES', 'SHOW DATABASES', 'SHOW CREATE TABLE',
  'SHOW COLUMNS FROM', 'SHOW INDEX FROM', 'SHOW PROCESSLIST',
  'DESCRIBE', 'DESC', 'EXPLAIN',
  'IF', 'IFNULL', 'NULLIF', 'CONCAT', 'CONCAT_WS', 'GROUP_CONCAT',
  'SUBSTRING', 'LOCATE', 'CAST', 'CONVERT', 'DATE_FORMAT', 'STR_TO_DATE',
  'NOW', 'CURDATE', 'CURRENT_TIMESTAMP', 'DATEDIFF', 'TIMESTAMPDIFF', 'DATE_ADD', 'DATE_SUB',
  'REGEXP', 'RLIKE', 'STRAIGHT_JOIN',
];

const POSTGRES_SQL_KEYWORDS = [
  ...COMMON_SQL_KEYWORDS,
  'LIMIT', 'OFFSET', 'ILIKE', 'SIMILAR TO', 'RETURNING', 'EXPLAIN', 'EXPLAIN ANALYZE', 'SHOW',
  'FULL JOIN', 'INTERSECT', 'EXCEPT', 'LATERAL', 'NULLS FIRST', 'NULLS LAST',
  'NULLIF', 'CONCAT', 'CONCAT_WS', 'STRING_AGG', 'ARRAY_AGG', 'JSON_AGG', 'JSONB_AGG',
  'SUBSTRING', 'POSITION', 'CAST', 'TO_CHAR', 'TO_DATE', 'TO_TIMESTAMP', 'TO_NUMBER',
  'NOW', 'CURRENT_DATE', 'CURRENT_TIMESTAMP', 'DATE_TRUNC', 'EXTRACT', 'AGE', 'GENERATE_SERIES',
  'SERIAL', 'BIGSERIAL', 'JSONB', 'UUID', 'TEXT', 'BOOLEAN',
];

function isMysqlSession() {
  return Boolean(session && session.db_type === 'mysql');
}

function isPostgresSession() {
  return Boolean(session && session.db_type === 'postgres');
}

function activeSqlKeywords() {
  if (isMysqlSession()) return MYSQL_SQL_KEYWORDS;
  if (isPostgresSession()) return POSTGRES_SQL_KEYWORDS;
  return ORACLE_SQL_KEYWORDS;
}

const TABLE_CONTEXT = /\b(FROM|JOIN|INTO|UPDATE|TABLE|USING|VIEW|DESC|DESCRIBE)\s*$/i;
const NOT_ALIAS = new Set([
  'WHERE', 'ON', 'SET', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'OUTER', 'FULL', 'CROSS',
  'GROUP', 'ORDER', 'HAVING', 'START', 'CONNECT', 'UNION', 'MINUS', 'INTERSECT',
  'FETCH', 'OFFSET', 'LIMIT', 'AND', 'OR', 'USING', 'WHEN', 'THEN', 'ELSE', 'END', 'AS',
  'BY', 'INTO', 'VALUES', 'SELECT', 'FROM', 'WITH', 'PARTITION', 'RETURN',
  'RETURNING', 'LOOP', 'IF', 'BEGIN', 'DECLARE', 'FOR', 'LOCK', 'FORCE', 'IGNORE',
]);

function stripIdentQuotes(name) {
  return String(name || '').replace(/^[`"]+|[`"]+$/g, '');
}

function bareTableName(name) {
  if (!name) return '';
  const parts = String(name).split('.');
  return stripIdentQuotes(parts[parts.length - 1]).toUpperCase();
}

/** Parse FROM/JOIN aliases from full SQL: users u / `orders` AS o → { U: USERS, O: ORDERS, ... } */
function parseTableAliases(sql) {
  const map = {};
  if (!sql) return map;

  const add = (table, alias) => {
    const t = bareTableName(table);
    if (!t) return;
    map[t] = t;
    if (alias) {
      const a = stripIdentQuotes(alias).toUpperCase();
      if (a && !NOT_ALIAS.has(a)) map[a] = t;
    }
  };

  const ident = '(?:`[^`]+`|"[^"]+"|[A-Za-z_][\\w$#]*)';
  const re = new RegExp(`\\b(?:FROM|JOIN|UPDATE|INTO)\\s+(${ident}(?:\\.${ident})?)(?:\\s+(?:AS\\s+)?(${ident}))?`, 'gi');
  let m;
  while ((m = re.exec(sql))) add(m[1], m[2]);

  const reComma = new RegExp(`,\\s*(${ident}(?:\\.${ident})?)\\s+(?:AS\\s+)?(${ident})`, 'gi');
  while ((m = reComma.exec(sql))) {
    const a = stripIdentQuotes(m[2]).toUpperCase();
    if (a && !NOT_ALIAS.has(a)) add(m[1], m[2]);
  }
  return map;
}

function resolveTableRef(ref) {
  if (!ref) return null;
  const key = bareTableName(ref);
  const aliases = parseTableAliases(editor.value);
  if (aliases[key]) return aliases[key];
  return key;
}

/** 有选中 → 只执行选中；无选中 → 执行光标所在的一条语句（按 ; 分隔） */
function getExecutableSql() {
  const val = editor.value;
  const start = editor.selectionStart;
  const end = editor.selectionEnd;

  if (start !== end) {
    const selected = val.slice(start, end);
    const parts = splitSqlStatements(selected);
    if (parts.length > 1) {
      return { error: `选中的内容里有 ${parts.length} 条语句，一次只能执行一条：只选中一条，或者把光标放在要执行的语句里直接按 Ctrl+Enter。` };
    }
    const text = selected.trim().replace(/;+\s*$/, '');
    if (text) return { sql: text };
  }

  const stmts = splitSqlStatements(val);
  if (!stmts.length) return { sql: '' };

  const caret = start;
  let hit = stmts.find(s => caret >= s.from && caret <= s.to);
  if (!hit) {
    // caret on whitespace between statements → prefer previous, else next
    hit = [...stmts].reverse().find(s => caret >= s.to) || stmts.find(s => caret <= s.from) || stmts[0];
  }
  return { sql: hit.text.trim().replace(/;+\s*$/, '') };
}

function splitSqlStatements(sql) {
  const mysql = isMysqlSession();
  const result = [];
  let buf = '';
  let from = 0;
  let i = 0;
  let inSingle = false;
  let inDouble = false;
  let inBacktick = false;

  const push = (to) => {
    const text = buf.trim();
    if (text) result.push({ text, from, to });
    buf = '';
  };

  while (i < sql.length) {
    const ch = sql[i];
    const next = sql[i + 1];

    if (inSingle) {
      buf += ch;
      if (mysql && ch === '\\' && next !== undefined) { buf += next; i += 2; continue; }
      if (ch === "'" && next === "'") { buf += next; i += 2; continue; }
      if (ch === "'") inSingle = false;
      i++;
      continue;
    }
    if (inDouble) {
      buf += ch;
      if (mysql && ch === '\\' && next !== undefined) { buf += next; i += 2; continue; }
      if (ch === '"' && next === '"') { buf += next; i += 2; continue; }
      if (ch === '"') inDouble = false;
      i++;
      continue;
    }
    if (inBacktick) {
      buf += ch;
      if (ch === '`' && next === '`') { buf += next; i += 2; continue; }
      if (ch === '`') inBacktick = false;
      i++;
      continue;
    }

    if (ch === "'") { inSingle = true; buf += ch; i++; continue; }
    if (ch === '"') { inDouble = true; buf += ch; i++; continue; }
    if (ch === '`') { inBacktick = true; buf += ch; i++; continue; }

    // line comment -- (and # in MySQL)
    if ((ch === '-' && next === '-') || (mysql && ch === '#')) {
      while (i < sql.length && sql[i] !== '\n') { buf += sql[i]; i++; }
      continue;
    }
    // block comment /* */
    if (ch === '/' && next === '*') {
      buf += ch + next;
      i += 2;
      while (i < sql.length - 1 && !(sql[i] === '*' && sql[i + 1] === '/')) { buf += sql[i]; i++; }
      if (i < sql.length - 1) { buf += '*/'; i += 2; }
      continue;
    }

    if (ch === ';') {
      push(i + 1);
      from = i + 1;
      i++;
      continue;
    }

    if (!buf && /\s/.test(ch)) {
      from = i + 1;
      i++;
      continue;
    }

    buf += ch;
    i++;
  }
  if (buf.trim()) push(sql.length);
  return result;
}

function guessSqlTables(sql) {
  if (!sql) return [];
  const found = [];
  const ident = '(?:`[^`]+`|"[^"]+"|[A-Za-z_][\\w$#]*)';
  const re = new RegExp(`\\b(?:FROM|JOIN|UPDATE|INTO)\\s+(${ident}(?:\\.${ident})?)`, 'gi');
  let m;
  while ((m = re.exec(sql))) {
    const upper = bareTableName(m[1]);
    if (upper && !found.includes(upper)) found.push(upper);
  }
  return found;
}
