# 16 片段清单、核验与同步

[返回总目录](00_操作手册.md)

## 16.1 用途与一行记录的范围

Boutlist 是普通 CSV 表，每行组织一个需要审阅的 bout：视频、自动标注、手工轨迹及对齐/分析元数据。它便于逐条打开和回写简短信息，不保存全部逐帧框，也不替代标注 SQLite。参见[视频第 7 章第 01 讲 · 00:03](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=3s)。

从清单批量运行模型时，先核对选中行的视频、索引和区域路径。模型设置和执行进度见[第 3 章](03_Inference操作说明.md)。

同一视频可以有多个分析片段，但应使用明确 bout_id 和范围区分。回写前必须核对当前选中行，不能只凭视频文件名认定某一行就是目标。

## 16.2 文件制作规程

1. 使用支持 UTF-8 的表格工具或文本编辑器新建 CSV，第一行为列名。
2. 每行填写 bout 标识及实际存在的视频路径；逐帧标注和人工文件没有时可以留空。参见[视频第 7 章第 02 讲 · 00:37](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=37s)。
3. 已知的 <span title="开始">**Start**</span>、<span title="终点">**End**</span>、<span title="捕获帧">**Capture**</span> 和人工对齐信息按对应列填写。
4. 含逗号、引号或换行的文本使用标准 CSV 引号规则；不要手工按逗号切割记录。
5. 保存后，在 <span title="显示设置">**Display**</span> → <span title="Boutlist 字段">**Boutlist fields**</span> 配置列名映射，再 <span title="打开 Boutlist">**Open Boutlist**</span>。
6. 用一行试开并检查同步结果，确认后批量组织其他记录。

> **示例**　

```csv
bout_id,origin_video_file,annotation_file,analysis_start_frame,analysis_end_frame,capture_frame
trial01,E:/videos/clip01.MTS,E:/results/clip01_review.csv,100,1200,1185
trial02,E:/videos/clip02.MP4,,1,950,930
```

使用绝对路径最容易直接核对。使用相对路径时，需保持 Boutlist 和相关目录的位置关系。

相对路径优先按程序目录解析；该位置不存在时，再按 Boutlist 所在目录查找。启动终端的工作目录不参与解析。移动程序与数据时，应保持相应目录关系，并实际试开确认；另一台计算机的盘符路径不能直接作为通用路径。

## 16.3 Boutlist 字段映射设置

<span title="显示设置">**Display**</span> → <span title="Boutlist 字段">**Boutlist fields**</span> 仅保留两个编辑入口、启用数量摘要及公共控件。<span title="编辑同步字段">**Edit sync fields**</span> 打开较窄的纵向滚动表格，四列为内部字段、启用/同步、<span title="列名及说明">**Boutlist Tip**</span>；<span title="编辑核验内容">**Edit review fields**</span> 打开较宽的核验定义表。<span title="每次保存前核验审阅状态">**Verify review status before saving**</span> 总开关仍在主界面。参见[视频第 7 章第 04 讲 · 04:32](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=272s)。

- 按列名精确匹配，包括大小写；输入值两端空白会被去除。
- 取消“<span title="启用/同步">**Enabled/Sync**</span>”或删除行，可停用该字段的读取和回写，不删除 CSV 已有列或数值。停用会保留列名及说明；启用行必须填写列名，否则保存时提示修正。
- 两个启用字段不能指向同一个非空列名。<span title="添加">**Add**</span>／<span title="删除">**Delete**</span> 增删行，Up／Down 移动当前行。新增内部字段须对应已有标注元数据键，不会凭名称计算新值。
- 两个窗口各自的 <span title="保存设置">**Save settings**</span> 只保存并启用本窗口定义，不应用或校验另一个窗口的草稿。关闭任一窗口会放弃未保存修改，恢复为该窗口上次保存的定义。<span title="显示设置">**Display**</span> 最底部选择 <span title="全部">**All**</span> 或 <span title="Boutlist 字段">**Boutlist fields**</span> 保存时，同时保存两张表及外部公共控件。同步定义写入 `boutlist_sync/`，核验定义仍写入 `verify_types/`。
- 未保存时打开或回写 Boutlist，继续使用上一次保存的映射。恢复为已保存值后，未保存提示自动消失。
- 改映射不会直接重命名或重写 CSV 列。
- <span title="打开 Boutlist">**Open Boutlist**</span> 选择窗口按 CSV 原始列名和原始列顺序显示，包括未映射的自定义列；内部规范字段只用于读取和回写，不额外显示一份。`setting.ini` 中的 `column_widths` 仅控制列宽，不控制列顺序。
- 更改后应重新打开当前 Boutlist 记录，避免沿用旧映射选行时的快照。
- 直接打开标注文件时，元数据查找沿用已选 Boutlist；未选记录时使用当前配置的 Boutlist 路径，不沿用启动时的旧默认路径。

> **示例**　如果视频路径、分析开始帧和捕获帧这三个字段在表格中的列名分别为 `Video`、`Start`、`Capture`，将它们分别填入 origin_video_file、analysis_start_frame、capture_frame 对应的文本框，则程序会将其理解为视频路径、分析开始帧和捕获帧，选择窗口显示实际列名，并在回写时只更新映射的新列而不会补出旧列；程序内部使用的变量名称和输出标注 SQLite 的规范字段名不改变。

## 16.4 可映射字段

### 16.4.1 标识与来源

| 项目 | 含义 |
| --- | --- |
| bout_id | 片段标识，建议稳定且可区分 |
| trial_id | 实验/试次标识 |
| phase | 阶段信息 |
| origin_video_file | <span title="视频文件">**Video files**</span> |
| annotation_file | 自动或审阅标注 SQLite。已有 Boutlist 可继续使用旧列名 `detection_file` 或 `detection_csv`。 |
| manual_track_file | 手工轨迹文件 |
| trk_file | Tracker 工程来源 |

### 16.4.2 分析范围与主体

| 项目 | 含义 |
| --- | --- |
| analysis_start_frame / analysis_end_frame | 包含两端的视频分析范围 |
| capture_frame | 成功捕获参考帧 |
| nest_x_px / nest_y_px | 巢门口像素坐标摘要，与程序的 <span title="蜂巢">**Hive**</span> 信息对应 |
| hive_reference_frame | <span title="蜂巢">**Hive**</span> 标记的观测帧 |
| scale_px_per_cm | 简短的代表性 px/cm |
| victim_id_at_capture / captor_id_at_capture | 被捕蜜蜂与得手胡蜂的已核对身份 |
| left_censored | 真实互动起点早于可用分析画面 |
| verified_capture_pair | 捕获主体轨迹已核验 |
| verified_exposed_bees | 低位和外围蜜蜂已核验 |
| verified_other_hornets | 其他胡蜂及同类干扰已核验 |
| review_notes | 审阅备注 |
| camera_motion | <span title="视野">**Camera**</span> 相关摘要标志，不能代替完整锚点观测 |

### 16.4.3 手工轨迹对齐与视频属性

| 项目 | 含义 |
| --- | --- |
| trk_capture_frame | Tracker 时间轴中的对应参考帧 |
| trk_align_first_frame / trk_align_last_frame | 使用的 Tracker 帧范围 |
| trk_reverse | 是否来自倒放人工标注 |
| trk_fps | 人工标注视频帧率 |
| frame_offset | 额外视频帧偏移 |
| x_offset / y_offset | 人工点在原图中的位置偏移 |
| fps | 视频帧率摘要 |
| resolution_width / resolution_height | 分辨率字段 |
| video_width / video_height | 视频宽高字段 |

字段存在不代表已填写且有效。帧号和身份应为合理整数；布尔项目使用一致、可识别的表示；文件路径必须能够访问。不要把 Excel 的自动日期转换、科学计数法或浮点显示当作 ID 的真实值。

## 16.5 打开与同步规程

| 界面控件 | 操作与检查 |
| --- | --- |
| **Update boutlist?（更新 Boutlist？）** | 查看拟更新行及各字段的新旧值。拒绝同步不会撤销刚完成的标注保存。 |

### 16.5.1 读取

<span title="打开 Boutlist">**Open Boutlist**</span> → 选择记录 → 核对 <span title="文件">**File**</span> 中实际路径 → 检查 <span title="标记">**Markers**</span> 和 <span title="匹配">**Match**</span> 参数 → 播放关键帧。字段映射只改变列名对应，不会修正错误视频配对或错误帧号。

### 16.5.2 回写

1. 在 <span title="标记">**Markers**</span> 或 <span title="匹配">**Match**</span> 修改相关信息并确认。
2. 执行 <span title="同步到">**Sync to**</span>，或在程序提示回写时核对差异。
3. 在“更新 Boutlist?”中滚动核对 CSV 路径、行号和发生变化的列，再选“<span title="更新">**Update**</span>”或“<span title="取消">**Cancel**</span>”。
4. 完成后重新读取这一行验证。

<span title="同步自">**Sync from**</span> 会把表中内容重新带入对应元数据。若当前会话有更准确的新值，应先判断是否需要覆盖。取消回写不意味着撤销已经保存到标注 SQLite 的结果。

未启用的审阅检查项、未填写 Boutlist 列映射的检查项以及实际 Boutlist 中没有对应列的检查项，不参与回写差异检查，也不自动为其增加列。结果文件中已有审阅状态仍保留。

打开标注时，缺失的项目元数据可从 Boutlist 读作初始值，包括标记、标尺、事件、锚点和 <span title="匹配">**Match**</span> 对齐。初始值不会产生未保存项。两边均有值且不一致时，可在 <span title="元数据冲突">**Metadata conflict**</span> 中选择来源。手动执行 <span title="同步自">**Sync from**</span> 或在冲突窗口采用不同值属于编辑，会写入 <span title="历史">**History**</span>。

读取冲突、<span title="同步自">**Sync from**</span> 和 <span title="同步到">**Sync to**</span> 共用数值比较：普通浮点数允许保存舍入误差（相对容差 `1e-7`、绝对容差 `5e-7`）；JSON 内浮点使用相对 `1e-7`、绝对 `1e-12`，JSON 键顺序不影响一致性。帧号、身份等整数仍精确比较；缺失或停用的映射不会在同步时清除现有值。精度差异一致时保留标注文件原有精度，不提示覆盖，也不为此重写 Boutlist。

`scale_px_per_cm` 只代表固定比例或完整标定的近似平均摘要。标注已含标定线、局部场或矩阵模型时，Boutlist 的简单比例不会触发替换完整标定的提示，<span title="同步自">**Sync from**</span> 也不把它变成固定比例。

Boutlist 配置并提供有效完整 `scale_calibration` 时，可以与标注完整标定比较；真正不一致时再选择来源，默认保留标注。只有固定单值标尺时，选择新比例会同时更新比例和对应单值标定。

在 <span title="显示设置 → Boutlist 字段">**Display → Boutlist fields**</span> 为 `scale_px_per_cm` 启用 <span title="同步">**Sync**</span> 即可回写标尺摘要。只有需要在 CSV 中存储具体标尺和模型时，再单独启用 `scale_calibration`。SQLite 始终保存完整标定。

### 16.5.3 窗口与当前行定位

<span title="选择 Bout">**Select bout**</span> 使用独立的非模态窗口，可通过任务栏选择，并使用系统的最小化、最大化及关闭按钮。保持表格打开时，可以在主窗口播放、拖动进度条和核对标注。

当前打开的 Bout 行用浅黄色标记。单击行号选中对应行，双击列名排序。

再次按下 <span title="打开 Boutlist">**Open Boutlist**</span> 会激活现有窗口；能够可靠识别当前 Bout 时，当前行自动居中并选中。表格排序不会改变源文件行顺序，也不会改变当前行身份。

底部按钮从左到右为 <span title="编辑">**Edit**</span>、↶、↷、<span title="浏览">**Browse**</span>、<span title="打开">**Open**</span>。选中行并双击或按 <span title="打开">**Open**</span> 按钮将切换到主窗口并打开当前选中行对应的 Bout。选定的已经是当前打开的 Bout 时，不重新加载文件，仅切换到主窗口。非编辑状态下双击单元格也可打开该行。

首次打开该 Boutlist 后，在本次程序运行期间持续检查文件变动；关闭或隐藏 <span title="选择 Bout">**Select bout**</span> 不暂停该文件的检查，重新打开时保留变更标色。主窗口同步 Boutlist 后，相应单元格使用系统强调色；外部程序修改的单元格使用红褐色。刷新时按源行身份重新定位当前打开的 Bout，保留选中和高亮；文件排序或其他行的修改不改变该身份。身份不再能唯一确定时不猜测其他行。单元格正在编辑时暂缓外部刷新，避免覆盖尚未提交的输入。

从 <span title="文件">**File**</span> 打开其他标注文件会解除当前项目与上一个打开行的关联。如需继续操作原来一行，请回到 <span title="选择 Bout">**Select bout**</span> 选中该行并点击 <span title="打开">**Open**</span>。自动匹配使用标注文件路径。

### 16.5.4 单元格编辑规程

1. 打开 <span title="选择 Bout">**Select bout**</span>，核对正在编辑的 Boutlist 文件和记录。
2. 按 <span title="编辑">**Edit**</span>。按钮保持按下状态，表格进入可编辑状态。
3. 双击目标单元格，修改文字；文件路径也可通过 <span title="浏览">**Browse**</span> 按钮选择。编辑状态下双击不会打开该 Bout。
4. 点击其他单元格、切回主窗口或按 Enter，提交当前输入。内容与原始文本完全相同时不写文件、不增加撤销记录。Esc 放弃编辑器中尚未提交的输入。
5. 核对修改后的单元格。与本次程序运行中该文件编辑基准不同的单元格以系统强调色文字显示，选中时仍保留该颜色。
6. 需要继续核对时保持窗口打开。完成编辑后再次按 <span title="编辑">**Edit**</span> 退出编辑状态；正在输入的内容先提交。

提交会立即写回原 Boutlist，不需要按主窗口 <span title="保存设置">**Save settings**</span> 或保存标注 SQLite。直接编辑保留输入的原始文本，不执行数值格式化或列名转换；其他单元格的文字、前导零和 JSON 文本保持不变。文件写入失败或检测到外部冲突时显示错误，不产生成功的撤销记录。

<span title="浏览">**Browse**</span> 按钮用于通过可视化选定文件而实现路径的便捷准确录入，支持绝对和相对路径，相对路径优先按程序目录解析，该处不存在时再按 Boutlist 所在目录查找，与打开记录时使用同一规则。选择文件后优先写入相对于程序目录的路径；跨盘符或无法表示为相对路径时写入绝对路径。当前单元格内容为有效路径时将其作为起始位置，否则使用 Boutlist 所在目录作为起始位置。点击 <span title="浏览">**Browse**</span> 时，当前单元格中已修改的内容会先按离开单元格的规则提交；取消选择文件不会更新单元格内容，但也不会撤销点击 <span title="浏览">**Browse**</span> 前已提交的文字修改。所选路径与原文本完全相同时，不增加文件写入或撤销记录。文件选择期间发生外部修改时，仍执行原有的写入冲突检查。

> **示例**　将某行 review_notes 从空白改为 <span title="已核验捕获配对">**Capture pair checked**</span>，点击主窗口后该单元格已保存并以系统强调色显示。关闭 <span title="选择 Bout">**Select bout**</span> 不会丢失此修改。重新打开并开启 <span title="编辑">**Edit**</span> 后，按 ↶ 可恢复空白并写回文件；回到基准值后文字恢复正常颜色。

修改当前 Bout 的元数据单元格只更新 Boutlist 及当前行定位快照，不会覆盖主窗口已载入的 <span title="标记">**Markers**</span>、对齐或标定。需要读取新元数据时，执行对应的 <span title="同步自">**Sync from**</span>。<span title="打开">**Open**</span> 当前行不会重新加载文件。

### 16.5.5 单元格拖拽填充

1. 开启 <span title="编辑">**Edit**</span>，并单击要作为来源的单元格。
2. 将指针移到该单元格内，在右下角显示的控制点上按住左键。
3. 沿同一列上下拖动，或沿同一行左右拖动，核对预览框覆盖的目标单元格。
4. 松开后选择 <span title="复制填充">**Copy fill**</span> 或 <span title="填入序列">**Fill series**</span>；不选择则不执行填充。参见[视频第 7 章第 03 讲 · 03:16](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=196s)。
5. 检查填充内容。整次填充立即保存，并可用一次 ↶ 撤销或一次 ↷ 重做。

<span title="复制填充">**Copy fill**</span> 将来源单元格的原始文本复制到目标格，包括前导零、浮点格式、路径和 JSON 字符串。<span title="填入序列">**Fill series**</span> 对普通数字按步长 1 生成序列：向下或向右递增，向上或向左递减，保留来源的前导零宽度和小数位数。其他文本按复制处理，不推断日期、文件名编号或公式规律。

> **示例｜编号递增**　从内容为 `003` 的单元格向下拖动两格，选择 <span title="填入序列">**Fill series**</span>，目标格分别写入 `004`、`005`；向上拖动则依次为 `002`、`001`。从 `1.50` 向右填充两格时，结果为 `2.50`、`3.50`。需要所有格均为 `003` 时选择 <span title="复制填充">**Copy fill**</span>。

当前填充使用单个来源单元格，沿行或列执行，来源本身不变。表格排序后仍按源文件行身份写入。目标内容全部相同时不写文件、不产生撤销记录；写入失败或发生外部文件冲突时不提交部分填充，也不移动撤销记录。一次成功填充只写入一次文件，并作为一项独立 Boutlist 撤销记录，不进入主窗口 <span title="历史">**History**</span>。

### 16.5.6 独立撤销与文件冲突

底部 ↶／↷ 分别表示 <span title="撤销">**Undo**</span>／<span title="重做">**Redo**</span>。只有 <span title="编辑">**Edit**</span> 开启且对应记录可用时按钮才启用；Ctrl + Z／Ctrl + Y 使用相同规则。正在编辑文字时，快捷键先作用于输入文字。

每个 Boutlist 文件分别保存轻量单元格记录，关闭窗口或切换 Bout 不清除；切换 Boutlist 文件时使用该文件自己的记录。退出程序后不恢复可执行撤销栈。撤销后提交新修改会清除该文件原有的重做分支。

写入前检查磁盘内容，防止依据过期行号覆盖其他程序的修改。窗口空闲时会自动读取外部变更；有未完成单元格输入时暂缓刷新。出现冲突提示后，应先结束当前输入并核对刷新后的内容，也可重新打开 <span title="选择 Bout">**Select bout**</span> 主动刷新。读取外部变更会清除过期撤销记录。撤销、重做写入失败时，记录保持原位置，不跳过失败操作。

## 16.6 写入边界与文本保留

回写只更新相应映射字段，其他列和未修改单元格的文本保持原样，例如标识 `001` 和自定义列 `1.2300` 不应因为更新 <span title="捕获帧">**Capture**</span> 而被整体重新格式化。

完整 `scale_calibration` JSON 始终写入输出标注 SQLite。<span title="Boutlist 字段">**Boutlist fields**</span> 中可独立指定 `scale_px_per_cm` 与 `scale_calibration` 列名，二者可以同时启用。另可启用 `info_points`、`info_events` 和 `camera_anchor_keyframes` JSON 列。在 <span title="编辑同步字段">**Edit sync fields**</span> 中取消“<span title="启用/同步">**Enabled/Sync**</span>”并保存，该项停止读写，但保留列名及说明。默认行顺序按 Boutlist 的身份、视频信息、分析范围、位置、数据来源、对齐和备注排列；已保存的自定义顺序及映射优先。<span title="标记">**Markers**</span> JSON 与单独标量字段并存时，非空的单独标量字段优先。加载标注 SQLite 时，元数据冲突仍通过原有对话框选择来源。

核验字段通过 <span title="Boutlist 字段">**Boutlist fields**</span> → <span title="编辑核验内容">**Edit review fields**</span> 配置。<span title="启用">**Enabled**</span> 让问题出现在 <span title="核验">**Verify**</span> 中；<span title="同步">**Sync**</span> 须先指定 Boutlist 列名。答案保存在对应的 Boutlist 行。窗口内的 <span title="保存设置">**Save settings**</span> 只启用并保存核验定义，不保存同步字段草稿或外部的保存前核验总开关。

<span title="事件">**Events**</span>、逐帧位置、模板图像和全部 <span title="历史">**History**</span> 不在此表逐项保存。多人或多个实例同时修改同一个 CSV 时，应避免互相覆盖同一记录，并以写入前差异核对为准。

## 16.7 自动打开对应文件

<span title="Boutlist 字段">**Boutlist fields**</span> 中的 <span title="自动打开对应文件">**Auto open corresponding file**</span> 控制双向关联：打开视频时查找对应标注文件；打开标注文件时查找对应视频。视频查找使用标注来源字段、info_video 中的来源信息、检测 sidecar 和已保存 Boutlist 字段映射；有效来源路径优先。没有有效路径时，按来源文件名或去掉检测结果后缀后的同名视频查找。

查找限定在标注目录、其父目录、项目目录和上次视频目录，不递归扫描整个磁盘。只有一个候选时自动打开；多个候选时弹窗选择，取消不切换视频。没有找到时保留当前状态并在状态栏提示。自动打开视频不会再次打开标注，从而避免循环或替换刚载入的标注。

该选项关闭时，打开标注不自动切换视频。向当前审阅追加另一份标注仍要求来源属于同一视频，不根据追加文件自动切换视频。

## 16.8 典型检查

- 打开错误视频：检查映射列、当前行和路径，不先调整标注坐标。
- 某项未读入：检查映射是否空白、拼写大小写、列是否存在、值是否有效。
- 更换映射后不能直接回写：重新选择 Boutlist 记录建立新映射下的行快照。
- 回写后出现新列：确认映射填写的是原有列名，而不是另一个相似名称。
- 需要精确空间分析：读取标注 SQLite 的完整标定，不能只用 Boutlist 的平均比例。

## 16.9 核验队列与定位

<span title="核验列表">**Review queue**</span> 在窗口右侧显示待核验的帧段。拖动面板边缘可调整宽度，也可将面板浮动或关闭。选择 <span title="打开 Boutlist">**Open Boutlist**</span> 旁的菜单，单击 <span title="打开核验队列">**Open Review queue**</span>。参见[视频第 7 章第 05 讲 · 05:27](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=327s)。

顶部表格列出 <span title="片段 ID、帧数、类型、原因、状态、阶段、ID 列表、标注文件、视频文件">**Bout ID、Frames、Kind、Reason、Status、Phase、IDs、Annotation file、Video file**</span>。已打开的条目与 Select Bout 一样整行呈浅黄色。单击只选中行，双击才加载文件、跳到起始帧、选中相关 ID、设置 <span title="范围">**Range**</span>，并关闭 <span title="全部 ID">**All IDs**</span>／<span title="全部帧">**All frames**</span>。窄窗口中可横向滚动或悬停查看完整内容。表格下方显示已打开条目的详情，可拖动分隔线调整高度。

界面的按钮、标题、列名、内置状态和阶段统一使用 <span title="显示设置">**Display**</span> → <span title="其他">**Others**</span> → <span title="语言">**Language**</span> 的语言，切换后立即生效，不重新打开文件；保存 <span title="其他">**Others**</span> 或 <span title="全部">**All**</span> 后供下次启动使用，默认英文。条目中用户填写的类型与原因保留原文。CSV 中 `status` 仍用稳定的内部值 `pending`、`normal`、`corrected`，界面依次显示 <span title="待核验">**Pending**</span>、<span title="正常">**Normal**</span>、<span title="固定">**Fixed**</span>。

- <span title="上一项 / 下一项">**Prev / Next**</span> 直接打开上一条或下一条可用条目。也可双击表格中的条目。
- <span title="开始 / 终点">**Start / End**</span>：跳到当前片段起止帧。播放和逐帧仍使用 Reviewer 原有控件。
- <span title="正常 / 固定 / 待核验">**Normal / Fixed / Pending**</span> 将已打开条目的状态写回队列 CSV，保留当前条目和帧位。标记 <span title="固定">**Fixed**</span> 前须先保存标注修改。
- 切换标注文件时保留原来的保存提示；取消切换后，表格仍选中原条目。

队列 CSV 字段、启动参数与 Python 调用见[第 21 章](21_Python接口与MCP.md)第 21.13 节。

![Fig 16-1](../figures/Fig_16-1_guide-queue-status.png)\
*Fig 16-1 右侧队列记录核验结论。更改状态前先保存当前标注。*

## 16.10 核验与保存核验

<span title="显示设置">**Display**</span> → <span title="其他">**Others**</span> 的 <span title="保存">**Save**</span> 行中的 <span title="核验">**Verify**</span> 按钮，以及 <span title="保存">**Save**</span> / <span title="另存为">**Save as**</span> 前的核验窗口，用于记录当前 bout 的人工核验结果。下拉框的 <span title="未核验">**Not reviewed**</span> 保存为空；`1` 表示通过，`0` 表示待处理，二者都表示已经检查。文本框可自由填写。复选框只有勾选／未勾选两态，不能区分“<span title="未核验">**Not reviewed**</span>”和“未通过”，因此需要空白状态的项目应使用下拉框。

在核验窗口中按 <span title="确认核验">**Confirm review**</span>，答案立即写入当前 Boutlist 行。保存前弹出的核验窗口在结果文件保存成功后登记答案。可编辑的字段需启用 <span title="同步">**Sync**</span> 并映射到已有列。<span title="跳过核验">**Skip review**</span> 继续保存，<span title="后退">**Back**</span> 取消保存。核验答案保存在 Boutlist 对应行，核验队列状态保存在队列 CSV。参见[视频第 4 章第 32 讲 · 1:31:00](https://www.youtube.com/watch?v=okAY-_67r7o&t=5460s)。

<span title="显示设置">**Display**</span> → <span title="Boutlist 字段">**Boutlist fields**</span> 的 <span title="每次保存前核验审阅状态">**Verify review status before saving**</span> 控制每次 <span title="保存">**Save**</span>／<span title="另存为">**Save as**</span> 是否弹出一次核验窗口。关闭文件时选择保存，仍使用同一流程。关闭总开关不改写已有核验状态，仍可通过 <span title="核验">**Verify**</span> 按钮手动打开窗口。

总开关下方的定义表属于设置，不是当前 bout 的核验结果。通过 <span title="保存设置">**Save settings**</span> 的 <span title="Boutlist 字段">**Boutlist fields**</span> 或 <span title="全部">**All**</span> 范围保存并激活草稿。问题及下拉选项是用户内容，不随界面语言翻译。

| 列 | 填写与行为 |
| --- | --- |
| <span title="内部字段">**Internal field**</span> | 稳定内部字段，字母开头，可含数字和下划线；不得重复或占用既有 <span title="标记">**Markers**</span> 字段 |
| <span title="启用">**Enabled**</span> | 是否在核验窗口显示；停用后不同步，保留已有结果 |
| <span title="核验问题">**Question**</span> | 显示给核验者的问题，可填写中文；按输入原样显示 |
| <span title="片段列表字段">**Boutlist field**</span> | Boutlist 中对应的实际列名；留空时 <span title="同步">**Sync**</span> 灰显，不读写该列 |
| <span title="同步">**Sync**</span> | 标注保存成功后，登记本次 <span title="确认核验">**Confirm review**</span> 的结果；要求启用、映射非空且实际存在对应列 |
| <span title="输入类型">**Input type**</span> | `dropdown`：下拉框，可留空；`text`：文本；`checkbox`：两态复选框，无空白状态 |
| <span title="选项">**Choices**</span> (a\|b\|c) | **只用于 dropdown**。用半角竖线 `\|` 分隔保存值，如 `1\|0` 或 `pass\|fail`；值直接保存，不使用 JSON，也不使用“值:说明”语法。未核验选项自动加入，不要手填空项 |
| <span title="说明">**Tip**</span> | 这项核验的完整检查要求，鼠标悬停时显示；按输入原样保存和显示 |
| <span title="选项显示文字">**Choice labels**</span> | 可选的选项显示文字，用半角竖线分隔，与 <span title="选项">**Choices**</span> 的值逐一对应，例如保存 `1\|0`，显示 `通过\|待处理`；留空则显示保存值。数量不一致或含空项时不能保存 |
| <span title="空白项文字">**Blank label**</span> | 空白值的显示文字，例如“<span title="未核验">**Not reviewed**</span>”；留空则使用界面语言对应的 <span title="未核验">**Not reviewed**</span> |

新增核验项或切换输入类型为 dropdown 时，空的 <span title="选项">**Choices**</span> 会自动填入 `1|0`；需要其他保存值时再修改。下拉选项不得为空、重复或含空段，例如 `1||0` 不合法；保存设置时会提示且保留已有有效配置。选择 text 或 checkbox 会清空并禁用 <span title="选项">**Choices**</span>、<span title="选项显示文字">**Choice labels**</span> 和 <span title="空白项文字">**Blank label**</span>。<span title="核验问题">**Question**</span> 列可手动拖动表头边界调整宽度；输入类型下拉框只显示一份文字。

删除或停用定义不清除结果中已有值；改变内部字段不会迁移旧字段。未映射或缺失的列，也不能通过 <span title="标记">**Markers**</span> JSON 间接更新。

### 16.10.1 核验内容

三个平台模板默认示例包含以下四项，可根据实际数据质量目标需要来更改和设置，QC 项的选项为 `1|0`：

| 字段 | 输入 | 核验含义 |
| --- | --- | --- |
| `response_qc_pass` | 下拉框 `1` 通过、`0` 待处理，空白未核验 | 刺激段开始后检查前2秒，包括程序计数为零的 trial（计数为0也需排除漏计）；无漏计或重复计数，每个计入响应的下移属于同一只蜂。<span title="基线">**Baseline**</span> 检查实际纳入分析的完整基线窗口，区分真实下移与 ID 误换造成的位移假象 |
| `spatial_qc_pass` | 下拉框 `1`、`0` 或空白 | 刺激段开始后检查前6秒，提前接触或录像提前结束时看到实际终点；<span title="基线">**Baseline**</span> 检查实际基线窗口。蜂框数量与位置应足以进行群体深度、分散和邻近关系分析；仅当蜂框数量和位置正确时，单纯ID标签交换不影响本项空间核验通过；但这不代表响应身份核验也通过 |
| `reviewer` | text，如 `WTY` | 本次实际核验人的姓名或固定缩写；软件记住最近填写者，换人时修改 |
| `review_date` | text，`YYYY-MM-DD` | 默认当天，可改成实际核验日期 |

QC 任一项选择 `1` 或 `0` 后，确认时会检查已启用的核验人不为空、日期为真实有效的 `YYYY-MM-DD`。未核验保持空白；不要用 `0` 代替未核验。若改用 checkbox，未勾选就是明确的否定值，无法留空，建议这两个 QC 字段保留 dropdown。

![Fig 16-2](../figures/Fig_16-2_guide-review-fields.png)\
*Fig 16-2 提交核验前逐项检查四个状态、核验人和日期。*

## 16.11 同步和验收

<span title="Sync: From / 至">**Sync: From / To**</span> 从当前 Boutlist 行读取或向该行写回。先在 <span title="显示设置">**Display**</span> → <span title="Boutlist 字段">**Boutlist fields**</span> → <span title="编辑同步字段">**Edit sync fields**</span> 中添加或启用对应映射。自定义标记以 <span title="内部字段">**Internal field**</span> 作为映射键，坐标列可存坐标与摆放帧或引用。<span title="蜂巢">**Hive**</span> 也支持既有 nest 坐标列和摆放帧列。同步时会列出缺少映射、缺列或内容无效的标记，其余可同步的值仍可更新。保存后重新载入，核对标记和事件。

<span title="标记">**Markers**</span> 的 Boutlist 同步只处理已映射且实际存在的字段，未提供的列不会清除当前身份、核验或 <span title="视野">**Camera**</span> 状态。数值保存精度差异不作为冲突；已有完整 <span title="标尺">**Scale**</span> 标定不会被简单 `scale_px_per_cm` 摘要替换。完整标定的编辑及复核见 [标尺](13_Scale操作说明.md)，字段和比较规则见 [Boutlist](16_Boutlist与核验.md#165-打开与同步规程)。

先重新打开 SQLite 核对标注，再检查清单同一行的字段，最后查看队列中的结论。三者分别记录标注、项目进度和核验状态。示例中核验字段的 0 表示待处理，空值表示尚未核验。

![Fig 16-3](../figures/Fig_16-3_guide-review-boutlist.png)\
*Fig 16-3 重新查看清单当前行，核对标注路径和回填字段。*
