# Detection 与后处理试验使用说明

## 1. 启动与界面

关闭旧窗口，用项目原有启动脚本或项目 Python 环境运行 `visualize_annotation_reviewer.py`。本次修改针对源码版；没有重新制作安装包。检测状态中的 `source` 表示使用源码 worker，`compiled` 表示编译版。

Detection 分成两个子选项卡：

- **Control**：输出目录、模式、Settings、Batch、Choose raw、Start/Pause/Stop、Load、进度，以及设备、half、批大小、管线、等待时间、Workers 和 Follow progress。
- **Inference**：只放模型信息和 YOLO 参数。Model 下方显示模型家族、训练尺寸及 Training info 按钮。读取在独立进程中完成，不进行推理。只加载可信的 .pt 文件；其他格式或不存在的元数据会显示不可用，不编造。

新增输入框禁止滚轮改值，悬停可看英文说明。界面设置保存到项目沿用的 settings.ini。运行中的任务不热切换参数。

## 2. 先区分两类参数

### Inference：改了必须重新推理

- **Confidence**：YOLO 上游置信度门槛。降低可保留更多候选，也可能增加误检及计算量。
- **IoU**：YOLO 上游 NMS 阈值，不是后处理的匹配 IoU 阈值。
- **Image size**：推理尺寸，使用 32 的倍数。
- **Max detections**：每帧上游输出数量上限。密集画面需自行确认是否足够。
- **Augment**：测试时增强，默认 False；支持情况依赖模型，可能更慢。
- **NMS**：Auto (None) 保留模型默认；True 使用普通 NMS；False 使用原生无 NMS 检测头，需要模型支持。无 NMS 模式下 IoU 灰显。旧版 Ultralytics 内部通过 end2end 转换，不能把其仅供导出的 nms 参数当作推理开关。
- **Agnostic NMS**：默认 False；普通 NMS 中表示跨类别抑制，支持的端到端检测头中对应跨类别输出选择。
- **rect=True** 固定。Image size 在编辑完成时近似到最近的 32 倍数，中点向上；特殊模型若步长更大仍可能由后端进一步补齐。
- 模型、推理管线及设备等同属上游设置。

Training info 展示权重保存日期、有效的 checkpoint epoch、训练日志最后 epoch、可读取的累计耗时和训练参数。checkpoint epoch 可能被清理；训练日志可能比 best 权重训练得更晚，二者不会混称。耗时按日志的累计秒数字段计算，不能读取则不显示；不以训练 epoch 设定值虚构已完成训练时长。

已有 raw 缓存不会因为修改这些值而改变。回放恢复缓存记录的上游信息，不调用 YOLO。新参数会写入新 raw 的元数据。

### Postprocess settings：可直接用 raw 试验

这些参数只影响自定义稳定 ID、恢复、位置生成及最终清理，不需要重新跑 YOLO。但被上游阈值/NMS 丢弃的检测无法从 raw 中找回来。

## 3. 三种运行模式

| 模式 | 用途 | 输出 |
| --- | --- | --- |
| Raw only | 先完成昂贵的推理，以后再调后处理 | raw SQLite、元数据 |
| Raw + Postprocess | 推理并同时生成初版后处理结果 | raw SQLite、正式 CSV、参数 sidecar |
| Replay | 使用已有 raw 重新生成结果 | 新结果及 sidecar；原 raw 只读 |

单视频和 Batch 都支持三种模式。批量任务在各自实际启动时读取设置，已运行任务不会改参数。暂停/停止会提交已完成的缓存帧；未完成的尾部不是完整视频。

Raw 是 YOLO/tracker 已输出的检测，保存在自定义后处理之前；不是网络未阈值化张量。旧 CSV 已筛掉一些检测且可能含插值行，不能充当完整 raw。旧 CSV 仍可按原方式审阅和保存。

Follow progress 用于跟随识别帧。识别中的框是临时结果；最终 CSV 来自全片清理后的数据。速率 `0.45x` 表示每秒约处理 0.45 秒视频，暂停时间不计入活跃处理时长。

正常检测完成时，空白审阅会话可以自动载入结果；已有标注仍需确认。Load 保留用于正式载入。不要把只读预览当成已经写入审阅数据。

## 4. 最短的参数试错流程

1. 打开视频，在 Control 点击 **Choose raw**，选择同一视频的缓存。
2. 把播放器停在想观察的时间，点击 **Settings**。
3. 在 **Before (s)** / **After (s)** 输入当前锚点前后要看的秒数，默认各 30 秒。播放不会自动改变锚点；点击 **Center here** 才改为当前帧。
4. 修改表格 **Current** 列。有效修改停止 500 毫秒后自动计算；也可点 **Update**。
5. 播放器顶部一行 **Updating preview…** 表示正在更新。计算期间仍显示旧结果；新请求会取消旧请求，迟到结果不会覆盖最新请求。
6. 完成后，原播放器直接显示新结果，不需要再点 Load。逐帧或循环查看，继续修改 Current。
7. 满意时点击 **Apply / Close** 保存参数；需要正式结果时先做 **Full replay**。

这不是零耗时热切换：目标密集、区间较长或首次解码时仍可能等待。不要把仍在显示的旧结果误认为新参数无效。失败或停止时保留旧结果，并在窗口状态栏说明。

## 5. 表格与暂存方案

表格四列分别是：

- **Parameter**：参数项目，悬停看作用。
- **Current**：当前草稿，可编辑；自动预览使用这一列。
- **Reference**：可编辑的参考副本；与 Current 不同的值用浅黄色标出，不改写其来源文件或 Trial。
- **Showing**：画面正在使用的结果配置，只读；与 Current 不同的值标浅红。计算中保留旧画面时，此列仍显示旧结果参数。Raw / Off 没有后处理配置，显示破折号。

布尔只读值使用 √ / 空白。数字去掉多余末尾零；表格不显示选中单元格的强调边。

Preset / Trial 下拉框可选择预设文件或暂存 Trial，复制到 Reference。**选择来源、编辑 Reference 都不修改 Current**；点击 **Use reference** 才复制到 Current 并更新预览。选择另一个来源会重置 Reference 临时副本；想保留一组效果，先 Use reference 完成预览，再 Keep trial。完整配置中未在表格暴露的参数会保留，不会因编辑几个可见参数而丢失。

**View** 控制播放器看什么：

- **Current**：最近完成的当前试验结果；计算中可能是上一版。
- **Trial 1…5**：点击 Keep trial 保存的结果和参数。切换 Trial 同时在 Reference 列展示它的参数，但不覆盖 Current。
- **Raw**：上游框和 raw ID，不是后处理稳定 ID。
- **Off**：关闭试验图层，返回原审阅图层；不卸载 raw。

**Keep trial** 只能暂存已经完成且未过期的 Current，最多五组；第六组挤出最旧一组。Trial 仅在当前视频会话中保留，不是长期工程存档。建议在换视频前用 **Save JSON** 导出想保留的参数。

**Open JSON** 把完整参数快照复制到草稿；**Save JSON** 导出当前完整参数，不运行算法，也不载入/覆盖标注。保存文件是显式操作，之后点 Cancel 不会删除该文件。

## 6. Apply 与右上角 ×

- **Apply / Close**：提交 Current、前后秒数、循环等选项到 settings.ini，并保留预览。
- **Cancel / × / Esc**：丢弃这一轮草稿及区间修改，取消未完成请求，恢复打开窗口前的设置和预览。
- 已明确执行 Full replay/Save JSON 生成的独立文件不会被取消操作删除。
- 只有正式 **Load result** 才将结果载入审阅数据；未保存标注的保护仍生效。

设置窗口是非模态，可以开着它播放、定位视频。自动预览不修改已审阅 CSV。

## 7. 单只观察、恢复标记和事件

点击试验图层中的真实检测框：

- 显示简短英文摘要，包括 stable ID、raw ID、观测/估计属性、检测序号及记录到的关联/拒绝原因。
- 聚焦对应的上游观测 `(frame, det_index)`，只显示该观测在当前方案中所属轨迹；后端仍计算所有目标，不以单只输入改变竞争关系。
- 换 Trial 时重新通过该观测寻找对应轨迹，不把不同方案里数值相同的 stable ID 当作同一只。
- **Previous event / Next event** 跳到聚焦轨迹记录的前后关联事件；**Clear focus** 恢复显示全部框。

若某方案压掉了锚点观测，可能没有可对应轨迹，此时可 Clear focus 后重新点框。估计框没有可靠原始观测锚点。

标签 **R** 标记发生跨缺失帧恢复的那一帧；**~** 表示估计位置而非真实检测。R 只说明执行了恢复，不保证恢复正确。普通相邻帧关联无需每帧特别标记。Raw 图层仍显示 raw ID；点击时可附带 Current 对同一个原始检测的诊断，并明确标注 Candidate diagnostics 及 stale 状态，不把 raw ID 当成稳定 ID。

局部画面没有框时，先确认当前帧处于窗口显示的 Frames 范围，再确认是否启用了聚焦，不要立即认定为漏检。

## 8. “框不漂、又尽量不断”的相关开关

框坐标变化和 ID 切换是两个不同问题。

| 参数 | 作用与代价 |
| --- | --- |
| Preserve observed boxes | 真实观测框保持上游坐标，禁用会移动/缩放观测框的兼容调整；不能消除 YOLO 本身抖动 |
| Gap recovery | 所有跨缺失帧身份恢复的总开关；关闭仍保留相邻帧关联，但更容易断轨 |
| Position hold | 缺失时是否短暂输出占位框；与身份记忆分开 |
| Gap interpolation | 恢复后是否回填估计框；与恢复身份分开 |
| Clear raw aliases | 换 raw ID 后释放旧映射，避免残留归属参与后续竞争 |
| Guard missing owners | 防止缺失目标仅靠旧框压掉新观测 |
| Guard raw continuation | raw ID 没变也检查几何和身份竞争；更严格可能断轨 |
| Guard gap assignment | 对缺失恢复做歧义检查，不额外收紧普通相邻帧匹配 |
| Conservative assignment | 对所有关联使用严格检查，可能增加断轨；不是前四项保护的必要总开关 |
| Overlap ID reuse | 允许仅基于重叠路径复用身份，有串 ID 风险 |

General relink 只是一个恢复路径。关闭它后，raw ID 延续、短间隔匹配、drop、静止、遮挡、全局路径仍可能恢复身份。要禁止全部跨缺失恢复，用 Gap recovery。

DORMANT_STATIC_SECONDS、HORNET_IDENTITY_MEMORY_SECONDS 控制记忆多久；MAX_LOST_SECONDS、HORNET_POSITION_HOLD_SECONDS 控制占位多久。插值上限另外由 MAX_INTERP_SECONDS、MAX_DROP_INTERP_SECONDS 及相关开关控制。

建议先固定上游和其他参数，只比较 Preserve observed boxes，再分别观察恢复开关和歧义检查的影响。不要同时收紧所有阈值；错误续接减少时也要观察断轨和真实跌落恢复损失。保留原始坐标不等于已经解决身份交换。

## 9. 两个预设与旧配置

- **General.json / General**：通用基础关联，关闭墙面物种规则和补位置类操作，不假设目标都属于蜜蜂/胡蜂；类别名称来自模型或 raw 元数据。
- **bee_hornet_revised.json / Bee / Hornet wall**：保留墙面场景原有类别保护及恢复规则，保持观测坐标，释放旧归属并增加独立保护；保留短位置 hold，默认不做恢复后的回填插值。

这些是可试验的起点，不是所有视频的最优参数保证。未新增第三个默认“精度优先”预设。

程序从 presets 文件夹读取 JSON 的 preset 字段作为名称，并读取默认标志；不在代码里规定场景名。旧 Default 标识由文件内兼容别名识别。已保存的完整旧参数快照按其记录值恢复，不会因为同名预设文件更新而悄悄改算法。**要采用本次整理后的预设，选择 Preset / Trial 中的文件预设，再点 Use reference 和 Apply / Close。**

setting.ini 保存的是参数和选择，不是 Python 算法。此版未开放加载任意 Python 预设代码。

## 10. 局部试验、全片结果和文件安全

局部试验会加入至少 15 秒前置上下文，身份记忆更长时相应增加；末尾增加 2 秒。仅显示所选区间。有限上下文不能保证 stable ID 编号和最终清理与全片一致。

**Full replay** 从缓存起点计算到最后已提交帧并执行最终清理，自动显示结果，同时生成独立 CSV。缓存不完整时只处理已有范围，不补造缺失帧，也不自动重新跑 YOLO。

选择 `实验5/csv` 为输出目录时，试验结果写入同级 `实验5/postprocess_lab`。每次独立运行保存 preview.sqlite、result.json；全片结果还有兼容 CSV 及配置/provenance sidecar。原视频、boutlist、原 raw、既有审阅 CSV 保持不变。

常驻回放进程复用 raw 输入和与关联参数无关的图像特征。每次试验都重置身份状态；不会复用旧参数算出的轨迹。解码缓存有限容量，不能保证长窗口即时完成。

最终审阅或导出前，请用 Full replay 并自行检查身份连续性。仅看框平滑、ID 总数减少，不能证明关联正确。

## 11. 低置信双流与提示（2026-10）

Inference 中的 **Conf floor** 是保留候选框的低阈值；**Main conf** 是正常匹配及创建身份的高阈值。在 Postprocess settings 表格中开启 **Dual confidence** 后，高低阈值之间的观测只辅助已确认身份；关闭时 Main conf 灰显，按 Conf floor 单阈值处理。

主检测先完成所有关联，再用低置信观测补充仍未匹配的身份。首版要求 raw ID 相同、类别一致、距离和尺寸合理、无明显邻蜂或重复检测竞争。低置信框不创建新 ID；它们是真实观测，不是插值，保留观测坐标和原置信度。诊断路径显示 `low_conf_support`。允许补充短缺口仍受 Gap recovery 控制；回填估计位置另外受插值开关控制。

**Low Conf Max Seconds** 限制自最后一次主检测之后，连续仅靠低置信观测支撑身份的时长，默认 1 秒。超过后停止低置信延续，不无限拖住旧 ID；出现主检测后重新计时。这是保守试验起点，不是已验证的最优阈值。已有的 Low Conf Hints 只是重连评分线索，不能替代 Dual confidence。

调整 Main conf 可直接回放。降低 Conf floor 只能利用 raw 缓存中已存在的候选；YOLO 或其跟踪器已经丢弃的框不能凭回放恢复，需要重新推理。底层仍支持按旧完整 sidecar 配置重现旧分流行为。GUI 编辑会话采用新开关语义：关闭时使用单阈值；Apply 后保存 `confidence_policy=dual_stream_v1`。不会重写旧 sidecar、CSV 或替换当前选择的场景预设。

预览范围由 **Preview range / Before (s) / After (s)** 指定。标签悬停解释含义，输入框悬停显示当前值。参数说明来自所选预设 JSON 的 `tips` 字典，键与参数或模块名一致；缺失、空白或无效说明显示 `--`。修改 Reference 不会改写预设文件。

检测、raw 缓存、回放、评估及控制器实现已集中到 `detection/`。根目录同名 Python 文件只负责兼容旧导入和命令行入口。场景算法尚未按物种拆成插件，避免目录迁移同时改变规则；预设仍是参数文件，不执行任意 Python 代码。

根目录 `annotation_reviewer_startup_error.log` 在窗口初始化失败时自动写入，覆盖上次启动失败日志；正常启动不会清空旧日志。它不是运行期所有异常的通用日志。
