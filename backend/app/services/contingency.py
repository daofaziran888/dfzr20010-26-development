"""应急预案领域服务：除通用预案流程外，承载应急留守（值守）与接班办理。

值守相关字段与通用字段一起保存在预案记录里，救援接班的资格判断集中在
`app.services.standby`，这里负责事务、状态流转和交接留痕。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.standby import (
    STANDBY_STATUSES,
    TAKEOVER_STATUSES,
    qualification_error,
    standby_service,
)
from app.store import store

# 登记留守时必须齐备的字段。
STANDBY_REQUIRED = ("关联场次", "留守岗位", "留守时段", "留守人员", "培训要求")
# 允许办理留守登记/接班的来源状态。
REGISTER_STATUSES = ("已确认", "值守中", "待接班")


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


class StandbyError(Exception):
    """值守办理失败；status 供路由映射 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.message = message
        self.status = status


class ContingencyService(BaseModuleService):
    MODULE = "contingency"
    ENTITY = "预案记录"
    OPERATION_TERM = "确认预案"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "预案场景", "启动条件", "执行步骤", "联络人员",
        "关联场次", "留守岗位", "留守时段", "留守人员", "培训要求",
        "接班人员", "派发状态",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["预案场景", "启动条件", "执行步骤"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "值守中", "待接班", "已接班", "已撤回"]
    ACTION_RULES = {
        "确认预案": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        "启动值守": "值守中",
        "办理应急接班": "已接班",
        "交班": "待接班",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ---------------------------------------------------------------- 通用动作钩子
    def _cross_action_validate(
        self, entry_id: int, action: str, entry: dict[str, Any]
    ) -> str | None:
        if action == "启动值守":
            if str(entry.get("status") or "") not in ("已确认", "待接班", "值守中"):
                return "预案尚未确认，无法启动值守"
            return self._standby_fields_error(entry)
        if action == "办理应急接班":
            if str(entry.get("status") or "") not in TAKEOVER_STATUSES:
                return (
                    f"预案当前状态为「{entry.get('status') or '未知'}」，无法办理应急接班"
                )
            successor = str(entry.get("接班人员") or "").strip()
            if not successor:
                return "未指定接班人员，无法办理应急接班"
            error = qualification_error(
                standby_service.find_volunteer(successor), entry, successor
            )
            return error
        if action == "交班":
            if str(entry.get("status") or "") not in STANDBY_STATUSES:
                return "预案不在值守中，无需交班"
        return None

    def _cross_action_post(
        self, entry_id: int, action: str, entry: dict[str, Any], old_status: str
    ) -> None:
        if action == "启动值守":
            entry["pending"] = False
            entry["abnormal"] = False
            entry.setdefault("派发状态", "待接班")
        elif action == "办理应急接班":
            self._apply_takeover(entry, str(entry.get("接班人员") or "").strip())
        elif action == "交班":
            successor = str(entry.get("接班人员") or "").strip()
            entry["派发状态"] = "待接班"
            entry["pending"] = not bool(successor)
            entry["abnormal"] = False
            entry.setdefault("交接记录", []).append({
                "类型": "交班",
                "场次": entry.get("关联场次") or "",
                "事项": "值守交班",
                "负责人": entry.get("留守人员") or "",
                "接手人": successor,
                "时间": now_text(),
                "状态": "已接手" if successor else "待接班",
                "备注": entry.get("备注说明") or "",
            })

    # ---------------------------------------------------------------- 留守登记
    def register_standby(
        self, plan_id: int, values: dict[str, Any]
    ) -> dict[str, Any]:
        with store.edit(self.MODULE):
            entry = self._entry(plan_id)
            status = str(entry.get("status") or "")
            if status not in REGISTER_STATUSES:
                raise StandbyError(
                    f"预案「{entry.get('预案场景') or plan_id}」当前状态为「{status}」，"
                    "需先确认预案再登记留守"
                )
            if status == "已接班":
                raise StandbyError("值守岗已接班，需先交班再重新登记留守")
            person = str(values.get("留守人员") or "").strip()
            if not person:
                raise StandbyError("留守登记需填写留守人员", 422)
            if status == "值守中":
                current = str(entry.get("留守人员") or "").strip()
                if current and current != person:
                    raise StandbyError(
                        f"值守岗当前由「{current}」留守，不能同时登记「{person}」"
                    )

            merged = dict(entry)
            for field in STANDBY_REQUIRED:
                if str(values.get(field) or "").strip():
                    merged[field] = str(values[field]).strip()
                elif not str(merged.get(field) or "").strip():
                    raise StandbyError(f"留守登记缺少{field}", 422)

            error = self._standby_fields_error(merged)
            if error:
                raise StandbyError(error, 422)
            if standby_service.find_volunteer(person) is None:
                raise StandbyError(f"留守人员「{person}」不是已登记的志愿者", 422)

            for field in STANDBY_REQUIRED:
                entry[field] = merged[field]
            for field in ("登记编号", "负责人", "备注说明"):
                if str(values.get(field) or "").strip():
                    entry[field] = str(values[field]).strip()
            entry["status"] = "值守中"
            entry["pending"] = False
            entry["abnormal"] = False
            entry.setdefault("派发状态", "待接班")
            entry.setdefault("到岗回执", [])
            entry.setdefault("派发记录", [])
            entry.setdefault("交接记录", [])
            entry.setdefault("未完成联络", [])
            return standby_service.derived(entry)

    # ---------------------------------------------------------------- 到岗回执
    def record_arrival(
        self, plan_id: int, person: str, arrived_at: str | None = None,
        remark: str | None = None,
    ) -> dict[str, Any]:
        """登记到岗回执；未完成培训或原岗不符的人也会留下回执，但注明不可接班。"""
        person = (person or "").strip()
        if not person:
            raise StandbyError("到岗回执需填写姓名", 422)
        with store.edit(self.MODULE):
            entry = self._entry(plan_id)
            volunteer = standby_service.find_volunteer(person)
            if volunteer is None:
                raise StandbyError(f"志愿者「{person}」不存在，无法登记到岗回执", 404)
            error = qualification_error(volunteer, entry, person)
            receipt = {
                "姓名": person,
                "岗位": volunteer.get("服务岗位") or "",
                "到岗时间": (arrived_at or "").strip() or now_text(),
                "可接班": error is None,
                "不可接班原因": error or "",
                "备注": remark or "",
            }
            receipts = entry.setdefault("到岗回执", [])
            existing = next(
                (item for item in receipts if item.get("姓名") == person), None
            )
            if existing:
                existing.update(receipt)
            else:
                receipts.append(receipt)
            result = {
                "receipt": receipt,
                "standby": standby_service.derived(entry),
            }
        return result

    # ---------------------------------------------------------------- 接班办理
    def takeover(
        self, plan_id: int, successor: str, remark: str | None = None
    ) -> dict[str, Any]:
        successor = (successor or "").strip()
        if not successor:
            raise StandbyError("办理应急接班需指定接班人员", 422)
        with store.edit(self.MODULE):
            entry = self._entry(plan_id)
            status = str(entry.get("status") or "")
            if status not in TAKEOVER_STATUSES:
                raise StandbyError(
                    f"预案当前状态为「{status}」，不能办理应急接班"
                )
            volunteer = standby_service.find_volunteer(successor)
            error = qualification_error(volunteer, entry, successor)
            if error:
                raise StandbyError(error)
            if remark:
                entry["备注说明"] = remark
            entry["接班人员"] = successor
            self._apply_takeover(entry, successor)
            return standby_service.derived(entry)

    def _apply_takeover(self, entry: dict[str, Any], successor: str) -> None:
        if not successor:
            return
        entry["status"] = "已接班"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["接班时间"] = now_text()
        entry["派发状态"] = "可派发"
        entry.setdefault("到岗回执", [])
        pending = entry.setdefault("未完成联络", [])
        for item in pending:
            item["接手人"] = successor
            item.setdefault("状态", "待回话")
        entry.setdefault("交接记录", []).append({
            "类型": "接班",
            "场次": entry.get("关联场次") or "",
            "事项": "办理应急接班",
            "负责人": entry.get("留守人员") or "",
            "接手人": successor,
            "时间": entry.get("接班时间") or now_text(),
            "状态": "已接班",
            "备注": "未完成联络已转交接班人员",
        })

    # ---------------------------------------------------------------- 交班与留痕
    def handover(
        self, plan_id: int, pending: list[Any] | None = None,
        completed: list[Any] | None = None, by: str | None = None,
        remark: str | None = None,
    ) -> dict[str, Any]:
        with store.edit(self.MODULE):
            entry = self._entry(plan_id)
            if str(entry.get("status") or "") not in STANDBY_STATUSES:
                raise StandbyError("预案不在值守中，无需交班")
            by = (by or "").strip() or str(entry.get("留守人员") or "")
            successor = str(entry.get("接班人员") or "").strip()
            session = str(entry.get("关联场次") or "")
            records = entry.setdefault("交接记录", [])

            for item in self._normalise_handover_items(pending, session, successor):
                self._upsert_pending(entry, item)
                records.append({
                    "类型": "未完成联络",
                    "场次": item.get("场次") or session,
                    "事项": item.get("事项") or "",
                    "负责人": by,
                    "接手人": successor,
                    "时间": now_text(),
                    "状态": item.get("状态") or "待回话",
                    "备注": remark or "",
                })
            for item in self._normalise_handover_items(completed, session, successor):
                # 已办结的事项从待交接清单中移除，交班后仍可在交接记录里核对
                self._remove_pending(entry, item, session)
                records.append({
                    "类型": "已完成",
                    "场次": item.get("场次") or session,
                    "事项": item.get("事项") or "",
                    "负责人": item.get("负责人") or by,
                    "接手人": successor,
                    "时间": item.get("时间") or now_text(),
                    "状态": item.get("状态") or "已办结",
                    "备注": item.get("备注") or remark or "",
                })

            entry["status"] = "已接班" if successor else "待接班"
            entry["pending"] = not bool(successor)
            entry["abnormal"] = False
            entry["派发状态"] = "待接班"
            records.append({
                "类型": "交班",
                "场次": session,
                "事项": "值守交班",
                "负责人": by,
                "接手人": successor,
                "时间": now_text(),
                "状态": "已接手" if successor else "待接班",
                "备注": remark or "",
            })
            return standby_service.derived(entry)

    @staticmethod
    def _normalise_handover_items(
        items: list[Any] | None, session: str, successor: str
    ) -> list[dict[str, Any]]:
        normalised: list[dict[str, Any]] = []
        for item in items or []:
            if isinstance(item, str):
                normalised.append({
                    "场次": session, "联络对象": item, "事项": item,
                    "状态": "待回话", "接手人": successor,
                })
            elif isinstance(item, dict):
                record = dict(item)
                record.setdefault("场次", session)
                record.setdefault("事项", record.get("联络对象") or "")
                record.setdefault("状态", "待回话")
                record.setdefault("接手人", successor)
                normalised.append(record)
        return normalised

    @staticmethod
    def _matches(item: dict[str, Any], candidate: dict[str, Any], session: str) -> bool:
        item_session = str(item.get("场次") or "").strip()
        candidate_session = str(candidate.get("场次") or session).strip()
        if item_session and candidate_session and item_session != candidate_session:
            return False
        keys = ("事项", "联络对象")
        return any(
            str(candidate.get(key) or "").strip()
            and str(item.get(key) or "").strip() == str(candidate.get(key) or "").strip()
            for key in keys
        )

    def _upsert_pending(self, entry: dict[str, Any], item: dict[str, Any]) -> None:
        """同一笔未完成联络不重复入账，只更新接手人和状态。"""
        unresolved = entry.setdefault("未完成联络", [])
        session = str(entry.get("关联场次") or "")
        existing = next(
            (row for row in unresolved if self._matches(row, item, session)), None
        )
        if existing is not None:
            existing.update({
                key: value for key, value in item.items()
                if value not in (None, "")
            })
            return
        unresolved.append(item)

    def _remove_pending(
        self, entry: dict[str, Any], item: dict[str, Any], session: str
    ) -> None:
        unresolved = entry.setdefault("未完成联络", [])
        unresolved[:] = [
            row for row in unresolved if not self._matches(row, item, session)
        ]

    # ---------------------------------------------------------------- 派发下一笔任务
    def dispatch(
        self,
        plan_id: int,
        assignee: str | None = None,
        reference: str | None = None,
        message: str | None = None,
        session: str | None = None,
    ) -> dict[str, Any]:
        """凭应急留守单为关联场次排一名可确认的急救联络员。

        没有可确认的人选时并不判失败，而是返回「待报到」空态，场次留给
        符合培训要求的人在报到后再办；有且仅有一名可确认人选时才派发。
        """
        with store.edit(self.MODULE):
            entry = self._entry(plan_id)
            if str(entry.get("status") or "") not in STANDBY_STATUSES:
                raise StandbyError(
                    f"预案当前状态为「{entry.get('status') or '未知'}」，尚未进入值守"
                )
            target_session = (session or "").strip() or str(entry.get("关联场次") or "").strip()
            if not target_session:
                raise StandbyError("应急留守单未关联场次，无法派发", 422)

            qualified = standby_service.candidates(entry)
            confirmable = [
                candidate for candidate in qualified
                if candidate["姓名"] in self._answered_names(entry)
            ]
            chosen: dict[str, Any] | None = None
            if assignee:
                person = assignee.strip()
                match = next(
                    (c for c in qualified if c["姓名"] == person), None
                )
                if match is None:
                    volunteer = standby_service.find_volunteer(person)
                    raise StandbyError(
                        qualification_error(volunteer, entry, person)
                        or f"志愿者「{person}」不在可确认的接班名单"
                    )
                receipt = self._receipt(entry, person)
                if receipt is None:
                    raise StandbyError(
                        f"志愿者「{person}」尚未登记到岗回执，无法确认其可以答复"
                    )
                chosen = match
            elif str(entry.get("接班人员") or "").strip():
                person = str(entry.get("接班人员") or "").strip()
                if self._receipt(entry, person) is not None:
                    chosen = next(
                        (c for c in qualified if c["姓名"] == person),
                        {"姓名": person},
                    )
            elif len(confirmable) == 1:
                chosen = confirmable[0]
            elif len(confirmable) > 1:
                raise StandbyError(
                    "有多位可以确认的人选，请指定指派人员："
                    + "、".join(c["姓名"] for c in confirmable),
                    422,
                )

            view = standby_service.derived(entry)
            if chosen is None:
                entry["派发状态"] = "待报到"
                empty = standby_service.empty_state(entry) or {}
                message = (
                    f"关联场次「{target_session}」暂无符合培训要求且已到岗的急救联络员，"
                    "已保留该场次，待人报到后再办理派发。"
                )
                return {
                    "ok": False,
                    "plan_id": entry.get("id"),
                    "关联场次": target_session,
                    "state": "待报到",
                    "assignee": None,
                    "qualified": qualified,
                    "confirmable": [],
                    "empty_state": empty | {"message": message},
                    "message": message,
                    "delivery": None,
                    "standby": view,
                }

            person = chosen["姓名"]
            ref = (reference or "").strip() or f"STANDBY-{entry.get('id')}-{target_session}"
            notice = (message or "").strip() or (
                f"下一场「{target_session}」接驳通知：请急救联络员 {person} 核对并答复。"
            )
            deliveries = entry.setdefault("派发记录", [])
            existing = next(
                (record for record in deliveries
                 if record.get("reference") == ref),
                None,
            )
            if existing and existing.get("指派人员") == person:
                return {
                    "ok": True,
                    "plan_id": entry.get("id"),
                    "关联场次": target_session,
                    "state": existing.get("结果") or "已派发",
                    "assignee": person,
                    "qualified": qualified,
                    "confirmable": confirmable,
                    "empty_state": None,
                    "message": f"该接驳通知已派发给「{person}」",
                    "delivery": existing.get("delivery"),
                    "standby": view,
                }
            if existing:
                raise StandbyError(
                    f"业务编号「{ref}」已用于派给「{existing.get('指派人员')}」的另一条接驳通知"
                )
            deliveries.append({
                "场次": target_session,
                "指派人员": person,
                "reference": ref,
                "时间": now_text(),
                "结果": "已派发",
            })
            entry["指派人员"] = person
            entry["派发状态"] = "已派发"
            plan_id_value = entry.get("id")
            result_view = standby_service.derived(entry)

        delivery = self._enqueue_delivery(ref, notice)
        with store.edit(self.MODULE):
            entry = self._entry(plan_id)
            record = next(
                (item for item in entry.get("派发记录", []) if item.get("reference") == ref),
                None,
            )
            if record is not None:
                record["delivery"] = delivery
        return {
            "ok": True,
            "plan_id": plan_id_value,
            "关联场次": target_session,
            "state": "已派发",
            "assignee": person,
            "qualified": qualified,
            "confirmable": confirmable,
            "empty_state": None,
            "message": f"已为关联场次「{target_session}」指派急救联络员「{person}」",
            "delivery": delivery,
            "standby": result_view,
        }

    @staticmethod
    def _enqueue_delivery(reference: str, message: str) -> dict[str, Any] | None:
        from fastapi import HTTPException

        from app.dispatch_feature import Delivery, enqueue

        try:
            return enqueue(Delivery(reference=reference, message=message))
        except HTTPException as error:
            raise StandbyError(
                f"接驳通知派发失败：{error.detail}", error.status_code
            ) from error

    @staticmethod
    def _receipt(entry: dict[str, Any], person: str) -> dict[str, Any] | None:
        return next(
            (item for item in entry.get("到岗回执", []) if item.get("姓名") == person),
            None,
        )

    @classmethod
    def _answered_names(cls, entry: dict[str, Any]) -> set[str]:
        return {
            str(item.get("姓名") or "").strip()
            for item in entry.get("到岗回执", [])
            if item.get("可接班") and str(item.get("姓名") or "").strip()
        }

    # ---------------------------------------------------------------- 查询
    def standby_view(self, plan_id: int) -> dict[str, Any]:
        return standby_service.derived(self._entry(plan_id))

    def standby_plans(self, only_standby: bool = True) -> dict[str, Any]:
        rows = store.rows(self.MODULE)
        items = [
            standby_service.derived(row)
            for row in rows
            if not only_standby or standby_service.is_standby(row)
        ]
        awaiting = [item for item in items if item["awaiting_successor"]]
        return {
            "items": sorted(awaiting, key=lambda item: item["plan_id"])
            + sorted(
                (item for item in items if not item["awaiting_successor"]),
                key=lambda item: item["plan_id"],
            ),
            "awaiting": len(awaiting),
            "total": len(items),
        }

    def handover_records(self, plan_id: int, session: str | None = None) -> dict[str, Any]:
        entry = self._entry(plan_id)
        records = list(entry.get("交接记录") or [])
        if session:
            records = [
                record for record in records
                if str(record.get("场次") or "") == session.strip()
            ]
        return {
            "plan_id": plan_id,
            "关联场次": entry.get("关联场次"),
            "接班人员": entry.get("接班人员") or None,
            "交接记录": records,
            "未完成联络": list(entry.get("未完成联络") or []),
        }

    @staticmethod
    def _standby_fields_error(entry: dict[str, Any]) -> str | None:
        missing = [
            field for field in STANDBY_REQUIRED
            if not str(entry.get(field) or "").strip()
        ]
        if missing:
            return f"缺少留守字段：{'、'.join(missing)}"
        session = str(entry.get("关联场次") or "").strip()
        matches = store.read_current("match_slot")
        exists = any(
            str(match.get("所属赛项") or "").strip() == session
            or str(match.get("id")) == session
            for match in matches
        )
        if not exists:
            return f"关联场次「{session}」不存在"
        return None

    def _entry(self, plan_id: int) -> dict[str, Any]:
        entry = store.find(self.MODULE, plan_id)
        if entry is None:
            raise StandbyError(f"预案记录 {plan_id} 不存在或已归档", 404)
        return entry
