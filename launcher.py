"""SHIEP 选课脚本一键启动器（仅使用标准库，负责环境初始化、配置向导与菜单）。"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"
VENV_PY = VENV_DIR / "Scripts" / "python.exe"
CONFIG_FILE = ROOT / "config.toml"
CONFIG_EXAMPLE = ROOT / "config.toml.example"
MAIN_PY = ROOT / "main.py"
LOGIN_URL = "https://jw.shiep.edu.cn/eams/index.action"

REQUIREMENTS = [
    "aiohttp-socks>=0.11.0",
    "tqdm>=4.67.1",
    "urllib3>=2.6.2",
    "tomli-w>=1.1.0",
]

PLACEHOLDER_COOKIES = {
    "ALICE_SESSION_ID_HERE",
    "BOB_SESSION_ID_HERE",
    "YOUR_INQUIRY_JSESSIONID_HERE",
    "YOUR_INQUIRY_SERVERNAME_HERE",
}
PLACEHOLDER_PROFILE_IDS = {
    "114514", "1919810", "233", "114", "514", "1919", "810",
    "PROFILE_ID", "PROFILE_ID_A", "PROFILE_ID_B",
}

MENU_TEXT = """
==================================================
           SHIEP 选课脚本 - 主菜单
==================================================
  1. 查询课程并加入配置            [--inquire]
  2. 检查已配置课程是否有余量      [--check]
  3. 验证 Cookie 是否有效          [--validate]
  4. 开始抢课（失败即停）          [--start]
  5. 循环抢课（直到成功/手动停止） [--start --endless]
  6. 手动添加课程 ID 到配置        [--add]
  7. 用记事本编辑 config.toml
  8. 查看程序帮助                  [--help]
  9. 向导式填写/更新配置（推荐，不用打开文件）
  0. 退出
=================================================="""


class WizardCancelled(Exception):
    """用户在向导中按了 Ctrl+C 或取消。"""


class ConfigWriteError(Exception):
    """配置生成或写入失败。"""


# ---------------------------------------------------------------------------
# 控制台与环境
# ---------------------------------------------------------------------------


def configure_console() -> None:
    """尽量让 Windows 控制台与 Python 子进程统一使用 UTF-8。"""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_command(cmd: list[str]) -> int:
    return subprocess.run(cmd, cwd=str(ROOT), env=child_env()).returncode


def pause(prompt: str = "按回车键继续...") -> None:
    try:
        input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()


def show_banner() -> None:
    print()
    print("==================================================")
    print("           SHIEP 选课脚本 - 一键启动")
    print("==================================================")
    print()


def ensure_venv() -> bool:
    if VENV_PY.exists():
        return True

    print("[首次运行] 正在创建 Python 虚拟环境...")
    try:
        code = run_command([sys.executable, "-m", "venv", str(VENV_DIR)])
    except OSError as exc:
        print(f"[错误] 无法启动 Python 创建虚拟环境: {exc}")
        return False

    if code != 0 or not VENV_PY.exists():
        print("[错误] 虚拟环境创建失败，请确认 Python 安装完整后重试。")
        return False
    return True


def dependencies_ready() -> bool:
    check_code = "import aiohttp, aiohttp_socks, tqdm, urllib3, tomli_w"
    try:
        result = subprocess.run(
            [str(VENV_PY), "-c", check_code],
            cwd=str(ROOT),
            env=child_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    return result.returncode == 0


def ensure_dependencies() -> bool:
    if dependencies_ready():
        return True

    print("[首次运行] 正在安装依赖，请稍候...")
    print()
    cmd = [
        str(VENV_PY),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--timeout",
        "60",
        "--retries",
        "2",
        "-i",
        "https://pypi.org/simple",
        *REQUIREMENTS,
    ]
    try:
        code = run_command(cmd)
    except OSError as exc:
        print(f"[错误] 无法运行 pip: {exc}")
        return False

    if code != 0 or not dependencies_ready():
        print()
        print("[错误] 依赖安装失败，请检查网络连接后重新运行一键启动脚本。")
        return False

    print()
    print("[完成] 依赖安装完成。")
    return True


def open_config_in_notepad() -> None:
    print("正在打开 config.toml，保存并关闭记事本后继续...")
    try:
        subprocess.run(["notepad.exe", str(CONFIG_FILE)], cwd=str(ROOT))
    except OSError as exc:
        print(f"[警告] 无法自动打开记事本: {exc}")
        print(f"请手动用记事本打开: {CONFIG_FILE}")


def ensure_config() -> bool:
    if CONFIG_FILE.exists():
        return True

    if not CONFIG_EXAMPLE.exists():
        print("[错误] 未找到 config.toml.example，请确认脚本目录完整。")
        return False

    try:
        shutil.copyfile(CONFIG_EXAMPLE, CONFIG_FILE)
    except OSError as exc:
        print(f"[错误] 无法创建 config.toml: {exc}")
        return False
    return True


# ---------------------------------------------------------------------------
# 配置读写
# ---------------------------------------------------------------------------


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _as_str(value: object) -> str:
    return str(value).strip() if value is not None else ""


def normalize_config(raw: object) -> dict:
    """把 tomllib 读出的数据整理成向导使用的固定结构。"""
    data = _as_dict(raw)

    users: list[dict] = []
    for user_raw in data.get("USER_CONFIGS", []) or []:
        user_dict = _as_dict(user_raw)
        if not user_dict:
            continue

        tables: list[dict] = []
        for table_raw in user_dict.get("tables", []) or []:
            table_dict = _as_dict(table_raw)
            if not table_dict:
                continue
            ids_raw = table_dict.get("course_ids", [])
            if isinstance(ids_raw, (str, int)):
                ids_raw = [ids_raw]
            if not isinstance(ids_raw, list):
                ids_raw = []
            course_ids: list[str] = []
            for course_id in ids_raw:
                text = _as_str(course_id)
                if text and text not in course_ids:
                    course_ids.append(text)
            tables.append(
                {
                    "profileId": _as_str(table_dict.get("profileId")),
                    "course_ids": course_ids,
                }
            )

        cookies_raw = _as_dict(user_dict.get("cookies"))
        users.append(
            {
                "label": _as_str(user_dict.get("label")) or "账号",
                "tables": tables,
                "cookies": {
                    "JSESSIONID": _as_str(cookies_raw.get("JSESSIONID")),
                    "SERVERNAME": _as_str(cookies_raw.get("SERVERNAME")),
                },
            }
        )

    inquiry_raw = _as_dict(data.get("INQUIRY_USER_DATA"))
    pids_raw = inquiry_raw.get("profileId", [])
    if isinstance(pids_raw, str):
        pids_raw = [pids_raw]
    if not isinstance(pids_raw, list):
        pids_raw = []
    inquiry_pids: list[str] = []
    for pid in pids_raw:
        text = _as_str(pid)
        if text and text not in inquiry_pids:
            inquiry_pids.append(text)
    inquiry_cookies_raw = _as_dict(inquiry_raw.get("cookies"))

    proxies_raw = _as_dict(data.get("proxies"))
    api_raw = _as_dict(data.get("ENROLLMENT_DATA_API_PARAMS"))

    return {
        "USE_PROXY": bool(data.get("USE_PROXY", False)),
        "proxies": {"all": _as_str(proxies_raw.get("all"))},
        "USER_CONFIGS": users,
        "INQUIRY_USER_DATA": {
            "label": _as_str(inquiry_raw.get("label")) or "DefaultInquiryUser",
            "profileId": inquiry_pids,
            "cookies": {
                "JSESSIONID": _as_str(inquiry_cookies_raw.get("JSESSIONID")),
                "SERVERNAME": _as_str(inquiry_cookies_raw.get("SERVERNAME")),
            },
        },
        "ENROLLMENT_DATA_API_PARAMS": {
            "projectId": _as_str(api_raw.get("projectId")),
            "semesterId": _as_str(api_raw.get("semesterId")),
        },
    }


def load_config_data() -> dict | None:
    if not CONFIG_FILE.exists():
        return None
    try:
        with open(CONFIG_FILE, "rb") as file:
            raw = tomllib.load(file)
    except Exception:
        return None
    return normalize_config(raw)


def toml_quote(value: object) -> str:
    """JSON 字符串转义与 TOML 基本字符串兼容。"""
    return json.dumps(str(value), ensure_ascii=False)


def render_config(cfg: dict) -> str:
    lines: list[str] = [
        "# SHIEP 选课脚本配置（由一键启动器的配置向导生成）",
        "# 本文件含有登录 Cookie，请勿发给他人或提交到 Git 仓库。",
        "",
        "# 是否启用 SOCKS5 代理",
        f"USE_PROXY = {'true' if cfg.get('USE_PROXY') else 'false'}",
        "",
        "[proxies]",
        f"all = {toml_quote(cfg['proxies'].get('all', ''))}",
        "",
        "# ============================================================",
        "# 选课账号配置（可配置多个账号）",
        "# ============================================================",
    ]

    for user in cfg["USER_CONFIGS"]:
        lines.extend(
            [
                "",
                "[[USER_CONFIGS]]",
                f"label = {toml_quote(user['label'])}",
            ]
        )
        for table in user["tables"]:
            lines.extend(
                [
                    "",
                    "[[USER_CONFIGS.tables]]",
                    f"profileId = {toml_quote(table['profileId'])}",
                    "course_ids = [",
                ]
            )
            for course_id in table["course_ids"]:
                lines.append(f"  {toml_quote(course_id)},")
            lines.append("]")
        cookies = user["cookies"]
        lines.extend(
            [
                "",
                "[USER_CONFIGS.cookies]",
                f"JSESSIONID = {toml_quote(cookies.get('JSESSIONID', ''))}",
                f"SERVERNAME = {toml_quote(cookies.get('SERVERNAME', ''))}",
            ]
        )

    inquiry = cfg["INQUIRY_USER_DATA"]
    inquiry_cookies = inquiry["cookies"]
    lines.extend(
        [
            "",
            "# ============================================================",
            "# 查询课程配置",
            "# ============================================================",
            "",
            "[INQUIRY_USER_DATA]",
            f"label = {toml_quote(inquiry.get('label') or 'DefaultInquiryUser')}",
            "profileId = [",
        ]
    )
    for pid in inquiry["profileId"]:
        lines.append(f"  {toml_quote(pid)},")
    lines.extend(
        [
            "]",
            "",
            "[INQUIRY_USER_DATA.cookies]",
            f"JSESSIONID = {toml_quote(inquiry_cookies.get('JSESSIONID', ''))}",
            f"SERVERNAME = {toml_quote(inquiry_cookies.get('SERVERNAME', ''))}",
            "",
            "# ============================================================",
            "# 选课 API 参数",
            "# ============================================================",
            "",
            "[ENROLLMENT_DATA_API_PARAMS]",
            f"projectId = {toml_quote(cfg['ENROLLMENT_DATA_API_PARAMS'].get('projectId', ''))}",
            f"semesterId = {toml_quote(cfg['ENROLLMENT_DATA_API_PARAMS'].get('semesterId', ''))}",
            "",
        ]
    )
    return "\n".join(lines)


def save_config(cfg: dict) -> None:
    text = render_config(cfg)
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigWriteError(f"生成的配置格式有误：{exc}") from exc

    tmp_path = CONFIG_FILE.with_name(CONFIG_FILE.name + ".tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp_path, CONFIG_FILE)
    except OSError as exc:
        raise ConfigWriteError(f"写入 config.toml 失败：{exc}") from exc
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 配置状态判断
# ---------------------------------------------------------------------------


def is_placeholder(value: object) -> bool:
    text = _as_str(value)
    if not text:
        return True
    upper = text.upper()
    return text in PLACEHOLDER_COOKIES or "_HERE" in upper or upper.startswith("COURSEID_")


def cookie_pair_ready(cookies: dict) -> bool:
    return not is_placeholder(cookies.get("JSESSIONID")) and not is_placeholder(cookies.get("SERVERNAME"))


def api_complete(cfg: dict) -> bool:
    api = cfg["ENROLLMENT_DATA_API_PARAMS"]
    return bool(api.get("projectId") and api.get("semesterId"))


def has_any_courses(cfg: dict) -> bool:
    return any(table["course_ids"] for user in cfg["USER_CONFIGS"] for table in user["tables"])


def config_needs_setup() -> bool:
    if not CONFIG_FILE.exists():
        return True
    try:
        if CONFIG_EXAMPLE.exists() and CONFIG_FILE.read_bytes() == CONFIG_EXAMPLE.read_bytes():
            return True
    except OSError:
        pass

    cfg = load_config_data()
    if cfg is None or not cfg["USER_CONFIGS"]:
        return True
    for user in cfg["USER_CONFIGS"]:
        if not cookie_pair_ready(user["cookies"]):
            return True
        if not user["tables"]:
            return True
        for table in user["tables"]:
            profile_id = table["profileId"]
            if not profile_id or profile_id in PLACEHOLDER_PROFILE_IDS:
                return True
    return False


def print_config_summary(cfg: dict) -> None:
    print()
    print("当前配置概览：")
    if not cfg["USER_CONFIGS"]:
        print("  - 选课账号：尚未填写")
    for index, user in enumerate(cfg["USER_CONFIGS"], start=1):
        tables_text = "；".join(
            f"{table['profileId']}（{len(table['course_ids'])} 门课）" for table in user["tables"]
        ) or "无选课表"
        cookie_text = "已填写" if cookie_pair_ready(user["cookies"]) else "未填写"
        print(f"  - [{index}] {user['label']} | Cookie：{cookie_text} | 选课表：{tables_text}")

    inquiry = cfg["INQUIRY_USER_DATA"]
    inquiry_cookie_text = "已填写" if cookie_pair_ready(inquiry["cookies"]) else "未填写"
    inquiry_pids = "、".join(inquiry["profileId"]) or "未填写"
    print(f"  - 查询账号 Cookie：{inquiry_cookie_text} | profileId：{inquiry_pids}")

    api = cfg["ENROLLMENT_DATA_API_PARAMS"]
    print(f"  - 查询 API 参数：projectId={api['projectId'] or '未填写'}，semesterId={api['semesterId'] or '未填写'}")

    if cfg["USE_PROXY"]:
        print(f"  - SOCKS5 代理：已启用（{cfg['proxies'].get('all') or '地址未填写'}）")
    else:
        print("  - SOCKS5 代理：未启用")
    print()


# ---------------------------------------------------------------------------
# 输入辅助
# ---------------------------------------------------------------------------


def prompt_line(
    prompt: str,
    *,
    default: str | None = None,
    allow_empty: bool = False,
    empty_label: str | None = None,
) -> str:
    if default is not None:
        label = empty_label if empty_label is not None else (default if default else "跳过")
        hint = f"（直接回车：{label}）"
    elif allow_empty:
        hint = "（可留空，直接回车跳过）"
    else:
        hint = ""

    while True:
        try:
            raw = input(f"{prompt}{hint}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            raise WizardCancelled from None
        if raw:
            return raw
        if default is not None:
            return default
        if allow_empty:
            return ""
        print("  这一项不能为空，请重新输入。")


def prompt_yes_no(prompt: str, *, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        try:
            raw = input(f"{prompt} [{hint}]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            raise WizardCancelled from None
        if not raw:
            return default
        if raw in ("y", "yes", "是", "1"):
            return True
        if raw in ("n", "no", "否", "0"):
            return False
        print("  请输入 y 或 n。")


def extract_cookie_value(raw: str, name: str) -> str:
    text = raw.strip().strip("\"'")
    match = re.search(rf"(?:^|[;\s]){re.escape(name)}\s*=\s*([^;\s]+)", text, re.IGNORECASE)
    if match:
        text = match.group(1)
    text = text.strip().strip("\"'")
    if not text or ";" in text or any(ch.isspace() for ch in text):
        return ""
    return text


def normalize_profile_id(raw: str) -> str:
    text = raw.strip().strip("\"'")
    match = re.search(
        r"(?:electionProfile\.id|profileId)[\"']?\s*[:=]\s*[\"']?([^\"'&#\s,}]+)",
        text,
        re.IGNORECASE,
    )
    if match:
        text = match.group(1)
    text = text.strip().strip("\"'")
    if not text or any(ch.isspace() for ch in text) or any(ch in text for ch in ",，;；&?#"):
        return ""
    return text


def normalize_api_param(raw: str, name: str) -> str:
    text = raw.strip().strip("\"'")
    match = re.search(
        rf"{re.escape(name)}[\"']?\s*[:=]\s*[\"']?([^\"'&#\s,}}]+)",
        text,
        re.IGNORECASE,
    )
    if match:
        text = match.group(1)
    text = text.strip().strip("\"'")
    if not text or any(ch.isspace() for ch in text) or any(ch in text for ch in ",，;；&?#"):
        return ""
    return text


def parse_course_ids(raw: str) -> list[str]:
    cleaned = raw.replace("[", " ").replace("]", " ").replace('"', " ").replace("'", " ")
    course_ids: list[str] = []
    for part in re.split(r"[\s,，;；]+", cleaned):
        token = part.strip()
        if not token or token in ("course_ids", "="):
            continue
        if token not in course_ids:
            course_ids.append(token)
    return course_ids


def ask_cookie(name: str, *, prefix: str = "") -> str:
    while True:
        raw = prompt_line(f"{prefix}请粘贴 {name} 的值（可粘贴整段 Cookie，会自动识别）")
        value = extract_cookie_value(raw, name)
        if value:
            return value
        print(f"  没能识别出 {name}，请确认内容里包含 {name}=... 后重新粘贴。")


def open_login_browser(url: str = LOGIN_URL) -> bool:
    """用系统默认浏览器打开教务系统，返回是否成功发起打开请求。"""
    opened = False
    if os.name == "nt":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            opened = True
        except OSError:
            opened = False
    if not opened:
        try:
            opened = bool(webbrowser.open(url, new=2))
        except Exception:
            opened = False
    if opened:
        print(f"  已用默认浏览器打开：{url}")
    else:
        print(f"  [提示] 没能自动调起浏览器，请手动打开：{url}")
    return opened


def wait_for_enter(prompt: str) -> None:
    try:
        input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        raise WizardCancelled from None


def collect_cookies_with_browser(*, prefix: str = "", browser_step: str = "") -> tuple[str, str]:
    """自动打开教务系统供用户登录，登录后粘贴一次 Cookie 即自动拆出两个值。"""
    step = f"{browser_step} " if browser_step else ""
    print()
    print(f"{step}正在自动打开浏览器，请在弹出的浏览器里登录教务系统，并进入选课页面。")
    open_login_browser()
    wait_for_enter("登录并进入选课页面后，回到本窗口按回车继续...")

    print()
    print("获取 Cookie 的方法（只需要复制一次）：")
    print("  1. 在已登录的教务系统页面按 F12，打开开发者工具")
    print("  2. 切到 Network（网络）标签，刷新页面")
    print("  3. 点任意一个发往 jw.shiep.edu.cn 的请求，找到 Request Headers（请求标头）里的 Cookie")
    print("  4. 复制 Cookie 这一整行的内容，粘贴到下面（应同时包含 JSESSIONID 和 SERVERNAME）")
    print("  如果只看到 Application（应用）→ Cookies，也可以分别粘贴两个值。")
    while True:
        raw = prompt_line(
            f"{prefix}粘贴整行 Cookie（直接回车改为分别粘贴 JSESSIONID 和 SERVERNAME）",
            allow_empty=True,
        )
        if not raw:
            jsessionid = ask_cookie("JSESSIONID")
            servername = ask_cookie("SERVERNAME")
            return jsessionid, servername

        jsessionid = extract_cookie_value(raw, "JSESSIONID")
        servername = extract_cookie_value(raw, "SERVERNAME")
        if jsessionid and servername:
            print("  已自动识别 JSESSIONID 和 SERVERNAME。")
            return jsessionid, servername

        missing = []
        if not jsessionid:
            missing.append("JSESSIONID")
        if not servername:
            missing.append("SERVERNAME")
        print(f"  这段内容里缺少：{'、'.join(missing)}。请重新粘贴整行 Cookie，或直接回车改为分别输入。")


def ask_profile_id(*, prefix: str = "") -> str:
    while True:
        raw = prompt_line(f"{prefix}选课 profileId（可粘贴含 profileId= 的选课页面网址）")
        value = normalize_profile_id(raw)
        if value:
            return value
        print("  profileId 格式不对，只需填一个数字或含 profileId= 的网址，例如 182736。")


def ask_api_param(name: str, *, prefix: str = "") -> str:
    while True:
        raw = prompt_line(
            f"{prefix}{name}（可粘贴含 {name}= 的请求网址或参数；不知道可先跳过）",
            allow_empty=True,
        )
        if not raw:
            return ""
        value = normalize_api_param(raw, name)
        if value:
            return value
        print(f"  {name} 格式不对，请重新粘贴，或直接回车跳过。")


def ask_course_ids(*, prefix: str = "", current: list[str] | None = None) -> list[str]:
    if current:
        raw = prompt_line(
            f"{prefix}课程 ID（多个用逗号或空格分隔）",
            default="",
            empty_label="保留现有课程",
        )
        if not raw:
            return list(current)
    else:
        raw = prompt_line(
            f"{prefix}课程 ID（多个用逗号或空格分隔；不知道可先跳过，之后选主菜单 1 查询）",
            allow_empty=True,
        )
        if not raw:
            return []
    return parse_course_ids(raw)


def choose_account(cfg: dict) -> int:
    for index, user in enumerate(cfg["USER_CONFIGS"], start=1):
        pids = "、".join(table["profileId"] for table in user["tables"]) or "无"
        print(f"  [{index}] {user['label']}（profileId：{pids}）")
    while True:
        raw = prompt_line("请输入账号编号")
        if raw.isdigit() and 1 <= int(raw) <= len(cfg["USER_CONFIGS"]):
            return int(raw) - 1
        print(f"  编号无效，请输入 1-{len(cfg['USER_CONFIGS'])} 之间的数字。")


def add_profile_to_inquiry(cfg: dict, profile_id: str) -> None:
    inquiry = cfg["INQUIRY_USER_DATA"]
    if profile_id and profile_id not in inquiry["profileId"]:
        inquiry["profileId"].append(profile_id)


def ask_missing_api(cfg: dict) -> None:
    api = cfg["ENROLLMENT_DATA_API_PARAMS"]
    if api.get("projectId") and api.get("semesterId"):
        return
    print("顺便补充查询余量要用的 API 参数（不知道可直接回车跳过，之后再选 9 补充）：")
    if not api.get("projectId"):
        api["projectId"] = ask_api_param("projectId")
    if not api.get("semesterId"):
        api["semesterId"] = ask_api_param("semesterId")


def finish_wizard(cfg: dict) -> None:
    print()
    print("[完成] 配置已自动写入 config.toml，不需要手动打开文件。")
    print_config_summary(cfg)
    if not api_complete(cfg):
        print("[提示] projectId / semesterId 尚未填写。查询课程或检查余量前，可在主菜单选 9 补充。")
    if not has_any_courses(cfg):
        print("[提示] 还没有课程 ID。进入主菜单后选 1 查询课程并自动加入，或回来选 9 补充。")


# ---------------------------------------------------------------------------
# 配置向导各流程
# ---------------------------------------------------------------------------


def wizard_full(existing: dict | None, *, ask_before_overwrite: bool = True) -> None:
    print()
    print("--- 重新填写全部配置 ---")
    print("只需要按提示操作，工具会自动打开浏览器并写入 config.toml：")
    print("  1. 在弹出的浏览器里登录教务系统，然后粘贴一次 Cookie")
    print("  2. 选课 profileId（选课页面地址栏里 profileId= 后面的数字）")
    print("  3. projectId、semesterId（不知道可以先跳过，之后选 9 补充）")
    print("  4. 课程 ID（不知道可以先跳过，之后在主菜单选 1 查询并加入）")
    print()
    print("小技巧：Cookie、profileId 和 API 参数都可以直接粘贴整段内容或完整网址，工具会自动截取。")
    print()

    if ask_before_overwrite and existing and existing["USER_CONFIGS"]:
        if not prompt_yes_no("当前已有配置，重新填写会覆盖它，确定继续吗？", default=False):
            raise WizardCancelled

    label = prompt_line("[1/8] 账号标签（随便起名，方便区分）", default="我的账号")
    jsessionid, servername = collect_cookies_with_browser(
        prefix="[3/8] ",
        browser_step="[2/8]",
    )
    profile_id = ask_profile_id(prefix="[4/8] ")
    print("提示：projectId / semesterId 在 F12 → Network/网络 的选课请求参数里，不知道可直接回车跳过。")
    project_id = ask_api_param("projectId", prefix="[5/8] ")
    semester_id = ask_api_param("semesterId", prefix="[6/8] ")
    course_ids = ask_course_ids(prefix="[7/8] ")
    use_proxy = prompt_yes_no("[8/8] 是否需要 SOCKS5 代理？（校园网或学校官方 VPN 一般不需要）", default=False)
    proxy_url = ""
    if use_proxy:
        while True:
            proxy_url = prompt_line("SOCKS5 代理地址", default="socks5://127.0.0.1:1080")
            if proxy_url.startswith(("socks5://", "socks5h://", "socks4://")):
                break
            print("  代理地址需以 socks5:// 开头，例如 socks5://127.0.0.1:1080")

    cfg = {
        "USE_PROXY": use_proxy,
        "proxies": {"all": proxy_url},
        "USER_CONFIGS": [
            {
                "label": label,
                "tables": [{"profileId": profile_id, "course_ids": course_ids}],
                "cookies": {"JSESSIONID": jsessionid, "SERVERNAME": servername},
            }
        ],
        "INQUIRY_USER_DATA": {
            "label": "DefaultInquiryUser",
            "profileId": [profile_id],
            "cookies": {"JSESSIONID": jsessionid, "SERVERNAME": servername},
        },
        "ENROLLMENT_DATA_API_PARAMS": {
            "projectId": project_id,
            "semesterId": semester_id,
        },
    }
    save_config(cfg)
    finish_wizard(cfg)


def wizard_add_account(cfg: dict) -> None:
    if not cfg["USER_CONFIGS"]:
        wizard_full(cfg, ask_before_overwrite=False)
        return

    print()
    print("--- 追加一个账号（保留现有账号） ---")
    while True:
        label = prompt_line("新账号标签（不能和已有账号重名）")
        if not any(user["label"] == label for user in cfg["USER_CONFIGS"]):
            break
        print("  已有同名账号，请换一个标签。")

    jsessionid, servername = collect_cookies_with_browser()
    profile_id = ask_profile_id()
    course_ids = ask_course_ids()

    new_cfg = copy.deepcopy(cfg)
    new_cfg["USER_CONFIGS"].append(
        {
            "label": label,
            "tables": [{"profileId": profile_id, "course_ids": course_ids}],
            "cookies": {"JSESSIONID": jsessionid, "SERVERNAME": servername},
        }
    )
    inquiry = new_cfg["INQUIRY_USER_DATA"]
    add_profile_to_inquiry(new_cfg, profile_id)
    if not cookie_pair_ready(inquiry["cookies"]):
        inquiry["cookies"] = {"JSESSIONID": jsessionid, "SERVERNAME": servername}
    ask_missing_api(new_cfg)
    save_config(new_cfg)
    finish_wizard(new_cfg)


def wizard_add_table(cfg: dict) -> None:
    print()
    print("--- 给现有账号追加选课表（新的 profileId / 课程） ---")
    index = choose_account(cfg)
    user = cfg["USER_CONFIGS"][index]
    print(f"已选择账号：{user['label']}")
    while True:
        profile_id = ask_profile_id()
        if not any(table["profileId"] == profile_id for table in user["tables"]):
            break
        print("  这个 profileId 已经在该账号里了，请填写新的 profileId。")
    course_ids = ask_course_ids()

    new_cfg = copy.deepcopy(cfg)
    new_cfg["USER_CONFIGS"][index]["tables"].append(
        {"profileId": profile_id, "course_ids": course_ids}
    )
    add_profile_to_inquiry(new_cfg, profile_id)
    ask_missing_api(new_cfg)
    save_config(new_cfg)
    finish_wizard(new_cfg)


def wizard_update_cookie(cfg: dict) -> None:
    print()
    print("--- 更新账号 Cookie ---")
    index = choose_account(cfg)
    user = cfg["USER_CONFIGS"][index]
    print(f"已选择账号：{user['label']}（接下来自动打开浏览器，重新登录后粘贴一次 Cookie 即可）")
    jsessionid, servername = collect_cookies_with_browser()

    new_cfg = copy.deepcopy(cfg)
    new_cfg["USER_CONFIGS"][index]["cookies"] = {
        "JSESSIONID": jsessionid,
        "SERVERNAME": servername,
    }
    update_inquiry = prompt_yes_no("是否同时把查询账号的 Cookie 也更新为这一份？", default=True)
    if update_inquiry:
        inquiry = new_cfg["INQUIRY_USER_DATA"]
        inquiry["cookies"] = {"JSESSIONID": jsessionid, "SERVERNAME": servername}
        for table in new_cfg["USER_CONFIGS"][index]["tables"]:
            add_profile_to_inquiry(new_cfg, table["profileId"])
    save_config(new_cfg)
    finish_wizard(new_cfg)


def wizard_update_api(cfg: dict) -> None:
    print()
    print("--- 更新 projectId / semesterId ---")
    print("可直接回车保持当前值；也可以粘贴含参数的完整网址。")
    new_cfg = copy.deepcopy(cfg)
    api = new_cfg["ENROLLMENT_DATA_API_PARAMS"]
    for name in ("projectId", "semesterId"):
        current = api.get(name, "")
        while True:
            raw = prompt_line(
                f"{name}（当前：{current or '未填写'}）",
                default=current,
                empty_label="保持不变" if current else "跳过",
            )
            if not raw:
                break
            value = normalize_api_param(raw, name)
            if value:
                api[name] = value
                break
            print(f"  {name} 格式不对，请重新粘贴，或直接回车保持不变。")
    save_config(new_cfg)
    finish_wizard(new_cfg)


def run_config_wizard(*, force_full: bool = False) -> None:
    if force_full:
        try:
            wizard_full(load_config_data(), ask_before_overwrite=False)
        except WizardCancelled:
            print("\n[提示] 已取消，配置未修改。之后可在主菜单选 9 继续填写。")
        except ConfigWriteError as exc:
            print(f"\n[错误] {exc}")
        return

    while True:
        cfg = load_config_data()
        print()
        print("==================================================")
        print("           向导式填写 / 更新配置")
        print("==================================================")
        if cfg and cfg["USER_CONFIGS"]:
            print("当前已有配置：")
            print_config_summary(cfg)
        else:
            print("当前还没有可用配置。")
        print("  1. 重新填写全部配置（覆盖现有）")
        print("  2. 追加一个账号")
        print("  3. 给现有账号追加选课表（新 profileId / 课程 ID）")
        print("  4. 更新某个账号的 Cookie")
        print("  5. 更新 projectId / semesterId")
        print("  0. 返回主菜单")

        try:
            choice = input("请选择操作后回车: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if choice == "0":
            return
        if choice not in {"1", "2", "3", "4", "5"}:
            print("[提示] 输入无效，请输入 0-5 之间的数字。")
            continue

        try:
            if choice == "1":
                wizard_full(cfg if cfg and cfg["USER_CONFIGS"] else None)
            else:
                if not cfg or not cfg["USER_CONFIGS"]:
                    print("[提示] 当前没有可用账号，请先选 1 填写全部配置。")
                    continue
                if choice == "2":
                    wizard_add_account(cfg)
                elif choice == "3":
                    wizard_add_table(cfg)
                elif choice == "4":
                    wizard_update_cookie(cfg)
                else:
                    wizard_update_api(cfg)
        except WizardCancelled:
            print("\n[提示] 已取消，本次未修改配置。")
            continue
        except ConfigWriteError as exc:
            print(f"\n[错误] {exc}")
            pause()
            continue

        pause("按回车键返回主菜单...")
        return


# ---------------------------------------------------------------------------
# 运行主程序与主菜单
# ---------------------------------------------------------------------------


def run_main(extra_args: list[str]) -> None:
    print()
    print("--------------------------------------------------")
    print(f"执行: main.py {' '.join(extra_args)}")
    print("--------------------------------------------------")
    print()
    sys.stdout.flush()

    try:
        code = run_command([str(VENV_PY), str(MAIN_PY), *extra_args])
    except KeyboardInterrupt:
        print()
        print("[提示] 当前任务已被中断。")
        code = 130
    except OSError as exc:
        print(f"[错误] 无法启动 main.py: {exc}")
        code = 1

    print()
    print("--------------------------------------------------")
    print(f"程序已结束，退出码: {code}")
    print("--------------------------------------------------")


def menu_loop() -> int:
    while True:
        print(MENU_TEXT)
        try:
            choice = input("请输入数字后按回车: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            print("已退出。")
            return 0

        if choice == "":
            continue
        if choice in ("0", "q", "quit", "exit"):
            print()
            print("已退出。")
            return 0
        if choice == "1":
            run_main(["--inquire"])
            pause("按回车键返回主菜单...")
        elif choice == "2":
            run_main(["--check"])
            pause("按回车键返回主菜单...")
        elif choice == "3":
            run_main(["--validate"])
            pause("按回车键返回主菜单...")
        elif choice == "4":
            run_main(["--start"])
            pause("按回车键返回主菜单...")
        elif choice == "5":
            print()
            print("[提示] 循环抢课会持续重试，按 Ctrl+C 可随时停止。")
            run_main(["--start", "--endless"])
            pause("按回车键返回主菜单...")
        elif choice == "6":
            run_main(["--add"])
            pause("按回车键返回主菜单...")
        elif choice == "7":
            print()
            open_config_in_notepad()
        elif choice == "8":
            run_main(["--help"])
            pause("按回车键返回主菜单...")
        elif choice == "9":
            run_config_wizard()
        else:
            print()
            print("[提示] 输入无效，请输入 0-9 之间的数字。")


def main() -> int:
    configure_console()
    show_banner()

    if sys.version_info < (3, 12):
        print(f"[错误] 当前 Python 版本为 {sys.version.split()[0]}，需要 Python 3.12 或更高版本。")
        print("请安装 Python 3.12+ 后重试: https://www.python.org/downloads/")
        pause()
        return 1

    try:
        if not ensure_venv():
            pause()
            return 1
        if not ensure_dependencies():
            pause()
            return 1
        if not ensure_config():
            pause()
            return 1
    except Exception as exc:  # 初始化阶段兜底，避免窗口直接闪退
        print(f"[错误] 初始化失败: {exc}")
        pause()
        return 1

    if config_needs_setup():
        print()
        print("[配置向导] 检测到配置还没填写（或仍是模板），现在自动进入信息导入向导。")
        print("只需要按提示粘贴信息，工具会自动写入 config.toml，不需要手动打开文件。")
        run_config_wizard(force_full=True)

    return menu_loop()


if __name__ == "__main__":
    raise SystemExit(main())
