# ppchat

本机微信聊天记录的解密、入库和导出工具。支持 **macOS 微信 4.x** 与 **Windows 微信 4.0**（进程名 `Weixin.exe`）。不支持 Windows 微信 3.x（`WeChat.exe`）。

采集层负责解密，结果写入 `~/.ppchat/ppchat.db`。之后可以按群、按天导出，或走本机只读 HTTP API。汇总 / 需求提取由 agent 读导出结果再写回，编排见 [`SKILL.md`](SKILL.md)。

需要 **Python 3.10+**。命令一律走仓库里的虚拟环境。

| 平台 | 解释器 |
| --- | --- |
| macOS | `./.venv/bin/python` |
| Windows | `ppchat.cmd` 或 `.venv\Scripts\python.exe` |

---

## 安装

不走 git 时：从 [Releases](https://github.com/suvinseptue/ppchat/releases/latest) 下载 `ppchat-*.zip`，解压后进入目录，再按下面做。

### Windows（一键）

1. 下载 zip 后**先解压到普通文件夹**（例如 `D:\ppchat`）。不要在压缩包窗口里直接打开，否则会落到 Temp，找不到 `tools\install_windows.ps1`。
2. 双击解压后的 **`install.cmd`**。这一步**不要**“以管理员身份运行”。

脚本会：没有 Python 3.10+ 就装 3.12、创建 `.venv`、安装 `requirements.txt`、建立 `%USERPROFILE%\.ppchat` 并写入 `config.json`。

刚装完 Python 若仍提示找不到解释器：关掉窗口，再双击一次 `install.cmd`（刷新 PATH）。脚本可反复跑。

微信数据目录 `db_root` 对不上时，改 `%USERPROFILE%\.ppchat\config.json`：

```json
{"db_root": "D:\\WeChatFiles\\xwechat_files"}
```

指向含 `<账号>\db_storage\` 的那个 `xwechat_files` 目录。

更细的路径表和排错见 [`docs/windows-install.md`](docs/windows-install.md)。

不想双击时：

```bat
cd /d D:\path\to\ppchat
powershell -NoProfile -ExecutionPolicy Bypass -File tools\install_windows.ps1
```

### macOS

```bash
cd /path/to/ppchat
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
```

---

## 一次性：抓解密密钥

密钥按微信账号基本不变，缓存在 `~/.ppchat/keys.json`（Windows 即 `%USERPROFILE%\.ppchat\keys.json`）。只在文件丢失、换账号、或出现新库时重做。

### Windows

1. 打开并登录微信 **4.0**（任务管理器里应是 `Weixin.exe`）。
2. 右键 **`setup-keys.cmd`** → 以管理员身份运行。

杀软可能拦截读进程内存；扫不到时把仓库和 `.venv\Scripts\python.exe` 加入排除。4.1+ 不再明文缓存 `x'<hex>'` 时，扫描器会用各库文件头 salt 抓内存窗口再 HMAC 校验。

### macOS

不要重签 `/Applications/WeChat.app`。只用 `~/.ppchat/extract/` 里的临时副本，抓完即删。终端需要「完全磁盘访问」。

```bash
bash tools/get_keys.sh status    # 正版必须是腾讯签名；若已被 ad-hoc，先从官网覆盖安装
bash tools/get_keys.sh prepare   # 复制正版到 ~/.ppchat/extract/ 并只给副本签名
killall WeChat 2>/dev/null || true
sudo lldb -o "command script import tools/lldb_capture.py" -o "ppc_waitfor"
# 另开一个终端：
open -n "$HOME/.ppchat/extract/WeChat.app"
# 登录并打开几个聊天，待 [+] captured key 停止增长后：
#   (lldb) ppc_dump
#   (lldb) quit
bash tools/get_keys.sh cleanup
./.venv/bin/python tools/build_keymap.py
```

---

## 使用

在仓库根目录。Windows 把下面的 `./.venv/bin/python` 换成 `ppchat.cmd` 即可。

### 入库

解密并写入 `~/.ppchat/ppchat.db`，可反复跑。

```bash
# 某个群（推荐）
./.venv/bin/python -c "from ppchat import parse; print(parse.ingest(chat_wxid='群wxid@chatroom'))"

# 全部群
./.venv/bin/python -c "from ppchat import parse; print(parse.ingest())"
```

### 搜索会话（按名称 / wxid / 拼音）

```bash
./.venv/bin/python -m ppchat.search 富德                # 已入库的排前面，后面是微信里有但还没入库的
./.venv/bin/python -m ppchat.search jzxzz --groups      # 拼音首字母，只看群
./.venv/bin/python -m ppchat.search 张总 --store-only   # 只查已入库的（不解密微信库，更快）
```

页面顶部的搜索框同样可用，回车直接打开第一个结果。

### 定时拉取某个群（每分钟）

```bash
./.venv/bin/python -m ppchat.watch 富德系统支持               # 群名 / 拼音（须唯一匹配）或 群wxid@chatroom
./.venv/bin/python -m ppchat.watch 群wxid@chatroom --interval 30
```

每轮解密后增量写入 `~/.ppchat/ppchat.db`（重复的自动跳过），Ctrl-C 停止。单轮出错（例如微信正在写库）只记日志，下一轮重试。

### 聊天图片

已有环境先运行 `./.venv/bin/python -m pip install -r requirements.txt` 安装 Pillow。入库、定时拉取和导出会自动补图，顺序如下：

1. **解密微信的 `.dat`**：按消息的 `packed_info_data` 找到 `msg/attach/<md5(会话)>/<月份>/Img/<hash>[_h|_t].dat` 并解密。优先使用与消息 XML md5 一致的原图，其次是高清图（`_h`）、普通图，最后才用缩略图（`_t`）。
2. **按 MD5 匹配可读图片**：在本机目录中查找内容与消息 MD5 完全一致的图片，文件改名不影响匹配。

结果统一保存到 `~/.ppchat/images/<sha256>.<ext>`，微信清理缓存后仍可查看。

图片密钥不需要扫描微信内存。微信会在 `kvcomm` 目录留下 `key_<code>_*` 文件，按 `aes = md5(code + wxid)[:16]`、`xor = code & 0xff` 推导出候选密钥，用一个样本 `.dat` 能否解出有效图片来验证。验证通过后缓存到 `~/.ppchat/image_key.json`；缓存的密钥失效时会自动重新推导。也可以手工写入该文件来覆盖。此方法参考 [yichen-wechat-local-vault](https://github.com/mcncarl/yichen-skills/tree/main/yichen-wechat-local-vault)，已在 macOS 4.x 上验证；Windows 的 `kvcomm` 路径尚未实机验证。`tools/find_image_key_windows.py` 输出的 `image_key_windows.json` 只有 AES 候选、没有 XOR 值，不会被自动读取。确认后可手工写入 `image_key.json`，格式为 `{"aes_key": "...", "xor_key": <0-255>}`。

只在微信里打开过的图片才有原图，未打开的只有缩略图。这类记录状态为 `extracted`、`error` 为 `thumbnail_only`。之后在微信里点开该图片，下次同步会自动替换为原图。

```bash
# 回填所有已入库的图片，可重复运行（先从 message_0.db 补齐 .dat 引用，加 --no-backfill 跳过）
./.venv/bin/python -m ppchat.image_sync

# 仅回填一个会话，同时查找另存的原图
./.venv/bin/python -m ppchat.image_sync --chat '群wxid@chatroom' --source '/原图目录'
```

MD5 匹配默认查找 `~/.ppchat/images/` 和微信账号下 `temp/`、`cache/` 中的可读图片。支持 PNG、JPEG、GIF、WebP、BMP。很多图片解密后是 WXGF/HEVC 格式，需要安装 FFmpeg 并加入 PATH 才能预览和导出为 PNG。没有 FFmpeg 时会改用其他画质，都不可用时 `error` 为 `ffmpeg_required`。单个文件上限 64 MiB，像素上限 4000 万。

输出中各字段含义：

- `decrypted`：新解密的 `.dat`。
- `linked`：按 MD5 新关联的图片。
- `existing`：已有，包括仍在等原图的缩略图。
- `pending`：本机没有对应文件。`error` 为 `image_key_unavailable` 表示推导不出图片密钥。
- `failed`：缺少引用、文件损坏或格式无法读取。仅启动 HTTP 服务不会扫描本机文件。

### 实时消息页面

另开一个终端起 HTTP API，浏览器打开 <http://127.0.0.1:5030/>，选群后每 5 秒轮询新消息和待补图片。点击缩略图可放大，按 Esc 关闭。“历史图片”按时间倒序列出该会话所有已关联的图片。

```bash
./.venv/bin/python -m ppchat.api_http
```

### 导出某群某天

```bash
./.venv/bin/python -c "from ppchat import app; b=app.export_day('群名','2026-08-17'); print(b['_bundle_dir'], b['message_count'])"
```

生成 `out/<群名>/<日期>/messages.json`。按日和增量导出都会把可用图片放进同级 `images/` 目录。消息的 `images[]` 中保留本机路径 `local_path`，并提供相对路径 `bundle_path`、状态 `status` 和原因 `error`。旧导出包需要重新导出才会包含图片。

### 本地 HTTP API（只读，绑定 127.0.0.1）

```bash
./.venv/bin/python -m ppchat.api_http
```

打开 <http://127.0.0.1:5030/docs>。端点：`/groups`、`/contacts`、`/chats/search`、`/messages`（支持 `after_id`）、`/messages/{id}`、`/live/messages`、`/health`；`/` 是实时消息页面。

用 `/messages/{id}/images` 查看附件状态，`/images/{attachment_id}` 读取大图，添加 `?thumb=true` 获取缩略图。`/live/photos?chat=<wxid>` 返回会话的历史图片列表。

### 汇总与需求

读 `messages.json`，再调用 `app.save_summary` / `app.save_requirements` 写回。输出格式和跨对话分析位点见 [`SKILL.md`](SKILL.md) 与 `ppchat/app.py` 顶部说明。

---

## 路径

| 路径 | 作用 |
| --- | --- |
| `~/.ppchat/` | 工作目录（Windows 为 `%USERPROFILE%\.ppchat\`） |
| `~/.ppchat/keys.json` | 密钥缓存 |
| `~/.ppchat/ppchat.db` | 入库后的归一化库 |
| `~/.ppchat/config.json` | Windows 可写 `db_root` 覆盖微信数据目录 |
| 仓库 `.venv/` | Python 虚拟环境 |
| 仓库 `out/` | 导出的分析包 |

默认微信数据目录：

- macOS：`~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files`
- Windows：`%USERPROFILE%\xwechat_files`（4.x 默认；也可从 `Documents\xwechat_files`、注册表或 `config.json` 覆盖）
