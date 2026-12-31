# 14 镜头运动补偿

[返回总目录](00_操作手册.md)

## 14.1 选择参考画面与背景锚点

<span title="视野">**Camera**</span> 将不同帧中的静止背景配准到同一参考画面，使目标位移可以相对于背景测量。选择清晰、覆盖测量区域的帧作为参考。将锚点分散放在与测量对象共面的固定纹理上，另留至少一处纹理用于检查。参见[视频第 6 章第 22 讲 · 36:28](https://www.youtube.com/watch?v=LINzExS79sU&t=2188s)。

定位到相隔较远的两帧。先在原始画面中观察一处固定纹理的位置，再在 <span title="固定画布">**Fixed canvas**</span> 中比较补偿后的位置。正确配准时，该纹理在画布上保持稳定，目标相对它的位移仍然可见。

对象框、<span title="锚点">**Anchor**</span> 的原始观测仍按对应源画面的像素保存。显示、点选和拖动通过画布映射回写源坐标；屏幕像素不是直接用于分析的坐标。参考帧是共同空间的定义，不必是视频第一帧，也不表示其前后的相机静止。

## 14.2 面板控件与手工关键帧

### 14.2.1 控件位置与作用

在主命令栏打开 <span title="标定→ 视野">**Calibrate→ Camera**</span>。与 <span title="标尺">**Scale**</span> 共用标定标签；右侧入口为 <span title="复核视野">**Review Camera**</span>。下表用英文控件名便于与翻译界面对照。

| 控件 | 实际作用 |
|---|---|
| <span title="启用">**Enable**</span> | 启用补偿；关闭保留 <span title="锚点">**Anchor**</span> 数据，使用未补偿源画面，不等于 <span title="清空">**Clear**</span> |
| <span title="锚点">**Anchor**</span> | 三态显示选项；只改标记可见性，不增删或验证观测 |
| <span title="HUD 比例">**HUD / HUD scale**</span> | 显示 <span title="视野">**Camera**</span> 辅助信息；<span title="HUD 比例">**HUD scale**</span> 调整运动箭头的长度比例，不是字体大小；HUD 与 <span title="显示设置">**Display**</span> → HUD → <span title="视野">**Camera**</span> 对应 |
| <span title="设置锚点">**Set anchor**</span> | 按名称选择操作槽位；空白取消选择；删除其他槽位后保留原有名称 |
| <span title="锁定">**Lock**</span> | 清除选中并锁定画布 <span title="锚点">**Anchor**</span> 编辑；重新选择槽位可解锁；不是所有表格或自动操作的永久锁 |
| <span title="添加">**Add**</span> | 添加当前关键帧，可能带入插值初值，仍需对照真实图像核实 |
| <span title="删除">**Delete**</span> | 根据表格选区删除观测、关键帧、<span title="锚点">**Anchor**</span> 槽位，或归零位移 |
| <span title="清空">**Clear**</span> | 清除整组 <span title="视野">**Camera**</span> 运动证据 |
| <span title="启用锚点数">**Enabled slots**</span> | 启用前 1–8 个锚点槽位；超出数量的观测保留、灰显，可以重新启用 |
| <span title="模型">**Model**</span> | <span title="自动">**Auto**</span> 或允许的最高模型复杂度，含义见 14.8 |
| <span title="轨迹">**Track**</span> | 跟踪当前选中的一个背景 <span title="锚点">**Anchor**</span> |
| <span title="估计">**Estimate**</span> | 用相邻画面的整体位移预填关键帧 |
| <span title="阈值">**Threshold**</span> | 位移阈值，单位 px；用于相关运动提示、<span title="估计">**Estimate**</span> 和低位移冗余观测清理，不能替代 <span title="复核视野">**Review Camera**</span> 的点击误差设置 |
| <span title="复核视野">**Review Camera**</span> | 设置测量区域、点击误差、ROI 分歧及参考关键帧；悬停查看当前帧诊断 |

状态分开显示实际应用与当前配置。例如关闭补偿后可显示 `Actual: Off · Configured: Perspective · Ref F1234 · 199 keys`；已保存 <span title="锚点">**Anchor**</span> 仍保留，但当前不应用。<span title="自动">**Auto**</span> (<span title="关闭">**Off**</span>) 不表示已验证没有相机运动。<span title="启用锚点数">**Enabled slots**</span> 表示当前启用槽位上限，而关键帧标题中的观测数是该帧启用槽位内的实际观测数，两者可以不同；超出当前上限的观测保留且灰显。开关以选中高亮显示，不适用控件灰显，不把禁用误认为数据不存在。<span title="参考">**Reference**</span> 必须来自实际定义的共同参考帧而非机械取第一条关键帧。<span title="复核视野">**Review Camera**</span> 的诊断不应被表格刷新覆盖。

<span title="锚点">**Anchor**</span> 全选时，各页都显示画面锚点和进度条 `+`。半选（默认）时，各页显示画面锚点，只有 <span title="标定">**Calibrate**</span> 在最上层时显示 `+`。不选时隐藏画面锚点，`+` 仍在 <span title="标定">**Calibrate**</span> 下显示。<span title="标尺">**Scale**</span> 与 <span title="视野">**Camera**</span> 两个子页遵循同一规则。画面锚点还受 <span title="启用">**Enable**</span> 控制。

### 14.2.2 建立参考关键帧

1. 勾选 <span title="启用">**Enable**</span>，模型先保持 <span title="自动">**Auto**</span>，按可持续辨认的固定特征设置槽位数。只有平移证据时可从一个点开始；一个点不能验证“没有旋转或缩放”。
2. 跳到清楚、能看到研究区域和固定参照物的帧。在 <span title="设置锚点">**Set anchor**</span> 选槽位1，点击墙角、刻度交点等静止背景特征。可拖动选中点或用方向键精调。避免昆虫、反光、阴影和会移动的物体。
3. 用槽位2、3……设置分散在同一研究平面上的其他背景点。锚点应尽量覆盖目标活动和标尺所在区域，集中在一角的几个点不能很好约束远处。
4. 在表格和 <span title="复核视野">**Review Camera**</span> 中核对 <span title="几何参考关键帧">**Geometry reference keyframe**</span>。共同参考帧固定后，增加更早的关键帧不会自动切换参考帧。
5. <span title="添加">**Add**</span> 可建立带有插值初值的关键帧。只有实际看过该帧并确认位置，才可把这些点当作直接观测；重复生成插值点不能提供独立验证证据。

### 14.2.3 补关键帧与连接新增 锚点

1. 跳到另一帧，同一槽位始终点击**同一个物理背景点**。可先沿时间完成一个槽，也可逐关键帧完成所有可见槽。
2. 遮挡时留空，不用相似纹理顶替。新增或接替的 <span title="锚点">**Anchor**</span> 应有与旧 <span title="锚点">**Anchor**</span> 共同可见的关键帧，才能接入共同参考空间；完全不重叠的两组点不能仅凭各自轨迹确定相互位置。
3. 平稳运动可以使用较稀疏关键帧，但必须检查中间画面。旋转、变焦、抖动及遮挡前后需要更密的真实观测。某槽的插值位置不等于它在该帧有独立观测。
4. 检查视频首尾以及各 <span title="锚点">**Anchor**</span> 进入或离开画面的时刻。请根据配准状态和可见参照判断测量范围，仅凭网格可见无法确认画面有足够的配准证据。

### 14.2.4 表格、精调和删除

每列对应一个关键帧，表头为 `Key n [帧号] (观测数)`。每个 <span title="锚点">**Anchor**</span> 有位置和相对上一关键帧的位移。单击单元格或列标题跳转并居中，双击坐标或位移可输入整数像素 `x, y`。未修改的亚像素观测、自动跟踪结果及内部矩阵保留计算精度。双击列标题可更正帧号，仅在确认原观测属于目标帧时使用。

滚轮横向浏览，Alt＋滚轮纵向浏览；各列共用列宽。

| 选中后按 Delete | 结果 |
|---|---|
| 某个位置单元格 | 清除该槽在该帧的观测 |
| 整列标题 | 删除该关键帧 |
| <span title="锚点">**Anchor**</span> 位置行的行标题 | 删除该槽，影响多个关键帧 |
| 只有位移单元格 | 把所选位移归零，实际改变位置记录，不是清除观测 |

<span title="清空">**Clear**</span> 清除全部运动证据。误操作用 <span title="历史">**History**</span> <span title="撤销">**Undo**</span>/<span title="重做">**Redo**</span>；保留原文件。<span title="锁定">**Lock**</span> 主要防止画布误触，并不禁止所有表格、估计或删除操作。

## 14.3 自动建立锚点与估计镜头运动

### 14.3.1 轨迹单个背景特征

1. 启用 <span title="视野">**Camera**</span>、打开视频，在清楚的起始帧选择已有 <span title="锚点">**Anchor**</span>，点 <span title="轨迹">**Track**</span>。<span title="追踪">**Tracking**</span> → <span title="运动追踪">**Track Motion**</span> 显示 `Target: Anchor N`。
2. 按[第 5 章](05_Tracking操作说明.md)选背景模板，核对模板区、搜索区和 <span title="标记偏移">**Mark offset**</span>。模板中心与目标 <span title="锚点">**Anchor**</span> 不同是允许的，但最终偏移点必须对应同一固定特征。参见[视频第 6 章第 25 讲 · 39:27](https://www.youtube.com/watch?v=LINzExS79sU&t=2367s)。
3. 选方向、搜索方式和匹配阈值，<span title="自动运行">**Run Auto**</span>。背景模板在原视频上匹配，不以已经稳定的图像再次生成“原始”证据。
4. 失配时 <span title="暂停">**Pause**</span>，点 Correct，再点正确 <span title="锚点">**Anchor**</span> 位置，随后 <span title="继续">**Resume**</span>。需要换模板时用 <span title="添加模板">**Add Template**</span> 或 Alt＋Shift＋左键。<span title="视野">**Camera**</span> 跟踪中的 Alt＋左键不写入物体标注，不应替代 Correct。
5. <span title="完成">**Finish**</span> 将本次跟踪提交为一次 <span title="视野历史">**Camera History**</span> 修改；<span title="取消">**Cancel**</span> 恢复进入跟踪前状态。Ctrl＋Z/Y、当前点或范围删除在会话内工作。检查本槽的关键帧和中间帧后，再对其他槽重复。

Camera Track 不生成物体 <span title="轨迹 ID">**Track ID**</span>，不修改其他个体标注。<span title="类别">**Class**</span> 和 <span title="辅助">**Assist**</span> 不作为对象检测参数使用，<span title="辅助">**Assist**</span> 禁用。活动会话中部分槽管理入口锁定，避免目标槽改变；其他槽和未修改帧保留。<span title="完成">**Finish**</span> 后仍要 <span title="保存">**Save**</span>，才能保存到文件。

### 14.3.2 估计整体平移

<span title="估计">**Estimate**</span> 通过相邻图像相关性估计平移，按 <span title="阈值">**Threshold**</span> 预填关键帧，适合纹理稳定、主要平移的视频。它可能受大面积前景运动影响，需要核对固定背景。即使生成多个槽的点，也不是多个独立特征的实际跟踪，不能据此证明旋转、变焦或透视。参见[视频第 6 章第 26 讲 · 42:07](https://www.youtube.com/watch?v=LINzExS79sU&t=2527s)。

点击 <span title="阈值">**Threshold**</span> 标签可确认清理低位移冗余观测。运动边界、槽位交接和独立验证点不要随意清理。以固定背景稳定、标注与目标对齐作为验收依据；目标轨迹变直本身不是补偿正确的证据。

## 14.4 显示方式、网格与标尺绑定

在 <span title="显示设置">**Display**</span> → <span title="画面几何">**View Geometry**</span> 二选一：

- <span title="固定画面">**Fixed video**</span> 将原视频固定在查看窗口。<span title="坐标轴">**Axis**</span>、<span title="网格">**Grid**</span> 和固定参照随背景运动，适合对照原画面。
- <span title="固定画布">**Fixed canvas**</span> 将背景稳定在共同的扩展画布上，便于观察相对于实验场地的运动。

在显示设置 → 画面几何中选择 <span title="固定画布">**Fixed canvas**</span>。<span title="旋转">**Rotate**</span> 的正角度为顺时针。在标记表放置 +X 或 +Y 后可选 <span title="按原点坐标轴摆正">**Align to Origin**</span>，使原点处 X 轴正向水平向右。透视下，与原点相距较远的方向箭头在画面中可能并不水平。视频、网格和叠加层同步变换，拾取反算至原像素。`cpu_frames` 和 `mpv_gl` 均支持固定画布、旋转、摆正和平面校正。<span title="旋转">**Rotate**</span> 与 <span title="按原点坐标轴摆正">**Align to Origin**</span> 可直接互相切换，也可以同时关闭。

<span title="平面校正">**Rectify plane**</span> 按已应用的二维标定统一横纵方向每厘米的像素数，使标定平面上的正方形在画面中呈正方形。<span title="局部尺度场">**Local field**</span> 使用保存的测量域中可逆的部分，域外留黑。<span title="一维标尺">**Ruler 1D**</span> 缺少横向尺度，此选项禁用。校正作用于预览和导出画面，保留原始标注、物理坐标和配准结果。缩放和平移只改变查看范围。

<span title="网格">**Grid**</span> 的显示需要有效 <span title="标尺">**Scale**</span> 以及当前帧到标尺定义平面的有效映射。单纯换 <span title="视野">**Camera**</span> 模式名称不应抹去同一源图片上已经完成的厘米模型：若全部原始标尺证据确实属于一个明确源帧，模型仍是该源图片的像素到厘米映射，<span title="视野">**Camera**</span> 只改变如何到达该平面。多帧拼合的标尺或不清楚的绑定则必须从原始观测重新注册，不能免检。

若一根标尺完整定义于同一张已核验的源画面，<span title="视野">**Camera**</span> 指纹变化时可保留该画面的原标尺映射。保留模型不保证任何 <span title="视野">**Camera**</span> 都有效；若当前帧或标尺源帧的注册实际失效，应保留源画面与诊断，不伪造单位矩阵或厘米网格。<span title="网格范围">**Grid coverage**</span>、测量区域、裁剪及 HUD 取样仍按 <span title="标尺">**Scale**</span> 设置，见第13章。参见[视频第 6 章第 27 讲 · 45:43](https://www.youtube.com/watch?v=LINzExS79sU&t=2743s)。

## 14.5 验证补偿结果

在参考帧、运动最大的帧和相邻关键帧之间，比较同一处未参与拟合的背景纹理。补偿后该位置应保持稳定。若只有个别锚点偏移，检查其跟踪记录。若误差随画面位置系统性变化，检查旋转、缩放和视差。

> **示例｜平移补偿后的位移**

当相机运动只引起水平平移时，背景向右移动 20 px，目标向右移动 25 px。扣除背景位移后，目标相对背景向右移动 5 px。存在旋转或缩放时，应使用该帧的完整坐标变换。

在墙上选择不随目标运动的凹痕或笔迹。将几处锚点分散到画面不同位置，另留一处纹理做独立检查。切换补偿显示时，比较这处纹理相对网格的位置。画面边缘的空白可能来自整幅图像的平移或旋转，不能据此判断补偿好坏。参见[视频第 6 章第 23 讲 · 37:18](https://www.youtube.com/watch?v=LINzExS79sU&t=2238s)。

![Fig 14-1](../figures/Fig_14-1_camera-compensation-check.png)\
*Fig 14-1 三个锚点分布在不同位置。另选一处固定纹理，用它相对网格的位置核验补偿效果。*

暂停在同一帧切换补偿，先确认显示状态。随后跳到镜头发生位移的帧，检查未参与拟合的固定纹理。若近处吻合、远处偏移，检查锚点分布和景深差异。

## 14.6 时间基准、配准失败与恢复

Placement frame 是编辑发生帧，<span title="观测帧">**Observation frame**</span> 是各点原始观测帧，Camera keyframe 是背景 <span title="锚点">**Anchor**</span> 记录帧，<span title="几何参考帧">**Geometry reference frame**</span> 定义共同空间，PTS 是源画面的呈现时间。例：参考帧100、标尺在500放置，应保存500的源像素和时间，再计算500到共同空间的映射，不能拿已注册点再当源点重复变换。参见[视频第 6 章第 24 讲 · 38:29](https://www.youtube.com/watch?v=LINzExS79sU&t=2309s)。

插值优先按源 PTS 确定插值权重，缺少 PTS 时使用可信 FPS 并记录时间来源。<span title="视野">**Camera**</span> 帧号始终指解码画面，不是隔行视频的场序号；导出倍速也不会改写原始观测帧。关于50i、VFR、<span title="速度">**Speed**</span>、<span title="导出时间">**Video timing**</span> 及声音同步，见[第 17 章](17_导出标注视频.md#17-导出带标注的视频)。

有效支持关键帧间可正常插值，这与恢复坏关键帧缺口不同。内部坏帧恢复同时受**最多2个缺失画面、支持间隔不超过150 ms**限制；首尾最多外延1个画面，且不超过150 ms、相邻支持位姿在 ROI 的变化不大于点击误差尺度，才允许 `bounded_hold`。因此首个观测在11帧时，不能用这条规则自动证明1–10帧。

仍失败时只有受影响帧标为 `source_fallback` 或 `unregistered`，保留源像素；后续有效帧可以继续。`observed`、`reestimated`、`interpolated`、`interpolated_short_gap`、`bounded_hold` 等来源应随最终解保留。厘米速度等连续指标不能跨无效缺口计算，<span title="局部尺度场">**Local field**</span> 也不能修复 <span title="视野">**Camera**</span> 配准失败。

扩展画布预算、可见边界等显示失败不同于 <span title="视野">**Camera**</span> 单帧矩阵失效。可使用安全裁剪或源画面回退，同时给出真实状态；无法可靠映射的物理叠加不能继续伪装有效。长段失败应先复核证据和算法解释，再考虑有依据的参数调整。

## 14.7 保存与核验

### 14.7.1 编辑求解，分析读取最终解

直接 <span title="锚点">**Anchor**</span>、表格和设置修改进入工作数据及 <span title="历史">**History**</span>；<span title="轨迹">**Track**</span> 要先 <span title="完成">**Finish**</span>。<span title="保存">**Save**</span>/<span title="另存为">**Save as**</span> 时，编辑器将选定 <span title="视野">**Camera**</span> 的最终逐帧矩阵、实际模型和质量状态一起写进 SQLite 的 <span title="视野">**Camera**</span> 元数据。原始 <span title="锚点">**Anchor**</span>、参考帧、配准策略与观测证据同时保留。无效帧保存为明确无效结果，不能为完成保存补一个看似有效的单位变换。

最终 <span title="视野">**Camera**</span> 解带有源帧范围、范围依据、输入证据指纹、矩阵校验和及包含模型/质量的完整结果校验和。优先使用验证过的解码画面总数或完整 PTS 范围；未验证时明确记录 declared frame count 等来源。超出真实源范围的 <span title="锚点">**Anchor**</span> 不能反过来把视频总帧数扩大成合法范围。

分析程序只读取、校验并应用保存的矩阵；不再次选模型或拟合 <span title="锚点">**Anchor**</span>。缺少快照、输入已改变或结果损坏时，分别报告 `missing_saved_camera_solution`、`stale_saved_camera_solution`、`invalid_saved_camera_solution`，不静默重算。<span title="视野">**Camera**</span> 关闭时，单位映射是明确的合法选择。只有启用但尚未放置 <span title="锚点">**Anchor**</span> 的编辑中项目可以保留未完成状态，其厘米分析仍不可伪装为已完成。

### 14.7.2 核对配准范围

缺少逐帧 <span title="视野">**Camera**</span> 解时，在 Reviewer 中核实参考帧、<span title="锚点">**Anchor**</span> 和模型后另存副本。分析端只读取已保存的结果。

修改 <span title="视野">**Camera**</span> 前后，应分别检查首尾帧、锚点交接位置和研究区域。比较 <span title="标尺">**Scale**</span>、<span title="原点">**Origin**</span> 与固定参考点的映射，核对无效帧是否影响分析窗。

例如，项目的首个 <span title="视野锚点">**Camera Anchor**</span> 在第 11 帧，<span title="标尺">**Scale**</span> 定义于第 1 帧。仅更新 <span title="标尺">**Scale**</span> 应先保留已保存 <span title="视野">**Camera**</span>；更改配准策略 可能让1–10帧无注册支持。应对照源视频补真实首帧观测或明确裁定这些帧不可用，不能复制11帧坐标充当1帧的点选。这个注册问题不证明 <span title="单应性">**Homography**</span> 长度、角度约束本身无法拟合。

### 14.7.3 保存与导出前检查

即使还没有目标框，也可以先建立锚点，用 <span title="另存为">**Save as**</span> 保存 SQLite 标注文件。重新打开文件后，核对参考帧、关键帧数量和同一帧上的锚点位置。修改 <span title="相机复核设置">**Review Camera**</span> 后，可在 <span title="历史">**History**</span> 中单独撤销或重做这一步。

<span title="估计">**Estimate**</span> 生成的各点共用同一个平移量。即使各点相对位置稳定，估计结果也可能逐渐偏离画面。请另选一处固定笔迹或墙面纹理作独立核对。若出现漂移，返回可靠帧重新标记或追踪，逐段复核后再用于测量。

1. 在首、中、尾及遮挡、变焦、剧烈运动附近确认同一背景和实际 <span title="锚点">**Anchor**</span> 身份；检查关键帧之间的画面。
2. 查看实际模型、未注册帧及参考帧，复核 <span title="标尺">**Scale**</span>/<span title="原点">**Origin**</span>/<span title="标记">**Marker**</span> 是否仍绑定正确源平面。
3. 在两种画布中检查框、<span title="拖尾">**Trail**</span>、<span title="坐标轴">**Axis**</span>、<span title="网格">**Grid**</span>、HUD 和鼠标选中位置；保存并重开副本，确认最终解与质量状态未变。
4. 先导出一段短片，检查画面、标注和声音是否同步。输出时间设置见[第 17 章](17_导出标注视频.md)。分析时的有效范围与标定参数见[第 22 章](22_输出数据分析指南.md)。

## 14.8 模型、公式与自动复核

| 界面控件 | 操作与检查 |
| --- | --- |
| <span title="预览视野">**Preview Camera**</span> | 找一个没参与拟合的固定背景点。切换预览并比较首、中、尾，仍明显漂移时检查锚点和运动模型。 |

### 14.8.1 各种模式解决什么问题

令共同参考像素为 $q=(x,y)^T$，当帧源像素为 $p$，<span title="视野">**Camera**</span> 的正向变换为 $p=T_f(q)$。分析注册使用逆变换 $q=T_f^{-1}(p)$。下表的点数指**同一关键帧中能连接到共同参考的不同静态 Anchor**，不是槽位总数或历史累计点数。

| 选择 | 公式与自由度 | 理论最低点数 | 用途与限制 |
|---|---|---|---|
| <span title="关闭">**Off**</span>（取消 <span title="启用">**Enable**</span>） | $p=q$，不拟合 | 无 | 固定机位或明确选择源图坐标；保留 <span title="锚点">**Anchor**</span>，不声明运动已被消除 |
| <span title="平移">**Translation**</span> | $p=q+t$；2 | 1 | 整体平移。单点平移是明确的模型假设，不能检验旋转、缩放 |
| <span title="相似变换">**Similarity**</span> | $p=sR(\theta)q+t$；4 | 2 个分离点 | 平移、旋转、等比例缩放；保持角度和形状，不含剪切 |
| <span title="仿射变换">**Affine**</span> | $p=Aq+t$；6 | 3 个非共线点 | 允许剪切与不同轴缩放，保持平行关系；适合近似仿射视野变化 |
| <span title="透视变换">**Perspective**</span> | $p=\pi(H[x,y,1]^T)$；8 | 4 个非退化布局的点，任意三点避免共线 | 同一平面的透视变化；不能消除不同深度的视差 |
| <span title="自动">**Auto**</span> | 比较上述四个运动模型，逐关键帧选择受证据支持的较简单模型 | 由候选模型决定 | 用于运动复杂程度随时间变化的素材；不是始终选自由度最高的模型 |

其中 $R(\theta)$ 是旋转矩阵，$A$ 是可逆 $2\times2$ 矩阵，$H$ 是按整体倍数等价的 $3\times3$ 可逆矩阵，$\pi([u,v,w]^T)=(u/w,v/w)$。<span title="透视变换">**Camera Perspective**</span> 与 <span title="单应性标定">**Scale Homography**</span> 同属射影变换，但前者连接两张图的像素，后者建立物理平面的厘米坐标；两者参数不能互相替代。

**Model是复杂度上限。** 例如选 <span title="透视变换">**Perspective**</span> 仍可能实际使用 <span title="平移">**Translation**</span>；选择高阶名称不会强迫缺少证据的帧使用高阶模型。查看实际解析结果而非只看下拉框选项。新 reviewed 路径中，非 <span title="平移">**Translation**</span> 模型还需要冗余独立点：<span title="相似变换">**Similarity**</span> 通常至少3点，<span title="仿射变换">**Affine**</span> 至少4点，<span title="透视变换">**Perspective**</span> 至少5点，并通过后续检查。理论最低点数只表示可能定解。

当前帧实际模型低于手选上限时，下拉框会补充显示如 `Affine (Actual: Similarity)`（仿射，实际：相似）；保存的选择仍是 <span title="仿射变换">**Affine**</span>，不会因提示而改写。参考帧、未解决和关闭状态也分别显示，不能将这些状态都解释成没有相机运动。

### 14.8.2 点击误差如何参与拟合

<span title="视野">**Camera**</span> 允许 <span title="锚点">**Anchor**</span> 在声明的点击误差范围内轻微偏离预测位置。候选比较优先保留更多一致点，支持数量相同时比较残差均方根。最终变换使用全部一致点拟合。稳健拟合可以标出明显偏离的观测，原始位置仍保留。

对候选 $T$，单点诊断残差为 $e_i=\|T(q_i)-p_i\|_2$，单位源像素。<span title="平移">**Translation**</span>、<span title="相似变换">**Similarity**</span>、<span title="仿射变换">**Affine**</span> 的一致点重拟合为对应模型的最小二乘；<span title="透视变换">**Perspective**</span> 使用完整一致点的单应求解。排除某点或残差较大仅提示复核，不等于已经证明该点是错误的；参考点误差、ROI 外推、真实视差也会产生残差。

### 14.8.3 相机复核设置与门槛

点击 <span title="复核视野">**Review Camera**</span> 打开 <span title="相机复核设置">**Camera review settings**</span>：

| 设置或检查 | 当前含义 |
|---|---|
| <span title="测量区域">**Measurement rectangle**</span> | 需要可靠注册的实际研究区域，left/top/right/bottom，单位参考像素；应覆盖分析目标和相关标尺 |
| <span title="点击误差">**Click uncertainty**</span> | 点击定位误差尺度 $\sigma$，默认1 px；训练残差与留一预测残差限值为 $3\sigma$，默认3 px |
| <span title="区域间差异">**ROI disagreement**</span> | 合格候选及留一模型在 ROI 探测位置的允许差异，默认2 px |
| <span title="几何参考关键帧">**Geometry reference keyframe**</span> | 共同参考帧，选择有可靠已保存 <span title="锚点">**Anchor**</span> 的关键帧；更改后复核依赖它的 <span title="标尺">**Scale**</span>、<span title="原点">**Origin**</span> 和 <span title="标记">**Marker**</span> |
| 空间支持 | <span title="相似变换">**Similarity**</span> 至少需要一个充分展开方向，<span title="仿射变换">**Affine**</span>/<span title="透视变换">**Perspective**</span> 需要两个；相关奇异值至少 $4\sigma$，且 ROI 外推噪声近似不大于 ROI 分歧限值 |
| 留一验证 | 有冗余点时，逐个拿走一致点重拟合，再预测该点，并比较整个 ROI 的变换；训练残差小不保证这一项通过 |
| 投影有效域 | 变换及其逆在相关 ROI 内必须可用，不跨射影地平线；奇异矩阵不作为有效注册 |

ROI 噪声近似使用锚点中心化坐标的奇异值和 ROI 相对距离估计外推敏感度；它不是完整误差协方差传播。<span title="点击误差">**Click uncertainty**</span> 虽以 $\sigma$ 命名，当前是用户声明的工程误差尺度，未经每个点击的重复测量校准，不能把默认 $3\sigma$ 解释为严格概率置信界限。参考点、当帧点和后加入 <span title="锚点">**Anchor**</span> 的误差并未全部独立建模。

根据背景特征的清晰度和重复定位误差设置 <span title="视野">**Camera**</span> 的点击误差与 ROI 允许差异，同时检查模型支持、留出预测和测量区漂移。<span title="标尺">**Scale**</span> 的点击误差独立设置。

可拟合的模型也可能缺少独立验证。歧义判断只比较符合空间支持和验证要求的候选。诊断中保留各可拟合模型间的差异，帮助判断结果对模型选择的敏感程度。

只在实际依据支持时调整误差或 ROI。把研究 ROI 缩小到 <span title="锚点">**Anchor**</span> 附近可能让诊断通过，但不能再声称远处目标也获得同等可靠的注册。

### 14.8.4 实际状态与定位问题

| 状态 | 应如何理解 |
|---|---|
| <span title="参考帧">**Reference frame**</span> | 当前是共同参考帧，单位变换属正常；不代表整个视频没有相机运动 |
| <span title="无运动">**No motion**</span> | 当前有效矩阵为单位阵，且当前不是参考帧 |
| <span title="平移">**Translation**</span> / <span title="相似变换">**Similarity**</span> / <span title="仿射变换">**Affine**</span> / <span title="透视变换">**Perspective**</span> | 当前实际采用的模型 |
| <span title="混合模型">**Mixed**</span> | 两个支持关键帧使用不同模型，当前是它们之间的插值结果 |
| <span title="未解算">**Unresolved**</span> | 当前变换不能可靠确定；不得解释为无运动 |
| <span title="关闭">**Off**</span> | <span title="视野">**Camera**</span> 关闭 |

悬停 <span title="复核视野">**Review Camera**</span> 看当前帧、实际 <span title="锚点">**Anchor**</span> 名称、逐点误差、留一误差、ROI 变化及具体失败原因。先核对同一特征和帧号，再检查空间覆盖与遮挡交接；必要时补真实观察。不会只凭误差排名自动移动或删除 <span title="锚点">**Anchor**</span>。修正后既检查问题帧，也检查邻近关键帧和远离 <span title="锚点">**Anchor**</span> 的研究区域。

修改 <span title="锚点">**Anchor**</span>、模型或参数后，在画布检查实际模型和网格。连续拖动或输入期间请等待计算完成。直接编辑进入 <span title="历史">**History**</span>，跟踪结果用 <span title="完成">**Finish**</span> 提交或用 <span title="取消">**Cancel**</span> 取消。保存时使用与当前观测相符的完整变换。
