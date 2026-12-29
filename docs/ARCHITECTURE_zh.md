# Annotation Reviewer：开发与修改导航

## 1. 阅读入口与项目边界

本文面向维护者和 AI Agent，描述代码职责、数据契约、修改入口与验证方法。用户操作规程从 [操作手册](zh/00_操作手册.md) 阅读。

本项目是 Python/PySide6 桌面程序。界面支持英文和简体中文，用户手册分别位于 `docs/zh/` 与 `docs/en/`。下文源码路径均相对于项目根目录。源码通过包导入组织，不保留根目录旧模块转发文件。修改导入位置时，应同步内部调用、进程入口、测试和打包资源；不得把 Python 导入路径替换规则应用到 CSV 字段或 settings.ini 键名。

## 2. 启动、进程与发布目录

### 2.1 实际入口

| 入口 | 职责 |
| --- | --- |
| `python -m app.launch` | 调用 `main()`，创建 QApplication、MainWindow，进入 Qt 事件循环 |
| `start_annotation_reviewer.bat` | 切换到项目根目录并启动上述模块；优先 PATH 中的 pythonw |
| `ui/window.py::MainWindow` | 持有窗口状态，装配页面和控制器，管理生命周期 |
| `inference/inference_worker.py` | 独立推理进程，包含设备探测、缓存/重放和 ROI 服务入口 |
| `packaging/build_release.py` | 从真实入口构建 GUI 与 InferenceWorker，组装媒体资源和配置 |

`app/constants.py::application_title()` 统一窗口基本标题。源码实例用 `os.getpid()` 标识；载入文件和 dirty 状态由 `ui/operations/file.py::update_window_title()` 追加。窗口标题不可用来决定数据身份或业务模式。

`__init__.py` 声明普通 Python 包，可以只有包说明。不要将其误判为旧入口残留。跨进程任务入口必须能由稳定的包路径导入，不能依赖主窗口实例或动态执行源代码。

### 2.2 路径与共享资源

- 源码设置根由 `app/config.py` 的应用目录解析确定，`settings.ini` 为现行设置文件。
- 源码预设在根目录 `presets_inference/`。算法默认值与类型 schema 位于 `presets_inference/postprocess_schema.json`，GUI 与 Worker 共用外置文件，不列入预设菜单。
- 发布套件只有一份根目录 `presets_inference/`。`inference_config.presets_directory()` 从 GUI、InferenceWorker 或 macOS 应用路径解析到同一套件根。
- schema 与用户可调整预设均为套件根 `presets_inference/` 资源。不要重新把 GUI 与 Worker 的预设各复制一份到其 `_internal`。
- Windows/Linux 的 Worker 位于套件 `InferenceWorker/`；macOS GUI 可位于 `.app/Contents/MacOS`。路径修改必须测试这些结构。
- 模型、媒体工具、输出和缓存路径通过现有配置解析；不能随某个模块移动而改用该模块目录作为全局根。

## 3. 修改入口索引

| 修改目标 | 首先阅读 | 关联代码 |
| --- | --- | --- |
| 窗口装配/共享状态 | `ui/window.py` | `app/launch.py`, `ui/widgets.py` |
| 核验队列/外部跳转 | `app/review_launch.py` | `core/review_queue.py`, `ui/review_queue.py`；源码与打包版共用启动参数、数据校验和正常加载流程 |
| 播放区域/手势 | `ui/video_area.py`, `ui/video_canvas.py` | `ui/input.py`, `ui/selection.py` |
| 底部播放控制 | `ui/transport.py` | `ui/playback.py` |
| 帧号、seek、进度条与条带 | `ui/timeline.py`, `ui/timeline_widgets.py` | `media/video_timeline.py`, `media/video_pts_index.py` |
| 进度条视频缩略图 | `ui/seek_thumbnail.py` | `workers/seek_thumbnail.py`；单个最新请求、64 MiB/512 张缩略图缓存，近似低清解码及相邻预取，复用主解码帧，不驱动主播放状态 |
| 可取消文件加载 | `ui/operations/file.py::wait_document_load` | `workers/document_load.py`；后台独立会话、取消标志及加载代次，不允许把过期结果写回当前会话 |
| 右上信息栏 | `ui/info.py` | `ui/operations/metadata.py` |
| Current frame/IDs/Selected ID | `ui/data/current_frame.py`, `ids.py`, `selected_id.py` | `ui/tables.py`, `ui/selection.py` |
| Manual traj/Binding 表 | `ui/data/manual.py`, `binding.py` | `ui/operations/binding.py`, `binding_actions.py` |
| Box/ID/Swap/Interpolate | `ui/operations/edit.py`, `interpolate.py` | `core/reviewer_core.py` |
| Filter/运动派生指标 | `ui/operations/filter.py`, `ui/filter_controller.py` | `core/annotation_filter.py`, `workers/filter_query.py` |
| 操作暂存 | `ui/operations/stash.py` | `core/operation_stash.py`, `ui/timeline.py` |
| Tracking 页面与控制 | `ui/operations/tracking.py`, `ui/tracking_controller.py` | `tracking/` |
| Trajectory 页面 | `ui/operations/trajectory.py` | `tracking/trajectory_edit.py`, `trajectory_worker.py` |
| Inference 页面/参数窗口 | `ui/operations/inference.py`, `ui/inference_controller.py`, `ui/inference_dialogs.py` | `inference/inference_config.py` |
| 后处理试验 | `ui/postprocess_lab.py` | `inference/postprocess_lab.py` 及服务/评估模块 |
| Match 对齐与审阅 | `ui/operations/match.py`, `binding_actions.py` | `matching/manual_track_matching.py`, `manual_binding_model.py` |
| Camera | `ui/operations/camera.py` | `tracking/camera_tracking.py`, `ui/tracking_controller.py` |
| Scale | `ui/operations/scale.py` | `core/scale_calibration.py` |
| 标记与坐标引用 | `ui/operations/markers.py`, `ui/marker_types.py` | `core/markers.py`, `rendering/marker_symbols.py` |
| Markers/Events/Boutlist 同步 | `ui/operations/metadata.py` | `app/config.py`, `core/boutlist_fields.py` |
| Boutlist 列名设置 | `ui/data/boutlist_fields.py` | `core/reviewer_core.py::read_boutlist` |
| Display/Profiler | `ui/data/display.py`, `ui/operations/profiler.py` | `rendering/`, `app/settings.py` |
| History/恢复 | `ui/data/history.py`, `ui/recovery.py` | `core/session_recovery.py` |
| 保存/导出 | `ui/operations/file.py`, `ui/file_dialogs.py`, `ui/export_window.py` | `workers/annotation_save.py`, `core/annotation_store.py`, `workers/video_export.py` |
| 英文悬停文案 | `ui/help_text.py` | `ui/widgets.py`, `ui/inference_controller.py` 的内容提示 |

UI 页面通过普通 mixin 方法使用同一个 MainWindow 状态，不是彼此独立的窗口。移动方法前检查其 `self.*` 依赖和信号连接；不要为了拆分复制一套 Session、选择集合或撤销栈。

主操作区在 `ui/window.py::_build_command_panel` 使用原生 `QTabWidget` 和 `setFixedHeight`。高度唯一读取 `ui/command_panel_height`；默认值集中在 `app/config.py::DEFAULT_COMMAND_PANEL_HEIGHT`。不要恢复按页面 sizeHint 推算主操作区高度或另加 maximum-height 配置。

类别目录由 core/class_catalog.py 读取 INI 的 classes（模型编号到类别名）与 id_groups（按数字排序的类别组合）。具体类别仅在平台配置模板中定义；UI 动态建立 ID 分表及类别选项，未知/跨组身份进入 Other。Inference 和 ROI Worker 对 Detect 使用 INI 映射，对 Pose 使用权重中的类别名。raw 重放使用来源记录的类别与物种角色。物种专用后处理的适用范围仍由预设决定。

ID 表 Ctrl+A 只作用于当前分表。超过 512 行的选择由 GUI 定时器分批收集，完成前不提交选择状态；Esc 恢复原选择，不取消 Tracking 或编辑。数据、筛选、排序、表格内容改变时废弃过期任务。ID 成员检查须一次取得已知 ID 集合，不得在每个 ID 的循环中复制全部集合。类别显示按数据修订缓存每个 ID 的单一/混合状态，展开列表只显示配置项，multiple 仅作本体提示。多来源 set_id 使用 track_ids 并在完整回放与增量索引中保持同一范围，避免为每个来源反复重建索引。

Display 的 review/verify_before_save 总开关与 verify_types/<字段名>/enabled 属于 Boutlist fields 的 INI 偏好，不使用逐项 Ask。Enabled 定义进入 Verify，不能修改项目 info_points 或进入 History。每次保存执行一次核验；关闭时如需保存，复用同一保存流程。Verify 窗口只提交启用项目的实际 bout 状态，禁用项目保留原值；全部禁用时仅保留 Confirm/Back。保存模式和范围位于 Display → Others，分别由 display/compact_save 与 display/save_target_only 记录。Verify review status 窗口的 Confirm 按钮保持默认焦点，Tracking 空格过滤不得消费独立对话框按键。

Tracking 的四个子页为 Track Motion、Templates、Weights、Advanced。空间不够时使用可滚动区域而不扩大主操作区。`tracking/tracking_candidates.py` 为普通及姿态模板共用候选生成和颜色描述，`tracking_engine.py` 区分位置接受与可选的模板更新门槛。候选／颜色设置改变后需使旧请求与权重标定证据失效，不能继续使用旧特征下的标定结果。

Inference 的 Monitor 入口在 Control／Model 标签栏右侧。`ui/performance_monitor.py` 只负责非激活窗口与显示，`workers/performance_monitor.py` 在独立 QThread 采样 psutil、Windows GetPerformanceInfo 和有超时限制的 nvidia-smi；workers/windows_telemetry.py 用 DXGI 标识适配器，并经 PDH/WDDM 提供 GPU 分配与所属进程指标。硬件名称和数量运行时枚举；同型号多卡不能靠名称猜测映射。System/Reviewer 两列分开，Reviewer 只统计主进程与当前子进程；CPU 选择按系统拓扑和进程亲和性，GPU 支持全体、单卡和实际使用设备。关闭窗口暂停采样，Controller.close 终止线程；不得在 GUI 定时器内同步查询 GPU，不可把不支持的指标显示为零。模型元数据 QProcess 与正式推理分开，按归一化 Path 校验选择、限制读取时长，且仅元数据进程禁用 CUDA。

## 4. 依赖与线程边界

### 4.1 依赖方向

Tracking 新会话由 OperationsTrackingMixin.prompt_tracking_setup 先确认身份、类别与初始框参数，Cancel 必须在暂停播放、提交 Continuous、创建 buffer 之前返回。同会话接管/恢复不重复提示；Curve/Camera 保持独立流程。TrackingController 的 template_bank 仅保留当前 Session/视频中的各目标模板，不持久化；Finish/Cancel 不清除模板，显式移除全部模板须同步删除缓存，换视频/Session 清空。时间轴协调须原子映射活动 engine 和缓存 engine，避免切回目标后出现旧帧号。

Tracking 的删除范围窗口仅在实际应用删除时创建 Delete buffer，已有 buffer 删除时保持原 mode。Auto 的人工接管尺寸与光标预览共用 manual_box_size，优先当前模板尺寸。失败恢复使用点击前的引擎快照匹配，两次沿追踪方向相邻、可靠且接近人工点的确认才恢复；Alt 接管等待松键，人工位置不被候选覆盖。Template/Search 按钮运行时可点，进入区域编辑先暂停并结束人工点选。Space 按自动追踪运行/暂停或手动标记状态分派为追踪/播放，Tracking 页 Enter 操作 Start/Pause/Resume；ui/input.py 的 PlaybackFocusFilter 统一处理主窗口按键与空白区焦点，不能由该页按钮、复选框或下拉框抢占，也不能影响独立对话框。

Tracking ID 可空白，refresh_choices 不预分配；启动对话框接受空白，在确认 Start 后分配未用 ID，Cancel 不修改面板身份。search_offset 表示最新模板取样时 Search 中心减 Template 中心的原图像素偏移，人工修正和恢复不得清零。template_area_box 用于联动参考框的绘制与命中，不替代真实匹配框；Search 拖动复制引擎的可变位置/权重状态，避免修改在途请求，取消恢复原状态，且不生成标注。低分暂停时普通左键可人工指定；引导恢复须保留已切到但未标记的当前帧。

Selected ID 连续段缓存以 Session、navigation_revision、活动 ID、帧界限为键，跳转按钮复用段范围，不得每次重建全部帧集合。逐行 Video/video_path/video_name 不属于标注契约；载入、表格投影及输出均排除，项目级视频关联 metadata 保留。旧 SQLite 工作表的重复列在保存事务内移除并重建行摘要，不能把结构整理记录为逐行人工修改。

UI 调用 core、matching、tracking、media、rendering 和 workers。后台算法不能导入 MainWindow、页面类或 QWidget。后台任务使用 QtCore 信号并不意味着它属于 UI。

`workers/` 包含 SQLite 保存、视频导出、匹配和解码任务。输入应为快照或任务数据，输出通过已有信号/队列发布；不能从工作线程读取正在变化的控件值。

模型推理由独立 InferenceWorker 承载。GUI 不为读取模型信息或预览配置直接导入 torch/ultralytics。ROI Assist 与全视频推理需要遵循现有互斥/排队规则，避免无意中在同一设备加载多份模型。

### 4.2 Inference 后处理模块

`inference/inference_engine.py` 保留模型推理、解码、视频生命周期与结果输出；`inference/postprocess/` 按职责提供 appearance、filtering、confidence、motion、identity、relink、occlusion、interpolation、cleanup 算法 mixin。它们共享一个 BeeBehaviorAnalyzer 的轨迹状态，不建立独立状态副本，也不反向导入引擎。geometry 提供无状态框几何计算。

pipeline.py 使用单帧 FrameContext 调度各阶段，阶段输出供后续阶段使用。`presets_inference/*.json` 的 pipeline.frame/relink/finalize 保存顺序，并写入有效配置快照。frame/finalize 的依赖顺序必须保持；relink 可排列恢复策略优先级。新增阶段须同步注册、依赖校验、预设与测试。参数及功能开关仍由配置控制。

调整算法后运行生命周期、双置信度、raw cache replay、后处理试验、历史输出对照测试。Worker 来源哈希包含 postprocess 下的源码。GUI 只导入轻量 pipeline 配置校验，不因参数窗口加载模型。

### 4.3 异步结果的有效性

Tracking、精确 seek、后处理试验等任务带有世代、帧或会话身份。用户切帧、手动修正、换视频、改变模板/参数后，旧结果必须被拒绝，不得覆盖新状态。

取消通常是请求取消及忽略迟到结果；不能假设按钮返回时底层工作已立即停止。关闭窗口应保留原有清理顺序和进程退出处理。

### 4.4 统一操作与本机访问

Codex 的 `AR_REVIEWER_DISCOVERY` 按设置路径区分，连接文件由 `QLockFile` 协调并原子替换。适配器缓存工具定义，每次请求重新读取本次会话，修订号附加会话标识以防跨重启误写。测试须隔离连接文件。启动时显式指定 `offscreen` 或 `minimal` 会绕过桌面 OpenGL 探测。验证 GPU 时使用原生平台。

`ui/reviewer_bridge.py` 提供当前用户的本机套接字，`scripts/reviewer_mcp.py` 负责标准输入输出适配。`ui/reviewer_ai.py` 通过 Qt 网络请求或子进程主动询问模型，直接复用工具登记表。每个服务分别保存只读、逐项确认或始终允许，以及画面权限。项目改变后停止旧请求，修订号改变后重新核验，显式范围操作不依赖播放帧。对仅追加新行的加框和插值，撤销时校验尾部 UID，再恢复原索引和列类型。`reviewerLocalOnly` 允许界面入镜，但禁止通过通用控件接口读取和操作。`reviewerPrivate` 还会遮挡截图或禁止截取整个窗口。教程和 MCP 截图共用 `check_surface`，有内容的密码框始终遮挡。新增能力时，优先复用 `control` 的可见控件和 `canvas` 的原生事件处理。需要结构化参数、校验或中间预览时，在 `ReviewerAPI` 登记有类型注解的操作并测试读取、应用及撤销。

`ui/reviewer_providers.py` 负责 HTTP 端点、消息、模型目录和向量格式，`ui/reviewer_codex.py` 管理本窗口的 stdio 进程。Codex 的模型目录通过 `model/list` 读取，强度随 `turn/start` 发送。持久线程使用内置提供商，避免桌面端无法识别临时配置。关闭、换项目、取消和空闲退出只清理当前窗口创建的进程。内置线程禁用外部 MCP 工具。外部桥每次请求都检查会话令牌和权限，写入时检查修订号。禁用后旧配置失效。运行 `tests/test_reviewer_api.py` 和 `tests/test_reviewer_automation.py`，使用本机模拟服务和独立项目。

`settings.ini` 的 `[ai]` 由 `app/settings.py` 的 `_ai_key_order` 按 `PROVIDERS` 和 `EMBEDDINGS` 的界面顺序排列。新增字段时同步更新组内顺序。各端点的密钥和模型列表保留完整键名。三个平台模板不写入个人配置。

在隔离配置和离屏平台上测试 `AssistantDock`。核对 **AI** 位于 **Open Boutlist** 左侧，验证浮动、停靠及收起设置。浮动时 `discover` 也应排除助手和凭证。测试有条件控件时先准备项目、草稿、工作进程或预览状态。不可用的控件应测试操作被拒绝。阻断信号的派发只验证调用路径，另在副本上执行真实修改、撤销并比对。导出后端跟随预览，Auto 和 OpenGL 可调批量和队列。

`ReviewerAPI.tools` 从同一注册表生成 MCP 参数。测试按名称核对读写工具，进程内 `snapshot` 不跨进程。新增对话框仅对已核实用途的按钮组设置 `reviewerChoices`。仅对经过审查的业务确认框设置 `reviewerPrompt`，通过 `window_info` 读取提示并用 `dialog_choice` 核对令牌和选项。授权、密码、原生文件对话框及通用确认保持隔离。窗口截图要遮盖 `reviewerPrivate` 区域。检查 `image(layer="source")` 时先核对解码帧，移动锚点时明确坐标系。无头测试用临时配置，等待保存线程和延迟通知处理完成后再关闭窗口，最后删除临时文件。运行完整测试时用 `python -B -m pytest tests` 兼顾函数式用例，保留 Git 历史及 `docs/build` 脚本。

**新增功能的复用规则**

1. 把行为写在现有业务层。GUI、Python、MCP 和内置助手都调用同一条校验和提交路径。标注编辑使用已有命令和撤销记录。先确认数据修订号，再检查操作实际依赖的帧或选择。切帧后仍可执行目标明确的区间操作。
2. 用户需要读写的新状态应在 `ReviewerAPI` 中有入口。优先扩展现有命令，只为独立操作增加 `_read` 或 `_actions` 注册项。用参数注解、明确的嵌套结构及文档字符串生成工具说明，更新 `_schema` 和运行时校验。外部写入需读写权限和修订号。进程内对象、密钥和授权对话框不跨接口。
3. 给新控件稳定的属性名和对话框作用域。通用点击、选项和表格操作复用 `reviewer_controls`。复杂编辑应支持直接传入业务参数，不能依赖屏幕位置、焦点或本地化文本。图像坐标注明参考系。
4. 长任务先在 GUI 线程冻结参数，再交给工作线程。注册 `job_start`，在成功、失败和取消路径上调用 `job_end`。单独核对输出，不能把任务已启动当作已完成。
5. 新增影响分析的输入要随快照导出，明确时间依据、坐标系和缺失值语义。复用后端和有版本的变化记录（当前框增量为 `annotation-box-delta/1`）。新增重放类型须验证起始状态、历史覆盖、最终一致性及数据有效性。导入只解析数据，禁止执行包内脚本。
6. 合入前用临时副本测试正常路径、错误参数无副作用、只读拒写、撤销、结果回读和适用的重放或异步流程。设置 `QT_QPA_PLATFORM=offscreen`，运行 `python -B -m pytest tests/test_reviewer_api.py tests/test_reviewer_automation.py tests/test_reviewer_workflows.py tests/test_script_export.py`。同步中英文第 16、17 章相关段落、界面翻译和校验值。说明性文档不写易过期的当前开发版本号。

用 `window.reviewer_api.capabilities()` 列出进程内操作。Qt 主线程直接用 `api.call`。其他线程用 `api.submit`，在主线程以外等待返回的 Future。Python 和 MCP 共用 `ui/reviewer_api.py` 中的操作登记表。方法签名决定工具参数说明。内存快照 `snapshot` 仅供进程内 Python 和 Script 使用。

```python
api = window.reviewer_api
state = api.call("state")
page = api.call("annotations", start=10, end=20, limit=500, offset=0)
view = api.call("image")  # PNG 字节、请求帧号和叠加层帧号
project = api.call("project")
snapshot = api.call("snapshot", history=True)
api.call("seek", frame=15, allow_actions=True)
```

异步跳帧期间画布可能仍显示上一帧，测量以标注行为准。快照包含已应用但未保存的修改。在工作线程执行 `snapshot.export(new_folder, mode="history")`，无需访问 Qt 控件。外部调用、控件动作和修订号要求见[第 21 章](zh/21_Python接口与MCP.md)。

`scripts/reviewer_mcp.py` 通过标准输入输出与客户端通信，通过单次会话专用的本机套接字与 GUI 通信。GUI 负责权限检查并在主线程执行。接口不开启 TCP 端口，也不解释任意 Python 代码。新增通用控件类型时更新 `ui/reviewer_controls.py`，新增业务操作时在 `ReviewerAPI` 登记。导出脚本保持独立于 Qt。

对已保存的项目，在源码根目录的开发环境中运行

```python
from core.script_bundle import export_sqlite
export_sqlite("reviewed.sqlite", "new_folder", mode="history",
              ranges=[(10, 50)], track_ids=[1, 2],
              outputs=["trajectories", "paths", "summary", "distances"])
```

`core/script_bundle.py` 写出独立快照。在 `mode="history"` 下，`core/script_history.py` 按轨迹分组，保留行序及插值邻点，在受影响的轨迹上调用编辑引擎。涉及全局的命令仍使用整表。为兼容既有读取器，撤销存档将规则标记放在命令构造参数之外。导出时可设 `interpolation="auto"`、`"legacy"` 或 `"current"`。

在 `mode="saves"` 下，`core/script_journal.py` 在只读事务中核对快照版本，逆向读取逐行变化，恢复能连续核对的最早保存状态。导出时分别按修改前后的值筛选，写入正向变化。重放无需数据库路径、原始撤销对象或行 UID。`examples/analysis_example/reproduce.py` 同时用于导出时计算和收件人独立运行。桌面端打包时需包含配套的 utils 文件和许可文本。沿用已有几何约定，不重复补偿相机运动或应用标尺。修改后运行 `python -m unittest discover -s tests -p test_script_export.py -v`。

## 5. 数据状态与事务

### 5.1 会话数据

`core/reviewer_core.py` 管理源标注、工作数据与 EditCommand。源行、人工输入、匹配候选、绑定最终行、待提交 Tracking buffer 是不同层。刷新显示不能隐式把预览写入正式工作表。

ID 与来源 UID 有不同作用：ID 是对象身份，来源 UID 用来追踪具体源行的消费/恢复。Match 解绑、重绑定与冲突判断不能仅依赖数值 ID。

### 5.2 浏览记录

`ui/browse_history.py` 维护当前视频的帧位置和对象选择两套瞬时记录。人工导航入口用 `browse_navigation`，对象选择入口用 `browse_selection`；播放显示不入栈，内部撤销定位用 `browse=False`。恢复期间使用抑制守卫，避免重复入栈。进度条按一次拖动记账，连续步进按 500 ms 合并。索引完成时协调图片引用，具体人工点保留对应图片身份；整条手工轨迹仅存轨迹名。不能把浏览操作加入 Session.commands。

### 5.3 三层撤销

1. TrackingBuffer、Trajectory 和 Continuous 在提交前使用轻量局部历史。
2. Finish/Apply 将一组修改提交为相应 EditCommand/History 事务。
3. 磁盘 SQLite/恢复快照由独立保存任务写入。

逐帧追踪不能每次深拷贝整个 Session 或写完整 History 快照。修改回放/撤销时同时测试新建、覆盖、单点删除、范围删除、Redo 和取消。

Filter 先按单条记录执行 Rows 条件，再按命中行汇总 IDs 条件。规则只允许受控运算符与 All/Any 组，不执行用户表达式。后台处理数据快照；查询结果由数据/查询世代校验，测量缓存不随播放帧变化。Continuous 暂存修改和局部撤销同样须失效查询快照，不能只依赖用于身份/帧索引的 navigation_revision 判断坐标是否变化。

Use matched rows 冻结稳定行 UID 与人工点三元身份；普通 ID/Range 不能扩大精确作用域。当前支持 Delete/Class，其他工具要求释放作用域。自动修改使用一个带 target_uids 的增量命令，核心 affected_index 直接查询 UID 索引，再与帧/可选身份限制取交集，完整回放 mask 使用同一交集。混合人工来源时，既有 manual_state_snapshot 连同 Session replay 状态形成一次撤销；_manual_history_owner 防止在 History 中重复显示内部命令，命令仍被归档。不得将筛选结果转换成 ID×Range 笛卡尔积。

Operation Stash 按视频保存自动操作输入记录和手工草稿，持久化到 recovery 目录的 `operation_stash/` 子目录，可跨启动查阅，不入标注编辑 History。暂存仅保存输入，不替代标注 Recovery 或正式结果。端点记录 PictureRef，在索引完成时原子协调；Use/Send 只恢复输入。QDialog 不可使用 window 作为实例属性遮蔽 QWidget.window()，全局输入过滤器依赖此方法。

暂存表以稳定草稿 key 定位，排序后的显示行号不能直接索引后端条目。New 建立当前帧草稿，Connect／Add point 修改选中草稿，并维护 last_frame 及相应画面引用。列宽使用 tables/operation_stash/column_widths，在隐藏窗口时保存。Filter 忽略完全空白的条件及空分组；未取得有效查询结果时显示原表，并禁用精确筛选编辑入口，不能把这些行当作有效命中集合。

### 5.4 元数据契约

当前标注文件路径来自打开的文件或保存目标。保存时清理库内指向自身的标注路径元数据及其旧字段，各行的 source_annotation_path 继续记录导入来源。Boutlist 的对应列通过字段映射设置。

`info_points`、`info_events`、`scale_calibration`、Camera 数据、手工绑定数据和位置来源是文件契约，不是 Python 模块名称。事件使用统一起止帧结构；点事件 start=end。

`set_window` 允许只提供 start_frame 或 end_frame；缺失表示保留原值，显式 None 表示清空。增量执行、完整回放、确认预览和 Boutlist 字段映射必须保持同一含义。点字段清空时，Boutlist 同步必须包含空值，不能因过滤 None 而跳过用户明确的清空。

完整 Scale JSON 写入结果数据库 metadata；Boutlist 可按映射保存简短尺度摘要和完整 JSON，两者独立启用，只更新用户确认的当前行。`core/boutlist_fields.py` 负责规范字段到实际列名的映射；读取和写入必须使用同一映射，空映射停用，重复目标列拒绝。

### 5.5 Boutlist 编辑

`ui/boutlist_dialog.py` 提供非模态 Select bout，`core/boutlist_edit.py` 提供原始文本单元格事务和每文件的独立 Undo/Redo。主窗口持有编辑器，关闭对话框或切换 Bout 不销毁撤销记录；退出程序不持久化。直接单元格编辑不走规范字段映射或标注 History。成功的程序内元数据回写须通知编辑器刷新；其他外部变更通过内容版本检查拒绝覆盖，显式刷新后清除过期记录。调整快捷键时同时检查主窗口、独立对话框和单元格编辑器的焦点优先级。

### 5.6 Display 设置事务

`display_settings_values()` 收集界面草稿，`display_settings_group()` 定义持久化键所属分组。启动时保存有效值快照；恢复相同值后不再标记未保存。Save settings 只写选中范围，成功后更新该范围快照。Boutlist 列名只在写入成功后替换 `_boutlist_field_mapping`；数据读写不可直接读取列名输入框。

BoutSelect 显示 `BoutlistEditor` 读取的原始列名、顺序和单元格文本；打开 Bout 与元数据同步另经 `read_boutlist()` 和 `canonical_columns()` 生成内部视图，消费映射列而不保留重复别名。显示不能直接使用内部视图。Boutlist 读入冲突及双向同步统一使用 `boutlist_values_equal()`；整数身份/帧号精确比较，浮点允许序列化误差，JSON 递归比较。文件自身的 `annotation_metadata` 与推断 Boutlist 元数据分开，空 SQLite 也须保留文件元数据参与比较。简单比例不得取代结构化标定；有效完整标定可整体选择，比例与标定同步为一组。

### 5.7 关联文件打开

标注→视频自动关联由 `core/annotation_links.py` 解析容器无关的来源字典，`ui/operations/file.py::auto_open_annotation_video` 负责读取当前标注/Boutlist 来源和候选选择。新存储格式应提供来源字典并复用该入口，不能在解析器里假定所有 SQLite 都是审阅标注。现有 SQLite raw cache 继续使用专用预览入口。

### 5.8 数据结果保存

`annotation_writer()` 直接写入目标数据库。新文件以排他方式创建；已有库的更新或确认覆盖使用 SQLite 事务。保存线程从首次写入目标数据库起不再接受 Esc。`resolve_raw_source()` 优先使用项目内嵌 raw，再按记录路径及源标注同目录的同名文件查找，并核验来源身份。`OperationsFileMixin.prepare_save_raw_source()` 在 GUI 线程提供指定来源／不带 raw 保存／取消，决定只进入冻结快照，成功后再更新当前会话；Worker 不弹窗。没有 raw 的标注工程合法，明确舍弃状态使用 metadata.raw_storage=omitted，raw 表与引用清理属于同一保存事务，不能在 GUI 预检查时直接删库内数据。缺少列元数据的未提交空库应明确报错，不能生成空 SELECT 或当作有效空标注载入。

新文件在提交前保存失败时，只清理本次操作排他创建的文件。保存时不会删除已有的目标数据库。正常关闭由 `finalize_result()` 尝试 checkpoint/DELETE 日志模式，忙或不可写时跳过；绝不手工 unlink 结果或活跃 WAL/SHM。关闭窗口前若已保存项目缺失，须保留内存数据并进入保存确认，不能因为 dirty 原先为 false 而直接退出。SessionRecoveryStore 删除入口只接受快照文件；目录清理仅限 sessions 的直接会话子目录，且遇到 SQLite 等非恢复文件必须保留，不得递归删除外部手动快照的父目录。

`core/annotation_store.py` 定义带 application_id 与 schema version 的结果库；不要仅凭 `.sqlite` 后缀把结果库当作 raw 缓存。`AnnotationSession.load_annotation()` 保留内部入口名称，按格式读取旧 CSV 或 reviewed_detections 到同一 DataFrame。该名称及 session.csv_path 不作为磁盘格式判断依据；恢复 pickle 和编辑算法沿用原契约。

每视频一个结果库，内含 frames/raw_detections、raw_metadata、reviewed_detections、raw_sources、metadata、events、history、history_commands、manual_edits 和 save_transactions。raw_sources 只记录来源，不承担外部依赖。metadata 的 raw_storage=embedded 时，载入器将 raw_cache 解析为当前库路径，不能持久化对自身文件名的依赖。稳定 `_review_uid` 必须持久化，不能在每次载入时重建。首行 compact JSON 在磁盘提升到 metadata，载入时重构同名内存列以复用现有控件与算法；空工作表也必须保存元数据。

ResultStore 使用单写者 WAL/FULL 事务。普通 Save 通过 Session 的 UID 变更记录冻结新增/修改行与删除 UID，`save_delta()` 仅读取和更新这些行，同时提交 metadata/events/history 与增删改审计；成功仅清理该保存版本的变更，保留后台保存期间的新编辑。加载行与 save_revision 来自同一读事务，保存拒绝覆盖其他实例提交的新版本；文档加载世代保护旧保存任务不会改写新文档的路径。所有 schema/行/审计修改同一事务回滚，关闭写连接时 checkpoint；标注保存使用 finalize=True，非阻塞地尝试转回 DELETE 日志模式，被并发连接占用则保留 WAL。Inference 默认不切换模式；只读连接不得忽略活跃 WAL，也不得手动删除活跃辅助文件。

另存不存在的新文件时，可信基线使用 SQLite backup 克隆，再应用脏行事务；prepare_save 记录 _save_clone_source 与预期版本，ResultStore.copied_source 确认实际复制来源。源版本改变或目标抢先出现时拒绝发布，不能把稀疏快照写到空库或其他库。raw、审计与命令归档随完整数据库复制。首次导入、来源字段升级、片段导出、Undo/Redo 重建、Camera 全表变化和未跟踪的外部物化修改使用完整比较回退。未变化的命令归档不重复复制或编码；变化的 History payload 仍可能较大，不能宣称整个保存过程严格只与脏行数有关。重开后的 history_commands 保持只读。现有内容寻址 pickle 恢复机制保留，恢复后首次保存使用完整比较。

Save/Ctrl+S 写回当前 SQLite；CSV 输入首次保存需要选择 SQLite。Save as/Ctrl+Shift+S 默认名带日期时间，可选择新 SQLite 或 Legacy CSV；Save 默认名不追加时间。CSV 仅作兼容导出，不切换当前工作库、不清除脏状态、不回写 Boutlist annotation_file。CSV 输出公开字段、首行 compact JSON、metadata.json 与只读 edit_log，不带 raw/命令归档/行审计。启用仅目标段后，保存与另存为都把所选区间写到独立文件。当前完整项目、未保存状态和 Boutlist 指向均保留。片段保留原视频帧号。随片段存储的 raw 与历史可以保留原始范围。export_frame_range 记录已保存区间。source_annotation_path 保留每行来源，旧库首次保存允许全量升级该字段。人工新增/插值行不继承模板 raw 行引用；绑定对齐改变结果帧时用 raw_frame 保留原始观测帧。不同 raw_source_id 的项目不允许追加，防止外来 raw ordinal 误指当前 raw；没有可验证 raw 身份的旧 CSV 追加保留 legacy_raw_det_index/legacy_raw_frame 诊断，但不建立当前 raw 行关联。额外列名不能仅大小写不同，保存会明确拒绝并保持原库。

InferenceWorker 与批量入口使用同一个数据库连接写 raw 与 reviewed；raw_metadata 的 state 描述推理缓存，metadata 的 state 描述处理结果。先提交 raw 批次，再提交引用该批次的工作行；允许中断时 raw 比 reviewed 超前，不允许 reviewed 引用未提交 raw。Raw only 使用同样的工程格式，has_reviewed=false 时走只读 raw 预览；正常打开 reviewed 不可切换为 raw 预览。暂停/中断先提交 pending rows 再发布事件，最终清理以一个结果事务替换被修正行。raw_det_index 与 frame 对应 raw 中的 det_index；插值/人工新增不伪造 raw 来源索引。GUI 通过 prepare_save 冻结所需行，AnnotationSaveWorker 在后台线程写出，维持当前 snapshotReady 协议。命令参数含 DataFrame、数组、整数键和元组时使用 JSON 类型编码，禁止将 pickle 作为 SQLite 的载入协议。history_commands 归档参数及撤销状态，不重新注入当前撤销栈。另存新文件通过 SQLite backup 继承 raw 和审计记录后同步工作表；旧独立 raw 导入只复制一次，事务失败不得留下半份 raw。CSV 保留为兼容输入/导出，Boutlist 和外部手工轨迹格式不在结果格式迁移范围。Inference 的启动配置及控制文件位于系统临时目录，结果配置存储于库内 metadata。

界面保存会清除旧命令归档。复选框从未选、半选到全选依次对应可跨会话撤销的完整保存、保留摘要和审计的普通保存、精简保存。完整保存将带格式版本的压缩 JSON 撤销状态写入 `history_undo`，与结果行一起提交。标注快照按稳定行 UID 保存与已提交行的差异。重新打开时，匹配数据库修订后恢复原有会话命令、手工轨迹和视野撤销栈。不能恢复的命令摘要以灰色显示。

## 6. 帧身份与时间轴

### 6.1 编号的权威来源

识别、标注使用真实解码图片顺序，从 1 连续编号。容器 PTS 不是 `frame/FPS` 的必然等价物。PTS 缺口不能被扩展成不存在的图片。

`VideoPtsIndex` 管理图片时间戳索引；`VideoTimeline`、`PictureMapper` 和 picture refs 支持索引建立期间的新编辑身份确认。索引完成后的协调涉及 Session、撤销/重做、Tracking 缓冲、模板、Trajectory、Camera 和人工输入。

不得在索引发布时猜测重排原 CSV。只对记录了可核验图片身份的新编辑按原有映射机制处理。不能解析的身份通过 `UnresolvedPicture` 等现有状态阻止最终写出，而不是取最近时间凑合。

### 6.2 播放与暂停定位

播放路径与精确暂停 seek 使用不同调度。暂停定位必须在图片与目标身份匹配后发布显示，不能先更新 Overlay 帧号，再继续显示旧图片。

mpv 的 time-pos 需要正确时间原点和图片索引映射；任何秒数换算修改都要回归 PTS 间隔、非零起始时间、前后 seek、反向播放及保存后重开。

两种视频呈现模式都由 `workers/playback_decode.py` 向前解码倒放帧块，再按帧号递减交给界面。切帧后的首块在内存预算内准备约 0.75 秒的播放画面。例如 50 fps 视频以 2× 倒放时，目标为 75 帧。首帧显示时启动播放时钟。显示当前块期间，后台准备前一块。后续帧块最多 256 帧，块内有关键帧时尽量从关键帧开始，以减少长 GOP 的重复解码。

信号量限制正在显示、排队和解码的帧块，合计最多三块，共享 `Reverse MiB` 预算。设为 0（Auto）时，上限取 4 GiB 与扣除系统余量后可用内存八分之一中的较小值。播放期间每秒检查内存压力，调整后续块大小。诊断卡顿时，先检查待显示队列是否反复见底，以及实测解码吞吐能否跟上所选倍速。吞吐足够时，增加预读可吸收短时延迟。

## 7. 坐标链

| 空间 | 内容 |
| --- | --- |
| Source | 每帧原始图像坐标，标注中心和框尺寸的基础单位 |
| Camera/expanded canvas | 用视野运动变换得到的稳定参考画布 |
| Widget/display | 加上视图缩放、平移后的屏幕坐标 |
| Metric | Scale 模型给出的厘米度量 |

画布点选必须沿显示映射的逆向回到正确原图位置。Tracking 模板匹配在原始图片上进行；稳定画面不能被当作另一份未补偿原始输入重复补偿。

Scale 保存 `source` 或 `camera_canvas` 空间及原始约束。缺少必要 Camera 变换时不能静默改换标定空间。Origin/Axis 原点与 Scale 度量分离；代表性 scale_px_per_cm 不能替代完整可变标定。

## 8. Tracking、Trajectory 与 Camera 的协作

### 8.1 Tracking

`tracking_models.py` 定义设置与缓冲，`tracking_matcher.py` 执行模板匹配，`tracking_predictor.py` 提供搜索预测，`tracking_worker.py` 管理任务。UI controller 决定交互、接受/拒绝、节奏与提交。

多个模板可独立并行评分，但帧间预测和模板 Evolution 按顺序更新。仅获胜且被接受的模板演化；拒绝结果不能污染原模板、位置预测和缓冲。Tether 引用原始模板，姿态搜索以原始模板为基准，不能逐帧累计缩放/角度。

Mark offset 在模板坐标中定义，随已识别姿态转换为最终标注位置。Assist 必须保持人工/自动指定点在可接受局部框内，受中心与尺寸边界保护。迟到 Assist 结果必须同时通过会话和帧版本检查。

tracking_weights.py 管理 Fixed/Calibrated/Adaptive 的共有有效权重。Match.components/evidence 只记录匹配器原有分项，标准候选最多 12 项、姿态背景证据有固定数量上限；不能额外累计每帧证据。候选生成及五项评分公式保持原样，自动权重不让颜色/边缘生成新的候选。Motion 不从背景差异学习。Calibrated 在模板/显式标定时计算，Adaptive 只从可信接受结果低频更新；Worker 拷贝和既有世代检查隔离迟到结果。UI 保留固定输入与只读有效百分比两套值，不能把自动显示值重新作为输入而造成反馈。

### 8.2 Trajectory

Trajectory 编辑范围的选取可通过 Trajectory 选项卡的 A - B 范围、`<N>` 模式，与公共区域 All frames 复选框设置。`<N>` 模式通过 CurvePreview.scope 限定可编辑窗口，frames/original 仍保存本次预览的完整源轨迹。导航只物化已有曲线变形并切换窗口，不提交 History，也不自动重复执行拟合参数；窗口模式局部撤销保存完整控制状态以支持跨窗口撤销，Apply 收集各窗口的全部待提交坐标。渲染与拟合使用 edit_frames/edit_positions，不能在每次切帧时重建整条轨迹字典。Camera 扩展画布变换必须保留调用方 video_info 中的 HUD 与事件信息；Camera HUD 与 Display HUD 的 camera 开关同步，保存任一所属设置组时同时保存两个入口对应的状态。

Trajectory 的五个工具为 Edit、Draw、Smooth、Redistribute、Transform。预览算法与画布控件分开；结果必须保留原帧顺序，缺失填充由显式选项决定。重新分配曲线上点的位置会改变速度解释，不能仅作为显示效果处理。

曲线/平滑后台计算完成后仍要核对预览世代。Apply 一次提交整段，Discard 恢复进入预览前状态。手柄拖动和参数变化不能抢先创建多条完整 Session 历史。

### 8.3 Camera anchor

Camera anchor 追踪复用模板引擎，但目标是锚点槽而非物体 ID。提交进入 Camera 状态/History，不写成普通对象标注。槽数量、原有其他槽和范围外帧必须保留；不要把 Class、对象 Assist 或普通对象 Alt 添加混入锚点会话。

### 8.4 关键点、事件导入与重放

- 点追踪由 `ui/point_tracking.py` 和 `tracking/pose_tracking.py` 实现，复用 Tracking 缓冲区和提交路径。无框行用可见点各坐标的中位数作为 x、y，宽高均为零。只有保存了自动框规则（`box_nodes`、`box_padding`）才根据点重建框，模型独立输出的框保持原样。改点、插值和轨迹预览复用 `core.pose.point_geometry`。
- `core/boris.py` 只读解析单视频观察记录，按主体、行为代码和修饰符配对并检查时间映射。禁止执行工程代码。`boris_events()` 仅供当前视频的事件表和时间轴参考，界面显示原名，内部类型带 `BORIS · ` 前缀。按类型匹配或通过 `point_pairs` 按主体、修饰符及捕获值配对点事件后，生成原生类型、帧区间和可选备注，经 `commit_info_events` 一次提交。参考及工程记录不进入会话、历史或 SQLite。
- 启动回放（`app/review_launch.py`）和 **文件 → 脚本** 复用 `ui/script_replay.py`。验证 ZIP、目录、第 0 步、播放和打开当前项目时的预览。要演示界面操作，使用独立的教程执行程序。

## 9. Inference 与 Match 的边界

### 9.1 Inference 与重放

Raw 缓存是已完成上游筛选的观测，不是原始网络张量。Conf floor、NMS、模型等改变需要重新推理才能获得原来不存在的候选。Conf main 和后处理模块使用已缓存候选可重放。

后处理试验区分 Current 草稿、Reference 副本和 Showing 结果；不能用正在计算的新草稿冒充画面当前结果。Trial 按同一个原始观测锚点跨方案比较，不能把不同方案相同 stable ID 当成同一对象。

#### 姿态与共享 ROI

- `core/pose.py` 以原始解码像素保存 `pose_json`。同一帧中的框和姿态按候选序号配对。原始缓存复用 `raw_edit_attributes`，校对结果写入 `reviewed_detections` 扩展列。旧 Detection 文件无需补列。
- `推理 → 模型 → 点位设置` 按模型内容指纹将含义和显示名保存到 `settings.ini` 的 `[pose_profiles]`，用于以后的新推理。`显示 → 姿态 → 点位设置` 只修改当前项目的 `pose_profiles` 元数据。原始点名和顺序保持不变。修改含义后可重放原始缓存，重新计算过滤和后处理。
- `编辑 → 姿态` 复用公共选择、`control`、`canvas`、单实例 `update_box`、撤销和脚本回放。点位操作只作用于当前帧的一个实例。交换任意两点时保留骨架连接和点名。`[pose_styles]` 按点位含义存储样式，未指定时沿用模型名。`[pose_display]` 存储显示开关、箭头样式及按有序点名和含义区分的连线。允许分支和不连通的骨架。预览和导出共用 `rendering/pose_overlay.py`。导出启动时冻结显示设置，按源点坐标投影后再裁剪。样式编辑复用 `MarkerStyleDialog`。
- `显示 → 姿态 → 连线设置` 中选两个点，添加骨架边或将左点到右点设为显示方向。默认取 `thorax` → `head`，没有对应点时可自选。`后处理设置` 中的熊蜂方向检查独立使用这两个含义，方向突变只做标记。「熊蜂（独立轨迹）」按轨迹 ID 分组，不要求 ROI。「熊蜂（上下双圆）」按已启用的正向 ROI 分组，没有可用正向 ROI 时才按上下半区分组。两者的 NMS 阈值均为 0.7。姿态短缺口插值默认关闭，开启后由 `POSE_GAP_MS` 按缺失观测时长控制，默认 100 ms，使用管线帧率换算。
- Edit 的姿态操作复用 `core/pose_edit.py`。框编辑、点位、补间与轨迹通过原有命令记录位移和点位来源。按名称逐点补间，保留缺失、遮挡及锁定状态。复杂选项复用 `pose.options` 控件发现。
- 在 `文件 → 导入 → 选择` 核对自动识别的类型，必要时手动指定。Tracker 轨迹直接作为只读参考。分块的首个 `000000.npz`、带命名关键点的姿态 CSV 和单视频 SLP 会转换为独立 SQLite 并只读叠加显示。要编辑，使用标注入口打开新库。导入不运行模型。通过事件类型窗口匹配 BORIS 参考。
- `inference/model_adapters.py` 负责 Ultralytics Detection/Pose 权重及带元数据的 ONNX、TensorRT、TorchScript 导出，另支持指定 Torchvision Faster/Keypoint R-CNN 的 `.pth`。TensorRT 需要匹配的 GPU 和运行库。只打开可信模型。源码 Worker 的可选包目录为 `.worker-packages/`，媒体运行库目录独立。
- `inference/sleap_bridge.py` 在当前 Worker 内执行 SLEAP-NN 单栈、双线性上采样、无 stem 的 U-Net 置信图模型。支持单实例、单独质心或质心与居中实例配对。两阶段模型使用同级目录 `centroid` 和 `centered_instance` 中同名的 `.ckpt`，各自附 `training_config.yaml`。可在模型详情打包为单个 `.arpose`，后续无需 YAML 和独立的 SLEAP 环境。
- Markers 与 Events 分开编辑，共用 `edit_reference_note`、帧定位和 PTS 时间提示。标记通过 `marker_notes[key]` 关联单帧，事件沿用 `start/end`，两者的 `ids` 与备注正文分别存储。通过 `core.markers.annotation_links(metadata, frame=…, track_id=…)` 查询关联。ID 操作只提示复核作用范围内的引用，避免误改跨段事件。旧备注不解析为 ID。
- `标定 → ROI` 使用 `annotation-reviewer.roi` v1。正选取并集，再减去排除区。无正选时从整幅图像排除。吸附时用 Tab 切换候选与手绘轮廓，Enter 采用，Esc 取消，松开鼠标时按住 Alt 跳过吸附。`RegionPanel.search_options()` 提供交互与批量共用的查找参数，默认采样 5 帧。`core.inference_roi.find_shapes()` 完成尺寸过滤、候选排序和缩放。`settings.ini` 的 `[roi]`、`[roi_search]` 保存通用参数，同目录的 `roi-history.ini` 单独保存按视频指纹索引的历史。显示默认全选，显示状态不控制筛选。自动追踪与推理共用 ROI，手动编辑、已有标注和相机锚点不受限。筛选可选择框中心、整框内收（`fit_box`）或任意点位含义（`apply.filter=keypoint`，`apply.keypoint` 存含义）。点位缺失、遮挡或置信度低于 0.5 时回退到框中心。局部模型辅助追踪使用同一规则和输入遮罩。输入遮罩变化后需要重新推理。纯候选过滤可重放完整缓存。批处理可选择指纹历史、同名文件、清单、SQLite、当前模板、逐视频查找或关闭。

### 9.2 Match

候选计算与身份确认分开。Binding 行的 frame snapshot 是精确动作输入，Link selection 不得扩大表格行的帧范围。低帧率 resolution gap 与真实 GAP 分开处理。

位置策略 Detected/Mix/Manual 与身份策略分别维护。Mix 是明确的位置折中，Transition 处理来源交接，不是全局最优平滑。更改绑定应回归源行消费、解绑恢复、类别冲突、同帧唯一性及 Finalize 审核阻塞。

## 10. Overlay 与性能

`rendering/overlay_data_store.py`、`overlay_scheduler.py`、`trail_overlay_store.py` 管理绘制数据与缓存；Qt raster、保留式 OpenGL 和可选 trail shader 是不同路径。导出有独立组合/编码任务。GUI 导出始终跟随全局 Overlay renderer；rendering/qt_export_renderer.py 消费同一 FrameOverlayPacket，使用 QPainter 且不创建 OpenGL 上下文；rendering/hud_renderer.py 共享预览与导出的 HUD 外观，rendering/export_annotations.py 处理最终裁切与 HUD。ui/export_crop.py 管理独立画面选区，ui/file_dialogs.py 的 ExportSettingsDialog 为非模态确认窗口。视频范围与裁切只存于 MainWindow.export_selection，不持久化到 INI。

HUD 各类型的默认字号和位置集中在 rendering/hud_renderer.py::HUD_DEFAULTS，hud_layout 按水平／垂直锚点和优先级排布有内容的项目。UI 为每类提供独立颜色、字号、描边和位置，使用 display/hud_<type>_<field> 设置，主开关仍为 display/hud_<type>；不得恢复成全局统一字号。Export settings 的关闭和 Cancel 保留当前视频的范围输入与 File 页预览，仅切换视频时重置。

shader 以图片年龄计算渐变样式；不适用时说明回退，不偷偷改变轨迹。少量 Tracking 交互框仍由 Qt 绘制。避免逐帧扫描全部累积缓冲、重建全量 DataFrame 或无界缓存。

侧栏派生查询使用 `session.navigation_revision` 区分数据代次；它包含工作表身份、保存修改代次和索引重建代次。轨迹帧号、摘要与帧边界的有界缓存不进入 Session 的复制或恢复文件。当前行坐标仍即时读取；自动 Selected ID 表额外检查 Continuous 两个局部撤销栈的变化，切帧只更新焦点。未提升数据代次而原地更新展示列的通路，须像 Compact metadata/Camera 保存同步一样清除表格内容缓存。手工轨迹、Binding 与 Tracking 待提交内容分别遵循各自的更新来源，不能只用 Session 代次判断。轨迹点选缓存还必须区分前后轨迹归属、可见窗口及屏幕变换；画布矩形缓存依赖图片尺寸、控件尺寸、缩放和平移。

Scale 的浮动 QFrame 输入器通过 playbackInputPopup 属性保留焦点与原生键盘行为；PlaybackFocusFilter 只在主窗口按下鼠标或按键时处理焦点，不遍历绘制事件。

验证性能时固定视频、帧区间、模板、显示内容和速度上限。分清初始化、解码、匹配、数据包准备、绘制、编码及写盘耗时。offscreen 测试不能证明真实 GPU/驱动路径可用。

完整 SQLite metadata 由 Session 持有；DataFrame.attrs 仅携带导入核验需要的 raw_source_id。pandas 会在取列、切片和分组时深复制 attrs，不得把整份项目参数或 raw_metadata 放回其中。帧/ID 索引以数值列分组的位置数组建立，保留工作表的实际行标签；载入只建立一次索引。

IDs 的统计内容与选择高亮分别缓存：选择变化只更新原生选区，排序后通过现有 item 的 row() 定位，不重填单元格。数据修订、筛选和离开 Inference 预览时重新核对内容缓存。少量多选的顶部摘要按选择和数据代次复用；超过 24 个 ID 只显示数量汇总。大量多选的帧并集/交集采用一次分组统计，当前对象与箭头只筛当前帧，不逐 ID 查询当前帧。颜色混合状态在发现第一种不同颜色时即可确定。

Selected boxes 计数使用所选 ID 的 track_index 行数总和，并按 navigation_revision 与选择缓存；不能回退成当前帧计数。IDs 的 x/y 范围按当前可见行的源图像中心坐标计算，忽略非有限值，与其余统计使用同一内容缓存。

Origin 的 axis_preview_point 属于画布瞬时状态，不写入 Session 或设置。首次点选前跟随源图像鼠标坐标，固定候选遵循既有 Origin/Camera 坐标空间；Qt 与 GL 静态 Overlay 使用同一预览原点。预览强制可见但不改变 Axis 开关，退出选择时清除。

File 面板在激活时更新。Inference 信息计数来自所选磁盘文件的 reviewed_detections，不混入 raw 或待保存工作表；缓存依赖文件及活动 WAL 的修改时间和大小。未保存编辑不能使磁盘统计失效。Camera 载入筛出每帧第一条运动记录与第一条关键帧记录，避免逐帧构建完整小表。Qt raster 预览不启动未使用的 OpenGL 保留层编译；切回 OpenGL 时再准备相应快照。拖尾编译先按数组分组，Catmull-Rom 采样按固定大小批次计算，维持原采样数、断段与帧顺序。

## 11. 类型配置与轻量预览

`core/type_catalog.py` 定义 Events／Verify 的校验、INI 键展开和事件标签解析。类型默认项仅放在三个平台 INI 模板的 `[event_types]`、`[verify_types]`；每个内部标识分别存 enabled/name/color/band/tip 或 enabled/question/column/sync/kind/options/tip/option_labels/empty_label。dropdown 的 options 为竖线分隔值，自动包含未核验空白；text/checkbox 的 options 清空忽略。`_configured` 区分未配置与明确空列表。`ui/type_settings.py` 提供设置草稿表；Verify 定义通过分组保存激活，Event types 则支持有效修改即时预览、Close 接受本次配置、Cancel/× 回滚本次草稿。按定义的 order 键保持用户顺序，Save settings 才持久化，删除定义不得删除结果中的事件或核查值。事件定义随显示与导出 packet 传递，结果 metadata 保留定义摘要。Boutlist 核查同步必须同时满足启用、Sync、映射非空及真实列存在，不能通过 info_points JSON 绕过。

`ui/seek_thumbnail.py` 将悬停量化为最多约 256 个位置，并在索引就绪时合并相近关键帧请求，使用 `workers/seek_thumbnail.py` 的独立低清 FFmpeg 解码，按已知尺寸输出 RGB24 原始像素，不依赖 PNG 编码器。缩略图允许接近关键帧，不参与 picture identity，也不写入正式帧缓存。主请求优先，过期解码可终止，空闲预取相邻位置；缓存受 64 MiB／512 张双重约束。正式暂停定位由 ExactPausedFrameDecoder 处理，滚轮以待定位帧累计目标；新请求取消旧解码及旧回调，不降低正式定位精度。

缩略图仅将同一视频、索引版本和尺寸下的已完成图片加入有界缓存；过期请求不得发布为最新结果，但其有效图片可供附近预览复用。附近缓存仍标明近似帧号，不能变更正式帧身份或导航位置。

## 12. 文案、提示与手册维护

- Auto 在控件和下拉列表中以括号注明实际采用的选项，未解析时说明待定或待选择。显示结果与存储值分离，切换语言或刷新状态不改变选择。
- 按操作顺序和相关性排列控件。名称指明作用对象，常用操作靠近输入框。中英文及缩放下检查按钮无重叠，必要时允许滚动。固定命令区沿用父页底色。
- 持续状态使用可按下的高亮按钮，无可用操作时灰显。状态阈值推荐用颜色区分，并同时提供文字或符号。
- 输入框及下拉框前的 QLabel 以冒号结尾。第一列左对齐，其余右对齐。用户输入和显示的 x、y 为整数像素，帧号为整数。内部保留变换、自动跟踪和未改动观测的数值精度。
- 手册按读者任务说明当前入口、操作、默认值、结果及限制。避免版本对比、改动回顾和只对开发者有意义的布局说明。界面与手册用词一致，中英文同步核验。兼容标识保留在读写协议中。

通用说明性 tooltip 和动态提示模板集中在 `ui/help_text.py`，页面使用 `help_message()` 和 `set_help()` 引用。预设专属参数说明保留在 `presets_inference/*.json` 的 `tips` 字典中，由 `inference.inference_config.preset_tip()` 读取；缺失、空白、类型无效或文件读取失败时显示 `--`，不使用内置解释替代。输入内容 tooltip 可在控件内部直接更新。

规则：标签解释含义，输入框/下拉框只显示当前内容，按钮/复选框解释动作；表格参数名解释参数，数值单元格显示值。`bind_label_help()` 只绑定现有相邻控件，不改变布局；特殊布局应显式绑定。状态原文、异常详情、文件路径等内容提示可复用对应内容，不再复制一份固定说明。

`app/i18n.py` 为 `tr()` 创建的界面文字保留翻译来源；`ui/widgets.py` 的统一控件对标题、占位文字和说明建立弱引用绑定，语言切换时刷新绑定，不重建窗口或文档。表格项通过所属表格重新定位，避免访问 Qt 已删除或替换的对象。普通字符串仍为用户内容，下拉框值与配置键保持规范值；History 和渲染工作线程序列化保留普通文字快照。新增文案使用统一翻译入口及命名占位符。UI 标签/对象 ID/配置键不要互相借用作为业务判断条件。暂不引入完整多语言框架。

新增设置时同步：语义说明、值的单位与范围、生效时点、保存位置、所属手册、测试。手册文件按 00–15 编号，内部使用章节号和多级大纲；删除旧文件后更新所有链接，不保留重复版本入口。

使用 `python docs/build/build_manual.py --md-dir path/to/output` 合并双语手册，生成带日期的 Markdown 文件。合并单种语言时使用 `--docs` 和 `--output`。目录或编号分册不存在时报错且不写入输出。脚本校验文件/标题编号和链接，按当前完整标题生成 GitHub 风格锚点并重写跨文件链接；复制分册内资源；分册外的项目资源按项目根目录解析并链接到原文件。保留代码区内容。生成文件不作为编辑源稿。

## 13. 验证矩阵与运行命令

### 13.1 最小检查

从项目根目录、具备依赖的环境运行：

```text
python -m compileall -q app core ui workers media rendering matching tracking inference
python -m app.launch --smoke-test
python -m unittest discover -s tests -v
python inference/inference_worker.py --probe-device --device cpu
```

`--smoke-test` 验证入口导入，不等于打开真实视频完成全部操作。无显示环境可使用 `QT_QPA_PLATFORM=offscreen`；不要据此声称验证了 OpenGL/mpv 驱动。

部分历史对照测试依赖当前 Git 仓库中的参考提交；复制源树到临时目录测试时，需提供只读 Git 上下文或明确报告其不可执行。真实模型/视频回归需要相应素材与显式运行条件；跳过必须报告，不能算作通过。

#### 13.1.1 无头测试和文字显示

按测试目标选择开销最小的路径。

- **离线数值与复现。** 直接使用 `core.script_bundle.export_sqlite` 或在导出的包内运行 `python reproduce.py --verify`（包内需有参考结果）。无需创建 Qt 窗口、加载视频或截图。
- **操作与状态。** 在源码根目录执行 `python -B -m unittest discover -s tests -p "test_reviewer_*.py" -v`。测试默认使用 `offscreen`，使用隔离设置和内存标注，直接对 `state`、`annotations`、控件、历史和权限做断言。仅测试图像接口时获取 PNG。未安装可选的 MCP SDK 时，官方客户端往返测试会跳过。可以在独立的开发环境中安装 `mcp>=1.20,<2` 后重试。GUI 测试需要 Qt 事件循环，无需桌面截图或移动系统指针。
- **画布与字体。** 本机 Windows 的 Qt `offscreen` 平台曾返回空的 `QFontDatabase.families()`。此时英文、数字和汉字都会画成方框，设置字体名称本身无法补齐字形。在新测试进程中先选择平台，创建 `QApplication` 后、创建控件之前加载字体。下面的代码仅使用本机字体，不随项目分发。其他平台换用可读且覆盖目标语言的字体文件和对应字体族。

```python
from pathlib import Path
import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])
fonts = Path(os.environ["WINDIR"]) / "Fonts"
for filename in ("msyh.ttc", "arial.ttf", "consola.ttf"):
    if QFontDatabase.addApplicationFont(str(fonts / filename)) < 0:
        raise RuntimeError(filename)
app.setFont(QFont("Microsoft YaHei UI", 10))
assert all(QFontMetrics(app.font()).inFont(c) for c in "Frame8449蜜蜂")
```

在同一进程内接着运行以下示例。用临时设置和项目副本做真实项目测试。通过 `window.load_annotation(copy_path, metadata_override={}, auto_open_video=False)` 载入标注，若需核对某帧叠加，可用 `window.show_frame(frame_id, frame_override=bgr)` 注入已解码的同一帧。仅验证标注和控件时省略视频。避免在测试中保存至工作项目。

```python
from PySide6.QtCore import Qt
from ui.window import MainWindow

window = MainWindow(raster_only=True)
window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
window.resize(1440, 925)
window.show()
app.processEvents()
api = window.reviewer_api
assert "script_btn" in api.call("controls")
assert "revision" in api.call("state")
window.close()
app.processEvents()
```

核对像素时，在关闭前调用 `api.call("image")` 直接取画布 PNG，或者对特定面板调用 `grab()`。检查帧号和叠加帧号。异步任务用有超时的事件循环等待条件满足，避免固定延迟。若需核对 Windows 字体和原生控件度量，在另一个有桌面会话的进程把平台改成 `windows`，沿用 `WA_DontShowOnScreen`，由系统提供字体。该模式隐藏窗口，真正的无桌面环境使用 `offscreen`。两者都不能证明 OpenGL、mpv 或显卡驱动工作正常。

### 13.2 按变更选择检查

| 修改 | 必要检查 |
| --- | --- |
| 启动/资源 | source PID、GUI 启动、Worker probe、Windows/Linux/macOS 套件路径、实际打包 smoke |
| Tooltip/UI | 标签语义、数值变化后的内容 tip、动态窗口、无滚轮误改、固定高度/宽度 |
| 时间轴/解码 | PTS 缺口、非零时间原点、逐帧/拖动/播放一致、映射等待与保存 |
| Tracking/Trajectory | 人工接管、覆盖、单点/范围删除、局部 Undo/Redo、取消/提交、迟到结果 |
| Match | 行范围精确性、source UID、类别保护、绑定/解绑、审阅和数据回放 |
| Scale/Camera | 原图/稳定画布转换、约束求解、保存重开、History、导出 |
| Boutlist/保存 | 自定义列映射、空字段、重复列、前导零/未修改文本、完整 Scale 输出边界 |
| 文档 | 链接、编号、控件名称、默认值、实际状态转换与至少一个完整操作实例 |

`tests/test_help_and_resources.py` 覆盖本项目的标题、共用预设路径、提示规则和集中化约束；`tests/test_module_boundaries.py` 检查后台导入边界。更改实际行为后更新相应测试，不要通过移除断言掩盖行为退化。

## 14. macOS 绿色版打包、诊断与签名

### 14.1 目录与配置模式

`.app` 内包含 GUI、Python／Qt 依赖、嵌套 `InferenceWorker.app`、FFmpeg、FFprobe 和 libmpv。可执行程序位于 `Contents/MacOS` 与 `Contents/Helpers`，共享库位于 `Contents/Frameworks`，内置模板、Schema 和许可证位于 `Contents/Resources`。无需外置 runtime，也不向签名 Bundle 内写入用户配置。

绿色版 ZIP 同时提供 `.app` 同级的 `settings.ini`、`presets_inference/`、`models/`、`cache/` 和清理工具。两种运行方式如下：

| 使用方式 | 配置和相对路径基准 |
| --- | --- |
| 移动整个绿色版目录，同级存在 `settings.ini` | 优先读取同级配置；模型、预设、缓存和输出相对于绿色版目录 |
| 单独移动 `.app`，新位置无同级 `settings.ini` | 在 `~/Library/Application Support/AnnotationReviewer/` 初始化配置与可编辑预设 |

同级配置优先于已有的用户目录配置。显式配置的缓存路径优先；未指定时，系统模式使用 `~/Library/Caches/AnnotationReviewer/`。启动错误日志在绿色版目录内；系统模式使用 `~/Library/Logs/AnnotationReviewer/`。程序只按需建立模型或结果的目标目录，不附带模型权重和研究数据。

找不到或无法读取有效配置时，GUI 在创建主窗口之前提示查找 INI，显示目标路径，并将用户选定的配置复制到该处；也可明确选择当前平台默认模板或取消启动。GUI 和嵌套 InferenceWorker 的类别读取共用上述目录，并从 `Contents/Resources/settings.macos.ini` 回退，不再在 `Contents/MacOS` 或 Windows 模板中寻找类别定义。调用文件与核验参数见[核验队列的启动参数](zh/21_Python接口与MCP.md#2113-核验队列的启动参数与-python-调用)。

外部可编辑预设与 Bundle 内只读 Schema 分开。GUI 和嵌套 Worker 使用同一模式，不受启动工作目录影响。路径测试覆盖整目录搬迁、单独移动 `.app`、同级配置优先，以及 Windows/Linux 绿色版和 Nuitka standalone 路径；macOS Bundle 路径逻辑不用于其他平台。

未来安装版可把 `.app` 安装到 `/Applications` 并使用用户目录；当前绿色版未引入安装器或新的安装策略。

### 14.2 构建与验收

```bash
python packaging/build_release.py --target macos --arch arm64 --worker-flavor native --clean --archive
```

签名、公证和依赖验收集中在 `packaging/build_release.py`。构建完成后，会从无关工作目录检查真实 GUI 模块导入、Worker 的 `device_probe` JSON，以及 FFmpeg／FFprobe 和 libmpv 加载。已有绿色版也可单独检查，无需重新打包：

```bash
python packaging/build_release.py --validate-suite "/path/AnnotationReviewer.app"
```

该检查不创建主窗口，不等同于桌面验收。`--smoke-test` 仅检查入口，不能证明 GUI、视频或 OpenGL 可用。下载后仍需在实际 Mac 上检查 Finder 启动、Gatekeeper、播放、逐帧定位、CPU／MPS 检测、导出与保存。Linux 同样需要 Ubuntu 22.04／24.04 真实桌面验收，offscreen 测试不能替代此步骤。

在实际 Mac 上可继续检查系统版本、下载隔离属性和 LaunchServices 启动：

```bash
sw_vers
uname -m
spctl --assess --type execute -vv "/path/AnnotationReviewer.app"
xattr -p com.apple.quarantine "/path/AnnotationReviewer.app"
open -n "/path/AnnotationReviewer.app"
```

ad-hoc 测试包未获 Developer ID 信任时，Gatekeeper 拒绝属于签名状态问题，不能据此判定媒体代码加载失败。

主仓库只保留公共构建和 Release 同步工作流。公共构建中的源码测试与完整构建均由手动操作触发，不随 push 自动运行。测试 PR 中某个版本时，选择其分支和所需平台，保持 `publish_mode=none`。

### 14.3 签名与公证

默认 ad-hoc 签名仅用于测试，不等同于 Apple 信任的 Developer ID 签名。正式分发需 Apple Developer Program 的有效证书和私钥。构建前设置：

```bash
export AR_MACOS_SIGN_IDENTITY="Developer ID Application: YOUR ORGANIZATION (TEAMID)"
python packaging/build_release.py --target macos --arch arm64 --worker-flavor native --clean --archive
```

构建脚本先完成所有 Bundle 修改，再由内向外签署 Mach-O、嵌套 Framework／App 和外层 App。正式公证使用本机 `notarytool` keychain profile，不在仓库保存凭据：

```bash
xcrun notarytool store-credentials "AR-NOTARY" \
  --apple-id "YOUR_APPLE_ID" --team-id "YOUR_TEAM_ID" --password "APP_SPECIFIC_PASSWORD"
python packaging/build_release.py \
  --notarize-app "/path/AnnotationReviewer.app" \
  --notary-profile "AR-NOTARY" \
  --notarized-archive "/path/AnnotationReviewer-notarized.zip"
```

脚本要求 Developer ID 签名，提交成功后 staple 并验证票据，再生成 ZIP。不要提交证书、私钥或 Apple token。支持目标为 macOS 13 或更新版本。

### 14.4 清理绿色版配置和缓存

先预览，再按需执行：

```bash
bash cleanup_macos.command --app "./AnnotationReviewer.app"
bash cleanup_macos.command --app "./AnnotationReviewer.app" --apply --reset-portable
```

实际删除需输入 `DELETE`。工具不删除 `.app`、模型、视频或检测结果；可编辑预设默认保留，只有显式传入 `--with-presets` 才纳入清理。

## 15. 修改纪律

检查工作树和现有用户改动后再修改；先说明作用边界。涉及文件迁移时用具体清单和备份，验证内部引用与打包资源后移除旧文件。不要删除项目外参考笔记或数据，不自动同步远端。

文档以当前代码和验证行为为准。旧设计笔记可提供例子与原理，但其中未实现的建议、旧按钮名、历史问题回答不能直接作为现行功能说明。
