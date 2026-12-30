# DB Tool (Oracle & MySQL & PostgreSQL)

超轻量、零外网依赖的本地网页版 **Oracle / MySQL / PostgreSQL** SQL 客户端，主打 **DataGrip 级查询体验 + 极低内存占用**。

- **三引擎支持**：支持 **Oracle（SID 模式，可配 Instant Client 兼容 11g 等老库）**、**MySQL（含 5.6+，基于 PyMySQL）** 与 **PostgreSQL（基于 psycopg 3）**。
- **零 JVM / 零 Electron / 零前端构建**：后端基于轻量 FastAPI，前端纯原生单页 HTML/JS（零外网 CDN，内网/离线秒开）。
- 默认地址：<http://127.0.0.1:8912/>

---

## 界面预览

### DataGrip 风格语义着色 + `Ctrl` 悬停中文备注 + 多标签查询
![SQL 编辑器与 Ctrl 悬停中文备注预览](docs/screenshot-editor.png)

### 表结构浏览 + `Ctrl+点击` 精准跳转高亮字段 / 索引 / DDL
![表结构浏览器与字段跳转定位预览](docs/screenshot-structure.png)

---

## 我只是想查个库 , 工具运行却要2G内存？ 我受够这些繁文缛节了 ！

日常查库写 SQL 并不需要为了看几张表常驻 1–2 GB 的 Java / Electron 客户端，也不必在 Oracle、MySQL、PostgreSQL 之间来回切工具。以下为 Windows 本机实测与核心体验对比：

| 工具 | 内存占用（实测 / 典型） | 支持数据库 | 授权 / 平台 | 编辑器体验与定位 |
|---|---|---|---|---|
| **DB Tool（本项目）** | 后端 **~57 MB 私有（~86 MB RSS）** + 浏览器 1 标签页 **~30–45 MB** ≈ **90–130 MB**（关网页后台仅 ~57–86 MB） | **Oracle（含 11g）+ MySQL + PostgreSQL** | **MIT 开源免费** · 跨平台 Web | 语义分色（关键字/表名/字段名/别名）、`Ctrl` 悬停中文备注、`Ctrl+点击` 精准跳字段、多标签/历史、亿级大表流式分页 |
| **PL/SQL Developer**（原生 Win32） | 空载 **60–100 MB**，多窗口查表 **120–300 MB** | **仅 Oracle**（不支持 MySQL / PG） | **商业付费** · 仅 Windows | 同样轻量、PL/SQL 存储过程调试强；但仅限 Oracle、UI 偏传统、需手动配本地 Oracle Client / TNS、无现代语义分色与 `Ctrl` 中文备注悬停 |
| **DBeaver Community**（Java / Eclipse） | 空载 **500–700 MB**，连库查表常驻 **800 MB – 1.5 GB**（约 **8–12×**） | 多数据库（Oracle / MySQL / PG 等） | Apache 2.0 免费 · 跨平台 | DBA 全家桶（ER 图/数据迁移等），但偏重、仅词法高亮（表名和字段名同色）、编辑器悬停不显示中文备注 |
| **DataGrip**（JetBrains / IntelliJ） | 空载 **700 MB – 1.2 GB**，缓存索引与多查询 **1.2 GB – 2.5 GB**（约 **12–20×**） | 多数据库（Oracle / MySQL / PG 等） | **商业付费**（非商用免费版禁止公司使用） | 行业体验标杆，但内存占用高、企业/工作场景需付费授权 |

> 如果你需要重度存储过程调试（PL/SQL Developer）或 ER 图、多库迁移等全套 DBA 功能（DBeaver / DataGrip），直接用专业套件更合适；如果你核心诉求是**免费开源、秒开低内存、同时查 Oracle / MySQL / PostgreSQL、且拥有接近 DataGrip 的语义着色与中文备注跳转体验**，本工具刚好填补空缺。

---

## 核心特性

### 1. DataGrip 风格多标签 SQL 编辑器
- **多查询标签页**：顶部支持新建多个 SQL 标签页（`Ctrl+Alt+T` 或点 `＋`）、双击重命名、独立保存各自 SQL 与光标位置，刷新浏览器不丢。
- **基于真实库表结构的语义着色**（非普通词法高亮）：自动区分 **关键字**、**表名/视图名**、**字段名**、**表别名**、**函数名**、**字符串**、**数字**、**注释**；附带行号栏、当前行微高亮、当前可执行语句蓝条标识及括号配对高亮。
- **`Ctrl` 悬停预览 & `Ctrl+点击` 精准跳转**：
  - 按住 `Ctrl` 悬停表名 / 别名 / 字段名，即时变蓝下划线并弹出 Quick-Doc 浮窗（显示所属表、数据类型、`PK/UK/IDX` 标记及中文备注）。
  - `Ctrl+点击`（或光标悬停后按 `Ctrl+B` / `F4`）：点表名直接打开表结构；点字段名（无论带别名还是无别名）直接打开表结构并自动滚动高亮该字段行。
- **上下文感知智能补全**：在 `SELECT` / `WHERE` / `ON` / `ORDER BY` / `GROUP BY` 位置优先补全当前语句涉及表的字段，输入 `别名.` 自动提示字段，候选列表同步展示数据类型与中文备注。
- **本地 SQL 执行历史**：左侧「历史」页签自动记录最近 100 条 SQL 执行（含库类型、连接名、耗时、行数/报错状态），仅保存在本机浏览器 `localStorage`，支持按关键词搜索、一键新标签打开 / 追加 / 复制。

### 2. 表结构与对象源码浏览器（Oracle / MySQL / PostgreSQL 通用）
- 左侧「表结构」面板支持按**名称或备注**实时检索、按 `全部 / 表 / 视图 / 程序` 过滤（支持表、视图、物化视图、存储过程、函数、程序包、触发器）。
- 点击表/视图在底部并列打开「表结构」页签（不覆盖「查询结果」），完整展示：
  - **表基本信息**：表备注、估算行数、存储引擎 / 表空间、数据与索引大小、排序规则、创建/更新/统计时间。
  - **字段列表**：完整数据类型、主键/唯一/索引标记（`PK` / `UK` / `IDX`）、可空、默认值、额外属性及完整备注，支持按名称/备注过滤与一键复制字段清单（TSV）。
  - **索引列表**：主键 / 唯一 / 普通 / 全文 / 位图索引，按顺序展示索引字段（含前缀长度、`DESC` 与表达式索引）、基数/状态。
  - **建表 DDL**：MySQL 自动获取 `SHOW CREATE TABLE`、Oracle 自动获取 `DBMS_METADATA.GET_DDL`、PostgreSQL 自动组装完整建表语句 + `COMMENT` + 索引 DDL，一键复制。
  - **快捷操作**：一键「▶ 前 100 行」预览、一键「生成 SELECT」展开字段写入编辑器。
- 点击**存储过程 / 函数 / 程序包 / 触发器**可只读查看带行号和语法高亮的完整源码、参数列表（`IN`/`OUT`/`RETURN`）、Oracle `PACKAGE` 包头/包体切换，以及 `INVALID` 对象的 `USER_ERRORS` 编译报错行高亮。

### 3. 连接管理与大表安全保护
- **粘贴 JDBC URL 自动解析**：在主机框粘贴 `jdbc:mysql://...`、`jdbc:postgresql://...` 或 `jdbc:oracle:thin:@...` 自动切换数据库类型并填好主机、端口与库名/SID。
- **密码防坑提示**：密码框支持眼睛明文切换，粘贴时前后多带空格会即时预警；已保存连接点击即连，密码仅保存在本地服务端的 `connections.json`，页面接口不返回明文密码。
- **亿级大表不卡死**：
  - MySQL 采用 `sql_select_limit` + `SSCursor` 流式分页，`SELECT COUNT(*)` 增加 3 秒超时自动中断（避免 MySQL 5.6 派生表物化卡死），显式超大 `LIMIT` 未读完流直接 `KILL QUERY` 释放不撑爆内存。
  - PostgreSQL 采用命名服务端游标（`ServerCursor`）按需拉取，`SELECT COUNT(*)` 在 Savepoint 内配 `SET LOCAL statement_timeout = 3000` 保护。
- **执行安全防护**：
  - 支持执行 DDL（`CREATE` / `ALTER` / `DROP` / `TRUNCATE` / `RENAME` / `GRANT` / `REVOKE` / `COMMENT`），执行前强制弹出带当前连接名的二次确认（`DROP` / `TRUNCATE` 等高危操作特别警示），执行成功后自动刷新表结构列表与缓存；禁止 MySQL `USE` 切库（避免污染连接池）。
  - 支持按连接勾选**「只读模式」**：开启后拦截所有写操作与 DDL，保护线上/重要库防误改。
  - 不带 `WHERE` 的 `UPDATE` / `DELETE` 执行前强制二次确认（防注释绕过）。
  - 支持执行中一键取消（Oracle `cancel()` / MySQL `KILL QUERY` / PostgreSQL `cancel()`）。
  - 常见 ORA / MySQL / PostgreSQL 错误码自带中文排查提示，同时保留原始报错文本。
- **结果导出**：双击单元格复制；「复制本页」为 TSV 可直接粘贴到 Excel；「导出 CSV」带 UTF-8 BOM 防中文乱码（最多 20 万行）。

---

## 快速开始

### 1. 安装依赖

需要 Python 3.10+：

```bash
pip install -r requirements.txt
```

> 三个数据库驱动相互独立解耦：如只用其中一种库，缺少另外两种驱动时不影响其他库正常使用。

### 2. Oracle 11g 兼容（可选）

- 连接 **Oracle 12c 及以上**、**MySQL** 或 **PostgreSQL** 时，无需额外配置即可直接运行。
- 连接 **Oracle 11g** 需要厚模式驱动：下载对应平台的 [Oracle Instant Client Basic 19](https://www.oracle.com/database/technologies/instant-client/downloads.html)，解压到项目目录下的 `lib/instantclient_19_29/`（Windows 包含 `oci.dll`，macOS / Linux 包含对应共享库）。

### 3. 启动 / 停止

#### Windows

| 想做什么 | 怎么做 |
|---|---|
| 启动并打开页面（后台无窗口） | 双击 `start.bat`（若已在运行则直接打开浏览器） |
| 停止服务 | 双击 `stop.bat` 或运行 `python run.py --stop` |
| 开启开机自启 | 双击 `autostart_install.bat`（计划任务 `OracleDBTool`，登录后 10 秒无窗口后台启动） |
| 取消开机自启 | 双击 `autostart_uninstall.bat` |
| 查看运行与自启状态 | `powershell -ExecutionPolicy Bypass -File autostart.ps1 -Status` |

#### macOS / Linux

```bash
# 前台启动并自动打开浏览器（默认 http://127.0.0.1:8912/）
python3 run.py

# 后台常驻启动（不打开浏览器，可指定端口）
nohup python3 run.py --no-browser --port 8912 >/dev/null 2>&1 &

# 停止正在运行的服务
python3 run.py --stop
```

运行日志保存在 `logs/oracledb-tool.log`，仅记录启停与错误，不记录 SQL、账号和密码。

---

## 常用快捷键

| 快捷键 | 功能 |
|---|---|
| `Ctrl + Enter` | 执行光标所在语句（有选区则只执行选中部分） |
| `Ctrl + 点击` | 点击表名/别名打开表结构；点击字段名直接定位并高亮该字段 |
| `Ctrl + B` / `F4` | 跳转到光标所在表或字段的结构定义 |
| `Ctrl + Space` | 触发智能补全（表名 / 字段名 / 关键字，含类型与中文备注） |
| `Ctrl + Alt + T` | 新建 SQL 查询标签页（双击标签页标题可重命名） |
| `Ctrl + /` | 切换当前行或选中多行的 `-- ` 注释 |
| `Ctrl + D` | 复制当前行或选中内容 |
| `Ctrl + Alt + L` | 格式化 SQL |
| `Ctrl + Shift + J` | 合并为一行 |
| `Ctrl + L` | 清空当前标签页编辑器（支持 `Ctrl + Z` 撤销） |
| 双击单元格 / 字段名 | 复制内容到剪贴板 |

---

## 项目结构

```text
.
├── app.py                  # FastAPI 应用装配：中间件、错误处理、静态文件、/api/shutdown
├── run.py                  # 跨平台启动器（单实例检测、端口重试、日志轮转、远程停止）
├── dbtool/                 # 后端包
│   ├── config.py           #   路径与可调参数（连接池、超时、缓存、导出上限）
│   ├── drivers.py          #   可选驱动加载：Oracle Instant Client / PyMySQL / psycopg
│   ├── errors.py           #   ToolError 与 Oracle/MySQL/PG 常见错误中文提示
│   ├── models.py           #   请求模型
│   ├── history.py          #   已保存连接（connections.json）
│   ├── pools.py            #   底层连接建立与定时等待连接池（Oracle / MySQL / PostgreSQL）
│   ├── sessions.py         #   热连接池 LRU 缓存、当前会话、Schema 缓存与运行中查询登记
│   ├── sqlutil.py          #   SQL 分类、单元格格式化等通用工具
│   ├── routes.py           #   /api/* 路由：校验参数后分发到各数据库后端
│   └── backends/           #   oracle.py / mysql.py / postgres.py：元数据、源码、执行、导出
├── static/                 # 零构建单页前端（无打包，按顺序加载的普通 <script>）
│   ├── index.html          #   页面骨架
│   ├── css/app.css         #   样式
│   └── js/                 #   core → sql-parse → connection → sql-tabs → table-browser → object-source
│                           #   → execute → result-actions → sql-lexer → editor-highlight → autocomplete → editor → main
├── start.bat / stop.bat    # Windows 一键后台启停脚本
├── autostart*.bat / .ps1   # Windows 计划任务开机自启脚本
├── docs/                   # README 脱敏演示截图
└── requirements.txt        # Python 依赖
```

---

## 安全说明

- 本地服务仅绑定 `127.0.0.1` 并校验 `TrustedHost` 与自定义请求头（防 CSRF / DNS 重绑定）。
- 已保存连接存储在本地 `connections.json`（已写入 `.gitignore`），**请勿将 `connections.json` 提交或分享给他人**。
- SQL 执行历史与标签页内容仅存储在当前浏览器的 `localStorage`，不会写入服务端日志或仓库。
- 写操作（`INSERT` / `UPDATE` / `DELETE`）执行后立即提交，请在测试或确认无误后执行。

## License

[MIT](LICENSE)
