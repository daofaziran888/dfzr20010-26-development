"""志愿者分配领域服务：分配岗位时核对应急留守单的培训与时段授权。

普通岗位沿用通用流程；一旦岗位命中应急留守单的留守岗位，就必须满足
「已完成培训」与「服务时段覆盖预案所列时段」两项，未完成培训的人不能
被分配到急救联络岗。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.standby import (
    STANDBY_STATUSES,
    post_matches,
    qualification_error,
    standby_service,
    training_completed,
    window_matches,
)
from app.store import store


class VolunteerService(BaseModuleService):
    MODULE = "volunteer"
    ENTITY = "志愿者"
    OPERATION_TERM = "分配岗位"
    ACTION_HOLD = None
    LIST_FIELDS = ["姓名", "服务岗位", "服务时段", "培训情况", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["姓名", "服务岗位", "服务时段"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"分配岗位": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        return self._standby_error(values)

    def _cross_action_validate(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> str | None:
        if action == "分配岗位":
            return self._standby_error(entry)
        return None

    def _standby_error(self, values: dict[str, Any]) -> str | None:
        """岗位命中应急留守单时，按留守授权校验培训情况与服务时段。"""
        post = str(values.get("服务岗位") or "").strip()
        if not post:
            return None
        plans = [
            plan for plan in store.cross_read("contingency")
            if str(plan.get("status") or "") in STANDBY_STATUSES
            and post_matches(values, plan)
        ]
        if not plans:
            return None
        name = str(values.get("姓名") or "").strip() or "该志愿者"
        for plan in plans:
            if not training_completed(values, plan):
                return (
                    f"志愿者「{name}」的培训情况为「{values.get('培训情况') or '未填写'}」，"
                    f"未完成培训，不能上「{post}」岗"
                )
            if not window_matches(values, plan):
                return (
                    f"志愿者「{name}」的服务时段为「{values.get('服务时段') or '未填写'}」，"
                    f"不在留守预案「{plan.get('预案场景') or plan.get('id')}」所列时段"
                    f"「{plan.get('留守时段') or '未填写'}」的授权范围"
                )
        return None

    def assign_standby(
        self,
        plan_id: int,
        name: str,
        remark: str | None = None,
    ) -> dict[str, Any]:
        """凭应急留守单把志愿者分配到关联场次的急救联络岗。"""
        from app.services.contingency import StandbyError, now_text

        plan = next(
            (row for row in store.cross_read("contingency")
             if int(row.get("id", 0)) == plan_id),
            None,
        )
        if plan is None:
            raise StandbyError(f"预案记录 {plan_id} 不存在或已归档", 404)
        if str(plan.get("status") or "") not in STANDBY_STATUSES:
            raise StandbyError("预案尚未进入值守，不能按留守单分配岗位")
        volunteer = standby_service.find_volunteer(name)
        error = qualification_error(volunteer, plan, name)
        if error:
            raise StandbyError(error)

        entries = [
            row for row in store.cross_read("volunteer")
            if str(row.get("姓名") or "").strip() == name.strip()
            and str(row.get("服务岗位") or "").strip() == str(plan.get("留守岗位") or "").strip()
            and str(row.get("服务时段") or "").strip() == str(plan.get("留守时段") or "").strip()
        ]
        if entries:
            entry = entries[0]
            if entry.get("status") != "已确认":
                updated, message = self.run_action(int(entry["id"]), "分配岗位")
                if updated is None:
                    raise StandbyError(message)
                entry = updated
        else:
            values = {
                "姓名": name.strip(),
                "服务岗位": plan.get("留守岗位"),
                "服务时段": plan.get("留守时段"),
                "培训情况": volunteer.get("培训情况"),
                "登记编号": f"VOLU-{plan_id:04d}",
                "负责人": plan.get("负责人"),
                "备注说明": remark or f"按应急留守单 {plan_id} 分配",
            }
            entry, missing = self.create_entry(values)
            if entry is None:
                raise StandbyError("；".join(missing), 422)
            entry, message = self.run_action(int(entry["id"]), "分配岗位")
            if entry is None:
                raise StandbyError(message)
        return {
            "ok": True,
            "plan_id": plan_id,
            "关联场次": plan.get("关联场次"),
            "assignee": name.strip(),
            "entry": entry,
            "time": now_text(),
        }

    def standby_candidates(self, plan_id: int) -> dict[str, Any]:
        plan = next(
            (row for row in store.cross_read("contingency")
             if int(row.get("id", 0)) == plan_id),
            None,
        )
        if plan is None:
            raise ValueError(f"预案记录 {plan_id} 不存在或已归档")
        return {
            "plan_id": plan_id,
            "关联场次": plan.get("关联场次"),
            "留守岗位": plan.get("留守岗位"),
            "候选": standby_service.candidates(plan),
        }
