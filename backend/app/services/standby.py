"""应急留守共用规则：留守授权只覆盖预案原岗与所列时段，接班必须先完成培训。

本模块不持有业务数据，只把「谁能接班」的判断集中在一处，供应急预案、
志愿者分配和应急接班接口复用，避免各处实现出现口径差异。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# 预案进入这些状态后才算「值守中」，可办理接班、交班或派发下一笔任务。
STANDBY_STATUSES = ("值守中", "待接班", "已接班")
# 可以办理接班的来源状态。
TAKEOVER_STATUSES = ("值守中", "待接班")
# 志愿者培训情况中出现这些字样说明培训尚未完成。
UNFINISHED_TRAINING = ("未培训", "培训中", "未完成", "待培训")
# 已受训的表述。
FINISHED_TRAINING = ("已完成", "已培训", "完成", "合格")
# 培训要求文本里可以忽略的通用词，余下部分视为要求的培训关键字（如「急救」）。
_GENERIC_WORDS = ("培训", "已完成", "完成", "合格", "要求", "需", "须", "持证")
_SLOT_SPLIT = re.compile(r"[、,，;；]")
_SLOT_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2})(?:\s+(\d{1,2}:\d{2})(?:\s*[~-]\s*(\d{1,2}:\d{2}))?)?\s*$"
)


def split_slots(text: str | None) -> list[str]:
    """把「2026-09-01、2026-09-02 09:00-11:00」拆成独立的时段。"""
    return [part.strip() for part in _SLOT_SPLIT.split(text or "") if part.strip()]


def parse_slot(text: str) -> tuple[str, str, str] | None:
    """解析「YYYY-MM-DD[ HH:MM[-HH:MM]]」，无法解析时返回 None。"""
    match = _SLOT_RE.match(text or "")
    if not match:
        return None
    return match.group(1), match.group(2) or "", match.group(3) or ""


def _minutes(text: str) -> int:
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def _day_bounds(slot: tuple[str, str, str]) -> tuple[str, int, int]:
    date, start, end = slot
    return date, _minutes(start or "00:00"), _minutes(end or start or "23:59")


def slot_covers(plan_slot: str, volunteer_slot: str) -> bool:
    """志愿者的服务时段是否覆盖预案所列时段。

    同一天内，志愿者时段可以比预案时段宽（整天覆盖 09:00-11:00），
    但不能窄，也不能跨日期；无法解析时按字符串严格相等判断。
    """
    plan = parse_slot(plan_slot)
    volunteer = parse_slot(volunteer_slot)
    if plan is None or volunteer is None:
        return plan_slot.strip() == volunteer_slot.strip()
    plan_date, plan_start, plan_end = _day_bounds(plan)
    volunteer_date, volunteer_start, volunteer_end = _day_bounds(volunteer)
    return (
        plan_date == volunteer_date
        and volunteer_start <= plan_start
        and volunteer_end >= plan_end
    )


def window_matches(volunteer: dict[str, Any], plan: dict[str, Any]) -> bool:
    """志愿者服务时段必须覆盖预案所列留守时段的每一段。"""
    plan_slots = split_slots(str(plan.get("留守时段") or ""))
    volunteer_slots = split_slots(str(volunteer.get("服务时段") or ""))
    if not plan_slots or not volunteer_slots:
        return False
    return all(
        any(slot_covers(plan_slot, slot) for slot in volunteer_slots)
        for plan_slot in plan_slots
    )


def training_keywords(plan: dict[str, Any]) -> list[str]:
    """从预案的培训要求中提取具体要求（如「急救」），通用字样不计。"""
    requirement = str(plan.get("培训要求") or "")
    for word in _GENERIC_WORDS:
        requirement = requirement.replace(word, " ")
    return [token for token in re.split(r"[\s、,，;；/]+", requirement) if token]


def training_completed(volunteer: dict[str, Any], plan: dict[str, Any]) -> bool:
    """未完成培训的人不能上急救联络岗；预案另列培训要求时按关键字核对。"""
    record = str(volunteer.get("培训情况") or "").strip()
    if not record or any(word in record for word in UNFINISHED_TRAINING):
        return False
    if not any(word in record for word in FINISHED_TRAINING):
        return False
    keywords = training_keywords(plan)
    if keywords and not any(keyword in record for keyword in keywords):
        return False
    return True


def post_matches(volunteer: dict[str, Any], plan: dict[str, Any]) -> bool:
    """留守授权只针对原岗：志愿者的服务岗位必须是预案的留守岗位。"""
    post = str(plan.get("留守岗位") or "").strip()
    return bool(post) and str(volunteer.get("服务岗位") or "").strip() == post


def qualification_error(
    volunteer: dict[str, Any] | None, plan: dict[str, Any], name: str
) -> str | None:
    """返回不能接班的原因；可接班时返回 None。"""
    if volunteer is None:
        return f"志愿者「{name}」不存在或尚未确认"
    if str(volunteer.get("status") or "") != "已确认":
        return f"志愿者「{name}」尚未确认，不能接班"
    if not training_completed(volunteer, plan):
        keywords = training_keywords(plan)
        requirement = "、".join(keywords) if keywords else "岗位培训"
        return (
            f"志愿者「{name}」的培训情况为「{volunteer.get('培训情况') or '未填写'}」，"
            f"未完成{requirement}培训，不能上「{plan.get('留守岗位') or '值守'}」岗"
        )
    if not post_matches(volunteer, plan):
        return (
            f"志愿者「{name}」的服务岗位为「{volunteer.get('服务岗位') or '未填写'}」，"
            f"留守授权只针对原岗「{plan.get('留守岗位') or '未填写'}」"
        )
    if not window_matches(volunteer, plan):
        return (
            f"志愿者「{name}」的服务时段为「{volunteer.get('服务时段') or '未填写'}」，"
            f"不在预案所列时段「{plan.get('留守时段') or '未填写'}」的授权范围"
        )
    return None


class StandbyService:
    """围绕一份应急预案记录计算可接班名单和值守空态。"""

    def volunteers(self) -> list[dict[str, Any]]:
        # 延迟导入，避免服务注册表在导入期形成环。
        from app.store import store

        return store.rows("volunteer")

    def find_volunteer(self, name: str) -> dict[str, Any] | None:
        name = (name or "").strip()
        if not name:
            return None
        return next(
            (row for row in self.volunteers()
             if str(row.get("姓名") or "").strip() == name),
            None,
        )

    def candidates(
        self, plan: dict[str, Any], exclude: Iterable[str] = ()
    ) -> list[dict[str, Any]]:
        """列出可确认的接班人选，按姓名去重并排除当前值守人员。"""
        excluded = {str(name).strip() for name in exclude}
        excluded.add(str(plan.get("留守人员") or "").strip())
        seen: dict[str, dict[str, Any]] = {}
        for volunteer in self.volunteers():
            name = str(volunteer.get("姓名") or "").strip()
            if not name or name in excluded or name in seen:
                continue
            if qualification_error(volunteer, plan, name) is None:
                seen[name] = {
                    "姓名": name,
                    "服务岗位": volunteer.get("服务岗位"),
                    "服务时段": volunteer.get("服务时段"),
                    "培训情况": volunteer.get("培训情况"),
                }
        return sorted(seen.values(), key=lambda item: item["姓名"])

    def is_standby(self, plan: dict[str, Any]) -> bool:
        return str(plan.get("status") or "") in STANDBY_STATUSES

    def awaiting_successor(self, plan: dict[str, Any]) -> bool:
        return self.is_standby(plan) and not str(plan.get("接班人员") or "").strip()

    def empty_state(self, plan: dict[str, Any]) -> dict[str, Any] | None:
        """无人接班时给出可继续办理的空态，而不是让派发直接失败。"""
        if not self.awaiting_successor(plan):
            return None
        candidates = self.candidates(plan)
        session = str(plan.get("关联场次") or "").strip()
        target = f"关联场次「{session}」" if session else "关联场次"
        post = plan.get("留守岗位") or "未填写"
        if candidates:
            message = (
                f"值守岗「{post}」暂无接班人员，可确认人选："
                f"{'、'.join(str(item['姓名']) for item in candidates)}；"
                f"{target}仍可继续派发。"
            )
            next_action = "takeover"
        else:
            message = (
                f"值守岗「{post}」暂无接班人员，也没有符合培训要求与时段的志愿者；"
                f"{target}留待合格人员报到后再办理。"
            )
            next_action = "await_report"
        return {
            "code": "awaiting_successor",
            "message": message,
            "next_action": next_action,
            "candidates": candidates,
        }

    def derived(self, plan: dict[str, Any]) -> dict[str, Any]:
        """把预案记录整理成带空态的应急留守视图。"""
        standby = self.is_standby(plan)
        return {
            "plan_id": plan.get("id"),
            "预案场景": plan.get("预案场景"),
            "关联场次": plan.get("关联场次"),
            "留守岗位": plan.get("留守岗位"),
            "留守时段": plan.get("留守时段"),
            "留守人员": plan.get("留守人员"),
            "接班人员": plan.get("接班人员") or None,
            "培训要求": plan.get("培训要求"),
            "派发状态": plan.get("派发状态"),
            "state": plan.get("status"),
            "standby": standby,
            "awaiting_successor": self.awaiting_successor(plan),
            "empty_state": self.empty_state(plan),
            "candidates": self.candidates(plan) if standby else [],
            "到岗回执": list(plan.get("到岗回执") or []),
            "派发记录": list(plan.get("派发记录") or []),
            "未完成联络": list(plan.get("未完成联络") or []),
            "接班时间": plan.get("接班时间"),
            "交接记录": list(plan.get("交接记录") or []),
        }


standby_service = StandbyService()
