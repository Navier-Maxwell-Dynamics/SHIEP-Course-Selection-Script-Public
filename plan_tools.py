"""Reader for the student training plan and plan-completion pages.

The EAMS pages are server-rendered HTML, but the tables are nested and use
Chinese text throughout.  This module keeps the parser dependency-free so it
can run in the same small virtual environment as the course query script.
"""

from __future__ import annotations

import html as html_lib
import re
from html.parser import HTMLParser
from typing import Any

EAMS_BASE = "https://jw.shiep.edu.cn/eams/"
PLAN_URL = EAMS_BASE + "myPlan.action"
COMPLETION_URL = EAMS_BASE + "myPlanCompl.action"

_CN_SECTION_RE = re.compile(r"^[一二三四五六七八九十]+\s*")
_SUB_LABELS = {
    "大学体育类",
    "人文社科类",
    "思政教育类",
    "艺术审美类",
    "创新创业类",
    "交叉融合课",
    "个性化拓展",
}
_ELECTIVE_WORDS = (
    "能源电力特色类",
    "通识选修",
    "专业选修",
    "专业类(限选)",
    "专业类（限选）",
    "交叉融合",
    "个性化拓展",
    "交叉拓展",
)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(value or "")).strip()


def _number(value: Any) -> float | None:
    if value is None:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", _clean(str(value)))
    if not match:
        return None
    try:
        return float(match.group())
    except ValueError:
        return None


class _TableParser(HTMLParser):
    """Small HTML table reader that also tolerates nested tables and <th>."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {name: value or "" for name, value in attrs}
        if tag in ("script", "style"):
            self._skip += 1
            return
        if tag == "table":
            table = {"attrs": attrs_dict, "rows": []}
            self.tables.append(table)
            self._stack.append(table)
        elif tag == "tr" and self._stack:
            self._row = []
            self._stack[-1]["rows"].append(self._row)
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            if self._skip:
                self._skip -= 1
            return
        if tag in ("td", "th"):
            if self._cell is not None and self._row is not None:
                self._row.append(_clean("".join(self._cell)))
            self._cell = None
        elif tag == "tr":
            self._row = None
        elif tag == "table" and self._stack:
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)


def parse_tables(page_html: str) -> list[dict[str, Any]]:
    parser = _TableParser()
    parser.feed(page_html)
    return parser.tables


def _plain_text(page_html: str) -> str:
    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", page_html, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return _clean(text)


def _strip_course_number(name: str) -> str:
    # The plan table prefixes names with an Excel-like row number ("1 人工智能基础").
    return re.sub(r"^\s*\d+\s+", "", _clean(name))


def parse_plan(page_html: str) -> dict[str, Any]:
    """Parse myPlan.action into courses + visible credit requirements."""
    target = None
    for table in parse_tables(page_html):
        table_id = str(table.get("attrs", {}).get("id", ""))
        if re.fullmatch(r"planInfoTable\d+", table_id):
            target = table
            break
    if target is None:
        return {"ok": False, "error": "没有在页面中找到培养方案课程表。"}

    courses: list[dict[str, Any]] = []
    requirements: list[dict[str, Any]] = []
    total_required: float | None = None
    seen_codes: set[str] = set()

    for row in target.get("rows", []):
        if not row:
            continue
        first = _clean(row[0])
        if first == "分类" or first == "备注":
            continue
        if len(row) >= 19 and re.fullmatch(r"\d{5,}", _clean(row[1])):
            code = _clean(row[1])
            if code in seen_codes:
                continue
            seen_codes.add(code)
            semesters = [
                index + 1
                for index in range(8)
                if 11 + index < len(row) and "√" in row[11 + index]
            ]
            courses.append(
                {
                    "code": code,
                    "name": _strip_course_number(row[2]),
                    "category": first,
                    "credits": _number(row[4]) or 0.0,
                    "semesters": semesters,
                    "department": _clean(row[19]) if len(row) > 19 else "",
                    "note": _clean(row[20]) if len(row) > 20 else "",
                }
            )
            continue

        if len(row) >= 3 and _clean(row[1]) in ("学分小计", "应修学分"):
            credits = _number(row[2])
            if credits is not None:
                requirements.append(
                    {"category": first, "label": _clean(row[1]), "credits": credits, "row": row[:10]}
                )
        elif len(row) >= 4 and _clean(row[1]) in _SUB_LABELS:
            credits = _number(row[3])
            if credits is not None:
                requirements.append(
                    {"category": first, "label": _clean(row[1]), "credits": credits, "row": row[:10]}
                )
        if first == "全程总计":
            value = _number(row[2]) if len(row) > 2 else None
            if value is not None:
                total_required = value

    title = ""
    plain = _plain_text(page_html)
    match = re.search(r"(本科\s+[^。；]{0,120}?专业培养计划\s*\(\d{4}\))", plain)
    if match:
        title = match.group(1)
    if not title:
        match = re.search(r"([^。；]{0,80}专业培养计划\s*\(\d{4}\))", plain)
        if match:
            title = match.group(1).strip(" ")

    return {
        "ok": True,
        "title": title,
        "total_required": total_required,
        "requirements": requirements,
        "courses": courses,
    }


def parse_completion(page_html: str) -> dict[str, Any]:
    """Parse myPlanCompl.action: audit info, requirement groups, course statuses."""
    tables = parse_tables(page_html)
    info: dict[str, str] = {}
    for table in tables:
        attrs = table.get("attrs", {})
        if attrs.get("class") != "infoTable":
            continue
        for row in table.get("rows", []):
            for index in range(0, len(row) - 1, 2):
                key = _clean(row[index]).rstrip(":：")
                value = _clean(row[index + 1])
                if key:
                    info[key] = value
        break

    target_rows: list[list[str]] = []
    for table in tables:
        attrs = table.get("attrs", {})
        if attrs.get("class") != "formTable":
            continue
        rows = table.get("rows", [])
        if rows and rows[0] and _clean(rows[0][0]) == "课程":
            target_rows = rows
            break

    if not target_rows:
        return {
            "ok": False,
            "error": "没有在页面中找到“计划完成情况”表格（登录可能已过期，或该账号没有培养方案）。",
        }

    groups: list[dict[str, Any]] = []
    courses: dict[str, dict[str, Any]] = {}
    current_section = ""
    current_sub = ""

    def add_group(section: str, sub: str, row: list[str]) -> dict[str, Any]:
        required = _number(row[1]) if len(row) > 1 else None
        completed = _number(row[2]) if len(row) > 2 else None
        remainder = _clean(row[4]) if len(row) > 4 else ""
        if not remainder and len(row) > 3:
            remainder = _clean(row[3])
        group = {
            "section": section,
            "sub": sub,
            "required": required,
            "completed": completed,
            "remainder": remainder,
            "course_codes": [],
        }
        groups.append(group)
        return group

    for row in target_rows:
        if not row:
            continue
        first = _clean(row[0])
        if first == "课程":
            continue
        if _CN_SECTION_RE.match(first):
            current_section = _CN_SECTION_RE.sub("", first).strip()
            current_sub = ""
            add_group(current_section, "", row)
            continue
        if first.startswith("(") or first.startswith("（"):
            current_sub = first.strip()
            add_group(current_section, current_sub, row)
            continue
        if (
            len(row) >= 8
            and re.fullmatch(r"\d+", first)
            and re.fullmatch(r"\d{5,}", _clean(row[1]))
        ):
            code = _clean(row[1])
            entry = {
                "code": code,
                "name": _clean(row[2]),
                "credits": _number(row[3]) or 0.0,
                "completed": _number(row[4]) or 0.0,
                "grade": _clean(row[5]),
                "passed": _clean(row[6]) == "是",
                "note": _clean(row[7]),
                "section": current_section,
                "sub": current_sub,
            }
            courses[code] = entry
            if groups:
                groups[-1]["course_codes"].append(code)

    requirement_text = info.get("要求学分/实修学分", "")
    total_required = earned = None
    match = re.search(r"([\d.]+)\s*/\s*([\d.]+)", requirement_text)
    if match:
        total_required = _number(match.group(1))
        earned = _number(match.group(2))
    gpa = _number(info.get("GPA"))
    return {
        "ok": True,
        "info": info,
        "total_required": total_required,
        "earned": earned,
        "gpa": gpa,
        "groups": groups,
        "courses": courses,
    }


async def fetch_plan_bundle(session: Any, cookies: dict[str, str]) -> dict[str, Any]:
    """Fetch and parse both training-plan pages with the logged-in session."""
    import aiohttp

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Referer": EAMS_BASE + "index.action",
    }

    async def get_page(url: str) -> str:
        async with session.get(
            url,
            cookies=cookies,
            headers=headers,
            ssl=False,
            timeout=aiohttp.ClientTimeout(total=25),
        ) as response:
            raw = await response.read()
            text = raw.decode("utf-8", "replace")
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            return text

    warnings: list[str] = []

    plan: dict[str, Any] | None = None
    try:
        plan_result = parse_plan(await get_page(PLAN_URL))
        if plan_result.get("ok"):
            plan = plan_result
        else:
            warnings.append(f"培养方案课程表：{plan_result.get('error', '读取失败')}")
    except Exception as exc:
        warnings.append(f"培养方案课程表读取失败：{type(exc).__name__}: {exc}")

    completion: dict[str, Any] | None = None
    try:
        completion_result = parse_completion(await get_page(COMPLETION_URL))
        if completion_result.get("ok"):
            completion = completion_result
        else:
            warnings.append(f"计划完成情况：{completion_result.get('error', '读取失败')}")
    except Exception as exc:
        warnings.append(f"计划完成情况读取失败：{type(exc).__name__}: {exc}")

    if plan is None and completion is None:
        return {
            "ok": False,
            "error": "；".join(warnings) if warnings else "读取培养计划和计划完成情况失败。",
            "warnings": warnings,
        }

    return {
        "ok": True,
        "plan": plan,
        "completion": completion,
        "warnings": warnings,
    }


def _find_group(
    completion: dict[str, Any] | None,
    keyword: str,
    *,
    sub_only: bool = False,
) -> dict[str, Any] | None:
    if not completion:
        return None
    for group in completion.get("groups", []):
        sub = group.get("sub") or ""
        section = group.get("section") or ""
        if sub_only:
            if keyword in sub:
                return group
        elif keyword in section:
            return group
    return None


def energy_credit_target(plan: dict[str, Any] | None, completion: dict[str, Any] | None) -> float:
    group = _find_group(completion, "能源电力特色类")
    if group and group.get("required") is not None:
        return float(group["required"])
    if plan:
        for requirement in plan.get("requirements", []):
            if "能源电力特色类" in requirement.get("category", ""):
                return float(requirement.get("credits") or 0)
    return 2.0


def pe_requirement(completion: dict[str, Any] | None) -> dict[str, Any] | None:
    group = _find_group(completion, "大学体育类", sub_only=True)
    if group:
        return group
    return _find_group(completion, "大学体育类")


SEM2_ENGLISH_CODES = {"2900210", "2900166", "2900211"}
TARGET_ENGLISH_BY_LEVEL = {"A": "2900210", "B": "2900166", "C": "2900211"}


def english_level(completion: dict[str, Any] | None) -> str | None:
    """Infer the student's current College English level from completion rows.

    Example: 大学英语B读写 / 大学英语B听说 in progress -> "B".  The current
    semester's in-progress English is used only to determine which English
    track continues next semester, not to skip English altogether.
    """
    if not completion:
        return None
    scores: dict[str, int] = {}
    for course in completion.get("courses", {}).values():
        match = re.search(r"大学英语\s*([ABC])", str(course.get("name", "")))
        if not match:
            continue
        weight = 0
        if "在读" in str(course.get("note", "")):
            weight = 2
        elif course.get("passed"):
            weight = 1
        if weight:
            level = match.group(1)
            scores[level] = scores.get(level, 0) + weight
    if not scores:
        return None
    return max(scores, key=lambda level: scores[level])


def _english_active(completion: dict[str, Any] | None) -> bool:
    if not completion:
        return False
    for course in completion.get("courses", {}).values():
        name = str(course.get("name", ""))
        if "英语" not in name:
            continue
        if course.get("passed") or "在读" in str(course.get("note", "")):
            return True
    return False


def _is_elective_category(category: str) -> bool:
    return any(word in category for word in _ELECTIVE_WORDS)


def _short_category(category: str) -> str:
    mapping = {
        "能源电力特色类": "能源特色",
        "通识选修课程": "通识选修",
        "专业选修课": "专业选修",
        "专业类(限选)": "专业限选",
        "交叉拓展教育": "交叉拓展",
    }
    for key, value in mapping.items():
        if key in category:
            return value
    return category[:8]


def annotate_course(
    course: dict[str, Any],
    plan: dict[str, Any] | None,
    completion: dict[str, Any] | None,
    target_semester: int = 2,
) -> dict[str, Any]:
    """Return a UI-friendly plan status for one offered course section.

    When the completion page (myPlanCompl.action) is available it is the
    authority: courses listed there as not passed / not in progress are the
    ones to take.  The plan table is only used for labels, target-semester
    information and as a fallback when completion data is unavailable.
    """
    code = str(course.get("no", "")).split(".")[0].strip()
    course_type = str(course.get("type", ""))
    name = str(course.get("name", ""))

    plan_course = None
    if plan:
        for item in plan.get("courses", []):
            if item.get("code") == code:
                plan_course = item
                break

    plan_category = str((plan_course or {}).get("category", ""))
    semesters = list((plan_course or {}).get("semesters", []))
    plan_credits = float((plan_course or {}).get("credits") or 0)
    comp_course = (completion or {}).get("courses", {}).get(code)

    def completed_result(section: str, category: str) -> dict[str, Any]:
        return {
            "in_plan": True,
            "category": category,
            "semesters": semesters,
            "status": "completed",
            "label": "已修通过",
            "detail": f"培养计划完成情况：{section} 已修通过",
            "credits": plan_credits or float((comp_course or {}).get("credits") or 0),
            "suggested": False,
        }

    # Individual courses that appear on myPlanCompl.action are authoritative.
    if comp_course:
        if comp_course.get("passed"):
            grade = comp_course.get("grade") or ""
            result = completed_result(str(comp_course.get("section") or ""), plan_category)
            if grade:
                result["detail"] += f"（成绩 {grade}）"
            return result
        if "在读" in str(comp_course.get("note", "")):
            return {
                "in_plan": True,
                "category": plan_category or str(comp_course.get("section") or ""),
                "semesters": semesters,
                "status": "in_progress",
                "label": "在读·无需再选",
                "detail": "培养计划完成情况显示该课程当前在读",
                "credits": plan_credits or float(comp_course.get("credits") or 0),
                "suggested": False,
            }

        sem_text = ",".join(str(semester) for semester in semesters)
        if semesters and target_semester in semesters:
            status = "required_now"
            label = f"计划第{target_semester}学期必修"
        elif semesters and any(semester and semester < target_semester for semester in semesters):
            status = "required_remaining"
            label = f"计划第{sem_text}学期·未修"
        elif semesters:
            # Unpassed but explicitly scheduled for a later semester; not this term.
            return {
                "in_plan": True,
                "category": plan_category or str(comp_course.get("section") or ""),
                "semesters": semesters,
                "status": "later",
                "label": f"计划第{min(semesters)}学期",
                "detail": f"培养计划完成情况显示尚未修读，但培养方案安排在第{sem_text}学期",
                "credits": plan_credits or float(comp_course.get("credits") or 0),
                "suggested": False,
            }
        else:
            status = "required_now"
            label = "完成情况·未修"
        detail = "培养计划完成情况显示该课程未修"
        if sem_text:
            detail += f"（培养方案第{sem_text}学期）"
        return {
            "in_plan": True,
            "category": plan_category or str(comp_course.get("section") or ""),
            "semesters": semesters,
            "status": status,
            "label": label,
            "detail": detail,
            "credits": plan_credits or float(comp_course.get("credits") or 0),
            "suggested": True,
        }

    completion_ready = bool(
        completion and (completion.get("courses") or completion.get("groups"))
    )

    # Completion page is the primary source whenever it was read successfully.
    if completion_ready:
        category_text = f"{course_type} {plan_category} {name}"

        # The completion page reflects the *current* semester.  A current
        # in-progress English course must not hide next semester's English
        # continuation.  Map the student's current level to the plan-table
        # semester-2 English course: A -> 大学英语A写作, B -> 能源电力英语,
        # C -> 大学英语C读写（2）.
        target_english_semester = bool(
            target_semester in semesters
            or (not semesters and "通识必修课程" in course_type)
        )
        if code in SEM2_ENGLISH_CODES and target_english_semester:
            level = english_level(completion)
            target_code = TARGET_ENGLISH_BY_LEVEL.get(level or "")
            if target_code is None:
                return {
                    "in_plan": True,
                    "category": plan_category or "通识必修课程",
                    "semesters": semesters,
                    "status": "required_now",
                    "label": f"计划第{target_semester}学期英语",
                    "detail": "尚未识别出英语分级；请按自己的英语等级选择对应的第2学期英语课",
                    "credits": plan_credits,
                    "suggested": True,
                }
            if code == target_code:
                matched_name = {value: key for key, value in TARGET_ENGLISH_BY_LEVEL.items()}.get(code, "")
                return {
                    "in_plan": True,
                    "category": plan_category or "通识必修课程",
                    "semesters": semesters,
                    "status": "required_now",
                    "label": f"计划第{target_semester}学期英语",
                    "detail": (
                        f"依据你当前大学英语{matched_name}级（当前学期在读），"
                        f"下学期对应的英语必修课为《{name}》"
                    ),
                    "credits": plan_credits,
                    "suggested": True,
                }
            matched_level = {value: key for key, value in TARGET_ENGLISH_BY_LEVEL.items()}.get(code, "")
            return {
                "in_plan": True,
                "category": plan_category or "通识必修课程",
                "semesters": semesters,
                "status": "other_level",
                "label": "其他英语分级",
                "detail": (
                    f"该课程对应大学英语{matched_level}级；你当前是大学英语{level or '?'}级，"
                    "不需要选择其他分级"
                ),
                "credits": plan_credits,
                "suggested": False,
            }

        if "通识必修课程" in course_type and "英语" in name and _english_active(completion):
            return {
                "in_plan": bool(plan_course),
                "category": plan_category or "通识必修课程",
                "semesters": semesters,
                "status": "english_done",
                "label": "英语分级无需选",
                "detail": "培养计划完成情况显示你的大学英语课程已在读/通过，无需再选其他英语分级课",
                "suggested": False,
            }

        if "能源电力特色类" in category_text:
            group = _find_group(completion, "能源电力特色类")
            required = float((group or {}).get("required") or 0)
            completed = float((group or {}).get("completed") or 0)
            if group is not None and required > 0 and completed >= required:
                return {
                    "in_plan": True,
                    "category": "能源电力特色类",
                    "semesters": semesters,
                    "status": "elective_done",
                    "label": "能源特色·已满足",
                    "detail": "能源电力特色类的学分要求已经修满",
                    "credits": plan_credits,
                    "suggested": False,
                }
            target = energy_credit_target(plan, completion)
            return {
                "in_plan": True,
                "category": "能源电力特色类",
                "semesters": semesters,
                "status": "elective",
                "label": f"能源特色·应修{target:g}分",
                "detail": "培养计划完成情况要求“能源电力特色类”修满对应学分；同一课程只选一个教学班",
                "credits": plan_credits,
                "suggested": True,
            }

        if "通识必修课程" in course_type and name.startswith("体育"):
            pe = pe_requirement(completion)
            required = float((pe or {}).get("required") or 0)
            completed = float((pe or {}).get("completed") or 0)
            if pe is None or required <= 0 or completed < required:
                return {
                    "in_plan": True,
                    "category": "通识必修课程·大学体育类",
                    "semesters": semesters or [target_semester],
                    "status": "pe",
                    "label": "大学体育·选1门",
                    "detail": "培养计划完成情况：大学体育类尚未修满；每学期按体育项目选择一门",
                    "suggested": True,
                }
            return {
                "in_plan": True,
                "category": "通识必修课程·大学体育类",
                "semesters": semesters or [target_semester],
                "status": "elective_done",
                "label": "大学体育·已满足",
                "detail": "大学体育类学分要求已修满",
                "suggested": False,
            }

        group = None
        display = ""
        if "通识选修" in category_text:
            group = _find_group(completion, "通识选修课程")
            display = "通识选修"
        elif "交叉融合" in category_text:
            group = _find_group(completion, "交叉融合课", sub_only=True)
            display = "交叉融合课"
        elif "个性化" in category_text:
            group = _find_group(completion, "个性化拓展", sub_only=True)
            display = "个性化拓展"
        elif "专业选修" in category_text or "专业类(限选)" in category_text:
            group = _find_group(completion, "专业类(限选)")
            display = "专业限选"
        if group is not None and display:
            required = float(group.get("required") or 0)
            completed = float(group.get("completed") or 0)
            if required > 0 and completed >= required:
                return {
                    "in_plan": True,
                    "category": plan_category or display,
                    "semesters": semesters,
                    "status": "elective_done",
                    "label": f"{display}·已满足",
                    "detail": f"{display} 的学分要求已经修满",
                    "credits": plan_credits,
                    "suggested": False,
                }
            if required > 0:
                return {
                    "in_plan": True,
                    "category": plan_category or display,
                    "semesters": semesters,
                    "status": "elective",
                    "label": f"{display}·应修{required:g}分",
                    "detail": f"培养计划完成情况要求 {display} 修满对应学分；本批次可选课程请按课表时间选择",
                    "credits": plan_credits,
                    "suggested": True,
                }

        # A regular plan course scheduled for the target semester remains
        # required even if the current-semester completion page has not yet
        # listed it (for example next semester's English continuation).
        if (
            plan_course
            and target_semester in semesters
            and not _is_elective_category(plan_category)
        ):
            return {
                "in_plan": True,
                "category": plan_category,
                "semesters": semesters,
                "status": "required_now",
                "label": f"计划第{target_semester}学期必修",
                "detail": f"{plan_category}，培养方案安排在第{target_semester}学期",
                "credits": plan_credits,
                "suggested": True,
            }

        return {
            "in_plan": False,
            "category": plan_category,
            "semesters": semesters,
            "status": "not_needed",
            "label": "无需选择",
            "detail": "培养计划完成情况中没有列出这门待修课程，或对应要求已满足",
            "suggested": False,
        }

    # ---- Fallback when myPlanCompl.action could not be read ----
    if "通识必修课程" in course_type and "英语" in name and _english_active(completion):
        return {
            "in_plan": bool(plan_course),
            "category": plan_category or "通识必修课程",
            "semesters": semesters,
            "status": "english_done",
            "label": "英语分级无需选",
            "detail": "培养计划完成情况显示你的大学英语课程已在读/通过，无需再选其他英语分级课",
            "suggested": False,
        }

    if plan_course:
        if _is_elective_category(plan_category):
            group_keyword = "能源电力特色类" if "能源电力特色类" in plan_category else plan_category.split("(")[0].split("（")[0]
            group = _find_group(completion, group_keyword)
            if (
                group
                and (group.get("required") or 0) > 0
                and (group.get("completed") or 0) >= (group.get("required") or 0)
            ):
                return {
                    "in_plan": True,
                    "category": plan_category,
                    "semesters": semesters,
                    "status": "elective_done",
                    "label": f"{_short_category(plan_category)}·已满足",
                    "detail": f"{plan_category} 的学分要求已经修满",
                    "credits": plan_credits,
                    "suggested": False,
                }
            target = energy_credit_target(plan, completion) if "能源电力特色类" in plan_category else None
            suffix = f"·应修{target:g}分" if target is not None else ""
            sem_text = (
                f"计划第{target_semester}学期"
                if target_semester in semesters
                else f"计划第{','.join(map(str, semesters)) or '?'}学期"
            )
            return {
                "in_plan": True,
                "category": plan_category,
                "semesters": semesters,
                "status": "elective",
                "label": f"{_short_category(plan_category)}{suffix}",
                "detail": f"{plan_category}，{sem_text}；同一课程只选一个教学班",
                "credits": plan_credits,
                "suggested": True,
            }
        if target_semester in semesters:
            return {
                "in_plan": True,
                "category": plan_category,
                "semesters": semesters,
                "status": "required_now",
                "label": f"计划第{target_semester}学期必修",
                "detail": f"{plan_category}，培养计划第{target_semester}学期",
                "credits": plan_credits,
                "suggested": True,
            }
        earlier = [semester for semester in semesters if semester and semester < target_semester]
        if earlier:
            sem_text = ",".join(str(semester) for semester in semesters)
            return {
                "in_plan": True,
                "category": plan_category,
                "semesters": semesters,
                "status": "required_remaining",
                "label": f"计划第{sem_text}学期·未修",
                "detail": f"{plan_category}，培养计划第{sem_text}学期；当前尚未修读，可在本批次补选",
                "credits": plan_credits,
                "suggested": True,
            }
        later = min(semesters) if semesters else None
        return {
            "in_plan": True,
            "category": plan_category,
            "semesters": semesters,
            "status": "later",
            "label": f"计划第{later}学期" if later else "计划后续学期",
            "detail": f"{plan_category}，属于后续学期课程",
            "credits": plan_credits,
            "suggested": False,
        }

    # Physical education is represented by a requirement group rather than by
    # individual course codes in the plan table.
    if "通识必修课程" in course_type and name.startswith("体育"):
        pe = pe_requirement(completion)
        if pe is None or (pe.get("required") or 0) > (pe.get("completed") or 0):
            return {
                "in_plan": True,
                "category": "通识必修课程·大学体育类",
                "semesters": [target_semester],
                "status": "pe",
                "label": "大学体育·选1门",
                "detail": "通识必修课程·大学体育类要求；每学期按体育项目选择一门",
                "suggested": True,
            }

    return {
        "in_plan": False,
        "category": "",
        "semesters": [],
        "status": "not_in_plan",
        "label": "非培养计划",
        "detail": "当前培养计划表中没有这门课",
        "suggested": False,
    }
