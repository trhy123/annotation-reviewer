# 6 模板匹配与追踪参数

[返回总目录](00_操作手册.md)

## 6.1 选择需要调整的参数

从第 5 章的基本追踪流程开始。若目标离开搜索区，检查运动预测与搜索范围。若候选位置正确但未通过检查，查看得分和与次优候选的分差。若接受了相邻个体，先检查模板的辨识度。

### 6.1.1 运动追踪

| 控件 | 输入或初始值 | 行为与用途 |
| --- | --- | --- |
| <span title="添加模板">**Add Template**</span> | 切换按钮 | 从当前或近期的已有框取样，或者进入点击取样状态 |
| <span title="模板区域">**Template area**</span> | 可视化编辑按钮 | 以 XYWH 方式移动或调整青色模板框，释放拖动后从当前帧重新取模板 |
| <span title="搜索区域">**Search area**</span> | 可视化编辑按钮 | 调整黄色搜索范围及其中心偏移；不改变模板图像 |
| <span title="标记偏移">**Mark offset**</span> | 点选按钮 | 指定最终标注中心相对识别特征中心的偏移 |
| <span title="搜索">**Search**</span> | <span title="预测">**Predict**</span> | `Predict / Follow / Fixed / Cursor` |
| <span title="倒放">**Reverse**</span> | 不勾选 | 勾选后向较小帧号追踪；切换时暂停 <span title="自动">**Auto**</span> |
| <span title="鼠标引导">**Mouse guided**</span> | 不勾选 | 与 <span title="光标">**Cursor**</span> 搜索联动；按住左键提供搜索中心，松开暂停 |
| <span title="速率">**Rate**</span> | 运行后更新 | 最近一段实际切帧速率，以正常播放的倍速表示；悬停可见解码等待和匹配耗时 |
| <span title="分数">**Score**</span> 与相邻 `≥%` | 阈值 72%，范围 0–100 | 最近一次最佳匹配分数及其最低接受值 |
| <span title="优势">**Margin**</span> 与相邻 `≥%` | 阈值 6%，范围 0–100 | 最佳与竞争位置的分数差及其最低接受值 |
| <span title="暂停条件">**Stop due to**</span> | <span title="匹配较差">**Poor match**</span> | `Poor match / No match / Never`，决定拒绝匹配后是否暂停 |
| <span title="显示拖尾">**Show trail**</span> | 跟随 <span title="显示设置">**Display**</span> 设置 | 与 <span title="显示设置 → 轨迹（已经过）">**Display → Trail before**</span> 同步；不单独建立另一套轨迹显示设置 |
| `Evolution %`（演化 %） | 5，范围 0–100 | 接受匹配后，新外观混入获胜模板的比例 |
| `Tether %`（回拉 %） | 10，范围 0–100 | 模板演化后，重新混入原始模板的比例 |
| <span title="删除">**Delete**</span> | 按钮 | 打开非模态的帧范围删除窗口 |

### 6.1.2 模板

| 控件 | 行为 |
| --- | --- |
| 模板列表复选框 | 决定该模板是否参与匹配；停用后不消耗该模板的匹配计算 |
| 模板列表行 | 显示缩略图、来源帧 `F…`、宽度及高度；单击查看原始模板预览 |
| 模板列表双击 | 选择该模板作为当前模板并跳到来源帧 |
| <span title="移除选中项">**Remove selected**</span> | 删除选中的一个或多个模板；保留已有标注点 |
| <span title="仅使用选中项">**Use selected only**</span> | 只启用选中模板，停用其余模板 |
| <span title="全部启用">**Enable all**</span> | 启用整个模板库 |
| 图像预览 | Ctrl + 滚轮以光标位置为中心缩放；中键拖动平移；双击恢复适应窗口 |

模板按当前视频数据会话和目标 ID 分别保留在内存中。暂停、切帧、人工修正、<span title="完成">**Finish**</span>、保存以及取消待提交标注均不自动删除模板；在同一数据会话内切回该 ID 可继续使用。不同 ID 及 <span title="视野锚点">**Camera Anchor**</span> 不共用模板。需要移除模板时使用 <span title="移除选中项">**Remove selected**</span>；临时不使用时取消其复选框。切换视频、重新建立数据会话或关闭程序后不保留此内存模板库；保存标注文件不等同于保存模板图像。

### 6.1.3 权重

| 控件 | 初始值与范围 | 用途 |
| --- | --- | --- |
| `Luma %`（亮度 %） | 35，0–100 | 亮度图样的归一化相关性权重 |
| `Gradient %`（梯度 %） | 30，0–100 | 梯度强度图样的相关性权重 |
| `Color %`（颜色 %） | 15，0–100 | 模板与候选区域颜色相似性的权重；比较方式由 <span title="高级">**Advanced**</span> 的 <span title="颜色">**Color**</span> 决定 |
| `Edge %`（边缘 %） | 15，0–100 | 边缘重叠程度的权重 |
| `Motion %`（运动 %） | 5，0–100 | 候选位置靠近本次搜索中心的先验权重 |
| <span title="权重">**Weights**</span> | 默认 <span title="已校准">**Calibrated**</span> | <span title="固定">**Fixed**</span> 使用固定输入比例；<span title="已校准">**Calibrated**</span> 标定后保持；<span title="自适应">**Adaptive**</span> 仅依据可信匹配缓慢更新 |
| <span title="重新计算">**Recalculate**</span> | 有模板且处于可确认目标帧时启用 | 暂停并重新标定共有权重，不重写已接受点 |
| <span title="背景">**Background**</span> | 默认自动周围背景 | 点击后在画面拖出背景／干扰区域；右键此按钮清除该区域并恢复自动背景 |
| `Rotate ±°`（旋转 ±°） | 未启用，默认范围值 90，允许 0–180° | 相对模板基准外观搜索正负旋转；±180° 覆盖全部方向 |
| `Scale ±%`（缩放 ±%） | 未启用，默认范围值 20，允许 0–75% | 相对模板基准尺寸搜索缩小与放大 |
| <span title="偏移 X / 偏移 Y">**Offset X / Offset Y**</span> | 0 / 0 px，允许 −65535–65535 | 当前活动模板的标记偏移，使用该模板的基准坐标 |
| <span title="预解码">**Decode ahead**</span> | 默认启用，可保存偏好 | 预解码后续一帧，将解码与当前帧匹配重叠执行 |
| <span title="匹配线程数">**Match workers**</span> | 默认 4，允许 1–16，可保存偏好 | 并行评估独立模板的 CPU 工作线程数；1 为串行 |

模板框初始尺寸为 19 × 19 px，搜索框初始尺寸为 90 × 90 px；二者主要通过画面调整。它们与人工 <span title="框宽/高">**Box W/H**</span> 是不同参数。

### 6.1.4 参数何时生效

| 修改类型 | 生效方式 |
| --- | --- |
| 人工 <span title="宽/高">**W/H**</span>、<span title="自动下一帧">**Auto next**</span> | 用于随后人工点及其切帧，不回写此前所有点 |
| <span title="分数">**Score**</span>、<span title="优势">**Margin**</span>、<span title="演化">**Evolution**</span>、<span title="回拉">**Tether**</span>、<span title="停止">**Stop**</span>、匹配权重 | 由后续匹配请求使用；已经接受的点不因改值重新判定 |
| <span title="搜索">**Search**</span>、<span title="鼠标引导">**Mouse guided**</span>、<span title="倒放">**Reverse**</span>、<span title="旋转">**Rotate**</span>/<span title="标尺">**Scale**</span> 开关及范围 | 修改时暂停，检查后重新运行 |
| <span title="模板">**Template**</span>/<span title="搜索">**Search**</span> 可视化区域 | 对模板区域重新取样，搜索区域只改变搜索配置；运行时点击则先暂停再调整，调整后用 <span title="继续">**Resume**</span> 继续 |
| <span title="X 偏移">**Offset X**</span>/Y、<span title="标记偏移">**Mark offset**</span> | 暂停并更新活动模板偏移；条件满足时更新当前帧框 |
| 模板启用、删除 | 暂停并改变后续参与匹配的模板集合 |
| <span title="显示拖尾">**Show trail**</span>、显示样式 | 只改变显示，不重算匹配或改写位置 |

运行中的匹配请求持有发出时的参数。某些数值修改不会自动中断已经开始的请求，因此需要严格比较两套设置时，应先 <span title="暂停">**Pause**</span>，再调整并运行。<span title="分数">**Score**</span>/<span title="优势">**Margin**</span> 颜色可按新阈值立即重判最近一次显示值，但不会据此撤回此前接受的记录。

### 6.1.5 高级

| 控件 | 默认值与范围 | 行为 |
| --- | --- | --- |
| <span title="候选">**Candidates**</span> | <span title="组合">**Combined**</span> | <span title="组合">**Combined**</span> 按原有亮度／梯度平均响应提出候选；<span title="多通道">**Multi-channel**</span> 让启用的外观通道分别提出候选，并统一去除同一空间峰附近的重复位置 |
| <span title="预算">**Budget**</span> | 12，允许 1–128 | 每个模板、每个搜索姿态的最多空间候选数；增加后需要计算更多候选，旋转／缩放会进一步放大开销 |
| <span title="颜色">**Color**</span> | <span title="均值">**Mean**</span> | <span title="均值">**Mean**</span> 比较平均 BGR；<span title="HSV 直方图">**HSV histogram**</span> 比较粗粒度色相／饱和度分布，仍使用原 <span title="颜色">**Color**</span> 权重 |
| <span title="保护模板更新">**Guard template updates**</span> | 默认关闭 | 将位置接受与模板学习分开；关闭时保留每次接受结果后更新模板的行为 |
| <span title="分数">**Score**</span> ≥% | 85，允许 0–100 | <span title="保护模板更新">**Guard template updates**</span> 下的学习分数门槛；不代替 <span title="运动追踪">**Track Motion**</span> 的位置接受阈值 |
| <span title="优势">**Margin**</span> ≥% | 10，允许 0–100 | <span title="保护模板更新">**Guard template updates**</span> 下的学习竞争分差门槛，以百分点表示 |
| <span title="可靠匹配数">**Reliable matches**</span> | 3，允许 1–100 | 同一模板连续赢得指定次数可靠匹配后允许更新；不延迟记录已接受位置 |
| <span title="预览间隔">**Preview every**</span> | 1，允许 1–999 帧 | 每 N 个追踪帧刷新一次画面，可尝试 4；匹配、模板更新和结果仍逐帧处理。暂停、失配、结束及手工操作保持立即刷新；<span title="鼠标引导">**Mouse guided**</span> 松开鼠标时立即显示已处理帧 |

<span title="预览间隔">**Preview every**</span> 在运行中立即生效并保存到 `tracking/preview_stride`，不暂停或改变匹配参数；手动切帧仍使用所选目标帧。其他 <span title="高级">**Advanced**</span> 参数改变时暂停 <span title="自动">**Auto**</span>，使在途旧结果失效，保留模板与待提交点。候选策略、预算或颜色方式改变后，重新建立权重标定依据；当前帧与已确认目标位置一致时自动请求重新标定，否则应在可靠目标位置使用 <span title="重新计算">**Recalculate**</span> 或 <span title="添加模板">**Add Template**</span>。数值门槛改变不重新改写此前接受点。参数偏好按 `tracking/` 键保存在 `settings.ini`。

**比较规程：** 固定视频区间、模板及位置接受阈值，以 <span title="组合">**Combined**</span>／12／<span title="均值">**Mean**</span> 为基线，再比较 <span title="多通道">**Multi-channel**</span>／24。记录错误目标、暂停与实际识别速率，确认候选增加的收益；随后单独比较 <span title="HSV 直方图">**HSV histogram**</span>。颜色分布可能帮助区分平均颜色相近的目标与背景，小模板或变化的外观也可能产生噪声，不能仅依据分数升高判断效果。

> **示例｜模板保护**　位置接受门槛为 <span title="分数">**Score**</span> 72%、<span title="优势">**Margin**</span> 6%，学习门槛为 85%、10%，<span title="可靠匹配数">**Reliable matches**</span>=3。<span title="分数">**Score**</span> 80%、<span title="优势">**Margin**</span> 8% 的位置可被记录，模板外观保持不变；同一模板连续三次达到学习门槛后，才执行 <span title="演化">**Evolution**</span>／<span title="回拉">**Tether**</span>。低于学习门槛、匹配失败、人工修正或获胜模板改变时重新积累计数。状态区分 <span title="允许更新">**Update allowed**</span>、<span title="正在收集证据">**Collecting evidence**</span>、<span title="暂缓更新">**Update held**</span> 等情况，悬停可读规则。

## 6.2 模板建立与模板库管理

### 6.2.1 建立模板的实际动作

继续追踪已有 ID 时，<span title="添加模板">**Add Template**</span> 或首次 <span title="自动运行">**Run Auto**</span> 可以从已有框自动取样。先用当前帧的框，再在追踪来向的 6 帧内找最近的框。例如倒向追踪时，当前帧之后是来向。使用来源帧的像素和框的实际位置、大小建立模板，已有标注保持原值。更远或位于追踪去向的框只提供最近的默认宽高，中心由操作者点击指定。

需要点击取样时，`Add Template` 进入选择状态，单击截取当前帧模板并产生 `manual_box` 待提交框。调整 <span title="模板区域">**Template area**</span> 后释放鼠标也会重新取样，并更新当前帧的待提交框。

Alt + Shift + 左键在视频内完成同样的取样，并跳到 <span title="追踪 → 运动追踪">**Tracking → Track Motion**</span>。只按 Alt + Shift、在视频外点击，均不进入模板选择流程。模板建立后必须手动点击 `Run Auto`；组合键不会自行开始连续识别。

模板数量不设固定前置要求：一个有效模板即可运行。模板来自不同帧时加入库中；同一帧再次取样会替换该来源帧的模板，不保留同帧多个模板。

### 6.2.2 取样原则

模板宜包含目标上可辨、在后续若干帧保持一致的纹理或轮廓。模板过小可能缺少区分不同位置的信息；过大可能把大量变化背景引入相似度计算。参见[视频第 2 章第 10 讲 · 21:27](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=1287s)。

| 图像条件 | 取样处理 | 预期效果 |
| --- | --- | --- |
| 目标上有稳定头部或胸部纹理 | 取该特征，必要时设置 <span title="标记偏移">**Mark offset**</span> | 识别特征与最终标注中心分离 |
| 光照发生明显变化 | 在新光照下补充一份模板 | 用新外观竞争匹配，不依赖旧样本逐帧演化 |
| 背景随位置明显变化 | 减少背景比例，并在代表位置补样 | 降低背景纹理主导评分的机会 |
| 遮挡或严重模糊 | 在清晰帧取样，遮挡段人工修正 | 避免把遮挡物当作新目标外观 |
| 区域近乎纯色 | 扩大到有结构的特征或更换位置 | 增加可定位信息 |

亮度变化极小的模板缺少有效定位证据，可能被保存到库中但无法产生有效匹配候选。模板存在不等于模板适合当前帧。

### 6.2.3 多模板的选择机制

每个启用模板独立评估候选，程序从可用结果中选择最佳匹配。不是先把所有模板平均成一张图，也不是要求每个模板同时通过。

同一空间位置由多个模板同时匹配到，不自动算作多个竞争目标；不同位置的高分结果可降低 <span title="优势">**Margin**</span>。增加模板能够覆盖不同外观，也会增加计算量和错误候选的机会。

> **示例**　模板 A 对亮处目标评分高，模板 B 对暗处目标评分高。目标进入暗处后可以由 B 获胜，A 保持原有样本；无需人为切换“当前 ID”。若 A 同时在另一只昆虫上得到接近 B 的高分，<span title="优势">**Margin**</span> 可能不足并暂停，需检查模板或缩小搜索区。

### 6.2.4 预览、启用与删除

列表单击只改变预览，不等于只使用这份模板，也不一定改变当前活动模板。预览显示原始截取图像，不显示每一步 <span title="演化">**Evolution**</span> 后的演化图像。

要操作某模板的来源位置及偏移，可双击其列表行：程序暂停、选择该模板并定位到来源帧。要限制匹配只用它，应再使用列表复选框或 <span title="仅使用选中项">**Use selected only**</span>。

模板复选框、启用操作和删除操作会暂停 <span title="自动">**Auto**</span>。全部模板停用时不能运行 <span title="自动">**Auto**</span>；需要至少启用一份。删除全部模板后，已有标注仍保留，状态按钮回到人工方式所用的 <span title="开始">**Start**</span>。

停用适合暂时排除旧光照、旧姿态样本；删除适合不再需要的样本。先检查预览再删除。局部 Ctrl + Z 针对点操作，不作为模板库管理的撤销入口。

> **示例｜管理**　库中有 F100、F500、F900 三个模板，只选中 F500 后按 <span title="仅使用选中项">**Use selected only**</span>，只有 F500 参与后续匹配；按 <span title="全部启用">**Enable all**</span> 恢复三者。<span title="移除选中项">**Remove selected**</span> 则从库中移除选中样本，不删除第 500 帧的位置记录。<span title="仅使用选中项">**Use selected only**</span> 之前应确认已有选中行；没有选中项时会停用全部模板。

![Fig 6-1](../figures/Fig_6-1_guide-template-active.png)\
*Fig 6-1 只启用第二份模板。稍后仍可重新启用库中的第一份模板。*

### 6.2.5 模板的生命周期

模板按当前视频数据会话和目标 ID 分别保留在内存中。暂停、普通导航、人工接管、<span title="追踪">**Tracking**</span> 子页切换、<span title="完成">**Finish**</span>、<span title="取消">**Cancel**</span> 及其他追踪会话结束动作均不自动清空模板库；同一数据会话内切回该 ID 可继续使用。切换视频、重新建立数据会话或关闭程序后不保留此缓存；需要主动删除模板时使用 <span title="移除选中项">**Remove selected**</span>。

普通标注 SQLite 保存位置和相关评分字段，不保存模板图像及可继续演化的模板库。重新打开结果后需要重新取模板再自动追踪。

> **示例｜光照变化时选用多个模板**

**条件：** 同一目标从亮处进入阴影，旧模板 <span title="分数">**Score**</span> 持续降低。

<span title="操作：">**Op：**</span> 在身份明确的阴影帧添加新模板，保留亮处模板供回到亮区时使用。观察两者在不同位置是否产生竞争；不再需要亮处样本时停用。分别检查两个样本的 <span title="标记偏移">**Mark offset**</span> 是否指向同一解剖位置。

**效果：** 同一 ID 根据外观由不同模板获胜。增加模板不增加同帧位置数量，也不消除所有身份歧义。

## 6.3 模板区域、搜索区域与搜索方式

### 6.3.1 两个区域的含义

| 区域 | 颜色 | 定义 | 改动后果 |
| --- | --- | --- | --- |
| <span title="模板区域">**Template area**</span> | 青色 | 用来描述目标外观的图像区域 | 重新截取当前帧图像，并影响自动输出框的基准尺寸 |
| <span title="搜索区域">**Search area**</span> | 黄色 | 本帧允许寻找模板的局部区域 | 改变可搜索位置与计算量，不修改模板图像 |

拖动框内可移动，拖动控制点可改大小。用 <span title="模板区域">**Template area**</span> 和 <span title="搜索区域">**Search area**</span> 各自摆放两个框，顺序任选。程序按当前设置的两处中心更新相对偏移。若先摆好搜索框，再在同一帧取模板，仍以刚摆好的搜索框为准。调整模板框会重新取样。退出调整后，两个框按保存的偏移随识别位置或引导位置一起移动。模板旋转时，搜索框与中心偏移同步旋转，搜索框保持设定的宽高。

候选模板须适合搜索区的实际轮廓。跨过图像边缘的搜索范围按原位置裁剪。匹配器在边缘尝试部分模板时，只用可见部分计算。搜索区过小会漏掉目标，过大会增加候选与处理耗时。

> **示例**　目标单帧可能水平移动 20 px，模板宽 19 px。将搜索框仅设为 20 px 宽，不能提供两侧各 20 px 的中心移动范围；还须计入模板自身宽度。

### 6.3.2 搜索中心

| 搜索方式 | 中心依据 | 适用条件 | 边界行为 |
| --- | --- | --- | --- |
| <span title="预测">**Predict**</span> | 已接受位置建立的 Kalman 匀速预测 | 位移具有一定连续性 | 急转、停顿或长期拒绝后可能偏离，需要扩展搜索区或人工重定位 |
| <span title="跟随">**Follow**</span> | 最近一次接受的识别位置 | 位移较小、速度不稳定 | 不向前外推速度；目标必须落在以旧位置为中心的范围内 |
| <span title="固定">**Fixed**</span> | 固定绝对中心 | 固定活动区、接近静止的目标 | 目标离开范围后不自动跟随 |
| <span title="光标">**Cursor**</span> | 视频中的鼠标位置 | 人工知道目标所在区域 | 与 <span title="鼠标引导">**Mouse guided**</span> 联动，须按住左键引导 |

<span title="预测">**Predict**</span>、<span title="跟随">**Follow**</span> 和 <span title="光标">**Cursor**</span> 先取得参考中心，再应用设置的搜索偏移。<span title="固定">**Fixed**</span> 使用固定绝对中心。当前帧的框显示该帧的姿态，只有匹配下一帧时才将预测应用于下一帧。人工校正、暂停恢复和反向续追保留相对偏移。改动搜索区域后，<span title="继续">**Resume**</span> 会用新范围重新识别。

运动预测以识别特征中心为依据。设置 <span title="标记偏移">**Mark offset**</span> 后，最终标注中心可与该中心不同；人工指定的是最终目标位置，程序据偏移反求识别中心。

### 6.3.3 鼠标引导规程

1. 建立可用模板。
2. 启用 <span title="鼠标引导">**Mouse guided**</span>，<span title="搜索">**Search**</span> 同步为 <span title="光标">**Cursor**</span>。参见[视频第 2 章第 05 讲 · 13:21](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=801s)。
3. 退出 <span title="模板区域">**Template area**</span>、<span title="搜索区域">**Search area**</span> 或 <span title="标记偏移">**Mark offset**</span> 等显式编辑工具。
4. 将光标放在目标附近，按住左键。
5. 随画面变化移动光标，维持目标位于黄色搜索区域内。
6. 松开左键或移出视频，追踪立即暂停；再次按住可继续。

<span title="鼠标引导">**Mouse guided**</span> 正常运行时只引导搜索区域，不把每次鼠标位置直接当作标注中心，接受条件仍由 <span title="分数">**Score**</span> 和 <span title="优势">**Margin**</span> 决定。因低分或无候选暂停后，普通左键点击直接指定人工位置，无需 Alt；显式区域编辑工具仍优先处理框的拖动。人工校正连续两帧通过核验后，等待再次按住左键提供引导，松开即暂停；<span title="自动下一帧">**Auto next**</span> 已切到的未标帧会先被处理。也可用 <span title="继续">**Resume**</span> 或指针位于视频内时的 Space 回到自动引导。Alt + 左键始终可用于主动人工接管。

取消 <span title="鼠标引导">**Mouse guided**</span> 时，<span title="光标">**Cursor**</span> 搜索回到 <span title="预测">**Predict**</span>；从 <span title="搜索">**Search**</span> 主动选择 <span title="光标">**Cursor**</span> 也会启用 <span title="鼠标引导">**Mouse guided**</span>。仅点击 <span title="自动运行">**Run Auto**</span> 而没有按住左键时，程序提示等待鼠标引导。

### 6.3.4 倒序追踪

勾选 <span title="倒放">**Reverse**</span> 后，从当前帧向第 1 帧运行。切换方向会暂停并使在途结果失效，模板与待提交点保留。<span title="自动下一帧">**Auto next**</span>、<span title="沿用前框">**Previous box**</span> 和已有点冲突判断使用同一方向。参见[视频第 2 章第 14 讲 · 32:07](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=1927s)。

> **示例**　第 600 帧目标清晰，第 500–599 帧尚未标注。可在 600 帧建立模板，勾选 <span title="倒放">**Reverse**</span>，向前补到 500 帧。到达第 1 帧自动停止；仍需 <span title="完成">**Finish**</span> 提交。<span title="速率">**Rate**</span> 显示正倍速，不以负号表达倒序。

## 6.4 匹配评分与停止条件

### 6.4.1 分数的组成

程序先按 <span title="高级">**Advanced**</span> 的 <span title="候选">**Candidates**</span> 策略提出有限数量的空间候选，再对候选计算以下五项特征，按 <span title="权重">**Weights**</span> 合成分数。<span title="组合">**Combined**</span> 使用亮度及梯度平均响应；<span title="多通道">**Multi-channel**</span> 轮流使用启用的亮度、梯度、平均颜色粗筛及边缘响应，并在各通道间抑制邻近重复峰。颜色直方图用于候选精算，颜色候选粗筛仍使用平均颜色。不同位置中分数最高者为最佳候选。

| 特征 | 原理 | 调整权重的典型影响 |
| --- | --- | --- |
| <span title="亮度">**Luma**</span> | 灰度图样的归一化相关，负相关按 0 处理 | 增大后更重视明暗纹理是否对齐 |
| <span title="梯度">**Gradient**</span> | 梯度强度图样的归一化相关 | 增大后更重视纹理变化与轮廓附近的强弱结构 |
| <span title="颜色">**Color**</span> | <span title="均值">**Mean**</span> 比较平均 BGR 差；<span title="HSV 直方图">**HSV histogram**</span> 比较归一化色相／饱和度分布，以 1 减去 Bhattacharyya 距离得到相似度 | 分布不同但平均颜色相近时，直方图可能更有区分力；颜色相似不代表同一个体 |
| <span title="边缘">**Edge**</span> | 比较边缘像素的交集与并集 | 增大后更重视边缘重叠；模糊可能削弱该项 |
| <span title="运动">**Motion**</span> | 候选靠近本次搜索中心时得到更高先验值 | 有助于抑制远处竞争位置；预测错误时也可能偏好错误区域 |

<span title="固定">**Fixed**</span> 模式下五个输入作为相对权重归一化，合计不必恰好等于 100。某项为 0 时，该项不进入最终加权分数；全部设为 0 会失去有效评分依据，应避免。<span title="已校准">**Calibrated**</span>／<span title="自适应">**Adaptive**</span> 显示当前有效百分比，固定输入比例独立保留。<span title="组合">**Combined**</span> 候选始终由亮度和梯度提出；<span title="多通道">**Multi-channel**</span> 中停用的外观通道不提供额外候选。两种策略都受 <span title="预算">**Budget**</span> 限制，未执行全搜索区每个位置的五项精算。<span title="运动">**Motion**</span> 仍为位置先验，尚未计算局部光流。

> **示例｜权重**　若提高 <span title="梯度">**Gradient**</span> 而降低 <span title="颜色">**Color**</span>，轮廓结构相似但整体颜色略变的候选可能更有优势；若提高 <span title="颜色">**Color**</span>，平均颜色不同的背景候选影响可能下降，但同色邻近昆虫仍可能竞争。提高 <span title="运动">**Motion**</span> 会更偏向搜索中心附近，目标急转离开预测中心时反而可能不利。比较某项影响时，宜一次只调整一项并核对同一帧；不能保证所有画面都随同一权重增加而更准确。

<span title="分数">**Score**</span> 是本程序的加权匹配指标，不是“目标身份正确的概率”，也不是 YOLO confidence。相同数值在不同模板、搜索范围和权重下不一定具有相同可靠性。

### 6.4.2 优势的定义

设最佳候选分数为 `S₁`，另一空间位置的竞争分数为 `S₂`：

$$
\mathrm{Margin} = S_1 - S_2
$$

邻近像素构成的同一响应峰、同位置的不同模板或姿态，不直接作为另一目标计入竞争分数。<span title="优势">**Margin**</span> 用于区分“最佳位置是否明显优于其他位置”。

界面以百分数显示，但 <span title="优势">**Margin**</span> 表示两个分数的差。例如 85% − 81% = 4 个百分点；<span title="优势">**Margin**</span> 阈值 6% 在这里表示差至少为 0.06，不表示差值除以 85%。参见[视频第 2 章第 13 讲 · 29:02](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=1742s)。

### 6.4.3 接受条件与颜色

匹配位置必须同时满足：

`Score ≥ Score 阈值`，并且 `Margin ≥ Margin 阈值`。

等于阈值可通过。<span title="分数">**Score**</span> 和 <span title="优势">**Margin**</span> 分别按各自条件显示绿色或红色。

| 最佳分数 | 竞争分数 | <span title="优势">**Margin**</span> | 阈值 72% / 6% 下的结果 | 原因 |
| --- | --- | --- | --- | --- |
| 85% | 74% | 11% | 接受 | 两项均通过 |
| 85% | 81% | 4% | 拒绝 | 外观分高，但不同位置之间歧义较大 |
| 68% | 40% | 28% | <span title="拒绝">**Reject**</span> | 位置虽相对突出，外观相似度仍不足 |
| 72% | 66% | 6% | 接受 | 两项均恰好达到阈值 |

显示值描述最近一次尝试匹配的结果。暂停后跳到其他帧、进行普通人工标记或只调整显示，不会自动为当前帧重新评分；不能把保留的绿色数值当作当前帧已经重新通过识别。

### 6.4.4 暂停条件

| 停止策略 | <span title="暂停条件">**Stop due to**</span> | 未通过接受条件时是否写入自动点 |
| --- | --- | --- |
| <span title="匹配较差">**Poor match**</span> | 没有候选，或 <span title="分数">**Score**</span> / <span title="优势">**Margin**</span> 任一未达阈值 | 否 |
| <span title="无匹配">**No match**</span> | 没有候选，或最佳 <span title="分数">**Score**</span> 不超过 20% | 否；高于 20% 但仍未达接受阈值时继续尝试后续帧 |
| <span title="从不">**Never**</span> | 不因普通匹配拒绝而暂停 | 否；继续尝试后续帧 |

停止策略只决定拒绝后是否继续运行，不改变接受标准。<span title="从不">**Never**</span> 不表示把每帧最高分位置全部写入，也不表示遇到视频结束、解码错误或已有点冲突后仍继续。

> **示例**　<span title="分数">**Score**</span> 阈值为 72%、<span title="优势">**Margin**</span> 阈值为 6%，某帧得到 <span title="分数">**Score**</span> 65%、<span title="优势">**Margin**</span> 10%。<span title="匹配较差">**Poor match**</span> 暂停；<span title="无匹配">**No match**</span> 和 <span title="从不">**Never**</span> 可以继续尝试下一帧，但这一帧不新增自动标注。

两个目标交会时，最高分可能仍很高。检查第一、第二候选的分差，再回到最后一个确认无误的帧。用该帧的目标纹理更新模板，搜索区要覆盖下一帧的位置。恢复追踪后再看交会结束的几帧。

![Fig 6-2](../figures/Fig_6-2_tracking-margin.png)\
*Fig 6-2 左图为第 10 帧，两候选得分相差 5.2 个百分点。校正位置并重新取样后，在第 29 帧检查追踪框跟随的个体。*

### 6.4.5 阈值调整顺序

发现连续拒绝时，应依次检查身份、画面帧、模板内容、搜索覆盖和候选位置，再判断是否调整阈值。仅降低阈值可能使错误目标通过。

- <span title="分数">**Score**</span> 低、<span title="优势">**Margin**</span> 高：优先检查外观变化、模板尺寸或模糊。
- <span title="分数">**Score**</span> 高、<span title="优势">**Margin**</span> 低：优先检查相似目标、背景纹理、过大的搜索区或不再适用的模板。
- 两项都低：先人工重新定位并检查模板。
- <span title="分数">**Score**</span>、<span title="优势">**Margin**</span> 都高而目标错误：说明图像相似性不足以确认身份，需要人工约束或更换识别特征。

### 6.4.6 固定、已校准与自适应

| 模式 | 权重来源 | 后续变化 |
| --- | --- | --- |
| <span title="固定">**Fixed**</span> | 用户输入的五项相对比例 | 仅在用户修改输入时变化 |
| <span title="已校准">**Calibrated**</span> | 设置模板时，利用目标与背景的已有分项得分标定一套共有权重 | 跟踪过程中保持；新增模板、重新标定或改变启用模板集合时可重新汇总 |
| <span title="自适应">**Adaptive**</span> | 以相同共有标定为起点 | 仅在可靠匹配中低频、缓慢更新，低分或人工接管时冻结 |

默认 <span title="已校准">**Calibrated**</span>。需要修改基础比例或停用某一通道时，先切至 <span title="固定">**Fixed**</span>，调整输入，再选择目标模式。切回 <span title="固定">**Fixed**</span> 恢复保留的输入比例，不把自动结果反复作为下一轮输入。模式和固定比例保存在 settings.ini；模板、背景区域及在线权重状态属于当前追踪会话。

标定在已知正确的模板中心比较目标响应与可用背景候选的 <span title="亮度">**Luma**</span>、<span title="梯度">**Gradient**</span>、<span title="颜色">**Color**</span>、<span title="边缘">**Edge**</span> 分项得分。各通道的区分能力由“目标分项 − 背景分项”估计，按非负下限及固定基础比例加权并归一化。显式置零的外观通道保持停用；多个通道启用时限制单一通道占用过高。多个启用模板的有效统计以稳健汇总形成同一套外观权重，不因本帧获胜模板变化而立即切换另一套比例。

<span title="运动">**Motion**</span> 是搜索中心先验，不属于模板与背景的图像差异；共有标定模式将其限制为较弱的独立比例，通常不超过 10%。若所有外观通道均停用，则无法从外观进行有效标定，应先恢复至少一项可靠外观线索。

本功能仅决定采用何种权重。原有亮度／梯度候选生成、<span title="颜色">**Color**</span> 均值差、<span title="边缘">**Edge**</span> 重叠及 <span title="运动">**Motion**</span> 距离评分的计算方法保持一致；它不会让 <span title="颜色">**Color**</span>／<span title="边缘">**Edge**</span> 在结构候选之外另行搜索。标定状态提示 <span title="证据有限">**Limited evidence**</span> 时，表示证据不足，保留上一套可用权重；不表示已经证明这些比例最优。

### 6.4.7 背景框选与重新标定规程

1. 在目标可确认的帧设置模板，查看五项有效百分比及标定状态。
2. 自动周围背景足够时不必额外框选。若存在特定相邻干扰，点击 <span title="背景">**Background**</span>，在画面中拖出包含干扰但不包含目标的区域。
3. 区域应至少容纳模板；过小的背景区不能提供完整比较窗口，程序退回可用周围背景证据。
4. 当前目标位置可确认时重新标定；若已跳到未定位的另一帧，先人工修正或重新设置模板，再按 <span title="重新计算">**Recalculate**</span>。
5. Esc 或画布右键取消尚未完成的背景框选，不提交整个追踪会话。右键 <span title="背景">**Background**</span> 按钮清除已选背景区。
6. 检查同一段的候选位置、<span title="分数">**Score**</span> 和 <span title="优势">**Margin**</span>，再决定继续 <span title="自动">**Auto**</span>；标定本身不修正已有轨迹点。

<span title="背景">**Background**</span> 保存背景区域的坐标，在标定执行帧中读取该区域，不在每个追踪帧中持续更新。以后按 <span title="重新计算">**Recalculate**</span> 或添加新模板时，会在相应标定帧重新读取这些坐标处的图像；它不是永久冻结的背景截图，也不是整幅场景背景模型。<span title="自适应">**Adaptive**</span> 的可信匹配更新仍独立于该区域的逐帧取样。

背景矩形使用原视频坐标，在 <span title="视野">**Camera**</span> 稳定与 固定画布 下沿既有坐标映射显示。它只用于权重证据，不是标注框，不限制实际搜索位置，也不改变 <span title="搜索区域">**Search area**</span>。背景比较使用完整模板窗口的亮度、梯度、颜色与边缘响应，不只采样平均颜色。即使背景均匀，背景框的宽、高也分别须不小于参与标定的模板宽、高；使用不同尺寸模板时，应能容纳其中最大的模板。可选一片有代表性的紧凑区域，无须覆盖整幅画面；过小区域退回周围背景证据。<span title="固定">**Fixed**</span> 模式保留手工权重，不根据此区域重新分配。

> **示例**　目标与木板平均颜色相近，但纹理和边缘差异明显。标定可降低 <span title="颜色">**Color**</span> 的相对比例，增加能区分目标的结构线索；若相邻昆虫的结构也高度相似，<span title="优势">**Margin**</span> 仍可能不足，应缩小搜索范围或人工重定位，而不是把权重调整视为身份识别保证。

### 6.4.8 自适应的可信条件与冻结

<span title="自适应">**Adaptive**</span> 只观察已经满足接受条件、且 <span title="分数">**Score**</span>／<span title="优势">**Margin**</span> 留有余量的位置。明显远离预测中心的跳位、失败及接近阈值的结果不用于学习。人工修正后重新积累可靠观测，先冻结若干次，避免将旧预测或错误候选直接固化为新权重。

权重更新以每 20 次可信观测为间隔，目标权重只按 5% 与现有权重融合，从后续匹配开始使用。这个更新速率独立于 <span title="演化">**Evolution**</span> 和 <span title="回拉">**Tether**</span>：前两者分别控制模板图像演化与原始模板回拉，不能替代权重学习速度。被取消、过期或未接受的 Worker 结果不改变已接受的在线状态。

状态行区分已标定、积累证据、更新完成及冻结原因。比较模式效果时，应核对真实目标位置、串目标和人工介入次数；<span title="分数">**Score**</span> 上升不等同于追踪更准确。

## 6.5 模板演化与原始模板约束

### 6.5.1 演化与回拉

每份模板包含原始取样图像和供后续匹配使用的演化图像。获胜模板只在位置被接受且允许外观更新时改变；其他模板不因这一帧一起改变。拒绝的候选不演化模板。<span title="保护模板更新">**Guard template updates**</span> 关闭时，每次接受位置都允许更新；启用时还须通过学习门槛和连续可靠次数，详见 6.1.5。

记：`T₀` 为原始模板，`T` 为本次匹配使用的演化模板，`P` 为接受位置的图像，`E = Evolution / 100`，`H = Tether / 100`：

$$
\begin{aligned}
\text{先演化：}\quad T' &= (1-E) \times T + E \times P \\
\text{再约束：}\quad T_{\mathrm{next}} &= (1-H) \times T' + H \times T_0
\end{aligned}
$$

图像混合按像素计算，整数图像会有舍入。启用旋转或缩放时，先把接受位置图像反变换到模板基准坐标，再进行混合。

| 设置 | 行为 | 适用理解 |
| --- | --- | --- |
| <span title="演化">**Evolution**</span> = 0，<span title="回拉">**Tether**</span> = 0 | 演化图像保持不变 | 完全固定外观 |
| <span title="演化">**Evolution**</span> = 0，<span title="回拉">**Tether**</span> > 0 | 不引入新匹配图像，已有演化结果逐步回归原图 | 不等于冻结此前已经演化的模板 |
| <span title="演化">**Evolution**</span> 增大 | 更快吸收新外观 | 可跟随变化，也更易把一次错误吸收进模板 |
| <span title="回拉">**Tether**</span> 增大 | 更强地保留原始模板影响 | 抑制漂移，但可能不易适应明显光照变化 |
| <span title="回拉">**Tether**</span> = 100 | 每次更新后恢复原始模板 | 后续匹配使用原始外观 |
| <span title="演化">**Evolution**</span> = 100，<span title="回拉">**Tether**</span> = 0 | 以最近接受位置图像替换演化模板 | 对连续变化响应快，对错误接受敏感 |

> **示例**　<span title="演化">**Evolution**</span> = 5%、<span title="回拉">**Tether**</span> = 10% 时，更新结果约由 85.5% 的旧演化模板、4.5% 的本次匹配图像和 10% 的原始模板组成。5% 不是“拿上一帧位置与当前帧位置平均”，也不是轨迹坐标平滑力度。

### 6.5.2 演化与多模板的关系

逐步亮度变化可由演化适应；出现明显新姿态、新遮挡关系或背景变化时，可补充代表性模板。模板库是多份独立外观样本，<span title="回拉">**Tether**</span> 约束各自回到自己的原始图像，不会把不同模板互相混合。参见[视频第 2 章第 03 讲 · 05:21](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=321s)。

沿原追踪方向退回可靠位置重新运行时，程序可以恢复模板库的原始外观，并从当前可靠点重建预测起点，避免直接沿用错误段后方的演化状态。该行为不恢复已经被删除的模板，也不替代对错误标注的覆盖或删除。

## 6.6 旋转、缩放与标记偏移

### 6.6.1 旋转与尺度

启用 `Rotate ±°`（旋转 ±°） 后，搜索相对模板基准外观的正负旋转；启用 `Scale ±%`（缩放 ±%） 后，搜索相对模板基准尺寸的缩放。二者可分别或同时启用。

> **示例**　<span title="旋转">**Rotate**</span> ±30°、<span title="标尺">**Scale**</span> ±20% 表示围绕该模板搜索约 −30° 至 +30°、0.8 至 1.2 倍的外观。下一帧仍相对该模板基准搜索，不把 1.2 倍逐帧累乘。

算法使用由粗到细的离散姿态候选：粗角度间距不大于约 10°，粗尺度间距不大于约 0.1，再细化最佳姿态附近。输出角度和比例是模板匹配近似值，不是连续精密姿态测量。

变换产生的无效填充区不作为评分依据。搜索框容不下的姿态候选会被跳过。范围越大、同时启用的变化越多，计算量越高。

改变开关或范围会暂停 <span title="自动">**Auto**</span>。应先调整 <span title="搜索区域">**Search area**</span>，再继续运行。替换或新建模板重新定义该样本的角度零点和基准尺寸。

### 6.6.2 输出框与姿态

标注仍使用轴对齐 `x/y/w/h`。旋转后的模板以轴对齐外接框表示，因此框可能比目标本体宽；这不表示保存了旋转矩形。相应匹配角度和比例另记为 `match_rotation_deg` 与 `match_scale`。

正角度表示原图中的逆时针外观变化。该值相对模板，不等于稳定后的绝对身体朝向，也不扣除真实目标形变、遮挡和视野投影的影响。

### 6.6.3 标记偏移的含义

识别中心与标注中心可以不同。模板可放在头部/纹理斑块等清晰特征上，最终位置则落在身体中心或其他约定点。

操作规程：

1. 在当前帧完成模板取样或接受匹配。
2. 点击 <span title="标记偏移">**Mark offset**</span>。参见[视频第 2 章第 08 讲 · 17:32](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=1052s)。
3. 在视频中点击最终希望记录的目标中心。
4. 检查最终框的位置，再运行 <span title="自动">**Auto**</span>。

若当前显示帧不是引擎已取样或已识别的帧，程序要求先在该帧设置模板，不从不对应的旧识别位置计算偏移。

也可在 <span title="权重">**Weights**</span> 输入 <span title="X 偏移">**Offset X**</span>/Y。数值对应当前活动模板；修改前可在 <span title="模板">**Templates**</span> 双击所需样本。不同模板各自保存偏移，不会因修改一个模板自动重写所有模板。

### 6.6.4 偏移变换原理

设模板基准偏移为 `(dx, dy)`，识别尺度为 `s`，角度为 `θ`，识别中心为 `(xr, yr)`。原图 y 轴向下时：

$$
\begin{aligned}
\Delta x &= s \times (\cos\theta \times \mathrm{dx} + \sin\theta \times \mathrm{dy}) \\
\Delta y &= s \times (-\sin\theta \times \mathrm{dx} + \cos\theta \times \mathrm{dy}) \\
\text{标注中心} &= (\mathrm{xr} + \Delta x,\; \mathrm{yr} + \Delta y)
\end{aligned}
$$

> **示例**　识别特征中心为 `(100, 80)`，最终身体中心位于其下方 12 px，偏移为 `(0, 12)`。无旋转、尺度为 1 时记录约 `(100, 92)`；尺度变为 1.2 时偏移变为 14.4 px；逆时针旋转 90° 时，该基准向下偏移转向原图右侧。

修改偏移会影响该模板的后续结果；当引擎位置与当前帧一致时，也更新当前帧待提交框。它不是对整条已生成轨迹执行平移。整段平移使用 <span title="轨迹编辑">**Trajectory**</span> 的 <span title="变换">**Transform**</span>。

偏移改变框中心，不独立规定最终框尺寸。<span title="自动">**Auto**</span> 的初始框仍取自匹配模板的外接范围；需要更贴合身体轮廓时使用适当模板尺寸、<span title="辅助">**Assist**</span> 或其他框编辑操作。

> **示例｜用头部模板定位身体中心**

<span title="操作：">**Op：**</span> 用头部特征取模板，<span title="标记偏移">**Mark offset**</span> 点击身体中心；需要姿态变化时启用适度 <span title="旋转">**Rotate**</span>/<span title="标尺">**Scale**</span>；<span title="辅助">**Assist**</span> 以偏移后框为依据细化。添加另一帧模板时重新核查该样本偏移。

**效果：** 图像匹配依据头部，最终 x/y 表示身体约定位置。偏移随估计姿态变换，但目标身体变形或相对头部运动并不能由一个固定偏移向量完整表达。

## 6.7 框细化 辅助

### 6.7.1 共同行为

<span title="辅助">**Assist**</span> 对人工标记和接受的自动标记均可用。位置先立即形成初始框，之后后台尝试细化；细化失败时保留初始框，不删除该点。参见[视频第 2 章第 06 讲 · 14:25](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=865s)。

所有细化结果都必须通过局部边界检查：

- 保持初始指定位置在框内；人工点击位于图像边缘时，还检查真实点击位置。
- 横向中心变化不超过 `max(2 px, 初始宽度 / 2)`，纵向不超过 `max(2 px, 初始高度 / 2)`。
- 宽度不超过 `max(8 px, 初始宽度 × 2)`，高度不超过 `max(8 px, 初始高度 × 2)`。
- 坐标有效且尺寸为正。跨越画面边缘的框保留原追踪结果。

> **示例**　初始框 10 × 8 px，允许的宽高上限为 20 × 16 px，中心各轴偏移上限为 5 px、4 px。模型检出一个 60 × 40 px 的邻近大区域时，不会用它替换初始框。

### 6.7.2 关闭辅助细化

不进行图像细化，保留人工或模板匹配的初始框。适合框大小有固定定义、目标图像较模糊或需要严格控制标记范围的任务。

### 6.7.3 边缘

在初始中心附近分析颜色相近区域，结合边缘阻断寻找包含中心的连通区域，以其包围范围生成候选框。过小、过大、无可靠连通区域或未通过共同边界检查时保留初始框。参见[视频第 2 章第 12 讲 · 26:57](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=1617s)。

<span title="边缘">**Edge**</span> 不识别 `bee`、`hornet` 等语义类别。在目标与背景颜色接近、纹理断裂或边缘模糊时，结果可能被拒绝；无需为保留原框的行为重复点击。

### 6.7.4 YOLO

使用 <span title="推理">**Inference**</span> 中配置的模型、<span title="设备">**Device**</span>、<span title="半精度">**Half**</span> 等设置，通过外部 InferenceWorker 对局部 ROI 推理。模型按需加载并复用；不要求先对整个视频完成推理。

操作规程：

1. 在开始 <span title="追踪">**Tracking**</span> 会话前，到 <span title="推理">**Inference**</span> 选择有效模型及运行设备。
2. 确认目标类别与模型类别名称一致，名称比较忽略大小写。
3. 回到 <span title="追踪">**Tracking**</span>，将 <span title="辅助">**Assist**</span> 设为 `YOLO`。
4. 进行人工点选或 <span title="自动">**Auto**</span>。观察初始框及随后返回的细化结果。
5. 状态提示模型不存在、类别不存在、设备错误或推理失败时，修正配置；已有初始框保留。

局部候选先限定为同类别，并在包含初始点的候选中优先选择中心较近者；最终仍必须满足共同边界检查。ROI 推理使用自身的局部配置，不能假定所有全视频推理参数都逐项作用于 <span title="辅助">**Assist**</span>。模板匹配的 <span title="分数">**Score**</span> 阈值也不控制 YOLO 置信度。

YOLO 支持运行环境可用的设备；选择 auto 时按检测环境的可用设备选择，CUDA 可用时可以使用 GPU。半精度只在支持的设备上生效。模板自动追踪本身仍使用 CPU/OpenCV，启用 GPU YOLO Assist不会把模板匹配也变为 GPU 算法。

### 6.7.5 异步与时效性

细化不等待用户下一次点击，也不保证每个快速产生的点都完成 YOLO 处理。队列保留一个在途请求和最新等待请求，较旧的等待工作可被替换，避免延迟不断累积。

同帧重新标记、暂停、导航、切换 <span title="辅助">**Assist**</span>、<span title="完成">**Finish**</span> 或 <span title="取消">**Cancel**</span> 后，失效结果不能再覆盖新的位置或已结束的会话。被接受的细化合并进其原始点操作的局部撤销记录，不额外增加一条点操作。

全视频推理运行时，ROI 辅助暂不可用，人工初始框仍可记录；全视频推理结束后可重新准备辅助模型。更换模型、设备或精度后，下一次辅助请求会按新配置准备 worker。

外部独立 InferenceWorker 必须支持 ROI 服务接口。旧的独立 worker 不支持时，状态行提示问题并保留初始框；不能据此推断原始人工标记失败。

## 6.8 运行速度与绘制设置

### 6.8.1 速度与速率

底部 <span title="速度">**Speed**</span> 控件限制 <span title="自动">**Auto**</span> 和 <span title="鼠标引导">**Mouse guided**</span> 的实际显示切帧速度上限。若视频标称 25 FPS，<span title="速度">**Speed**</span> = 1 时最多按约每秒 25 帧的节奏推进；<span title="速度">**Speed**</span> = 2 时上限约为每秒 50 帧。

<span title="速率">**Rate**</span> 根据最近约 2 s 的实际帧进度与标称 FPS 显示倍速。只有结果确实等待限速时，才追加类似 `0.99x (limit 1x)` 的内容；识别本身未到上限时不显示 limit。刚开始、暂停或重新定位附近的短时 <span title="速率">**Rate**</span> 不代表稳定吞吐量。

识别慢于上限时逐帧继续，不跳过图片来凑播放倍速。匹配失败但停止策略允许继续的帧仍会被尝试，只是不生成有效自动点。

### 6.8.2 预解码与匹配线程数

<span title="预解码">**Decode ahead**</span> 提前解码随后一张图片，同时匹配当前帧。它不提前接受未来结果，也不让模板演化跨越帧顺序。暂停或人工修正后，过期预解码、匹配结果失效。

<span title="匹配线程数">**Match workers**</span> 在多个启用模板之间并行评估。模板独立评分可以并行，但预测器更新、获胜模板演化和逐帧写入必须按追踪顺序执行。只有一个模板时，增加此数值不会把相邻多帧同时独立追踪。

比较性能时，应使用同一段视频、相同模板、搜索范围和姿态设置，分别测试 1、2、4 等工作线程。<span title="速率">**Rate**</span> 已达 <span title="速度">**Speed**</span> 上限时，界面倍速无法直接反映额外计算能力，应结合 <span title="速率">**Rate**</span> 悬停中的 `Decode wait` 和 `match` 耗时判断。

### 6.8.3 性能调整次序

1. 检查是否已被 <span title="速度">**Speed**</span> 限速。
2. 停用过时或无关模板。
3. 缩小到足以覆盖运动的搜索范围。
4. 只在确有外观旋转或尺度变化时启用相应搜索，并限制范围。
5. 比较 <span title="预解码">**Decode ahead**</span> 与 <span title="匹配线程数">**Match workers**</span> 的实际耗时。参见[视频第 2 章第 07 讲 · 15:54](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=954s)。
6. 在长轨迹显示中使用合适的 <span title="轨迹（已经过）">**Trail before**</span>/after 帧窗口；需要时启用 OpenGL 渐变 shader。
7. 区分模板匹配、<span title="YOLO 辅助">**YOLO Assist**</span>、解码及绘制开销，不以总 CPU 占用率单独判断瓶颈。

倒序通常需要更多随机定位，可能慢于正向顺序解码。首次建立视频索引也可能暂时增加定位等待。

### 6.8.4 标注渲染器与渐变着色器

入口：<span title="显示设置 → 标注渲染器 → 渐变着色器">**Display → Overlay renderer → Gradient shader**</span>。

shader 是在图形设备上执行的绘制程序。这里用于根据轨迹点与当前帧的时间关系计算渐变颜色、透明度和线宽，不用于识别目标。

| 绘制条件 | 行为 |
| --- | --- |
| OpenGL，启用 <span title="渐变着色器">**Gradient shader**</span> 且可用 | 播放、<span title="追踪">**Tracking**</span> 待提交 trail 和 OpenGL 视频导出共享渐变绘制路径 |
| 关闭 <span title="渐变着色器">**Gradient shader**</span> | 使用原有轨迹绘制路径 |
| <span title="Qt 栅格">**Qt raster**</span> | 使用 Qt 绘制，不执行该 OpenGL shader |
| wave 波浪线样式 | OpenGL shader 直接支持；Qt/CPU 路径也可显示，不改变轨迹坐标 |
| shader 编译或配置不可用 | 显示回退原因，并使用已有绘制路径继续显示 |

<span title="模板">**Template**</span>/<span title="搜索">**Search**</span> 框、控制手柄、曲线预览和悬停圆环等少量交互元素保留 Qt 绘制。标注框及轨迹使用已有 Qt/OpenGL 标注后端。启用 <span title="渐变着色器">**Gradient shader**</span> 不需要 CUDA，也不启用 GPU 模板匹配。

播放及导出中轨迹的颜色、透明度和线宽取决于相同显示配置。预览后端可选 <span title="自动">**Auto**</span>、OpenGL、<span title="Qt 栅格">**Qt raster**</span>；导出后端可选 <span title="自动">**Auto**</span>、OpenGL、CPU。导出使用 OpenGL 路径时可使用 shader，CPU 路径不使用该 shader。导出的轨迹图形不改变原标注 SQLite。

<span title="渐变着色器">**Gradient shader**</span> 自身失败后的回退，与整个 OpenGL 标注后端不可用时的处理不同。前者可回到原有 OpenGL 绘制方式；后者按 <span title="标注渲染器">**Overlay renderer**</span> 的后端回退流程处理，可能要求确认改用 <span title="Qt 栅格">**Qt raster**</span>。

## 6.9 状态提示与处理步骤

| 状态提示或现象 | 含义 | 处理步骤 |
| --- | --- | --- |
| `Open a video first.` | 尚无有效视频尺寸或视频路径 | 先打开视频并等待画面可用 |
| `Enter a non-negative integer Track ID.` | ID 不是可用非负整数 | 检查空白、符号、小数或文字；重新 <span title="使用 ID">**Use ID**</span> |
| `Class cannot be empty` | 会话类别为空 | 填写类别再开始 |
| `Enable at least one template in Templates.` | 库内模板全部停用 | 勾选所需样本，返回运行 |
| `Set a template first.` | 自动运行所需会话或模板状态未就绪 | 核对当前目标 ID 及其可用模板；需要时启动会话并取样模板，不因 <span title="完成">**Finish**</span>/<span title="取消">**Cancel**</span> 就假定模板已清空 |
| <span title="无匹配">**No match**</span> | 没有可用图像候选 | 检查模板纹理、搜索区域、边界及姿态范围 |
| <span title="分数">**Score**</span> 红、<span title="优势">**Margin**</span> 绿 | 外观分未通过 | 检查模板是否适合当前图像，不只扩大搜索区 |
| <span title="分数">**Score**</span> 绿、<span title="优势">**Margin**</span> 红 | 有近似高分的竞争位置 | 检查相似个体、搜索范围及模板库 |
| `Candidate is outside the manual box.` | 重试结果与人工修正相距过远 | 保留人工点，检查模板与搜索中心；不把高分当作身份确认 |
| `Frame … already has this ID.` | 自动方向上遇到已有位置 | 检查该点，选择保留、确认本轮覆盖、勾选 <span title="覆盖">**Overwrite**</span> 或删除范围 |
| `Navigation paused tracking; pending rows retained.` | 导航已暂停，数据未丢失 | 核对当前帧后 <span title="继续">**Resume**</span>，或 <span title="完成">**Finish**</span> |
| `Hold left mouse button near the target.` | <span title="光标">**Cursor**</span>/<span title="鼠标引导">**Mouse guided**</span> 等待引导 | 在画布上目标附近按住左键，或切回其他 <span title="搜索">**Search**</span> 方式 |
| `Start/End of video. Finish to commit.` | 已到视频边界 | 检查并 <span title="完成">**Finish**</span>；没有自动保存 CSV |
| `Apply or discard the curve preview…` | 尚有未决定的曲线预览 | <span title="应用">**Apply**</span> 或 <span title="丢弃">**Discard**</span> 后再保存/切换要求提交的操作 |
| `Select a range containing at least two existing positions.` | 所选段不足以定义轨迹 | 扩大到两个已有点，或先人工补足端点 |
| `Enable Camera compensation…` | 请求稳定坐标处理但补偿未启用 | 设置 <span title="视野">**Camera**</span>，或取消 <span title="稳定坐标">**Stabilized**</span> |
| Shader 回退文字 | 当前渲染路径或设备条件不支持该 shader | 阅读状态及悬停原因；可继续用回退路径，或调整 <span title="标注渲染器">**Overlay renderer**</span> |
| 框未被 <span title="辅助">**Assist**</span> 改变 | 无有效细化，或结果已过期/被边界约束拒绝 | 先检查初始框；仅在需要时调整 <span title="辅助">**Assist**</span> 配置 |
| <span title="速率">**Rate**</span> 低但无 limit | 识别、解码或显示未达到 <span title="速度">**Speed**</span> 上限 | 按性能调整顺序比较，而不是继续提高 <span title="速度">**Speed**</span> |
| 重新打开后没有模板列表 | CSV 未保存图像模板库 | 在清晰帧重新取模板；已有标注仍可使用 |

需要修改已提交轨迹的形状或各帧位置时，参阅[Trajectory](10_Trajectory操作说明.md)。更改目标身份时，参阅[检测框、ID 与范围编辑](08_Edit操作说明.md)。
