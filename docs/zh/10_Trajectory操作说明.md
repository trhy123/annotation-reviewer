# 10 轨迹编辑

[返回总目录](00_操作手册.md)

## 10.1 公共轨迹工具：范围与预览

### 10.1.1 入口与模式

在「<span title="轨迹编辑">**Trajectory**</span> → <span title="目标">**Target**</span>」选框中心或任意命名点作为参考。选「<span title="整体移动">**Move instance**</span>」时五种工具都按每帧参考位置的位移平移框和姿态，保留该帧的朝向和形态。选「<span title="选中点">**Selected point**</span>」仅改这一个点。「<span title="仅框">**Box only**</span>」配合框中心使用。先应用或放弃预览再换目标。缺少参考点时该帧无有效路径点。使用 <span title="填补缺帧">**Fill gaps**</span> 前检查轨迹身份。平滑和重分配会影响速度和静止时长。

入口位于 <span title="编辑 → 轨迹编辑">**Edit → Trajectory**</span>，在 <span title="交换">**Swap**</span> 与 <span title="标尺">**Scale**</span> 子页之间。模式顺序为 <span title="编辑">**Edit**</span>、<span title="绘制">**Draw**</span>、<span title="平滑">**Smooth**</span>、<span title="重分布">**Redistribute**</span>、<span title="变换">**Transform**</span>。

| 模式 | 改变内容 | 典型用途 |
| --- | --- | --- |
| <span title="编辑">**Edit**</span> | 通过锚点和手柄改变局部形状 | 修复急转弯、调整个别曲线段 |
| <span title="绘制">**Draw**</span> | 用鼠标笔画重新定义选定段路径 | 原路径大段偏离、需要重画弯曲路线 |
| <span title="平滑">**Smooth**</span> | 按局部算法减小位置抖动 | 去除毛刺、平滑连续小幅噪声 |
| <span title="重分布">**Redistribute**</span> | 沿当前路径改变各帧的位置分配 | 施加匀速、加减速或弯道减速假设 |
| <span title="变换">**Transform**</span> | 对中心坐标进行整体几何变换 | 整段平移、缩放、旋转 |

开启画面运动补偿时，<span title="轨迹编辑">**Trajectory**</span> 和 <span title="拖尾">**Trail**</span> 按各轨迹点所在帧的相机变换对齐到同一参考系。原始轨迹、预览、控制点和手柄使用相同的画布映射，普通画布和 固定画布 都适用。开启补偿后建立预览，可在稳定坐标中拖动曲线或画路径。<span title="应用">**Apply**</span> 再把修改后的中心映回各自帧的原图坐标，框宽高保持原值。

### 10.1.2 选择身份和帧段

1. 在 <span title="编辑">**Edit**</span> 公共 ID 框中选中要编辑的目标 ID；没有 ID 时 <span title="预览">**Preview**</span> 不可用，此操作不合并其他 ID。
2. <span title="设置">**Set**</span> 按钮按下时，定位到起点并点击 `A:`，再定位到终点并点击 `B:`；也可直接输入两端帧号。
3. `Set` 按钮释放时，点击 `A:` 或 `B:` 跳转到已存端点，不改写输入值。
4. 查看橙色范围条带，点击 `Preview` 建立预览。

A、B 均包括在范围内且不区分先后。A = 300、B = 200 等同选择 200–300。只指定一个自动 ID 时，公共 <span title="范围">**Range**</span> 中的多个帧可直接用于 <span title="预览">**Preview**</span>，包括不连续的帧段。操作范围的优先级为：在 **<500>** 按下时优先使用当前帧前后各 500 帧的窗口，其次是 <span title="全部帧">**All frames**</span>、公共 <span title="范围">**Range**</span> 和 A/B。设置端点和切换模式不自动进入编辑。

<span title="框选范围">**Choose range**</span> → <span title="跨时间">**Over time**</span> 的局部选中轨迹用带方向标记的曲线显示。单个 ID 用黄色，多个 ID 各用对应的颜色。进入 <span title="预览">**Preview**</span> 后，可编辑的轨迹显示为橙色。

**<500>** 不依赖 ID 或 A/B 输入，始终允许启用和修改窗口大小；建立 <span title="预览">**Preview**</span> 仍须选定 ID。快速双击按钮，按钮变为整数输入框，输入正整数后按 Enter 或移开焦点，更新为相应文案，例如 <1000>。Esc 放弃本次数值修改。窗口启用后，修改帧数或定位到新帧会立即更新橙色范围条带，无须先进入 <span title="预览">**Preview**</span> 或再次按 <span title="设置">**Set**</span>。

预览期间切换窗口，窗口外已完成的修改保留，<span title="应用">**Apply**</span> 一并提交，<span title="丢弃">**Discard**</span> 一并放弃。切换窗口不自动重复叠加 <span title="平滑">**Smooth**</span>、<span title="重分布">**Redistribute**</span> 或 <span title="变换">**Transform**</span> 参数；需要作用于新范围时再调整相应参数。没有轨迹点的窗口显示空预览，已有未提交修改仍保留。

范围至少包含两个已有位置才能建立预览。扩大范围到空白帧不会自动创建首尾外侧位置。改变当前选中 ID 时，应重新核对端点，避免沿用上一目标的范围。

### 10.1.3 预览、实时计算与提交

所有模式均须明确按 <span title="预览">**Preview**</span> 开始。进入预览后，该按钮文字变为 <span title="丢弃">**Discard**</span> 并保持按下状态，<span title="应用">**Apply**</span> 同时启用并高亮；退出后按钮恢复 <span title="预览">**Preview**</span>，<span title="应用">**Apply**</span> 取消高亮并禁用。仅设置端点、切换工具或修改未预览的参数不会启动编辑。已开启预览时，参数变化短暂合并后在后台计算；计算期间 <span title="应用">**Apply**</span> 暂时不可用。参见[视频第 4 章第 15 讲 · 24:41](https://www.youtube.com/watch?v=okAY-_67r7o&t=1481s)。

灰线表示原轨迹，橙线及逐帧三角形表示预览，三角形方向对应帧序前进方向。当前帧的预览点带橙色圆环；悬停预览段显示对应帧号和橙色圆环，并在进度条显示相应位置。此预览反馈独立于 <span title="显示设置">**Display**</span> 的 <span title="轨迹拾取">**Trajectory picking**</span> 开关及范围设置。原轨迹的悬停反馈仍可显示，橙色预览反馈位于其上方。

在进度条悬停到属于预览的已有帧时，也会显示该帧修改后的位置反馈，不要求开启 <span title="进度条拾取">**Pick progress bar**</span>。缺帧位置不显示不存在的预览点。

除 <span title="绘制">**Draw**</span> 外，双击预览段上的位置跳转到对应已有帧，并保留当前预览。预览期间原轨迹仅提供悬停反馈，不接管点击跳转或选中。<span title="绘制">**Draw**</span> 的双击不执行此定位，以保留绘制交互。状态栏给出帧数、控制点数及位移统计；最大/RMS 位移是与本次预览原始输入的几何差，不是定位误差的实测估计。

- `Apply`：把结果写入工作数据，并作为一次 <span title="历史">**History**</span> 编辑。
- `Discard`：丢弃当前预览，保留此前尚未提交的 <span title="追踪">**Tracking**</span> 点。
- 画面 Enter：应用曲线预览。
- 画面 Esc：丢弃曲线预览。
- Ctrl + Z / Ctrl + Y：在当前预览内逐步撤销/重做。

曲线预览存在时，<span title="追踪完成">**Tracking Finish**</span>、保存等要求提交的操作被阻止，必须先 <span title="应用">**Apply**</span> 或 <span title="丢弃">**Discard**</span>。画面右键仍走 <span title="追踪完成">**Tracking Finish**</span> 入口，不能替代曲线 <span title="应用">**Apply**</span>。

<span title="编辑">**Edit**</span> 预览期间 A/B 和曲线类型锁定；需 <span title="丢弃">**Discard**</span> 或 <span title="应用">**Apply**</span> 后重新选择。其他模式改变 A/B，或切换窗口模式与 <span title="全部帧">**All frames**</span>，均舍弃尚未应用的预览，需再次按 <span title="预览">**Preview**</span> 开始。已启用窗口模式时，切帧或修改半径保留预览和局部撤销记录。清空公共 ID 框也退出并舍弃预览。切换工具可以继续利用已经开启的预览形状，但应检查是否符合预期；同一种参数反复调整以本轮拟合前的基准计算，不把每次重算简单累加。

### 10.1.4 帧数、尺寸与边界

除 <span title="编辑">**Edit**</span> 的 <span title="填补缺帧">**Fill gaps**</span> 外，轨迹工具保持原有帧号集合，不自动生成所有缺失帧。普通编辑保留原 ID、类别和各帧 <span title="宽/高">**W/H**</span>；<span title="变换">**Transform**</span> 缩放也只缩放中心路径，不同比例放大标注框。

提交时框按原视频边界约束。靠近边缘，最终中心可能因原 <span title="宽/高">**W/H**</span> 需要完整放入图像而被调整。预览拖到原图外并不表示可以在扩展空白区域保存标注。

已有 <span title="追踪">**Tracking**</span> 待提交点参与预览时，<span title="应用">**Apply**</span> 先把该 <span title="追踪">**Tracking**</span> 会话提交，再提交曲线修改，因此 <span title="历史">**History**</span> 中是两项编辑。一次全局 <span title="撤销">**Undo**</span> 只撤销曲线修改，下一次才撤销先前追踪段。

## 10.2 轨迹形状编辑 编辑

### 10.2.1 参数与控制点

| 控件 | 作用 |
| --- | --- |
| <span title="贝塞尔曲线 / 折线">**Bezier / Polyline**</span> | 选择相邻锚点间使用三次 Bézier 曲线或折线 |
| <span title="锚点">**Anchor**</span> 下拉框，条目如 `F2301` | 选择对应帧的控制锚点 |
| <span title="折角">**Corner**</span> | 两侧方向手柄独立，允许尖角或方向不连续 |
| <span title="平滑">**Smooth**</span> | 拖动一侧手柄时另一侧保持反向共线，保留另一侧原长度 |
| <span title="锁定">**Lock**</span> | 锁定所选锚点，保护其位置及控制操作 |
| <span title="保持时间分布">**Keep timing**</span> | 依据相邻控制锚点之间的帧序分配曲线参数 |
| <span title="顺序投影">**Project ordered**</span> | 将原点拟合到编辑曲线上，同时约束帧序不倒退 |
| <span title="填补缺帧">**Fill gaps**</span> | 在建立预览时填充已有位置之间缺失的帧 |
| <span title="添加">**Add**</span> | 在当前视频帧位置增加控制锚点，不额外新增视频帧记录 |
| <span title="移除">**Remove**</span> | 删除所选内部控制锚点；将前后两个锚点连接，并重新分配该段已有帧位置，不参考被删除控制点的位置，也不删除该帧记录；<span title="贝塞尔">**Bezier**</span> 根据外侧切线平滑，<span title="折线">**Polyline**</span> 保持折线连接 |

### 10.2.2 局部曲线修改规程

1. 在可靠的两端之间选定范围，选择 <span title="编辑">**Edit**</span> 及 <span title="贝塞尔">**Bezier**</span>。
2. 点击 <span title="预览">**Preview**</span>。初始预览保留原逐帧位置，不把整段替换成首尾直线。参见[视频第 4 章第 17 讲 · 27:00](https://www.youtube.com/watch?v=okAY-_67r7o&t=1620s)。
3. 在要改变方向的位置拖动已有方形锚点，或直接拖动曲线上的中间位置建立该帧锚点。
4. 选择该锚点，调整两侧圆形手柄，控制进入和离开的切线方向及弯曲程度。
5. 急弯用 <span title="折角">**Corner**</span> 分别控制两侧；连续圆滑转弯可用 <span title="平滑">**Smooth**</span>。
6. 对需要保持的可靠位置勾选 <span title="锁定">**Lock**</span>。
7. 逐帧检查橙色预览点是否贴合目标经过位置，再 <span title="应用">**Apply**</span>。

一次拖动是一次局部撤销步骤。端点和锁定锚点不能 <span title="移除">**Remove**</span>，但未锁定端点可以显式拖动。<span title="移除">**Remove**</span> 使相邻锚点直接连线，不保留被删除锚点原有的弯曲路径；Ctrl + Z 可恢复原形状。删除控制点不等于删除那一帧的标注，需要删除标注用 <span title="追踪删除">**Tracking Delete**</span>。

### 10.2.3 曲线与时间分配原理

相邻锚点 `P₀`、`P₃` 及其外向、内向手柄 `P₁`、`P₂` 定义曲线：

$$
B(t) = (1-t)^3P_0 + 3(1-t)^2tP_1 + 3(1-t)t^2P_2 + t^3P_3
$$

<span title="保持时间分布">**Keep timing**</span> 把相邻锚点间的帧位置映射到曲线参数 t；t 等间隔不保证弧长等间隔，因此不保证目标匀速。<span title="顺序投影">**Project ordered**</span> 更接近把已有点投影到新形状，同时约束顺序，但可能使部分相邻点接近或重合，不能视为速度保持。

> **示例**　100–120 帧轨迹被误连成直线，实际在 110 帧向下急转。可在 110 帧 <span title="添加">**Add**</span> 或直接拖动中间位置，把锚点拉到实际转弯处，用 <span title="折角">**Corner**</span> 调整两侧切线。100–110、110–120 分别形成曲线，其他未涉及段不按新曲线重写。

### 10.2.4 缺帧与填补缺帧

不勾选 <span title="填补缺帧">**Fill gaps**</span> 时，默认保留缺帧，不以自动补点方式跨越没有标注的区间。若需要推定已有两点之间的漏标帧，必须在 <span title="预览">**Preview**</span> 前勾选 <span title="填补缺帧">**Fill gaps**</span>。参见[视频第 4 章第 20 讲 · 31:48](https://www.youtube.com/watch?v=okAY-_67r7o&t=1908s)。

填充先在相邻已有位置之间按帧比例插值 `x/y/w/h`，再允许进一步编辑形状。仅填充已有位置夹住的内部空档，不在最早或最晚已有点外侧延伸。新增记录标为 `curve_fill`，与自动识别成功不同。

> **示例**　只有 100、110、120 帧的三个手工点。勾选 <span title="填补缺帧">**Fill gaps**</span> 后可生成 101–109、111–119 的估计位置，再调整曲线。把 From 改为 90 不会自动推算 90–99，因为该段缺少前端已有位置。

### 10.2.5 柔性拖动 柔移

用于将一段连续偏离的轨迹整体拉回，减少只移动单个密集锚点导致的局部凹陷。

1. 选择目标 ID 和包含错误段及两侧过渡的范围，进入 <span title="编辑">**Edit**</span> 并点击 <span title="预览">**Preview**</span>。
2. 勾选 <span title="柔移">**Soft**</span>，右侧输入影响半径，单位为原图像素，默认为 25。
3. 在橙色预览轨迹上按住一个内部点并拖动。被拖点位移最大，其他点的位移随其到被拖点的原图坐标距离快速减弱，影响半径边界位移为零且平滑衔接。没有固定同位移的中心平台。
4. 松开鼠标结束本次拖动。Ctrl + Z 撤销整次拖动；<span title="应用">**Apply**</span> 提交全部预览修改，<span title="丢弃">**Discard**</span> 放弃。

空间位移权重采用紧支撑平滑函数：

$$
\frac{(1-u)^6(35u^2+18u+3)}{3}
$$

其中，$u$ 为到拖动点的原图距离除以像素半径。中心权重为 1，半径四分之一处约为 0.575，一半处约为 0.108，四分之三处约为 0.003，半径外为 0。范围首尾、锁定点和缺帧断点限制传播；接近固定边界时另作平滑收束，不跨越 gap 带动另一段。拖动内部点时，固定边界保持原位；拖动端点时，该次操作自动按普通 <span title="编辑">**Edit**</span> 处理，<span title="柔移">**Soft**</span> 开关保持开启。该功能保留帧号和框尺寸，不改变运动时序。

半径越小，形变越集中。应选取能容纳两侧过渡的范围，必要时分几次小幅拖动；过小半径配合很大位移仍可能造成过度弯折，须检查预览后再 <span title="应用">**Apply**</span>。

> **示例**　第 200 帧附近的一段轨迹整体偏右，选取 160–240 帧、半径 30 px，在第 200 帧的预览点向左拖动 10 px。中心相邻点一起左移，两侧逐渐接回原轨迹；范围外位置不重算为新的曲线。

## 10.3 鼠标重绘 绘制

### 10.3.1 标准规程

1. 选中 ID 和要重画的帧段，选择 <span title="绘制">**Draw**</span>。
2. 检查 <span title="保留端点">**Keep endpoints**</span> 与 <span title="控制点像素">**Controls px**</span>，点击 <span title="预览">**Preview**</span>。参见[视频第 3 章第 11 讲 · 14:52](https://www.youtube.com/watch?v=qmZ_DdPTUTk&t=892s)。
3. 在视频区域按住左键，沿希望的空间路径画出一笔。
4. 松开左键，等待后台生成逐帧预览。
5. 检查两端衔接及各帧分配；不合适时 Ctrl + Z 撤回一笔或重新绘制。
6. 必要时切到 <span title="重分布">**Redistribute**</span> 调整沿路径的点分配；最后 <span title="应用">**Apply**</span>。

中键拖动及 Ctrl + 滚轮保留画面平移、缩放操作。绘制时切帧、移出画布或隐藏画布会中止尚未完成的笔画；应完成一笔后再导航。

两次预览的最大偏移分别为 9.46 和 3.62 像素。这个数值衡量预览与原轨迹的差异。判断哪条轨迹更准确，还要对照原画面中的目标位置。

![Fig 10-1](../figures/Fig_10-1_redraw.png)\
*Fig 10-1 同一对端点在第 18 帧的两种预览。左侧直接连线越过转弯，右侧沿原路径重绘。*

### 10.3.2 参数与效果

| 参数 | 初始值 | 效果 |
| --- | --- | --- |
| <span title="保留端点">**Keep endpoints**</span> | 勾选 | 将新路径两端接回原段首尾位置，并保持首尾逐帧位置 |
| <span title="控制点像素">**Controls px**</span> | 1，允许 0–100 | 重绘后用于选取可编辑锚点的几何容限；增大仅减少控制点数量，不简化笔画或改变已重采样的逐帧位置 |

一笔重绘作用于整个所选段，不根据笔画是否只覆盖其中一小部分自动缩小范围。局部错误应先缩小 A/B。输入笔画方向与时间方向相反时，程序根据端点距离选择更合适的方向。

保留鼠标移动采集到的笔画曲折，仅去除连续重复点，并按是否勾选 <span title="保留端点">**Keep endpoints**</span> 复选框设置是否连接到原段首尾。鼠标移动速度不作为目标运动速度。程序按原轨迹的相对累计弧长，把原帧位置映射到新笔画；原路径几乎没有长度时按顺序分配。逐帧点数不增加，是否足以表达鼠标绘制曲线的精细程度由段内帧数决定。锁定点保留，因此它们与新路径不一致时，局部可能出现折返或突变，需要检查。

<span title="绘制">**Draw**</span> 不补齐缺帧，但一笔路径可覆盖所选范围内的已有点；有大段缺失时，不应把重绘连线当作缺失时段已经获得观测。

> **示例**　目标绕过障碍，原识别却把两侧连成直线。选择绕行前后范围，保留端点后画出 U 形路线。预览会把原帧数映射到 U 形路径，而不是按鼠标画 U 形时的快慢生成速度曲线。

> **示例｜保留急转弯处的路径**

<span title="操作：">**Op：**</span> <span title="拖尾拾取">**Pick trail**</span> 定位错误段，在 <span title="设置">**Set**</span> 模式下用 A/B 记录可靠两端。少量局部错误用 <span title="编辑">**Edit**</span> 拖出转弯锚点；整段走向错误用 <span title="绘制">**Draw**</span> 画出实际路径。先确认形状，再按需要使用 <span title="重分布">**Redistribute**</span>，<span title="应用">**Apply**</span>。

**效果：** 中间帧重新落在编辑路径上。若没有 <span title="填补缺帧">**Fill gaps**</span>，不新增原来不存在的帧记录；若采用 <span title="重分布">**Redistribute**</span>，速度分配会随模型改变。

## 10.4 轨迹平滑 平滑

### 10.4.1 规程与实时预览

选中 ID 和局部范围后切到 <span title="平滑">**Smooth**</span>。修改算法或参数会自动预览，连续输入约 180 ms 合并后后台计算；<span title="预览">**Preview**</span> 也可手动触发重算。<span title="应用">**Apply**</span> 才写入结果。

同一轮参数调整以该轮拟合前轨迹为基准，避免每改一个数值就再叠加一次平滑。若先进行了手工曲线修改，后续平滑可基于修改后的预览。<span title="丢弃">**Discard**</span> 返回该预览开始前的工作位置。

### 10.4.2 算法

| 平滑算法 | 原理 | 主要参数 | 适用效果与限制 |
| --- | --- | --- | --- |
| <span title="中位数">**Median**</span> | 在局部窗口分别取 x、y 中值 | <span title="窗口">**Window**</span> | 去除孤立突跳；可能削弱短促但真实的运动 |
| **Savitzky-Golay** | 对滑动窗口拟合低阶多项式 | <span title="窗口">**Window**</span>、<span title="顺序">**Order**</span> | 平滑连续噪声并保留一定局部趋势；不是保证位置正确的预测器 |
| <span title="平滑样条">**Smoothing spline**</span> | 在数据贴合与曲线平滑之间使用正则化平衡 | <span title="强度">**Strength**</span> | 连续平滑；较大值抑制更多曲折，少于五点的小段保留 |
| <span title="简化控制点">**Simplify controls**</span> | 以几何容限简化路径，再作有序投影 | <span title="容差">**Tolerance**</span> | 减少几何细碎变化；减少控制结构，不减少逐帧记录数量 |

### 10.4.3 参数

| 控件 | 初始值与范围 | 含义 |
| --- | --- | --- |
| <span title="窗口">**Window**</span> | 7，允许 3–501 | 局部窗口帧数；计算时限制为段内可用的有效奇数 |
| <span title="顺序">**Order**</span> | 2，允许 1–5 | **Savitzky-Golay** 多项式阶数，实际不超过窗口允许值 |
| <span title="强度">**Strength**</span> | 1，允许 0–10000 | 样条正则化力度；0 保留输入，增大趋于更平滑；不是百分数 |
| <span title="容差">**Tolerance**</span> | 1，允许 0–10000 | 简化及明显转弯判断使用的像素容限 |
| <span title="最大像素">**Max px**</span> | 10，允许 0–10000 | 每点最大允许位移；0 表示不允许改变位置，不表示取消上限 |
| <span title="保留折角">**Keep corners**</span> | 勾选 | 保护明显转弯点；错误尖刺也可能被当作转弯保护 |
| <span title="稳定坐标">**Stabilized**</span> | 不勾选 | 先进入 <span title="视野">**Camera**</span> 补偿坐标平滑，再映回每帧原图坐标 |

不适用当前算法的参数不参与该算法的核心计算。例如 <span title="中位数">**Median**</span> 不由 <span title="强度">**Strength**</span> 控制平滑力度，改变 <span title="强度">**Strength**</span> 后不能据此要求 <span title="中位数">**Median**</span> 结果改变。

### 10.4.4 保护规则与稳定坐标

<span title="平滑">**Smooth**</span> 不增加帧，不跨实际缺帧进行连续平滑。每个连续段端点、<span title="锁定">**Lock**</span> 点以及启用 <span title="保留折角">**Keep corners**</span> 时识别的明显转弯受到保护。

<span title="稳定坐标">**Stabilized**</span> 要求开启 <span title="视野补偿">**Camera compensation**</span>。勾选时，平滑计算与 <span title="最大像素">**Max px**</span> 使用稳定坐标。清除时，平滑计算与 <span title="最大像素">**Max px**</span> 使用各帧原图坐标。两种情况下，开启 <span title="视野">**Camera**</span> 补偿的画布都会显示补偿后的预览。状态中的位移统计和 <span title="应用">**Apply**</span> 写入的框中心使用原图坐标。参见[视频第 4 章第 21 讲 · 33:13](https://www.youtube.com/watch?v=okAY-_67r7o&t=1993s)。

> **示例**　蜜蜂基本静止，但视野轻晃。直接对源坐标强平滑可能把真实视野位移当作标记噪声；先建立可靠 <span title="视野">**Camera**</span> 补偿并选 <span title="稳定坐标">**Stabilized**</span>，可在稳定参考系中处理剩余抖动。

> **示例｜去单点毛刺**　某点偏离邻域 8 px，使用 <span title="中位数">**Median**</span>、<span title="窗口">**Window**</span> = 5、<span title="最大像素">**Max px**</span> = 10。若 <span title="保留折角">**Keep corners**</span> 保护了该尖刺，先检查其是否真实转向，再决定关闭该项。不能只为获得光滑线条而删除可辨的真实转弯。

> **示例｜减少静止目标的位置抖动**

<span title="操作：">**Op：**</span> 先逐帧确认尖刺不是实际运动。选择局部 <span title="平滑">**Smooth**</span>，先以较小 <span title="窗口">**Window**</span>、有限 <span title="最大像素">**Max px**</span> 预览 <span title="中位数">**Median**</span> 或 **Savitzky-Golay**；必要时调整 <span title="保留折角">**Keep corners**</span>。若整个位置有一致偏移，先或后使用 <span title="变换">**Transform**</span> 单独纠正整体偏移。

**效果：** 平滑处理随机局部变化，<span title="变换">**Transform**</span> 处理系统性偏移。二者作用不同，不宜用过强平滑弥补错误的整体位置。

## 10.5 沿轨迹重新分配 重分布

### 10.5.1 目的与共同约束

<span title="重分布">**Redistribute**</span> 保持当前路径，改变“哪一帧位于路径的哪个位置”。它与 <span title="平滑">**Smooth**</span> 的差别是：<span title="平滑">**Smooth**</span> 主要改变几何形状，<span title="重分布">**Redistribute**</span> 主要改变沿路径的运动进度。

保留原帧号集合、时间顺序、段端点及锁定点；缺帧两侧分别处理。锁定点同时构成分配区间的边界。各模式依据连续帧序计算，不以容器时间戳缺口拉长某一段。

路径采用当前预览逐点路径作为几何依据，因此应先用 <span title="编辑">**Edit**</span>、<span title="绘制">**Draw**</span> 或 <span title="平滑">**Smooth**</span> 修正明显错误形状，再决定是否施加速度分配模型。

### 10.5.2 参数与实时预览

| 控件 | 初始值与范围 | 适用模式 |
| --- | --- | --- |
| <span title="预设">**Preset**</span> | <span title="匀速">**Uniform speed**</span> | 四种分配模型 |
| `Influence %`（影响 %） | 50，0–100 | 所有模式，控制原分配与模型分配的融合 |
| `Acceleration %`（加速 %） | 0，−100–100 | <span title="恒定加速度">**Constant acceleration**</span> |
| `Turns %`（转弯权重 %） | 50，0–100 | <span title="考虑曲率">**Curvature-aware**</span>，控制弯道减速影响 |
| `Transition %`（过渡 %） | 50，0–100 | <span title="缓入缓出">**Ease in/out**</span>、<span title="考虑曲率">**Curvature-aware**</span> |
| <span title="首尾">**Ends**</span> | <span title="保留">**Keep**</span>，可选 <span title="停止">**Stop**</span> | <span title="缓入缓出">**Ease in/out**</span>、<span title="考虑曲率">**Curvature-aware**</span> |

参数区分两行显示；模式不使用的字段不可用。改变参数自动预览，<span title="应用">**Apply**</span> 后提交，Ctrl + Z 可在提交前逐步撤销。参见[视频第 4 章第 16 讲 · 25:53](https://www.youtube.com/watch?v=okAY-_67r7o&t=1553s)。

### 10.5.3 影响的数学含义

记原点在路径上的累计距离为 `s原`，所选模型给出的累计距离为 `s模型`，`a = Influence / 100`：

$$
s_{\text{新}} = (1-a) \times s_{\text{原}} + a \times s_{\text{模型}}
$$

程序在路径上取 `s新` 对应的位置，不直接对二维坐标作线性平均。这样中间力度仍沿路径移动，不会把弯道两侧平均成穿过内侧的直线。

- 0%：逐点保留原位置。
- 100%：完全采用模型分配。
- 50%：原进度与模型进度各占一半。

### 10.5.4 匀速

按帧进度在路径弧长上均匀分布。对于连续帧段，100% <span title="影响">**Influence**</span> 时每相邻帧经过相同路径长度。参见[视频第 4 章第 19 讲 · 29:40](https://www.youtube.com/watch?v=okAY-_67r7o&t=1780s)。

> **示例**　五个连续帧沿直线路径的原位置为 0、10、20、60、100 px。<span title="匀速">**Uniform speed**</span>、<span title="影响">**Influence**</span> = 100% 后为 0、25、50、75、100；50% 后为 0、17.5、35、67.5、100。

在弯曲路径上，相邻点间的直线距离可能略短于沿路径距离，因此不能只用连接线长度严格判断弧长是否等距。

### 10.5.5 恒定加速度

对沿路径的切向进度施加恒定加速度。设归一化帧进度 `u` 从 0 到 1，路径长度为 `L`，`b = Acceleration / 100`：

$$
\frac{s_{\text{模型}}}{L} = (1-b)u + bu^2
$$

- b = 0：匀速。
- b = +1：从静止开始加速。
- b = −1：逐渐减速到静止。
- 中间值：较弱的加速或减速。

> **示例**　五个连续帧、路径长 100 px，Acceleration = +100%、<span title="影响">**Influence**</span> = 100% 时，位置进度为 0、6.25、25、56.25、100 px。点在起点附近更密，表示起始速度较小。

这里恒定的是沿路径的切向加速度。曲线路径中速度方向也在变化，因此不保证 x/y 二阶导数恒定。该模式不能同时在段首和段尾都从静止平滑过渡；需要两端起停使用 <span title="缓入缓出">**Ease in/out**</span>。

### 10.5.6 缓入缓出

根据**段内时间位置**平滑起步和收尾，中部连接较稳定速度段。<span title="过渡">**Transition**</span> 决定两端速度过渡所占的比例；数值越大，起步和收尾影响越长。实现中的单端过渡长度约占总时段 5%–50%。

`Ends = Stop` 要求两端模型速度为零；<span title="保留">**Keep**</span> 使用原路径端点附近的估计速度作为边界参考，并进行限制和整体归一化。<span title="保留">**Keep**</span> 不应理解为无条件精确保留任意原始端点速度。

> **示例**　目标在一段路线起点停留后起飞，终点又逐渐停下，可选 <span title="缓入缓出">**Ease in/out**</span>、<span title="首尾">**Ends**</span> = <span title="停止">**Stop**</span>。中间即使有弯道，本模式也不会只因该处弯曲就额外减速；减速主要发生在帧段两端。

### 10.5.7 考虑曲率

根据**路径的弯曲位置与程度**降低局部模型速度，并在直段与弯段间平滑过渡。相同时间步下，弯道附近分配更多、更密的点，直段分配更疏。

- <span title="转向">**Turns**</span> 增大：急弯对分配的影响增强。
- <span title="过渡">**Transition**</span> 增大：更强地限制直段与弯段之间的速度突变，使减速、加速过渡扩展。
- <span title="首尾">**Ends**</span> = <span title="停止">**Stop**</span>：要求两端模型速度为零。
- <span title="首尾">**Ends**</span> = <span title="保留">**Keep**</span>：不强制两端停止；此模式不据此精确复制原轨迹端点速度。

算法从路径估计平滑曲率，构建随曲率降低的速度上限，再从前后两个方向限制加速度变化并按总帧时长归一化。它是几何驱动的分配模型，不识别昆虫动力学参数。

> **示例**　一条中间急转、两侧较直的轨迹，适合观察 <span title="考虑曲率">**Curvature-aware**</span> 的预览。即使急弯位于整段的 70% 处，密集点也会出现在弯道附近；<span title="缓入缓出">**Ease in/out**</span> 则主要根据起止时间减速，不能替代这一行为。

### 10.5.8 模式选择对照

| 需要的分配假设 | 选择 | 不适合直接推出的结论 |
| --- | --- | --- |
| 整段沿路径速度一致 | <span title="匀速">**Uniform speed**</span> | 不证明目标实际匀速 |
| 单方向加速或减速 | <span title="恒定加速度">**Constant acceleration**</span> | 不证明转弯时二维加速度恒定 |
| 起点和终点平滑起停 | <span title="缓入缓出">**Ease in/out**</span> | 不保证弯道自动减速 |
| 急弯慢、直段快，并平滑衔接 | <span title="考虑曲率">**Curvature-aware**</span> | 不证明存在恒定功率或特定生物力学机制 |

四种模式改变的是人工选定的运动假设，不恢复缺失的实测速度。用于后续速度、加速度或行为统计前，应保留来源并区分观测与人工重分配结果。

## 10.6 轨迹整体变换 变换

### 10.6.1 参数与规程

1. 选中 ID 和整个或局部帧段，选择 <span title="变换">**Transform**</span>。
2. 检查默认中心；初次进入时为该段路径包围盒中心。参见[视频第 4 章第 18 讲 · 28:10](https://www.youtube.com/watch?v=okAY-_67r7o&t=1690s)。
3. 输入 X/Y offset，或设置 <span title="标尺">**Scale**</span>、<span title="旋转">**Rotate**</span>。需要指定旋转中心时使用 <span title="中心 X">**Center X**</span>/Y 或 <span title="拾取中心">**Pick center**</span> 后在视频中点击。
4. 检查实时预览及两端与范围外轨迹的衔接。
5. <span title="应用">**Apply**</span> 提交，或 <span title="丢弃">**Discard**</span> 丢弃。

| 控件 | 单位与初始含义 |
| --- | --- |
| <span title="X 偏移 / Y 偏移">**X offset / Y offset**</span> | 源图像素；正值分别向右、向下 |
| <span title="中心 X / 中心 Y">**Center X / Center Y**</span> | 缩放与旋转中心的源图坐标 |
| `Scale %`（缩放 %） | 100 为原大小；允许 0.01–100000 |
| `Rotate °`（旋转 °） | 0 为不旋转；正值在原图中逆时针 |
| <span title="拾取中心">**Pick center**</span> | 下一次视频内点击设置中心 |
| <span title="重置">**Reset**</span> | 偏移和角度归零，<span title="标尺">**Scale**</span> 恢复 100；保留中心 |

变换顺序是：以中心缩放、旋转，再应用 XY 偏移。同一轮参数相对该轮变换前轨迹计算，反复改输入不累加同一变换。<span title="锁定">**Lock**</span> 点保留；范围外记录不变。

### 10.6.2 实际效果

> **示例｜平移**　整段标注偏右 8 px、偏上 3 px，设置 <span title="X 偏移">**X offset**</span> = −8、<span title="Y 偏移">**Y offset**</span> = +3。所有未锁定的选定帧中心按该偏移移动，框 <span title="宽/高">**W/H**</span> 不变。

> **示例｜缩放**　<span title="中心">**Center**</span> 为 `(500, 300)`，点 `(520, 300)` 在 <span title="标尺">**Scale**</span> = 150% 后变为 `(530, 300)`；这是路径距中心放大，不是把框宽高放大到 150%。

> **示例｜旋转**　同一中心，点 `(520, 300)` 逆时针旋转 90° 后约为 `(500, 280)`。源图 y 向下，因此逆时针转到中心上方。

<span title="变换">**Transform**</span> 不自动在范围外创建平滑衔接。局部整体平移可能在两端产生跳变，需要扩大过渡范围或使用 <span title="编辑">**Edit**</span> 检查接点。

应用前记下区间两端的帧号。应用后依次检查首帧、中间帧、末帧和紧邻区间外的一帧，以确认变换范围。

![Fig 10-2](../figures/Fig_10-2_pose-transform.png)\
*Fig 10-2 左侧只移动框，右侧同时移动框和关键点。对照框中心与各点的相对位置。*
