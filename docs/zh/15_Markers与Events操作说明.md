# 15 标记与事件

[返回总目录](00_操作手册.md)

## 15.1 记录目的与存储

<span title="编辑 → 标记">**Edit → Markers**</span> 记录一段视频中纳入分析的帧范围、捕获参考帧、关键个体身份、空间参考点和审阅备注。对同一片段复核时，可以直接回到关键画面，确认选定的个体和位置，并了解哪些帧纳入分析以及存在哪些不确定性。<span title="事件">**Events**</span> 则记录有起止帧的行为或质量问题，例如同类干扰和严重模糊。实验判断由审阅人员根据视频作出，程序负责记录、定位和显示。

例如，标尺的原点在整个片段中作为固定参照，适合保存为一个 <span title="标记">**Marker**</span>。同一个体可能多次进入某个区域，每次进入可记录为一个点事件，从进入到离开可记录为一个区间事件。两类记录都可以关联帧号、ID 和备注。

SQLite 和 CSV 的标注元数据均以 `info_points` 保存标记定义、值、坐标摆放帧和引用，以 `info_events` 保存事件区间，以 `scale_calibration` 保存完整的标尺标定。标记值可按字段映射同步到 Boutlist。事件区间保存在标注文件中，<span title="同步">**Sync**</span> → To 不会将它们逐项展开为 Boutlist 列。

## 15.2 设置与定位

表格每列对应一个标记，<span title="值">**Value**</span> 显示记录值，<span title="符号">**Symbol**</span> 显示对应符号或样式。单击表头或 <span title="符号">**Symbol**</span> 格跳到已记录的帧或坐标、选中对应框 ID，或打开文本编辑。双击值可直接输入。在编辑窗口点 <span title="清空">**Clear**</span> 或留空后确认，都可清除记录值。滚轮横向浏览各列，双击任一列分隔线可将所有列调整为合适宽度。

| 类型 | 使用 <span title="设置">**Set**</span> | 手动输入 |
| --- | --- | --- |
| <span title="帧数">**Frame**</span> | 确认将当前帧写入标记 | 大于零的帧号 |
| <span title="坐标">**Coordinate**</span> | 在视频或扩展画布点选位置，再点 <span title="应用">**Apply**</span> | `x, y (Frame=n)`、`x, y, n` 或坐标引用。省略帧号时使用当前帧 |
| <span title="框 ID">**Box ID**</span> | 在画面点选对象框，再点 <span title="应用">**Apply**</span> | 整数框 ID |
| <span title="文本">**Text**</span> | 打开文本编辑窗口 | 自由文本 |

选中值格，点 <span title="设置">**Set**</span>，再到画布上点选坐标或框。如果已经选中一个框 ID，<span title="设置">**Set**</span> 会用它作为初始候选。按钮以按下状态显示 <span title="应用">**Apply**</span>，表格显示候选值。坐标可放在原视频画面以外，设置 <span title="原点">**Origin**</span> 时坐标轴预览随鼠标移动，点选后固定。点击主窗口中画布和 <span title="标记">**Markers**</span> 以外的空白处可清空候选值。点选框 ID 时，点击画布中的无框处也可清空候选值。按 Esc 放弃点选。设置帧或点 <span title="应用">**Apply**</span> 后，在确认窗口点 <span title="是">**Yes**</span> 提交候选值，点 <span title="清空">**Clear**</span> 清除已保存值。已提交的修改或清除可在 <span title="历史">**History**</span> 中撤销。若有已启用的 Boutlist 映射，程序会在相应字段值不同时询问是否同步；拒绝同步仍保留标注内的修改。

进度条上的 `【`、`】` 和 `↑` 可跳转到分析边界和捕获帧。在这些帧上，帧标记和同帧事件都按 <span title="事件">**Events**</span> 的 HUD 样式显示。播放预览和启用 HUD 的演示导出使用相同的标签规则。

打开 <span title="编辑 → 标记">**Edit → Markers**</span> 时，进度条下方显示 <span title="坐标">**Coordinate**</span> 的放置帧。自定义坐标使用各自的符号。<span title="原点">**Origin**</span> 使用与界面文字同色的 `十`。同帧重叠时优先显示 <span title="原点">**Origin**</span>。

| 界面控件 | 操作与检查 |
| --- | --- |
| <span title="标记类型">**Marker types**</span>、<span title="编辑标记">**Edit marker**</span> | 前者维护可用字段，后者编辑一条记录。调整后核对值、关联 ID 及定位帧。 |

## 15.3 标记字段类型

| <span title="标记">**Markers**</span> | <span title="内部字段">**Internal field**</span> | 记录含义 |
| --- | --- | --- |
| <span title="开始">**Start**</span> | `analysis_start_frame` | 当前分析区间内纳入分析的第一帧。能看到实际互动开始时，按研究判据选定起点。录像开头互动已经发生时，记录第一个可用的分析帧，并注明起点左删失。 |
| <span title="终点">**End**</span> | `analysis_end_frame` | 纳入分析的最后一帧，包含该帧。按研究目的选定，逐帧核对与 <span title="捕获帧">**Capture**</span> 的关系。未显式设置第一组 <span title="终点">**End**</span> 时，范围计算可使用 <span title="捕获帧">**Capture**</span>，若 <span title="捕获帧">**Capture**</span> 也为空则使用视频末尾。 |
| <span title="捕获帧">**Capture**</span> | `capture_frame` | 在成功捕获的连续过程中，得手胡蜂首次实际接触被捕蜜蜂、随后控制并带走它的帧。回看接触后的画面，区分成功捕获的初次接触与先前失败的接近或短暂接触。该帧也可用于 <span title="匹配">**Match**</span> 对齐手工轨迹。 |
| <span title="原点">**Origin**</span> | `origin` | <span title="坐标轴">**Axis**</span> 使用的坐标轴原点，记录原图坐标和摆放帧。可通过 <span title="设置">**Set**</span> 或手动输入修改位置。原点的类型定义固定，在画面中由坐标轴表示。 |
| +X、+Y | `x_positive`、`y_positive` | 两轴的正方向。保留名称、内部字段及输入类型，可编辑样式。 |
| <span title="蜂巢">**Hive**</span> | `hive` | 巢门口的位置标记。可在 <span title="类型">**Types**</span> 设置符号。 |
| <span title="得手胡蜂">**Captor**</span> | `captor_id_at_capture` | 成功捕获的胡蜂在 <span title="捕获帧">**Capture**</span> 帧所对应的框 ID。提交前沿前后轨迹确认得手个体身份，尤其注意同框胡蜂和 ID 互换。 |
| <span title="被捕蜜蜂">**Victim**</span> | `victim_id_at_capture` | 实际被捕蜜蜂在 <span title="捕获帧">**Capture**</span> 帧所对应的框 ID。核对接触、控制和带走的连续画面，确认选中的是同一只蜂。 |
| <span title="备注">**Notes**</span> | `review_notes` | 审阅备注。记录会影响分析或复核的事实，例如起点不可见、遮挡导致身份存疑、轨迹中断或画面质量异常。 |

<span title="原点">**Origin**</span> 是坐标轴的原点。目标、轨迹、网格和固定参考点共用这一坐标系。

坐标参考点可以独立放置在固定的场景特征上。位置值填写 `${origin}` 时，该点跟随 <span title="原点">**Origin**</span> 的位置和观测帧。

单击 <span title="方向">**Direction**</span> 类型的值格将其选中，点击 <span title="设置">**Set**</span> 后，在同一帧依次点击起点和终点。拾取时单元格高亮，画面左下角显示步骤。Esc 取消。可拖动任一端，或双击值格输入 `100, 200 -- 300, 200 (Frame=12)`，留空清除。表中显示从起点指向终点的角度及帧号，水平向右为 0°，逆时针为正。存储内容包括起点 `x, y`、终点 `direction_px` 和共同帧号。原图像素 y 仍向下增加。

+X 默认向右，+Y 默认向上。放置一轴后另一轴由它推导，表中显示相差 90° 的表达式。两个方向都手工指定时，各自保留观测。程序在标定平面上核对 +Y 是否相对 +X 逆时针转 90°，允许 0.5° 误差。清除任一轴即可自动推导。更改方向只绕 <span title="原点">**Origin**</span> 旋转坐标轴，移动 <span title="原点">**Origin**</span> 保留各向量。分析使用原始检测像素。

启用 <span title="视野">**Camera**</span> 运动补偿后，<span title="原点">**Origin**</span> 和其他参考点均通过各自的原始观测帧注册到项目统一的 <span title="视野">**Camera**</span> 参考空间。<span title="视野">**Camera**</span> 修改后应从原始观测重新注册，不能把某个参考点当作新的坐标原点。

如果项目配置了核验字段 `left_censored`，实际互动起点已完整观察时记为 false，画面开始时互动已在进行则记为 true。该判断依据逐帧观察，不能从首个检测框、进入方向或离画面边缘的距离推导。即使能看到互动起点，也应另行核对是否满足对未受干扰基线的定义。

### 15.3.1 字段、区间和样式

在 <span title="标记 → 类型">**Markers → Types**</span> 中可增删、停用和排序标记，编辑名称和 <span title="说明">**Tip**</span>。内部字段名以字母开头，可含数字和下划线，供坐标引用和 Boutlist 映射使用。<span title="原点">**Origin**</span> 的内部字段、名称、输入类型和样式固定，可调整顺序、<span title="启用">**Enabled**</span> 和 <span title="说明">**Tip**</span>。<span title="原点">**Origin**</span> 的坐标值在主表中设置。其余标记的 <span title="设置">**Set**</span> 和手工编辑方式取决于 <span title="输入类型">**Input type**</span>。改型时，原值保留，与新类型不兼容时值格显示为空。点 <span title="保存设置">**Save settings**</span> 将定义保存到 settings.ini。打开标注文件时会使用其中保存的定义。参见[视频第 6 章第 02 讲 · 01:05](https://www.youtube.com/watch?v=LINzExS79sU&t=65s)。

<span title="添加区间">**Add range**</span> 新建一对带编号的 <span title="帧数">**Frame**</span> 字段，例如 `analysis_start_frame_2` 与 `analysis_end_frame_2`。同编号两端均启用、类型为 <span title="帧数">**Frame**</span> 且填好帧号后，才构成新增区间。两个无后缀的字段组成第 1 对。后续按相同的 `_N` 后缀配对，N 为大于等于 2 且无前导零的整数。程序根据字段名中的 `start` 或 `end` 使用左括号或右括号。第 2 对在进度条显示为 `【2` 和 `2】`，区间数量无固定限制。删除其中一端会移除这对定义。<span title="仅目标段">**Target only**</span> 保存和演示导出的 <span title="从起点到终点">**From Start to End**</span> 使用各分析区间的并集，包含端点，跳过区间之间的空档。

在样式可配置的 <span title="坐标">**Coordinate**</span> 或 <span title="框 ID">**Box ID**</span> 行上点 <span title="样式">**Style**</span>，也可双击样式格。坐标符号在两个表格里使用设定的描边色和固定线宽。<span title="样式">**Style**</span> 里的描边宽度用于画布。

- <span title="坐标">**Coordinate**</span> 可设符号、大小、填充色、描边色和描边宽度。默认是黄色三角形、黑色描边。
- <span title="方向">**Direction**</span> 可设置起点样式、终点样式、尺寸、描边宽度、填充色和描边色。默认起点无符号，终点为箭头，黄色填充（`#ffe600`），黑色描边（`#000000`），宽度 2.0。在 <span title="显示设置">**Display**</span> → <span title="坐标轴">**Axis**</span> 勾选 <span title="常显 +X/+Y">**Show +X/+Y**</span>，离开标记页后仍显示已放置的轴向箭头。默认关闭。
- <span title="框 ID">**Box ID**</span> 可设对应框的描边颜色和 <span title="框线宽">**Box line**</span>。留空时分别沿用类别颜色和全局线宽。多个标记为同一 ID 指定样式时，使用 <span title="类型">**Types**</span> 中最靠前的已配置样式。

| 几何形状 | 可输入的单字符 |
| --- | --- |
| 三角形 | `▲` `▼` `◀` `▶`，或 `^` `v` `<` `>` |
| 实心圆、方形、菱形 | `●` `■` `◆`，或 `o` `s` `D` |
| 空心圆、方形、菱形 | `○` `□` `◇` |

其他字符或短文字也可填入 <span title="符号">**Symbol**</span>，例如 `+`、`×`、`★`、`H` 或 `巢口`。这些由系统字体绘制，实际可用字符取决于字体。分析边界和捕获帧的 `【`、`】` 和 `↑` 是进度条固定符号，也会显示在样式预览中。

### 15.3.2 设置原点、参考点与方向

1. 在 <span title="编辑 → 标记">**Edit → Markers**</span> 把 <span title="原点">**Origin**</span> 放到测量平面的固定点，在显示设置勾选 <span title="坐标轴">**Axis**</span>。若原点仍位于合法投影分支，即使在测量矩形外也可定义为 (0, 0)。
2. 在 <span title="类型">**Type**</span> 中添加一个坐标参考点，例如平台左端。在端点清晰的画面放置该点并确认。参见[视频第 6 章第 05 讲 · 09:08](https://www.youtube.com/watch?v=LINzExS79sU&t=548s)。
3. 再添加一个方向类型字段记录平台朝向，从左端 (100, 200) 拾取到右端 (300, 200)。自定义向量可作为方位基准，状态见 `direction_status`。要让整个测量坐标系沿平台方向，请将该向量放入 +X。
4. 移动 <span title="原点">**Origin**</span>，观察全局坐标的变化，再撤销。同一标定下，同帧两点间的距离应保持一致。

### 15.3.3 几何测量与数值标记

在 <span title="标记">**Markers**</span> → <span title="类型">**Types**</span> 添加一行，设置内部字段、名称与输入类型。回到标记表，选中值格后点 <span title="设置">**Set**</span>。每个字段保存一次观测，若需要同帧多组测量请建立不同字段。双击值格可修改原始值或清空。参见[视频第 6 章第 03 讲 · 04:19](https://www.youtube.com/watch?v=LINzExS79sU&t=259s)。

| 类型 | 操作与结果 |
| --- | --- |
| <span title="折线">**Polyline**</span> | 单击起点和终点，或按住左键拖出首段。继续单击可追加顶点。按 <span title="应用">**Apply**</span> 或右键完成，显示累计长度 |
| <span title="多边形">**Polygon**</span> | 沿边界依次放置至少三个不共线的点，按 <span title="应用">**Apply**</span> 或右键自动闭合。显示周长与面积。请使用不自交的边界 |
| <span title="夹角">**Angle**</span> | 按 A、B、C 的顺序点击，B 是顶点。也可先从 A 拖到 B，再点击 C。第三点落下即完成，显示 0° 到 180° |
| <span title="有向角">**Oriented angle**</span> | 相同操作。以射线 BA 为起始方向，转至 BC，逆时针为正，顺时针为负，取最短转角。交换 A 和 C 时方向反转 |
| <span title="数值">**Number**</span> | 双击类型表中的样式格设置单位。值格只输入有限数值，单位不参与自动换算 |
| <span title="枚举">**Choice**</span> | 双击样式格，每行填写一个选项。设置值时从下拉框选择 |
| <span title="时间戳">**Timestamp**</span> | 按 <span title="设置">**Set**</span> 记录电脑当前日期、时间和时区偏移。双击值格可手动编辑。悬停在 <span title="帧数">**Frame**</span> 值格或带帧号的备注格可查看视频时间，优先按 PTS 索引换算，缺少索引时按帧率估算。 |

已有折线、多边形、夹角和有向角可按 <span title="设置">**Set**</span> 回到标记帧，直接拖动顶点。折线和多边形也可单击空白处追加点。按 <span title="应用">**Apply**</span> 或右键保存，Esc 放弃本次更改。

<span title="备注">**Note**</span> 行默认显示可用的参考帧。单击跳到该帧，双击可修改帧号、填写逗号分隔的多个 ID 和备注。修改备注不会移动标记。

<span title="方向">**Direction**</span> 使用有顺序的两个端点，显示相对图像正右方向的角度，也可用左键拖出。举例来说，从 B 看去，A 在右边、C 在下面，普通夹角为 90°，有向角为 −90°。测量角度不会改变坐标轴。

几何标记在放置帧的 <span title="标记">**Markers**</span> 页面绘制。Esc 放弃未完成的绘制。双击值格可输入 `10,10; 16,18 (Frame=5)`。保存原图像素顶点和帧号，表内显示像素测量结果。悬停可查看顶点。已提交的二维标定可换算时，提示还列出厘米或平方厘米。换算以投影后的顶点连直线，局部比例尺变化明显的长边可多取几个点。角度始终在图像平面计算。

## 15.4 标准操作规程

1. **校正关键个体。** 先回看完整过程，核对得手胡蜂、被捕蜜蜂及相关个体的框和轨迹。修正漏标、重复和 ID 误换后，再记录角色 ID。
2. **确定分析范围和捕获帧。** 在对应画面依次选 <span title="开始">**Start**</span>、<span title="捕获帧">**Capture**</span>、<span title="终点">**End**</span> 的值，点 <span title="设置">**Set**</span> 并确认。<span title="捕获帧">**Capture**</span> 应逐帧核对，<span title="终点">**End**</span> 按实际纳入分析的画面设定。若分段分析，在 <span title="类型">**Types**</span> 中用 <span title="添加区间">**Add range**</span> 建立带相同编号的下一对 <span title="开始">**Start**</span> / <span title="终点">**End**</span>，再分别填写两个值。
3. **记录身份和空间参考。** 停在 <span title="捕获帧">**Capture**</span>，分别选 <span title="得手胡蜂">**Captor**</span>、<span title="被捕蜜蜂">**Victim**</span> 的值，点 <span title="设置">**Set**</span>、点正确的框，再点 <span title="应用">**Apply**</span> 并确认。选用可辨认背景参照的一帧设置 <span title="原点">**Origin**</span>。
4. **逐项回看。** 单击各列表头核对跳转、对象和位置。存在相机运动时，在相隔较远的帧检查坐标标记是否仍对准同一背景位置。需要重点复查时，优先检查两只关键个体的身份连贯性、低位或外围孤立蜜蜂的漏标和轨迹漂移，以及其他胡蜂是否存在和是否造成同类干扰。
5. **记录、同步和保存。** 在 <span title="备注">**Notes**</span> 填写影响解释的不确定性和异常。需要结构化核验时使用 <span title="显示设置">**Display**</span> → <span title="其他">**Others**</span> → <span title="保存">**Save**</span> 的 <span title="核验">**Verify**</span>。核对 Boutlist 行后使用 <span title="同步 → 至">**Sync → To**</span>，最终保存标注文件。保存模式和导出范围见[基础操作说明](01_基础操作说明.md)。

例如录像开始时胡蜂已在施压，<span title="开始">**Start**</span> 取第一个可用的分析帧，在 <span title="备注">**Notes**</span> 或启用的左删失字段记录实际起点不可见。之后仍按成功捕获的实际接触帧记录 <span title="捕获帧">**Capture**</span>。

## 15.5 事件类型

### 15.5.1 默认研究类型

以下为平台设置模板提供的默认类型，实际类型以 settings.ini 和 <span title="类型">**Types**</span> 设置表为准。

| 显示/存储类型 | 标注判据 | 不应据此标注的情况 |
| --- | --- | --- |
| conspecific_interference | 得手胡蜂暂停蜜蜂导向活动，转而追逐、回避、驱赶其他胡蜂 | 仅同框出现 |
| noncaptor_engagement | 非得手胡蜂主动接近、悬停、往复或向蜜蜂群施压 | 单纯飞过而无相关活动 |
| bee_slip | 蜜蜂突然向下移动，形成新的低位/孤立机会 | 仅检测框抖动 |
| loss_or_blur | 严重运动模糊、遮挡或群体检测坍缩，使空间点集明显不可靠 | 个别轻微漏检 |

bee_slip 记录事件时间，不要求确定蜜蜂长期 ID。事件不自动划分诱导型等最终研究分类；这些结论应由后续分析结合客观轨迹推导。

### 15.5.2 配置类型

1. 在 <span title="编辑">**Edit**</span> → <span title="事件">**Events**</span> 点击 <span title="类型">**Types**</span>，打开非模态类型表。
2. <span title="添加">**Add**</span> 新建定义，<span title="删除">**Delete**</span> 移除选中定义；Up／Down 上移或下移选中定义，调整下拉列表顺序。<span title="内部键">**Internal key**</span> 是稳定存储标识，只能以字母开头并包含字母、数字和下划线，不能重复。参见[视频第 6 章第 01 讲 · 00:04](https://www.youtube.com/watch?v=LINzExS79sU&t=4s)。
3. <span title="启用">**Enabled**</span> 控制该类型是否可新增及是否显示其 HUD／条带；<span title="名称">**Name**</span> 控制下拉框、事件表和 HUD 中的名称。<span title="说明">**Tip**</span> 是可编辑的类型说明，显示在类型选项和事件单元格的悬停提示中，按输入原样保存到 INI。双击 <span title="颜色">**Color**</span> 选择颜色，表格以十六进制颜色代码 `#RRGGBB` 保存，应用于事件表和条带。
4. <span title="条带">**Band**</span> 为 0 时隐藏该类型条带；1、2、3 分别使用进度条下方的三个条带行。条带隐藏不删除事件，也不禁止 HUD 显示。<span title="优先级">**Priority**</span> 控制重叠层次，整数越小越靠上，默认按类型序号填充。事件条带统一使用 0.7 不透明度。
5. 有效修改即时预览名称、颜色和条带。<span title="关闭">**Close**</span> 接受修改并供本次运行使用，不写入 INI；<span title="取消">**Cancel**</span> 或窗口 × 放弃本次打开后的修改并恢复原显示。点击 <span title="保存设置">**Save settings**</span>，或在 <span title="显示设置">**Display**</span> 的保存范围选择 <span title="事件类型">**Event types**</span>／<span title="全部">**All**</span> 后保存，才供后续运行使用；保存成功后，<span title="取消">**Cancel**</span> 只放弃此后未保存的修改。

修改名称和颜色不改变已存事件的内部标识或帧区间。停用、删除类型定义不删除已有事件。重新命名 <span title="内部键">**Internal key**</span> 不会迁移原标识下的事件，应在事件表明确调整类型。未在本机配置的既有事件仍保留；结果文件中的类型定义可用于显示其名称与颜色。类型配置是程序设置，不属于标注 <span title="历史">**History**</span>；事件区间修改仍进入 <span title="历史">**History**</span>。

> **示例**　新建 `camera_obstruction`，<span title="名称">**Name**</span> 为 `Camera obstruction`，颜色选择红色，<span title="条带">**Band**</span> 设为 3。保存 <span title="事件类型">**Event types**</span> 后，下拉框可以选择该类型并记录区间。将 <span title="条带">**Band**</span> 改为 0 并保存，仅隐藏条带；取消 <span title="启用">**Enabled**</span> 并保存后，该类型的 HUD 和条带均不显示，已有区间仍保存在结果中。

## 15.6 建立、修改与删除事件

### 15.6.1 建立区间

1. 在事件类型下拉框选择类型，清除已有事件选择。
2. 定位起始帧，点击 <span title="开始">**Start**</span>；新事件先以 start=end 建立并被选中。
3. 定位结束帧，点击 <span title="终点">**End**</span>；该事件更新为包含两端的区间，完成后清除选择。参见[视频第 4 章第 33 讲 · 1:33:36](https://www.youtube.com/watch?v=okAY-_67r7o&t=5616s)。
4. 在表格双击事件跳到其范围，播放区间前后确认边界。

没有选中事件时点击 <span title="开始">**Start**</span> 或 <span title="终点">**End**</span> 都会以当前帧创建点事件。单帧事件使用 start=end，与区间共用结构，例如 `{"type":"bee_slip","start":2301,"end":2301}`。

同类干扰区间、其他胡蜂施压区间和 loss_or_blur 可以在时间上重叠；重叠表示不同事实同时成立，不应强制合并成一个排他分类。

在 <span title="备注">**Note**</span> 行单击事件对应的单元格，再点画面中的目标框或坐标标记，可把 ID 或标记名称追加到该事件的备注。双击单元格可编辑任意文本或留空清除。按 Esc 退出拾取。备注随 `info_events` 中该条事件的 `note` 字段保存，与整段的审阅备注相互独立。

### 15.6.2 修改既有事件

单击事件列选中，再次单击取消选择，均不跳转；Ctrl／Shift 支持多选。改变类型下拉框可更新所选事件的类型，定位新边界帧后用 <span title="开始">**Start**</span>／<span title="终点">**End**</span> 更新边界；F2 可直接编辑单元格。多个事件同时选中时，边界或类型修改可能作用于全部所选事件，执行前核对选择。参见[视频第 6 章第 04 讲 · 07:46](https://www.youtube.com/watch?v=LINzExS79sU&t=466s)。

表格每个事件为一列，各列共用宽度，拖动任一列边界可同步调整全部列；包含当前帧的事件加粗。选中格为黄色底纹，所选事件居中；有选择时切帧不改为跟随当前帧居中。按 Esc 或点击列名／行号取消选择。双击跳到区间内距当前帧最近的一帧；所选事件的条带显示窄反差描边。底部横向滚动条始终显示，直接滚轮横向滚动。条带层次由类型的 <span title="优先级">**Priority**</span> 决定。<span title="删除">**Delete**</span> 删除选中的事件记录，不删除轨迹框或原视频。事件编辑在 <span title="历史">**History**</span> 的 <span title="帧数">**Frames**</span> 列记录实际变动的帧范围，<span title="详情">**Details**</span> 记录新事件类型或原类型 → 新类型；摘要不包含未改动的事件。

**点和段**　<span title="备注">**Note**</span> 行前缀按帧范围显示「点」或「段」。单帧默认点，多帧为段，起止帧均包含。右键单帧的 <span title="备注">**Note**</span> 选择段事件可保留“有持续时间但只落到一帧”的含义。选回点事件清除这个例外。多帧须先收窄到一帧才能改为点。BORIS 状态和两个点配成的段落在同一帧时也会保留段属性。

**关联 ID**　单击事件 <span title="备注">**Note**</span> 格，再单击对象框即可关联 ID，重复选取会去重。点坐标标记仍会追加标记名。双击标记或事件的 <span title="备注">**Note**</span> 可分别编辑 ID 列表（例如 `3,7`）和正文。标记可另填参考帧，事件沿用其起止帧。悬停 <span title="帧数">**Frame**</span> 查看时间。F2 只编辑事件正文。旧备注中的文字不会被转换为 ID。更改 ID、交换或合并后，留意状态栏中的关联复核提示，尤其是跨越编辑边界的事件。

## 15.7 匹配 BORIS 事件、配对起止点与拆分区间

1. 打开视频和已有标注，等待视频索引完成。进入 <span title="编辑 → 事件 → 事件类型 → 导入 BORIS">**Edit → Events → Event types → Import BORIS**</span>，也可从 <span title="文件 → 导入">**File → Import**</span> 选择工程。观察记录和转换路径两行始终显示。选择 BORIS 时只启用观察记录及对齐方式。参见[视频第 6 章第 07 讲 · 11:14](https://www.youtube.com/watch?v=LINzExS79sU&t=674s)。
2. 选择一条观察记录。只有文件名唯一匹配时才自动选定。旧路径或改名视频需人工核对，同名也请检查画面、时长和观察记录编号。
3. 默认用 <span title="事件时间">**Event time**</span>。扣除观察记录的时间偏移后，在视频时间戳中寻找最近帧。<span title="帧索引">**Frame index**</span> 适用于每条事件都有可靠零基帧号的同一视频，导入时加 1。预览统计两种方式定位不同的原始记录数。选择一种方式后检查几个已知事件。重新导入会替换当前参考。
4. 点击 <span title="导入参考">**Import reference**</span>。事件表的 R1、R2 等列显示原始行为名，双击可跳到开始帧。参考只供查看，保存标注不会写入参考。进入 <span title="事件类型 → 匹配 BORIS">**Event types → Match BORIS**</span>，可逐行选择已启用的目标类型，也可先在事件类型表添加所需类型。
5. 使用通配符 `T*-1` 或正则表达式 `T\d+-1` 批量选行。两者都区分大小写，匹配完整原名。通配符 `*` 匹配任意长度，`?` 匹配一个字符。核对选中的类型和事件数量，选择目标并点击 <span title="应用到所选行">**Assign to selected rows**</span>。可反复选取不同组，选择 <span title="跳过">**Skip**</span> 可取消一组映射。
6. 要把两个点事件合成一个区间，请切到 <span title="配对点合成段">**Paired points to interval**</span>，选择一个已启用的目标事件类型，分别填写起点和终点规则。预览显示每对的主体、修饰符、原名、首尾帧和跳过的点。要原样保留状态事件区间，可使用 <span title="按类型匹配">**By type**</span>。
   - 同编号配对可用正则表达式 `T(\d+)-1` 与 `T(\d+)-2`，或通配符 `T*-1` 与 `T*-2`。两端捕获组的数量必须一致，按顺序比较捕获值。每个 `*` 或 `?` 算一个捕获组。
   - 不带捕获组时按时间顺序配对。例如起点 `start`、终点 `end`。若已核实某个工程统一用 `2` 结束编号区间，可用正则 `T\d+-1` 与 `2`，省去编号两侧的括号。
   - 只配对同一主体、同一修饰符的点。起止规则命中同一行为名时需修改规则。缺端点或连续多个起点对应同一终点时跳过该组。配对成功只生成一个包含起止帧的区间。
7. 要把一个状态事件拆成两个点，切到 <span title="段首尾拆成点">**Interval ends to points**</span>，填写通配符（如 `freeze*`）或正则表达式（如 `freeze|wait`）。分别指定起点与终点类型。表中显示两个点各自的原始帧号，悬停可核对备注。点事件会被忽略。即使起止落在同一帧，也会保留两个点，各自继承主体、修饰符和对应端点的备注。
8. <span title="应用">**Apply**</span> 只提交当前页的预览。先核对新增数，再点击按钮。本次匹配可以整体撤销和重做。<span title="移除参考">**Unload reference**</span> 不影响已匹配事件。保存标注只写入普通事件的类型、帧范围和可选备注。重复匹配按这几项及相同记录的数量去重，人工改过的记录需自行核对。

点事件只占一帧。状态事件按主体、行为代码和修饰符分别配对，保留开始和结束帧。行为名看似起止的一对点事件仍按两个点保存。参考内部使用 `BORIS · 行为代码`，匹配后的备注合并主体、修饰符与注释。仅导入单视频媒体观察。多播放器、连续多文件、额外媒体时间映射、未配对状态、时间越界或已知时长相差超过 0.1 秒时请先检查工程。

先用 `T(\d+)-1` 和 `T(\d+)-2` 提取试验编号。本例仅配出 16 段。逐条核对剩余记录，确认另 34 个起点后各有一个注明 `end` 的 `2`，期间没有交错或重复。

![Fig 15-1](../figures/Fig_15-1_verified-pairs.png)\
*Fig 15-1 本例按编号配对得到 16 段，跳过 34 个端点。核实结束代码 2 的含义后，采用下方规则得到 50 段，未跳过端点。*

仅在核实顺序后，才可改用 `T\d+-1` 和 `T\d+-2|2`，按时间配对。核对 50 个区间的起止帧后再应用。两次预览只提交最终结果，以免重复写入前 16 段。

保存前的核验字段和写回规则见[Boutlist、核验与同步](16_Boutlist与核验.md)。
