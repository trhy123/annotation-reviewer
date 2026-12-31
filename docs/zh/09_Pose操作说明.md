# 9 姿态与关键点编辑

[返回总目录](00_操作手册.md)

## 9.1 识别实例与关键点

一行标注表示一帧中的一个实例。ID 关联同一个体在不同帧的记录，点名标识该实例中的部位。两点、链状和分支骨架都按点名对应。先检查 <span title="当前帧">**Current frame**</span> 中的 ID，再在 <span title="编辑 → 姿态">**Edit → Pose**</span> 中选择部位。参见[视频第 5 章第 01 讲 · 00:03](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=3s)。

![Fig 9-1](../figures/Fig_9-1_pose.png)\
*Fig 9-1 同一帧的两只熊蜂。先在右上表格核对 ID，再从右下方的点名框选择要修正的点。*

**读懂标记**　黄色大圈表示当前选点，白色实线小圈表示手工来源，白色虚线圈表示插值。置信度取自每个点保存的分数。直接改坐标、交换或重标时清除被改点的旧分数，未改点可保留原分数。仅更改 ID、锁定或只改普通框不重算点分数。无百分数不等于 0%。将鼠标停在点名框可核对来源、状态和坐标。

点的名称、连接关系和方向用于描述骨架。使用模型时先在 <span title="推理 → 模型 → 点位设置">**Inference → Model → Keypoint setup**</span> 核对点序。手动追踪多个点见第 5.7 节。框、ID 和操作范围的共同规则见[第 8 章](08_Edit操作说明.md)。

## 9.2 创建实例与复制关键点

**从零建点集**　打开视频并暂停，切到 <span title="编辑">**Edit**</span> → <span title="框">**Box**</span>。在 ID 框填入一个 ID，或先清空选择由软件分配。展开 <span title="修改位置">**Change position**</span> 旁的 <span title="自动">**Auto**</span> 下拉框，选 <span title="新增或复制姿态">**Add / copy pose**</span>。该项执行一次后恢复原联动方式。已有框也可以从 <span title="编辑">**Edit**</span> → <span title="姿态">**Pose**</span> → <span title="新增 / 复制">**Add / copy**</span> 进入同一个窗口。参见[视频第 5 章第 24 讲 · 36:25](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=2185s)。

1. 核对窗口中的 ID 和帧号，选 <span title="空白点集">**Empty pose**</span>。可选用已有点名，也可输入英文逗号分隔且不重复的名称，例如 `base,left_tip,right_tip,tail`。点名顺序决定落点次序，骨架连线在显示样式中单独设置。
2. 如果该帧没有这个实例，先画出外框并按 <span title="应用">**Apply**</span>。取消画框也会取消本次待建点集。若该帧已有普通框，将直接添加空点集，不用重画。
3. 进入 <span title="姿态">**Pose**</span> 页后依次单击落点，无法定位时选 <span title="缺失">**Missing**</span> 或 <span title="遮挡">**Occluded**</span>。完成最后一个点后逐点模式结束。只需无框位置时用 <span title="追踪">**Tracking**</span> 的单点或多点模式。
4. 后续修正时勾选 <span title="编辑">**Edit**</span>，关闭 <span title="整体移动">**Move all**</span> 后拖动单点。开启 <span title="整体移动">**Move all**</span> 可拖动整体。移出图像仍保留画外坐标。缺点没有命中区域，请在点名下拉框选择它后单击补点。交换两点时先核对两个点名，任一点被锁定都会阻止交换。

**从前后帧复制**　在 <span title="新增 / 复制">**Add / copy**</span> 中选 <span title="复制前帧">**Copy previous**</span>、<span title="复制后帧">**Copy next**</span> 或 <span title="指定帧复制">**Copy frame**</span>。前两项在同一 ID 下寻找最近的有点集记录的帧。核对半透明来源预览，必要时直接指定帧号。若所选参照点在任一端缺失，按框中心对齐。默认仅补空缺，手工标缺失、遮挡和锁定受保护。需要覆盖时选 <span title="选中点">**Selected point**</span> 或 <span title="替换未锁定点">**Replace unlocked points**</span>。来源和目标必须有相同的点名集合。复制与后续单点调整分别撤销。

## 9.3 选择、移动与交换关键点

**选目标和参照点**　暂停播放后，在 <span title="编辑">**Edit**</span> 各页单击可见关键点可选中实例与该点。原地再单击一次会清除点选择，保留当前 ID。拖动超过 3 个界面像素按拖动处理。画框、逐点输入、标记拾取和轨迹预览有自己的交互，先结束这些操作再切换选择。在 <span title="框">**Box**</span> 或 <span title="姿态">**Pose**</span> 中单击框内空白处可回到整框。

| 公共目标 <span title="目标">**Target**</span> | 使用场景 |
| --- | --- |
| <span title="两者">**Both**</span> | 整体修正。以框中心或所选点作为 <span title="参考">**Reference**</span>，其他点和框随位移一起移动 |
| <span title="仅此点">**Point only**</span> | 只调整指定点。已有检测框不变，点集生成的自动框会按参与包框的点重算 |
| <span title="仅框">**Box only**</span> | 修正框的几何，保留所有点的位置 |

**Change position的联动方式**　目标为 <span title="两者">**Both**</span> 时，<span title="自动">**Auto**</span> 和 <span title="移动">**Move**</span> 都按框中心的位移平移点集。<span title="自动">**Auto**</span> 遇到只给宽高的操作直接略过点更新。<span title="随框缩放">**Scale with box**</span> 还会按新旧宽、高的比例分别缩放各点相对中心的偏移。例如果框宽从 100 改为 150，正右方 20 像素的点将移至正右方 30 像素处。无面积的框无法作为缩放基准。已有锁点时，先解锁或改用仅框。普通检测框可预选联动方式，不会自动产生关键点。参见[视频第 5 章第 09 讲 · 12:12](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=732s)。

| 操作 | 预期变化 | 结果不对时 |
| --- | --- | --- |
| 单击点，再单击同一点 | 先选中该点，再只保留 ID | 点击框内空白处确认当前实例 |
| 在 <span title="姿态">**Pose**</span> 中打开 <span title="编辑">**Edit**</span>，关闭 <span title="整体移动">**Move all**</span> | 拖动只改变一个点 | 查点名、锁定和遮挡状态 |
| 打开 <span title="整体移动">**Move all**</span> | 一起移动，检查各点相对位置 | 撤销后检查锁定点 |
| <span title="插值">**Interpolate**</span> 选择点并设 A、B | 只修改所选范围内可用的点 | 展开两端点表，检查同名点是否都有坐标 |

<span title="交换两个关键点">**Swap two points**</span>　只在同一实例内交换两个误标的节点。检查相邻帧，确认误差来自点名颠倒，避免改动真实转身。

## 9.4 关键点插值

**关键点插值**　A/B 共用表头。右上选择 <span title="两者">**Both**</span>、<span title="仅点">**Points only**</span> 或 <span title="仅框">**Box only**</span>。要指定关键点，点击端点行的点数按钮，展开表格后勾选点名。写入方式选 <span title="仅补缺失">**Fill missing**</span> 时，各点独立查找两端的同名有效观测，保留中间已有的点。即使每帧都有框，也可以补缺失的单点。仅点模式可在整行缺失时新增无框点，删除只标记目标点缺失。选择 <span title="替换">**Replace**</span> 前核对影响数量。手动 A/B 以明确选定的帧段为准，与后处理的自动时长限制相互独立。

Pose 项目默认关闭「<span title="片段间插值">**Interpolate between**</span>」。勾选后，轨迹间的缺口也对同名关键点插值。合并冲突请核对人工点和锁点数，再保留正确的整行。参见[视频第 5 章第 10 讲 · 13:03](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=783s)。

端点、覆盖范围和已有标注的处理规则见[检测框、ID 与范围编辑](08_Edit操作说明.md)。要用模板延续点集，参阅[Tracking与轨迹校正](05_Tracking操作说明.md)。

若只有第 4 帧的头点需要修正，把第 3 帧和第 5 帧设为端点。选择 <span title="仅关键点">**Points only**</span>，展开点表并只勾选 `head`。覆盖已有坐标时选择 <span title="替换">**Replace**</span>。执行后核对第 4 帧的框、胸点和腹点仍与操作前相同。

![Fig 9-2](../figures/Fig_9-2_interpolate-one-node.png)\
*Fig 9-2 插值前检查两个端点和选中的点名。*

## 9.5 定位与复核姿态异常

打开 <span title="编辑 → 姿态">**Edit → Pose**</span> 后，进度条下方沿用事件的两排条带。第一排显示缺点、短轴和方向突变，第二排显示多候选、重选和插值。下拉框的色块表示各类标记。选择一类后，条带和上一处／下一处跳转同步筛选。切换到其他选项卡后隐藏。参见[视频第 5 章第 21 讲 · 27:51](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=1671s)。

<span title="关键点缺失">**Missing point**</span> 是推理后处理的复核标记。启用 `pose_checks` 后，有任一点缺少可用位置或低于 `POSE_MIN_SCORE` 时，使用 **上一个 / 下一个** 可跳到相关帧。按钮显示当前帧之前和之后的可跳转帧数。下拉列表按帧计数，全部标记按帧去重。它只检查已检测实例，不包含完全漏检。将鼠标停在点名上可查看所选点的状态与分数。一个实例可以同时有多个候选和缺点标记。仅导入 SLP 或做手动追踪不会自动运行该检查。

逐帧查看异常前后的位置。遮挡或转身也会导致方向突变。只有能够辨认部位时才修改点名或坐标，无法判断的关键点保留缺失状态。

姿态提示为零时，仍需检查身份是否连续。本例 300 帧中每帧都有两个目标。第 245 至 251 帧，下方熊蜂每帧获得一个新 ID。打开 <span title="编号列表">**IDs**</span>，找到只持续一帧的轨迹，再逐帧回看第 244 至 252 帧，确认是否为同一个体。跨帧选择和合并方法见第 8 章。

![Fig 9-3](../figures/Fig_9-3_pose-id-spans.png)\
*Fig 9-3 从帧范围和记录数辨认单帧轨迹，逐条回到原画面检查。*
