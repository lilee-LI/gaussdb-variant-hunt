# 内核事实与误报基线（Kernel Facts）

> 举一反三引擎内置的精简内核事实清单，用于在 Stage 3 质疑者反证阶段拦截典型 C++ 内核误报。每条事实均保留精确源码证据，可通过 `scripts/verify_facts.py --repo <openGauss-repo> --strict` 定期体检漂移。

### [FACT-001] `EXEC_BACKEND` 在 openGauss 构建中无条件开启
- **范围**：`global, threadpool_session_guc` | **证据**：`src/include/c.h:1203` | **类型**：`build-fact`
- **事实**：`EXEC_BACKEND` 在 openGauss 构建中无条件定义，因此 Linux 下 `read_nondefault_variables()` 及相关 GUC 非默认值加载路径均被编译且真实可达。

### [FACT-002] `-DPGXC` 默认开启，分布式与单机通过 `ENABLE_MULTIPLE_NODES` 区分
- **范围**：`global, threadpool_session_guc, execution_engines` | **证据**：`cmake/src/build_options.cmake:184; src/gausskernel/process/tcop/postgres.cpp:5277` | **类型**：`build-fact`
- **事实**：CMake 构建选项中 `-DPGXC` 默认开启；真正区分分布式 CN/DN 构建与单机集中式构建的编译宏是 `ENABLE_MULTIPLE_NODES`。

### [FACT-003] 磁盘 CStore `RelMaxFullCuSize=60000` 与 HTAP 无压缩上游门限
- **范围**：`cstore_compression, storage_engines` | **证据**：`src/gausskernel/storage/access/common/reloptions.cpp:222-225; src/gausskernel/storage/htap/imcstore_insert.cpp:66` | **类型**：`reachability-gate`
- **事实**：磁盘 CStore 将 `max_batchrow` 限制在 `RelMaxFullCuSize = 60000`，且 HTAP `IMCStoreInsert` 当前硬编码 `m_compress_modes = 0`（`COMPRESS_NO`）；要求单 CU 行数 `> 60000` 或 `>= 65536` 的编解码溢出缺陷均受此上游运行门限约束。

### [FACT-004] 表达式切用户（`ii_ExpressionUsers`）仅限索引表达式，CHECK/DEFAULT 遵循 PG 调用者语义
- **范围**：`ddl_expression_privilege` | **证据**：`src/gausskernel/optimizer/util/clauses.cpp:2412,2428; src/gausskernel/runtime/executor/execMain.cpp:2602` | **类型**：`design-contract`
- **事实**：openGauss 有意仅对索引表达式执行用户切换（`ii_ExpressionUsers` / `change_user`）；部分索引谓词（`ii_Predicate`）、CHECK 约束、DEFAULT 表达式及生成列遵循标准 PostgreSQL 调用者语义。

### [FACT-005] `index_concurrently_create_copy` 先 `skip_build=true` 后由 `BuildIndexInfo` 重建
- **范围**：`ddl_expression_privilege` | **证据**：`src/common/backend/catalog/index.cpp:1421,1459-1479,1584,1608` | **类型**：`skeptic-exemption`
- **事实**：`index_concurrently_create_copy` 覆写 `indexInfo` 字段时未重算 `ii_ExpressionUsers`，但其调用 `index_create` 时传入 `skip_build=true`，后续在真正构建索引前会通过 `BuildIndexInfo` 重新构建。

### [FACT-006] `GUC_SUPERUSER_ONLY` 仅校验 SHOW，不拦截 SET
- **范围**：`threadpool_session_guc` | **证据**：`src/common/backend/utils/misc/guc.cpp:8232` | **类型**：`build-fact`
- **事实**：`GUC_SUPERUSER_ONLY` 标志仅在 `SHOW` 路径检查，不会在 `set_config_option` 中拦截 `SET`；绑定到 `g_instance` 的 `PGC_USERSET` 参数若未设为 `PGC_SUSET`/`PGC_SIGHUP`，普通会话仍可修改。

### [FACT-007] 行存 `JOIN_RIGHT_ANTI_FULL` 需不可重分布的可哈希连接键触发
- **范围**：`execution_engines, join_operators` | **证据**：`src/gausskernel/optimizer/plan/createplan.cpp` | **类型**：`reachability-gate`
- **事实**：在 `IS_STREAM_PLAN` 下，行存执行器的 `JOIN_RIGHT_ANTI_FULL` 计划需要不可重分布但可哈希的连接键（如 `float8`、`inet`、`bit`），否则优化器会改写为向量化或重分布计划。

### [FACT-008] libpq 客户端位于 `src/common/interfaces/libpq/`，`PQgetCopyData` 有 ~1GB OOM 兜底
- **范围**：`global, replication_channels` | **证据**：`src/common/interfaces/libpq/fe-protocol3.cpp:1441-1478; src/common/interfaces/libpq/fe-misc.cpp:437-459` | **类型**：`build-fact`
- **事实**：openGauss 的 libpq 客户端源码位于 `src/common/interfaces/libpq/`（非 `src/interfaces/libpq/`）；`fe-protocol3.cpp` 中的 `PQgetCopyData`/`getCopyDataMessage` 受 `int` 倍增上限（约 1GB）与 OOM 处理约束。

### [FACT-009] `enable_mix_replication` 已强制禁用；`pq_copymsgbytes` 不保护其之前执行的 `palloc(len)`
- **范围**：`replication_channels` | **证据**：`src/gausskernel/optimizer/commands/variable.cpp:711-721; src/common/backend/libpq/pqformat.cpp:597-599` | **类型**：`skeptic-exemption`
- **事实**：`enable_mix_replication` 在 openGauss 中已被强制禁用（`WalDataRcvReceive` 为死代码）；`pq_copymsgbytes` 仅在调用时校验 `datalen >= 0` 与游标剩余字节，不会保护在其之前执行的 `palloc(len)` 或 `palloc(len + 1)`（须核查先后顺序与 `uint32` `len + 1` 回绕）。

### [FACT-010] `gs_job_attribute.owner` 存十进制 OID 字符串，`check_object_is_visible` 默认 `is_readonly=true`
- **范围**：`job_scheduler_events, ddl_expression_privilege` | **证据**：`src/common/backend/catalog/gs_job_attribute.cpp:92-98,281-305; src/include/catalog/gs_job_attribute.h:245` | **类型**：`build-fact`
- **事实**：`gs_job_attribute.owner` 通过 `get_role_name_str()` 存储十进制角色 OID 字符串，而 `pg_job.log_user` 与 `priv_user` 存角色 `Name`；`check_object_is_visible(obj)` 默认 `is_readonly=true`（允许拥有 `EXECUTE_ANY_PROGRAM` 访问 program），所有写路径必须显式传入 `false`。

### [FACT-011] 内置函数系统表更新受 `IsInplaceUpgrade` 限制，新建集群默认 `PUBLIC EXECUTE`
- **范围**：`global, fenced_udf_admin_builtins` | **证据**：`src/gausskernel/storage/access/heap/heapam.cpp:6244-6249; src/common/backend/utils/misc/superuser.cpp:36` | **类型**：`build-fact`
- **事实**：`simple_heap_update` 在 `IsInplaceUpgrade` 为 off 时禁止更新内置系统表元组（`< FirstBootstrapObjectId`）；新建 `initdb` 集群中 `pg_catalog` 内置函数默认保留 `PUBLIC EXECUTE`，因此危险分支须做运行时校验（`superuser()`），而升级 SQL 中的 `REVOKE ALL` 若影响无害只读分支会造成 ACL 分叉。

### [FACT-012] `pg_terminate_session`/`pg_cancel_session` 与 `xlog_recycle` 系列已有权限校验
- **范围**：`fenced_udf_admin_builtins, threadpool_session_guc` | **证据**：`src/gausskernel/process/threadpool/threadpool_sessctl.cpp:209-231; src/gausskernel/storage/access/transam/xlogfuncs.cpp:911-964` | **类型**：`skeptic-exemption`
- **事实**：`pg_terminate_session` 与 `pg_cancel_session`（`tid != sid`）经由 `ThreadPoolSessControl::SendSignal -> CheckPermissionForSendSignal` 校验权限；`pg_enable/disable_delay_{xlog,ddl}_recycle` 系列均调用 `pg_check_xlog_func_permission()`。

### [FACT-013] `ATController` Phase-1 预检后按升序执行 Phase-2（`AT_PASS_ADD_CONSTR=7` 先于 `AT_PASS_MISC=9`）
- **范围**：`htap_imcs_ddl, ddl_expression_privilege` | **证据**：`src/include/commands/tablecmds.h:48-60; src/gausskernel/optimizer/commands/tablecmds.cpp:8493-8503,9247; src/gausskernel/storage/htap/imcs_hash_table.cpp:74-98` | **类型**：`build-fact`
- **事实**：`ATController` 在 Phase 1 先评估全部 `ATPrepCmd` 守卫，再按升序执行 Phase 2（`AT_PASS_DROP=0` ... `AT_PASS_ADD_CONSTR=7` [含 `AT_Imcstored`] ... `AT_PASS_MISC=9` [含 `AT_SetCharsetCollate`/`AT_ConvertCharset`]）；IMCS 描述符仅存于共享内存（重启后为空，无描述符则无 IMCU 读路径）。

### [FACT-014] `pq_getmessage(s, maxlen)` 包含 4 字节长度头；`dummyStandbyMode` 仅在分布式宏下赋值
- **范围**：`replication_channels` | **证据**：`src/common/backend/libpq/pqcomm.cpp:1525-1530; src/common/interfaces/libpq/fe-exec.cpp:2665-2669; src/gausskernel/process/postmaster/postmaster.cpp:2159-2164` | **类型**：`build-fact`
- **事实**：`pq_getmessage(s, maxlen)` 将 `maxlen` 与含 4 字节头部的完整长度字比较（正文上限为 `maxlen - 4`）；`PQputCopyData` 发送单个未分片的 `'d'` CopyData 帧；`dummyStandbyMode` 仅在 `#ifdef ENABLE_MULTIPLE_NODES` 下赋值。

### [FACT-015] `WorkerThreadAmI()` 排除 `DMS_WORKER`；`ResourceOwnerRelease(BEFORE_LOCKS)` 安全清空 pin
- **范围**：`btree_index_family, shared_storage_dms_dss_dcf, transaction_locks_ipc` | **证据**：`src/include/knl/knl_thread.h:3687-3690; src/common/backend/utils/resowner/resowner.cpp:324-328` | **类型**：`skeptic-exemption`
- **事实**：`WorkerThreadAmI()` 仅对 `WORKER` 或 `THREADPOOL_WORKER` 返回 true（不含 `DMS_WORKER`）；`ResourceOwnerRelease(RESOURCE_RELEASE_BEFORE_LOCKS)` 会干净排空 `owner->nbuffers`，因此清理复用对 buffer pin 是安全的。

### [FACT-016] `BtRootbufCacheBeginRevoke` 仅等待 `activeBorrowers`，进程静态守卫免淘汰
- **范围**：`btree_index_family, shared_storage_dms_dss_dcf` | **证据**：`src/gausskernel/storage/access/nbtree/nbtpage.cpp:1004-1006,1175-1177` | **类型**：`build-fact`
- **事实**：`BtRootbufCacheBeginRevoke` 仅等待 `activeBorrowers`（不等待 `cachedPins`）；`g_btRootbufGuards[]` 为进程静态数组，`revoking != 0` 的守卫槽位免受淘汰回收。

### [FACT-017] `JOB_WORKER` 子进程 `SIGCHLD=SIG_DFL` 可安全 `fork()`；`create_credential_internal` 仅超户可调用
- **范围**：`job_scheduler_events, external_command_exec` | **证据**：`src/gausskernel/process/job/job_worker.cpp:120; src/common/backend/catalog/gs_job_attribute.cpp:666-673` | **类型**：`skeptic-exemption`
- **事实**：`JOB_WORKER` 以独立 `fork` 子进程运行且 `SIGCHLD=SIG_DFL`，因此其内部 `fork()` 安全；`create_credential_internal` 强制要求 `superuser()` 且无 alter-credential 路径。

### [FACT-018] 客户端 Query/COPY 路径的 `pq_getmessage(s, 0)` 有意仅受 `MaxAllocSize` 兜底
- **范围**：`replication_channels, execution_engines, global` | **证据**：`src/gausskernel/optimizer/commands/copy.cpp:683; src/gausskernel/process/tcop/postgres.cpp:935` | **类型**：`design-contract`
- **事实**：客户端驱动的 Query/COPY 消息长度由客户端 SQL/数据决定，协议层仅依赖 `MaxAllocSize`（约 1GB）兜底是有意设计；仅复制与节点间内部协议握手/控制消息（如 `walsender`/`datasender` 的 `ProcessStandbyMessage`）要求显式消息长度上限。
