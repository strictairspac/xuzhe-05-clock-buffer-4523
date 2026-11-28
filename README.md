# 照丘壁画·颜料切片缓存回放

基础设施 / 数据库 · CLOCK 缓冲池淘汰与脏页回写 · 小型纯后端服务

照丘壁画馆的九人保护影像组用颜料切片逐层校正壁画扫描成果。扫描班先在表格登记读写顺序，常遇到复读切片被淘汰、多人固定切片使缓冲池耗尽、以及导出前无法核对哪些校正仍在内存。服务接收班次切片清单和操作轨迹，按 CLOCK 回放并估算读写开销，再向修复档案岗交付持久化版次与阻塞记录。

## 模块

1. 颜料切片台账
2. 固定帧与访问回放
3. 脏页回写
4. 档案岗交接单

## 核心机制

按帧环维护时钟指针，跳过固定帧，为置位帧清位并给第二次机会。淘汰脏帧时先回写，显式冲刷只回写未固定的脏帧。每次读取均返回当前校正版次。I/O 总成本等于各次装入的读取耗时与各次脏页回写耗时之和。

回放使用内存中的受控页池和模拟磁盘，耗时来自输入成本。真实 PostgreSQL 持久化班次输入与执行回执。

## 断点续跑

回放每处理完一个事件就把进度原子落盘到 `run_checkpoints`，断点内容包含已完成步数、已生成的逐步证据、CLOCK 时钟指针与各帧（版次、引用位、固定数、脏位）、模拟磁盘的持久化版次与全部已记账 I/O。

- worker 租约到期后，新进程在同一领取事务内接管断点（把断点归属改为新 claim），从下一事件继续，不会整班重跑。
- 已回写旧切片的写开销与已装入切片的读开销保留在断点 I/O 流水里，续跑不重复计费；尚未读入的新切片在首次访问时照常 miss 装入并补齐读开销。
- 每次断点写入都带 claim 围栏：旧进程即使仍在运行，租约丢失后写入返回 False 并立即停工，不能再改动进度或终结任务。
- 成功或彻底失败后删除断点。任务仅在 `succeeded` 后可导出交接单，导出的阻塞记录、版次与读写开销与一次跑完逐字节一致（同一校验和）。运行中的任务通过 `progress_step` 暴露已完成步数。

## 启动

```bash
cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T backend python -m scripts.seed_demo
```

API 网关 `http://127.0.0.1:18474`。直接后端端口为 `19474`，数据库端口为 `17974`。
查看 `/health`、`/api/profile` 和 `/openapi.json`。各端口默认仅监听本地回环地址。

| 服务 | 职责 |
|---|---|
| gateway | NGINX API 反向代理 |
| backend | Python 3.11、FastAPI、Pydantic、SQLAlchemy |
| worker | SQL 持久队列、业务执行和运行证据 |
| db | PostgreSQL 16 / 输入、任务、证据和审计 |
| redis | Worker 心跳与依赖健康 |

## 演示权限

三个账户共用本地演示密码 `Xuzhe-lab-2026`。关闭 `SEED_DEMO` 后启动时跳过演示种子。
如需接入其他客户端，使用实际配置覆盖示例签名密钥及数据库口令。

| 账户 | 能力 |
|---|---|
| `viewer@demo.local` | 读取输入、任务和下载已完成证据 |
| `operator@demo.local` | 读取并提交输入和执行任务 |
| `admin@demo.local` | 以上权限及读取审计记录 |

## 业务交班剧本

1. 访问 `http://127.0.0.1:18474/health`，确认数据库与 worker 就绪。
2. POST `/api/auth/login` 取得操作员 JWT。随后的鉴权请求使用 `Authorization: Bearer <access_token>`。
3. GET `/api/batches` 获取交班样本 ID，再 GET `/api/batches/{id}` 读取输入和校验和。
4. POST `/api/batches` 保存这次交班快照，请求示例如下。
5. POST `/api/runs` 携带 `{"input_id":"<新批次 ID>"}` 创建后台执行。
6. GET `/api/runs/{id}` 直到状态为 `succeeded`，检查证据。
7. GET `/api/runs/{id}/export` 下载 JSON。管理员可以从 `/api/audit` 查到创建、排队和完成记录。

```json
{
  "label": "交班验证",
  "data": {
    "frames": 2,
    "pages": [
      {
        "code": "CQ-石青",
        "read_ms": 4,
        "write_ms": 10
      },
      {
        "code": "CQ-朱砂",
        "read_ms": 5,
        "write_ms": 11
      },
      {
        "code": "CQ-矿绿",
        "read_ms": 6,
        "write_ms": 12
      },
      {
        "code": "CQ-赭石",
        "read_ms": 7,
        "write_ms": 13
      },
      {
        "code": "CQ-铅白",
        "read_ms": 8,
        "write_ms": 14
      }
    ],
    "events": [
      {
        "op": "read",
        "code": "CQ-石青"
      },
      {
        "op": "pin",
        "code": "CQ-石青"
      },
      {
        "op": "write",
        "code": "CQ-朱砂"
      },
      {
        "op": "read",
        "code": "CQ-矿绿"
      },
      {
        "op": "pin",
        "code": "CQ-矿绿"
      },
      {
        "op": "read",
        "code": "CQ-赭石"
      },
      {
        "op": "unpin",
        "code": "CQ-石青"
      },
      {
        "op": "write",
        "code": "CQ-石青"
      },
      {
        "op": "unpin",
        "code": "CQ-矿绿"
      },
      {
        "op": "read",
        "code": "CQ-铅白"
      },
      {
        "op": "read",
        "code": "CQ-朱砂"
      },
      {
        "op": "write",
        "code": "CQ-铅白"
      },
      {
        "op": "flush"
      }
    ]
  }
}
```

## 目录与配置

- `backend/src/domain/` 包含业务规格、输入、样本和机制实现；`progress.py` 定义可续跑的断点结构。
- `backend/src/routes/`、`services/`、`repositories/` 对应接口、执行和存取；`run_checkpoints` 表持久化回放断点。
- `backend/src/models.py` 定义用户、批次、任务、运行证据、断点与审计表。
- `backend/tests/` 为无外部依赖的 unittest 用例，在 `backend/` 下执行 `python -m unittest discover -s tests`，覆盖任意断点续跑等价、I/O 不重复计费、围栏与 worker 接管链路。
- `backend/src/constants.py` 和 OpenAPI 定义角色与运行状态。任务状态依次为 queued、running、succeeded 或 failed。
- `.env.example` 包含回环端口、数据库驱动、Redis 地址、JWT 与 seed 配置。
- 开发时可以用 `docker compose up -d --build backend worker` 单独迭代 Python 服务。BI 或其他下游可读取导出的 JSON。
- 停止并清除本次演示数据使用 `docker compose down -v --remove-orphans`。

## 许可证

本批项目使用 MIT License，见 LICENSE。
