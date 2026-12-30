"""ToolError plus friendly Chinese hints for common Oracle / MySQL / PostgreSQL errors."""

from __future__ import annotations

import re
from typing import Any

from dbtool.drivers import psycopg, pymysql


class ToolError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "error", **extra: Any):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra


_ERROR_HINTS = {
    # 连接
    "ORA-01017": "用户名或密码错误",
    "ORA-28000": "账号已被锁定，请联系 DBA 解锁",
    "ORA-28001": "密码已过期，需要先修改密码",
    "ORA-12505": "SID 不对：监听器上没有这个 SID（本工具按 SID 连接，不是服务名）",
    "ORA-12514": "服务名不存在：监听器上没有这个服务",
    "ORA-12541": "连不上数据库监听：主机或端口不对，或者监听没有启动",
    "ORA-12543": "目标主机不可达：检查网络 / VPN",
    "ORA-12545": "找不到主机：主机名或 IP 写错了",
    "ORA-12170": "连接超时：检查网络 / VPN，以及主机和端口",
    "ORA-12535": "连接超时：检查网络 / VPN，以及主机和端口",
    "ORA-12537": "连接被关闭：可能被防火墙拦截，或者数据库拒绝了连接",
    "ORA-12516": "数据库连接数已满，稍后再试",
    "ORA-12519": "数据库连接数已满，稍后再试",
    "ORA-12520": "数据库连接数已满，稍后再试",
    "ORA-01034": "数据库没有启动",
    "ORA-01033": "数据库正在启动或关闭，稍后再试",
    "ORA-03113": "和数据库的连接断开了，请重新执行",
    "ORA-03114": "和数据库的连接断开了，请重新连接",
    "ORA-03135": "和数据库的连接断开了，请重新连接",
    "DPI-1080": "和数据库的连接断开了，请重新连接",
    "DPY-4011": "和数据库的连接断开了，请重新执行",
    "DPY-6005": "连不上数据库：检查网络 / VPN，以及主机和端口",
    "DPI-1047": "找不到 Oracle Instant Client（lib\\instantclient_19_29 缺失或损坏）",
    "DPY-3010": "Instant Client 没有加载成功，当前模式连不了这个版本的数据库（11g 必须用 Instant Client）",
    "ORA-24457": "连接都在忙（可能有慢查询在跑），稍后再试，或者先取消正在执行的查询",
    "DPY-4005": "连接都在忙（可能有慢查询在跑），稍后再试，或者先取消正在执行的查询",
    # 执行
    "ORA-01013": "已取消执行",
    "ORA-00942": "表或视图不存在，或者当前用户没有权限（别的用户的表要写成 用户名.表名）",
    "ORA-00904": "字段名不存在：检查列名拼写，以及表别名是否写对",
    "ORA-00918": "列名不明确：多表查询时给同名列加上表别名前缀",
    "ORA-00933": "SQL 没有正确结束：检查是否有多余的关键字、逗号或分号",
    "ORA-00936": "缺少表达式：检查 SELECT 列表或 WHERE 条件是否写完整",
    "ORA-00907": "缺少右括号：检查括号是否成对",
    "ORA-00923": "缺少 FROM 关键字：检查 SELECT 列表里的逗号和引号",
    "ORA-00911": "无效字符：一次只能执行一条语句，检查是否混入了分号或中文标点",
    "ORA-00900": "无效的 SQL 语句",
    "ORA-00905": "缺少关键字：检查语法",
    "ORA-00979": "不是 GROUP BY 表达式：SELECT 里的非聚合列都要写进 GROUP BY",
    "ORA-00937": "不是单组分组函数：用了聚合函数时，其他列要写进 GROUP BY",
    "ORA-00932": "数据类型不一致：比较或运算的两边类型不同",
    "ORA-01722": "无效数字：把非数字的字符串当成数字比较或转换了",
    "ORA-01861": "日期格式不匹配：用 TO_DATE('2026-10-23', 'YYYY-MM-DD') 写明格式",
    "ORA-01843": "无效的月份：日期格式不匹配，用 TO_DATE(…, 'YYYY-MM-DD') 写明格式",
    "ORA-01830": "日期格式不匹配：字符串比格式长，用 TO_DATE 写明完整格式",
    "ORA-01840": "日期值不够长：检查日期字符串和格式",
    "ORA-01858": "日期里有非数字字符：检查日期字符串和格式",
    "ORA-01438": "数值超出字段精度",
    "ORA-12899": "值太长，超出字段长度",
    "ORA-01400": "不能插入空值：有必填字段没有给值",
    "ORA-00001": "违反唯一约束：已存在相同主键 / 唯一键的数据",
    "ORA-02291": "违反外键约束：引用的父记录不存在",
    "ORA-02292": "违反外键约束：还有子记录引用这条数据",
    "ORA-01031": "权限不足",
    "ORA-00054": "资源正忙：数据被其他会话锁住了，稍后再试",
    "ORA-01427": "子查询返回了多行：把 = 换成 IN，或者让子查询只返回一行",
    "ORA-01476": "除数为零",
    "ORA-01652": "临时表空间不足：查询太大，加条件缩小范围",
    "ORA-01555": "快照过旧：查询时间太长，缩小范围后重试",
    "ORA-06550": "PL/SQL 编译错误：检查语法",
}

_ERROR_CODE = re.compile(r"\b(ORA|DPY|DPI)-(\d{4,5})\b")

_MYSQL_ERROR_HINTS = {
    # 连接
    1045: "用户名或密码错误，或者当前 IP 没有访问权限",
    1044: "当前用户没有访问这个数据库的权限",
    1049: "数据库不存在：检查数据库名称拼写",
    1040: "数据库连接数已满，稍后再试",
    1130: "当前主机（IP）不被允许连接这台 MySQL，请联系 DBA 授权",
    2003: "连不上 MySQL：检查网络 / VPN，以及主机和端口",
    2005: "找不到主机：主机名或 IP 写错了",
    2006: "和 MySQL 的连接断开了，请重新执行",
    2013: "执行期间和 MySQL 的连接断开了，请重新执行",
    2026: "SSL 连接失败：检查服务器是否要求 SSL",
    3159: "服务器要求安全传输（SSL），当前连接未启用 SSL",
    # 执行
    1317: "已取消执行",
    1146: "表不存在：检查表名拼写、大小写，或是否需要写成 库名.表名",
    1054: "字段名不存在：检查列名拼写，以及表别名是否写对",
    1052: "列名不明确：多表查询时给同名列加上表别名前缀",
    1064: "SQL 语法错误：检查关键字、逗号、引号或是否多写了分号",
    1142: "权限不足：当前账号没有执行该操作的权限",
    1062: "违反唯一约束：已存在相同主键 / 唯一键的数据",
    1048: "不能插入空值：有必填字段没有给值",
    1406: "值太长，超出字段长度",
    1264: "数值超出字段范围",
    1292: "数据格式不正确（如日期或数字格式不匹配）",
    1451: "违反外键约束：还有子记录引用这条数据",
    1452: "违反外键约束：引用的父记录不存在",
    1205: "等待锁超时：数据被其他会话锁住了，稍后再试",
    1213: "发生死锁，请重新执行",
    1242: "子查询返回了多行：把 = 换成 IN，或者让子查询只返回一行",
    1055: "不是 GROUP BY 表达式（only_full_group_by）：SELECT 里的非聚合列要写进 GROUP BY",
    1060: "结果中有重复列名，请给重复列起不同的别名",
    1248: "派生表（子查询）必须指定别名，例如 FROM (...) AS t",
}


_PG_ERROR_HINTS = {
    "28P01": "用户名或密码错误",
    "28000": "认证失败：检查用户名、密码或 pg_hba.conf 访问权限",
    "3D000": "数据库不存在：检查数据库名称拼写",
    "53300": "数据库连接数已满，稍后再试",
    "57014": "已取消执行",
    "42P01": "表或视图不存在：检查表名拼写、大小写，或是否需要加 schema 前缀（如 public.表名）",
    "42703": "字段名不存在：检查列名拼写，以及表别名是否写对",
    "42702": "列名不明确：多表查询时给同名列加上表别名前缀",
    "42601": "SQL 语法错误：检查关键字、逗号、引号或是否多写了分号",
    "42501": "权限不足：当前账号没有执行该操作的权限",
    "23505": "违反唯一约束：已存在相同主键 / 唯一键的数据",
    "23502": "不能插入空值：有必填字段没有给值",
    "23503": "违反外键约束：引用的父记录不存在或仍有子记录引用",
    "22001": "值太长，超出字段长度",
    "22003": "数值超出字段范围",
    "22P02": "数据格式不正确（如数字、日期或 UUID 格式不匹配）",
    "22012": "除数为零",
    "42803": "不是 GROUP BY 表达式：SELECT 里的非聚合列要写进 GROUP BY",
    "42883": "函数或操作符不存在：检查参数类型是否需要显式转换",
    "55P03": "资源正忙：数据被其他会话锁住了，稍后再试",
    "40P01": "发生死锁，请重新执行",
    "21000": "子查询返回了多行：把 = 换成 IN，或者让子查询只返回一行",
}


def is_pg_error(exc: Exception) -> bool:
    return psycopg is not None and isinstance(exc, psycopg.Error)


def parse_pg_error(exc: Exception) -> tuple[str, str, str, str]:
    """Return (message, code, raw, db_code) for a PostgreSQL exception."""
    raw = str(exc).strip() or exc.__class__.__name__
    sqlstate = getattr(exc, "sqlstate", None) or ""
    db_code = f"PG-{sqlstate}" if sqlstate else ""
    if sqlstate == "57014":
        return "已取消执行", "cancelled", raw, db_code
    hint = _PG_ERROR_HINTS.get(sqlstate, "")
    if not hint:
        low = raw.lower()
        if "timeout expired" in low or "timed out" in low:
            hint = "连接超时：检查网络 / VPN，以及主机和端口"
        elif "could not translate host name" in low or "name or service not known" in low:
            hint = "找不到主机：主机名或 IP 写错了"
        elif "connection refused" in low or "could not connect" in low:
            hint = "连不上 PostgreSQL：检查网络 / VPN，以及主机和端口"
        elif "password authentication failed" in low:
            hint = "用户名或密码错误"
        elif "does not exist" in low and "database" in low:
            hint = "数据库不存在：检查数据库名称拼写"
    first_line = raw.splitlines()[0]
    return hint or first_line, "db_error", raw, db_code


def db_error(exc: Exception, db_type: str = "oracle") -> ToolError:
    """Chinese hint for common Oracle / MySQL / PostgreSQL errors; original text stays available."""
    raw = str(exc).strip() or exc.__class__.__name__
    if db_type == "postgres" or is_pg_error(exc):
        msg, code, raw_msg, db_code = parse_pg_error(exc)
        return ToolError(msg, code=code, raw=raw_msg, ora=db_code)

    is_mysql = db_type == "mysql" or (pymysql is not None and isinstance(exc, pymysql.MySQLError))
    if is_mysql:
        errno = exc.args[0] if getattr(exc, "args", None) and isinstance(exc.args[0], int) else None
        code = f"MYSQL-{errno}" if errno is not None else ""
        if errno == 1317:
            return ToolError("已取消执行", code="cancelled", raw=raw, ora=code)
        hint = _MYSQL_ERROR_HINTS.get(errno, "") if errno is not None else ""
        if errno == 2003 and "timed out" in raw.lower():
            hint = "连接超时：检查网络 / VPN，以及主机和端口"
        first_line = raw.splitlines()[0]
        return ToolError(hint or first_line, code="db_error", raw=raw, ora=code)

    m = _ERROR_CODE.search(raw)
    code = f"{m.group(1)}-{m.group(2)}" if m else ""
    if code == "ORA-01013":
        return ToolError("已取消执行", code="cancelled", raw=raw, ora=code)
    hint = _ERROR_HINTS.get(code, "")
    first_line = raw.splitlines()[0]
    return ToolError(hint or first_line, code="db_error", raw=raw, ora=code)
