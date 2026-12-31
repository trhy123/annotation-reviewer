# 5 手动与自动追踪

[返回总目录](00_操作手册.md)

## 5.1 选择标记方式

在 <span title="追踪">**Tracking**</span> 中，为同一个体指定 <span title="轨迹 ID">**Track ID**</span>，再逐帧记录位置。没有模型时也可以直接从视频建立轨迹。目标外观稳定时，可从清晰帧建立模板并自动延续。遮挡前后身份不明时，先逐帧核对，再决定是否沿用该 ID。

| 功能 | 输入依据 | 输出 | 适用任务 |
| --- | --- | --- | --- |
| 人工标记 | 当前帧中的人工指定位置及框尺寸 | 当前 ID 的单帧框 | 漏检补点、遮挡段修正、建立稀疏关键位置 |
| 模板自动追踪 | 一个或多个图像模板、搜索范围、评分条件 | 逐帧接受的目标框及匹配信息 | 连续外观可辨的目标追踪 |
| <span title="鼠标引导">**Mouse guided**</span> | 图像模板及持续移动的鼠标搜索中心 | 通过相同评分条件的目标框 | 快速移动、预测不稳定但仍可辨认的目标 |
| <span title="辅助">**Assist**</span> | 人工或自动生成的初始框、局部图像 | 受边界约束的框细化结果 | 改善框大小及局部中心位置 |
| <span title="编辑 → 轨迹编辑">**Edit → Trajectory**</span> | 已有目标轨迹及选定帧段 | 预览后提交的轨迹坐标 | 局部曲线纠正、重绘、平滑、点分配及整体变换 |
| <span title="视野锚点">**Camera Anchor**</span> 追踪 | 选定背景锚点及其图像模板 | <span title="视野">**Camera**</span> 锚点的逐帧观测 | 为既有视野运动补偿提供位置观测 |

<span title="推理">**Inference**</span> 用模型检测目标，<span title="追踪">**Tracking**</span> 在指定 ID 下补充或修正位置，<span title="匹配">**Match**</span> 将外部手工轨迹与检测轨迹对齐并建立关联。<span title="追踪">**Tracking**</span> 的 <span title="覆盖">**Overwrite**</span> 不执行跨 ID 合并，也不融合两条不同身份的轨迹。

框和关键点的追踪步骤见本章。若目标离开搜索区、模板漂移或得分不足，先记录问题帧，再按[第 6 章](06_Tracking模板与参数.md)调整参数。

## 5.2 坐标、帧号与数据状态

### 5.2.1 坐标定义

标注使用原始视频图像的像素坐标：左上方向为坐标原点方向，`x` 向右增大，`y` 向下增大。`x/y` 表示框中心，`w/h` 表示轴对齐框的宽度和高度，单位均为原视频像素。

显示缩放、平移、<span title="视野补偿">**Camera compensation**</span> 和 固定画布 只改变画面显示与交互坐标的映射。鼠标点击先映射回原视频坐标，再生成标注；自动匹配始终读取原始视频图像。扩展画布中没有原始视频图像的空白位置不能用于新增标记或截取模板。

物体追踪使用原图坐标保存完整框。在追踪已启用时，可以在画布的图像外区域标点，也可以把中心或拖动手柄移过原图边缘，从而保留完整的框及位置。<span title="视野锚点">**Camera Anchor**</span> 仍使用原图内的点位置。

边缘模板只从实际可见区域取像素。完整模板匹配的 <span title="分数">**Score**</span> 或 <span title="优势">**Margin**</span> 不足时，自动追踪可在预测位置附近用部分可见的模板重试，按匹配结果恢复整框。局部匹配仍需通过 <span title="分数">**Score**</span> 和 <span title="优势">**Margin**</span>，保留原模板内容。若目标已离开或剩余纹理不够，可以停在最后可靠位置，或改用人工标记。

> **示例**　原视频宽度为 1920 px，显示窗口将图像缩小到一半。屏幕上移动 10 px 对应的原视频位移约为 20 px；`Offset X = 10` 仍表示原视频中的 10 px，不表示屏幕上的 10 px。

### 5.2.2 连续解码帧号

`frame` 从 1 开始，按实际解码图片的先后顺序连续编号。容器时间戳出现间隔时，不按“时间戳差 × FPS”插入虚拟画面，也不复制画面来补齐该间隔。

随机定位使用视频图片索引寻找解码起点，并核对解码结果。遇到无法可靠使用的时间戳时，以从起点顺序解码计数作为回退。首次定位可能需要建立索引；等待时保留最后一张已确认画面，不以未经确认的图片代表请求帧。

> **示例**　第 1000 张与第 1001 张解码图片的时间戳相差 0.8 s，二者仍标为 `frame = 1000` 和 `frame = 1001`。<span title="追踪">**Tracking**</span> 在两张实际图片之间追踪，不生成额外的重复记录。

连续帧号能统一识别、标注和定位所指向的图片，但不证明拍摄过程未丢失真实画面。采用下式计算的时长基于连续图片和标称帧率的时间模型：

$$
\frac{\mathrm{frame}_2 - \mathrm{frame}_1}{\mathrm{FPS}}
$$

涉及真实拍摄时间的分析，应另行确认时间戳缺口是否仅为封装问题。载入的旧 CSV 保持原帧号，不凭缺口猜测重编号，也不自动核验其坐标。索引尚未完成时，本次会话的新编辑记录所对应图片的身份；索引完成后，程序把这些编辑、模板、预览及相应撤销记录映射到已核验的连续帧号。若图片身份无法唯一确定，保留编辑并暂停最终输出，显示 <span title="帧映射待核验">**Frame mapping pending**</span>。

### 5.2.3 四种数据状态

| 状态 | 含义 | 进入正式 <span title="历史">**History**</span> | 合并入结果数据表 |
| --- | --- | --- | --- |
| 匹配候选 | 当前算法找到的位置，可能未通过阈值 | 否 | 否 |
| <span title="追踪">**Tracking**</span> 待提交点 | 人工标记、接受的自动点或待执行的删除 | 尚未作为整段命令提交 | 保存前先提交会话 |
| <span title="轨迹编辑">**Trajectory**</span> 预览 | 曲线编辑、拟合或变换后的候选轨迹 | 否 | 必须先 <span title="应用">**Apply**</span> 或 <span title="丢弃">**Discard**</span> |
| 已提交工作数据 | 已执行 <span title="完成">**Finish**</span> 或 <span title="应用">**Apply**</span> 的编辑结果 | 是 | 执行保存后写入 |

<span title="完成">**Finish**</span> 表示提交到当前工作数据及 <span title="历史">**History**</span>，不等于保存到磁盘。<span title="取消">**Cancel**</span> 只撤回尚未提交的会话，不能取消已经提交到 <span title="历史">**History**</span> 的修改；已提交修改使用 <span title="历史">**History**</span> 的 <span title="撤销">**Undo**</span>。

首次进入新的人工或自动 <span title="追踪">**Tracking**</span> 会话时，程序显示 <span title="开始追踪">**Start tracking**</span> 对话框。核对或修改 <span title="轨迹 ID">**Track ID**</span>、<span title="类别">**Class**</span>、<span title="框宽/高">**Box W/H**</span> 和 <span title="辅助">**Assist**</span>，再按 <span title="开始">**Start**</span>；ID 右侧的 <span title="新建">**New**</span> 填入当前未使用的新 ID。没有选中身份、也没有此前保留的追踪身份时，面板和对话框的 ID 默认留空，留空时开始追踪后按 <span title="开始">**Start**</span> 时自动分配未使用的 ID。已有 ID 的覆盖与暂停规则显示在对话框中；选择已有 ID 表示继续修正该身份。同一会话中的人工接管、暂停与恢复不重复显示该对话框。按 <span title="取消">**Cancel**</span> 不创建会话，不暂停正在播放的视频，也不提交其他待处理编辑。<span title="轨迹编辑">**Trajectory**</span> 和 <span title="视野锚点">**Camera Anchor**</span> 使用各自的进入流程。

## 5.3 界面与控制项总览

<span title="追踪">**Tracking**</span> 包含顶部公共区域和四个子页：<span title="运动追踪">**Track Motion**</span>、<span title="模板">**Templates**</span>、<span title="权重">**Weights**</span>、<span title="高级">**Advanced**</span>。公共区域在切换子页时保留；右侧公共按钮为 <span title="取消">**Cancel**</span>、<span title="完成">**Finish**</span> 和随状态变化的 `Start / Run Auto / Pause / Resume`。主操作区使用统一固定高度，<span title="高级">**Advanced**</span> 内容可上下滚动，不通过增加整个面板高度容纳设置。

下表中的初始值指控件或追踪控制器首次建立时的值。载入的软件偏好、已选择的目标框、此前调整过的区域以及当前会话状态可能改变显示值。数值输入使用文本编辑；数字输入框和下拉框不依靠鼠标滚轮改变内容。

### 5.3.1 顶部公共区域

| 控件 | 输入或初始值 | 行为与用途 |
| --- | --- | --- |
| <span title="轨迹 ID">**Track ID**</span> | 非负整数 | 指定新增或修正的目标身份；输入后按 Enter 或 <span title="使用 ID">**Use ID**</span> 检查 |
| <span title="使用 ID">**Use ID**</span> | 按钮 | 检查 ID；已有 ID 需确认继续使用；不会单独新增轨迹点 |
| <span title="新建">**New**</span> | 按钮 | 填入当前工作数据最大数字 ID 加 1；不会单独写入记录 |
| <span title="类别">**Class**</span> | 类别初始列表来自 INI 的 classes，可输入名称 | 本会话写入点的类别；使用 <span title="YOLO 辅助">**YOLO Assist**</span> 时需与配置的模型类别映射一致 |
| <span title="辅助">**Assist**</span> | `None` | `None / Edge / YOLO`；人工和自动标记共用 |
| 输出方式 | <span title="固定框">**Fixed box**</span> | 固定框、沿用前框、单点、多点、点 + 自动框、沿用点和框。详见 5.7 |
| <span title="框宽/高">**Box W/H**</span> | 9 / 9 px，允许 1–65535 | 人工初始框宽、高；选中已有框或人工接管 <span title="自动">**Auto**</span> 时可被自动填入 |
| <span title="自动下一帧">**Auto next**</span> | 勾选 | 人工点完成后沿追踪方向前进一帧；不控制 <span title="自动">**Auto**</span> 是否逐帧运行 |
| <span title="覆盖">**Overwrite**</span> | 不勾选 | 是否免于确认而允许 <span title="自动">**Auto**</span> 替换相同 ID 的已有位置 |
| 状态行 | 单行文字 | 显示当前动作、失败原因及 <span title="待核验">**Pending**</span> 数量；悬停查看完整内容 |
| <span title="取消">**Cancel**</span> | 有会话时可用 | 丢弃整个待提交会话并退出 |
| <span title="完成">**Finish**</span> | 有会话时可用 | 将整个会话提交为一条 <span title="历史">**History**</span> 编辑并退出 |
| 状态按钮 | <span title="开始">**Start**</span> 等 | 无模板时开始或暂停人工标记；有模板时运行或暂停 <span title="自动">**Auto**</span> |

## 5.4 标准操作规程

### 5.4.1 规程 A：建立新的自动轨迹

**前提：** 已打开视频，当前画面已完成定位；需要新增一条独立目标轨迹。

1. 打开 <span title="追踪 → 运动追踪">**Tracking → Track Motion**</span>，点击 <span title="新建">**New**</span>，检查 <span title="轨迹 ID">**Track ID**</span> 与 <span title="类别">**Class**</span>。
2. 定位到目标清晰、身份可确认、背景干扰较少的一帧。
3. 点击 <span title="添加模板">**Add Template**</span>，再点击识别特征中心。也可直接在视频内 Alt + Shift + 左键单击。参见[视频第 2 章第 02 讲 · 03:51](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=231s)。
4. 等待模板状态变为可用。在 <span title="模板">**Templates**</span> 检查截取内容；回到 <span title="运动追踪">**Track Motion**</span>。
5. 点击 <span title="模板区域">**Template area**</span>，调整青色框，使其包含可稳定识别的特征。避免截入过多无关背景。
6. 点击 <span title="搜索区域">**Search area**</span>，调整黄色框，使下一帧目标可能位置位于框内，并为模板完整放入留出空间。
7. 若最终标注位置与特征中心不同，使用 <span title="标记偏移">**Mark offset**</span> 设置目标中心。
8. 首次运行使用 `Search = Predict`、`Stop due to = Poor match`，保留 <span title="分数">**Score**</span>、<span title="优势">**Margin**</span> 的初始阈值；根据目标情况决定是否启用 <span title="辅助">**Assist**</span>。
9. 点击 <span title="自动运行">**Run Auto**</span>。观察框是否覆盖同一个体，同时检查 <span title="分数">**Score**</span>、<span title="优势">**Margin**</span>、<span title="速率">**Rate**</span> 和状态行。
10. 暂停后检查当前点、轨迹及时间轴覆盖范围。对错误点采用人工接管或局部重新追踪。
11. 点击 <span title="完成">**Finish**</span>，将本次追踪提交为一次 <span title="历史">**History**</span> 编辑。
12. 使用程序的保存入口保存标注文件，并完成保存流程中的检查项目。

**结果：** 模板来源帧产生一个待提交框；后续只有同时满足接受条件的匹配才生成自动点。没有识别成功的帧不会因视频经过该帧而自动拥有标注。

### 5.4.2 规程 B：续接已有 ID

1. 定位到该 ID 已有可靠框的帧并选中该框。
2. 检查 <span title="追踪">**Tracking**</span> 自动填入的 ID、类别、人工框尺寸。
3. 可按 <span title="使用 ID">**Use ID**</span> 预先检查身份；开始会话时，在 <span title="开始追踪">**Start tracking**</span> 对话框中核对已有 ID 的规则并按 <span title="开始">**Start**</span>。
4. 从可靠帧建立模板并调整搜索范围。
5. 向缺失方向运行。向视频较早帧补充时勾选 <span title="倒放">**Reverse**</span>。
6. 遇到已有同 ID 位置时，按本次任务决定保留、暂停检查或允许覆盖。
7. 检查续接处的位置、身份及框大小，随后 <span title="完成">**Finish**</span> 并保存。

**结果：** 新点延续相同 ID。除本次明确编辑的帧外，已有记录保持原状；不会自动把另一 ID 改名或合并进来。

### 5.4.3 规程 C：仅人工补充一段

1. 选择已有框复用身份，或用 <span title="新建">**New**</span> 建立 ID。
2. 选择 <span title="固定框">**Fixed box**</span>，设置 <span title="框宽/高">**Box W/H**</span>；需要沿用历史大小时选择 <span title="沿用前框">**Previous box**</span>。
3. 检查 <span title="自动下一帧">**Auto next**</span> 和 <span title="倒放">**Reverse**</span>。逐帧点击通常启用 `Auto next`；只标少量关键帧时可关闭。
4. 无模板时点击 <span title="开始">**Start**</span>，在设置对话框确认后进入持续人工标记状态。
5. 在每一帧点击目标位置。先核对当前帧已显示，再指定下一点。参见[视频第 2 章第 01 讲 · 00:45](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=45s)。
6. 错误点使用 Ctrl + Z、当前帧 <span title="删除">**Delete**</span> 或重新点击修正。
7. 在画面上按右键，或点击 <span title="完成">**Finish**</span> 提交；<span title="追踪">**Tracking**</span> 页 Enter 操作 <span title="开始">**Start**</span>/<span title="暂停">**Pause**</span>/<span title="继续">**Resume**</span>。

**结果：** 每次点击写入当前帧同一 ID 的一个位置。人工点不自动建立新模板，不自动连接没有标记的中间帧。

### 5.4.4 规程 D：在其他工作过程中临时修正

1. 选中要修正的目标框，核对当前帧及目标身份。
2. 按住 Alt，在视频内左键点击正确位置；若尚无会话，在弹出的设置对话框中确认，程序随后处理本次点击。按 <span title="取消">**Cancel**</span> 则不标记本次点击。
3. 需要修正连续几帧时继续保持 Alt，并结合 <span title="自动下一帧">**Auto next**</span> 逐帧点击。
4. 松开 Alt。

**结果：** 若开始操作前没有 <span title="追踪">**Tracking**</span> 会话，建立持续人工会话，主功能页保持原位置。松开 Alt 保留 <span title="轨迹 ID">**Track ID**</span> 和待提交点；继续使用相同身份，不重复创建会话。已有 <span title="自动">**Auto**</span> 会话按人工接管规则恢复或保持暂停。结束后使用 <span title="完成">**Finish**</span> 或右键统一提交；<span title="追踪">**Tracking**</span> 页 Enter 操作 <span title="开始">**Start**</span>/<span title="暂停">**Pause**</span>/<span title="继续">**Resume**</span>，其他页面 Enter 保留提交行为，使用 <span title="取消">**Cancel**</span> 或 Esc 丢弃待提交会话。

## 5.5 身份、类别与会话管理

### 5.5.1 轨迹 ID的确认规则

<span title="轨迹 ID">**Track ID**</span> 接受非负十进制整数。负数、字母、带小数点的输入不作为有效 ID；最大值为 9007199254740991。`001` 与 `1` 表示同一个数字身份，显示补零不构成新身份。

输入后按 Enter 或点击 <span title="使用 ID">**Use ID**</span> 进行检查。此单独检查发现已有 ID 时：

- 选择 Yes：继续使用该身份。人工标记可替换重叠帧的位置；<span title="自动">**Auto**</span> 按 <span title="覆盖">**Overwrite**</span> 规则处理。
- 选择 No：清空 `Track ID` 输入框，等待输入其他 ID。

取消身份选中后，不把上次仅选中过的 ID 留作默认追踪对象。此前尚未完成任何对象追踪时，<span title="轨迹 ID">**Track ID**</span> 恢复空白；已经完成追踪时，可保留最近完成的对象 ID。直接输入或按 <span title="新建">**New**</span> 明确指定的 ID 保留，正在进行的 <span title="追踪">**Tracking**</span> 会话不因普通选择变化更换 ID。

启动人工或自动会话时，改由 <span title="开始追踪">**Start tracking**</span> 对话框统一核对 ID、类别及初始框设置。选择已有 ID 时显示对应规则，按 <span title="开始">**Start**</span> 即表示继续使用该身份，不再重复显示 Yes/No 询问。同一会话内暂停与恢复不重复核对。

这项确认只确认“使用哪个身份”，不等于允许 <span title="自动">**Auto**</span> 无条件覆盖该身份的全部已有位置。已有 ID 确认和 <span title="自动">**Auto**</span> 覆盖确认是两项不同操作。

### 5.5.2 选择联动与类别

没有活动会话时，选中当前帧的已有框会填入其 ID、<span title="类别">**Class**</span> 和 <span title="宽/高">**W/H**</span>。开始会话后，ID 与类别控件锁定；会话内点击其他对象不会将当前追踪身份自动换成另一个 ID。

`Class` 可输入自定义名称，写入时去除首尾空白并转为小写。类别作用于本会话写入的记录；继续追踪同一 ID 不会自动重写该 ID 所有未编辑帧的类别。

> **示例**　ID 123 的已有数据为 `hornet`。在正确框上选中 ID 123 后续接，新增点使用 `hornet`。若手动把本次 <span title="类别">**Class**</span> 改为其他名称，只有本次写入或替换的点按新类别记录，不能将此操作当作全轨迹更改类别。

### 5.5.3 会话边界

| 操作 | 对会话的作用 |
| --- | --- |
| <span title="暂停">**Pause**</span>、拖进度条、跳帧 | 暂停，保留待提交点及模板；使旧后台请求失效 |
| 切换四个 <span title="追踪">**Tracking**</span> 子页 | 暂停并退出当前选模板或人工点击状态，保留会话 |
| 切到主面板 <span title="编辑">**Edit**</span> | 暂停并保留会话，允许进一步使用公共轨迹工具 |
| <span title="视野锚点">**Camera Anchor**</span> 会话中切回 <span title="视野">**Camera**</span> | 暂停并保留锚点会话 |
| 切到其他会触发离开提交的主面板 | 先执行会话提交；未处理的曲线预览会阻止提交 |
| 开始播放 | 暂停追踪，保留会话、身份、模板和待提交点 |
| 保存或执行要求提交的其他编辑 | 先完成 <span title="追踪">**Tracking**</span> 提交；曲线预览需先 `Apply / Discard` |
| <span title="完成">**Finish**</span> | 提交整个会话、按当前视频与目标 ID 保留内存模板、解除身份锁定 |
| <span title="取消">**Cancel**</span> | 丢弃待提交会话、按当前视频与目标 ID 保留内存模板、恢复会话前的选择状态 |

需要确定保留或舍弃一段结果时，应显式使用 <span title="完成">**Finish**</span> 或 <span title="取消">**Cancel**</span>，不要依赖切换面板的间接行为。恢复快照与普通 SQLite 保存是不同机制，不能用“正在等待恢复快照”代替结果保存。

### 5.5.4 状态按钮

| 按钮文字 | 当前含义 | 再次点击 |
| --- | --- | --- |
| <span title="开始">**Start**</span> | 无模板，人工标记尚未运行或已暂停 | 开始人工标记 |
| <span title="暂停">**Pause**</span> | 人工标记或 <span title="自动">**Auto**</span> 正在运行，按钮呈选中状态 | 暂停当前运行方式 |
| <span title="自动运行">**Run Auto**</span> | 有模板，准备运行 | 从当前追踪起点继续自动匹配 |
| <span title="继续">**Resume**</span> | 有模板，<span title="自动">**Auto**</span> 经暂停或人工介入后等待继续 | 从当前修正位置继续 |

按钮文字表示运行状态，不代表数据是否已保存。暂停时待提交结果仍然存在。

追踪会话准备、模板取样、权重计算、逐帧匹配、<span title="边缘">**Edge**</span>／<span title="YOLO 辅助">**YOLO Assist**</span> 和轨迹预览计算共用窗口右下角的加载进度条；取消、失败或旧任务被替代后结束对应提示。该进度条表示仍有工作，不能作为置信度或完成百分比。追踪页状态文字仍显示失败原因和待提交数量。

## 5.6 人工标记与自动追踪接管

### 5.6.1 输出框尺寸

<span title="固定框">**Fixed box**</span> 以 <span title="框宽/高">**Box W/H**</span> 为输出框的固定基准宽高；人工标记和 <span title="自动">**Auto**</span> 运行／暂停期间均可直接调整，下一次接受结果使用最新值，当前帧尚未提交的框也立即更新。设置新模板时，先以该模板尺寸初始化 <span title="框宽/高">**Box W/H**</span>，此后识别结果不会反向覆盖输入值。识别到 <span title="旋转">**Rotate**</span> 时，输出框按这个固定基准尺寸计算旋转后的外接矩形，不累计使用上一次旋转后的宽高。<span title="标尺">**Scale**</span> 仍可用于外观匹配，但不会缩放 <span title="固定框">**Fixed box**</span> 的输出尺寸。<span title="辅助">**Assist**</span> 可以修正位置，在此模式中也保留上述固定尺寸。

<span title="沿用前框">**Previous box**</span> 对人工点采用当前追踪方向上已经经过的最近框尺寸，找不到时使用 <span title="框宽/高">**Box W/H**</span>；<span title="自动">**Auto**</span> 沿用匹配模板及姿态的尺寸。输出尺寸调整不改变模板图片或搜索区域，<span title="模板区域">**Template area**</span>／<span title="搜索区域">**Search area**</span> 仍独立设置。

### 5.6.2 自动下一帧与方向

启用 <span title="自动下一帧">**Auto next**</span> 后，人工指定位置完成后按 <span title="倒放">**Reverse**</span> 决定的方向切换一帧。关闭时留在当前帧，可以重复修正位置；<span title="完成">**Finish**</span> 或右键仅提交会话并取消尚未接受的追踪请求，不额外切换一帧。

在低分失败后的人工重试中，无论重试成功还是失败，启用 <span title="自动下一帧">**Auto next**</span> 都会请求显示下一帧，视频首尾除外。若重试仍失败，下一帧保持暂停；若下一帧存在同 ID 且未允许覆盖，保留相应冲突暂停，不因此绕过覆盖确认。

人工自动切帧后，若当前显示帧尚未有新点且与预测器状态相邻，<span title="继续">**Resume**</span> 会先处理当前帧，避免直接跳过它。

### 5.6.3 Alt 临时接管

Alt 必须与视频内的左键点击组合使用。只按 Alt 不进入标记状态，不切换功能页，不生成跟随光标的框。参见[视频第 2 章第 11 讲 · 24:19](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=1459s)。

| 接管前状态 | Alt + 左键点击 | 松开 Alt |
| --- | --- | --- |
| 没有 <span title="追踪">**Tracking**</span> 会话 | 开始持续人工会话并立即修正本次点击所在帧 | 保留人工标记状态、身份和待提交点 |
| 已有人工会话 | 在原会话中修正当前帧 | 保留原会话，不提交整段 |
| <span title="自动">**Auto**</span> 正在运行 | 使在途结果失效并人工接管，保留模板和既有点 | 无未解决失败时恢复 <span title="自动">**Auto**</span>；有失败则保持暂停 |
| <span title="自动">**Auto**</span> 已暂停，包括低分暂停 | 在原会话中修正并按条件重试 | 连续两帧通过人工位置核验后恢复；未满足时保持暂停，也可主动按 <span title="继续">**Resume**</span> 继续 |
| <span title="视野锚点">**Camera Anchor**</span> 会话 | 暂停并提示使用 `Correct` | 不把点击写成物体轨迹 |
| <span title="轨迹编辑">**Trajectory**</span> 预览活动 | 先处理预览 | `Apply / Discard` 后才能进入物体人工接管 |

人工接管正在运行的 <span title="自动">**Auto**</span> 时，优先使用当前模板框尺寸，不沿用公共 <span title="框宽/高">**Box W/H**</span> 或相邻旧框尺寸；纯人工会话仍按 <span title="固定框">**Fixed box**</span> / <span title="沿用前框">**Previous box**</span> 设置生成初始框。人工修正会更新识别中心及运动预测起点，避免继续沿修正前的错误预测前进。

松开 Alt 时，如一次 <span title="自动下一帧">**Auto next**</span> 解码或人工重试尚在处理，会等待该操作结束再恢复。窗口失去焦点时结束临时接管，但不自动恢复 <span title="自动">**Auto**</span>。拖动进度条、逐帧定位及点击播放仅暂停追踪，不调用 <span title="完成">**Finish**</span>，不删除模板或待提交点。

已进入人工标记状态后，按住 Ctrl + Alt 可持续以视频内鼠标位置指定目标并切到下一帧，无需逐次点击。提交节奏不超过底部 <span title="速度">**Speed**</span>，方向跟随 <span title="倒放">**Reverse**</span>；松开任一键立即暂停连续指定，保留会话。未进入人工标记状态时，仅按组合键不会开始添加。人工标记、自动追踪和 <span title="修改位置">**Change position**</span> <span title="连续编辑">**Continuous**</span> 操作中的画面点击不触发轨迹点选或普通框选择。

人工状态显示随光标移动的绿色虚线框，尺寸遵循当前会话的人工框规则；<span title="自动">**Auto**</span> 接管使用模板尺寸。当前帧待提交框也采用绿色虚线，并显示同粗细双对角线以确定中心；切换帧后不继续显示前一帧的待提交框。

Alt 临时接管期间按 Esc，只撤回这次接管产生的修改；原先已有的待提交轨迹保留。无既有会话时，Esc 丢弃本次临时会话。普通非临时会话中 Esc 执行 <span title="取消">**Cancel**</span>。

### 5.6.4 失败帧的人工校正与重试

低分暂停时，黄色框显示该次请求的搜索范围，青色框显示与它配对的模板参考位置。可供确认的候选中心另用橙色十字标出。

人工指定位置后，程序先记录人工点，再保留模板库并重试同一帧。验证使用点击前保留的自动预测状态，不先将预测中心重置到本次点击位置；后续追踪仍以人工点校正预测起点。重试候选必须满足：

1. <span title="分数">**Score**</span> 达到阈值。
2. <span title="优势">**Margin**</span> 达到阈值。
3. 候选最终中心与人工中心的横向差不大于 `max(3 px, 人工框宽度 / 2)`。
4. 纵向差不大于 `max(3 px, 人工框高度 / 2)`。

无论通过与否均保留人工指定的位置。通过时记录候选评分和识别位置，并入原人工操作的局部撤销步骤；不额外产生一次标记。

> **示例**　人工框为 10 × 8 px，允许的候选中心差分别为 5 px、4 px。候选分数虽高，但横向距离为 20 px，则不接受为人工修正后的目标，避免点击目标后又跳到相邻个体。

沿当前追踪方向连续两帧满足上述条件后，恢复 <span title="自动">**Auto**</span>；同一帧重复点击不累计，跳帧、低分或过远候选会中断连续确认。第一次确认后仍保持人工状态；<span title="自动下一帧">**Auto next**</span> 按原设置切帧。第二次确认发生在 Alt 接管期间时，须等待松开 Alt 及在途切帧完成后恢复；<span title="鼠标引导">**Mouse guided**</span> 仍须提供引导位置。主动按 <span title="继续">**Resume**</span> 可继续人工确认候选的原有流程，无需等待两次核验。

### 5.6.5 人工标记与新增模板的区别

普通左键人工标记或 Alt + 左键只指定位置，保留已有模板，不新增外观样本。需要让自动匹配适应新的外观时，必须使用 <span title="添加模板">**Add Template**</span> 或 Alt + Shift + 左键。

> **示例｜补充短时漏检的目标**

**条件：** ID 123 在 1000–1050 帧缺失，前后都是同一只胡蜂。

<span title="操作：">**Op：**</span>

1. 在 999 帧选中可靠 ID 123 框，确认续用该 ID。
2. 以清晰特征建立模板，向前运行到缺失段。
3. 若遇到快速运动而失败，用 Alt + 左键修正并按松键规则继续。
4. 接近 1051 帧已有位置时，未启用 <span title="覆盖">**Overwrite**</span> 会因冲突暂停。
5. 比较新段末端与原有 1051 帧位置，确认身份及连续性后 <span title="完成">**Finish**</span>。

**效果：** 补充同一 ID 的缺失位置，保留后方可靠已有段。匹配失败且未人工标记的帧仍为空。

> **示例｜按已知位置建立轨迹**

**条件：** 目标可人工确认，但大部分帧模糊，无法稳定自动识别。

<span title="操作：">**Op：**</span>

1. <span title="新建">**New**</span> 建立身份，关闭 <span title="自动下一帧">**Auto next**</span>。
2. 在 100、110、120 帧分别人工指定可靠中心并提交。
3. 在 <span title="编辑">**Edit**</span> → <span title="轨迹编辑">**Trajectory**</span> 选择该 ID、范围 100–120。
4. 选择 <span title="编辑">**Edit**</span>、勾选 <span title="填补缺帧">**Fill gaps**</span>、<span title="预览">**Preview**</span>。
5. 如实际路线弯曲，在中间帧增加或拖动锚点，并调整手柄。
6. 逐帧检查预览后 <span title="应用">**Apply**</span>，保存。

**效果与原理：** 关键位置之间生成逐帧补间，新增帧标为 curve_fill。结果是由人工位置和曲线约束估计的轨迹，不是每帧模板都识别成功。相同工作目标也可通过 <span title="编辑">**Edit**</span> 的 <span title="修改位置">**Change position**</span> 与 <span title="插值">**Interpolate**</span> 组合实现；本规程使用 <span title="追踪">**Tracking**</span> 人工关键位置与 <span title="轨迹编辑">**Trajectory**</span> 补帧完成。

> **示例｜修正误跟踪到相邻个体的轨迹**

**条件：** 同 ID 在 2000–2300 帧错误跟随另一只昆虫。

<span title="操作：">**Op：**</span>

1. <span title="暂停">**Pause**</span>，回到 1999 帧或更早的可靠位置。
2. 人工核实身份，必要时修正起点。
3. 删除不合适的模板或补充可靠模板。
4. 若错误段任何旧点都不应保留，先用 <span title="删除">**Delete**</span> 删除 2000–2300；否则勾选 <span title="覆盖">**Overwrite**</span> 逐帧替换。
5. 重新运行，检查失败帧并补充人工点。
6. 确认后 <span title="完成">**Finish**</span>。

**效果：** 覆盖仅替换新接受的位置；先删除则避免重追失败帧继续保留旧错误记录。操作均可在提交前逐步撤销，提交后整段撤销。

## 5.7 追踪单个关键点或关联点集

同一 ID 的多个点保存在同一行，点名用于关联，支持分支骨架。两个个体应使用两个 ID。先选择 <span title="轨迹 ID">**Track ID**</span> 和类别，再选输出方式。切换框追踪和点追踪前，先完成或取消当前会话。

| 输出方式 | 操作和结果 |
| --- | --- |
| 固定框 / 沿用前框 | 继续按 5.6 的框尺寸规则操作 |
| <span title="单点">**One point**</span> | 选定一个点。新行只记录位置，宽高为零 |
| <span title="多点">**Multiple points**</span> | 为同一 ID 逐点标记，无需外框 |
| <span title="点 + 自动框">**Pts + auto box**</span> | 在 <span title="点集">**Nodes**</span> 中独立勾选追踪点和参与包框的点。至少需要两个有效且分离的包框点。默认每侧外扩最长跨度的 25%，保留画面外部分。点不足时先保留无框结果 |
| <span title="沿用点和框">**Reuse pts + box**</span> | 选择上一个追踪帧可见的参照点，在当前帧标记新位置，按位移平移选中的点和已有框 |

1. 点击 <span title="点集">**Nodes**</span>。有模型或已有实例时核对原始点名。新建时按落点顺序输入逗号分隔的名称并点击 <span title="应用">**Apply**</span>。在表内选择点、复制前后帧、标记缺失或遮挡、锁定或解锁。点击 <span title="后退">**Back**</span>、面板空白处或切换选项卡收起。参见[视频第 5 章第 04 讲 · 04:20](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=260s)。
2. 用 Alt + 单击落点。多点模式自动选择下一个待标点，完成一组后才根据 <span title="自动下一帧">**Auto next**</span> 前进。拖动已有点可纠偏，拖出画面后保留原始坐标。锁定点不会被覆盖。无框行的位置取各可见点坐标的中位数，模型已有的独立框保留。
3. 需要自动延续时，先标起始帧。<span title="联合模板">**Linked**</span> 共享运动估计，<span title="独立模板">**Separate**</span> 各自搜索。<span title="模型">**Model**</span> 需先在 <span title="推理 → 模型">**Inference → Model**</span> 载入与点名匹配的 Pose 权重。启动后按实例关联多个点。身份不明或没有可用结果时暂停。勾选 <span title="缺点即停">**Pause on loss**</span> 后，任一选定点不可用也会暂停。
   在同一次追踪、同一 ID 下，模板按点保存。若一帧看不全，先标可见点并点击 <span title="添加模板">**Add Template**</span>，换帧补其他可见点后再次添加。在有可见点的帧点击 <span title="开始">**Start**</span>。同一点在同帧重新添加会替换该模板。不能从画面外的点提取模板。模板搜索使用 CPU，模型方式沿用推理面板的设备设置。
4. 检查待提交标注，点击 <span title="完成">**Finish**</span>，然后保存。可在 <span title="编辑 → 姿态">**Edit → Pose**</span> 继续修改单点或交换两点。在 <span title="编辑 → 插值">**Edit → Interpolate**</span> 选仅点时，整行缺失可补成无框点，已有模型框不会随单点变化。新自动框会随选定点重新计算。

> **示例｜为同一个体指定多个关键点**

一只动物有躯干、左右触角和尾端四点。点击 <span title="点集">**Nodes**</span>，按 `body,left,right,tail` 建立点集。<span title="轨迹">**Track**</span> 勾选四点，<span title="参与生成框">**Use for box**</span> 只勾 body 和 tail。若二者相距 80 像素且水平排列，默认外扩 25% 时左右上下各留 20 像素，外框宽 120、高 40。触角伸出框外也不会扩大框。只有一个可用包框点时仍能记录可见点。改动点名、显示名或颜色都不能代替勾选包框点。

**手工引导**　Alt + 单击放置当前点。点集模式按表中勾选顺序转到下一待标点。已知某点不可见就标记缺失或遮挡。首个有效点出现前，这些状态仅临时保留。普通单击已有点切换选择，再点一次取消选点，ID 保留。直接拖动可修正单点。<span title="覆盖">**Overwrite**</span> 影响重复落点、复制和追踪覆盖，请先确认是否要保留原观测。<span title="追踪">**Tracking**</span> 的 <span title="复制前帧">**Copy previous**</span> / next 取相邻一帧，<span title="编辑">**Edit**</span> → <span title="姿态">**Pose**</span> 的复制则可跨过空帧。沿用点和框按追踪方向取上一帧，先在下拉框选共同参照点，再在本帧指明它的位置。

**遮挡时怎样继续**　若第 10 帧只有躯干和尾端清晰，先标这两个点并添加模板。第 13 帧触角清晰时，在同一 ID 的同一次会话中标注后再次添加模板。模板按点保存，取样帧可以不同。开始帧至少有一个待追踪点在图像内。刚性较强的部位可尝试 <span title="联合模板">**Linked**</span>，触角等独立运动部位可比较 <span title="独立模板">**Separate**</span>。模型方式用当前推理设备，按共同点位置、运动、骨架长度、置信度和可用框重叠选择同一个候选，不会从不同动物各取一个点拼合。模板方式在 CPU 上搜索。

**复核和保存**　丢失部分点时，关闭缺点即停可让其他点继续。身份相近难以区分、无可用定位等情况仍会暂停。回到最后一个可靠帧，检查 ID、点名、锁定和追踪方向，必要时补点或重新取模板。先检查待提交区，再 <span title="完成">**Finish**</span> 并 <span title="保存">**Save**</span>。切换输出方式时，框追踪和点追踪不能混在同一未完成会话中。

第 30 帧只能可靠定位头和胸时，先为这两点取模板。前进一帧，确认目标和 ID 都没有改变，再补取腹部模板。检查每个模板的来源帧，避免把上一帧的位置当成下一帧的观测。

![Fig 5-1](../figures/Fig_5-1_tracking-partial-nodes.png)\
*Fig 5-1 在第 30 帧记录两个清晰的关键点，暂时保留腹部缺口。*

## 5.8 覆盖、删除、撤销与重做

### 5.8.1 同帧同 ID 的处理

人工或自动编辑某一帧后，该帧该 ID 保留一个最终位置。反复点击同帧更新位置，不叠加多个本 ID 框。原数据若有同 ID 重复行，在编辑该帧时被整理为本次位置；未编辑帧不因开始会话而整体去重。

其他 ID 不被替换。位置与另一只昆虫重叠也不自动合并身份。<span title="撤销">**Undo**</span> 可恢复编辑前该帧的原记录，包括原来存在的重复行。

### 5.8.2 覆盖的两层许可

未勾选 <span title="覆盖">**Overwrite**</span> 时，<span title="自动">**Auto**</span> 在处理方向上的已有同 ID 点之前暂停，已有点包括已提交和本会话待提交点。再次点击 <span title="自动运行">**Run Auto**</span> / <span title="继续">**Resume**</span>，会询问是否允许本轮连续运行覆盖。选择 Yes 后，本轮可跨越已有位置；暂停即结束这次临时许可。参见[视频第 2 章第 04 讲 · 08:41](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=521s)。

勾选 <span title="覆盖">**Overwrite**</span> 后，<span title="自动">**Auto**</span> 可直接重新识别并替换已有点，不再因该冲突询问。覆盖是使用当前模板和预测重新识别，不是跳到原错误坐标继续沿用。

人工直接指定是明确的单帧修正，不受 <span title="自动">**Auto**</span> 的覆盖确认约束。<span title="覆盖">**Overwrite**</span> 不表示重新分配 ID，也不表示接受低分结果。

> **示例**　2000–2200 帧已误关联到相邻蜜蜂。回到 1999 帧可靠位置，必要时人工修正起点并重新取模板，启用 <span title="覆盖">**Overwrite**</span> 后重追。接受的新结果逐帧替换旧点。若某帧新匹配被拒绝，该帧不会因此自动清除旧错误点；需要删除错误范围时使用 <span title="删除">**Delete**</span>。

### 5.8.3 单点删除

在活动 <span title="追踪">**Tracking**</span> 会话中，画面焦点下按 Delete，删除当前帧本 ID 的位置。删除对象可以是待提交点或会话开始前的已有点；其他帧及其他 ID 不变。空帧上按 Delete 不创建删除记录。

输入框获得焦点时，<span title="删除">**Delete**</span> 保留文本编辑功能。<span title="轨迹编辑">**Trajectory**</span> Edit 预览中的 <span title="删除">**Delete**</span> 用于删除所选控制锚点，与 <span title="追踪">**Tracking**</span> 单帧点删除不同。

### 5.8.4 范围删除

1. 在 <span title="运动追踪">**Track Motion**</span> 点击 <span title="删除">**Delete**</span>。
2. 在 <span title="删除轨迹范围">**Delete track range**</span> 窗口的 <span title="帧数">**Frames**</span> 输入帧或帧段，例如 `100-140, 200, 260-275`。参见[视频第 2 章第 09 讲 · 19:23](https://www.youtube.com/watch?v=1q_T5Gz0GwA&t=1163s)。
3. 拖动视频进度条核对起止位置，同时检查删除预览条带。
4. 点击窗口中的 `Delete` 确认。
5. 检查结果；必要时 Ctrl + Z 撤回本次范围删除。
6. <span title="完成">**Finish**</span> 后与同一会话的其他点修改一起提交。

范围包含两端，限制在视频有效帧内；留空使用当前帧。`140-100` 按 100–140 处理，`-140` 表示从视频首帧到 140，`200-` 表示从 200 到末帧。多个范围用英文逗号分隔。无效范围不能确认。窗口为非模态，打开时可以继续导航。关闭窗口而不确认不执行删除；已进入的 <span title="追踪">**Tracking**</span> 会话仍需按实际需要 <span title="完成">**Finish**</span> 或 <span title="取消">**Cancel**</span>。

一个范围删除作为一次局部操作撤销。删除的是当前目标的记录，不删除视频画面，也不删除模板库；之后可重新识别这些帧。

### 5.8.5 提交前与提交后的撤销

| 时机 | Ctrl + Z / Ctrl + Y 的作用 | 不包含的内容 |
| --- | --- | --- |
| <span title="追踪">**Tracking**</span> 未提交 | 逐次撤销/重做点操作；范围删除为一步；自动点通常一帧一步 | 不撤销模板启用、删除等库管理动作，不恢复整套 UI 参数 |
| Alt 临时接管 | 点操作仍在局部栈中；Esc 撤回本次接管 | 不清空接管前的会话 |
| <span title="轨迹编辑">**Trajectory**</span> 预览 | 撤销/重做一次拖动、一笔重绘或一次预览修改 | 尚未写入全局 <span title="历史">**History**</span> |
| <span title="完成">**Finish**</span> 后 | 整个 <span title="追踪">**Tracking**</span> 会话作为一次全局 <span title="历史">**History**</span> 编辑 | 不再逐帧拆开该会话撤销 |
| <span title="轨迹编辑">**Trajectory**</span> <span title="应用">**Apply**</span> 后 | 整次曲线修改作为一次全局 <span title="历史">**History**</span> 编辑 | 不逐个控制柄撤销 |

局部撤销以受影响点的差量记录，不为每一帧写入完整 <span title="历史">**History**</span>。撤销点操作会暂停 <span title="自动">**Auto**</span>，并可定位到被撤销操作的帧；继续追踪前应检查当前起点。

<span title="待核验">**Pending**</span> 是本会话当前持有的待提交位置和删除数量，不是鼠标点击次数或撤销步骤数。同一帧重复修改会增加局部操作，但通常仍只计一个待提交位置。

## 5.9 画面标记、轨迹与时间轴

### 5.9.1 当前帧框与候选框

当前帧尚未提交的标注框带有两条与框线同色、同粗细的交叉对角线，即 `⊠`。交点表示框中心，便于区别待提交框和普通已有框。

青色 <span title="模板区域">**Template area**</span>、黄色 <span title="搜索区域">**Search area**</span> 用于取样、调整或诊断失败。低分时显示的候选框不等于已接受的标注框。切换到其他帧后，应以当前帧的状态和待提交框为准，不以最近一次评分推断该帧结果。

### 5.9.2 显示拖尾与显示设置

<span title="显示拖尾">**Show trail**</span> 与 <span title="显示设置 → 轨迹（已经过）">**Display → Trail before**</span> 是同一开关的两个入口。当前 <span title="轨迹 ID">**Track ID**</span> 保持选中，已有点和待提交点合并显示，并沿用 <span title="显示设置">**Display**</span> 的帧范围、<span title="全部">**All**</span>/<span title="简单">**Simple**</span>、线型、颜色、透明度和宽度设置。

<span title="轨迹（已经过）">**Trail before**</span> 的渐变轨迹按帧号显示当前帧之前的部分，不因 <span title="倒放">**Reverse**</span> 自动改为“刚刚经过的方向”；<span title="简单">**Simple**</span> 可显示整条可用路径。<span title="追踪">**Tracking**</span> 的待提交轨迹层使用 <span title="轨迹（已经过）">**Trail before**</span> 配置，倒序追踪时查看本次待提交全段可使用 <span title="简单">**Simple**</span>。提交后的轨迹还可按 <span title="轨迹（将来）">**Trail after**</span> 配置查看当前帧之后的部分。

显示中的颜色、渐变、线宽和轨迹外观处理不改变 CSV 坐标。只有 <span title="轨迹编辑">**Trajectory**</span> 的 <span title="应用">**Apply**</span> 等编辑操作才改变数据位置。隐藏 trail 也不删除标注。

### 5.9.3 时间轴条带

| 条带 | 含义 | 显示范围 |
| --- | --- | --- |
| 黄色 | 当前所选 ID 的出现范围 | 沿用选中 ID 的原有显示 |
| 绿色 | 本 <span title="追踪">**Tracking**</span> 会话新增或替换的待提交位置 | <span title="追踪">**Tracking**</span> 主面板，位于 <span title="合并目标">**Merge Target**</span> 对应层 |
| 黑色 | <span title="删除">**Delete**</span> 窗口正在指定的范围 | <span title="追踪">**Tracking**</span> 主面板，位于 <span title="合并来源">**Merge Source**</span> 对应层 |
| 红色 | 删除范围与实际已有/待提交点的交集 | <span title="追踪">**Tracking**</span> 删除预览的重叠层 |
| 蓝色 | <span title="轨迹编辑">**Trajectory**</span> 当前选择的帧段 | <span title="编辑 → 轨迹编辑">**Edit → Trajectory**</span>，位于 <span title="目标">**Target**</span> 对应层 |
| 悬停标记 | 画面中正在悬停的轨迹点帧号 | 与轨迹悬停联动 |

<span title="删除">**Delete**</span> 确认后，删除范围窗口关闭，黑色、红色预览不再表示一项仍待确认的操作。绿色条带表示有待提交结果，不表示所有经过帧均已成功识别。

### 5.9.4 公共轨迹点选

<span title="编辑 → 轨迹编辑 → 拖尾拾取">**Edit → Trajectory → Pick trail**</span> 默认启用，可在不同主面板中使用；需要对应轨迹已显示。

鼠标靠近轨迹点时，显示直径为 10 屏幕像素的圆环，圆环用该 ID 的颜色；旁边显示 `class ID (frame)`，例如 `hornet 123 (2301)`。文字使用悬停位置的 trail 颜色，随 <span title="简单">**Simple**</span> 或渐变设置变化。进度条同时标示该帧。

单击仅定位当前悬停预览对应、且属于可见连续 trail 的点，同时受 <span title="显示设置">**Display**</span> → <span title="轨迹拾取">**Trajectory picking**</span> 的 <span title="前方">**Before**</span>／<span title="后方">**After**</span> 或 <span title="全部">**All**</span> 时间范围限制。范围外没有悬停预览的点、隐藏点及孤立点均不可点击。指针位置 12 个逻辑像素内存在多个候选时，悬停与点击共同优先选择时间最接近当前帧的点，再比较屏幕距离；需要精确选择另一趟经过时，最好先把进度条移到该时间附近。

按住 Ctrl 时，临时停止画面轨迹的悬停提示与点选，避免误定位到轨迹帧；松开 Ctrl 后继续暂停 3 秒再恢复原设置，期间再次按下并松开 Ctrl 则重新计时，<span title="拖尾拾取">**Pick trail**</span> 开关状态保持不变。

显式框编辑、标尺控制点、<span title="视野锚点">**Camera Anchor**</span>、<span title="追踪">**Tracking**</span> 人工标记及 <span title="轨迹编辑">**Trajectory**</span> 预览具有各自的点击用途，不被普通 <span title="拖尾拾取">**Pick trail**</span> 抢占。Alt + 左键仍用于人工标记，Ctrl + 左键保留原有多选功能。

## 5.10 保存、恢复与数据字段

### 5.10.1 保存规程

1. 暂停追踪，检查当前帧、首尾及关键转弯处。
2. 处理所有 <span title="轨迹编辑">**Trajectory**</span> 预览，选择 <span title="应用">**Apply**</span> 或 <span title="丢弃">**Discard**</span>。参见[视频第 7 章第 23 讲 · 31:50](https://www.youtube.com/watch?v=uN2JQK7fQ0Y&t=1910s)。
3. 点击 <span title="完成">**Finish**</span>；确认不再存在待提交会话。
4. 在 <span title="历史">**History**</span> 检查本次编辑范围与身份。
5. 使用程序保存入口写入 CSV。按保存对话框完成核验及路径确认。
6. 需要验证文件时重新打开保存结果，抽查首尾、失败修正处和覆盖段。

仅点击 <span title="暂停">**Pause**</span> 不完成步骤 3；仅点击 <span title="完成">**Finish**</span> 不完成步骤 5。保存入口可以先提交待提交 <span title="追踪">**Tracking**</span>，但不替代对曲线预览的明确决定。

恢复快照用于意外中断恢复，可以包含待提交位置副本；它不提前把每一个局部操作写入普通 <span title="历史">**History**</span>。不能假定恢复文件或标注文件 能重新建立当时的图像模板及所有运行状态。

### 5.10.2 位置来源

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

来源表示最终修改类别，不等于完整的所有处理步骤日志。多个 <span title="轨迹编辑">**Trajectory**</span> 模式均写为 curve_edit；如分析需要具体算法与参数，应另保留处理记录和编辑前数据。人工失败重试通过时也可能保留人工来源并附有匹配分数，不能仅凭一个字段反推所有交互过程。

### 5.10.3 匹配与辅助字段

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
| `match_rotation_deg` | 相对模板基准的旋转角度，度 |
| `match_scale` | 相对模板基准的尺度倍率，1 表示不缩放 |
| `assist_confidence` | YOLO 辅助的检测置信度，不等同于模板 <span title="分数">**Score**</span> |

字段只在相应操作产生信息时有意义；人工重写会清除不再适用的匹配数据。最终 x/y 可能包含 <span title="标记偏移">**Mark offset**</span> 和 <span title="辅助">**Assist**</span> 调整，而 recognition_x/y 描述识别阶段的位置，二者不同不一定是错误。

已有数据的其他字段按编辑规则保留。<span title="追踪">**Tracking**</span> 的位置来源应优先查看 position_source 及 <span title="历史">**History**</span>，不能只用原有 `detected` 或 `confidence` 推断当前位置完全来自哪种算法。

## 5.11 操作验收清单与快捷操作表

### 5.11.1 每段追踪的验收

1. **身份：** 起点、终点、遮挡处及个体交叉处均属于同一目标；没有仅凭高分将邻近个体接入。
2. <span title="位置：">**Position：**</span> 最终中心符合预先约定，<span title="标记偏移">**Mark offset**</span> 与不同模板之间一致；边缘框经过检查。
3. **帧覆盖：** 时间轴的实际存在范围与需要范围一致；经过但拒绝的帧不被误认为已有点。
4. <span title="来源：">**Source：**</span> 人工点、模板匹配、<span title="辅助">**Assist**</span>、曲线修改和补帧来源能在数据中区分到相应层级。
5. **曲线处理：** 编辑前后范围外位置保持正确；锁定点、端点、缺帧及局部速度改变经过检查。
6. **提交：** 无尚未决定的曲线预览；<span title="追踪">**Tracking**</span> 已 <span title="完成">**Finish**</span>。
7. <span title="保存：">**Save：**</span> CSV 已写入预期路径，重要位置重新读取后与原视频一致。

### 5.11.2 快捷操作

| 操作 | 作用 | 条件或区别 |
| --- | --- | --- |
| Alt + 左键 | 立即人工标记本次点击所在帧 | 仅视频有效图像内；松键保留会话，<span title="完成">**Finish**</span> 统一提交 |
| Alt + Shift + 左键 | 立即取模板并切到 <span title="运动追踪">**Track Motion**</span> | 不自动 <span title="自动运行">**Run Auto**</span> |
| 仅 Alt / Alt + Shift | 不启动 <span title="追踪">**Tracking**</span> 模式 | 必须有视频内点击 |
| Ctrl + 左键 | 原有多选 | 不作为 <span title="追踪">**Tracking**</span> 人工标记快捷键 |
| 左键持续按住 | <span title="鼠标引导">**Mouse guided**</span> 持续引导 | 已启用相应模式、有模板且未进入其他画面编辑工具 |
| 画面 Enter | <span title="追踪">**Tracking**</span> 页 <span title="开始">**Start**</span>/<span title="暂停">**Pause**</span>/<span title="继续">**Resume**</span>；其他页面 <span title="追踪完成">**Tracking Finish**</span>；曲线预览时 <span title="应用">**Apply**</span> | 输入框焦点下保留控件自身含义 |
| 画面右键 | <span title="追踪完成">**Tracking Finish**</span> | 曲线预览未处理时不能代替 <span title="应用">**Apply**</span> |
| 画面 Esc | 普通会话 <span title="取消">**Cancel**</span>；曲线预览 <span title="丢弃">**Discard**</span> | Alt 接管期间仅撤回本次接管 |
| Ctrl + Z / Ctrl + Y | 局部或全局撤销/重做 | 由是否存在待提交会话/预览决定 |
| 画面 <span title="删除">**Delete**</span> | 当前帧 <span title="追踪">**Tracking**</span> 点删除 | <span title="编辑">**Edit**</span> 曲线预览时删除所选控制锚点；文本框中编辑文字 |
| 模板列表双击 | 选中该模板并跳到来源帧 | 不是自动启用“仅此模板” |
| 模板预览 Ctrl + 滚轮 | 图像缩放 | 不改变模板实际像素尺寸 |
| 模板预览中键拖动 | 预览平移 | 不改变标注坐标 |
| 模板预览双击 | 恢复适应窗口 | 不重新取样 |
| <span title="设置">**Set**</span> 按钮右键 | 选择整个 ID 的帧范围 | 与画面右键 <span title="完成">**Finish**</span> 区分 |
