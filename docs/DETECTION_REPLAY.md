# Experiment 5：原始检测缓存与可重放后处理

## 今晚怎么运行

1. 关闭旧的源码 GUI，使用项目内原来的 `start_annotation_reviewer.bat` 启动；它会运行 `visualize_annotation_reviewer.py`。也可在项目目录运行 `D:\env\python\python.exe visualize_annotation_reviewer.py`。这次没有重新打包 EXE，今晚不要用旧的编译版 GUI/worker。启动检测后状态应显示 **source**。
2. 在 Detection 中核对模型、GPU、输出目录及现有解码/推理设置。不要为了本次升级更换已验证的模型和 tracker 设置。建议输出放在本机 NTFS 盘的短目录，避免过长路径。
3. 想先把昂贵推理全部做完：打开 **Batch Detection**，模式选 **Raw only**，添加 Experiment 5 视频，启动。每个任务生成独立运行目录及 `*.raw.sqlite`、`*.metadata.json`，不生成标注 CSV。Batch 的模式单独选择；每个任务实际启动时读取当前设置，已启动任务不热切换。
4. 想同时得到初版 CSV：Detection 的 **Settings…** 中选 **Bee/Hornet Revised** → **Use settings / Close**，使用 **Raw + Postprocess**。为兼容旧行为，首次打开仍默认 Default；Revised 要主动选择。
5. 调参：**Raw cache…** 选择对应 SQLite，**Settings…** 选择预设/改参数。先打开缓存对应的原视频，并将播放位置定位到要看的帧，点 **Preview current endpoint**。计算从第 1 帧到该位置（不会重新 YOLO）；完成后点 **Load result…** 明确加载结果。再改参数可反复预览。
6. 参数满意后点 **Apply Full**，回放缓存的全部已提交帧，生成新的正式 CSV。完整缓存是全视频；暂停/中断缓存只是当前前缀，状态会明确标出。批量回放则在 Batch 选 **Replay**，用 **Add caches** 添加多个缓存。
7. **Save As…** 保存有效参数 JSON，**Load preset…** 重新加载；**Reset** 恢复所选预设。调整后的参数仅影响下一次启动的回放/检测，不会热切换正在运行的任务。

已有人工审阅数据不自动覆盖：每次运行都创建独立输出；已有标注时加载新结果需确认，存在未保存审阅修改时会阻止加载。检测/完整回放启动时及结束时均为空白会话、且仍是同一视频时，会自动载入正式 CSV 供点选、编辑、保存；Preview 仍需明确点击 Load result。继续用原 CSV 打开/保存流程，不迁移主标注表。

### Detection 交互修复

### 2026-09-26 补充

- 正式检测/完整回放结束时：空白会话仍自动加载；已有标注弹窗询问，未保存修改仍受保护。Preview 不自动替换标注。
- Open CSV 与拖入 CSV：已有标注时选择 Append / Replace / Cancel。Append 是一次可撤销操作，保留当前 Tracking/编辑，重编号冲突 ID，并保留导入来源与原 ID。所有来源须使用相同视频、帧号和像素坐标；本次不做时间或坐标对齐。
- File 的 CSV 栏在多来源时显示下拉框。Select 仅替换所选来源，Close 仅移除所选来源；操作可撤销，不删除磁盘文件。新 Tracking 单独列为 Unsaved annotations，Save As 导出当前保留的全部来源。
- Choose raw 直接显示只读逐帧 raw 框，不执行后处理、不修改标注。Settings 的 Show raw cache preview 可关闭预览，加载 CSV 也会清除 raw 预览。raw ID 不是稳定 ID；raw 框不提供审阅编辑。
- Detection 新控件行及设置对话框已放入 `visualize_annotation_reviewer.py`；控制器和缓存逻辑仍独立。新控件行固定紧凑高度，状态区保留两行不自动换行文本并支持横向滚动。Tracking 子选项卡上方增加间隔。
- 默认预设的文件为 `presets/Default.json`，有效配置标识为 `Default`；不再接受已移除的旧名称。此更名不改变任何算法阈值或模块开关。
- OpenGL 框线改为边界两侧对称的亚像素覆盖，未增加线宽。真实 OpenGL 帧缓冲测试覆盖 12 组缩放/平移、1132 个边缘采样：`python tests/gl_stroke_smoke.py`。

### 既有交互行为

- Save As 的 Verify review status 底部可勾选仅导出 Start–End（含两端）。原帧号、内存数据和其他来源保持不变；区间外未保存修改不会因为局部导出而被标记已保存。
- 新运行目录和主结果文件共用 `视频名_detections_时间戳` 前缀；同秒重复运行增加序号防止覆盖。自动打开 CSV 会查找视频所在目录、相邻 csv 目录及配置的输出目录中的结果子目录，跳过未完成/临时文件；多候选会询问。拖入单个结果文件夹可按 CSV 导入。
- 批量窗口非模态。Remove/Delete 仅操作选中任务，运行中先停止再移除且不删除输出。Start/Pause/Stop 有选中时作用于所选任务，无选中时作用于全部任务。
- Start 提前所选排队任务，按 Jobs 限制启动；Delay 把选中排队任务移到末尾，不中断运行任务。Order：活动进程为 0，队列从 1 开始，终止任务为空。暂停的活动进程仍占一个槽位；停止后重新启动从头生成新结果，旧文件保留。

- 预设及完整后处理参数保存在 `settings.ini` 的 `detection/preset`、`detection/postprocess_config`，重启恢复；模式、模型路径、输出目录、设备、精度、组批和跟随进度等沿用同一设置文件。改参数会保存有效值，正在运行的任务不热切换。
- 新设置窗口的输入控件和模式选择不接受滚轮改值；模块、关键参数和按钮均有悬停说明。
- Follow progress 使用播放器同步定位路径，避免只更新 HUD/框而未更新视频。进度通知虽仍限频，但附带间隔中每帧的临时框，不再只保存通知帧的 Overlay。临时预览尚未执行最终清理，正式结果以完成后的 CSV 为准。
- 速率按已处理视频时长 / 活跃处理耗时计算，以 `(0.45x)` 显示（约实时速度的 45%），扣除暂停，不包含模型加载；底部状态不换行，固定高度并可横向滚动。
- Load result 保留，加载后使用原有交互与保存机制；识别中点击保存会提示等待或暂停/停止后加载临时结果，不再只提示 Nothing to save。

## 三种模式与文件边界

| 模式 | YOLO/tracker | 写 raw SQLite | 最终 CSV |
| --- | --- | --- | --- |
| Raw only | 运行 | 增量写入 | 不生成 |
| Raw + Postprocess | 运行 | 增量写入 | 正常结束后生成 |
| Replay | 不运行 | 只读已有缓存 | 生成新的结果 |

raw 保存 `model.track()`（或既有推理集成管线）的输出，在 custom NMS、置信度分流、稳定 ID、relink、插值、清理之前；它不是神经网络的未阈值化张量。模型/上游置信度/YOLO NMS/tracker 等改变仍需重新推理。旧 detection CSV 已经过筛选并可能加入合成行，含 raw_track_id 也不能完整回放；没有真正缓存时回放会被拒绝。

SQLite 包含帧表（包括零检测帧）、有序检测表、元数据；框为中心 xywh 像素，置信度 0–1，保留无 tracker ID 情况。元数据记录原视频大小/修改时间、尺寸/FPS/总帧和已提交帧、模型路径/SHA-256、上游参数及类别、解码设置、代码版本和依赖版本。

写入按最多 32 帧或在下一帧到达时检查 1 秒间隔提交，并非逐行提交。Pause/Stop 会立即提交已处理帧。强杀/断电只能保证已提交事务，最后尚未提交的一批可能丢失；崩溃后状态可能仍为 running，但 complete=false，仍可读取有效前缀。运行时 SQLite 的 `-wal`/`-shm` 属于缓存，不要在运行/暂停时只复制主文件；关闭任务后再整体备份。

`*.partial.csv` 仅是运行时临时行，可能含最终会删除的框。正常完成后，正式 `*.csv` 始终来自全部 post-pass 之后的 all_data，以无覆盖的原子发布方式生成。暂停/停止后需要正式结果时，回放 raw 前缀即可。有效配置、模块开关、模型/代码来源、缓存元数据写入相邻 `*.metadata.json`。正式 CSV 字段和原有导出舍入保持兼容。

## 预设与生命周期

Default 保留原参数与规则，关闭新的休眠/位置分离/插值限制；修改前后的确定输入回归见下文。Revised 不广泛重调 matching、drop、类别保护、新 ID 抑制和 ghost rollback，只启用以下分离：

| Revised 参数 | 默认 | 含义 |
| --- | --- | --- |
| MAX_LOST_SECONDS | 0.24 s | 普通微小漏检的位置短保留 |
| RETRIEVAL_WINDOW_SECONDS | 2 s | 原有普通找回窗口，不扩成宽松长匹配 |
| DORMANT_STATIC_SECONDS | 12 s | 自最后真实检测起算的静止身份记忆 |
| HORNET_IDENTITY_MEMORY_SECONDS | 12 s | 胡蜂遮挡后的静止蜜蜂身份记忆 |
| HORNET_POSITION_HOLD_SECONDS | 0.24 s | 遮挡位置短保留，与身份记忆分开 |
| MAX_INTERP_SECONDS | 0.24 s | 普通重连允许回填的最大缺失长度 |
| MAX_DROP_INTERP_SECONDS | 2 s | 已通过原有 drop 匹配后，独立的回填上限 |

静止长重连只对已确认、有至少 3 个历史检测、非出画、最近历史位移不超过框短边 0.35 倍的蜜蜂启用。重现要求相同类别、主检测置信度、中心距离不超过短边 0.5 倍、宽高变化比例不超过 1.5，且没有竞争候选；相机运动会清除休眠候选。移动目标不套用这条长重连规则。长缺口不因为身份找回就生成整段静止/直线框。

短位置保留与插值限制是独立开关：separate_identity_memory 控制停止长时间输出旧位置；capped_interpolation 控制确认重连后的回填长度。关闭后者意味着主动允许旧式长回填。drop 匹配本身仍沿用原阈值，超出 Revised 回填上限后只找回身份，不沿用 Default 的无上限普通插值 fallback。

规则仍在现有引擎执行，不改写 ByteTrack/主追踪架构。可替换 JSON 预设控制场景模块和参数；species_rules 统管蜂种/墙面特例，drop_relink、hornet_occlusion 等可单独关闭。本轮没有提供经过验证的第三种通用预设，也没有把全部内部阈值放进 GUI。

## 已知限制

- Replay 仍需原视频，供 ROI/相机运动等现有规则读取图像；不需要模型文件或 GPU，不重跑 YOLO。第一版按视频元数据路径定位，移动原视频后应保留原路径。
- 预览从第 1 帧重新计算，不做状态快照/完整视频内存优化；长视频不保证瞬时完成。上游配置不能通过后处理回放改变。
- 暂停中的推理允许独立进程回放；回放读取启动时的已提交快照。Stop 后没有实现恢复上游 tracker 推理，后处理仍可使用已有前缀。
- 已接入打包脚本的预设资源，但本轮未构建/验收新 EXE；真实视频回归只覆盖默认 OpenCV/track_batch，小样本不能替代 Experiment 5 全部视频的人工 QC。FFmpeg 和多进程原有推理路径未做真实视频覆盖。
- 全仓库测试发现已有播放器测试 `test_speed_mpv_eof_commits_the_real_final_frame` 失败；修改前 50ebf75 的 GUI 在相同环境也失败。本轮未修改该播放器逻辑。

## Default 真实视频回归

## 复现

在仓库根目录使用已安装依赖的 Python 执行，无需 pytest：

```powershell
$env:DETECTION_REAL_REGRESSION='1'
$env:PYTHONDONTWRITEBYTECODE='1'
& 'D:\env\python\python.exe' -m unittest discover -s tests -p test_detection_real_regression.py -v
```

未设置 `DETECTION_REAL_REGRESSION=1` 时，真实视频测试明确跳过，不运行模型。
显式启用后，模型或视频不存在将报错，不会将缺失数据视为通过。
默认仅从原视频读取索引 100–123 的 24 帧，使用 OpenCV `mp4v` 在工作区生成短片，保持 1920×1080、25 fps；不分析完整视频。

可以通过 `DETECTION_TEST_VIDEO`、`DETECTION_TEST_MODEL`、`DETECTION_TEST_START`（零起始索引）及 `DETECTION_TEST_FRAMES` 指定输入。帧数限制为 15–40。
每次运行保留独立的 `tests/.real-regression/Default-*/` 目录，包含短片、正常缓存、raw-only 缓存和 `report.json`。源视频与模型只读，不提交生成的大文件。

## 测试实际验证什么

1. **旧版 Default 对比**：用真实 YOLO `track` 在短片上逐帧推理一次，记录上游框、类别、置信度和原始轨迹 ID。通过 `git show 50ebf75:detection_engine.py` 读取旧引擎，在独立内存模块编译执行，未改写旧版源代码。新旧引擎分别接收这组完全相同的真实检测结果；每帧图像 SHA-256 同时验证顺序与内容。比较旧版、新版已知序列，以及正常 YOLO 运行的输出。
2. **正常检测与回放对比**：正常 Default 同时写入 `RawCacheWriter(path)`。检查缓存 1–24 帧连续、complete 状态，以及上游数组逐值保存无损；随后使用 `load_model=False`、`replay_cache=path` 回放，与正常检测精确比较。回放期间若构造 YOLO，测试立即失败。
3. **raw-only 对比**：将已捕获的真实检测序列输入 `raw_only=True`，验证不产生后处理行、缓存完成；再回放这份缓存，与正常 Default 精确比较。此项不重复运行神经网络。
4. **真实 worker 命令行链路**：独立进程运行 Raw + Postprocess、Replay、Raw only；检查正式 CSV 回放精确一致、raw-only 无 CSV、缓存完整且有模型指纹。这一项额外执行两次短片模型推理。

所有比较均检查完整 `all_data` 的行顺序和全部字段，使用 `check_exact=True`，并比较完整 `frame_details`。只规范化 NumPy 表示和 NaN，未舍入数值或剔除业务字段。固定随机种子以使显示颜色可比较。测试不比较运行耗时等 `video_info` 性能信息。

旧版 OpenCV 读取线程与消费线程共享 `frame_id`。旧版对照采用整个 24 帧序列单批次，关闭超时提前提交，使解码在后处理消费前完成，避开此已知竞争；新版正常推理仍使用逐帧 batch=1。此测试证明给定相同帧与上游检测的 Default 后处理兼容性，不证明旧版线程调度行为。

## 2026-09-25 实测结果

- 数据：`E:\实验课题-王天一\胡蜂的诱捕行为\Videos\Video S3. A hornet attracting guard bees to chase in its direction..mp4`；原视频 416 帧，截取零起始 100–123（按 1 起始编号为 101–124），时间范围约 4.00–4.96 秒。
- 模型：`E:\实验课题-王天一\胡蜂的诱捕行为\胡蜂蜜蜂实时距离\模型与检测程序\models\yolo11l_20260615.pt`。
- 环境：PyTorch `2.12.0+cu130`，Ultralytics `8.4.54`，OpenCV `4.13.0`，CUDA 设备 0，FP32，默认 Default、ByteTrack、OpenCV 解码，无物理尺度标定。
- 真实上游检测 1,474 个，包含类别 0 和 1；最终 1,466 行、28 个字段，24 帧连续。
- 四项真实视频/worker 测试全部通过。旧版↔新版、新旧对照↔真实正常检测、正常检测↔正常缓存回放、正常检测↔raw-only 缓存回放，四组比较均精确一致；独立 worker 正常检测与回放的正式 CSV 也精确一致。
- 运行期间原视频大小/修改时间未变；引擎、配置加载器、Default 预设和缓存模块的 SHA-256 均未变。
- 当次报告保存在测试工作副本的 `tests/.real-regression/` 下（生成文件被 Git 忽略，不随源码同步到 E 盘；可按上述命令重建）。

| 指纹对象 | SHA-256 |
| --- | --- |
| 模型 | `5405048ed403838036ac037ed9f06146677b98602446839034705c1e4160abaa` |
| 生成短片 | `6afad9912b0a866a260abb26a58155de4139f7da5b273540120b74a075db4f8c` |
| 被测 detection_engine.py | `a4b90b3ea7efa1412e7bfc1aabf91e5bf5af67050c19cd7dfa5ffd421dc7639c` |
| 规范化 all_data | `acd88b4af96422045abc53b1e54d71d086a98bfbbdfde320462e0b763e930d20` |

这些结论适用于报告记录的文件版本与短序列；如果其他代理继续修改引擎，需要重新运行。测试结束时检测到相关源文件变化会报错，避免把跨版本运行当成稳定结论。

这是回归一致性测试，并无人工标注真值，不评价识别准确率。短片经过有损重编码，因此所有路径统一读取生成短片；不能把结果等同于原视频长时间跟踪。此测试未覆盖长遮挡、完整视频、FFmpeg/多进程推理、Revised 预设或 `preview_end` 边界。

## 其余验证结果与范围

- 检测专用：启用真实视频后，`python -m unittest discover -s tests -p "test_detection_*.py" -q` 共 76 项通过（91.423 秒）。
- 缓存专用：`python -m unittest discover -s tests -p test_raw_detection_cache.py -q` 共 7 项通过，含强制进程退出、事务批次、零检测帧、暂停读快照和损坏/缺帧拒绝。
- 合成生命周期：Default 与 checkpoint 的 7 种确定输入序列一致；短漏检、原 drop 路径、新 ID 抑制、80 帧静止消失恢复、305 帧超时、新候选歧义、移动缺口不强拉回、静止胡蜂遮挡长记忆及独立位置限制均通过。真实短片不包含长 gap，这些长 gap 结论来自合成测试。
- Worker：正常结束正式 CSV 来自 post-pass（包括空结果清掉 provisional 行）、不覆盖已有文件、异常保留 raw、暂停/停止提交、模型/代码 provenance 均有测试。
- UI：源码 worker 优先、紧凑行、三模式、预设/重置/保存再加载、批量 Replay、暂停中独立预览、显式加载保护已审阅数据、真实 MainWindow 旧式 CSV 加载通过。
- 全仓库首次回归 523 项：519 通过、3 真实视频项跳过、1 上述既有播放器失败。随后新增了真实 worker/界面补充测试并单独复验检测相关测试，未将该既有失败记为通过。
- 另用原 V5AnnotationSession 只读加载本地既有 `2023-08-28__15-13-40__[00356]（00.00.39）s_detections_20260813_175505.csv`：135,255 行、1,001 帧，dirty=false；加载前后 SHA-256 均为 `f378e570f93c5b30795c20892f6c72ac68fe370eeabf62f8cf9c0a0606517c4a`。未改写该历史 CSV，也未对所有 Experiment 1 文件逐个验收。

## 改动文件

- `detection_engine.py`：配置接入、raw/replay 接口、身份记忆与插值限制；修复 OpenCV 读取线程与消费线程共用帧号的竞争。
- `detection_config.py`、`presets/*.json`：每实例独立配置与 Default/Revised 预设。
- `raw_detection_cache.py`：SQLite 增量事务和一致读快照。
- `detection_worker.py`：三模式、元数据、暂停/停止 flush、正式 CSV 原子发布。
- `detection_settings_dialog.py`、`visualize_annotation_reviewer.py`：独立设置/回放窗口、Detection 与 Batch 接入、源码 worker 优先。
- `packaging/build_release.py`：新增模块与预设资源打包声明；未执行完整发布构建。
- 六个新增检测/缓存测试文件、本文档、`.gitignore` 中测试产物忽略项。
