// Schema-aware SQL lexer and semantic token classifier (pure functions).

// ── DataGrip Semantic Highlighter & Ctrl+Click Navigation ──

const CORE_SQL_KEYWORDS = new Set([
  'SELECT', 'FROM', 'WHERE', 'AND', 'OR', 'NOT', 'IN', 'IS', 'NULL', 'AS', 'ON',
  'JOIN', 'INNER', 'LEFT', 'RIGHT', 'FULL', 'OUTER', 'CROSS', 'NATURAL', 'STRAIGHT_JOIN',
  'ORDER', 'GROUP', 'BY', 'HAVING', 'LIMIT', 'OFFSET', 'FETCH', 'FIRST', 'NEXT', 'ROWS', 'ONLY',
  'UNION', 'ALL', 'DISTINCT', 'INTERSECT', 'MINUS', 'EXCEPT',
  'CASE', 'WHEN', 'THEN', 'ELSE', 'END',
  'INSERT', 'INTO', 'VALUES', 'UPDATE', 'SET', 'DELETE', 'MERGE', 'USING', 'MATCHED', 'REPLACE',
  'WITH', 'RECURSIVE', 'OVER', 'PARTITION', 'WINDOW', 'RANGE', 'UNBOUNDED', 'PRECEDING', 'FOLLOWING',
  'EXISTS', 'BETWEEN', 'LIKE', 'ILIKE', 'RLIKE', 'REGEXP', 'ESCAPE', 'ANY', 'SOME', 'ASC', 'DESC',
  'NULLS', 'LAST', 'TRUE', 'FALSE', 'DUAL', 'ROWNUM', 'ROWID', 'SYSDATE', 'SYSTIMESTAMP',
  'CURRENT_DATE', 'CURRENT_TIME', 'CURRENT_TIMESTAMP',
  'CONNECT', 'START', 'PRIOR', 'NOCYCLE', 'SIBLINGS',
  'SHOW', 'TABLES', 'DATABASES', 'COLUMNS', 'DESCRIBE', 'EXPLAIN', 'ANALYZE', 'USE',
  'CREATE', 'ALTER', 'DROP', 'TRUNCATE', 'GRANT', 'REVOKE', 'RENAME', 'TABLE', 'VIEW',
  'COMMIT', 'ROLLBACK', 'SAVEPOINT', 'FOR', 'LOCK', 'FORCE', 'IGNORE', 'DIV', 'MOD', 'XOR',
]);

const SOFT_SQL_KEYWORDS = new Set([
  'DATE', 'TIME', 'TIMESTAMP', 'YEAR', 'MONTH', 'DAY', 'HOUR', 'MINUTE', 'SECOND',
  'INT', 'INTEGER', 'BIGINT', 'SMALLINT', 'TINYINT', 'DECIMAL', 'NUMERIC', 'NUMBER', 'FLOAT', 'DOUBLE',
  'CHAR', 'VARCHAR', 'VARCHAR2', 'NVARCHAR', 'NVARCHAR2', 'TEXT', 'CLOB', 'BLOB', 'BINARY', 'JSON', 'JSONB', 'BOOLEAN',
  'INDEX', 'PRIMARY', 'FOREIGN', 'KEY', 'UNIQUE', 'DEFAULT', 'CHECK', 'CONSTRAINT', 'REFERENCES',
  'COMMENT', 'STATUS', 'TYPE', 'VALUE', 'NAME', 'LEVEL', 'USER', 'DATA', 'RESULT', 'COUNT',
  'AUTO_INCREMENT', 'UNSIGNED', 'COLLATE', 'ENGINE', 'CHARSET',
  'PROCEDURE', 'FUNCTION', 'TRIGGER', 'PACKAGE', 'BODY', 'MATERIALIZED', 'REPLACE',
  'DECLARE', 'BEGIN', 'EXCEPTION', 'CURSOR', 'LOOP', 'WHILE', 'ELSIF', 'RETURN', 'RETURNS',
  'PRAGMA', 'RAISE', 'OTHERS', 'OUT', 'INOUT', 'BULK', 'COLLECT', 'FORALL', 'EXIT', 'CONTINUE',
  'OPEN', 'CLOSE', 'RECORD', 'SUBTYPE', 'LANGUAGE', 'BEFORE', 'AFTER', 'INSTEAD', 'EACH', 'ROW',
  'ENABLE', 'DISABLE', 'CASCADE', 'CONSTRAINTS', 'ADD', 'MODIFY', 'COLUMN', 'IMMEDIATE', 'EXECUTE',
]);

const SQL_FUNCTION_NAMES = new Set([
  'COUNT', 'SUM', 'AVG', 'MAX', 'MIN', 'COALESCE', 'NVL', 'NVL2', 'IFNULL', 'NULLIF', 'DECODE', 'IF',
  'TO_CHAR', 'TO_DATE', 'TO_NUMBER', 'TO_TIMESTAMP', 'TO_CLOB',
  'DATE_FORMAT', 'STR_TO_DATE', 'NOW', 'CURDATE', 'CURTIME', 'DATEDIFF', 'TIMESTAMPDIFF',
  'DATE_ADD', 'DATE_SUB', 'ADD_MONTHS', 'MONTHS_BETWEEN', 'LAST_DAY', 'TRUNC', 'EXTRACT',
  'SUBSTR', 'SUBSTRING', 'INSTR', 'LOCATE', 'POSITION', 'LENGTH', 'CHAR_LENGTH', 'OCTET_LENGTH',
  'CONCAT', 'CONCAT_WS', 'GROUP_CONCAT', 'LISTAGG', 'WM_CONCAT',
  'REPLACE', 'REGEXP_REPLACE', 'REGEXP_SUBSTR', 'REGEXP_LIKE', 'REGEXP_INSTR',
  'TRIM', 'LTRIM', 'RTRIM', 'UPPER', 'LOWER', 'INITCAP', 'LPAD', 'RPAD', 'LEFT', 'RIGHT', 'REVERSE',
  'ROUND', 'FLOOR', 'CEIL', 'CEILING', 'ABS', 'MOD', 'POWER', 'SQRT', 'SIGN', 'GREATEST', 'LEAST',
  'CAST', 'CONVERT', 'HEX', 'UNHEX', 'MD5', 'SHA1', 'SHA2', 'UUID', 'SLEEP', 'VERSION', 'DATABASE',
  'ROW_NUMBER', 'RANK', 'DENSE_RANK', 'NTILE', 'LAG', 'LEAD', 'FIRST_VALUE', 'LAST_VALUE',
  'JSON_EXTRACT', 'JSON_UNQUOTE', 'JSON_OBJECT', 'JSON_ARRAY', 'TIME', 'DATE', 'YEAR', 'MONTH', 'DAY',
]);

const CLAUSE_BREAK_FROM = new Set([
  'WHERE', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'OUTER', 'CROSS', 'FULL', 'NATURAL', 'STRAIGHT_JOIN',
  'GROUP', 'ORDER', 'HAVING', 'LIMIT', 'OFFSET', 'UNION', 'INTERSECT', 'MINUS', 'EXCEPT',
  'START', 'CONNECT', 'SET', 'VALUES', 'ON', 'FETCH', 'FOR', 'USING', 'WINDOW',
]);

const TABLE_INTRO_KW = new Set(['FROM', 'JOIN', 'STRAIGHT_JOIN', 'UPDATE', 'INTO', 'TABLE', 'DESC', 'DESCRIBE']);
const COL_PRECEDING_KW = new Set([
  'SELECT', 'DISTINCT', 'WHERE', 'AND', 'OR', 'NOT', 'ON', 'BY', 'HAVING', 'SET',
  'WHEN', 'THEN', 'ELSE', 'BETWEEN', 'CASE', 'OVER', 'IN', 'LIKE', 'ILIKE',
]);
const COL_FOLLOWING_KW = new Set(['AS', 'IN', 'NOT', 'IS', 'LIKE', 'ILIKE', 'BETWEEN', 'REGEXP', 'RLIKE', 'ASC', 'DESC', 'AND', 'OR']);

function lexSql(sql) {
  const mysql = isMysqlSession();
  const toks = [];
  const len = sql.length;
  let i = 0;

  while (i < len) {
    const start = i;
    const ch = sql[i];
    const next = sql[i + 1];

    // Whitespace
    if (/\s/.test(ch)) {
      while (i < len && /\s/.test(sql[i])) i++;
      toks.push({ lex: 'ws', kind: 'ws', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Line comments: -- (and # in MySQL)
    if ((ch === '-' && next === '-') || (mysql && ch === '#')) {
      while (i < len && sql[i] !== '\n') i++;
      toks.push({ lex: 'cmt', kind: 'cmt', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Block comment /* ... */
    if (ch === '/' && next === '*') {
      i += 2;
      while (i < len - 1 && !(sql[i] === '*' && sql[i + 1] === '/')) i++;
      i = (i < len - 1) ? i + 2 : len;
      toks.push({ lex: 'cmt', kind: 'cmt', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Single-quoted string
    if (ch === "'") {
      i++;
      while (i < len) {
        if (mysql && sql[i] === '\\' && i + 1 < len) { i += 2; continue; }
        if (sql[i] === "'" && sql[i + 1] === "'") { i += 2; continue; }
        if (sql[i] === "'") { i++; break; }
        i++;
      }
      toks.push({ lex: 'str', kind: 'str', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Double-quoted (string in MySQL, quoted identifier in Oracle)
    if (ch === '"') {
      i++;
      while (i < len) {
        if (mysql && sql[i] === '\\' && i + 1 < len) { i += 2; continue; }
        if (sql[i] === '"' && sql[i + 1] === '"') { i += 2; continue; }
        if (sql[i] === '"') { i++; break; }
        i++;
      }
      const lex = mysql ? 'str' : 'qident';
      toks.push({ lex, kind: mysql ? 'str' : 'ident', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Backtick identifier
    if (ch === '`') {
      i++;
      while (i < len) {
        if (sql[i] === '`' && sql[i + 1] === '`') { i += 2; continue; }
        if (sql[i] === '`') { i++; break; }
        i++;
      }
      toks.push({ lex: 'qident', kind: 'ident', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Number literal
    if (/[0-9]/.test(ch)) {
      i++;
      while (i < len && /[0-9]/.test(sql[i])) i++;
      if (sql[i] === '.' && i + 1 < len && /[0-9]/.test(sql[i + 1])) {
        i++;
        while (i < len && /[0-9]/.test(sql[i])) i++;
      }
      if ((sql[i] === 'e' || sql[i] === 'E') && i + 1 < len) {
        let j = i + 1;
        if (sql[j] === '+' || sql[j] === '-') j++;
        if (j < len && /[0-9]/.test(sql[j])) {
          i = j + 1;
          while (i < len && /[0-9]/.test(sql[i])) i++;
        }
      }
      toks.push({ lex: 'num', kind: 'num', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Identifier / Keyword
    if (/[A-Za-z_]/.test(ch)) {
      i++;
      while (i < len && /[\w$#]/.test(sql[i])) i++;
      toks.push({ lex: 'ident', kind: 'ident', start, end: i, text: sql.slice(start, i) });
      continue;
    }

    // Two-char operators
    const two = ch + (next || '');
    if (two === '<>' || two === '!=' || two === '<=' || two === '>=' || two === '||' || two === ':=') {
      i += 2;
      toks.push({ lex: 'op', kind: 'op', start, end: i, text: two });
      continue;
    }

    // Single-char punctuation / operators
    i++;
    if ('(),;.'.includes(ch)) {
      toks.push({ lex: 'punct', kind: 'punct', start, end: i, text: ch });
    } else if ('=<>+-*/%!~&|^@:'.includes(ch)) {
      toks.push({ lex: 'op', kind: 'op', start, end: i, text: ch });
    } else {
      toks.push({ lex: 'other', kind: 'other', start, end: i, text: ch });
    }
  }
  return toks;
}

function classifyStatementTokens(stmtToks) {
  const sig = [];
  for (let i = 0; i < stmtToks.length; i++) {
    const t = stmtToks[i];
    if (t.lex !== 'ws' && t.lex !== 'cmt') sig.push(t);
  }
  if (!sig.length) return;

  const isIdent = t => t && (t.lex === 'ident' || t.lex === 'qident');
  const bare = t => stripIdentQuotes(t.text);
  const upperOf = t => bare(t).toUpperCase();

  const cteNames = new Set();
  const stmtTables = [];           // UPPER table names in order
  const stmtExactTable = {};       // UPPER -> exact/qualified name for /api/table-detail
  const stmtAliases = {};          // ALIAS_UPPER -> TABLE_UPPER

  const registerTable = (tableUpper, exactName, aliasUpper) => {
    if (!tableUpper) return;
    if (!stmtTables.includes(tableUpper)) stmtTables.push(tableUpper);
    if (!stmtExactTable[tableUpper]) {
      const known = schema && schema._tablesByUpper && schema._tablesByUpper[tableUpper];
      stmtExactTable[tableUpper] = exactName || (known ? known.name : tableUpper);
    }
    stmtAliases[tableUpper] = tableUpper;
    if (aliasUpper) stmtAliases[aliasUpper] = tableUpper;
  };

  // Pass 1: Collect CTEs, FROM/JOIN/UPDATE/INTO tables & aliases
  let depth = 0;
  let inFromComma = false;
  let fromDepth = -1;

  for (let i = 0; i < sig.length; i++) {
    const t = sig[i];
    if (t.text === '(') { depth++; continue; }
    if (t.text === ')') {
      depth = Math.max(0, depth - 1);
      if (inFromComma && depth < fromDepth) inFromComma = false;
      continue;
    }

    const u = t.lex === 'ident' ? t.text.toUpperCase() : '';

    // WITH cte_name AS (
    if (u === 'WITH' && isIdent(sig[i + 1])) {
      let j = i + 1;
      if (sig[j].lex === 'ident' && sig[j].text.toUpperCase() === 'RECURSIVE') j++;
      if (isIdent(sig[j]) && sig[j + 1] && sig[j + 1].lex === 'ident' && sig[j + 1].text.toUpperCase() === 'AS' && sig[j + 2] && sig[j + 2].text === '(') {
        const cname = upperOf(sig[j]);
        cteNames.add(cname);
        sig[j].kind = 'table';
        sig[j].isCte = true;
      }
    }

    // End comma-FROM list when a new clause keyword appears at the same depth
    if (inFromComma && depth === fromDepth && u && CLAUSE_BREAK_FROM.has(u)) {
      inFromComma = false;
    }

    const triggerFrom = Boolean(u && TABLE_INTRO_KW.has(u));
    const triggerComma = inFromComma && depth === fromDepth && t.text === ',';
    if (!triggerFrom && !triggerComma) continue;

    // Avoid treating `ORDER BY col DESC` as `DESC table_name`
    if ((u === 'DESC') && i > 0 && sig[i - 1].text !== ';') {
      const prev = sig[i - 1];
      if (prev && (isIdent(prev) || prev.text === ')')) continue;
    }

    if (u === 'FROM') {
      inFromComma = true;
      fromDepth = depth;
    } else if (triggerFrom) {
      inFromComma = false;
    }

    let j = i + 1;
    if (j >= sig.length) continue;
    // Skip DUAL / subquery `(`
    if (sig[j].text === '(') continue;
    if (!isIdent(sig[j])) continue;
    if (sig[j].lex === 'ident' && sig[j].text.toUpperCase() === 'DUAL') continue;

    let tblTok = sig[j];
    let tblUpper = upperOf(tblTok);
    let exactRef = '';

    // Check schema.table
    if (sig[j + 1] && sig[j + 1].text === '.' && isIdent(sig[j + 2])) {
      sig[j].kind = 'schema';
      tblTok = sig[j + 2];
      tblUpper = upperOf(tblTok);
      exactRef = `${bare(sig[j])}.${bare(tblTok)}`;
      j = j + 2;
    } else {
      const known = schema && schema._tablesByUpper && schema._tablesByUpper[tblUpper];
      exactRef = known ? known.name : bare(tblTok);
    }

    tblTok.kind = 'table';
    tblTok.refTable = exactRef;
    tblTok.refTableUpper = tblUpper;
    if (cteNames.has(tblUpper)) tblTok.isCte = true;

    // Optional alias: [AS] alias
    let aliasUpper = '';
    let nextIdx = j + 1;
    if (sig[nextIdx] && sig[nextIdx].lex === 'ident' && sig[nextIdx].text.toUpperCase() === 'AS' && isIdent(sig[nextIdx + 1])) {
      const aTok = sig[nextIdx + 1];
      aliasUpper = upperOf(aTok);
      aTok.kind = 'alias';
      aTok.refTable = exactRef;
      aTok.refTableUpper = tblUpper;
      if (cteNames.has(tblUpper)) aTok.isCte = true;
      j = nextIdx + 1;
    } else if (isIdent(sig[nextIdx])) {
      const cand = upperOf(sig[nextIdx]);
      if (sig[nextIdx].lex === 'qident' || (!NOT_ALIAS.has(cand) && !CORE_SQL_KEYWORDS.has(cand))) {
        const aTok = sig[nextIdx];
        aliasUpper = cand;
        aTok.kind = 'alias';
        aTok.refTable = exactRef;
        aTok.refTableUpper = tblUpper;
        if (cteNames.has(tblUpper)) aTok.isCte = true;
        j = nextIdx;
      }
    }

    registerTable(tblUpper, exactRef, aliasUpper);
    i = j;
  }

  // Helper: find which statement table owns a column
  const resolveColInStmt = (colUpper) => {
    if (!schema || !schema._colMapUpper) return null;
    for (const tu of stmtTables) {
      const map = schema._colMapUpper[tu];
      if (map && map[colUpper]) {
        return { tableUpper: tu, refTable: stmtExactTable[tu], refCol: map[colUpper] };
      }
    }
    return null;
  };

  // Pass 2: Classify all remaining identifiers
  for (let i = 0; i < sig.length; i++) {
    const t = sig[i];
    if (t.kind !== 'ident') continue;

    const prev = sig[i - 1];
    const next = sig[i + 1];
    const u = upperOf(t);
    const unquoted = t.lex === 'ident';

    // After `.` -> qualified column (alias.col or table.col)
    if (prev && prev.text === '.') {
      const left = sig[i - 2];
      let targetUpper = '';
      let targetExact = '';
      if (left && isIdent(left)) {
        const lu = upperOf(left);
        if (stmtAliases[lu]) {
          targetUpper = stmtAliases[lu];
          targetExact = stmtExactTable[targetUpper] || targetUpper;
          if (left.kind === 'ident') {
            left.kind = (lu === targetUpper && schema && schema._tablesByUpper && schema._tablesByUpper[lu]) ? 'table' : 'alias';
            left.refTable = targetExact;
            left.refTableUpper = targetUpper;
          }
        } else if (schema && schema._tablesByUpper && schema._tablesByUpper[lu]) {
          targetUpper = lu;
          targetExact = schema._tablesByUpper[lu].name;
          if (left.kind === 'ident') {
            left.kind = 'table';
            left.refTable = targetExact;
            left.refTableUpper = targetUpper;
          }
        }
      }
      t.kind = 'col';
      if (targetUpper && !cteNames.has(targetUpper)) {
        t.refTable = targetExact;
        t.refTableUpper = targetUpper;
        const exactCol = schema && schema._colMapUpper && schema._colMapUpper[targetUpper] && schema._colMapUpper[targetUpper][u];
        t.refCol = exactCol || bare(t);
      }
      continue;
    }

    // Before `.` -> alias or table or schema
    if (next && next.text === '.') {
      if (stmtAliases[u]) {
        const tu = stmtAliases[u];
        t.kind = (u === tu && schema && schema._tablesByUpper && schema._tablesByUpper[u]) ? 'table' : 'alias';
        t.refTable = stmtExactTable[tu];
        t.refTableUpper = tu;
        if (cteNames.has(tu)) t.isCte = true;
        continue;
      }
      if (schema && schema._tablesByUpper && schema._tablesByUpper[u]) {
        t.kind = 'table';
        t.refTable = schema._tablesByUpper[u].name;
        t.refTableUpper = u;
        continue;
      }
      t.kind = 'alias';
      continue;
    }

    // Function call: NAME(
    if (unquoted && next && next.text === '(') {
      if (SQL_FUNCTION_NAMES.has(u)) {
        t.kind = 'fn';
        continue;
      }
      if (CORE_SQL_KEYWORDS.has(u)) {
        t.kind = 'kw';
        continue;
      }
      t.kind = 'fn';
      continue;
    }

    // Core SQL keyword
    if (unquoted && CORE_SQL_KEYWORDS.has(u)) {
      t.kind = 'kw';
      continue;
    }

    // Column matched against tables in THIS statement (takes priority over soft keywords like date/status/type!)
    const hit = resolveColInStmt(u);
    if (hit) {
      t.kind = 'col';
      if (!cteNames.has(hit.tableUpper)) {
        t.refTable = hit.refTable;
        t.refTableUpper = hit.tableUpper;
        t.refCol = hit.refCol;
      }
      continue;
    }

    // Soft keyword (e.g. VARCHAR, PRIMARY, COMMENT) when not a column of stmt tables
    if (unquoted && SOFT_SQL_KEYWORDS.has(u)) {
      t.kind = 'kw';
      continue;
    }

    // Known table/view name in current schema
    if (schema && schema._tablesByUpper && schema._tablesByUpper[u]) {
      t.kind = 'table';
      t.refTable = schema._tablesByUpper[u].name;
      t.refTableUpper = u;
      continue;
    }

    // Column alias after `AS`
    if (prev && prev.lex === 'ident' && prev.text.toUpperCase() === 'AS') {
      t.kind = 'alias';
      continue;
    }

    // Column in schema when user hasn't typed FROM yet
    if (!stmtTables.length && schema && schema._colToTables && schema._colToTables[u] && schema._colToTables[u].length) {
      const firstTbl = schema._colToTables[u][0];
      const tu = firstTbl.toUpperCase();
      t.kind = 'col';
      t.refTable = firstTbl;
      t.refTableUpper = tu;
      t.refCol = (schema._colMapUpper[tu] && schema._colMapUpper[tu][u]) || bare(t);
      continue;
    }

    // Heuristic column expression position (so columns on cross-schema / unloaded tables still get column color)
    const prevU = prev && prev.lex === 'ident' ? prev.text.toUpperCase() : '';
    const nextU = next && next.lex === 'ident' ? next.text.toUpperCase() : '';
    const looksLikeCol =
      (prev && (prev.lex === 'op' || prev.text === ',' || prev.text === '(' || COL_PRECEDING_KW.has(prevU))) ||
      (next && (next.lex === 'op' || next.text === ',' || next.text === ')' || COL_FOLLOWING_KW.has(nextU)));
    if (looksLikeCol) {
      t.kind = 'col';
      if (stmtTables.length === 1 && !cteNames.has(stmtTables[0])) {
        t.refTable = stmtExactTable[stmtTables[0]];
        t.refTableUpper = stmtTables[0];
        t.refCol = bare(t);
      }
    }
  }
}

function tokenizeSqlSemantic(sql) {
  const toks = lexSql(sql);
  // Split into per-statement slices by top-level ';'
  let startIdx = 0;
  for (let i = 0; i < toks.length; i++) {
    if (toks[i].lex === 'punct' && toks[i].text === ';') {
      classifyStatementTokens(toks.slice(startIdx, i));
      startIdx = i + 1;
    }
  }
  if (startIdx < toks.length) classifyStatementTokens(toks.slice(startIdx));
  return toks;
}

function computeLineStarts(sql) {
  const starts = [0];
  for (let i = 0; i < sql.length; i++) {
    if (sql[i] === '\n') starts.push(i + 1);
  }
  return starts;
}

function lineOfOffset(lineStarts, offset) {
  let lo = 0, hi = lineStarts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (lineStarts[mid] <= offset) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}
