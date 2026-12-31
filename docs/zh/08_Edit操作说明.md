# 8 检测框、身份与范围编辑

[返回总目录](00_操作手册.md)

## 8.1 范围与共同输入

先选择目标，再核对 **ID** 和 <span title="范围">**Range**</span>。同一 ID 在不同帧可能指向不同个体。扩大范围前，请在 <span title="ID 列表">**IDs**</span> 中检查该 ID 的首尾帧和中断位置。

基于同一 ID 的关键点选择、复制和插值见[第 9 章](09_Pose操作说明.md)。

<span title="编辑">**Edit**</span> 顶部的 **ID**、<span title="范围">**Range**</span> 和坐标框指定当前操作对象。输入数值后，还需要执行对应命令才能修改标注。先确认对象和帧段，再选择修改位置、类别或身份。

ID 可输入指定身份；<span title="全部 ID">**All IDs**</span> 将范围扩展到全部身份。<span title="范围">**Range**</span> 使用视频帧号，支持单帧、闭区间及逗号分隔多个区间，例如 `120-150,180,200-230`；<span title="全部帧">**All frames**</span> 指全部有效帧。批量操作前先检查这两个开关，避免把本意的一帧修正应用到整个视频。`120-` 这样的开放终点延伸至已有标注；<span title="删除">**Delete**</span>、<span title="修改 ID">**Change ID**</span>、<span title="修改类别">**Change class**</span> 的确认信息显示各区间实际处理的首尾及不同帧的数量，不计无标注的视频尾部。

点击公共区的 <span title="范围：">**Range:**</span> 文字可将范围重置为当前帧。ID 框按 Enter 或点击 **S** 选择身份时，保持 <span title="全部帧">**All frames**</span> 的当前状态；关闭 <span title="全部帧">**All frames**</span> 时保留已有 <span title="范围">**Range**</span> 输入。参见[视频第 3 章第 09 讲 · 12:22](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=742s)。

编辑提交计算期间可按 **Esc** 取消操作，焦点在输入框时也有效。取消后状态栏会显示操作已取消，计算结果不写入标注和 <span title="历史">**History**</span>；连续编辑、<span title="追踪">**Tracking**</span> 或 <span title="轨迹编辑">**Trajectory**</span> 的待提交内容保留，可调整后重试。正常完成的计算仍按一次操作记录并支持撤销。计算期间可以切帧、拖动进度条、切换选项卡和使用不提交修改的控件。撤销、重做、<span title="追踪">**Tracking**</span> 最终提交及 <span title="匹配">**Match**</span> 准备／匹配计算也可按 Esc 取消。保存仅在准备阶段、开始写入前允许按 Esc 取消。

x/y 为框中心、w/h 为尺寸，单位是原图像素。仅改变显示缩放或平移不会改写这些值。<span title="关联选择">**Link selection**</span> 控制一般选择与相关身份/范围的联动；显式输入后应以最终显示的 ID/<span title="范围">**Range**</span> 核对操作范围。

启用确认时，<span title="全部帧">**All frames**</span> 关闭的范围确认窗口提供 <span title="应用于全部帧">**Apply on all**</span>，可改为对全部帧执行；<span title="全部帧">**All frames**</span> 开启时提供 <span title="应用于范围">**Apply on Range**</span>，可关闭 <span title="全部帧">**All frames**</span> 并仅对公共 <span title="范围">**Range**</span> 中显示的范围执行本次操作。Yes 保持原作用域，No 取消。删除、更改类别、更改 ID、合并及新增框沿用各自原有确认开关；不启用确认时不会额外拦截。<span title="修改位置">**Change position**</span> 仍只修改当前帧，不把一帧坐标复制到全轨迹。

## 8.2 框：按空间范围选择

### 8.2.1 选择规则

| 设置 | 规则 |
| --- | --- |
| <span title="中心">**Center**</span> | 框中心落入皮筋框时选中 |
| <span title="完全包含">**Contained**</span> | 整个标注框包含在皮筋框内时选中 |
| <span title="相交">**Intersects**</span> | 标注框与皮筋框相交时选中 |
| <span title="累计">**Accumulate**</span> | 将新结果加入已有选择，而不是替换 |
| <span title="跨时间">**Over time**</span> | 在时间范围内查找进入此空间区域的标注，不只看当前帧 |

点击 <span title="选择">**Select**</span> 后在画布拖出矩形。范围选择只筛选对象和帧，不修改框坐标。密集目标应优先使用较小区域，并检查结果表；区域中不同时间出现的目标不一定是同一个体。参见[视频第 3 章第 04 讲 · 04:52](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=292s)。

**Over time选择模式的身份与时间限制独立判断，可以分为两步理解：先确定在哪里搜索，再决定选中哪些记录。**

点击 <span title="选择">**Select**</span> 时记录本次搜索范围；后续 <span title="累计">**Accumulate**</span> 追加框选沿用这一范围，不会因上次选中结果改变 ID／<span title="范围">**Range**</span> 而自动缩小搜索。未勾选 <span title="跨时间">**Over time**</span> 时只检查当前帧，下面的跨帧规则仅用于 <span title="跨时间">**Over time**</span> 模式。

**第一步：搜索限制。** ID 与时间分别判断，两个限制同时满足的记录才参与空间匹配；已删除的标注不参与搜索。

| 输入 | 搜索哪些记录 |
| --- | --- |
| <span title="全部 ID">**All IDs**</span> 开启，或没有指定／选中身份 | 不限制身份 |
| <span title="全部 ID">**All IDs**</span> 关闭，且有指定／选中身份 | 只检查这些自动 ID 或手工轨迹 |
| <span title="全部帧">**All frames**</span> 开启 | 不限制搜索帧 |
| <span title="全部帧">**All frames**</span> 关闭，<span title="范围">**Range**</span> 为空／只有单帧，或仅列出离散单帧 | 搜索全部帧；单帧输入不作为跨帧搜索限制 |
| <span title="全部帧">**All frames**</span> 关闭，<span title="范围">**Range**</span> 至少含一个连续区间，如 `100-120,150` | 只搜索所列区间及单帧的并集 |

例如 <span title="范围">**Range**</span>=`100` 时会跨全部帧查找，不只查第 100 帧；<span title="范围">**Range**</span>=`100-120` 时仅搜索这 21 帧。这是当前工具区分“当前帧输入”和“跨帧区间”的规则。进入框选后状态栏会显示实际搜索范围，框选前应核对。

**第二步：选中结果及后续编辑。**

- <span title="全部帧">**All frames**</span> 关闭：只保留各 ID 实际满足矩形条件的那些标注记录，公共 <span title="范围">**Range**</span> 显示这些帧段的并集，黄色条带显示同一局部范围。不会因为一帧进入矩形，就选中整个 ID。紧接着执行删除、更改类别、更改 ID 或几何修改时，按这些记录处理。
- <span title="全部帧">**All frames**</span> 开启：矩形用来找出身份，后续按这些身份的全部帧处理。此时不保留“只有进入矩形的帧”这一局部限制。
- 开启 <span title="累计">**Accumulate**</span> 后，框选会追加匹配项。按住 Shift 松开鼠标可按当前帧范围减去命中的记录或 ID。关闭 <span title="累计">**Accumulate**</span> 时，框选替换原选择。

退出 <span title="框选范围">**Choose range**</span> 不改变 <span title="全部帧">**All frames**</span>。其他选择或输入可能改变后续编辑作用域；需要连续执行多次修改时，重新框选并核对 ID／<span title="范围">**Range**</span>。Raw／后处理预览的数据层另见 [后处理与参数试验](04_Inference后处理测试操作说明.md)，不应混同为审阅主表。

快速拖框按鼠标松开的位置结算。矩形过小、坐标无效或区域没有匹配对象时，状态栏说明原因，并保留原有选择；不会把失败操作报告成成功选中零个 ID。

> **示例｜静止目标消失后以新 ID 出现**

1. 找到蜜蜂最后存在的帧，确认其位置。
2. 在 <span title="框">**Box**</span> 选择 <span title="中心">**Center**</span>，勾选 <span title="跨时间">**Over time**</span>，并启用 <span title="全部 ID">**All IDs**</span> 或清空原 ID 限制，再在该位置画一个小范围；必要时限制 <span title="范围">**Range**</span> 到消失前后。
3. 在 <span title="ID 列表">**IDs**</span> 或 <span title="选中 ID">**Selected ID**</span> 查看选出的旧、新身份及连续段。
4. 跳到旧身份尾帧和新身份首帧，检查目标是否确为同一只。
5. 进入 ID，将旧身份作为 <span title="目标">**Target**</span>，新身份作为 <span title="来源">**Source**</span>；确认后 <span title="合并">**Merge**</span>。
6. 需要填补消失段时启用 <span title="片段间插值">**Interpolate between**</span>，再逐帧检查中间区域是否仍合理。

在下方容器内框选并启用 <span title="跨时间">**Over time**</span> 后，列表同时选中了 ID 2 至 7。合并前逐段检查起止帧，并回看交接位置。只有确认容器中始终为同一个体、各段没有同帧冲突，才能合并这些 ID。

![Fig 8-1](../figures/Fig_8-1_selection.png)\
*Fig 8-1 黄色行是跨帧选中的轨迹，画面显示第 248 帧。*

## 8.3 修改框的位置

### 8.3.1 四种几何模式

| 模式 | 交互 | 保持的量 |
| --- | --- | --- |
| X/Y | 指定新中心或移动位置 | <span title="宽/高">**W/H**</span> |
| <span title="宽/高">**W/H**</span> | 调整框尺寸 | 中心位置 |
| <span title="X/Y/宽/高">**X/Y/W/H**</span> | 拖动中心/边缘进行综合调整 | 未操作部分按交互约束保持 |
| <span title="绘制">**Draw**</span> | 在画布重新画出目标框 | 用新矩形确定中心和尺寸 |

先选择 ID 和 <span title="范围">**Range**</span>，再点击 <span title="修改">**Change**</span> 进入相应模式。检查画布的交互框及顶部几何输入，确认新位置后执行 <span title="应用">**Apply**</span>。框的中心位置使用原图坐标；<span title="视野">**Camera**</span> 稳定视图会经过显示与原图之间的转换。参见[视频第 3 章第 01 讲 · 00:16](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=16s)。

### 8.3.2 连续编辑、自动下一帧与退出

<span title="连续编辑">**Continuous**</span> 和 <span title="自动下一帧">**Auto next**</span> 共用三态框。空白表示单次修改，横线表示连续编辑，勾选表示连续编辑并按播放方向翻帧。<span title="应用">**Apply**</span> 或 Enter 提交时保持当前帧。

**连续修正**　<span title="修改位置">**Change position**</span> 的三态选框依次表示单次、连续和连续并自动前进。先用同一小段测试点选、拖动、撤销与重做。要改多帧同一点的路径，转到 <span title="轨迹编辑">**Trajectory**</span>，选择 <span title="仅此点">**Point only**</span> 并核对 <span title="参考">**Reference**</span>，再预览。需要整体平移时选 <span title="两者">**Both**</span>。补间的 A/B 端点另在 <span title="插值">**Interpolate**</span> 中设置，点表按节点展开，可滚动修改两端坐标和状态。

在编辑模式中，未设置所需位置时点击 <span title="应用">**Apply**</span> 会退出，不生成空几何修改。ESC 退出交互。编辑中切换 <span title="连续编辑">**Continuous**</span> 的勾选状态也结束当前编辑模式。结束时应核对实际已应用的点；退出交互不应被当作撤销已经完成的操作。

<span title="连续编辑">**Continuous**</span> 会话中使用轻量局部撤销，可逐步退回本次位置指定；会话结束后的 <span title="历史">**History**</span> 操作按该会话的提交边界管理。输入框正在编辑文字时，Ctrl + Z 优先属于文字编辑，不宜用来判断轨迹撤销状态。

位置指定后 trail 立即反映待提交坐标。已有点的修改只重新计算受影响的邻近曲线，保留其他段的几何缓存；增删点改变连续段结构时，重建受影响目标的缓存。切帧仍按 <span title="前方">**Before**</span> / <span title="后方">**After**</span> 设置显示相应部分，局部撤销、重做同步恢复或更新轨迹。

<span title="连续编辑">**Continuous**</span> 编辑保持开启时，在画布右键仍提交当前帧的位置指定，不受当前显示的主选项卡或 <span title="编辑">**Edit**</span> 子选项卡限制。新增帧立即加入选中 ID 的黄色出现范围，本次会话新增范围以绿色条带标示；仅移动已有框不新增绿色范围。局部撤销、重做和会话提交同步刷新条带。单次编辑时绿色标示最近一次新增结果，其他数据编辑后不沿用旧标示。

### 8.3.3 确认与类别修改

<span title="确认">**Confirm**</span> 为三态控件，控制 <span title="修改位置">**Change position**</span>、<span title="修改类别">**Change class**</span> 与 <span title="删除">**Delete**</span> 执行前是否弹出确认窗口：勾选时三种操作均需确认；中间态仅 <span title="修改类别">**Change class**</span> 和 <span title="删除">**Delete**</span> 需要确认；未勾选时三种操作均不弹出确认窗口。它不设置标注行的人工确认状态。

选择 <span title="修改类别">**Change class**</span> 的类别后点击相邻 <span title="修改">**Change**</span>，将类别应用于目标范围。<span title="删除">**Delete**</span> 删除作用范围内的标注；它不删除视频和磁盘原始文件，也不负责删除 <span title="追踪">**Tracking**</span> 尚未提交的整个区间。 点击 <span title="修改类别：">**Change class:**</span> 可清空类别输入，不修改已有标注。

<span title="修改类别">**Change class**</span> 的展开列表只包含 INI 配置的类别。控件本体汇总所选身份在工作表中的类别：全部为同一类别时显示该类别，包含两种及以上类别时显示 multiple；该提示不作为可选类别加入列表。统计按身份与数据修订缓存，不随播放或每次展开列表重新扫描操作 <span title="范围">**Range**</span>。实际修改仍遵循所选 ID、<span title="范围">**Range**</span> 及 <span title="全部帧">**All frames**</span>。

启用相应 <span title="确认">**Confirm**</span> 策略且未勾选 <span title="全部帧">**All frames**</span> 时，<span title="修改类别">**Change class**</span> 和 <span title="删除">**Delete**</span> 的确认窗口显示 `Current Range is not All frames.`。Yes 仅执行当前 <span title="范围">**Range**</span>；<span title="应用于全部帧">**Apply on all**</span> 对当前身份执行全部帧范围，不改写公共 <span title="范围">**Range**</span> 或 <span title="全部帧">**All frames**</span> 的显示状态；No 或关闭窗口不修改数据。关闭 <span title="确认">**Confirm**</span> 时直接按原范围执行，不额外拦截。按 Alt + C 可在类别列表中循环切换已选目标的类别，遵循同一范围与确认规则。

<span title="编辑">**Edit**</span> 公共区域的 D 按钮与 <span title="框">**Box**</span> 的 <span title="删除">**Delete**</span> 完全等效，使用相同 ID、<span title="范围">**Range**</span>、<span title="全部帧">**All frames**</span>、确认设置和撤销规则。它与 <span title="插值">**Interpolate**</span> 的端点区间 <span title="删除">**Delete**</span> 使用不同的作用范围。

<span title="确认编辑">**Confirm edit**</span> 的操作明细较长时使用可滚动的只读文本区，可选择、复制正文。`Current Range is not All frames.` 与 `Apply this command?`（执行此操作？） 固定显示在文本区外，底部按钮不随正文滚动。询问 `Current Range is not All frames.` 时窗口默认焦点位于 <span title="应用于全部帧">**Apply on all**</span>；其他确认窗口默认焦点位于 Yes。关闭窗口或选择 No 均取消本次操作。

![Fig 8-2](../figures/Fig_8-2_selected-target.png)\
*Fig 8-2 选中第 417 帧的 329 后，表格和画面同步高亮。修改前核对 ID、Range 和类别。*

如果整个 ID 的类别均有误，在确认框中选择 <span title="应用于全部帧">**Apply on all**</span>。只有部分帧错误时，保留指定范围并选择 <span title="是">**Yes**</span>。更改类别不会自动更改 ID。

## 8.4 合并与更改身份编号

### 8.4.1 合并 ID

<span title="目标">**Target**</span> 是保留的身份，<span title="来源">**Source**</span> 是即将并入的身份。点击 <span title="合并 ID：">**Merge ID:**</span> 可交换 <span title="目标">**Target**</span> 与 <span title="来源">**Source**</span> 输入；点击 <span title="目标：">**Target:**</span> 或 <span title="来源：">**Source:**</span> 可选中输入的 ID。<span title="选择">**Select**</span> 用于画面点选身份对，<span title="清空">**Clear**</span> 清空 <span title="来源">**Source**</span>，<span title="全部清空">**Clear all**</span> 清空这组身份输入。时间轴的蓝色、绿色条带分别对应 <span title="目标">**Target**</span> 和 <span title="来源">**Source**</span>，红色表示同时存在的帧。参见[视频第 4 章第 14 讲 · 21:08](https://www.youtube.com/watch?v=okAY-_67r7o&t=1268s)。

<span title="来源">**Source**</span> 允许多个 ID；<span title="目标">**Target**</span> 必须为单个 ID。双击 <span title="来源">**Source**</span> 输入框会在其下方展开可滚动的迷你输入 ID 表，原框仍可正常选择文字、复制和粘贴。迷你表支持 Ctrl／Shift 多选、Ctrl + A 全选；单击行会选中身份并跳到其就近出现帧，公共 ID、画面和表格高亮同步更新。在迷你表按 Delete 只从 <span title="来源">**Source**</span> 输入中移除所选 ID，不删除标注；Esc 隐藏迷你表。当前选项卡位于 <span title="编辑">**Edit**</span> 时，<span title="目标">**Target**</span> 对应框加粗蓝色描边，<span title="来源">**Source**</span> 对应框加粗绿色描边，填写或删除输入后立即更新。该描边在 <span title="编辑">**Edit**</span> 各子页显示，仅作编辑提示，不改变保存的标注或显示样式设置。

在 <span title="编辑">**Edit**</span> 的任意子页，按键盘快捷键 **M** 将当前活动自动 ID 加入这组输入：<span title="目标">**Target**</span> 为空时先填 <span title="目标">**Target**</span>，否则追加到 <span title="来源">**Source**</span>，重复按不会移除。按键盘快捷键 **N** 从 <span title="来源">**Source**</span> 中移除当前活动 ID，但要求该 ID 仍被选中且在当前帧存在。M／N 不执行合并，输入与条带立即更新；文本框内保留正常文字输入。

<span title="合并">**Merge**</span> 的主要工作是统一身份。它不会自动判断两个同帧框究竟哪个对应真实目标，也不能用来掩盖两个同时存在的不同个体。出现冲突时先检查相关帧，必要时缩小范围、删除重复框或使用 <span title="交换">**Swap**</span>。

勾选 <span title="片段间插值">**Interpolate between**</span> 复选框可在合并后自动插值补足相关身份段之间的缺口：对至少一端原属 <span title="来源">**Source**</span> 的缺口进行插值，两端原属 <span title="目标">**Target**</span> 的缺口保持不变。已删除的标注按缺口处理，可以重新补间。<span title="范围">**Range**</span>／<span title="全部帧">**All frames**</span> 只控制哪些 <span title="来源">**Source**</span> 标注改为 <span title="目标">**Target**</span>；合并后将本次实际选定的 <span title="来源">**Source**</span> 标注并入 <span title="目标">**Target**</span> ，再按端点的原身份判断新组成的 <span title="目标">**Target**</span> 轨迹中哪些缺口可以补齐；插值本身不受 <span title="范围">**Range**</span> 限制。例如 <span title="目标">**Target**</span> 在 1–20 帧、<span title="来源">**Source**</span> 在 40–50 帧，<span title="范围">**Range**</span>=45- 时，仅 <span title="来源">**Source**</span> 第 45-50 帧改为 <span title="目标">**Target**</span>，随后补齐 <span title="目标">**Target**</span> 第 21–44 帧；<span title="范围">**Range**</span> 外的 <span title="来源">**Source**</span> 第 40-44 帧仍原样保留，且不作为 <span title="目标">**Target**</span> 的插值端点。

#### 8.4.1.1 自动寻找可接续的片段

1. 在当前帧选择要接续的框，通常定位到断点附近。可保留原 <span title="目标">**Target**</span>／<span title="来源">**Source**</span>；搜索不要求 <span title="目标">**Target**</span> 仍在当前帧出现，<span title="目标">**Target**</span> 为空也可搜索。
2. 点击 <span title="查找">**Find**</span>，打开 <span title="合并片段候选">**Merge fragment candidates**</span> 窗口。窗口打开时不夺取焦点；阈值框可点击并直接输入数字，操作按钮或候选行后焦点回到播放，Space 控制播放／暂停，R 控制倒放。参见[视频第 3 章第 06 讲 · 08:32](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=512s)。
3. 模式选 <span title="连续性">**Continuity**</span>。方向跟随 <span title="倒放">**Reverse**</span> 状态：关闭时为 <span title="向前">**Forward**</span>（更晚帧），开启时为 <span title="向后">**Backward**</span>（更早帧）；窗口打开期间更改 <span title="倒放">**Reverse**</span>，<span title="方向">**Direction**</span> 立即更新，也可手动选方向。每次 <span title="搜索">**Search**</span> 从当前选中框的实际帧号和 xywh 搜索，将新候选追加到列表；不使用 <span title="目标">**Target**</span> 的历史位置。相同候选不重复加入，<span title="批量">**Batch**</span> 持续递增。窗口显示 Searching…，结束后显示新增数与总数，没有新结果也会明确提示。
4. 单击候选行会选中其 ID，并跳到该片段内离当前帧最近的位置，公共 ID、画面高亮和 trail 同步更新。Ctrl／Shift 可多选，Shift 按当前表格排序选择连续行。双击列标题排序，默认按 <span title="范围">**Range**</span> 升序。
5. 搜索沿唯一接续链前进，在第一个存在多个可能接续的位置停下。唯一链的候选默认勾选 <span title="使用">**Use**</span>；分叉候选默认不勾选，除 ID 列外文字显示为红色。保留一个分支起点、用 <span title="移除">**Remove**</span> 删除其他分支行后，按 <span title="继续">**Continue**</span> 从保留片段的端点继续，结果追加到原列表，<span title="批量">**Batch**</span> 列区分搜索批次。无需分支选择的链尾也可 <span title="继续">**Continue**</span>。
6. <span title="使用／取消使用／移除">**Use／Unuse／Remove**</span> 只作用于选中行。<span title="全部行">**All rows**</span> 选中表内全部行，同时在主窗口选中这些 ID；不改变 <span title="使用">**Use**</span> 状态。<span title="使用">**Use**</span> 状态决定哪些 ID 会由 <span title="填入候选">**Fill candidates**</span> 追加到 <span title="来源">**Source**</span>；<span title="移除">**Remove**</span> 只删除候选行，不删除标注，也不改已填入 <span title="来源">**Source**</span> 的内容。勾选 <span title="选择全部候选">**Select all candidates**</span> 会在主窗口选中全部候选 ID、显示高亮和 trail，但不把候选表整表选中。点击主画面改选后，复选框随实际选中 ID 更新。
7. 回到主窗口核对公共 <span title="范围">**Range**</span>／<span title="全部帧">**All frames**</span>，再点击 <span title="合并">**Merge**</span>。搜索、继续、排序、定位、勾选与填入均不修改标注。

搜索从当前选中框的位置向指定时间方向出发。沿已知同 ID 的连续段前进时，使用该段真实端点的位置；找到唯一接续候选后，再使用新片段的端点位置继续查找。不把起点位置一直套用到很久以后的帧，也不从 <span title="目标">**Target**</span>／<span title="来源">**Source**</span> 中遥远的历史段重新起搜。同一 ID 内时间和距离均接近的小 gap 可以继续通过。

每次 <span title="搜索">**Search**</span> 也将选中 ID 的参照片段列入表格，<span title="使用">**Use**</span> 默认开启，悬停可辨认参照行。<span title="连续性">**Continuity**</span> 列出从当前帧沿方向的本段；<span title="重复框">**Duplicates**</span> 列出方向与 <span title="范围">**Range**</span> 内的实际参照片段。<span title="继续">**Continue**</span> 只追加接续结果，不重复增加参照行。

| 参数／列 | 含义 |
| --- | --- |
| <span title="最大缺帧数">**Max gap frames**</span> | 相邻片段之间允许缺失的帧数，默认 **5 帧**，与视频 FPS 无关；0 表示只接受没有缺帧的相邻片段 |
| <span title="距离">**Distance**</span> (× diagonals) | 相邻端点的框 <span title="中心">**Center**</span> 距离，除以这两个框对角线长度的平均值；默认 **0.4 倍**。例如两框均为 30×40 像素，对角线为 50 像素，则允许中心距离不超过 20 像素。<span title="距离">**Distance**</span> 列同样显示该倍率，不受画面缩放影响 |
| <span title="重叠帧数">**Overlap frames**</span> | 允许的少量重叠帧数，默认 5；候选仍须向所选方向延伸 |
| <span title="帧数">**Frames**</span> | 该连续片段的帧数，包含首尾 |
| <span title="缺帧">**Gap**</span> | 正数为缺帧数，0 为紧邻，负数为重叠帧数 |
| IoU | <span title="重复框">**Duplicates**</span> 模式中两框交集面积／并集面积的均值，越接近 1 表示重叠越多；<span title="连续性">**Continuity**</span> 不使用 |
| <span title="来源 ID">**From ID**</span> | 本候选从哪一个身份片段接续而来 |
| <span title="批量">**Batch**</span> | 本次窗口内搜索批次，<span title="搜索">**Search**</span> 和 <span title="继续">**Continue**</span> 都递增；重复找到的候选保留原批次 |

<span title="连续性">**Continuity**</span> 只搜索同 <span title="类别">**Class**</span> 的片段。ID 列在 <span title="使用">**Use**</span> 左侧，数字加粗并使用身份分配颜色；行底纹与条带使用循环配色，同一 <span title="连续性">**Continuity**</span> 候选 ID 的各段共用一种颜色。<span title="连续性">**Continuity**</span> 条带显示该 ID 的完整实际分段，不因搜索起点截成半段；表格 <span title="范围">**Range**</span> 仍表示搜索命中的片段。<span title="重复框">**Duplicates**</span> 条带只显示实际匹配帧。条带旁数字是候选 ID，使用该 ID 的颜色。当前帧所在行居中，序号格以黄色标出；没有候选覆盖当前帧时，用黄色细线标示其时间位置。点击行也会精确居中，方便在同一相对位置连续点击上一行／下一行。切帧始终保留人工单选或多选；黄色定位和 <span title="使用">**Use**</span> 勾选独立，不会自动勾选或执行合并。窗口关闭后恢复普通 <span title="合并">**Merge**</span> 条带。

> **示例**　ID 1 在第 100 帧结束，ID 2 在 102 帧附近原位置出现，缺失 1 帧；在第 100 帧向前搜索可找到 ID 2。若 ID 2 随后移动到别处并在 130 帧结束，下一步使用它在 130 帧的位置寻找接续 ID，不使用第 100 帧的位置。搜索结果只是建议，附近另一只同类目标仍可能被列为候选。

<span title="填入候选">**Fill candidates**</span> 只填入候选 ID。最终 <span title="合并">**Merge**</span> 仍按公共 <span title="范围">**Range**</span>／<span title="全部帧">**All frames**</span> 执行；一个 ID 在其他时段也有记录时，务必核对范围，避免将全部时段一起并入。

#### 8.4.1.2 查找同帧重复框

在同一个 <span title="查找">**Find**</span> 窗口把模式切到 <span title="重复框">**Duplicates**</span>，以选中 ID 在公共 <span title="范围">**Range**</span>／<span title="全部帧">**All frames**</span> 内的实际框为参照，逐帧检查其他 ID。<span title="方向">**Direction**</span> 可选：<span title="向前">**Forward**</span> 搜索当前帧及以后，<span title="向后">**Backward**</span> 搜索当前帧及以前，并始终受 <span title="范围">**Range**</span> 限制。此模式不使用接续片段的时间 gap 或允许重叠帧数。

搜索区域是随参照框逐帧移动的矩形。<span title="区域宽/高（× 对角线）">**Area W/H (× diagonal)**</span> 为矩形的完整宽、高，分别乘以该帧参照框的对角线长度，默认均为 1.2；候选框中心落在矩形内才纳入。<span title="x/y 偏移">**x/y offset**</span> 的两个整数框定位矩形中心相对参照框中心的像素偏移，向右／向下为正，默认 0。例如参照框 30×40 px，对角线为 50 px，W=2、H=1 对应 100×50 px 的搜索矩形。

<span title="重复框">**Duplicates**</span> 模式使用矩形宽高，而不是 <span title="连续性">**Continuity**</span> 的 <span title="距离">**Distance**</span> 距离门槛，不再叠加圆形距离限制。<span title="重复框">**Duplicates**</span> 表中 <span title="距离">**Distance**</span> 是候选中心距偏移后搜索中心的距离，除以该帧参照框对角线长度，只用于比较。

**IoU ≥** 是可选的额外条件，默认开启、阈值 0.30。它按原始两框的交集／并集计算，与 X/Y 偏移可同时使用；但找分离的框时应关闭，否则会因没有重叠而排除。<span title="同类别">**Same class**</span> 默认开启，取消后也查找其他类别。例如找胡蜂右侧约 30 px 的棍子误检框，可关闭 IoU，设置 X=30、Y=0，再调整 <span title="宽/高">**W/H**</span> 和 <span title="同类别">**Same class**</span>。搜索将满足条件的帧拆成连续片段；候选仍需人工判断。

其他重复框候选的 <span title="使用">**Use**</span> 默认关闭。可选择候选行，或勾选 <span title="使用">**Use**</span> 后按 <span title="使用匹配帧">**Use matched frames**</span>：将这些候选各自的匹配帧作为局部选择，公共 ID 为候选身份、<span title="范围">**Range**</span> 为帧段并集，<span title="目标">**Target**</span> 填参照 ID，<span title="来源">**Source**</span> 填候选 ID，并关闭 <span title="片段间插值">**Interpolate between**</span>。参照行始终排除在此清理作用域之外，即使与其他行一同选中也不会删除参照本身。此时 <span title="删除">**Delete**</span> 仅删除匹配的候选记录，<span title="合并">**Merge**</span> 仅合并各 <span title="来源">**Source**</span> 自己的匹配帧；出现同帧冲突时仍要选择保留哪一个框，不会移动框或修改 Raw ID。

同一列表可追加多批搜索结果。使用匹配范围时，一次选择同一个参照 ID 的重复候选；<span title="来源 ID">**From ID**</span> 列可核对参照身份。继续改公共身份、<span title="范围">**Range**</span>、<span title="全部帧">**All frames**</span> 或数据后，原局部选择失效，应重新使用 <span title="使用匹配帧">**Use matched frames**</span>。若明确改用 <span title="全部帧">**All frames**</span>／<span title="应用于全部帧">**Apply on all**</span>，则按整个身份处理。

公共 **ID**、公共 <span title="范围">**Range**</span> 和 <span title="合并 ID">**Merge ID**</span> 功能的 <span title="来源">**Source**</span> 输入框均可双击展开迷你表，再次双击同一输入框或按 Esc 收起；原输入框仍可复制粘贴。ID／<span title="来源">**Source**</span> 表支持单击定位及 Ctrl／Shift 多选。<span title="范围">**Range**</span> 表按输入中的帧段逐行列出，选中行可把这些段填回公共 <span title="范围">**Range**</span> 并关闭 <span title="全部帧">**All frames**</span>，单击定位到所点帧段；切帧不重新解析并收缩列表。<span title="来源">**Source**</span> 迷你表中的 <span title="删除">**Delete**</span> 只移除输入项，不删除标注；公共 ID／<span title="范围">**Range**</span> 迷你表不绑定 <span title="删除">**Delete**</span>，以避免误删。拖动迷你表的列标题可移动它；移动后切换选项卡仍保持展开。关闭后再次打开则恢复初始位置并清空表内选择，切换选项卡也会恢复为自动关闭。

#### 8.4.1.3 确认范围与处理重叠

点击 <span title="合并">**Merge**</span> 后**先确认范围，再处理冲突**。未勾选 <span title="全部帧">**All frames**</span> 时，Yes 使用当前范围；<span title="应用于全部帧">**Apply on all**</span> 使用所列身份的全部帧，但不改写公共 <span title="范围">**Range**</span> 或 <span title="全部帧">**All frames**</span> 控件。选择后不会重复弹出范围确认，也不会因扩大范围而重新询问已经处理过的一批冲突。参见[视频第 3 章第 07 讲 · 10:06](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=606s)。

冲突同时检查 <span title="目标">**Target**</span> 与 <span title="来源">**Source**</span>、不同 <span title="来源">**Source**</span> 之间的重叠。<span title="ID 重叠">**IDs overlap**</span> 窗口显示当前序号／总数及帧段，提供五个按钮：

| 按钮 | 动作 |
| --- | --- |
| <span title="跳到范围">**Goto range**</span> | 跳到本冲突段首帧；窗口保持打开，不改变已确认的合并范围 |
| Keep ID xxx | 保留该原 ID 在本冲突段中的框记录，删除另一方的重叠记录；合并后仍统一命名为 <span title="目标">**Target**</span> |
| Keep ID yyy | 保留另一方的框记录，规则相同 |
| <span title="跳过区间">**Skip range**</span> | 保留当前冲突段所有原 ID 与标注，跳过该段，继续处理后面的冲突；关闭窗口或按 Esc 同样跳过。此前在本段做过的选择也不执行 |
| <span title="取消合并">**Cancel merge**</span> | 取消整次合并，之前的冲突选择不会部分写入 |

窗口不占用主窗口焦点，可以切帧预览。红色条带覆盖上述各类冲突。同一段有三个及以上 ID 时，要逐次决定保留者，因此同一帧段可能有多个不同身份对的询问；序号／总数按实际需要的选择次数显示。所有冲突选择完成后，合并、冲突删除和可选补间一次提交，可整次撤销。

### 8.4.2 修改 ID

> **示例｜将单帧误判接回原轨迹**　胡蜂 326 在第 417 帧被记录为蜜蜂 329。先在 <span title="ID 列表">**IDs**</span> 确认 329 只出现一次，且这一帧没有其他目标使用 326。选中 329，勾选 <span title="全部帧">**All frames**</span>，用 <span title="修改类别">**Change class**</span> 将类别改为 `hornet`。在 <span title="修改 ID">**Change ID**</span> 中输入 326，单击 <span title="修改">**Change**</span>。用同样的方法处理第 419 帧的 330。最后核对 326 在第 405～432 帧共有 28 条记录。若临时编号还用于其他个体，只选择需要修正的帧段。

![Fig 8-3](../figures/Fig_8-3_change-id.png)\
*Fig 8-3 先更正类别，再把 ID 329 改为 326。勾选全部帧前，核对原编号的出现范围。*

在 <span title="修改 ID">**Change ID**</span> 输入目标编号。<span title="修改">**Change**</span> 在 <span title="范围">**Range**</span> 指定的帧段内更改 ID。<span title="拆分">**Split**</span> 按输入的范围更改 ID；如果只填一个帧号，则从该帧开始沿播放方向更改 ID，勾选 <span title="倒放">**Reverse**</span> 时改该帧及更早的帧。若所选范围会产生重复 ID，窗口会显示重叠冲突区间，可选保留哪一方的框、跳过该区间或取消。点击 <span title="修改 ID：">**Change ID:**</span> 可清空目标编号输入。参见[视频第 4 章第 13 讲 · 16:40](https://www.youtube.com/watch?v=okAY-_67r7o&t=1000s)。

允许将多个所选自动 ID 一次改为同一编号；未选择的身份不受影响，整次更改 ID 可作为一步撤销。执行前检查目标编号与各来源、以及不同来源之间的同帧重复。目标编号仅在其他不重叠帧出现时不产生重复警告；确实会产生同帧多框时列出冲突帧并询问是否继续，取消则不执行任何部分。

<span title="重复 ID">**Duplicate ID**</span> 的 <span title="查找">**Find**</span> 用于检查同帧同 ID 的重复行。先定位重复帧，再根据图像判断保留哪一个。相同 ID 在不同帧出现是正常轨迹，不属于重复冲突。

> **示例｜ID 25 的后半段误关联到另一个体**　把 ID 误换开始的帧号填入 <span title="范围">**Range**</span>，正向播放状态下点击 <span title="拆分">**Split**</span>，再与实际身份核对；如果两条轨迹在同一时刻互换，使用 <span title="交换">**Swap**</span> 更直接。

## 8.5 插值：两端几何与补间

线性插值段会随锚点修正更新。在插值段中修改一帧的框后，该帧成为新锚点；它与前后保留锚点之间已有的插值框重新计算 x/y/w/h，不再沿旧直线穿过修改前的位置。多次修改会逐步拆成多段直线。原始检测框和其他手工锚点保持不动，不新增帧，也不跨缺帧断点外推。这适用于普通位置修改、<span title="继续">**Continue**</span> 预览及手工 <span title="追踪">**Tracking**</span> 修正；撤销、重做和保存后再编辑保留同一规则。参见[视频第 4 章第 28 讲 · 54:55](https://www.youtube.com/watch?v=okAY-_67r7o&t=3295s)。

<span title="继续">**Continue**</span> 开启且 <span title="修改">**Change**</span> 处于编辑状态时，拖动待编辑框或修改 x/y，邻近插值段的 trail 会在落点前一起预览。短时间连续输入合并更新，只使用最新位置；同一落点的前后锚点缓存复用，只重算受影响段，其他 ID 与轨迹段不动。此时标注表本身不变；清除待编辑内容、切帧或退出模式后恢复。每次落点后，相邻插值框立即进入连续编辑的暂存结果，不必等最后 <span title="应用">**Apply**</span>；可浏览邻帧，局部撤销／重做仍覆盖这次插值更新。最后 <span title="应用">**Apply**</span> 才将连续编辑作为一笔正式操作提交。

### 8.5.1 控件与计算

A/B 各包含 frame、id、x、y、w、h。<span title="取为 A">**Set as A**</span> 或 <span title="取为 B">**Set as B**</span> 将当前选中框的几何和帧号写入对应端点；也可以修改字段。A/B 时间顺序可倒置，执行时按实际帧号排序。

点击行首 A: 或 B: 可跳转到对应端点。有效 frame 用于精确定位，已存在的 id 用于选中自动身份或整条手工轨迹，两项分别判断；缺少、格式无效或不存在的项目静默跳过，不弹出错误窗口。身份在目标帧缺失时仍可保持选中该身份，并定位到输入帧，不自动改跳到其最近出现帧。例如 frame=400、id=7，ID 7 只在 390 帧前和 410 帧后出现，点击仍定位至 400，便于检查空档；只填 id 时保持当前帧，只填 frame 时保留当前选择。参见[视频第 3 章第 02 讲 · 01:34](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=94s)。

只指定一个自动 ID 且关闭 <span title="全部帧">**All frames**</span> 时，若公共 <span title="范围">**Range**</span> 涵盖多帧，点击任一 <span title="取为 A">**Set as A**</span> 或 <span title="取为 B">**Set as B**</span> 会记录其中的全部帧段，并在 A/B 显示整体首尾。可用 <span title="框选范围">**Choose range**</span> → <span title="跨时间">**Over time**</span> 先框选局部轨迹。<span title="区间插值">**Interpolate interval**</span> 先填所选范围内有两端约束的缺帧。若范围内没有缺帧，可确认按各段线性替换，孤立帧由相邻的有效位置确定。<span title="删除">**Delete**</span> 默认包含所选帧段的首尾。修改 A/B 的帧或 ID 可切回普通端点模式。

左下角 C 按钮清空 A/B 两行的全部输入、缓存端点几何及相应进度条标记。

录入端点不要求一次提供全部信息。没有选中框或人工点时仍记录当前帧，只有已选 ID 时同时记录身份；坐标和尺寸可随后补充。更换帧或身份时，不沿用其他端点观测的旧几何。执行 <span title="区间插值">**Interpolate interval**</span> 时才检查所需信息是否完整。<span title="插值">**Interpolate**</span> 页面在进度条下方以 A／B 字母标示已填写的端点帧，点击可定位；切换到其他页面后隐藏标记。

在同一段内，以帧位置比例对中心和尺寸作线性插值。例如第 100 帧中心 (100, 50)，第 110 帧中心 (120, 70)，第 105 帧估计为 (110, 60)。该模型表示两端之间按时间线性变化，不保证真实轨迹为直线。

### 8.5.2 实际执行范围

1. 两端 ID 不同时，会先询问是否把 B 的身份合并到 A；拒绝则不继续该插值。
2. 存在内部 gap 时，使用已有几何分段补缺，不把整段可靠观测简单压成 A/B 一条直线。
3. 选择范围伸出已知首尾时，利用最近几何及显式端点字段构造外侧边界。外推式补点应人工检查。
4. 区间已经完整、没有可补 gap 时，会询问是否用 A/B 替换该区间；这是重建区间，不是只补缺失。
5. 没有可用几何或不足两个有效端点时，不能完成插值。

若 A/B 的 frame 未全部填写，且两个 id 框中只提供了一个自动 ID，或两框填写同一自动 ID，点击 <span title="区间插值">**Interpolate interval**</span> 会补齐该 ID 整条轨迹中有两端有效观测的所有 gap，不使用公共 <span title="范围">**Range**</span>，也不使用已填写的单个 frame 限制范围。原有观测保持不变，不向轨迹首尾外侧延伸；没有 gap 时不改动数据，也不询问是否改写完整轨迹。例如 ID 7 在 100–120 和 130–150 帧出现，只填 id=7 即补齐 121–129 帧。A/B 的两个 frame 均已填写时，继续按下面的区间规则处理。

> **示例｜补充短时间内的漏检**

目标在 200–220 帧存在，221–225 缺失，226 帧重新出现且身份已确认。

1. 从 <span title="选中 ID">**Selected ID**</span> 定位 220，<span title="取为 A">**Set as A**</span>。
2. 定位 226，<span title="取为 B">**Set as B**</span>。
3. 核对类别、尺寸及中间是否遮挡/急转。
4. 点击 <span title="区间插值">**Interpolate interval**</span>，检查 221–225 的结果。
5. 结果来源属于插值；不要把这五帧计为模型实际检测成功。

> **示例｜在空白区间内插值**

1. 为目标确定一个新 ID。
2. 使用 <span title="修改位置">**Change position**</span> 的添加流程或 <span title="追踪">**Tracking**</span>，在 100、110、125 等关键帧指定框。
3. 确认这些关键帧使用同一 ID。
4. 用 A/B 覆盖目标区间执行插值，让已有关键帧作为分段边界。
5. 在快速转弯、遮挡前后增加关键帧再检查；不要跨过不可判断的长遮挡直接假定直线。

> **示例｜修正连续多帧的位置偏差**

选择错误段前后两个可靠端点，执行插值时确认替换区间。这样可以消除一段错误位置，但也会覆盖该区间原有运动细节；有弯曲路径时优先使用 <span title="轨迹编辑">**Trajectory**</span> Edit/<span title="绘制">**Draw**</span>。

### 8.5.3 删除 A/B 内部错误段

1. 将可靠的前后帧分别记入 A/B，核对目标身份；两端时间顺序可倒置。
2. 点击 <span title="区间插值">**Interpolate interval**</span> 旁的 <span title="删除">**Delete**</span>，检查窗口中的 A–B 范围。
3. 两端身份相同或只有一端填写身份时自动带入该目标；身份不一致或均为空时，选择或填写本次目标 ID／已有手工轨迹名。
4. 默认保留两端，仅删除内部帧。需要连同端点删除时勾选 <span title="包括端点">**Include endpoints**</span>。
5. 点击 <span title="删除">**Delete**</span> 执行，检查结果；需要恢复时撤销本次操作。

使用普通 A/B 端点时，该 <span title="删除">**Delete**</span> 读取端点与窗口中指定的目标，端点几何可以留空。例如 A=100、B=110，目标为 ID 7，默认删除该 ID 的 101–109 帧。整个删除作为一次相应数据来源的撤销操作。

## 8.6 交换：身份交换与按位置纠正

### 8.6.1 输入、预览与提交

模式下拉框提供 <span title="交换">**Exchange**</span> 和 <span title="位置">**Position**</span> 两种模式选择。Begin／<span title="终点">**End**</span> 各有一个 frame 与 ID 列表框。ID 框可填入至少两个身份，例如 `001,002` 或 `001,002,003,004`，两行都填 ID 时须为同一组身份；留空的 ID 框沿用另一行，两行均空则使用当前选择。身份填写顺序和帧顺序可倒置；<span title="交换">**Exchange**</span> 模式只允许两个 ID，<span title="位置">**Position**</span> 模式允许两个及以上。Begin／<span title="终点">**End**</span> 帧留空分别使用这些 ID 实际出现的首／尾帧，超出数据边界的大数也收敛到实际边界；<span title="预览">**Preview**</span> 与提交使用同一范围。<span title="位置">**Position**</span> 仍要求最终锚点帧上的身份正确且完整。参见[视频第 3 章第 05 讲 · 06:40](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=400s)。

<span title="所选设为起点／终点">**Selected as Begin／End**</span> 允许分次录入：没有选择时先记当前帧，单选时补充该身份，多选时填入这组身份。执行前才检查完整性。点击行首 <span title="交换起点：／交换终点：">**Swap Begin:／Swap End:**</span> 跳到有效 frame 并选中已有身份；缺失、无效或不存在的项目独立跳过，不弹窗。左下 <span title="清空">**Clear**</span> 清空这两行、临时端点和中间锚点，不改标注或其他工具的输入。

<span title="预览">**Preview**</span> 为身份修正的预览开关。按下后按钮保持按下状态并在后台计算；再次按下取消。修改模式、端点、ID、范围等输入会使原预览失效，应重新预览。预览只显示拟议结果：框不移动，橙色标签说明原 ID → 结果 ID，紫色 `ID ?` 表示不确定；时间轴分别以橙色 <span title="已修改">**Changed**</span>、紫色 <span title="不确定">**Uncertain**</span> 条带定位。

<span title="交换 A ↔ B">**Swap A ↔ B**</span> 是最终提交按钮。<span title="交换">**Exchange**</span> 模式可直接提交，也可先 <span title="预览">**Preview**</span> 再提交；<span title="位置">**Position**</span> 必须先得到预览，且存在可修改项时才能提交。提交后预览退出；整次修改可撤销。不确定的帧默认跳过，不会强行交换。

| 界面控件 | 操作与检查 |
| --- | --- |
| <span title="位置锚点和预览">**Position anchors and preview**</span>、<span title="交换 A ↔ B">**Swap A ↔ B**</span> | 先核对 A、B 两个 ID 和时间范围，再看锚点及预览。执行后检查两端连续性，发现误换立即撤销。 |

### 8.6.2 交换：完整区间内交换两个 ID

Begin 与 <span title="终点">**End**</span> 是实际交换区间的边界，包含两端；两帧相同可以只交换一帧。<span title="交换">**Exchange**</span> 使用这两行的区间，不使用公共 <span title="范围">**Range**</span> 代替边界，也不使用 <span title="位置">**Position**</span> 的中间锚点。

1. 找到身份互换的第一帧，选择两只目标，<span title="所选设为起点">**Selected as Begin**</span>。
2. 找到需要交换的最后一帧，<span title="所选设为终点">**Selected as End**</span>。
3. 核对两行是同一对 ID，可按 <span title="预览">**Preview**</span> 检查标签及橙色条带。
4. 点击 Swap A ↔ B，确认并检查两端交接。

> **示例｜1000–1040 帧两只目标的 ID 始终反了** 使用 <span title="交换">**Exchange**</span> 模式交换整段；若只有零散帧错误，不应把所有正确帧也交换，应使用 <span title="位置">**Position**</span> 模式。

### 8.6.3 位置：纠正零散、反复或多目标 ID 误换

此模式根据首尾可靠帧的二维相对结构和中间短时运动连续性，为每帧计算一对一身份分配，并要求从两端推导的结果一致。它不是按全局横坐标排序，也不把首尾位置连成直线替代中间轨迹。

1. 在公共 ID 中选择要参与纠正的两只或多只目标，明确要检查的范围。
2. 在错误范围之前，找一个这些目标**身份均正确、每个 ID 恰有一个框**的帧，设置 Begin。
3. 在错误范围之后，找另一个身份正确的帧，设置 <span title="终点">**End**</span>；两行填相同 ID 集合。
4. 选择 <span title="位置">**Position**</span>，点击 <span title="预览">**Preview**</span>，沿橙色与紫色条带检查画面和结果标签。
5. 需要更多约束时点击 <span title="锚点">**Anchors**</span>，在 <span title="中间锚点">**Intermediate anchors**</span> 页点击 <span title="添加当前帧">**Add current frame**</span>，加入已核对正确的中间帧；可直接修改帧号和身份列表，也可 <span title="移除">**Remove**</span>。修改后重新 <span title="预览">**Preview**</span>。
6. 在 <span title="锚点">**Anchors**</span> 的 <span title="预览详情">**Preview details**</span> 页查看 <span title="已修改">**Changed**</span>／<span title="不确定">**Uncertain**</span> 段及原因，双击相应段跳到首帧。
7. 确认后点击 Swap A ↔ B，仅提交可明确判断的错配；原本判定正确的帧不改，不确定帧跳过。

首尾及中间锚点帧均保持不变。未勾选 <span title="全部帧">**All frames**</span> 且公共 <span title="范围">**Range**</span> 含连续区间时，该范围进一步限制要修正的帧；<span title="范围">**Range**</span> 只有单帧或没有连续区间时，使用首尾锚点之间的范围。<span title="全部帧">**All frames**</span> 不会使 <span title="位置">**Position**</span> 超出锚点边界或扩散到未列出的其他 ID。

目标缺失或同 ID 多框、两框接近重合、帧间路径交叉、运动突变、首尾结构矛盾、双向分配不一致等情况标为 <span title="不确定">**Uncertain**</span>。真实交叉、遮挡或明显转动时，可以添加中间锚点，或拆成更短区间检查；不能只依赖几何关系确认被遮挡个体的真实身份。

> **示例｜A、B 的正确 ID 是 001、002，仅在 101、103、105、108–112、115 帧发生 ID 误换** 使用身份正确的第 100、116 帧作为锚点，<span title="范围">**Range**</span> 设为 `101-115`，两端 ID 都填 `001,002`。<span title="位置">**Position**</span> 会尝试只修正其中明确错配的帧，保留其他正确帧。四只相邻目标发生连锁 ID 误换时，可填入四个 ID，通过同一套预览检查；其他未列出的目标不参与。

<span title="位置">**Position**</span> 模式只修改结果身份，不移动、添加或删除框，不改变 <span title="类别">**Class**</span> 或 Raw ID。它处理当前已载入的审阅标注；<span title="推理">**Inference**</span> 的 Raw／临时后处理预览需先 <span title="加载结果">**Load result**</span>，避免把其他数据层当作主表修改。

## 8.7 操作暂存

### 8.7.1 建立和查阅草稿

<span title="编辑">**Edit**</span> 公共区域右下角的 O 按钮打开非模态 <span title="操作暂存">**Operation stash**</span>，包含手动草稿和自动操作输入记录。记录按视频路径隔离，保存在当前 recovery 目录的 `operation_stash` 子目录，关闭窗口、关闭视频或重新启动后仍可查阅；不写入标注 SQLite 或 settings.ini，也不进入标注 <span title="历史">**History**</span>。

自动记录完整相关输入组：公共 ID／<span title="范围">**Range**</span>、<span title="合并">**Merge**</span>、<span title="修改 ID">**Change ID**</span>、<span title="修改位置">**Change position**</span>、<span title="修改类别">**Change class**</span>、<span title="插值">**Interpolate**</span>、<span title="交换">**Swap**</span>、<span title="轨迹编辑">**Trajectory**</span> 端点、<span title="追踪">**Tracking**</span> 身份、<span title="匹配">**Match**</span> 绑定及 <span title="备注">**Notes**</span>。完成输入、执行或清空前保留内容，连续输入合并，停留约 0.8 秒或移开焦点后记录；不逐键保存，不记录 <span title="显示设置">**Display**</span>／<span title="解码器">**Decoder**</span> 等参数，也不因播放自动更新 <span title="范围">**Range**</span> 而记录。每个视频最多保留 1000 条自动记录，手动记录不自动淘汰。

<span title="来源">**Source**</span> / name 默认使用可读来源加序号，例如 `Merge ID #0012`；<span title="时间">**Time**</span> 显示记录触发时间，<span title="类型">**Type**</span> 区分 <span title="手工">**Manual**</span>／<span title="自动">**Automatic**</span>。顶部可按类型、来源、文字以及 From／To 时间范围筛选；时间框直接输入，时间在前、日期在后，不弹出日历。双击表头排序，默认按时间从新到旧。<span title="恢复输入">**Restore inputs**</span> 回填记录所属整组原始输入，包括未填完的文字，不执行标注操作。自动记录不直接改写；需要追加或整理时用 <span title="暂存">**Store**</span> 建立手动草稿。

| 动作 | 保存内容 |
| --- | --- |
| <span title="新建">**New**</span> | 使用当前公共身份在当前帧新建并选中草稿，不读取公共 <span title="范围">**Range**</span> 作为起点 |
| <span title="连接">**Connect**</span> | 将当前帧与所选草稿上次记录的点连接成闭区间，合并重叠及相邻范围；保留该草稿原有目标 |
| <span title="添加点">**Add point**</span> | 只将当前帧追加为一个点，不填补与上次记录点之间的空档；此点成为下一次 <span title="连接">**Connect**</span> 的起点 |
| <span title="暂存">**Store**</span>：<span title="范围">**Range**</span> | 将当前公共身份、<span title="范围">**Range**</span>、<span title="全部 ID">**All IDs**</span>／<span title="全部帧">**All frames**</span> 状态存入所选草稿；单一目标的单一区间可记录已有端点几何 |
| <span title="暂存">**Store**</span>：<span title="端点">**Endpoints**</span> | 将当前 <span title="插值">**Interpolate**</span> A/B 或 <span title="交换起点">**Swap Begin**</span>/<span title="终点">**End**</span> 存入所选草稿；两端帧号必须有效，其余字段可不完整 |
| <span title="暂存">**Store**</span>：<span title="片段">**Segment**</span> | 存入当前活动身份中包含当前帧的连续段；当前帧不在可用段内时提示重新定位 |

来源下拉框默认 <span title="焦点输入">**Focused inputs**</span>，读取主窗口最后获得焦点的操作输入所属整组内容。例如在 <span title="插值">**Interpolate**</span> 的 x 输入框中操作后，<span title="暂存">**Store**</span> 同时记录 A/B 的帧号、ID 和位置尺寸；在 <span title="交换">**Swap**</span> 输入框中操作后记录整组 Begin/<span title="终点">**End**</span>。<span title="插值">**Interpolate**</span>、<span title="交换">**Swap**</span> 的单端或未填完整的内容可先作为草稿保存；没有有效帧号时以当前帧作为暂存定位位置，不代替原输入。下拉框也可明确指定来源，包括 <span title="追踪">**Tracking**</span>、<span title="匹配关联">**Match binding**</span> 和 <span title="备注">**Notes**</span>。

<span title="暂存">**Store**</span> 替换所选手动草稿；<span title="追加">**Append**</span> 将来源的身份和区间加入所选手动草稿，合并相邻或重叠区间，不填补分离区间之间的空档；未选中手动草稿时两者均新建记录。追加端点组时保留最前和最后的有效端点，<span title="范围">**Range**</span> 仍保留全部区间。已有专用参数在追加时保留，原来缺少的参数可由新来源补充。<span title="新建">**New**</span> 始终另建记录；自定义名称在后续记录点、<span title="暂存">**Store**</span> 和 <span title="追加">**Append**</span> 时保留。选中手动行持续作为 <span title="连接">**Connect**</span>／<span title="添加点">**Add point**</span> 的编辑目标，不因主窗口拖动进度条或更换公共 ID 而自动切换目标。

> **示例｜规程**　在第 100 帧选择 ID 7 后点击 <span title="新建">**New**</span>，定位到 120 帧点击 <span title="连接">**Connect**</span>，得到 100–120。定位到 200 帧点击 <span title="添加点">**Add point**</span>，得到 `100-120, 200`；再到 210 帧点击 <span title="连接">**Connect**</span>，得到 `100-120, 200-210`。这些动作只组织操作范围，不生成中间标注点；随后 <span title="使用范围">**Use range**</span> 或 <span title="填入">**Send**</span>，再执行相应编辑工具。

<span title="输入">**Inputs**</span> 按输入位置分区：公共 ID 是一部分，<span title="合并">**Merge**</span> 的 <span title="目标">**Target**</span>／<span title="来源">**Source**</span> 是两部分，<span title="插值">**Interpolate**</span>、<span title="交换">**Swap**</span> 的两端 ID 也分别保存。使用 `|` 分隔，例如 `112 | 123,125-126`；悬停可查看每部分的名称和全文。<span title="追加">**Append**</span> 分别向对应部分追加，不把 <span title="目标">**Target**</span> 混入 <span title="来源">**Source**</span>。

双击手动记录的 <span title="来源">**Source**</span> / name、<span title="输入">**Inputs**</span> 或 <span title="范围">**Range**</span> 可修改名称、输入或帧范围。<span title="输入">**Inputs**</span> 各部分支持自动 ID、ID 列表及手工轨迹名称；<span title="范围">**Range**</span> 使用公共范围的表达式，例如 `100-140, 200-220`。修改身份会取消该草稿原有 <span title="全部 ID">**All IDs**</span> 状态；修改范围会取消原有 <span title="全部帧">**All frames**</span> 状态。无效范围不替换已保存值。

选中行以黄色显示。列宽可拖动调整，关闭窗口时写入 `settings.ini` 的 `tables/operation_stash/column_widths`，再次打开或下次启动恢复。排序后仍以草稿的稳定身份执行编辑和记录点，不使用排序后的显示行号替代原记录。筛选隐藏了所选记录时，不继续对隐藏记录操作。

修改 <span title="输入">**Inputs**</span> 或 <span title="范围">**Range**</span> 后，原有端点几何和 <span title="合并">**Merge**</span> 专用字段清空，帧端点的画面引用重新建立，防止旧坐标被带入新目标或新帧。后续 <span title="填入">**Send**</span> 到端点工具时，应重新核对并补全位置；目标已不存在时仍可恢复或 <span title="填入">**Send**</span> 草稿，不弹出阻断窗口；可在目标工具重新指定身份。

× 或列表中的 Delete 键只移除选中的暂存条目，不删除标注。编辑单元格文字时，<span title="删除">**Delete**</span> 保留删除文字的行为。选中条目在进度条以透明度 0.3 的黑色条带预览范围，不自动改写公共 ID／<span title="范围">**Range**</span> 或执行编辑。左侧 ↗ 定位列可直接选中该记录并跳到首帧；<span title="开始">**Start**</span>、<span title="终点">**End**</span> 分别跳到草稿的前后边界，后续可继续拖动主进度条对照检查。

### 8.7.2 恢复范围与发送端点

<span title="使用范围">**Use range**</span> 将草稿恢复到公共 ID、<span title="范围">**Range**</span> 及相应 <span title="全部">**All**</span> 开关，并解除 <span title="筛选">**Filter**</span> 的精确记录编辑作用域。<span title="填入">**Send**</span> 下拉框默认 <span title="焦点输出">**Focused outputs**</span>，使用主窗口最后聚焦的操作输入组，与 <span title="暂存">**Store**</span> 的 <span title="焦点输入">**Focused inputs**</span> 对应；也可明确选择接收工具。接收位置少于暂存分区时，先询问要填入哪一部分，取消不改动输入；不会将多部分合并成同一个 ID 列表。

| 目标 | 填入内容与后续操作 |
| --- | --- |
| <span title="范围">**Range**</span> | 恢复公共 ID、<span title="范围">**Range**</span> 及 <span title="全部">**All**</span> 开关 |
| <span title="插值">**Interpolate**</span> / <span title="交换">**Swap**</span> | 填入已有端点；普通范围提供起止帧及可确定的身份，缺少的几何须补全 |
| <span title="轨迹编辑">**Trajectory**</span> | 选中单一已有目标并填入编辑区间，再选择轨迹操作与预览 |
| <span title="删除">**Delete**</span> | 恢复公共身份及范围并切至 <span title="框">**Box**</span>，核对后点击 <span title="删除">**Delete**</span> |
| <span title="合并 ID">**Merge ID**</span> | 恢复公共范围并切至 ID；两部分分别填 <span title="目标">**Target**</span>／<span title="来源">**Source**</span>；单部分仍按首个自动 ID 和其余 ID 拆分 |
| <span title="修改位置">**Change position**</span> | 恢复公共身份及范围并切至 <span title="框">**Box**</span>，清空旧位置输入，重新指定所需位置 |
| <span title="修改类别">**Change class**</span> | 恢复公共身份及范围并切至 <span title="框">**Box**</span>，再选择所需类别 |
| <span title="修改 ID">**Change ID**</span> | 恢复公共身份及范围并切至 ID，再核对新 ID 及整条／范围操作 |
| <span title="框选范围">**Choose range**</span> | 恢复公共身份及范围并切至 <span title="框">**Box**</span>，再点击 <span title="选择">**Select**</span> 开始画布范围选择 |
| <span title="追踪">**Tracking**</span> / <span title="匹配关联">**Match binding**</span> / <span title="备注">**Notes**</span> | 回填对应操作输入，不执行追踪、绑定或保存 |

<span title="合并目标">**Merge Target**</span>／<span title="来源">**Source**</span> 可在目标页继续修改；本功能不推断手工轨迹的自动 ID。<span title="插值">**Interpolate**</span>、<span title="交换">**Swap**</span>、<span title="轨迹编辑">**Trajectory**</span> 使用单一端点区间，多区间草稿发送时取最外侧两端，宜将不连续的独立编辑区间分别暂存。参见[视频第 3 章第 10 讲 · 13:05](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=785s)。

恢复与 <span title="填入">**Send**</span> 均不执行删除、插值、交换或曲线应用。仍须在目标工具检查几何及身份，再执行操作。目标已不存在不阻止回填草稿；实际执行时按目标工具的必要条件校验。画面引用不能协调时，重新指定草稿；程序不猜测另一条相近轨迹，也不自动建立新身份。

视频索引完成后，暂存端点按画面身份协调帧号；<span title="全部帧">**All frames**</span> 草稿按完成后的有效总帧数更新。多条草稿保持各自目标与范围，不自动展开为所有 ID × 所有区间的批量操作。

> **示例｜比较两处可疑段**　为 ID 7 的 100–140 帧 <span title="暂存范围">**Store range**</span>，命名为“起飞段”；再为 ID 12 的 800–850 帧保存“交叉段”。查阅时仅选择草稿并用 <span title="开始">**Start**</span>／<span title="终点">**End**</span> 定位；需要删除第一段时明确 <span title="使用范围">**Use range**</span>，核对 ID 7 和范围，再执行 <span title="删除">**Delete**</span>。第二段不会被一起删除。

## 8.8 后处理预览时的编辑保存

在 <span title="原始缓存">**Raw cache**</span> 或后处理预览中，需要先点击框确定来源，再使用这些输入。编辑 Raw 写入 <span title="原始缓存">**Raw cache**</span>；编辑后处理框只修改结果副本，不自动修改 <span title="原始缓存">**Raw cache**</span> 或原审阅标注。需回写时使用 <span title="后处理设置">**Postprocess settings**</span> 的 <span title="应用到 Raw">**Apply to Raw**</span>，随后手动 <span title="重处理区间">**Reprocess range**</span>；保留结果使用 <span title="保存预览">**Save preview**</span>。取消参数窗口不撤销框编辑，撤销使用 <span title="撤销">**Undo**</span>／<span title="重做">**Redo**</span>。详见[预览编辑与范围重算](04_Inference后处理测试操作说明.md#451-编辑-raw-与结果)。

## 8.9 验收与保存

依次核对身份唯一性、作用范围、位置尺寸、两端交接及来源标记。用 <span title="历史">**History**</span> 撤销已提交的不正确操作；完成后 <span title="另存为">**Save as**</span>。插值、合并、更改 ID 和交换的目的不同，应按错误类型选择，不以最终曲线是否平滑作为唯一验收标准。参见[视频第 4 章第 30 讲 · 1:24:37](https://www.youtube.com/watch?v=okAY-_67r7o&t=5077s)。

> **示例｜将静止个体的两个 ID 合并**

**条件：** 蜜蜂基本未移动，检测框短暂消失后以不同 ID 出现。

**处理边界：** 首先核实是否为同一个体，使用 <span title="编辑">**Edit**</span> 的 ID 合并及插值流程统一身份；可利用 over-time 区域选择与 <span title="选中 ID">**Selected ID**</span> 出现段定位前后范围。<span title="追踪">**Tracking**</span> 不能仅通过输入旧 ID 自动把新 ID 的既有框全部合并过来。

统一身份后，可以用同一 ID 从缺失段一端正向或反向补追；若只可确认两端而无法识别中间，应采用明确的插值或 <span title="填补缺帧">**Fill gaps**</span>，并保留估计来源。
