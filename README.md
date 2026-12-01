# 体育赛事编排调度服务

赛程主管、裁判组和代表队通过调度服务管理比赛项目、场次编排、成绩录入和排名计算，确保每个赛项的赛程不冲突、成绩可溯源。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 应急留守与接班

急救联络席等无人接班的岗位，通过应急预案的应急留守单办理。留守授权只覆盖原岗与预案所列时段，未完成培训的人不能上急救联络岗。

```sh
curl http://127.0.0.1:8000/api/contingency/5/standby
curl -X POST http://127.0.0.1:8000/api/contingency/5/arrival -H 'Content-Type: application/json' -d '{"姓名":"急救乙"}'
curl -X POST http://127.0.0.1:8000/api/contingency/6/takeover -H 'Content-Type: application/json' -d '{"接班人员":"急救乙"}'
curl -X POST http://127.0.0.1:8000/api/contingency/6/dispatch -H 'Content-Type: application/json' -d '{"业务编号":"SHUTTLE-018"}'
curl -X POST http://127.0.0.1:8000/api/contingency/5/handover -H 'Content-Type: application/json' -d '{"未完成联络":[{"联络对象":"接驳车","事项":"等接驳车回话"}]}'
```

`POST /api/contingency/standby` 列出值守中的留守单，无人接班时返回可继续办理的空态（`awaiting_successor`）和可确认的候选。派发接口只把接驳通知派给已登记到岗回执的人；没有可确认人选时返回「待报到」并保留关联场次，等符合培训要求的人报到后再办。交班记录同时保留未完成联络与已办结事项，供下一班核对某一场次由谁负责。

