"""应急接班与留守派发的业务测试：培训、时段授权、空态和交接留痕。"""
from __future__ import annotations

import importlib
import os
import sys
from unittest.mock import patch

import pytest


@pytest.fixture
def fresh_store(tmp_path):
    db_path = str(tmp_path / "test.sqlite3")
    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]

    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        import app.store as mod_store
        mod_store.store = mod_store.Store()
        for module in ("app.services.base", "app.services", "app.services.standby",
                       "app.services.contingency", "app.services.volunteer"):
            importlib.reload(importlib.import_module(module))
        yield mod_store.store


@pytest.fixture
def plan6(fresh_store):
    """下一场（2026-09-02）的急救联络留守预案。"""
    from app.services.contingency import ContingencyService
    svc = ContingencyService()
    entry, _ = svc.run_action(6, "确认预案")
    assert entry is not None
    view = svc.register_standby(6, {"留守人员": "急救甲"})
    assert view["awaiting_successor"] is True
    return svc


def test_training_and_window_authorisation(fresh_store):
    """未完成培训的人不能上急救联络岗，时段也必须在授权范围内。"""
    from app.services.standby import qualification_error, standby_service

    plan = next(row for row in fresh_store.rows("contingency") if row["id"] == 5)
    assert standby_service.candidates(plan) == []

    error = qualification_error(standby_service.find_volunteer("急救乙"), plan, "急救乙")
    assert error and "授权范围" in error

    plan_day2 = next(row for row in fresh_store.rows("contingency") if row["id"] == 6)
    plan_day2 = dict(plan_day2, 留守岗位="急救联络岗", 留守时段="2026-09-02",
                     培训要求="急救培训已完成")
    trainee = dict(standby_service.find_volunteer("急救乙"), 培训情况="培训中")
    assert "未完成" in qualification_error(trainee, plan_day2, "急救乙")
    assert qualification_error(standby_service.find_volunteer("急救乙"), plan_day2, "急救乙") is None


def test_standby_empty_state_lists_candidate(fresh_store):
    """无人接班时给出空态，并列出可确认的候选。"""
    from app.services.contingency import ContingencyService

    svc = ContingencyService()
    svc.run_action(6, "确认预案")
    view = svc.register_standby(6, {"留守人员": "急救甲"})
    assert view["empty_state"]["code"] == "awaiting_successor"
    assert [c["姓名"] for c in view["empty_state"]["candidates"]] == ["急救乙"]
    assert svc.standby_view(5)["empty_state"]["next_action"] == "await_report"


def test_takeover_requires_training_and_receipt(fresh_store, plan6):
    """到岗回执留下记录，接班只接受已完成培训的人。"""
    from app.services.contingency import StandbyError

    receipt = plan6.record_arrival(6, "急救乙", arrived_at="09:55")
    assert receipt["receipt"]["可接班"] is True
    view = plan6.takeover(6, "急救乙")
    assert view["接班人员"] == "急救乙"
    assert view["state"] == "已接班"
    assert view["交接记录"][-1]["接手人"] == "急救乙"

    with pytest.raises(StandbyError) as error:
        plan6.takeover(5, "急救乙")
    assert "授权范围" in error.value.message


def test_arrival_receipt_marks_unqualified(fresh_store):
    """迟到但从入口岗赶来的未受训人员，回执写明不可接班。"""
    from app.services.contingency import ContingencyService

    svc = ContingencyService()
    plan = next(row for row in fresh_store.rows("contingency") if row["id"] == 5)
    trainee = dict(next(row for row in fresh_store.rows("volunteer")
                        if row["姓名"] == "急救乙"), 培训情况="培训中")
    with fresh_store.edit("volunteer"):
        rows = fresh_store.rows("volunteer")
        rows[:] = [trainee if row["姓名"] == "急救乙" else row for row in rows]
    result = svc.record_arrival(5, "急救乙")
    assert result["receipt"]["可接班"] is False
    assert "未完成" in result["receipt"]["不可接班原因"]


def test_dispatch_keeps_session_when_nobody_arrives(fresh_store):
    """派发接口凭留守单处理暂无接班人的情况，保留场次待报到。"""
    from unittest.mock import patch as mock_patch

    from app.services.contingency import ContingencyService

    svc = ContingencyService()
    svc.run_action(6, "确认预案")
    svc.register_standby(6, {"留守人员": "急救甲"})
    with mock_patch.dict(os.environ, {"DISPATCH_DB": str(fresh_store.path) + ".queue"}):
        result = svc.dispatch(6, reference="RADIO-017")
    assert result["ok"] is False
    assert result["state"] == "待报到"
    assert result["assignee"] is None
    assert result["delivery"] is None
    assert "已保留该场次" in result["message"]
    assert svc.standby_view(6)["派发状态"] == "待报到"


def test_dispatch_after_arrival_enqueues_notice(fresh_store):
    """只有登记了到岗回执的人才会被派发接驳通知。"""
    from unittest.mock import patch as mock_patch

    from app.services.contingency import ContingencyService, StandbyError

    svc = ContingencyService()
    svc.run_action(6, "确认预案")
    svc.register_standby(6, {"留守人员": "急救甲"})
    with mock_patch.dict(os.environ, {"DISPATCH_DB": str(fresh_store.path) + ".queue"}):
        with pytest.raises(StandbyError):
            svc.dispatch(6, assignee="急救乙", reference="NO-ARRIVAL")
        svc.record_arrival(6, "急救乙")
        result = svc.dispatch(6, reference="SHUTTLE-018", message="下一场接驳通知")
        replay = svc.dispatch(6, reference="SHUTTLE-018", message="下一场接驳通知")
    assert result["ok"] is True
    assert result["assignee"] == "急救乙"
    assert result["delivery"]["reference"] == "SHUTTLE-018"
    assert replay["message"] == "该接驳通知已派发给「急救乙」"


def test_handover_keeps_unfinished_and_completed(fresh_store):
    """交班后仍可核对哪一程由谁负责，未完成联络转给下一班。"""
    from app.services.contingency import ContingencyService

    svc = ContingencyService()
    view = svc.handover(
        5,
        pending=[{"场次": "女子跳远", "联络对象": "接驳车", "事项": "等接驳车回话"}],
        completed=[{"场次": "女子跳远", "事项": "接驳签收", "负责人": "急救甲",
                    "状态": "已签收"}],
        by="急救甲",
    )
    assert view["state"] == "待接班"
    assert [item["事项"] for item in view["未完成联络"]] == ["等接驳车回话"]
    records = view["交接记录"]
    assert any(r["类型"] == "已完成" and r["事项"] == "接驳签收" for r in records)
    assert any(r["类型"] == "交班" for r in records)

    again = svc.handover(5, pending=[{"场次": "女子跳远", "联络对象": "接驳车",
                                     "事项": "等接驳车回话"}], by="急救甲")
    assert len(again["未完成联络"]) == 1


def test_dispatch_by_standby_plan_assignment(fresh_store):
    """志愿者分配凭留守单把已培训的人支配到急救联络岗。"""
    from app.services.contingency import ContingencyService, StandbyError
    from app.services.volunteer import VolunteerService

    contingency = ContingencyService()
    contingency.run_action(6, "确认预案")
    contingency.register_standby(6, {"留守人员": "急救甲"})

    volunteer = VolunteerService()
    with pytest.raises(StandbyError):
        volunteer.assign_standby(5, "急救乙")

    result = volunteer.assign_standby(6, "急救乙")
    assert result["ok"] is True
    assert result["assignee"] == "急救乙"
    assert result["entry"]["status"] == "已确认"
