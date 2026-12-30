"""Oracle DB Tool launcher.

    pythonw run.py               后台运行（无窗口），启动后打开浏览器；已在运行则只打开浏览器
    pythonw run.py --no-browser  开机自启用：只启动服务
    python run.py --stop         停止正在运行的服务
    python run.py --port 8913    换端口

日志：logs/oracledb-tool.log（不记录 SQL、账号和密码）。
Only stdlib imports at module level, so a broken dependency still ends up in the log
instead of vanishing with pythonw's missing console.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from types import ModuleType

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "oracledb-tool.log")
HOST = "127.0.0.1"
DEFAULT_PORT = 8912
APP_ID = "oracledb-tool"
PORT_RETRIES = 6
PORT_RETRY_DELAY_S = 5

log = logging.getLogger("oracledb_tool")

# Plain opener: a system proxy must never see requests to 127.0.0.1.
_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class _LogWriter:
    """Stands in for stdout/stderr under pythonw, which has neither."""

    def __init__(self, level: int) -> None:
        self.level = level
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                log.log(self.level, line.rstrip())
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def setup_logging() -> bool:
    """Always log to the file; also to the console when there is one."""
    os.makedirs(LOG_DIR, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    has_console = sys.stdout is not None and sys.stderr is not None
    if has_console:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(fmt)
        root.addHandler(console)
    else:
        logging.raiseExceptions = False  # nowhere to print logging's own errors
        sys.stdout = _LogWriter(logging.INFO)
        sys.stderr = _LogWriter(logging.ERROR)
    return has_console


def probe(port: int) -> str:
    """'free', 'ours', 'ours-old' (version without /api/status) or 'other'."""
    try:
        with socket.create_connection((HOST, port), timeout=1):
            pass
    except OSError:
        return "free"
    try:
        with _http.open(f"http://{HOST}:{port}/api/status", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return "ours" if data.get("app") == APP_ID else "other"
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            try:
                with _http.open(f"http://{HOST}:{port}/", timeout=3) as resp:
                    if b"Oracle DB Tool" in resp.read():
                        return "ours-old"
            except Exception:  # noqa: BLE001
                pass
        return "other"
    except Exception:  # noqa: BLE001
        return "other"


def port_owner(port: int) -> str:
    """Best effort '（PID 123 xxx.exe）' for a busy port; '' if unknown."""
    if os.name != "nt":
        return ""
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
            timeout=10, creationflags=no_window,
        ).stdout
        pid = ""
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3] == "LISTENING":
                pid = parts[4]
                break
        if not pid:
            return ""
        image = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
            text=True, timeout=10, creationflags=no_window,
        ).stdout.strip().split(",")[0].strip('"')
        return f"（PID {pid} {image}）"
    except Exception:  # noqa: BLE001
        return ""


def stop(port: int) -> int:
    state = probe(port)
    if state == "free":
        log.info("没有在运行（端口 %s 空闲）", port)
        return 0
    if state != "ours":
        log.error("端口 %s 上不是新版 Oracle DB Tool%s，请手动关闭它", port, port_owner(port))
        return 1
    req = urllib.request.Request(
        f"http://{HOST}:{port}/api/shutdown", method="POST", headers={"X-Requested-With": APP_ID}
    )
    try:
        _http.open(req, timeout=5).close()
    except Exception as exc:  # noqa: BLE001
        log.error("停止失败：%s", exc)
        return 1
    for _ in range(50):
        if probe(port) == "free":
            log.info("停止命令：服务已停止，端口 %s 已释放", port)
            return 0
        time.sleep(0.2)
    log.error("停止请求已发送，但端口 %s 仍被占用", port)
    return 1


def _when_started(server, url: str, open_browser: bool) -> None:
    for _ in range(300):
        if server.started:
            log.info("已启动：%s", url)
            if open_browser:
                webbrowser.open(url)
            return
        if server.should_exit:
            return
        time.sleep(0.1)


def main(argv: list[str] | None = None, app_module: ModuleType | None = None) -> int:
    parser = argparse.ArgumentParser(description="Oracle DB Tool 启动器")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口，默认 8912")
    parser.add_argument("--no-browser", action="store_true", help="启动后不打开浏览器（开机自启用）")
    parser.add_argument("--stop", action="store_true", help="停止正在运行的服务")
    args = parser.parse_args(argv)

    has_console = setup_logging()
    url = f"http://{HOST}:{args.port}/"
    if args.stop:
        return stop(args.port)

    for attempt in range(1, PORT_RETRIES + 1):
        state = probe(args.port)
        if state in ("ours", "ours-old"):
            log.info("已经在运行%s：%s", "（旧版本，需关掉旧窗口才能升级）" if state == "ours-old" else "", url)
            if not args.no_browser:
                webbrowser.open(url)
            return 0
        if state == "free":
            break
        if attempt == PORT_RETRIES:
            log.error(
                "启动失败：端口 %s 被其他程序占用%s。关掉那个程序，或用 --port 换一个端口。",
                args.port, port_owner(args.port),
            )
            return 2
        log.warning("端口 %s 被其他程序占用，%s 秒后重试（%s/%s）", args.port, PORT_RETRY_DELAY_S, attempt, PORT_RETRIES)
        time.sleep(PORT_RETRY_DELAY_S)

    try:
        if app_module is None:
            import app as app_module  # noqa: PLW0127 — heavy imports happen here
        import uvicorn
    except Exception:  # noqa: BLE001
        log.exception("启动失败：程序加载出错。检查依赖：python -m pip install -r requirements.txt")
        return 1

    if app_module.CLIENT_ERROR:
        log.warning("Oracle Instant Client 加载失败（Oracle 11g 等老库将连不上）：%s", app_module.CLIENT_ERROR)
    if getattr(app_module, "MYSQL_ERROR", ""):
        log.warning("PyMySQL 驱动未加载（MySQL 连接不可用）：%s", app_module.MYSQL_ERROR)
    if getattr(app_module, "PG_ERROR", ""):
        log.warning("psycopg 驱动未加载（PostgreSQL 连接不可用）：%s", app_module.PG_ERROR)

    log.info(
        "正在启动 %s（v%s，Python %s，PID %s，%s）", url, app_module.APP_VERSION,
        platform.python_version(), os.getpid(), "日志同时输出到控制台" if has_console else "无窗口运行",
    )
    config = uvicorn.Config(app_module.app, host=HOST, port=args.port, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    app_module.SHUTDOWN_HOOK = lambda: setattr(server, "should_exit", True)
    threading.Thread(target=_when_started, args=(server, url, not args.no_browser), daemon=True).start()
    try:
        server.run()
    except SystemExit:
        pass  # uvicorn exits this way when it cannot bind; logged below
    except Exception:  # noqa: BLE001
        log.exception("服务异常退出")
        return 1
    if not server.started:
        if probe(args.port) in ("ours", "ours-old"):
            # Lost a start race (e.g. start.bat right at logon): the other instance serves.
            log.info("已有实例在运行：%s，本次退出", url)
            return 0
        log.error("启动失败：没能监听 %s（详见上面的日志）", url)
        return 1
    log.info("服务已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
