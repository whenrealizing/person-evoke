# Person Evoke 数据架构

## 唯一采集入口

网页、CLI 和 MCP 通过 `POST /api/ingest` 提交 JSON。服务内的定时任务和设备回调调用
`evoke.services.ingestion.execute(command, origin=...)`。命令结构由
[`schemas/ingestion.py`](docker_agent/evoke/schemas/ingestion.py) 定义，按 `kind` 分派。
请求不能指定内部触发来源。成功响应统一包含 `ok`、`kind`、`data`，业务结果放在 `data`。
未知类型、未声明的命令字段和越界参数返回 HTTP 422。完整请求模型见运行服务的 [OpenAPI](http://127.0.0.1:18765/docs)。

旧采集路径已移除。外部调用方需要使用 POST，原查询参数改放入 JSON 请求体。例如实时采样并评估告警：

```sh
curl -fsS http://127.0.0.1:18765/api/ingest -H 'Content-Type: application/json' \
  -d '{"kind":"snapshot","monitor":true,"wait":18}'
```

| 原操作 | 新请求的 kind | 主要参数 |
| --- | --- | --- |
| 实时统计和监测采样 | `snapshot` | `monitor` 默认关闭，`wait` 为 0 到 60 秒 |
| 手环全量状态 | `band_state` | `wait` |
| 历史健康同步 | `health_files` | `include_past`、`max_files` 为 1 到 60 |
| Mac 和 Apple 数据 | `mac`、`apple` | 无。Mac 采样遵守监控开关 |
| 外部事件批次 | `events` | `events` 数组和可选 `device` |
| 运动录入 | `workout` | `sport_type`、`duration_min` 等 |
| 天气及自动定位 | `weather`、`weather_location` | 天气可传 `city`、`lat`、`lon` |
| ICS、例程批量导入、原生闹钟 | `calendar`、`schedule`、`alarms` | `content` 及相应同步或替换选项 |

## 一条数据经过哪些层

1. **触发**。HTTP 路由接收 `schemas/` 的请求模型，调度器决定周期、开关和退避。采集命令依赖运行中的 Web 服务。CLI 与 MCP 的设备控制和诊断命令独立于平台采集。
2. **采集**。`host_ble_bridge/` 和 `host_apple_reader/` 负责宿主机读取，`BridgeClient` 负责通信，`miwear/` 负责协议解码。`services/ingestion/` 按来源编排读取、校验、事务和后续通知。网络和 BLE 等待放在写事务外。
3. **处理**。应用分类与 Apple 过滤归 `context_service.py`，连续区间归 `activity_storage.py`，健康指标、睡眠及运动规则归 `health_service.py`，批量文本和 ICS 解析归 `schedule_service.py`。各模块接收连接时，由采集调用方决定提交或回滚。
4. **存储**。统一使用 `db.transaction()` 写入。设备登记走 `telemetry_storage.upsert_device_row`，新活动事件使用 `IngestEventItem` 和 `telemetry_storage.write_event`。健康明细、运动、日程保留专用表。活动时间线只引用必要的摘要。
5. **消费**。提交成功后再更新采集结果缓存、发送 SSE 或触发提醒。Mac 监督规则归 `mac_supervision.py`。活动汇总接口归 `activity_queries.py`，前端、简报和手环共享计算结果。备份、清理和重建见 [存储说明](STORAGE.md)。

## 来源与写入规则

| 来源 | ingestion 入口 | 数据归属与重复处理 |
| --- | --- | --- |
| Mac | `collect_mac` | 每 10 秒采样，连续同类区间合并，断档、跨日或归属变化时新建。原生窗口标题只在内存中展示，浏览器标签和 URL 延续原有记录规则 |
| Apple | `refresh_apple` | 自动刷新间隔 5 分钟，手动共用同一入口。过滤本机和系统噪声，按事件 ID 更新累计时长。与 Mac 分开提交 |
| 外部设备 | `ingest_events` | 同批设备与事件一起提交。重复 ID 跳过，空 ID 逐条新增。需要安全重试的调用方应提供跨来源唯一且稳定的 ID |
| 手环实时 | `collect_snapshot`、`sync_all` | 快照、实时指标、设备和事件共同提交。查询统计与全量同步不触发监测告警。自动监测另发快照和告警 SSE |
| 手环历史 | `sync_files` | 复用指标键和睡眠开始时间，保护更完整的睡眠记录。保留设备原文件。自动同步有睡眠写入时通知工作台 |
| 手动运动 | `record_workout` | 每次有效提交新增一条运动记录，成功后通知健康视图 |
| 日程及闹钟 | `import_calendar`、`import_schedule`、`import_alarms` | 先解析再写入，ICS 每次最多 50 项。仅显式选择替换时清除旧例程或设备闹钟。设备操作无法随 SQLite 回滚，需检查逐条结果 |
| 天气 | `sync_weather_to_band`、`auto_locate_weather` | 复用 `weather_service.py` 的定位、转换与缓存，按需推送到手环 |

活动摘要只读取已采样的窗口缓存。设备列表只读数据库。地点绑定需要即时探测时调用 `read_router_mac`。
手环按键及 RPK 控制消息由 `agent_service.on_band_event` 分发。目标、任务、笔记和复盘属于用户业务操作，沿用各领域接口，不把完整业务对象复制到活动历史。

## 统计口径

- `activity_metrics.mac_totals(conn, day)` 从 `mac_activity_history` 获取本地自然日的应用时长。按类别换算到 0.1 分钟。兼容字段 `focus_ratio_percent` 仍以专注类和分心类之和为分母。页面使用 `foreground_share_percent`，将用途未定的时间也纳入分母。没有前台记录时返回空值，手环使用 `rt=-1` 显示「—」。
- 跨设备概览以去重的全部前台时长为分母，分子为学习与创作类时长。`classified_percent` 表示学习、创作、分心三类合计占比。默认不把通用 AI 助手作为学习证据。读取与旧版默认值完全一致的学习应用列表时使用新默认值，数据库原值保持不变。
- 切换统计排除多应用并行、未知应用和超过 15 秒的采样间隔。直接切出并在另一应用或站点累计使用不超过 60 秒就返回，计一次短暂往返。切换次数不等同于分心次数。
- 跨设备同一时段可能重叠。经过时间使用 `context_service.rebuild_daily_timeline` 的融合区间，按设备统计使用 `activity_trends`。专注任务的完成分钟仍按专注会话计算。

## 新来源验收

在 `schemas/ingestion.py` 定义命令并加入 `IngestCommand`，在 `services/ingestion/` 实现来源方法并加入 `execute` 的分派。明确时间基准、最小保存字段、开关、失败重试和事件键。优先复用已存在的领域处理函数。确需加表时只做增量迁移。

测试使用 `tests/conftest.py` 的隔离数据库和关闭调度器的应用。覆盖重复上报、空数据、权限关闭、部分失败回滚、提交后的通知，以及手动和定时入口的一致性。写入边界测试见 [test_ingestion.py](docker_agent/tests/test_ingestion.py)。

## 注意力与计时边界

- 连续学习与创作按实际前台采样累计。每段允许一次切到单个用途未定的应用，60 秒内回到原工具。中间时间从时长和每小时分布中扣除。分心类、并行、未知应用或超过 15 秒的缺测会切断连续段。时段排名只统计该小时有前台记录且该小时已经结束的日期。
- 「查资料」只对该应用或精确站点暂停提醒两小时，暂停期间原分心类记录记为用途未定。锁屏、休息、采集失败和长间隔重置提醒累计。心率和压力只允许最近 15 分钟的样本参与提前休息提醒。
- `daily_progress.py` 统一网页和手环的核心进度、精力估算。计时与前台记录分开。计时按本地午夜切分，重叠只算一次，排除休息和取消的会话。提前完成时保留计划分钟并缩短结束时间。旧记录缺少实际停止时间时无法追溯。缺少当日睡眠时手环使用 `e=-1` 显示「—」。
- 以上指标用于回看行为。前台应用、手动计时、健康信号都不能直接测量注意力或证明任务完成。
