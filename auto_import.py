"""自动打开浏览器登录并识别教务系统选课信息。

用法：
  python auto_import.py <输出JSON路径>                 # 打开独立浏览器窗口，等待你登录后自动识别
  python auto_import.py --cookie-only <输入JSON> <输出JSON>  # 不打开浏览器，用给定 Cookie 直接走 HTTP 识别

结果写入 JSON，包含 cookies / profiles / projectId / semesterId 等字段。
"""

from __future__ import annotations

import argparse
import asyncio
import html as html_lib
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp

ROOT = Path(__file__).resolve().parent
BASE = "https://jw.shiep.edu.cn/eams"
LOGIN_URL = f"{BASE}/index.action"
ENTRY_URL = f"{BASE}/stdElectCourse.action"
DEFAULT_URL = f"{BASE}/stdElectCourse!defaultPage.action"
DATA_URL = f"{BASE}/stdElectCourse!data.action"
COUNT_URL = f"{BASE}/stdElectCourse!queryStdCount.action"
PORT_FILE = ROOT / ".browser_port"
BROWSER_PROFILE_DIR = ROOT / ".browser_profile"
DEFAULT_DEBUG_PORT = 9333

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
}
XHR_HEADERS = {
    **HEADERS,
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "*/*",
}


def status(message: str) -> None:
    print(f"STATUS:{message}", flush=True)


# ---------------------------------------------------------------------------
# HTML / 文本解析
# ---------------------------------------------------------------------------


def clean_html_text(fragment: str) -> str:
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", fragment)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|tr|td|th|h[1-6]|table|tbody|section|article)>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = text.replace("\u00a0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def parse_profiles_from_html(page_html: str) -> list[dict[str, str]]:
    """从选课入口页中提取全部 electionProfile.id 及对应标题。"""
    profiles: list[dict[str, str]] = []
    seen: set[str] = set()
    previous_end = 0
    for match in re.finditer(r"electionProfile\.id=(\d+)", page_html):
        profile_id = match.group(1)
        window = page_html[previous_end : match.start()]
        previous_end = match.end()
        if profile_id in seen:
            continue
        seen.add(profile_id)

        title = ""
        # 每个批次通常以 <h2>2026-2027学年2学期 xxx选课</h2> 开头，取最近的一个标题
        for heading in re.finditer(r"(?is)<h[1-3][^>]*>(.*?)</h[1-3]>", window):
            candidate = re.sub(r"\s+", " ", clean_html_text(heading.group(1))).strip()
            if not candidate:
                continue
            if "学年" in candidate and "限制" not in candidate and "注意" not in candidate:
                title = candidate
            elif "选课" in candidate and "限制" not in candidate and "注意" not in candidate:
                title = candidate
        if not title:
            lines = clean_html_text(window).splitlines()
            for line in reversed(lines[-16:]):
                if re.search(r"20\d{2}\s*[-—–]\s*20\d{2}\s*学年", line) and len(line) <= 100:
                    title = line.strip()
                    break
        title = re.sub(r"\s+", " ", title).strip()[:90]
        profiles.append({"profileId": profile_id, "title": title or f"选课批次 {profile_id}"})
    return profiles


def looks_like_login(page_html: str, final_url: str) -> bool:
    url_lower = (final_url or "").lower()
    if "authserver" in url_lower or "/login" in url_lower:
        return True
    markers = (
        "auth_page_wrapper",
        'name="password"',
        "id=\"loginForm\"",
        "统一身份认证",
        "authserver/login",
    )
    return any(marker in page_html for marker in markers)


def find_id_candidates(texts: list[str], names: list[str]) -> list[str]:
    found: list[str] = []
    for text in texts:
        if not text:
            continue
        for name in names:
            patterns = (
                rf"{name}\s*=\s*[\"']?(\d+)",
                rf"{name}\s*:\s*[\"']?(\d+)",
                rf"{name}\s*%3D\s*(\d+)",
                rf"[\"']{name}[\"']\s*:\s*[\"']?(\d+)",
                rf"{name}=(\d+)",
            )
            for pattern in patterns:
                for match in re.finditer(pattern, text, re.IGNORECASE):
                    value = match.group(1)
                    if value not in found:
                        found.append(value)
    return found


def find_direct_pairs(texts: list[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for text in texts:
        if not text:
            continue
        for match in re.finditer(
            r"projectId=(\d+)[^\"'<>\s]{0,120}?semesterId=(\d+)", text, re.IGNORECASE
        ):
            pair = (match.group(1), match.group(2))
            if pair not in pairs:
                pairs.append(pair)
        for match in re.finditer(
            r"semesterId=(\d+)[^\"'<>\s]{0,120}?projectId=(\d+)", text, re.IGNORECASE
        ):
            pair = (match.group(2), match.group(1))
            if pair not in pairs:
                pairs.append(pair)
    return pairs


# ---------------------------------------------------------------------------
# Cookie 与 HTTP 识别
# ---------------------------------------------------------------------------


def pick_cookies(cookie_records: list[dict[str, Any]]) -> dict[str, str]:
    """从 CDP 返回的完整 Cookie 列表中挑出给 jw.shiep.edu.cn 使用的两个值。"""
    result: dict[str, str] = {}
    for name in ("JSESSIONID", "SERVERNAME"):
        candidates = [
            c
            for c in cookie_records
            if str(c.get("name", "")) == name and "shiep.edu.cn" in str(c.get("domain", "")).lower()
        ]
        if not candidates:
            continue
        candidates.sort(
            key=lambda c: (
                1 if "jw.shiep.edu.cn" in str(c.get("domain", "")).lower() else 0,
                1 if "/eams" in str(c.get("path", "")) else 0,
                len(str(c.get("path", ""))),
            ),
            reverse=True,
        )
        result[name] = str(candidates[0].get("value", ""))
    return result


def cookies_complete(cookies: dict[str, str]) -> bool:
    return bool(cookies.get("JSESSIONID") and cookies.get("SERVERNAME"))


async def http_get(
    session: aiohttp.ClientSession,
    url: str,
    *,
    cookies: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    xhr: bool = False,
    timeout: float = 15,
) -> tuple[int, str, str]:
    async with session.get(
        url,
        cookies=cookies,
        params=params,
        headers=XHR_HEADERS if xhr else HEADERS,
        timeout=aiohttp.ClientTimeout(total=timeout),
        ssl=False,
        allow_redirects=True,
    ) as response:
        body = await response.text(errors="replace")
        return response.status, str(response.url), body


async def count_request_ok(
    session: aiohttp.ClientSession,
    cookies: dict[str, str],
    project_id: str,
    semester_id: str,
) -> tuple[bool, str]:
    try:
        http_status, _url, body = await http_get(
            session,
            COUNT_URL,
            cookies=cookies,
            params={"projectId": project_id, "semesterId": semester_id},
            xhr=True,
            timeout=10,
        )
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if http_status != 200:
        return False, ""
    if "lessonId2Counts" in body or (re.search(r"[\"']sc[\"']\s*:", body) and re.search(r"[\"']lc[\"']\s*:", body)):
        return True, body
    return False, body


async def resolve_api_params(
    session: aiohttp.ClientSession,
    cookies: dict[str, str],
    texts: list[str],
    cookie_hint: dict[str, str] | None = None,
) -> dict[str, Any]:
    project_candidates = find_id_candidates(texts, ["projectId"])
    semester_candidates = find_id_candidates(texts, ["semesterId", r"semester\.id", "semester_id"])
    if cookie_hint:
        for key in ("semester.id", "semesterId", "semester_id"):
            value = cookie_hint.get(key)
            if value and value not in semester_candidates:
                semester_candidates.append(value)

    direct_pairs = find_direct_pairs(texts)
    pairs: list[tuple[str, str]] = []
    for pair in direct_pairs:
        if pair not in pairs:
            pairs.append(pair)
    if not project_candidates:
        project_candidates.append("1")
    for project_id in project_candidates[:6]:
        for semester_id in semester_candidates[:8]:
            pair = (project_id, semester_id)
            if pair not in pairs:
                pairs.append(pair)

    warnings: list[str] = []
    verified: tuple[str, str] | None = None
    for project_id, semester_id in pairs[:16]:
        ok, _body = await count_request_ok(session, cookies, project_id, semester_id)
        if ok:
            verified = (project_id, semester_id)
            break

    if verified:
        project_id, semester_id = verified
        return {
            "projectId": project_id,
            "semesterId": semester_id,
            "params_verified": True,
            "warnings": warnings,
        }

    if direct_pairs:
        project_id, semester_id = direct_pairs[0]
        warnings.append("找到了 projectId / semesterId，但暂未通过余量接口验证，请稍后检查。")
        return {
            "projectId": project_id,
            "semesterId": semester_id,
            "params_verified": False,
            "warnings": warnings,
        }
    if project_candidates and semester_candidates:
        project_id, semester_id = project_candidates[0], semester_candidates[0]
        warnings.append("推测出了 projectId / semesterId，但暂未通过余量接口验证，请检查。")
        return {
            "projectId": project_id,
            "semesterId": semester_id,
            "params_verified": False,
            "warnings": warnings,
        }
    if semester_candidates:
        warnings.append("未找到 projectId，已先填入 semesterId（projectId 可稍后补填）。")
        return {
            "projectId": "1",
            "semesterId": semester_candidates[0],
            "params_verified": False,
            "warnings": warnings,
        }
    warnings.append("未能自动识别 projectId / semesterId，请稍后在界面中手动补充。")
    return {
        "projectId": "",
        "semesterId": "",
        "params_verified": False,
        "warnings": warnings,
    }


async def discover_http(
    session: aiohttp.ClientSession,
    cookies: dict[str, str],
    *,
    all_cookies: dict[str, str] | None = None,
    extra_texts: list[str] | None = None,
) -> dict[str, Any]:
    try:
        http_status, final_url, entry_html = await http_get(session, ENTRY_URL, cookies=cookies)
    except Exception as exc:
        return {"ok": False, "reason": "network", "error": f"无法访问教务系统：{type(exc).__name__}: {exc}"}

    if looks_like_login(entry_html, final_url):
        return {"ok": False, "reason": "login", "error": "尚未登录教务系统"}
    if http_status != 200:
        return {"ok": False, "reason": "http", "error": f"选课入口返回 HTTP {http_status}"}

    profiles = parse_profiles_from_html(entry_html)
    if not profiles:
        return {
            "ok": False,
            "reason": "no_profiles",
            "error": "登录成功但未找到选课批次（electionProfile.id），可能尚未进入选课页面或页面结构已变化。",
        }

    texts = [entry_html, *(extra_texts or [])]
    warnings: list[str] = []

    # 依次访问前两个批次的页面，并模拟一次数据请求，顺便寻找 projectId / semesterId
    for profile in profiles[:2]:
        profile_id = profile["profileId"]
        try:
            _status, _url, page_html = await http_get(
                session,
                DEFAULT_URL,
                cookies=cookies,
                params={"electionProfile.id": profile_id},
            )
            if not looks_like_login(page_html, ""):
                texts.append(page_html)
            await http_get(
                session,
                DATA_URL,
                cookies=cookies,
                params={"profileId": profile_id},
                xhr=True,
            )
        except Exception as exc:
            warnings.append(f"批次 {profile_id} 页面预取失败：{type(exc).__name__}")

    api = await resolve_api_params(session, cookies, texts, cookie_hint=all_cookies)
    warnings.extend(api.get("warnings", []))

    return {
        "ok": True,
        "cookies": cookies,
        "profiles": profiles,
        "projectId": api["projectId"],
        "semesterId": api["semesterId"],
        "params_verified": api["params_verified"],
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 浏览器与 CDP
# ---------------------------------------------------------------------------


def find_browser() -> str:
    candidates = [
        os.environ.get("SHIEP_BROWSER_PATH", ""),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    raise RuntimeError("未找到 Chrome 或 Edge 浏览器，无法自动打开登录窗口。")


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def devtools_alive(session: aiohttp.ClientSession, port: int, timeout: float = 1.2) -> bool:
    try:
        async with session.get(
            f"http://127.0.0.1:{port}/json/version",
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as response:
            return response.status == 200
    except Exception:
        return False


def read_port_file(port_file: Path) -> int | None:
    try:
        first_line = port_file.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
        return int(first_line)
    except Exception:
        return None


def save_port_file(port: int) -> None:
    try:
        PORT_FILE.write_text(f"{port}\n", encoding="utf-8")
    except OSError:
        pass


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


async def ensure_browser(session: aiohttp.ClientSession) -> int:
    browser = find_browser()
    profile_dir = BROWSER_PROFILE_DIR
    profile_dir.mkdir(parents=True, exist_ok=True)

    existing_port: int | None = None
    saved_port = read_port_file(PORT_FILE) if PORT_FILE.exists() else None
    for candidate in (saved_port, DEFAULT_DEBUG_PORT):
        if candidate and await devtools_alive(session, candidate, timeout=1.5):
            existing_port = candidate
            break

    if existing_port:
        port = existing_port
        save_port_file(port)
    else:
        if not port_in_use(DEFAULT_DEBUG_PORT):
            port = DEFAULT_DEBUG_PORT
        else:
            port = find_free_port()

    args = [
        browser,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=msEdgeFirstRunExperience",
        "--new-window",
        LOGIN_URL,
    ]
    try:
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise RuntimeError(f"无法启动浏览器：{exc}") from exc

    if existing_port:
        await asyncio.sleep(0.8)
        return existing_port

    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        if await devtools_alive(session, port, timeout=1):
            save_port_file(port)
            return port
        await asyncio.sleep(0.4)

    raise RuntimeError("浏览器已启动，但远程调试端口未就绪。请关闭自动打开的浏览器窗口后重试。")


async def fetch_json(session: aiohttp.ClientSession, url: str, timeout: float = 5) -> Any:
    async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as response:
        return await response.json(content_type=None)


class CDPClient:
    def __init__(self, session: aiohttp.ClientSession, ws_url: str) -> None:
        self.session = session
        self.ws_url = ws_url
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.next_id = 0
        self.events: list[dict[str, Any]] = []

    async def __aenter__(self) -> "CDPClient":
        self.ws = await self.session.ws_connect(self.ws_url, max_msg_size=0, timeout=15, heartbeat=30)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self.ws is not None:
            await self.ws.close()

    async def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 20) -> dict[str, Any]:
        assert self.ws is not None
        self.next_id += 1
        message_id = self.next_id
        await self.ws.send_json({"id": message_id, "method": method, "params": params or {}})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError(f"CDP 调用超时：{method}")
            message = await asyncio.wait_for(self.ws.receive_json(), remaining)
            if message.get("id") == message_id:
                if "error" in message:
                    raise RuntimeError(message["error"].get("message", "CDP error"))
                return message.get("result", {})
            self.events.append(message)

    async def drain_events(self, seconds: float) -> None:
        assert self.ws is not None
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                message = await asyncio.wait_for(self.ws.receive_json(), remaining)
            except asyncio.TimeoutError:
                break
            self.events.append(message)


async def get_page_targets(session: aiohttp.ClientSession, port: int) -> list[dict[str, Any]]:
    targets = await fetch_json(session, f"http://127.0.0.1:{port}/json")
    if not isinstance(targets, list):
        return []
    return [
        target
        for target in targets
        if target.get("type") == "page" and target.get("webSocketDebuggerUrl")
    ]


async def get_all_cookies(session: aiohttp.ClientSession, port: int) -> list[dict[str, Any]]:
    """优先在页面目标上调用 Network.getAllCookies；失败时退回浏览器级 Storage.getCookies。"""
    targets = await get_page_targets(session, port)
    targets.sort(
        key=lambda target: (
            0 if "jw.shiep.edu.cn" in str(target.get("url", "")) else 1,
            0 if "index.action" in str(target.get("url", "")) else 1,
        )
    )
    for target in targets:
        try:
            async with CDPClient(session, target["webSocketDebuggerUrl"]) as cdp:
                result = await cdp.call("Network.getAllCookies", timeout=10)
                cookies = result.get("cookies")
                if isinstance(cookies, list):
                    return cookies
        except Exception:
            continue

    try:
        version = await fetch_json(session, f"http://127.0.0.1:{port}/json/version")
        ws_url = version.get("webSocketDebuggerUrl")
        if ws_url:
            async with CDPClient(session, ws_url) as cdp:
                result = await cdp.call("Storage.getCookies", timeout=10)
                cookies = result.get("cookies")
                if isinstance(cookies, list):
                    return cookies
    except Exception:
        pass
    return []


def _request_urls_from_events(events: list[dict[str, Any]]) -> list[str]:
    urls: list[str] = []
    for event in events:
        if event.get("method") != "Network.requestWillBeSent":
            continue
        request = event.get("params", {}).get("request", {})
        url = str(request.get("url", ""))
        if url and url not in urls:
            urls.append(url)
    return urls


async def collect_network_context(
    session: aiohttp.ClientSession,
    port: int,
    profile_id: str,
) -> tuple[list[str], list[str]]:
    """在自动化浏览器里打开一个批次页面，收集它实际发出的请求 URL 和页面 HTML。"""
    targets = await get_page_targets(session, port)
    if not targets:
        return [], []
    targets.sort(
        key=lambda target: (
            0 if "jw.shiep.edu.cn" in str(target.get("url", "")) else 1,
            0 if "stdElectCourse" in str(target.get("url", "")) else 1,
        )
    )
    target = targets[0]
    try:
        async with CDPClient(session, target["webSocketDebuggerUrl"]) as cdp:
            await cdp.call("Network.enable", timeout=10)
            await cdp.call("Page.enable", timeout=10)
            await cdp.call(
                "Page.navigate",
                {"url": f"{DEFAULT_URL}?electionProfile.id={profile_id}"},
                timeout=15,
            )
            await cdp.drain_events(4.5)
            urls = _request_urls_from_events(cdp.events)
            page_html = ""
            try:
                result = await cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": "document.documentElement ? document.documentElement.outerHTML : ''",
                        "returnByValue": True,
                    },
                    timeout=10,
                )
                page_html = str(result.get("result", {}).get("value", ""))
            except Exception:
                page_html = ""
            return urls, [page_html] if page_html else []
    except Exception:
        return [], []


async def run_browser_mode(output_path: Path, timeout_seconds: float = 600) -> dict[str, Any]:
    async with aiohttp.ClientSession() as session:
        try:
            port = await ensure_browser(session)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        status("已打开浏览器：请在窗口里登录教务系统，登录成功后会自动识别并填入")
        deadline = time.monotonic() + timeout_seconds
        last_notice = ""
        while time.monotonic() < deadline:
            cookie_records = await get_all_cookies(session, port)
            cookies = pick_cookies(cookie_records)
            if cookies_complete(cookies):
                all_cookies = {
                    str(c.get("name", "")): str(c.get("value", ""))
                    for c in cookie_records
                    if "shiep.edu.cn" in str(c.get("domain", "")).lower()
                }
                result = await discover_http(session, cookies, all_cookies=all_cookies)
                if result.get("ok"):
                    status(f"已识别 {len(result['profiles'])} 个选课批次，正在读取批次参数...")
                    first_pid = result["profiles"][0]["profileId"]
                    urls, html_texts = await collect_network_context(session, port, first_pid)
                    if urls or html_texts:
                        extra_texts = [*urls, *html_texts]
                        if result.get("projectId") and result.get("semesterId") and result.get("params_verified"):
                            # 已有验证过的参数，无需覆盖；但如页面出现了更直接的值也继续使用原结果
                            pass
                        else:
                            texts = [*extra_texts]
                            for profile in result["profiles"][:2]:
                                try:
                                    _s, _u, page_html = await http_get(
                                        session,
                                        DEFAULT_URL,
                                        cookies=cookies,
                                        params={"electionProfile.id": profile["profileId"]},
                                    )
                                    if not looks_like_login(page_html, ""):
                                        texts.append(page_html)
                                except Exception:
                                    pass
                            api = await resolve_api_params(session, cookies, texts, cookie_hint=all_cookies)
                            result["projectId"] = api["projectId"] or result.get("projectId", "")
                            result["semesterId"] = api["semesterId"] or result.get("semesterId", "")
                            result["params_verified"] = api["params_verified"]
                            warnings = list(result.get("warnings", []))
                            for warning in api.get("warnings", []):
                                if warning not in warnings:
                                    warnings.append(warning)
                            result["warnings"] = warnings
                    result["mode"] = "browser"
                    return result
                notice = result.get("error", "")
                if result.get("reason") == "login" and notice != last_notice:
                    status("请在弹出的浏览器里完成登录（登录成功后这里会自动继续）...")
                    last_notice = notice
            await asyncio.sleep(1.8)

        return {
            "ok": False,
            "error": "等待登录超时（10 分钟）。请重新点击自动识别，或改用「从剪贴板导入 Cookie」后手动填写。",
        }


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def write_result(output_path: Path, result: dict[str, Any]) -> None:
    try:
        output_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        print(f"写入结果失败：{exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("args", nargs="*")
    parser.add_argument("--cookie-only", action="store_true")
    parsed = parser.parse_args()

    if parsed.cookie_only:
        if len(parsed.args) < 2:
            print("用法：auto_import.py --cookie-only <输入JSON> <输出JSON>", file=sys.stderr)
            return 2
        input_path, output_path = Path(parsed.args[0]), Path(parsed.args[1])
        try:
            cookies = json.loads(input_path.read_text(encoding="utf-8"))
        except Exception as exc:
            write_result(output_path, {"ok": False, "error": f"读取 Cookie 失败：{exc}"})
            return 1

        async def run_cookie_only() -> dict[str, Any]:
            async with aiohttp.ClientSession() as session:
                result = await discover_http(session, cookies)
                if result.get("ok"):
                    result["mode"] = "cookie"
                return result

        result = asyncio.run(run_cookie_only())
        write_result(output_path, result)
        return 0 if result.get("ok") else 1

    if not parsed.args:
        print("用法：auto_import.py <输出JSON路径>", file=sys.stderr)
        return 2
    output_path = Path(parsed.args[0])
    try:
        result = asyncio.run(run_browser_mode(output_path))
    except Exception as exc:
        result = {"ok": False, "error": f"自动识别发生异常：{type(exc).__name__}: {exc}"}
    write_result(output_path, result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
