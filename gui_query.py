"""GUI 后台查询脚本：由 .venv 的 Python 运行，获取全部课程与余量后写入 JSON。"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path


def _parse_week_digest(digest: str) -> list[int]:
    weeks: set[int] = set()
    for part in re.split(r"[,，;；\s]+", digest.strip()):
        if not part:
            continue
        match = re.match(r"^(\d+)(?:\s*[-~—]\s*(\d+))?\s*(单|双)?$", part)
        if not match:
            continue
        start = int(match.group(1))
        end = int(match.group(2) or start)
        parity = match.group(3)
        for week in range(start, end + 1):
            if parity == "单" and week % 2 == 0:
                continue
            if parity == "双" and week % 2 == 1:
                continue
            if week > 0:
                weeks.add(week)
    return sorted(weeks)


def _parse_arrange(course: dict) -> list[dict]:
    """把 arrangeInfo 转成课表可用的时间信息：星期、起止节次、上课周次、教室。"""
    arrangements: list[dict] = []
    raw_items = course.get("arrangeInfo") or []
    if not isinstance(raw_items, list):
        return arrangements
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        try:
            week_day = int(raw.get("weekDay"))
            start_unit = int(raw.get("startUnit"))
            end_unit = int(raw.get("endUnit"))
        except (TypeError, ValueError):
            continue
        if not (1 <= week_day <= 7 and 1 <= start_unit <= end_unit <= 13):
            continue
        digest = str(raw.get("weekStateDigest") or "").strip()
        week_state = str(raw.get("weekState") or "")
        # weekState 第 i 位（从 0 开始）代表第 i 周；第 0 位为占位。
        weeks = [index for index, flag in enumerate(week_state) if flag == "1" and index > 0]
        if not weeks:
            weeks = _parse_week_digest(digest)
        arrangements.append(
            {
                "weekDay": week_day,
                "startUnit": start_unit,
                "endUnit": end_unit,
                "weeks": weeks,
                "weekStateDigest": digest,
                "rooms": str(raw.get("rooms") or ""),
            }
        )
    return arrangements


PROFILE_REQUEST_DELAY = 1.4
RATE_LIMIT_MARKERS = ("过快", "频繁")


async def _fetch_profile_courses(
    session,
    profile_id: str,
    cookies: dict[str, str],
    request_headers: dict[str, str],
) -> tuple[list | None, str]:
    """Fetch one profile's course data, waiting and retrying on EAMS throttling.

    EAMS answers rapid requests with HTTP 200 and an HTML message containing
    "请不要过快点击".  Treating that as "no courses" hides real data, so retry
    with increasing delays.
    """
    from inquire_course_info import parse_course_json

    url = f"https://jw.shiep.edu.cn/eams/stdElectCourse!data.action?profileId={profile_id}"
    last_note = ""
    for attempt in range(1, 5):
        try:
            async with session.get(
                url,
                headers=request_headers,
                cookies=cookies,
                timeout=12,
                ssl=False,
                allow_redirects=False,
            ) as response:
                status = response.status
                text = (await response.read()).decode("utf-8", "replace")
        except Exception as exc:
            last_note = f"请求失败：{type(exc).__name__}: {exc}"
        else:
            if any(marker in text for marker in RATE_LIMIT_MARKERS):
                last_note = "教务系统提示“请不要过快点击”，已自动等待重试"
            elif status == 200 and "lessonJSONs" in text:
                match = re.search(r"\[.*\]", text, re.DOTALL)
                if match:
                    raw_array = match.group()
                    if re.fullmatch(r"\[\s*\]", raw_array):
                        return [], ""
                    try:
                        courses = parse_course_json(raw_array)
                    except Exception as exc:
                        last_note = f"课程数据解析失败：{exc}"
                    else:
                        if courses is not None:
                            return courses, ""
                        last_note = "课程数据解析失败"
                else:
                    last_note = "响应中没有课程数组"
            elif status == 200:
                last_note = "响应不是课程数据（可能是登录页或提示页）"
            else:
                last_note = f"HTTP {status}"
        if attempt < 4:
            await asyncio.sleep(2.0 * attempt)
    return None, last_note


async def _safe_enrollment_data(session, cookies: dict[str, str]):
    from inquire_course_info import get_enrollment_data

    for attempt in range(1, 4):
        enrollments = await get_enrollment_data(session, cookies)
        if enrollments:
            return enrollments
        if attempt < 3:
            await asyncio.sleep(2.0 * attempt)
    return None


def _teacher_text(value: object) -> str:
    if isinstance(value, list):
        names: list[str] = []
        for item in value:
            if isinstance(item, dict):
                name = item.get("name") or item.get("teacherName") or item.get("text")
                if name:
                    names.append(str(name))
            elif item is not None:
                names.append(str(item))
        return "、".join(names)
    if value is None:
        return ""
    return str(value)


async def fetch_all_courses() -> dict:
    import aiohttp

    from config import headers as request_headers
    from config_loader import INQUIRY_USER_DATA
    from inquire_course_info import get_enrollment_data
    from utils import build_connector, ensure_session_active
    import plan_tools

    cookies = INQUIRY_USER_DATA.get("cookies") or {}
    profile_ids = [str(pid).strip() for pid in (INQUIRY_USER_DATA.get("profileId") or []) if str(pid).strip()]
    if not cookies or not profile_ids:
        return {"ok": False, "error": "查询账号的 Cookie 或 profileId 未填写。"}

    connector = build_connector("Inquiry")
    async with aiohttp.ClientSession(connector=connector) as session:
        is_active = await ensure_session_active(session, INQUIRY_USER_DATA)
        if not is_active:
            await asyncio.sleep(2.5)
            is_active = await ensure_session_active(session, INQUIRY_USER_DATA)
        if not is_active:
            return {
                "ok": False,
                "error": "会话激活失败：Cookie 可能已失效、教务系统正在限流，或当前网络无法访问。请稍等几秒后重试；若仍失败，请重新登录更新 Cookie。",
            }

        all_courses: list[dict] = []
        warnings: list[str] = []
        seen: set[tuple[str, str]] = set()

        await asyncio.sleep(1.0)
        for index, profile_id in enumerate(profile_ids):
            if index:
                await asyncio.sleep(PROFILE_REQUEST_DELAY)
            courses, failure_note = await _fetch_profile_courses(
                session, profile_id, cookies, request_headers
            )
            if not courses:
                message = f"profileId {profile_id} 未获取到课程数据"
                if failure_note:
                    message += f"（{failure_note}）"
                warnings.append(message)
                continue
            for course in courses:
                if not isinstance(course, dict):
                    continue
                course_id = str(course.get("id", "")).strip()
                if not course_id:
                    continue
                key = (course_id, profile_id)
                if key in seen:
                    continue
                seen.add(key)
                all_courses.append(
                    {
                        "id": course_id,
                        "no": str(course.get("no", "") or ""),
                        "name": str(course.get("name", "") or ""),
                        "credits": str(course.get("credits", "") or ""),
                        "type": str(course.get("courseTypeName") or course.get("type") or ""),
                        "teacher": _teacher_text(course.get("teachers")),
                        "arrange": _parse_arrange(course),
                        "profileId": profile_id,
                    }
                )

        if not all_courses:
            detail = "；".join(warnings) if warnings else "没有返回任何课程"
            return {
                "ok": False,
                "error": (
                    f"没有获取到任何课程（{detail}）。\n\n"
                    "可能原因：所选批次尚未开放选课或当前没有可选课程（此时开选后再搜索即可）；"
                    "如果选课已经开放，请检查 Cookie 是否过期、profileId 是否属于当前轮次。"
                ),
            }

        await asyncio.sleep(1.0)
        enrollments = await _safe_enrollment_data(session, cookies)
        if not enrollments:
            return {
                "ok": False,
                "error": "已拿到课程列表，但未获取到选课人数。请检查 projectId 和 semesterId 是否填写正确。",
            }

        for item in all_courses:
            info = enrollments.get(item["id"]) or {}
            item["enrolled"] = info.get("sc", "N/A")
            item["limit"] = info.get("lc", "N/A")

        plan_bundle: dict
        try:
            plan_bundle = await plan_tools.fetch_plan_bundle(session, cookies)
        except Exception as exc:
            plan_bundle = {
                "ok": False,
                "error": f"读取培养计划时发生异常：{type(exc).__name__}: {exc}",
            }

        return {
            "ok": True,
            "courses": all_courses,
            "warnings": warnings,
            "plan": plan_bundle,
        }


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    output_path = Path(sys.argv[1])
    try:
        result = asyncio.run(fetch_all_courses())
    except Exception as exc:  # 后台脚本需要把错误带回 GUI，而不是直接崩溃
        result = {"ok": False, "error": f"查询时发生异常：{type(exc).__name__}: {exc}"}
    try:
        output_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
