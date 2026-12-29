# A 术语、快捷操作与字段索引

[返回总目录](00_操作手册.md)

按界面名称查阅操作步骤

| 界面入口 | 对应章节 |
| --- | --- |
| <span title="文件">**File**</span> | [1](01_基础操作说明.md)、[7](07_导入与Match操作说明.md)、[17](17_导出标注视频.md)、[18](18_源视频剪辑与标注迁移.md)、[19](19_可复现分析与操作回放.md) |
| <span title="当前帧 / ID 列表 / 筛选">**Current frame / IDs / Filter**</span> | [2](02_界面与目标选择.md) |
| <span title="推理">**Inference**</span> | [3](03_Inference操作说明.md)、[4](04_Inference后处理测试操作说明.md) |
| <span title="追踪">**Tracking**</span> | [5](05_Tracking操作说明.md)、[6](06_Tracking模板与参数.md) |
| <span title="匹配">**Match**</span> | [7](07_导入与Match操作说明.md) |
| <span title="编辑">**Edit**</span> | [8](08_Edit操作说明.md)、[9](09_Pose操作说明.md)、[10](10_Trajectory操作说明.md)、[11](11_撤销与恢复说明.md)、[15](15_Markers与Events操作说明.md) |
| <span title="标定">**Calibrate**</span> | [12](12_ROI操作说明.md)、[13](13_Scale操作说明.md)、[14](14_Camera操作说明.md) |
| <span title="打开 Boutlist">**Open Boutlist**</span> | [16](16_Boutlist与核验.md) |
| <span title="显示设置 / 性能">**Display / Profiler**</span> | [2](02_界面与目标选择.md)、[20](20_设置与性能说明.md) |
| <span title="脚本 / AI 助手 / MCP">**Script / AI / MCP**</span> | [19](19_可复现分析与操作回放.md)、[22](22_输出数据分析指南.md)、[21](21_Python接口与MCP.md) |

## A.1 术语

| 名称 | 定义 |
| --- | --- |
| frame | 按实际解码图片顺序从 1 开始编号 |
| PTS | 容器/码流的呈现时间戳；间隔不必严格等于 1/FPS |
| ID / track_id | 当前结果中的目标身份，不等于类别 |
| raw ID | 上游检测/跟踪器产生的身份 |
| stable ID | 后处理重新关联后的身份；不同试验之间不以数值直接对应 |
| template | 从已知帧截取的外观参考；不是 YOLO 模型权重 |
| keyframe | 具有人工或明确参考状态的帧；模板来源帧和 <span title="视野">**Camera**</span> 关键帧用途不同 |
| candidate | 待判定的匹配、绑定或身份接续候选 |
| pending | 尚未提交为整段 <span title="历史">**History**</span> 的编辑 |
| preview | 可确认或丢弃的计算/交互结果 |
| commit | 写入当前工作数据；不等同保存文件 |
| raw cache | 上游阈值化检测之后、自定义后处理之前的缓存 |
| sidecar | 与结果配套保存的参数及来源元数据文件 |
| overlay | 叠加在视频上的框、文字、轨迹及辅助图形 |

## A.2 快捷键

| 操作 | 作用范围与行为 |
| --- | --- |
| Space | 播放 / 暂停；自动追踪运行或暂停时控制追踪 |
| 鼠标滚轮 / Shift + 鼠标滚轮 | 每次前后切换 1 帧 / 10 帧；Ctrl + 滚轮仍为画面缩放 |
| ← / D | 上一帧 |
| → / F | 下一帧 |
| Alt + ← / → | 返回上一浏览位置／恢复下一浏览位置 |
| Shift + ← / Shift + D | 回退 5 秒（按 round(5 × FPS) 帧步进） |
| Shift + → / Shift + F | 前进 5 秒（按 round(5 × FPS) 帧步进） |
| `,` / `.` | 有选中 ID 时定位该身份范围首／尾，无选择时定位视频首／尾；等同于播放栏首／尾按钮 |
| `[` / `]` | 有选中自动 ID 时等同 <span title="选中 ID">**Selected ID**</span> 的段首／段尾按钮 |
| Ctrl + 左键 | 普通选择中的多选；已有编辑工具可优先处理其交互 |
| Ctrl + 滚轮 | 视频或模板预览缩放 |
| 中键拖动 | 视频或模板预览平移 |
| X / C | 在 <span title="速度">**Speed**</span> 下拉框的预设档位中降低／提高一档，到边界停止 |
| Z | 在 1× 与本次运行中最近一次非 1× 倍速之间切换 |
| R | 控制播放方向，开启／取消整体播放的 <span title="倒放">**Reverse**</span>；不改变 <span title="追踪">**Tracking**</span> 的 <span title="倒放">**Reverse**</span> |
| Backspace / 鼠标后退键 | 返回上一人工浏览位置；输入框中的 Backspace 仍删除文字 |
| 鼠标前进键 | 恢复下一浏览位置 |
| Ctrl + Alt + ← / Ctrl + Backspace / Ctrl + 鼠标后退键 | 恢复上一次对象选择及当时帧号 |
| Ctrl + Alt + → / Ctrl + 鼠标前进键 | 恢复下一次对象选择及当时帧号 |
| Ctrl + A | 表格有焦点时全选其可见行；<span title="ID 列表">**IDs**</span> 页仅全选当前类别表的可见 ID；画面中选择当前帧目标；文本框中全选文字 |
| Ctrl + O | 打开标注 SQLite 或旧 CSV，不是打开视频 |
| Ctrl + S | 保存标注文件；写回当前标注文件 SQLite；旧 CSV 首次保存需选择 SQLite |
| Ctrl + Shift + S | 另存为；默认名追加日期时间后缀；可另存 SQLite 或兼容导出 CSV |
| Ctrl + ← | 在当前帧的目标中向左移动选择，不切帧 |
| Ctrl + → | 在当前帧的目标中向右移动选择，不切帧 |
| Ctrl + ↑ | 在当前帧的目标中向上移动选择，不切帧 |
| Ctrl + ↓ | 在当前帧的目标中向下移动选择，不切帧 |
| 无 Ctrl 的方向键 | 选中 <span title="标尺">**Scale**</span> 点或 Camera anchor 时按 1 像素微调，优先于普通切帧 |
| 按住 Ctrl / 松开 Ctrl | 临时暂停画面轨迹悬停与点选 / 继续暂停 3 秒后恢复原有 <span title="拖尾拾取">**Pick trail**</span> 设置 |
| Enter | 帧号框确认定位；<span title="标尺">**Scale**</span> 的角度/长度编辑器确认输入；选中 Camera anchor 时记录关键帧 |
| Enter / 右键 | <span title="追踪">**Tracking**</span> 页 Enter 操作 <span title="开始">**Start**</span>/<span title="暂停">**Pause**</span>/<span title="继续">**Resume**</span>，右键提交；其他页面 Enter 保留 <span title="追踪">**Tracking**</span> 提交；<span title="编辑">**Edit**</span> → <span title="修改位置">**Change position**</span> 的 <span title="修改">**Change**</span> 模式提交位置编辑，<span title="连续编辑">**Continuous**</span> 按其会话规则处理。<span title="轨迹编辑">**Trajectory**</span> 使用 <span title="回车或应用">**Enter/Apply**</span>，右键不替代曲线 <span title="应用">**Apply**</span> |
| Enter | <span title="开始">**Start**</span>／<span title="暂停">**Pause**</span>／<span title="继续">**Resume**</span>；文本输入框保留确认输入，<span title="轨迹编辑">**Trajectory**</span> 预览保留 <span title="应用">**Apply**</span> |
| 右键（<span title="视野">**Camera**</span> 页） | 当前帧已是关键帧时，跳到下一个关键帧；只有一个时提示，不等同 Enter 的关键帧提交 |
| Esc | 大量 ID 选择尚在收集时优先取消该任务并保留原选择；否则取消、放弃未提交的修改，退出 <span title="追踪">**Tracking**</span>、丢弃曲线预览；关闭 <span title="标尺">**Scale**</span> 编辑器或退出其选择/编辑；其他工具按各自会话规则处理 |
| <span title="删除">**Delete**</span> | 删除；<span title="追踪">**Tracking**</span> 删除当前点；<span title="轨迹编辑">**Trajectory**</span> 删除曲线锚点；<span title="标尺">**Scale**</span> 删除选中点；<span title="视野">**Camera**</span> 删除选中关键帧/差值；普通编辑按当前 ID 和范围删除 |
| Ctrl + Z | 活跃编辑中的局部撤销或提交 <span title="历史">**History**</span>；文本焦点优先处理文字撤销；Boutlist 编辑使用独立单元格撤销 |
| Ctrl + Y | 活跃编辑中的局部重做或提交 <span title="历史">**History**</span>；文本焦点优先处理文字重做；Boutlist 编辑使用独立单元格重做 |
| Alt + C | 将已选目标改为类别列表中的下一种类别，循环切换，并按类别编辑的范围与确认规则提交 |
| M | <span title="编辑">**Edit**</span> 的任意子页中将活动 ID 填入 <span title="合并目标">**Merge target**</span>；已有 target 时追加至 source 集合 |
| N | <span title="编辑">**Edit**</span> 的任意子页中，从 <span title="合并来源">**Merge Source**</span> 移除已选中且当前帧存在的活动 ID；不执行合并 |
| Alt + L | 在主窗口和子窗口中按语言列表顺序切换界面语言 |
| Alt + T | 在主窗口和子窗口中切换浅色和深色主题；从跟随系统开始时先切到浅色 |
| Alt + 左键 | 画面内立即人工标记当前帧；保持会话、<span title="轨迹 ID">**Track ID**</span> 与模板，松开 Alt 不提交整段 |
| Alt + Shift + 左键 | 画面内选模板并转到 <span title="运动追踪">**Track Motion**</span>；之后手工 <span title="自动运行">**Run Auto**</span> |
| Ctrl + Alt（按住） | 已进入人工标记状态后，以鼠标位置连续指定，按 <span title="速度">**Speed**</span> 限速、<span title="追踪倒放">**Tracking Reverse**</span> 切帧；松开任一键暂停 |
| 仅按 Alt / Alt + Shift | 不因修饰键本身在画面外建立模板 |

快捷操作受焦点和当前工具影响。主窗口按钮、复选框和非编辑下拉框不抢占上述 Space 控制，点击空白区域将焦点交回画面；文本输入框优先处理文字，表格保留选择与编辑行为，独立对话框保留其自身键盘行为。其他画布快捷键需先将焦点移出输入框；只读 <span title="后处理测试">**Postprocess Lab**</span> 会拦截修改用的 Enter / <span title="删除">**Delete**</span>。表格中 Ctrl + C 等按相应表格自身行为处理。Enter、右键、<span title="完成">**Finish**</span>、<span title="应用">**Apply**</span> 仅提交工作数据，不代替 <span title="保存">**Save**</span>；重新打开文件的既往 <span title="历史">**History**</span> 保持只读。

## A.3 数据字段

### A.3.1 位置来源

| 位置来源标记 | 含义 |
| --- | --- |
| `manual_point` | 人工指定的点生成位置 |
| `manual_box` | 模板取样、模板区域或偏移等人工确定的框 |
| `template_track` | 普通 <span title="自动">**Auto**</span> 接受的模板匹配位置 |
| `guided_track` | <span title="鼠标引导">**Mouse guided**</span> 接受的匹配位置 |
| `edge_assist` | <span title="边缘">**Edge**</span> 接受后的细化位置 |
| `yolo_assist` | YOLO 接受后的细化位置 |
| `curve_edit` | 已有位置经轨迹编辑、平滑、重绘、分配或变换修改 |
| `curve_fill` | 曲线工具补充的原本缺失帧位置 |

来源表示最终修改类别，不等于完整的所有处理步骤日志。多个 <span title="轨迹编辑">**Trajectory**</span> 模式均写为 `curve_edit`；如分析需要具体算法与参数，应另保留处理记录和编辑前数据。人工失败重试通过时也可能保留人工来源并附有匹配分数，不能仅凭一个字段反推所有交互过程。

### A.3.2 匹配与辅助字段

| 字段 | 含义与单位 |
| --- | --- |
| `frame` | 从 1 开始的实际解码顺序帧号 |
| `track_id`、`class` | 目标数字身份及类别 |
| `x / y / w / h` | 最终框中心及尺寸，源图像素 |
| `best_score` | 最佳模板匹配分数，保存为 0–1 数值，不是界面百分数字符串 |
| `second_score` | 竞争空间位置的分数 |
| `margin` | best_score − second_score |
| `template_frame` | 本次获胜模板的来源帧 |
| `recognition_x / recognition_y` | 应用 <span title="标记偏移">**Mark offset**</span> 前的识别特征中心 |
| `match_rotation_deg` | 相对模板基准的旋转角度（°） |
| `match_scale` | 相对模板基准的尺度倍率，1 表示不缩放 |
| `assist_confidence` | YOLO 辅助的检测置信度，不等同于模板 <span title="分数">**Score**</span> |

字段只在相应操作产生信息时有意义；人工重写会清除不再适用的匹配数据。最终 x/y 可能包含 <span title="标记偏移">**Mark offset**</span> 和 <span title="辅助">**Assist**</span> 调整，而 recognition_x/y 描述识别阶段的位置，二者不同不一定是错误。

已有数据的其他字段按编辑规则保留。<span title="追踪">**Tracking**</span> 的位置来源应优先查看 `position_source` 及 <span title="历史">**History**</span>，不能只用原有 `detected` 或 `confidence` 推断当前位置完全来自哪种算法。

### A.3.3 匹配与推理来源

<span title="匹配">**Match**</span> 还记录 manual_track_name、manual_binding_state、manual_binding_finalized、manual_binding_manual_only、manual_binding_position_source 和相应源身份。绑定来源与 <span title="追踪">**Tracking**</span> 的 position_source 不可互换解释。内部 `_...` 字段服务事务和缓存，不应直接作为分析指标。

<span title="推理">**Inference**</span> 的观测与估计必须结合 detected、插值/来源标识及参数快照解释。后处理 R 表示恢复事件，~ 表示估计位置。置信度、匹配 <span title="分数">**Score**</span>、<span title="优势">**Margin**</span>、审核状态是不同量，不能用单一阈值代替全部质量控制。

连续序号确保图片对应，并不保证物理拍摄时钟连续。帧差/FPS 给出标称帧时间；采用此模型做运动分析时，应在分析方法中说明。

### A.3.4 筛选测量与稳定记录身份

<span title="筛选">**Filter**</span> 表格中以 `@` 开头的列为测量或统计派生值，例如 @speed、@direction、@acceleration、@curvature；它们用于当前查询与预览，不作为新的原始标注字段写入 SQLite。其单位和计算条件由 Metrics… 决定，定义见 [<span title="筛选">**Filter**</span> 运动测量](02_界面与目标选择.md#2114-运动测量设置与定义)。

精确筛选编辑以自动行 `_review_uid` 或手工轨迹名称、对齐帧、采样点序号定位。ID 是对象身份；UID 是具体行身份，两者不可替代。同 ID 同帧的重复行仍是不同记录，只有实际命中的行被纳入精确作用域。导数、整体方向及曲折度的未定义值应作为缺少有效测量条件解释，不自动替换为零。

### A.3.5 标注保存与 Boutlist

SQLite 是正式标注格式，保存当前标注、元数据和可用的原始检测，审计与撤销状态取决于保存模式。保存时按稳定的内部标识 `_review_uid` 定位工作行。CSV 导出公开列。`raw_track_id` 保留上游身份，`track_id` 表示当前身份。`raw_det_index` 联同 raw 帧号定位原始检测。人工新增和插值的 raw 关联留空。绑定对齐改变最终 `frame` 时，`raw_frame` 保留原始观测帧。`source_annotation_path` 保留标注来源。

不同 raw 来源的工程不能直接追加到同一库，否则 raw 行索引可能误指另一段检测。另存新工程不能覆盖另一份已有项目；当前文件 <span title="保存">**Save**</span> 可正常更新。无可核验 raw 身份的旧 CSV 追加可保留 `legacy_raw_det_index` / `legacy_raw_frame` 供核对，但不建立与当前 raw 的关联。

CSV 固定使用精简导出，首行 JSON 和 `.metadata.json` 承载元数据。复杂对象导出为 JSON 文本，CSV 类型推断可能改变前导零或空字符串。需要精确类型或保留编辑历史时使用 SQLite。[保存标注](01_基础操作说明.md#15-保存标注与导出数据表)

用保存后的标注计算指标前，应核对时基、坐标空间、分析范围和有效观测。预处理和示例程序见 [输出数据分析指南](22_输出数据分析指南.md)。

### A.3.6 几何空间、时间和有效域

**registered_x_px / registered_y_px** 使用 <span title="视野">**Camera**</span> 稳定参考空间。**origin_relative_x_px / origin_relative_y_px** 以 <span title="原点">**Origin**</span> 为零点，单位是 <span title="标尺">**Scale**</span> 参考像素。第三版厘米合同以 <span title="原点">**Origin**</span> 为原点，方向沿标定轴。沿图像轴的模型中，图像 x 向右、y 向下。采用显式平面轴时，核对合同的轴和角度约定。沿尺分析输出带符号的一维位置和明确的基准。

摆放帧记录标尺或标记进行编辑的画面，各点击点保存自己的源观测帧及可用的 PTS。<span title="视野">**Camera**</span> 关键帧提供姿态观测，几何参考帧定位公共空间。
