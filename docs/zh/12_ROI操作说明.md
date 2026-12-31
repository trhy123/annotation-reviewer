# 12 感兴趣区域

[返回总目录](00_操作手册.md)

## 12.1 区域的用途与组合规则

在 <span title="标定 → 感兴趣区域">**Calibrate → ROI**</span> 定义允许识别的位置。多个包含区域取并集，再扣除所有排除区域。未绘制包含区域时，以整个画面为起点。区域设置作用于推理和追踪，已有标注的位置保持不变，仍可手动移到区域外。

| 控件 | 作用 | 检查方法 |
| --- | --- | --- |
| <span title="启用">**Enable**</span> | 启用识别区域规则 | 在边界附近检查目标能否被保留 |
| <span title="显示">**Show**</span> | 控制叠加层 | 切到其他选项卡确认边线与遮罩 |
| <span title="遮罩输入">**Mask input**</span> | 改变送给模型的像素 | 在同一帧比较开启前后的贴边目标 |

## 12.2 绘制与编辑

从 <span title="形状">**Shape**</span> 选择图形。需要去除干扰物时先选 <span title="排除">**Exclude**</span>。点击 <span title="绘制 ROI">**Draw ROI**</span> 后，在原画面拖动绘制矩形或圆。多边形逐点单击，右键结束。用 <span title="区域">**Region**</span> 的编号定位图形，检查边线是否与装置内缘一致。参见[视频第 5 章第 13 讲 · 16:23](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=983s)。

| 界面控件 | 操作与检查 |
| --- | --- |
| <span title="绘制 ROI">**Draw ROI**</span>、<span title="ROI 查找设置">**ROI search settings**</span>、<span title="形状属性">**Shape properties**</span> | 手工绘制或先设置查找参数。检查图形属性，特别是正负选择、尺寸和位置。换一帧核对贴边目标。 |
| <span title="输入遮罩设置">**Input mask settings**</span>、<span title="导出 ROI">**Export ROI**</span>、<span title="导入 ROI">**Import ROI**</span> | 预览输入填充方式，导出区域后在同一视频重新导入，确认轮廓、排除区和遮罩设置。 |
| <span title="删除形状">**Remove shape**</span>、<span title="清空 ROI">**Clear ROI**</span> | 选错单个区域时按编号移除。清空前先导出仍要复用的配置。 |

## 12.3 查找轮廓与调整候选

在 <span title="标定 → 感兴趣区域">**Calibrate → ROI**</span> 依次设置 <span title="形状">**Shape**</span>、<span title="数量">**Count**</span> 和 <span title="标尺">**Scale**</span>，再按 <span title="查找">**Find**</span>。100% 保持识别尺寸，90% 将长度缩小一成，110% 放大一成。缩放中心为图形中心或多边形面积重心，预览期间可直接调节缩放，无需重新查找。静态查找默认对均匀抽取的 5 帧取中值作为背景，圆和圆环查找圆周，环内径按面板百分比确定，其他形状估计轮廓。请先核对边线与目标的重合程度，尤其是有多层边缘时。批量任务选择 <span title="逐视频查找">**Find per video**</span> 并点击 <span title="应用到所选任务">**Apply to selected**</span>，会按当时的设置为每个视频独立查找包含区。找不够时该项报错。已有精确区域时优先用清单或模板。参见[视频第 5 章第 11 讲 · 13:59](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=839s)。

<span title="查找设置">**Search settings**</span> 支持 1 至 31 帧采样。提高 <span title="灵敏度">**Sensitivity**</span> 会接受更弱的边缘，也容易引入干扰轮廓。<span title="尺寸单位">**Size unit**</span> 可选原图像素或画面短边百分比。<span title="最小尺寸">**Minimum size**</span> 和 <span title="最大尺寸">**Maximum size**</span> 填 0 表示自动。圆和圆环使用外直径，矩形和椭圆使用长短边或轴长，多边形和自由轮廓使用外接矩形的长短边。按实际拟合尺寸筛选后再执行缩放。<span title="优先级">**Priority**</span> 可选 <span title="拟合优先">**Best fit**</span>、<span title="从大到小">**Largest first**</span>、<span title="从小到大">**Smallest first**</span> 和 <span title="靠近已有区域">**Nearest existing ROI**</span>。最后一项比较归一化中心位置，没有同类包含区时回退到拟合优先。

查找结束后只预览。底部下拉框选择要调整的编号，黄色虚线为当前目标，蓝色为其他候选。点击 <span title="切换 (Tab)">**Next (Tab)**</span> 或按 Tab 换一个候选。点击 <span title="采用 (Enter)">**Use (Enter)**</span> 或按 Enter 将预览的整组图形追加到已有区域。点击 <span title="取消 (Esc)">**Cancel (Esc)**</span> 或按 Esc 放弃。若要替换旧区域，先移除不再需要的旧形状。批量任务不弹出选择窗口，自动采用排序靠前的指定数量。修改查找设置后请重新应用到相应任务。

![Fig 12-1](../figures/Fig_12-1_guide-roi-circle-preview.png)\
*Fig 12-1 核对两条候选圆周在左、右和底部与容器内壁的距离，再决定是否采用。*

## 12.4 移动区域与抽样

装置移动时，在 <span title="查找设置">**Search settings**</span> 中启用 <span title="跟随移动图形">**Follow moving shapes**</span>，从第一帧选定轮廓。间隔为 <span title="自动">**Auto**</span> 时先检查含首尾在内的 5 个等距位置。仅当运动明显或估计不可靠时，才在对应区间递归检查中点。抽样间隙内移走又复位的运动可能漏掉。参见[视频第 5 章第 16 讲 · 19:57](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=1197s)。

先检查装置轮廓是否随时间移动。容器固定、只有动物运动时，可保持固定区域。若装置移动，再启用 <span title="跟随移动形状">**Follow moving shapes**</span>。自动抽样可能遗漏两次取样之间发生并恢复的短暂位移，已知有这种运动时应缩短间隔。

![Fig 12-2](../figures/Fig_12-2_roi-moving-search.png)\
*Fig 12-2 背景取样数和移动边界检查间隔是两项独立设置。*

抽样帧用于发现变化。核验时还应查看移动过程中的帧。如果中间某帧的边线偏离内壁，先检查其前后两个区域关键帧。

![Fig 12-3](../figures/Fig_12-3_moving-roi.png)\
*Fig 12-3 第 1 帧与第 91 帧按相同画面范围并排显示。以固定背景为参照，检查容器移动前后的圆周与内壁。*

## 12.5 筛选、输入遮罩与导出

- <span title="显示">**Show**</span> 不勾选时仅在 <span title="感兴趣区域">**ROI**</span> 页显示，半选时始终显示编号边线，全选时始终显示边线及半透明遮罩。仅 <span title="启用">**Enable**</span> 控制筛选。
- <span title="遮罩输入">**Mask input**</span> 在模型推理前处理区域外的像素。在 <span title="遮罩设置">**Mask settings**</span> 中选择 <span title="黑色">**Black**</span>、<span title="灰色（114）">**Gray (114)**</span> 或 <span title="边界均色">**Boundary mean**</span>，用 <span title="外侧羽化">**Outer feather**</span> 设置过渡宽度。关闭遮罩时模型接收原画面。更改输入遮罩后需要重新推理。参见[视频第 5 章第 15 讲 · 18:32](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=1112s)。
- 筛选可选框中心或骨架中的任意点。选定点缺失、遮挡或置信度低于 0.5 时回退到框中心。<span title="整框内收">**Fit box**</span> 保留中心在有效区的自动输出框，越界时缩小，画面边缘处裁切。原始预测、关键点和手动标注保持不变。

**导出前检查 ROI**　在 <span title="标定">**Calibrate**</span> → <span title="感兴趣区域">**ROI**</span> 设置 <span title="显示">**Show**</span>。未选时导出不画区域，半选时显示边线与编号，全选时另显示区域外的遮罩。若开启 <span title="遮罩输入">**Mask input**</span>，全选时改用模型输入的填充效果。<span title="启用">**Enable**</span> 单独控制推理与追踪。离开 ROI 页再核对显示，避免把正在编辑的草稿当成导出结果。

![Fig 12-4](../figures/Fig_12-4_guide-roi-fill.png)\
*Fig 12-4 切换填充值时，重点比较贴近内壁的目标与遮罩之间的反差。*

## 12.6 保存与批量复用

同一视频可通过文件指纹恢复区域，也可导出独立的 `.roi.json` 文件。批量处理前检查视频尺寸、区域编号和包含、排除关系。相机或装置位置各不相同时，应逐视频确认区域。批量任务的创建与错误处理见[模型推理与批量任务](03_Inference操作说明.md)。参见[视频第 5 章第 12 讲 · 15:20](https://www.youtube.com/watch?v=ZQCNVSDP_LE&t=920s)。

单个视频的推理参数和批量执行见[第 3 章](03_Inference操作说明.md)。从清单载入视频和区域文件见[第 16 章](16_Boutlist与核验.md)。
