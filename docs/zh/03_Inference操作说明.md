# 3 模型推理与批量任务

[返回总目录](00_操作手册.md)

## 3.1 目的与启动检查

<span title="推理">**Inference**</span> 使用模型产生逐帧候选，再按所选模式保存原始检测或执行稳定身份后处理。开始前核对视频、模型、类别、输出目录和设备。<span title="追踪">**Tracking**</span> 模板匹配与此模型推理为不同功能。

## 3.2 控制区

<span title="推理">**Inference**</span> 分成两个子选项卡：

- <span title="控制">**Control**</span>：输出目录、模式、<span title="设置">**Settings**</span>、<span title="批量">**Batch**</span>、<span title="选择 Raw">**Choose raw**</span>、<span title="开始">**Start**</span>/<span title="暂停">**Pause**</span>/<span title="停止">**Stop**</span>、<span title="加载">**Load**</span>、进度，以及设备、half、批大小、管线、等待时间、<span title="工作进程">**Workers**</span> 和 <span title="跟随进度">**Follow progress**</span>。
- <span title="模型">**Model**</span>：包含模型信息和 YOLO 参数。<span title="模型">**Model**</span> 下方显示模型家族、训练尺寸及 <span title="训练信息">**Training info**</span> 按钮。读取在独立进程中完成，不进行推理。只加载可信且受支持的模型。YOLO 常用 .pt，SLEAP 可用兼容的 .ckpt 或 .arpose。默认发行版不含 TensorRT，使用 .engine 需要匹配的运行环境。
- **导入 SLEAP 模型**。在「<span title="浏览">**Browse**</span> → <span title="SLEAP 模型目录">**SLEAP model folder**</span>」选择两个阶段的上级目录，或用「<span title="选择推理模型">**Choose inference model**</span>」打开任一阶段的 `training_config.yaml`，也可用「<span title="SLEAP 双阶段权重">**SLEAP checkpoints**</span>」选择权重。同一目录下的 `centroid` 和 `centered_instance` 两个子目录中都有 `best.ckpt` 时，任选一个就能自动配对。其他同名权重也适用。无法自动配对时，按提示选择第二个文件。指定新的 `.arpose` 文件名后，程序会核对 U-Net 阶段、骨架和锚点，打包成功后自动选用。目录和配置文件入口优先选择 `best.ckpt`，没有时要求每阶段只有一份权重。参见[视频第 5 章第 03 讲 · 02:33](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=153s)。

切换模型后重新读取元数据，读取进程仅使用 CPU，不占用正式推理的 CUDA 设备。读取失败或超过 45 秒时显示不可用，悬停查看原因；重新选择模型可重试。模型切换后的旧读取结果不覆盖新选择。

子标签栏右侧的 <span title="监控">**Monitor**</span> 打开非模态性能监视窗口。窗口保持在上层但不接收键盘焦点，可同时操作主界面；再次按 <span title="监控">**Monitor**</span> 或关闭监视窗口暂停采样，退出程序时停止采样线程。

监视窗口以 <span title="系统">**System**</span> 和 Reviewer 两列区分系统总占用与本程序占用。Reviewer 包含主界面及其当前后台子进程，不包含其他 Reviewer 实例。依次显示 CPU、GPU、VRAM、GPU commit、RAM 和 Committed；GPU 利用率与显存占用分开显示。

CPU 默认选择 <span title="总计">**Total**</span>，显示所有逻辑处理器的汇总利用率。选择还支持 <span title="全部 CPU">**All CPUs**</span>（按物理处理器封装分别显示）、单个封装和 <span title="使用中">**In use**</span>。<span title="使用中">**In use**</span> 按本程序进程亲和性确定允许使用的处理器；线程会在允许的处理器间迁移，不表示固定占用某个 CPU。CPU 设备选择作用于 <span title="系统">**System**</span> 列；Reviewer CPU 始终以整机逻辑处理器总能力为 100%，分设备显示时在本程序占用值后注明 `(total)`。设备类别与编号只在左侧类别列显示一次，<span title="系统">**System**</span> 和 Reviewer 列显示数值；RAM 与 Committed 始终显示合计。

GPU 选择支持全部适配器、单个适配器和 <span title="使用中">**In use**</span>。<span title="使用中">**In use**</span> 优先显示本程序实际使用的适配器；空闲时按当前推理设备回退。型号、设备数量及标识均在运行时枚举，不依赖当前计算机配置。Windows 适配器编号不保证等于 CUDA 编号；RDP 产生的重复适配器通过原生设备身份与内核计数器筛选。不能唯一对应的同型号 GPU 不按名称猜测驱动编号。

<span title="系统">**System**</span> 的 RAM 显示物理内存已用／总量，Committed 显示 Windows 已提交内存／提交上限；Reviewer 分别显示所属进程的驻留内存合计和私有提交量。驻留内存合计可能重复计算进程间共享页，不能直接与系统物理内存做相减。VRAM 显示专用显存使用情况；GPU commit 为 Windows WDDM 的 <span title="提交总量">**Total Committed**</span> 分配计数，可由专用或共享内存支持，不是物理显存已用量，也没有与物理显存容量等同的独立提交上限。

CPU 与内存约每秒更新，GPU 约每两秒更新。可唯一识别的 NVIDIA GPU 系统指标通过 nvidia-smi 读取，Windows GPU 分配及进程指标通过 WDDM 性能计数器读取；本程序 GPU 利用率按所属进程汇总同一引擎后取最繁忙引擎，不把多个引擎简单相加。各设备行分别使用 CPU、GPU、VRAM 与运行时设备编号标识；界面分隔线区分指标。具备有效容量或百分比的占用数值由绿、黄到红渐变；GPU commit 由于没有独立固定容量上限，不以物理显存容量虚构占用百分比。采样在后台执行，驱动命令有超时限制。工具、系统或驱动不支持的指标显示不可用，不能将其解释为零占用。

**使用规程：** 检测前打开 <span title="监控">**Monitor**</span>，记录物理内存、已提交内存和显存的基线；开始单个任务后观察三者的增长及 GPU 利用率，再决定是否提高批量或并发。<span title="批量">**Batch**</span> 是一次推理的帧数上限；实际批次还受 <span title="组批等待">**Batch wait**</span>、解码速度和剩余帧数影响。track_batch 收集帧时还受 <span title="组批等待">**Batch wait**</span> 约束：等待到期即提交已收集的部分批次。因此设置 4096 不意味着一次输入 4096 帧；实际提交数量才决定该次张量和激活内存需求。解码速度、预取积压和视频尾部均会改变实际数量。输入尺寸通常还经过保持比例的缩放和步长对齐，不一定为 <span title="输入尺寸">**Image size**</span> 的正方形。原始视频压缩格式主要影响解码吞吐与缓冲，色彩转换不等同于模型激活内存。

第一次小批次能成功不保证后续批次同样小。显存不足可独立于系统提交上限发生，提交内存未满也不能排除显示驱动超时或 GPU 故障。

新配置模板的 <span title="批量">**Batch**</span> 缺省值为 32，仅作为试运行起点，并非适用于所有模型和显存容量的保证。已保存的个人设置继续按原值读取。更换模型或提高 <span title="输入尺寸">**Image size**</span> 后，应重新从较小批次验证。

输入框禁止滚轮改值；选项标签悬停显示英文解释，输入框悬停显示当前内容。界面设置保存到项目沿用的 settings.ini。运行中的任务不热切换参数。

| 界面控件 | 操作与检查 |
| --- | --- |
| <span title="模型详情">**Model details**</span>、<span title="保存为单个 .arpose 文件…">**Save as a single .arpose file…**</span> | 核对模型阶段和输入。对受支持的 SLEAP 组合可另存为单文件，随后重开检查两个阶段及点名。 |

## 3.3 两类参数

### 3.3.1 模型参数与重新推理

- <span title="置信度下限">**Conf floor**</span>：YOLO 上游置信度门槛。降低可保留更多候选，也可能增加误检及计算量。
- **IoU**：YOLO 上游 NMS 阈值，不是后处理的匹配 IoU 阈值。
- <span title="输入尺寸">**Image size**</span>：推理尺寸，使用 32 的倍数。
- <span title="最大检测数">**Max detections**</span>：每帧上游输出数量上限。密集画面需自行确认是否足够。
- <span title="增强">**Augment**</span>：测试时增强，默认 False；支持情况依赖模型，可能更慢。
- **NMS**：<span title="自动（无）">**Auto (None)**</span> 保留模型默认；True 使用普通 NMS；False 使用原生无 NMS 检测头，需要模型支持。无 NMS 模式下 IoU 灰显。旧版 Ultralytics 内部通过 end2end 转换，不能把其仅供导出的 nms 参数当作推理开关。
- <span title="类别无关 NMS">**Agnostic NMS**</span>：默认 False；普通 NMS 中表示跨类别抑制，支持的端到端检测头中对应跨类别输出选择。
- **rect=True** 固定。<span title="输入尺寸">**Image size**</span> 在编辑完成时近似到最近的 32 倍数，中点向上；特殊模型若步长更大仍可能由后端进一步补齐。
- 模型、推理管线及设备等同属上游设置。

<span title="训练信息">**Training info**</span> 展示权重保存日期、有效的 checkpoint epoch、训练日志最后 epoch、可读取的累计耗时和训练参数。checkpoint epoch 可能被清理；训练日志可能比 best 权重训练得更晚，二者不会混称。耗时按日志的累计秒数字段计算，不能读取则不显示；不以训练 epoch 设定值虚构已完成训练时长。

已有 raw 缓存不会因为修改这些值而改变。回放恢复缓存记录的上游信息，不调用 YOLO。新参数会写入新 raw 的元数据。

### 3.3.2 后处理设置：可直接用 raw 试验

这些参数只影响自定义稳定 ID、恢复、位置生成及最终清理，不需要重新跑 YOLO。但被上游阈值/NMS 丢弃的检测无法从 raw 中找回来。

## 3.4 三种运行模式

| 模式 | 用途 | 输出 |
| --- | --- | --- |
| <span title="仅 Raw">**Raw only**</span> | 先完成昂贵的推理，以后再调后处理 | 一个 SQLite 工程，含 raw 与元数据，尚无 final 工作行 |
| <span title="Raw + 后处理">**Raw + Postprocess**</span> | 推理并同时生成初版后处理结果 | 一个 SQLite 工程，含 raw、final、参数与来源 |
| <span title="重放">**Replay**</span> | 使用已有 raw 重新生成结果 | 新 SQLite 工程，含复制的 raw、重算 final 和参数；输入文件只读 |

单视频和 <span title="批量">**Batch**</span> 都支持三种模式。批量任务在各自实际启动时读取设置，已运行任务不会改参数。暂停/停止会提交已完成的缓存帧；未完成的尾部不是完整视频。

Raw 是 YOLO/tracker 已输出的检测，保存在自定义后处理之前；不是网络未阈值化张量。工作标注中的人工点和插值行不能充当 raw，也不能据此恢复上游已经丢弃的候选。

**选择 raw 的规程：** 点击 <span title="选择 Raw">**Choose raw**</span>。当前打开结果已内置 raw 时，先询问是否使用内置数据：<span title="是">**Yes**</span> 直接挂载当前结果的 raw，<span title="否">**No**</span> 打开外部文件选择窗口，<span title="取消">**Cancel**</span> 保持原输入。结果没有内置 raw 时直接选择外部缓存或其他内置 raw 的结果库。选择后立即显示 Raw，不自动计算后处理，也不替换当前工作标注。Raw ID使用斜体；<span title="当前帧">**Current frame**</span> 的 Raw／<span title="预览">**Preview**</span> 后缀按当前帧实际来源显示。

缓存已挂载时，再次点击 <span title="选择 Raw">**Choose raw**</span> 退出 Raw／后处理缓存预览，返回正式审阅层，不删除缓存；需要更换缓存时退出后再点一次选择。参数修改本身不触发回放，使用 <span title="后处理设置">**Postprocess settings**</span> 的 <span title="以此为中心">**Center here**</span>／<span title="更新">**Update**</span>／<span title="完整重放">**Full replay**</span> 手动计算。

参数设置与检验功能位于独立窗口 <span title="后处理设置">**Postprocess settings**</span>。<span title="前方">**Before**</span>／<span title="后方">**After**</span> 只准备范围，点击 <span title="以此为中心">**Center here**</span> 才应用并计算；打开窗口本身不重新计算。已完成区间与其余 Raw 共存，关闭窗口不卸载绿色范围条带。Raw 和结果均可显式编辑，结果修改默认不写回 Raw；<span title="应用到 Raw">**Apply to Raw**</span>、<span title="重处理区间">**Reprocess range**</span> 和 <span title="保存预览">**Save preview**</span> 的详细流程见[后处理测试说明](04_Inference后处理测试操作说明.md)。

<span title="跟随进度">**Follow progress**</span> 用于跟随识别帧。识别中的框是临时结果；结果库运行时批量保存临时后处理行；结束时事务写回全片清理后的数据，以 metadata 中的 state 判断是否完整。速率 `0.45x` 表示每秒约处理 0.45 秒视频，暂停时间不计入活跃处理时长。

正常检测完成时，空白审阅会话可以自动载入结果；已有标注仍需确认。<span title="加载">**Load**</span> 保留用于正式载入，预览及预览编辑不代表已经替换当前审阅数据。

## 3.5 双置信度规程

<span title="推理">**Inference**</span> 中的 <span title="置信度下限">**Conf floor**</span> 是保留候选框的低阈值；<span title="主置信度">**Conf main**</span> 是正常匹配及创建身份的高阈值。在 <span title="后处理设置">**Postprocess settings**</span> 表格中开启 <span title="双置信度">**Dual confidence**</span> 后，高低阈值之间的观测只辅助已确认身份；关闭时 <span title="主置信度">**Conf main**</span> 灰显，按 <span title="置信度下限">**Conf floor**</span> 单阈值处理。

主检测先完成所有关联，再用低置信观测补充仍未匹配的身份。当前实现要求 raw ID 相同、类别一致、距离和尺寸合理、无明显邻蜂或重复检测竞争。低置信框不创建新 ID；它们是真实观测，不是插值，保留观测坐标和原置信度。诊断路径显示 `low_conf_support`。允许补充短缺口仍受 <span title="缺口恢复">**Gap recovery**</span> 控制；回填估计位置另外受插值开关控制。参见[视频第 7 章第 12 讲 · 17:09](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=1029s)。

<span title="低置信度最长支持秒数">**Low Conf Max Seconds**</span> 限制自最后一次主检测之后，连续仅靠低置信观测支撑身份的时长，默认 1 秒。超过后停止低置信延续，不无限拖住旧 ID；出现主检测后重新计时。这是保守试验起点，不是已验证的最优阈值。已有的 <span title="低置信度提示">**Low Conf Hints**</span> 只是重连评分线索，不能替代 <span title="双置信度">**Dual confidence**</span>。

调整 <span title="主置信度">**Conf main**</span> 可直接回放。降低 <span title="置信度下限">**Conf floor**</span> 只能利用 raw 缓存中已存在的候选；YOLO 或其跟踪器已经丢弃的框不能凭回放恢复，需要重新推理。回放可按已有缓存中保存的配置重现相应分流行为。GUI 编辑会话采用以下开关语义：关闭时使用单阈值；<span title="应用">**Apply**</span> 后保存 `confidence_policy=dual_stream_v1`。不会重写旧 sidecar、CSV 或替换当前选择的场景预设。

## 3.6 类别、模型映射与 ID 列表分组

类别配置在程序启动时读取，也可在 <span title="显示设置">**Display**</span> → <span title="其他">**Others**</span> → <span title="类别">**Classes**</span> 中 <span title="编辑">**Edit**</span>、<span title="添加">**Add**</span> / <span title="移除">**Remove**</span> 后 <span title="应用">**Apply**</span>，立即保存并更新类别控件。直接修改 settings.ini 后重新启动程序。已保存项目中的类别不会因配置变化自动改写。打开 CSV／SQLite 时会比较文件类别，并询问是否补充当前缺少的类别。详见 [类别与界面语言](20_设置与性能说明.md#2051-类别语言与界面)。参见[视频第 4 章第 01 讲 · 00:03](https://www.youtube.com/watch?v=okAY-_67r7o&t=3s)。

```ini
[classes]
0=class1
1=class2
2=class3
3=class4

[id_groups]
1=class1
2=class2, class3
3=class4
```

classes 每行以 YOLO 输出的非负整数类别编号为键、标注类别名为值。类别名须非空且唯一；multiple 为界面混合状态保留字，名称不使用逗号、分号或竖线。人工 <span title="修改类别">**Change class**</span>、<span title="框">**Box**</span> 添加与 <span title="追踪">**Tracking**</span> 初始类别列表采用此配置；新检测结果和 <span title="YOLO 区域辅助">**YOLO ROI Assist**</span> 使用同一编号映射，不从设备或文件名推断类别。

id_groups 的数字键决定自上而下的分组顺序，每行可用逗号列出多个已配置类别，同一类别不重复分配。上述示例中，class2 和 class3 共用第二张表。未归入分组的类别、外部文件中的其他类别，或跨越多个分组的混合身份显示在自动出现的 <span title="其他">**Other**</span> 部分；不删除原始类别。

后处理重放采用 raw 文件记录的类别映射及物种角色编号，避免当前 INI 重新解释历史 raw。物种专用后处理仍具有其预设定义的适用范围；其他类别组合应使用 <span title="通用">**General**</span> 或关闭相应物种规则。此配置不把物种专用算法自动转换为其他物种的模型。

## 3.7 单视频操作流程

1. 在 <span title="推理">**Inference**</span> 选择模型，查看 <span title="训练信息">**Training info**</span> 和类别；确认 <span title="置信度下限">**Conf floor**</span>、<span title="主置信度">**Conf main**</span>、IoU、<span title="输入尺寸">**Image size**</span>、<span title="最大检测数">**Max detections**</span>、<span title="增强">**Augment**</span> 与 NMS。参见[视频第 4 章第 02 讲 · 01:20](https://www.youtube.com/watch?v=okAY-_67r7o&t=80s)。
2. 在 <span title="控制">**Control**</span> 选择设备、half、批大小、管线和输出目录。
3. 先用短视频或一次试运行核对目标尺度、类别、候选数量及实际设备状态。
4. 选择 <span title="仅 Raw">**Raw only**</span> 或 <span title="Raw + 后处理">**Raw + Postprocess**</span> 后 <span title="开始">**Start**</span>；需要暂缓时 <span title="暂停">**Pause**</span>，终止时 <span title="停止">**Stop**</span>。
5. 完成后核对结果与 sidecar。已有审阅数据时，通过 <span title="加载">**Load**</span> 的确认流程载入结果。
6. 调整后处理参数时，使用相同 raw 回放以隔离上游变化；详见后处理测试说明。

GPU 是否实际使用，以 worker 的设备探测与运行信息为准。half受设备、模型和运行时支持限制；批量和管线影响吞吐及内存，不能保证更大数值更快。<span title="工作进程">**CPU Workers**</span> 不等于多个独立 GPU。缓存回放不重新执行模型，改变模型参数不会重算已有 raw。

![Fig 3-1](../figures/Fig_3-1_progress.png)\
*Fig 3-1 在控制面板核对输出目录和推理进度。这里已处理 432 帧中的 17 帧。*

如需限制检测区域，参阅[ROI](12_ROI操作说明.md)。

从清单选择视频、读取已有索引或记录输出路径，见[第 16 章](16_Boutlist与核验.md)。

> **示例｜双圆容器中的熊蜂姿态识别**

适用于上下两个装置、每个装置各一只熊蜂的视频。以下为 YOLO26l Pose 三点模型在 RTX 5090 上的起步设置。第一次先用一段短视频走完流程。

1. <span title="打开视频">**Open Video**</span>。在「<span title="文件">**File**</span> → <span title="视频">**Video**</span> → <span title="选择">**Select**</span>」打开原片，确认上下方向、帧数和帧率。新任务先在「<span title="标定">**Calibrate**</span> → <span title="感兴趣区域">**ROI**</span>」取消勾选「<span title="启用">**Enable**</span>」，以免沿用旧区域。
2. **选模型**。在「<span title="推理">**Inference**</span> → <span title="模型">**Model**</span> → <span title="浏览">**Browse**</span>」选择可信的熊蜂 Pose 权重。确认显示「<span title="姿态">**Pose**</span>」，打开「<span title="点位设置">**Keypoint setup**</span>」核对头、胸、腹分别对应 `head`、`thorax`、`abdomen`。可改显示名称，保留这三个含义。
3. **应用预设**。在「<span title="推理">**Inference**</span> → <span title="控制">**Control**</span> → <span title="设置">**Settings**</span>」中选「<span title="熊蜂（独立轨迹）">**Bumblebee (individual tracks)**</span>」按轨迹 ID 处理，或选「<span title="熊蜂（上下双圆）">**Bumblebee (upper and lower circles)**</span>」按区域处理，点「<span title="使用参考">**Use reference**</span>」，再点「<span title="应用 / 关闭">**Apply / Close**</span>」。只切换下拉框会显示参考值。首次保持姿态插值关闭。

   独立轨迹预设按类别、轨迹 ID 和方向点定义分组，逐组检查相邻帧朝向、候选竞争和可选的短缺口插值。蜂从上方走到下方仍可属于同组，更改 ID 后会分开检查。上下双圆预设适合每区固定一只蜂，优先使用正向 ROI，无可用分区时按画面上下半区分组。分组本身不修改 ID。
4. **核对参数**。回到「<span title="模型">**Model**</span>」，将输入尺寸设为 1280、置信度下限设为 0.25、NMS 选自动。预设中的 0.70 是后处理去重阈值。再到「<span title="控制">**Control**</span>」选输出目录、`cuda`、半精度、帧批次 8、`process_integrator`、工作进程 2，模式选「<span title="Raw + 后处理">**Raw + Postprocess**</span>」。
5. **保存推理结果**。点「<span title="开始">**Start**</span>」，在「<span title="推理">**Inference**</span> → <span title="控制">**Control**</span>」查看任务进度，在「<span title="监控">**Monitor**</span>」打开 <span title="性能监控">**Performance monitor**</span> 查看 GPU 和内存。等状态显示完成，未自动载入时点「<span title="加载">**Load**</span>」。核对「<span title="文件">**File**</span>」页的视频与标注文件。用 `Ctrl+Shift+S` 另存一份校对用 SQLite，保留初始结果。
6. **逐帧校对**。在 <span title="显示设置">**Display**</span> 的「<span title="姿态">**Pose**</span>」组打开关键点、骨架和方向，在「<span title="连线设置">**Connections**</span>」确认 `thorax` → `head`。暂停后到「<span title="编辑">**Edit**</span> → <span title="姿态">**Pose**</span>」，按「<span title="下一项">**Next**</span>」检查。选中实例与点，勾选「<span title="编辑">**Edit**</span>」后拖动或点击补点。头腹标反用「<span title="交换两点">**Swap points**</span>」。翻身时结合前后帧判断。
7. **保存与导出**。按 `Ctrl+S` 保存，重开校对库抽查修改处。需要演示视频时，进入「<span title="文件">**File**</span> → <span title="演示视频">**Demonstrate**</span> → <span title="导出">**Export**</span>」，核对导出范围和画面范围后生成 MP4。

整只漏检时，先填目标 ID，在「<span title="编辑">**Edit**</span> → <span title="姿态">**Pose**</span> → <span title="新增 / 复制">**Add / copy**</span>」中复制相邻帧再调整，或选空白点集手动画框、依次落点。也可以先保存人工修改，再从 Raw 重放到另一份结果。

## 3.8 批量

在 <span title="选择 Bout">**Select bout**</span> 选中多行，未选行时使用全部。<span title="建立索引">**Build indexes**</span> 可单独写入指定缓存目录，也可勾选「<span title="各视频同目录">**Beside each video**</span>」。成功后回填 `pts_index_file`。<span title="批量推理">**Batch inference**</span> 将视频加入队列，推理加后处理成功后回填 `annotation_file`。要把 SQLite 直接放在视频旁，勾选 <span title="输出到视频旁">**Output beside video**</span>。参见[视频第 7 章第 10 讲 · 12:05](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=725s)。

<span title="路径清单">**Path list**</span> 可导入 UTF-8 文本，每行一个视频，支持相对清单目录的路径。<span title="按视频自动匹配">**Auto per video**</span> 优先使用该行的 `roi_file`，否则读取当前视频配置，其他视频查同名 `.roi.json` 和指纹历史。没有配置时使用全图。明确指定的文件匹配失败时，该任务报错。批量表中的正号和负号分别统计启用的两类图形，悬停可查看清单中的 ROI 路径。选中清单路径单元格后点击 <span title="定位">**Locate**</span> 可打开文件位置。多路径用分号分隔。

各视频的区域查找、设置复用和候选筛选见[ROI](12_ROI操作说明.md)。

打开 <span title="批量">**Batch**</span>，<span title="添加视频">**Add videos**</span> 添加输入；<span title="重放">**Replay**</span> 时选择对应 raw 缓存。设置统一输出目录或 <span title="输出到视频旁">**Output beside video**</span>，指定并发上限或 <span title="自动">**Auto**</span>，再 <span title="开始处理">**Start processing**</span>。<span title="延迟">**Delay**</span> 将所选待运行项目移到队尾，<span title="暂停">**Pause**</span>/<span title="停止">**Stop**</span> 控制所选任务；没有选中项时作用于对应全队列。各任务实际开始时读取设置，已经运行的任务不热切换参数。

<span title="自动">**Auto**</span> 将 <span title="任务">**Jobs**</span> 作为并发上限。先启动一个尚未测量的任务，等待两个批次且至少两秒的进度后，才考虑增加任务。按实测内存和所选 GPU 的显存峰值增加 25% 余量，并保留系统余量；后续模型也逐个完成预热。资源探测在后台进行。无法取得所选 GPU 的有效数据时保持串行，不使用其他 GPU 的空闲显存来放行。GPU OOM 时将推理 <span title="批量">**Batch**</span> 减半，按顺序重试同一批帧；后续批次和新启动的 <span title="自动">**Auto**</span> 任务沿用缩减上限。<span title="批量">**Batch**</span>=1 或模型加载本身仍 OOM 时报告失败；任务调度不能修复驱动重置，也不能保证其他程序不会突然大量占用内存。

并发会叠加显存、内存和磁盘需求；先用少量视频验证。单个任务失败不应被当作完整检测结果；检查每条任务的状态和输出目录。Removal 从列表移除项目，不代表删除原始视频。

| 界面控件 | 操作与检查 |
| --- | --- |
| <span title="添加媒体">**Add media**</span>、<span title="移除选中任务">**Remove selected tasks**</span> | 先用两个短片检查队列及输出位置。移除时核对选中的行，已生成的结果文件需单独管理。 |

## 3.9 结果解释

稳定 ID 是后处理关联结果，raw ID 是上游跟踪身份。数值相等不能保证两个不同试验里的 ID 对应同一目标。观测位置、短期 hold、回填插值和人工修改应按来源字段区分，不能只看框是否平滑。完整后处理参数保存在配置快照中，便于相同输入下复核。参见[视频第 4 章第 26 讲 · 43:09](https://www.youtube.com/watch?v=okAY-_67r7o&t=2589s)。

## 3.10 控制参数逐项解释

| 参数 | 用途 | 调整后检查 |
| --- | --- | --- |
| <span title="设备">**Device**</span> | 选择请求的运行设备；auto 由后端解析 | 实际探测设备与显存，不只看选择文字 |
| half | 使用设备/模型支持的半精度推理 | 输出是否正常、显存及吞吐是否改善 |
| <span title="批大小">**Batch size**</span> | 一次模型批量处理的帧数上限 | 吞吐、显存峰值和单帧等待 |
| <span title="流水线">**Pipeline**</span> | 选择推理/整合管线 | 当前模式是否支持所选并行参数 |
| <span title="组批等待">**Batch wait**</span> | 部分批次最长等待秒数；0 等批满或视频结束 | 小批次延迟与吞吐 |
| <span title="工作进程">**Workers**</span> | 支持管线的并行预测工作数；进程管线可各加载一份模型 | 多模型显存和 CPU 竞争 |
| <span title="跟随进度">**Follow progress**</span> | 播放画面跟随识别进度 | 是否仍方便检查关键区间 |
| <span title="输出目录">**Output directory**</span> | 当前检测结果位置 | 空间、写权限和实际新建运行目录 |

<span title="批量">**Batch**</span> 的并发任务数与单任务 <span title="工作进程">**Workers**</span>/<span title="批大小">**Batch size**</span> 是不同维度。两层同时增大可能显著增加显存，不宜以“设备占用未满”为唯一依据。

## 3.11 开始、暂停、停止与批量选择

<span title="开始">**Start**</span> 启动当前设置对应的任务；<span title="暂停">**Pause**</span> 暂停活动任务，保留其进程和资源；<span title="停止">**Stop**</span> 终止当前运行。停止后再次启动通常建立新运行，不等于在原缓存尾端无条件续写。参见[视频第 7 章第 11 讲 · 13:00](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=780s)。

批量窗口选中项目后，<span title="开始">**Start**</span>/<span title="暂停">**Pause**</span>/<span title="停止">**Stop**</span> 优先作用于所选项目；无选择时按全队列执行。<span title="开始">**Start**</span> 可把所选待运行任务排到前面，<span title="延迟">**Delay**</span> 将所选待运行项排到后面。移除正在运行的项会先停止，移除队列条目不删除磁盘输出。

> **示例｜保留原始候选并调整轨迹关联**

1. 选定可信模型，在 <span title="推理">**Inference**</span> 配好 <span title="置信度下限">**Conf floor**</span>、NMS 与尺寸。
2. 以 <span title="仅 Raw">**Raw only**</span> 完成一次推理，确认缓存覆盖范围。
3. <span title="选择 Raw">**Choose raw**</span> 载入这一缓存，打开 <span title="设置">**Settings**</span>。
4. 固定上游不变，比较不同 <span title="主置信度">**Conf main**</span>、身份恢复和位置生成开关。
5. 用同一原始观测跨 <span title="试验">**Trial**</span> 比较，满意后 <span title="完整重放">**Full replay**</span>。
6. 核对全片结果再 <span title="加载">**Load**</span>，进入人工审阅并 <span title="另存为">**Save as**</span>。

> **示例｜两阈值**　<span title="置信度下限">**Conf floor**</span>=0.10、<span title="主置信度">**Conf main**</span>=0.40，且启用 <span title="双置信度">**Dual confidence**</span>。0.70 的主观测可参与正常关联；0.25 的保留观测只能在约束满足时支撑已有身份；0.08 若在上游已丢弃，则不会出现在缓存中。把 <span title="主置信度">**Conf main**</span> 改为 0.30 可以重放；要找回 0.08 候选则需要降低上游阈值后重新推理。

## 3.12 验收项目

检查视频与缓存身份、实际设备、上游参数快照、缓存是否完整、输出位置和 raw/stable ID 区别。对密集目标、遮挡、快速位移及类别冲突分别抽查。模型检测置信度不是身份正确率；更长稳定 ID 或更平滑轨迹也不能直接证明后处理更准确。

## 3.13 命令行推理

主程序提供 `inference` 子命令，调用独立的 InferenceWorker，不打开 Reviewer 界面。各平台参数一致，`Reviewer` 的入口替换方式见 [启动命令](01_基础操作说明.md#131-直接打开视频与标注)。命令行用法可运行 `Reviewer inference --help` 查看。旧脚本中的 `detect` 仍可作为别名使用。

```text
Reviewer inference --video "videos/example.mp4" --model "models/model.pt" --output-dir "results" --report "batch.json"
Reviewer inference --video "a.mp4" --video "b.mp4" --report "batch.json"
Reviewer inference --input-list "videos.txt" --device cpu --mode raw-only --report "batch.json"
```

命令行读取当前 `settings.ini` 中的类别映射。换模型时，先将模型的类别编号与名称逐项对照，再用一两张图试运行。退出码为 `0` 表示任务完成。即使框的位置正确，类别表不匹配仍会把同一编号解释成另一种动物。参见[视频第 7 章第 15 讲 · 21:25](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=1285s)。

![Fig 3-2](../figures/Fig_3-2_inference-class-order.png)\
*Fig 3-2 核对检测模型的类别顺序。本例中 0 对应蜜蜂，1 对应胡蜂。*

`--video` 可重复；也可与 `--input-list` 合用，重复路径只执行一次。列表为 UTF-8 文本，一行一个视频路径，不加引号；列表内相对路径按列表目录解释，命令中相对路径按调用目录解释。

```text
videos/a.mp4
videos/b.mp4
```

| 参数 | 省略时的行为 |
| --- | --- |
| `--model` | 使用 settings.ini 的 inference/model_path，或程序默认模型路径；文件不存在则报错，不启动检测 |
| `--output-dir` | 使用推理输出目录配置；每个视频建立独立运行目录，不覆盖已有结果 |
| `--preset` | 使用检测预设与已保存后处理设置；显式指定时加载该预设 |
| `--device` | 使用已保存设备，未设置为 auto |
| `--mode` | 默认 raw-postprocess；可选 raw-only |
| `--preview-end` | 最后处理帧，0 为整个视频，默认 0 |
| `--report` | 指定批量结果 JSON；推荐编译版及自动化调用始终指定 |

YOLO 阈值、输入尺寸、batch、管线、解码及类别映射复用程序配置。先校验全部输入视频、模型、预设和 Worker，再开始第一项；缺少必要输入或有效默认值时报错，不执行检测。多个视频依次运行；某项 Worker 失败会记录错误并继续其余项。进程退出码 0 表示全部成功，1 表示校验或任务失败；report 包含 `ok`、各项视频/输出目录/退出码及错误，校验失败也会写入。此命令只进行检测，不自动打开审阅文件，不改变界面当前输入。编译版未附控制台时，请从 report 查看结果。
