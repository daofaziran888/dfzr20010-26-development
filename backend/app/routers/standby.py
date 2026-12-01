"""应急接班接口：把值守交接、到岗回执和接驳派发暴露成可办理的业务动作。

接口按 module key 落在 /api 下，资源路由负责通用 CRUD，这里只补应急链路。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.services.contingency import ContingencyService, StandbyError
from app.services.volunteer import VolunteerService

router = APIRouter(prefix="/api", tags=["应急接班"])

contingency = ContingencyService()
volunteer = VolunteerService()


class HandoverItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    场次: str | None = None
    联络对象: str | None = None
    事项: str | None = None
    状态: str | None = None


class StandbyRegistration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    关联场次: str | None = Field(default=None, min_length=1)
    留守岗位: str | None = Field(default=None, min_length=1)
    留守时段: str | None = Field(default=None, min_length=1)
    留守人员: str = Field(min_length=1)
    培训要求: str | None = Field(default=None, min_length=1)
    登记编号: str | None = None
    负责人: str | None = None
    备注说明: str | None = None


class ArrivalReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    姓名: str = Field(min_length=1)
    到岗时间: str | None = None
    备注: str | None = None


class TakeoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    接班人员: str = Field(min_length=1)
    备注: str | None = None


class HandoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    未完成联络: list[HandoverItem] = Field(default_factory=list)
    已完成: list[HandoverItem] = Field(default_factory=list)
    交班人: str | None = None
    备注: str | None = None


class DispatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    指派人员: str | None = None
    关联场次: str | None = None
    业务编号: str | None = Field(default=None, max_length=100)
    通知内容: str | None = Field(default=None, max_length=2000)


def _fail(error: StandbyError) -> HTTPException:
    return HTTPException(error.status, error.message)


@router.post("/emergency/standby", name="standby_plans")
def standby_plans() -> dict[str, Any]:
    """列出值守中的预案；无人接班的排在前面并附带空态。"""
    return contingency.standby_plans()


@router.get("/contingency/{plan_id}/standby", name="standby_view")
def standby_view(plan_id: int) -> dict[str, Any]:
    """查看单份应急留守单：当前值守人、接班空态、可确认人选与交接记录。"""
    try:
        return contingency.standby_view(plan_id)
    except StandbyError as error:
        raise _fail(error)


@router.post("/contingency/{plan_id}/standby", name="register_standby")
def register_standby(plan_id: int, payload: StandbyRegistration) -> dict[str, Any]:
    """登记应急留守：原岗、所列时段和培训要求登记后即可办理接班。"""
    try:
        return contingency.register_standby(
            plan_id, payload.model_dump(exclude_none=True)
        )
    except StandbyError as error:
        raise _fail(error)


@router.post("/contingency/{plan_id}/arrival", name="arrival_receipt")
def arrival_receipt(plan_id: int, payload: ArrivalReceipt) -> dict[str, Any]:
    """到岗回执：记录谁确实已到岗，并注明是否可以接班。"""
    try:
        return contingency.record_arrival(
            plan_id,
            payload.姓名,
            arrived_at=payload.到岗时间,
            remark=payload.备注,
        )
    except StandbyError as error:
        raise _fail(error)


@router.post("/contingency/{plan_id}/takeover", name="takeover")
def takeover(plan_id: int, payload: TakeoverRequest) -> dict[str, Any]:
    """办理应急接班：只接受已完成培训、原岗相符且在授权时段内的人。"""
    try:
        return contingency.takeover(plan_id, payload.接班人员, payload.备注)
    except StandbyError as error:
        raise _fail(error)


@router.post("/contingency/{plan_id}/handover", name="handover")
def handover(plan_id: int, payload: HandoverRequest) -> dict[str, Any]:
    """交班：把未完成的联络整理成交接清单，已办结的事项留存核对记录。"""
    try:
        return contingency.handover(
            plan_id,
            pending=[item.model_dump() for item in payload.未完成联络],
            completed=[item.model_dump() for item in payload.已完成],
            by=payload.交班人,
            remark=payload.备注,
        )
    except StandbyError as error:
        raise _fail(error)


@router.get("/contingency/{plan_id}/handover", name="handover_records")
def handover_records(plan_id: int, session: str | None = None) -> dict[str, Any]:
    """核对交班记录：确认某一场次由谁负责、未完成的联络交给了谁。"""
    try:
        return contingency.handover_records(plan_id, session)
    except StandbyError as error:
        raise _fail(error)


@router.post("/contingency/{plan_id}/dispatch", name="dispatch_next")
def dispatch_next(plan_id: int, payload: DispatchRequest) -> dict[str, Any]:
    """凭应急留守单为关联场次派发接驳通知。

    没有可确认的人选时返回待报到空态而保留场次；只有已登记到岗回执的人
    才会被派发。派发成功后同时把消息写入投递队列。
    """
    try:
        return contingency.dispatch(
            plan_id,
            assignee=payload.指派人员,
            reference=payload.业务编号,
            message=payload.通知内容,
            session=payload.关联场次,
        )
    except StandbyError as error:
        raise _fail(error)


@router.get("/volunteer/standby/{plan_id}", name="standby_candidates")
def standby_candidates(plan_id: int) -> dict[str, Any]:
    """按应急留守单查看可按要求接班的志愿者名单。"""
    try:
        return volunteer.standby_candidates(plan_id)
    except ValueError as error:
        raise HTTPException(404, str(error))


@router.post("/volunteer/standby/{plan_id}", name="assign_standby")
def assign_standby(plan_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """凭应急留守单把已培训的志愿者分配到关联场次的急救联络岗。"""
    name = str(payload.get("姓名") or "").strip()
    if not name:
        raise HTTPException(422, "缺少必填字段：姓名")
    try:
        return volunteer.assign_standby(
            plan_id, name, payload.get("备注说明")
        )
    except StandbyError as error:
        raise _fail(error)
