# 21 程序接口与人工智能助手

[返回总目录](00_操作手册.md)

主窗口底部的 **AI** 可打开对话面板，在 <span title="设置">**Settings**</span> 中选择模型服务。外部 Python 或 MCP 客户端通过 <span title="显示设置 → 其他 → MCP">**Display → Others → MCP**</span> 连接。导出与回放操作包无需连接模型，步骤见[第 19 章](19_可复现分析与操作回放.md)。

## 21.1 接口与使用场景

| 要完成的任务 | 使用方式 |
| --- | --- |
| 在正在审阅的项目中查标注、定位画面、协助编辑 | 外部 Python 程序或支持标准输入输出的 MCP 客户端连接 <span title="显示设置 → 其他 → MCP">**Display → Others → MCP**</span> |
| 在软件里直接提问或请求操作 | 底栏 <span title="打开 Boutlist">**Open Boutlist**</span> 左侧的 **AI**，无需先启动 MCP |
| 开发内部工具、在测试中直接检查状态 | 进程内 `window.reviewer_api`，无需启动 MCP |
| 将当前审定结果和独立分析脚本交给别人 | 使用[<span title="文件">**File**</span> → <span title="脚本">**Script**</span>](22_输出数据分析指南.md#227-运行与核验脚本) |
| 在没有窗口的机器上分析已保存的项目 | 直接使用[第 22 章](22_输出数据分析指南.md)的 Reader 和离线分析示例 |

外部客户端通过本机套接字与当前窗口通信。AI 助手能向你指定的模型服务发送请求。两者共用同一套操作，分别授权。要检查外部模型将收到的内容，请先用项目副本试用。

## 21.2 MCP 连接与权限

1. 在 <span title="显示设置 → 其他 → MCP → 详情">**Display → Others → MCP → Details**</span> 中选择 <span title="禁用、只读、读写">**Disabled、Read only、Read and write**</span>。新安装默认只读，已有的关闭偏好继续生效。外层 <span title="启用">**Enable**</span> 开关决定是否随 Reviewer 启动，保存“<span title="其他">**Others**</span>”或“<span title="全部">**All**</span>”可记住偏好。详情里的权限只影响本次运行。每次启动都需要重新授权写入。参见[视频第 8 章第 07 讲 · 08:49](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=529s)。
2. <span title="只读">**Read only**</span> 允许 12 项查询，包括画面、标注、路径和未保存修改。<span title="读写">**Read and write**</span> 另允许 25 项操作，包括编辑、撤销和写文件。权限切换立即影响本窗口的所有外部客户端。<span title="禁用">**Disabled**</span> 会停止监听并使本次会话密钥失效。关闭内置助手不影响 MCP。
3. <span title="复制配置">**Copy configuration**</span> 提供仅在当前会话有效的 JSON。程序使用本机套接字和标准输入输出，默认由 `uv` 启动随附的 `scripts/reviewer_mcp.py`。首次启动可能下载依赖。也可把命令改为已安装 `mcp>=1.20,<2` 和 `PySide6-Essentials>=6.7,<7` 的 Python 3.11 或更高版本，参数只保留脚本的绝对路径。环境变量 `AR_REVIEWER_SESSION` 必须保留。不要将配置提交到仓库、分享给他人或粘贴到聊天正文。
4. 先打开项目副本，在外部客户端输入“用 reviewer 的 state 和 scene 查看当前帧、选中的 ID 和未保存状态，不做修改”。要试编辑，切到读写，让客户端读取最新 revision，只修改一个框，读取 annotations 和 history 核验，再 undo。等待画布叠加帧与目标帧一致后再判读图像。系统文件选择器、授权和未开放的确认框仍需本地处理。收到 pending 或超时后先检查状态，原操作仍可能完成。

### 21.2.1 外部客户端配置

| 客户端 | 接入步骤 |
| --- | --- |
| Codex 桌面端和 CLI | 在 Reviewer 中点击一次 <span title="复制 Codex TOML">**Copy Codex TOML**</span>。将对应的 `[mcp_servers.reviewer]` 和 `.env` 小节加入或替换到 `~/.codex/config.toml`，其他配置保持原样。Windows 默认目录为 `%USERPROFILE%\.codex`，自定义目录以 `CODEX_HOME` 为准。首次配置后重连 MCP 或重启 Codex，再调用 `state`。 |
| Claude Desktop、Claude Code 和 <span title="光标">**Cursor**</span> | 将 <span title="复制配置">**Copy configuration**</span> 的 `reviewer` 项合并到客户端私有配置的 `mcpServers` 下。也可用图形界面填写 STDIO 的三个字段。重启服务后检查可用工具。 |
| VS Code | 在用户级 MCP 配置的 `servers` 下放入 `reviewer` 项，指定 `"type":"stdio"`，保留 `command`、`args` 和 `env`。启动该服务。 |
| 其他 MCP 客户端或自建程序 | 按相同字段设置 stdio 服务，或按 16.3 直接使用 Python。仅支持 HTTP 的客户端需要自行适配。 |

**自动重连。** TOML 中的 `AR_REVIEWER_DISCOVERY` 指向本机用户的连接文件。启用 MCP 后，每次启动都会更新会话密钥。Codex 可以先启动，Reviewer 开启后下一次调用即可连接。重启或重新启用后，先读取 `state.mcp_access` 和最新的 `revision`，写操作必须使用返回的完整修订号。即使 Codex 一直列出 38 项工具，也只有当前获准的调用会执行。若多个窗口共用同一设置文件，只有取得文件锁的窗口提供自动连接。移动脚本或更换设置文件后重新复制 TOML。参见[视频第 8 章第 08 讲 · 09:42](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=582s)。

**临时连接。** JSON 中的 `AR_REVIEWER_SESSION` 在重启或禁用后需要替换。两种连接都仅供本机使用。不要分享连接文件或会话密钥。云端模型可能收到客户端发送的内容。外部客户端自行管理对话，无需启动内置助手。

## 21.3 外部 Python 进程访问

打开项目并启动会话。自动重连可直接设置 TOML 中的 `AR_REVIEWER_DISCOVERY`。临时连接则将 JSON 配置中 `env` 下的 `AR_REVIEWER_SESSION` 值传给测试进程，避免将实际会话值写进代码、日志或共享文件。在源码根目录运行以下示例。直接调用 `request` 只需要 PySide6 或 PySide6 Essentials。不要在 Reviewer 的 GUI 线程中调用这个同步客户端。

```python
from scripts.reviewer_mcp import request

tools = request("tools")
state = request("state")
rows = request("annotations", start=state["frame"])
tabs = request("controls", query="command_mode_tabs")
print(state["frame"], rows["total"])
print(tabs["command_mode_tabs"]["choices"])
print([tool["name"] for tool in tools])
```

## 21.4 状态查询与可用操作

`request("tools")` 返回本次会话的工具与参数。只读的 12 项为 `state`、`annotations`、`scene`、`image`、`window_info`、`project`、`controls`、`table`、`items`、`history`、`trajectory_state`、`jobs`。启用操作后另有 26 项操作，共 38 项。`project` 可通过 `section` 单独读取 `points`、`events`、`event_types`、`scale`、`scale_draft`、`camera`、`roi` 或 `timeline`。未应用的标尺草稿和已提交的标定分开读取。参见[视频第 8 章第 10 讲 · 13:49](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=829s)。

在 <span title="显示设置 → 其他 → MCP → 详情 → 工具">**Display → Others → MCP → Details → Tools**</span> 中可随时查看完整清单。每项标明权限、参数和用途，带问号的参数可以省略。外部客户端使用当前会话权限，内置助手单独设置。进程内 Python 还提供 `snapshot`，合计 36 项。

| 操作 | 工具 |
| --- | --- |
| 窗口、标注及项目 | `window_info`、`state`、`scene`、`image`、`annotations`、`project` |
| 控件及历史 | `controls`、`items`、`table`、`history`、`trajectory_state` |
| 文件、导航与选择 | `open_file`、`save_as`、`playback`、`seek`、`select` |
| 编辑与撤销 | `edit`、`edit_range`、`update_box`、`undo`、`redo` |
| 交互与轨迹 | `dialog_choice`、`control`、`shortcut`、`canvas`、`tracking`、`trajectory` |
| 区间与项目编辑 | `batch`、`events`、`camera`、`scale` |
| 任务与输出 | `jobs`（只读）、`cancel_job`、`export_video`、`inference`、`source_edit`、`build_indexes` |

- `state` 返回选中项、修订号、未保存状态、待确认框和 <span title="脚本">**Script**</span> 导出或重放状态（步骤、帧号、历史覆盖和差异数）。`annotations` 每页最多读取 5,000 条当前工作标注，尚未应用的绘制预览单独保留。`image` 在进程内返回 PNG 或 JPEG 字节，在外部 Python 中返回 base64，经 MCP 返回图片内容。
- `controls` 支持 `query`、`visible_only`、`offset` 和 `limit`。优先使用固定字段名。以 `@` 开头的临时名称在重建对话框后需要重新查询。`table` 每页最多读取 200 行。源帧号从 1 开始，控件和表格索引从 0 开始。
- `window_info()` 读取主窗口的标题、逻辑尺寸和可见标签。`image(layer="window")` 截取主窗口，`layer="dialog"` 单独截取对话框，非模态对话框可用其中一个控件的 `name` 指定。`image(layer="control", name=...)` 只截取可见控件。`controls` 中的 `rect` 为所在窗口内的逻辑像素矩形。先裁剪，再按 `max_side` 缩放。截图与教程录制共用遮罩。已填写的密钥框会被遮住，普通设置、可见的助手对话、项目路径和标注会出现在画面中。分享前请核对内容。
- 弹出已开放的业务确认框时，先读 `window_info(layer="dialog")`，核对 `message`，从 `choices` 取完整按钮名。将同次返回的 `prompt` 和 `revision` 连同 `choice` 传给 `dialog_choice`。提示改变后需重新读取。普通按钮仍用 `control`。在可见输入框中按键用 `shortcut(key="Return", target=控件名)`，省略 `target` 时发给主窗口。
- `control` 接受 `name`、`verb` 和可选的 `value`。按钮用 `click`，菜单动作用 `trigger`，勾选用 `check`，选项卡与下拉框用 `index`，数值用 `value`，文本输入用 `text`，单行提交用 `submit`。表格的 `select` 和 `activate` 接受 `[行, 列]`。仅可见且启用的控件提供动作。会话授权、密码框、标准确认框和文件选择器不开放。

- `items` 读取模板列表和筛选条件树。`path=[0,1]` 指第一个分组的第二项。`control` 使用 `choose`、`activate_item` 选择或激活，`expand`、`check_item` 传入 `[path,true]` 或 `[path,false]`。批量表的 `drop_videos` 接受本地绝对路径数组。部分设置、追踪起始与重叠 ID 选择窗口开放工作按钮，按 `controls` 返回的实际列表操作。
- `history` 从最新的文档操作开始分页，`redo=true` 先列出下一项可重做的操作。曲线预览的局部撤销请核对 `trajectory_state`。`annotations` 可同时用 `track_id`、`start`、`end` 检查某一条轨迹。
- `seek`、`playback`、`select`、`undo` 和 `redo` 沿用当前编辑器的行为。`edit` 支持单行 `add`、`class`、`delete`、`set_id` 和 `update_box`。已有标注通过 `_review_uid` 定位。框使用源图像像素的中心 `x, y` 和宽高 `w, h`。类别从 `state.classes` 选择。
- `canvas` 接受已暂停的 `frame` 和 `points`。例如 `[[120,80]]` 表示单击，多点表示拖动路径。`space="source"` 使用源图像像素，`space="widget"` 使用画布逻辑像素。对裁剪或缩放后的图像，按第 21.9 节换算。还可指定 `button`、`modifiers` 和 `double`。事件直接交给 Qt 画布，由当前工具处理，无需移动系统鼠标。操作后核对受影响的标注行。

所有外部操作都需要本机授权和从 `state` 读取的最新 `revision`。进程内调用动作时传 `allow_actions=True`，修改标注及操作画布时同时传修订号。每次修改后重新读取。弹出对话框时可能返回 `pending`，继续前检查当前状态。

## 21.5 控件发现与操作

启用操作后，下面的示例列出选项卡，切到第一项，再读取当前可操作的控件。实际使用时按当前界面返回的选项选择索引。`tabs` 字段指示控件所属页面，`verbs` 为空时先检查页面、禁用状态和弹窗。

```python
tabs = request("controls", query="command_mode_tabs")["command_mode_tabs"]
print(list(enumerate(tabs["choices"])))
state = request("state")
request("control", name="command_mode_tabs", verb="index",
        value=0, revision=state["revision"])
print(request("controls", visible_only=True, limit=10))
```

要操作 <span title="脚本">**Script**</span>，切换到 <span title="文件">**File**</span> 页后对 `script_btn` 执行 `click`，再读取 `controls`。导出窗口的范围框、导出按钮和取消按钮分别是 `script.ranges`、`script.export_btn` 和 `script.cancel_btn`。点击导出会写文件。通过 `state.script` 查看进度和结果。画布工具、自定义对话框和分步任务的可用性取决于实际工作模式，不能按发现的控件总数推断全部功能都已覆盖。

## 21.6 单条标注的修改与核验

仅在项目副本中演练。选一帧只有一个框且右侧有余量的画面并暂停。以下示例将中心向右移 0.25 像素，随后读回。多目标画面请按目标身份和 `_review_uid` 明确选行。修订号用于检测标注文档变化，不能代替检查当前帧、选中项与活动工具。

```python
before = request("state")
if before["playing"] or before["busy"] or before["dialog"]:
    raise RuntimeError("Pause and finish the current operation first.")
page = request("annotations", start=before["frame"])
if page["total"] != 1:
    raise ValueError("For this example, choose a frame with exactly one annotation.")
row = page["rows"][0]
uid = row["_review_uid"]
box = {key: row[key] for key in ("x", "y", "w", "h")}
box["x"] += 0.25
result = request("update_box", uid=uid, box=box, revision=before["revision"])
if result.get("result") is not True:
    raise RuntimeError("Inspect the project before continuing.")
after = request("annotations", start=before["frame"])
print(after["rows"][0]["x"])
```

核对结果后，确认没有其他编辑插入，再在界面撤销并重新读取该帧。自动操作时可用 `request("undo", revision=result["revision"])` 撤销最近一步。`undo` 作用于当前工具的历史，不能指定某条旧记录。单行 `edit` 的最小业务参数如下，另需传入 `revision` 和 `kind`。

| `kind` | 业务参数 |
| --- | --- |
| `add` | `frame`, `track_id`, `label`, `box` |
| `delete` | `uid` |
| `class` | `uid`, `label` |
| `set_id` | `uid`, `track_id` |
| `update_box` | `uid`, `box` |

姿态行的 `pose_json` 随 `annotations` 返回。读取目标行的 `_review_uid` 与最新修订号，调用 `edit(kind="pose", uid=uid, node="head", action="place", x=120, y=80, revision=revision)`。坐标使用原始解码像素。`move` 平移整个实例，其余动作包括 `remove`、`occlude`、`restore`、`lock` 和 `swap`。允许有限的画面外坐标。锁定、只读或过期修订仍会阻止修改。可用 `undo` 撤销后回读核对。

`project(section="roi")` 返回当前区域。用 `control` 找到并显示 `roi.geometry`，将完整 `annotation-reviewer.roi` v1 JSON 字符串写入该字段，点击 `roi.apply` 后再次读取。也可打开 `roi.draw` 并发送 `canvas` 手势。原生文件对话框保留人工选择。设置 `roi.kind`、`roi.count` 和 `roi.scale_percent` 后点击 `roi.fit` 查找图形。点击 `roi.settings_btn` 可通过 `roi.search.*` 调整参数，点击 `roi.search.ok` 保存。查找与导入进度可通过 `jobs` 核对。查找完成后仍是预览，使用 `roi.slot` 及 `roi.cycle` 选择，`roi.use` 写入，`roi.discard` 取消。

交换任意两点使用 `edit(kind="pose", uid=uid, node="left_tip", action="swap", other_node="right_tip", revision=revision)`。点名取自 `pose_json.nodes`，不要传译名。两个点必须属于同一实例、未锁定且至少一个有坐标。操作保留原始候选和骨架连接。

在「<span title="编辑">**Edit**</span> → <span title="姿态">**Pose**</span>」中选中点并点击「<span title="样式">**Style**</span>」。通过 `project(section="pose_styles")` 查看已加载样式，通过 `project(section="pose_profiles")` 查看项目点位含义。复用 `controls` 与 `control` 操作 `pose.style_btn`、`pose.definitions`、`pose.links` 和 `pose.arrow_btn`。在 `pose.setup.table` 用 `cell_control` 编辑含义和显示名称。表格行列从 0 起，模型原名列只读。用 `pose.setup.save` 应用。启用 `roi.snap` 后，如有候选，使用 `roi.cycle`、`roi.use` 或 `roi.discard` 完成选择。

## 21.7 进程内调用

主窗口已存在时，GUI 线程可直接读取工作状态。参见[视频第 8 章第 15 讲 · 20:16](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=1216s)。

```python
api = window.reviewer_api
print(api.capabilities())
state = api.call("state")
page = api.call("annotations", start=state["frame"], limit=25)
```

工作线程使用 `api.submit("state")` 返回的 Future，只在主线程以外等待。`api.call("snapshot", history=True)` 只在进程内提供，返回独立分析快照。接口扩展与无头测试见[架构说明](../ARCHITECTURE_zh.md)。

## 21.8 内置 AI 助手

点击主窗口底栏 <span title="打开 Boutlist">**Open Boutlist**</span> 左侧的 **AI**，聊天面板默认停靠在右侧。拖动标题栏可以更换停靠位置，双击标题栏可以切换浮动和停靠。展开 <span title="设置">**Settings**</span> 选择服务和权限，收起后可留出更多空间看对话。只用内置助手时可以关闭本机 MCP。关闭面板会停止当前请求，保留服务设置。浮动、重新停靠时保留对话。参见[视频第 8 章第 13 讲 · 17:35](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=1055s)。

用户消息以蓝字靠右显示。回复和已执行的编辑记录居左。编辑使用 <span title="历史">**History**</span> 中的实际操作类型、时间、ID 和帧范围。<span title="详情">**Details**</span> 可展开查看原始时间戳、工具、请求次数、文本字符数和耗时。字符数仅统计发送给客户端的消息文本，无法代表模型实际收费的 token 数。若 HTTP 服务提供可公开的 `reasoning_summary`，这里会显示摘要，其他情况显示阶段状态。

在 <span title="API 密钥">**API key**</span> 右侧点击 <span title="测试">**Test**</span>，用当前服务、模型和密钥发送一条简短测试消息。结果显示在对话区。测试不附带项目数据，服务商可能计费。收到 401 时核对服务地址和密钥，模型不可用时核对模型名称与账户权限。**Codex** 使用本机已登录的可执行程序，密钥和测试按钮禁用。用 <span title="刷新">**Refresh**</span> 检查是否可列出模型，再发送只读问题验证对话。

在输入框中按 `Ctrl+Enter` 发送，按 `Enter` 换行。回复支持 Markdown 标题、列表、表格和代码。回复下方的时间表示这条消息已显示完毕。看到 <span title="等待确认">**Waiting for approval**</span> 时仍需决定是否执行。点击 <span title="执行一次">**Apply once**</span> 仅批准当前操作，点击 <span title="停止">**Stop**</span> 取消待执行操作。此前已执行的操作会保留。

例如，先用 `project(section="roi")` 核对区域编号，再通过 `roi(region=1, geometry={"center":[660,444], "radius":328})` 更新第 1 个静态圆。坐标和半径均以原视频像素计。操作只调整已有且未锁定的区域，不移动标注。重新读取区域核对结果，必要时另存标注。外部调用须按 21.4 的要求提供当前修订号。

### 21.8.1 模型与推理强度

在 <span title="设置 → 服务">**Settings → Provider**</span> 选择调用方式。选择 HTTP 服务后先确认地址，填写该服务的密钥，再点击模型旁的 <span title="刷新">**Refresh**</span>。选择下拉列表中的模型，或直接输入模型 ID。刷新只请求模型目录。部分网关不提供目录，手工输入仍可用。首次使用 Codex 时，刷新会短暂启动一个本机进程，读取登录账号可用的模型和思考强度后立即退出。下次打开时直接使用缓存。

<span title="思考强度">**Reasoning effort**</span> 选择“<span title="服务默认">**Provider default**</span>”时省略该参数。Codex 按所选模型返回的可用等级列出选项。比如在列表中选择 `gpt-6.3-astra` 和“轻度 (low)”，或 `gpt-6-luna` 和“极高 (xhigh)”。其他服务的下拉项是协议支持的候选值，具体模型未必全部接受。若提示参数不支持，请切回默认。<span title="回复语言">**Reply language**</span> 可跟随提问语言或固定为简体中文、英语。

### 21.8.2 连接方式

| 服务 | 连接和用法 |
| --- | --- |
| OpenAI compatible | 使用 Chat Completions。可接兼容网关、vLLM 或 llama.cpp。示例地址 `http://127.0.0.1:8080/v1`。输入服务器提供的模型 ID。 |
| OpenAI Responses | 使用 `/responses`，发送 `store=false`，支持图像输入和服务返回的公开摘要。 |
| Anthropic Messages、Google Gemini | 分别调用 `/messages` 和 `generateContent`。Gemini 填不带 `models/` 的模型名。 |
| Ollama、Ollama native、LM Studio | 先启动本地服务。Ollama 兼容接口用 `11434/v1`，原生接口用 `11434/api`。LM Studio 默认用 `1234/v1`。模型名可通过刷新或服务本身的列表取得。 |
| 国内及地区服务 | 已预置 DeepSeek、MiMo 及 CN、SGP、AMS 三个 Token Plan 地址、Qwen、GLM 与 GLM Coding Plan、Doubao、MiniMax、MiniMax Global、Hunyuan、Qianfan、Baichuan、ModelScope、Qiniu 和 SiliconFlow。套餐、区域和模型须与密钥一致。 |
| 其他云端和聚合服务 | OpenCode Go、OpenRouter、xAI、Groq、Mistral、Cerebras、Perplexity、Together AI、Fireworks AI、Hugging Face、Poe 使用各自的兼容接口。请确认账户允许此调用方式。 |
| Codex、Claude Code | 使用已安装、已登录的命令行客户端。模型可留空。Codex 自动查找 PATH 和 Windows 本机注册的应用，也可指定可执行文件。Claude Code 使用 `-p` 文本调用。 |
| Harness | 输入可信程序路径。程序从标准输入读取 UTF-8 JSON 消息数组，将一次文本答复写到标准输出并退出。模型由程序决定。 |

HTTP 服务必须支持非流式请求。远程地址使用 HTTPS。本机可用回环 HTTP 地址。CLI 不接受批处理或 shell 命令。服务地址、模型、思考强度、语言、操作和画面权限按服务写入本机 `settings.ini`。密钥按服务和地址单独保存，Windows 使用当前账户的 DPAPI，其他平台为明文。要删除密钥，在原地址清空密钥框。请勿分享设置文件。参见[视频第 8 章第 11 讲 · 14:18](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=858s)。

### 21.8.3 操作授权与画面访问

**只读、逐项确认、自动** 三选一。新配置默认逐项确认。自动模式允许当前服务直接执行请求，文件写入等操作未必能撤销。关闭 <span title="允许按需发送视频帧和窗口截图">**Allow video and window images on request**</span> 可禁止请求画面。HTTP 和 Codex 每轮最多 16 张，长边上限 2048 像素，需模型本身支持视觉。Claude Code 和 Harness 只接收文字。<span title="停止">**Stop**</span> 取消待执行操作，已完成的修改请在 <span title="历史">**History**</span> 中撤销。外部 MCP 权限独立设置。参见[视频第 8 章第 12 讲 · 16:15](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=975s)。

发送时会附带当前帧、分析范围、选择和数据修订号等摘要，模型可能进一步读取路径及未保存修改。助手一次请求一个工具，例如 `{"tool":"scene","arguments":{"limit":20}}`。模型需能遵循这种文本格式。每轮最多 64 次请求，单次超时 120 秒，Codex 为 180 秒。单项编辑使用 `"finish":true` 并成功新增历史命令时，可直接显示操作记录。

示例可在副本中试用“删除 15 号蜜蜂在开始帧之前的部分”。起始帧为 866 时，删除范围是第 1–865 帧。切帧不改变显式范围，数据修订号变化时重新核验。画布和跟踪点操作要求帧号吻合。

| 界面控件 | 操作与检查 |
| --- | --- |
| <span title="审阅助手">**Reviewer assistant**</span>、<span title="复用 Codex 服务，空闲 2 分钟后退出">**Reuse Codex server for 2 min after each reply**</span>、<span title="本机 MCP 访问">**Local MCP access**</span> | 助手可短时复用 Codex 进程。单独检查本机接口的读写授权。复用服务不会自动授予修改权限。 |

以下使用模拟连接。查询一段记录和跳到某帧是两个请求。拒绝跳转后帧号应保持不变，批准后再通过时间轴核对。

![Fig 21-1](../figures/Fig_21-1_assistant-permissions.png)\
*Fig 21-1 左侧只读查询第 287～289 帧，画面仍停在原帧。右侧请求跳转，批准前核对操作和目标帧。*

![Fig 21-2](../figures/Fig_21-2_guide-assistant-jump.png)\
*Fig 21-2 批准单次跳转后，助手报告已执行。对照画面中的帧号 287。*

### 21.8.4 会话历史与检索

- **复用 Codex 服务** 默认开启。首次发送才启动 `codex app-server`，通过标准输入输出连接。连续请求只补充新内容。最后一次答复后空闲 120 秒自动关闭，停止、关闭面板、切换服务或项目会结束对应进程。关闭复用后按次使用 `codex exec --ephemeral`。两种方式都独立于已打开的 Codex 桌面窗口。`codex_https_only` 只影响临时请求，保存的线程使用内置 `openai` 提供商。
- <span title="保存当前项目对话">**Save chat for this project**</span> 是按服务记住的选择。打开具备文件路径的项目后，完成一轮才将文字写入系统应用数据目录的 `reviewer-chats`。按项目、服务地址、模型和调用方式隔离，最多保留 200 条显示记录和 11 轮上下文。切换配置前先选好该选项。清空对话可删除当前本地记录，关闭保存不会删除以前保存的记录。
- 同时开启保存和复用时，Codex 也会保存线程，可能包含项目摘要、工具结果和图片。关闭面板或空闲退出后可恢复线程。该记录由 Codex 独立管理，桌面端可能显示 <span title="当前状态">**Current state**</span> 和 JSON 工具请求。要从桌面端直接操作 Reviewer，请使用 16.2 的 MCP 连接。清空 Reviewer 对话不会删除 Codex 记录。
- 其他调用及新建线程默认发送最近 6 轮，每条最多 1,800 字符。启用并配置早期检索时改为最近 3 轮。需要找回更早的内容时，打开 <span title="向量模型">**Embedding model**</span>，设置向量服务地址、模型 ID 和专用密钥，再勾选 <span title="检索早期对话">**Search earlier chat**</span>。支持 OpenAI 兼容、SiliconFlow、Qwen、GLM、Volcengine、MiniMax、Google Gemini、Ollama 原生和 LM Studio。向量模型不负责执行命令。
- 检索默认关闭。超过 3 轮后，从同一项目更早的至多 37 轮提取问题和答复各前 240 字符，连同本次问题前 512 字符发送给向量服务。已计算的向量暂存在内存。余弦相似度至少 0.45 的候选中最多选 2 轮作为参考。不会自动上传整库或画面。切换项目会清除缓存。已有完整线程或检索失败时跳过检索。操作前以实时标注为准。参见[视频第 8 章第 16 讲 · 22:50](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=1370s)。

## 21.9 画面、坐标与数据量

优先用 `scene` 查询当前帧或指定 `track_id`，按 `columns` 读取各行。框坐标以源图像像素表示，顺序为中心 x、中心 y、宽、高，摘要保留两位小数。测量和精确编辑请读 `annotations`。判断遮挡、方向或身份时，配合 `image` 局部画面。PNG 便于看细线和文字，JPEG 可减少照片传输字节。模型消耗还取决于分辨率、细节等级和模型。

默认 `layer="canvas"` 包含叠加标注，`crop=[left,top,width,height]` 使用画布逻辑像素。先裁剪，再按 `max_side` 等比例缩小。返回的 `size` 是图像实际宽高。局部像素 `(u,v)` 对应的逻辑位置为 `(left + u*width/size[0], top + v*height/size[1])`，可传给 `canvas` 的 `space="widget"`。画布缩放、平移、矫正或换帧后须重新取图。

`layer="source"` 读取暂停帧的原始图像，不带标注。裁剪和换算都使用源像素，可直接与 `scene` 对照。没有对应尺寸的解码缓存时，请暂停并重新定位到目标帧。

`canvas` 支持 `hover`、`wheel_up`、`wheel_down`，滚轮配 `modifiers=["ctrl"]` 可缩放。`shortcut` 发送应用内按键，例如 `Escape`、`Return`、`Left`。`control` 的 `reveal` 可切换到所在页，仍需检查 `visible`、`enabled` 和 `verbs`。菜单用 `menu` 和返回的数字索引。表格支持 `select_many`、`set_cell`、`check_cell`。表格视口、时间轴和跟踪模板预览还支持 `pointer`，用 `surface_size` 定位，`value` 内传入 `points`、`button` 等参数。

表格内嵌的下拉框、数值框、复选框和文本框由 `table` 每行的 `editors` 给出。先显示相应页面，按实际列号和可用的 `verbs` 调用 `control`。例如 `verb="cell_control", value=[0,5,"index",1]` 选择第 1 行第 6 列下拉框的第 2 项。按列号回读检查，勿依赖控件出现的顺序。锁定项和密码框不允许修改。

批次表填充和标尺引导菜单弹出后，重新读取 `controls`。在当前菜单上调用 `menu` 并传入列出的索引，或用 `dismiss` 关闭。若上一步返回 `pending`，先查看菜单和状态，避免重复触发。系统文件选择、覆盖确认和授权仍由用户操作。

## 21.10 范围编辑与轨迹操作

`open_file` 可用本机绝对路径打开 `video`、`annotation`、`manual`、`boutlist` 或 `review_queue`。保留应用的确认步骤。`edit_range` 按单个 ID 和闭区间执行 `set_id`、`class`、`delete`、`swap`、`add`、`update_box` 或 `interpolate`。更改 ID 可实现分段或无重叠合并。交换两个 ID 时传入 `new_id`。批量加框需提供 `label` 和 `box`，要求此 ID 在整段均为空。改框只处理已有行，插值只填补有前后锚点且位于选区内的空帧。`tracking` 支持开始手动跟踪、标点、删除、撤销、重做、暂停、完成和取消。

`save_as` 通过正常的另存流程写入现有本地目录中的新 `.sqlite` 文件。它可能切换当前项目的保存目标。仅对工作副本操作，先完成索引、跟踪和预览，检查 `state.saving`、状态栏和实际输出。需要确认时由本机用户处理。

在副本上暂停播放，选择现有轨迹和至少两个有效位置。可在界面先设范围，也可清空显式范围后在 `preview` 中指定 `start` 和 `end`。通过 `trajectory_state` 读取可编辑帧的 `points`、`anchors` 和 `space`。`reference` 为相机补偿参考系，`source` 为源图像。使用当前 `version` 移动锚点或控制柄，可选 `point`、`incoming` 或 `outgoing`。预览支持 `add`、`remove`、`move`、`draw`、`smooth`、`transform`、`redistribute`、`undo` 和 `redo`。异步处理时等 `busy` 变为假。`apply` 提交到工作标注，`discard` 放弃草稿。最后核对工作行并按需保存。

移动单个锚点或控制柄时，`trajectory(kind="move",space="source")` 可直接接收原始像素，程序按该帧相机变换换算。默认 `space="preview"` 沿用预览坐标。提交后重新读取目标帧和相邻帧，撤销后再与修改前的标注比较。

`preview` 会先进入 <span title="编辑">**Edit**</span>。设置变换中心时，先启动预览，再用 `index` 将 `trajectory.tool` 切到 <span title="变换">**Transform**</span>，启用 `trajectory.pick_center`，在暂停帧用 `canvas` 发送一个点。核对坐标后再应用。对有勾选项的菜单，`menu_checked` 列出可用项索引和勾选状态，更改后重新读取菜单。

以下示例只读。打印当前帧的前三个框、轨迹状态和缩略图尺寸，避免输出图像编码。

```python
from scripts.reviewer_mcp import request

scene = request("scene", limit=3)
print(scene["columns"], scene["boxes"])
print(request("trajectory_state", limit=3))
thumb = request("image", format="jpeg", max_side=512)
print(thumb["frame"], thumb["overlay_frame"], thumb["size"])
```

## 21.11 追踪、导入与回放

- 先用 `controls` 确认可见控件名，再用 `control` 操作。`tracking.box_mode` 的索引 0–5 按顺序为固定框、沿用前框、单点、多点、点 + 自动框、沿用点和框。`tracking.point_method` 的索引 0–2 为联合模板、独立模板、模型。用 `tracking.point_set` 打开点集，设置节点。用 `canvas` 在解码后的原图坐标发送 Alt 单击，核对待提交的点，调用 `tracking.finish` 后读取已提交的标注。
- `open_file(kind="import", path=...)` 打开导入窗口。导入 BORIS 前先打开视频并等待索引完成。核对 `pose.boris_observation`，将 `pose.boris_alignment` 设为 0（时间）或 1（帧索引）。点击 `pose.convert` 只载入参考。
- 在事件类型窗口点击 `events.types.match_boris`。用 `events.boris.mode` 选择通配符（0）或正则表达式（1），在 `events.boris.pattern` 填原始行为名的匹配规则。检查所选行，选择 `events.boris.target` 后点击 `events.boris.assign`。核对新增数后点击 `events.boris.apply`，用 `project(section="events")` 核验标注中的事件。
- 合并点事件时，将 `events.boris.tabs` 切到配对点合成段（索引 1）。选择 `events.boris.pair_mode` 和 `events.boris.pair_target`，填写 `events.boris.start_pattern` 和 `events.boris.end_pattern`。在 `events.boris.pair_table` 核对帧范围与跳过项后再应用。
- 拆分状态事件时，将 `events.boris.tabs` 切到段首尾拆成点（索引 2）。设置 `events.boris.split_mode`、`events.boris.split_pattern`、`events.boris.split_start`、`events.boris.split_end`。核对 `events.boris.split_table` 后点击 `events.boris.apply`。
- 用 `python -m app.launch --replay edits.zip --replay-step 1` 检查已导出的修改。要按顺序操作界面，运行 `python docs/tutorials/record.py --steps steps.yaml`，加 `--output demo.mp4` 即可录制。每步等待任务完成。需要保持对话框打开时声明 `wait_for: dialog_open`。失败或超时会停止后续步骤。JSON、YAML 和确认框示例见[教程执行程序](../tutorials/README.md)。

## 21.12 批量操作、任务与核验

**停止任务**　在正在执行任务的窗口按 `Esc`。批量推理按队列的停止逻辑处理。查询任务时，`cancel_requested` 表示已请求停止，请等到任务进入终态再尝试同名输出。主项目常规保存进入写入阶段后应等待事务完成。

**剪辑与索引任务**　通过 Python 或 MCP 调用 `source_edit`。`kind="open"` 打开剪辑窗口，`match` 接收 `target`、`source_frame`、`target_frame` 和 `search_frames`，默认全片。用 `jobs(job_id=…)` 读进度及结果中的 `target_frame`、`offset`。确认首、中、尾后，`align` 需传入目标、偏移和全新 `output` 路径，只写 SQLite。`clip` 用界面当前选区另存视频。`build_indexes(videos=[…])` 在视频旁建索引。需写权限与最新 `revision`。用 `cancel_job` 请求停止，再查终态。参见[视频第 8 章第 09 讲 · 12:21](https://www.youtube.com/watch?v=Zoiki_Tp10c&t=741s)。

外部写入都要带最新 `state.revision`。用 `request("tools")` 查询参数类型。以下示例仅用于临时副本，先确认 ID 和帧存在。每批支持 1–128 个独立的 `edit_range` 操作，按同一初始状态准备并合成一次撤销记录。若同一 ID 的区间重叠（包括交换和更改 ID 目标），请分批执行并重新读取状态。

```python
state = request("state")
result = request("batch", revision=state["revision"], operations=[
    dict(kind="delete", track_id=15, start=1, end=12),
    dict(kind="delete", track_id=16, start=1, end=12),
])
print(result)
```

- 在 `checks` 中核对条数和已有的 `verified`。仅有数量时另查 `annotations`。异步任务结束后再读，超时先查状态，不要重复写入。
- `project(section="event_types")` 返回事件类型。`events` 可用 `add/update/delete`，帧范围含首尾。从 `project(section="events")` 获取从 0 开始的索引。`camera` 可设锚点、移动或删除关键帧（`anchor/move/delete`）。先启用补偿并暂停在目标源帧，`slot` 从 0 开始。

传入可选的 `event_kind`。用 `auto` 按帧范围判断，`interval` 保留单帧段，`point` 只接受起止相同的事件。省略时更新操作保留原有指定。
- `scale` 用 `begin` 创建草稿，`add` 增加标尺，`move/insert/delete` 编辑点，`length` 设置段长（`length_cm`）。`bar`、`point` 从 0 开始，插入和改长度时 `point` 表示线段。位置用源帧像素。用 `undo/redo` 修改草稿，检查 `project(section="scale_draft")` 后 `apply` 或 `cancel`。表头操作用 `control` 的 `header`，传入 `axis`（`horizontal/vertical`）和表头局部像素 `points`，可指定 `double`。
- `save_as` 也接受新 CSV 路径，`registered=True` 导出标定坐标。`export_video` 按当前设置输出新 MP4。目标使用已有本地目录和绝对路径。`inference` 的 `single` 使用当前配置，`pause/stop_single` 控制单项。`queue` 传入 `videos` 路径列表后用 `start/stop` 控制队列。
- `jobs` 列出近期任务及批量队列。用 `jobs(job_id=...)` 查单个任务。`cancel_job` 请求协作取消，需再次查询最终状态。停止对话不会自动撤销已提交操作。内置助手对有任务编号的保存、视频导出和单项推理先在本地查询最多 15 秒。仍在运行时按编号续查。若返回 `not_started`，请检查本机提示和参数。
- 暂停后 `image(frames=[10, 20, 30])` 按所给顺序拼出带帧号的原始画面，每张拼图 1–12 帧，不切换当前帧。精确位置另查 `annotations`。内置助手对未指定上限的部分列表自动续读至约 150 项或 12,000 字符，超过时看 `next_offset`。长结果按 32,000 字符分段，用助手内部的 `page(offset)` 读取后续片段。外部 MCP 直接用各查询的分页参数。保留同一项目最近 40 轮对话供选取上下文。

## 21.13 核验队列的启动参数与 Python 调用

核验列表的操作和状态写回见[第 16 章](16_Boutlist与核验.md)。以下命令中的 `Reviewer` 代表第 1.3.1 节介绍的启动入口。

### 21.13.1 启动参数

```text
Reviewer --review-queue "data/review_examples.csv"
Reviewer --review-queue "data/review_examples.csv" --review-index 1
```

例如，在当前源码项目根目录打开同级 `review_examples` 文件夹中的列表，可直接执行：

```text
python -m app.launch --review-queue "../review_examples/review_examples.csv"
```

也可指定完整路径，例如 `--review-queue "E:\annotation_reviewer_gui\review_examples\review_examples.csv"`。双击条目或使用 <span title="上一项">**Prev**</span>／<span title="下一项">**Next**</span> 打开。

**结合 Boutlist 核验**

```text
Reviewer --review-queue "data/review_queue.csv" --boutlist "data/field_boutlist.csv"
```

Reviewer 将指定的 Boutlist 视为已打开，并按 bout ID 为队列条目定位唯一行。队列可省略 `annotation_file`，直接使用 Boutlist 对应行的标注路径。两张表都填写了路径时，必须指向同一个标注文件。无法匹配或路径冲突的条目会变灰，悬停可查看原因。

显式指定 `--boutlist` 时，<span title="保存">**Save**</span> 会确认标注文件仍对应所选行，然后把修改过的 <span title="捕获帧">**Capture**</span>、<span title="被捕蜜蜂">**Victim**</span>、巢门坐标等 <span title="标记">**Markers**</span> 字段同步到 Boutlist。队列仅提供标注路径时，也可手动 <span title="核验">**Verify**</span> 或在保存前核验；只有配置的 Boutlist 中恰好一行指向当前标注文件，才能写回启用同步的核验字段，否则窗口会说明原因。正常、已修正、待处理等条目状态保存在队列 CSV，核验答案保存在 Boutlist。

把 `review_queue.csv` 放在源码根目录或可执行文件旁，也会在启动时自动启用。显式参数优先；没有文件和参数时不显示此窗口。索引从 0 开始。macOS 的默认列表位置是应用可写数据目录。

核验跳转**不要求 Boutlist**。不准备队列 CSV 时，可直接指定标注、视频和核验目标：

```text
Reviewer "data/annotations.sqlite" "data/video.mp4" --review --start 100 --end 150 --ids "4,5"
Reviewer --annotation "data/annotations.sqlite" --video "data/video.mp4" --trk "data/manual.trk" --review --start-frame 100 --end-frame 150 --ids "4,5"
```

`--start`／`--start-frame`、`--end`／`--end-frame` 和 `--ids` 也会启用核验模式；起止帧从 1 开始，ID 可用逗号、分号或空格分隔。该模式打开只有一个目标的核验面板，将公共 <span title="范围">**Range**</span> 与 ID 设为指定值；没有队列 CSV，因此 <span title="正常">**Normal**</span>／<span title="固定">**Fixed**</span>／<span title="待核验">**Pending**</span> 状态只保留在本次会话，不自动生成文件。需要保存这些状态时使用 `--review-queue`。队列模式与直接目标参数分开使用，避免两套输入冲突。

| 参数 | 作用 |
| --- | --- |
| `--annotation PATH` | 打开标注 SQLite／CSV |
| `--video PATH` | <span title="打开视频">**Open Video**</span> |
| `--manual-track PATH` / `--trk PATH` | 打开手工轨迹 |
| `--raw-cache PATH` | 挂载原始推理缓存 |
| `--review-queue PATH` | 打开完整核验列表，不能与直接文件参数混用 |
| `--boutlist PATH` | 为列表核验或直接目标核验打开并绑定指定的 Boutlist |
| `--review-index N` | 列表初始条目，索引从 0 开始 |
| `--review` | 为直接指定的标注建立单目标核验面板 |
| `--start N` / `--start-frame N` | 起始帧，默认 1 |
| `--end N` / `--end-frame N` | 结束帧，默认等于起始帧 |
| `--ids TEXT` | 选中目标 ID，多个 ID 放在同一组引号内 |

### 21.13.2 CSV 字段与程序调用

独立核验列表需提供 `annotation_file`。已有队列也可继续使用旧列名 `detection_file` 或 `detection_csv`。结合 Boutlist 时，可由条目的 bout ID 匹配对应行并取得标注路径。

| 字段 | 内容 |
|---|---|
| `trial_id` 或 `bout_id` | 实验片段编号 |
| `start_frame`, `end_frame` | 从 1 开始的目标帧范围 |
| `kind`, `reason` | 中文类型和具体核验原因 |
| `phase`, `status` | 阶段与核验状态 |
| `track_id`, `other_track_id`, `target_ids` | 要选中的 ID；`target_ids` 可用逗号、分号或空格分隔 |
| `annotation_file`, `origin_video_file` | 标注文件与视频路径，支持绝对路径或相对于 CSV 的路径 |
| `manual_track_file`（或 `trk_file`）, `raw_cache` | 可选的手工轨迹和 raw 缓存路径，也相对于 CSV 解析 |

CSV 使用 UTF-8，支持 BOM。读取和写回会保留额外列。程序不会自动翻译任意旧列表中的英文原因；新列表应直接写中文 `kind` 和 `reason`。

在已运行的 Reviewer 主窗口中调用（须在 GUI 线程）：

```python
from app.review_launch import open_review_queue
dock = open_review_queue(window, queue_path, index=0, boutlist=boutlist_path)
```

此接口会替换已有核验窗口，保留正常的标注加载、保存和撤销功能。外部分析程序可使用启动参数调用，无需把实验分析代码复制进 Reviewer。源码入口、自动发现列表和编译入口共用同一模块。

不需要队列面板，只想从当前程序直接跳转到一个目标时，可调用：

```python
from app.review_launch import open_review_target
opened = open_review_target(window, {
    "annotation_file": "data/annotations.sqlite",
    "origin_video_file": "data/video.mp4",
    "start_frame": 100,
    "end_frame": 150,
    "target_ids": "4, 5",
})
```

`opened` 为 False 表示取消了正常的保存／追踪结束提示；文件或参数无效时此 Python 接口抛出异常。ID 不在该标注中时不选入，条目详情显示实际选择的 ID。建议列表显式提供 `origin_video_file`，否则沿用 Reviewer 的自动对应视频设置与查找流程。

普通打开的 Python API 为 `open_documents(window, annotation=annotation_path, video=video_path, manual_track=manual_path, raw_cache=cache_path)`，同样从 `app.review_launch` 导入，不启用核验模式；只传需要打开的来源参数即可。

源码位置：`app/review_launch.py` 负责启动参数和公开 Python API；`core/review_queue.py` 负责 CSV 与目标校验；`ui/review_queue.py` 负责面板与跳转。面板默认宽度只在后者的 `DEFAULT_QUEUE_WIDTH` 设置；它与 <span title="显示设置">**Display**</span> 中参数面板的 <span title="右侧面板宽">**Right panel W**</span> 独立。修改源码默认值后需要重新编译，运行时也可直接拖动面板边界调整。
