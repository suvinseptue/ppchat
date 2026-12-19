---
name: ppchat
description: 解密并处理本机微信(macOS 4.x / Windows 4.0)聊天记录：把某个群某天的消息汇总成结构化结果，并从中提取需求、关联截图。当用户要“汇总某个微信群某天的聊天”“收集群里的需求”“看看某群昨天聊了什么”时使用。
---

# ppchat — 微信聊天记录处理

本机微信 4.x（macOS）/ 4.0（Windows）聊天记录的解密 + 汇总 + 需求提取工具。分层：采集(解密) → 存储(归一化 SQLite) → 通用 Access API → 应用层(汇总/需求，由 agent 推理)。

约定：所有命令用仓库内的虚拟环境（macOS `./.venv/bin/python`，Windows `ppchat.cmd` / `.venv\Scripts\python.exe`）。

## 一次性准备：抓取解密密钥（很少需要重做）

密钥按微信账号是永久的，已缓存在 `~/.ppchat/keys.json`。**仅在以下情况**需要重新抓取：`keys.json` 丢失、换了微信账号、或出现抓取时未加载的新数据库。

```bash
killall WeChat
sudo lldb -o "command script import tools/lldb_capture.py" -o "ppc_waitfor"
# 启动微信并登录、打开几个聊天；待 [+] captured key 停止增长后：
#   (lldb) ppc_dump
#   (lldb) quit
./.venv/bin/python tools/build_keymap.py      # 生成 ~/.ppchat/keys.json (应 18/18)
```

细节见 `docs/superpowers/specs/2026-08-15-ppchat-wechat-skill-design.md`。

## Windows（微信 4.0）

Windows 微信 4.0（进程 `Weixin.exe`）与 macOS 4.x 共用同一套 SQLCipher 4 解密 / ingest / 存储。差异只在取密钥：以**管理员**运行、微信需**登录中**，扫进程内存即可，**无需**重签名 / 关 SIP / extract 副本。3.x（`WeChat.exe`）不支持。

```bat
install.cmd          # 一键：缺 Python 则安装、建 .venv、装依赖、写 %USERPROFILE%\.ppchat
setup-keys.cmd       # 仅此步需手工：微信已登录 + 右键管理员运行
ppchat.cmd -c "from ppchat import parse; print(parse.ingest())"
```

分步说明、路径表、故障排除见 `docs/windows-install.md`。

手动等价（管理员 PowerShell / cmd，`Weixin.exe` 已登录）：

```bash
python tools/find_keys_windows.py
python tools/build_keymap.py %USERPROFILE%\.ppchat\candidates_windows.json
```

数据目录默认 `%USERPROFILE%\xwechat_files`（也会看 `Documents\xwechat_files`）；也可在 `%USERPROFILE%\.ppchat\config.json` 写 `"db_root"` 覆盖。杀软 / EDR 可能拦截 `ReadProcessMemory`。4.1+ 若不再缓存 `x'<96hex>'` 字面量，扫描器会改用各库文件头 salt 在内存里抓 ±2KiB 窗口，再 HMAC 校验。

## 日常流程（无需 sudo）

### 1. 入库（解密 + 归一化，可反复运行、幂等）

```bash
# 入某个群（推荐先入目标群）
./.venv/bin/python -c "from ppchat import parse; print(parse.ingest(chat_wxid='43421369381@chatroom'))"
# 或入全部群
./.venv/bin/python -c "from ppchat import parse; print(parse.ingest())"
```

数据落在 `~/.ppchat/ppchat.db`。

### 2. 导出某群某天的分析包

```bash
./.venv/bin/python -c "from ppchat import app; b=app.export_day('富德系统支持','2026-08-17'); print(b['_bundle_dir'], b['message_count'])"
```

生成 `out/<群名>/<日期>/messages.json`。

### 3. 汇总 + 需求提取（agent 推理，Approach A）

读 `out/<群名>/<日期>/messages.json`，据此产出两份结构化结果，并用 app 写回：

- `app.save_summary(group, date, summary_dict)` → 写 `summary.json` + 渲染 `summary.md`
- `app.save_requirements(group, date, requirements_dict)` → 写 `requirements.json`

输出 schema 见 `ppchat/app.py` 顶部 docstring。要点：
- summary：`overview` + `topics[]`(title/detail/participants/message_ids) + `participants[]` + `todos[]`。
- requirements：每条含 `title/detail/raised_by/status/message_ids/images[]`；`images` 关联截图（`message_id` + `src_ref`）。优先读取导出目录下的 `bundle_path`，或查看本机 `local_path`。附件未关联时保留消息引用。

参考产物：`out/富德系统支持/2026-08-17/`。一次性生成脚本示例：`tools/produce_20260817.py`。

### 4. 事件分析位点（跨对话续跑）

位点按「群 + 种类」记在 `~/.ppchat/ppchat.db` 的 `analysis_cursors`。种类名由你（agent）对照已有列表识别，代码不对词、没有别名表。

```bash
./.venv/bin/python -c "from ppchat import app; print(app.list_cursors('富德系统支持'))"
./.venv/bin/python -c "from ppchat import app; print(app.get_cursor('富德系统支持','需求分析'))"
./.venv/bin/python -c "from ppchat import app; b=app.export_after('富德系统支持', after_message_id=123); print(b['_bundle_dir'], b['message_count'])"
./.venv/bin/python -c "from ppchat import app; print(app.save_cursor('富德系统支持','需求分析', 456, kind_label='需求统计'))"
```

编排：

1. `parse.ingest` 目标群（与现在相同）。
2. 从用户话里解析群；对不上或多个匹配则先问，不写位点。
3. `list_cursors(group)`，判断此次分析对应哪个已有 `kind`，或应新开。
   - 对不上 / 多个都像：问用户。
   - 续跑：用**已有行的** `kind` 调 `get_cursor`（不要因为用户说了近义词就另写一行）。
   - 新开：用用户这句话里的说法当 `kind`。
4. 无位点（`get_cursor` 为 `None`，含消息已删导致的失效）：问从哪天或哪条开始。不要 `export_after` 全量，也不要默认「今天」。
5. 有位点：`export_after(group, after_message_id=cursor['last_message_id'])`。
6. 用户指定了日期区间：`export_after(group, since=..., until=...)`（unix 秒；`until` 不含）。
7. `message_count == 0`：告诉用户没有新消息，**不要** `save_cursor`。
8. 读 bundle 做分析，按现有方式写产物（`save_requirements` / `save_summary`）。
9. 用 bundle **最后一条**的 `id` 调 `save_cursor`。结束时用一句话说清：种类、推到哪条消息、时间。

说法对照：

- 「根据最近聊天做需求汇集」→ 有位点从其后开始；没有则先问起点。
- 「从上一次需求分析之后再统计」→ 对照已有种类续跑，复用该行 `kind`。
- 「从 8 月 20 日开始做事件复盘」→ 新种类 `事件复盘`，`since` 为那天 0 点。

### 5. 需求同步 Linear（适用于任意群）

把 `requirements.json` 里未完成的需求建成 Linear issue。群 → team / project 的对应关系先问用户（已知：`富德系统支持` → team `Ppfans_tech`，project `Shipping Container`）；状态 Backlog，不设优先级。

**类型标签：每条必须且只能打一个 `Bug` / `Feature` / `Improvement`**，同时写进该条需求的 `"type"` 字段。按顺序判：

1. **是否违背预期？** 预期 = PRD / 设计稿 / 已约定的行为，或常识上的正确（数据不丢、不报错、算得对）。现有功能表现与之不符 → `Bug`。修好后只是「回到本该的样子」，不新增能力。
2. **这个能力以前有没有？** 完全没有、要新增场景 / 入口 / 流程 / 业务对象 / 数据维度 → `Feature`；已有且能用，只是要更好 → `Improvement`。
3. **拿不准时看诉求本质**：纠正（系统错了）→ `Bug`；新增（以前解决不了）→ `Feature`；优化（能解决但效率 / 体验 / 性能 / 易用性不够）→ `Improvement`。

一句话：**错了是 Bug，没有是 Feature，不够好是 Improvement。**

边界：

- 「设计如此，但用户觉得不合理」→ 不是 Bug。只改体验 → `Improvement`；要改业务规则本身 → `Feature`。
- 文档没写、系统也没处理的边界情况：导致数据错误 / 崩溃 → `Bug`；只是体验差 → `Improvement`。
- 在已有页面上加能力：引入新的交互流程或数据对象 → `Feature`；小调整（多一个筛选项、默认值、文案）→ `Improvement`。

**附加标签**（可叠加在类型标签上）：`待商定`（方案未对齐，落地前要商定口径或规则）、`phase 2`（明确放到后续阶段）。

同步规则：

- 已带 `"linear": "<ID>"` 的需求跳过（幂等）。
- 建之前先对该 project 已有 issue 查重：重复 → 在原 issue 下评论补充，不新建；原 issue 已 Canceled → 不重开，新建并 `relatedTo` 关联。
- 建好后把 issue ID 写回该条需求的 `"linear"` 字段（重新 `save_requirements`）。
- 有提出人截图的，作为附件挂到 issue 上。

## 本地 HTTP API（通用数据原语，只读，绑定 127.0.0.1）

```bash
./.venv/bin/python -m ppchat.api_http      # http://127.0.0.1:5030  (/docs 有交互文档)
```

端点：`/groups`、`/contacts`、`/messages?chat=<wxid>&since=&until=&limit=&offset=`、
`/messages/{id}`、`/messages/{id}/images`、`/images/{attachment_id}`、`/live/photos?chat=<wxid>`、`/health`。此层不含业务逻辑。

## 现状 / 未做

- 分析位点已落地（`app.list_cursors` / `get_cursor` / `save_cursor` / `export_after`）。种类语义匹配由 agent 做，不在代码里。
- 入库、定时拉取和导出会补图：先解密微信 `msg/attach` 下的 `.dat`（图片密钥由 `kvcomm` 文件名推导，缓存在 `~/.ppchat/image_key.json`），再按 MD5 匹配本地可读图片。用 `./.venv/bin/python -m ppchat.image_sync` 回填历史附件，可加 `--source <原图目录>`。`error=thumbnail_only` 表示只有缩略图，原图要等用户在微信里打开后才会出现；`pending` 或 `failed` 时检查 `error`。
- 语音转写、appmsg 细分、群内昵称解析：未做。
