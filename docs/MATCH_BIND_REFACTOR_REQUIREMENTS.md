手工轨迹匹配部分有一些问题需要继续修改：

====================
一、工作原则
====================

1. 先判断任务属于简单修改还是复杂修改。

简单修改：
   - 定义：单文件、局部UI文字或布局、明确的小型条件判断、无数据模型和跨模块影响。
   - 直接读取目标函数附近代码并修改工作区。
   - 不要先写长篇分析，不要创建分支或PR，不要等待确认。
   - 修改后至少运行语法检查或最小相关测试。
   - 测试成功后保留修改并简要报告文件、修改点和测试结果。

复杂修改：
   - 定义：跨模块、数据模型、Undo/Redo、Recovery、Match/Bind、异步任务、Overlay缓存、保存/导出或兼容性改动。
   - 先检查所有相关调用路径、状态对象、保存恢复、Undo、Overlay、表格和UI控件状态。
   - 若发现存在多种会实质改变用户工作流的方向，并且本提示词尚未明确指定，不得自行选择；列出选项、优缺点和推荐项，等待用户决定。
   - 本提示词已经明确指定的架构与交互，不要再次询问。
   - 在临时本地worktree或隔离副本中实现，不创建远程分支或PR。
   - 添加或更新自动测试。
   - 先运行相关测试、语法检查和headless smoke test。
   - 测试通过后才把修改应用到主工作区。
   - 测试失败时不得把未验证的复杂修改应用到主工作区；保留日志并说明失败点。

2. 不要做与任务无关的重构、格式化、依赖升级或文件移动。

3. 不要修改：
   - settings.windows.ini
   - settings.macos.ini
   - settings.linux.ini

4. 不要推送GitHub，不要创建分支、PR、Issue、Release或Actions运行，除非用户之后明确要求。

5. 所有复杂状态都必须支持：
   - Undo
   - Redo
   - Recovery保存
   - Recovery恢复
   - 恢复后Overlay、表格、选择状态和正式数据一致

6. 不需要兼容旧版Match、Bind、Merge或旧Recovery内部状态。
   - 不需要迁移旧manual_match_overrides。
   - 不需要Legacy merged模式。
   - 不需要从旧版状态恢复Bind历史。
   - 只要求新版本自身逻辑完整、自洽，并能正确恢复新版本保存的Recovery。
   - 打开旧版已经导出的Merge后CSV时，将其作为普通标注CSV载入即可，不需要恢复原Bind关系、Unbind能力或细黑来源框。

7. 保留并回归测试近期做过的一些修复，在当前版本已解决，不要在修改完后这些旧问题回退：
    - Edit成功后Selected ID和ID输入框保持；
    - Change ID或Merge后的选择映射；
    - Match/Merge后review_edit_*列为float64时仍可编辑；
    - Edit异常后的回滚；
    - Boutlist.csv显示保留原始整数、前导零和小数位数；
    - New ID留空时自动生成不重复ID；
    - 新ID冲突范围提示；
    - Selected ID同帧重复ID浅红底纹；
    - Duplicate ID Find；
    - Change position的30×30默认框；
    - 相对路径和现有Recovery修复；
    - 不要恢复已经删除的旧Apply matches行为。

====================
二、任务目标
====================

彻底重构手工轨迹Match、Bind和原Merge流程，使主工作流变为：

加载手工轨迹
→ Match生成候选
→ 检查并修改即将绑定的自动标注段
→ Bind Seg或Bind range
→ 立即产生正式的新合并ID框
→ 继续修改下一候选段
→ 将下一段绑定到同一个合并ID
→ Finalize整体查漏、审查并锁定
→ 继续编辑Final ID和其他普通自动ID

核心原则：

1. Match只提出候选，不代表人工确认。
2. Bind是人工确认和局部合并操作。
3. 每次Bind后，相关帧立即产生正式的新合并ID框。
4. 新合并ID框从创建后就是正式标注，与普通自动ID框一样可编辑。
5. 被匹配并替代的原自动框立即从正式工作表移除，不再参与最终数据。
6. 被替代的原自动框只保存在来源快照中，用于：
   - 细黑框诊断显示；
   - 显示原自动ID；
   - Unbind恢复；
   - Undo/Redo；
   - Recovery。
7. Finalize不再负责生成合并轨迹，只负责整体检查和锁定审定状态。
8. 无关Edit不得清空已经完成的Bind，不得要求重新运行完整Match。
9. 未确认候选受Edit影响时，自动在后台局部刷新。
10. 已Bind范围除非Unbind，否则不得自动重算、换绑或被附近新候选替代。

====================
三、正式数据与状态模型
====================

将数据明确划分为以下部分。

A. 正式工作标注表 working_df

这是以下功能使用的权威数据：

- Current frame表；
- Selected ID表；
- ID统计；
- Duplicate ID检查；
- 普通Overlay；
- Edit操作；
- 保存CSV；
- 导出结果；
- 最终分析。

working_df包含：

- 尚未被Bind的普通自动框；
- Bind后创建的新Final ID框；
- Manual-only帧Bind后创建的新Final ID框；
- 用户对Final ID通过Changes points新增的正式框；
- 用户对所有正式框执行Edit后的结果。

被Bind替代的原自动框不得继续存在于working_df中。

B. Match候选状态

候选由算法生成，可局部刷新，但不能覆盖人工Bind。

候选至少记录：

- manual_track_name；
- manual frame；
- matched automatic row UID；
- matched automatic ID；
-候选距离；
-候选类别；
-候选状态；
-候选revision。

候选可使用det_row_id作为临时加速索引，但权威引用必须是稳定的_review_uid。

C. 来源快照 consumed_sources

每次Bind时，将被替代的原自动框完整保存，包括：

- 原_review_uid；
- 原track_id；
- Frame；
- Class；
- XYWH；
- confidence；
- raw_track_id；
- 所有必要原始列；
- 所属Bind事务ID；
- 所属手工轨迹；
- Bind范围。

这些来源快照：

- 不属于working_df；
- 不进入正式表格；
- 不进入ID统计；
- 不进入Duplicate ID检查；
- 不进入保存CSV；
- 不参与后续Match；
- 只用于诊断Overlay、Unbind、Undo/Redo和Recovery。

D. Bind事务

每次Bind保存一个完整事务，至少包括：

- bind_transaction_id；
- manual_track_name；
- frame_start；
- frame_end；
- final_track_id；
- 被消耗的来源自动行快照；
- 创建的Final ID正式行UID；
- Manual-only创建的正式行UID；
- Bind时的时间和revision；
- Bind后是否发生过修改；
- 当前是否有效。

E. Final ID映射

同一条手工轨迹第一次Bind时：

- 分配一个全新、未使用的Final ID；
- 以后对该手工轨迹的Bind继续使用同一个Final ID。

Final ID不得复用现有正式ID，也不要复用来源快照中的旧ID。分配时考虑：

- working_df中的所有track_id；
- consumed_sources中的原track_id；
- 已分配给其他手工轨迹的Final ID。

优先使用全局最大已知ID加1，并保证唯一。

====================
四、Bind后的物化行为
====================

1. Bind不是单纯记录映射，而是立即创建正式Final ID行。

2. 对存在匹配自动框的帧：

   - 从working_df移除被确认的原自动框；
   - 将原自动框保存到consumed_sources；
   - 基于原自动框创建Final ID正式行；
   - 新行使用该手工轨迹的Final ID；
   - 保留稳定的新_review_uid；
   -记录其bind_transaction_id及来源关系；
   - 默认使用原自动框的XYWH；
   - 根据现有position source设置决定是否使用手工位置、自动位置或混合位置；
   - 创建后不再依赖原自动ID或手工点。

3. 对Manual-only帧：

   - Bind后直接创建Final ID正式行；
   - x/y使用手工点位置；
   - w/h按以下顺序取得：
     1. 同一Final ID最近正式框尺寸；
     2. 同类已确认框中位尺寸；
     3. 同类当前正式框中位尺寸；
     4. 现有安全默认尺寸；
   - 创建后成为普通正式框；
   - 后续不再依赖原手工点位置。

4. 同一手工轨迹后续Bind其他段时，将新段直接加入已有Final ID。

5. Bind完成后：

   - Final ID立即出现在Current frame表、Selected ID表和ID统计中；
   - 原自动ID对应的被消耗行立即从正式表消失；
   - Overlay立即刷新；
   - 当前选择切换到或保持在Final ID；
   - 不需要再次运行Match；
   - 不需要等待Finalize。

====================
五、Final ID必须支持完整Edit
====================

新Final ID框必须和普通自动标注框一样支持：

- Change position；
- X/Y/W/H修改；
- Delete；
- Change class；
- Change to；
- Split to；
- Swap；
- Merge ID；
- Interpolate；
- Changes points添加；
- Duplicate ID检查；
- Undo；
- Redo。

实现要求：

1. Edit操作直接作用于working_df中的Final ID正式行。

2. Final ID行不再依赖原自动框或手工点来决定当前位置。

3. Final ID行仍需保留内部来源/provenance信息，以便Unbind或Undo定位其来源事务。

4. Change ID、Split、Swap后，不得因track_id变化丢失Bind事务来源。
   - 使用稳定UID和bind_transaction_id追踪派生行；
   - 不要用当前track_id作为唯一来源判断。

5. 用户删除Final ID行后：
   - 正式数据中正常删除；
   - Bind事务记录该派生行已被删除；
   - Undo能够恢复；
   - Unbind仍可恢复Bind时的原自动框。

6. 用户选中Final ID后，在Changes points模式下可在缺失帧添加该Final ID的新正式框。
   - 新框应标记为该Final轨迹的后续人工新增行；
   - 可继续编辑和删除；
   - 在Unbind相应范围时按范围处理。

====================
六、Bind按钮和范围语义
====================

按钮使用以下短文字：

- Match
- Show Matches
- Hide Matches
- Bind Seg
- Bind range
- Unbind
- Ignore
- Finalize
- Recheck
- Reopen

不要增加“Bind当前帧”或“Confirm frame”按钮。

A. Bind Seg

Bind Seg用于绑定当前选中的连续候选段。

连续段应按以下因素确定边界：

- 同一manual_track_name；
- 同一连续候选自动轨迹关系；
- 连续或允许现有规则定义的小缺口；
- 未被Ignore；
- 未被其他Bind事务占用；
- 不跨越明显的候选ID切换、冲突或失效边界。

执行前显示或在状态栏明确当前将绑定的范围。

B. Bind range

Bind range使用Edit/Match面板中的Range输入（bind_frame_btn按钮由Bind改名到Bind range）。

- Range有内容：绑定指定Range与当前手工轨迹的交集。
- Range留空：只绑定当前帧。
- 不要因为Range被输入或更新而清空ID输入框。
- Range中包含已经Bind的帧时：
  - 不重复创建行；
  - 显示哪些帧已Bind；
  - 只处理尚未Bind的有效帧，或要求用户调整范围。
- Range中包含冲突时应明确提示，不得静默覆盖。

====================
七、Match和候选刷新
====================

A. Match按钮

`Match`用于：

- 首次计算候选；
- 用户主动要求全量重新计算尚未Bind的候选；
- 不得覆盖已Bind范围；
- 不得改变Final ID；
- 不得自动解除人工确认。

B. 自动局部刷新

Edit未确认自动框后，后台只局部重算：

- 受影响帧；
- 必要的邻近帧窗口；
- 受影响的manual track；
- 尚未Bind的候选。

不得：

- 全量重跑所有Match；
- 重算已Bind范围；
- 更换已Bind来源；
- 清除Final ID；
- 强制用户重新点击Match；
- 阻塞视频播放和普通Edit。

局部刷新期间：

- 保留旧候选显示；
- 新结果完成后原子替换受影响范围；
- 计算失败则将该范围标记为Stale；
- 不得破坏已确认数据。

====================
八、Show Matches显示控制
====================

使用两态按钮：

- `Show Matches`
- `Hide Matches`（按钮为“按下状态”）

不要使用单独的`Preview`文字。

Show Matches开启时显示：

- 未确认Candidate；
- 手工轨迹点和候选叉；
- 已Bind后被消耗的原自动来源框；
- 来源框的原自动ID文字；
- 必要的匹配诊断信息。

Hide Matches时隐藏：

- 未确认候选诊断；
- 手工匹配叉；
- 被消耗来源细黑框；
- 来源原ID标签。

无论Show Matches是否开启，Final ID正式框都必须正常显示。

来源自动框显示规则：

- 细黑边框；
- 显示原自动ID；
- 不显示confidence；
- 位于Final ID框底层；
- 不响应普通ID选择；
- 不出现在表格；
- 不参与正式统计；
- 不进入导出。

====================
九、Overlay视觉样式
====================

1. Candidate手工ID对角线X：

   - 线宽改为2 × Box line；
   - 不再使用较细的现有宽度；
   - 保持现有候选颜色语义。

2. 已Bind Final ID：

   - 保持当前绿/橙色颜色语义；
   - Final ID框线宽改为2 × Box line；
   - 绿/橙色对角线X线宽改为2 × Box line；
   - 不再使用当前1.5倍Box line；
   - 确保粗框和X在高分辨率视频中明显可见。

3. 被消耗来源框：

   - 使用细黑线；
   - 线宽约1 px或不超过0.5 × Box line；
   - 不得压过Final ID视觉层级；
   - 显示原track_id标签。

4. Overlay刷新必须在Bind、Unbind、Edit、Undo、Redo和局部Match更新后立即生效。

====================
十、Match结果表与时间轴
====================

A. Match结果表增加人工审定状态列，例如：

- Candidate
- Bound
- Bound · Modified
- Manual only
- Ignored
- Stale
- Conflict

算法来源状态与人工状态不要混在一列：

- match_status：算法/数据来源；
- review_state：人工审定状态。

B. Bound状态

某范围Bind后：

- 表中显示Bound；
- 若Final ID随后被Edit，显示Bound · Modified；
- 普通几何修改不会自动解除Bind。

C. 时间轴

在现有彩色匹配范围带附近（垂直位置：center_y - 1，图层位于数字序号下层、彩色匹配条带下层）增加独立确认条带：

- 浅绿色（100, 255, 100）：已Bind且未发生后续修改；
- 饱和度低一些的浅绿色（100, 180, 100）：已Bind但Final ID在该范围被修改；
- 浅红色（255, 100, 100）：存在冲突、缺失或需要处理；
- 未确认Candidate继续使用现有候选范围显示。

时间轴状态必须随：

- Bind；
- Unbind；
- Edit；
- Undo；
- Redo；
- Recovery恢复；

同步更新。

====================
十一、Finalize、Recheck和Reopen
====================

Finalize不生成Final ID，不修改已Bind的正式轨迹，只负责整体审查和锁定。

A. Finalize检查内容

至少检查：

- 是否仍有未Bind Candidate；
- 是否存在Manual-only但未Bind的点；
- 是否存在Stale候选；
- 是否一个来源自动UID被多个手工轨迹占用；
- 是否同一手工轨迹同帧对应多个正式框；
- 是否同一Final ID同帧存在重复正式框；
- 是否Bind范围重叠；
- 是否存在无效来源或事务；
- 是否存在Final ID冲突；
- 是否存在被Ignore但仍被纳入Final ID的帧；
- 是否存在未解决的红色状态范围。

检查结果应以清晰列表显示，并允许跳转到相关帧或范围。

B. Finalize完成后

设置review_locked=True，并禁用：

- Match；
- Bind Seg；
- Bind range；
- Unbind；
- Ignore；
- 手工轨迹对齐参数；
- position source策略；
- 会改变候选或Bind结构的控件。

普通Edit仍允许，包括：

- 编辑Final ID；
- 编辑其他普通自动ID；
- Delete；
- Change position；
- Changes points；
- Change ID；
- Split；
- Swap。

C. Reopen

锁定后提供`Reopen`操作。

Reopen后：

- 重新允许Match、Bind、Unbind、Ignore和对齐操作；
- 不删除已有Final ID；
- 不自动恢复来源框；
- 保留现有Bind事务；
- 用户可主动Unbind某段后再调整。

D. Finalize后编辑Final ID

- 允许正常Edit；
- review_locked保持True；
- 不自动开放Bind操作；
- 整体状态标记为Finalized · Modified；
- 原Finalize审查结果标记为需要重新检查；
- 提供`Recheck`；
- Recheck重新运行整体审查；
- Recheck不等同于Reopen；
- Recheck通过后恢复Finalized状态；
- Reopen仍作为单独动作存在。

UI可以采用：

- 未锁定：显示`Finalize`；
- 已锁定且未修改：按钮为按下状态，显示`Recheck`可用或保持审查状态，同时提供`Reopen`；
- 已锁定且已修改：按钮为按下状态，突出显示`Recheck`，同时保留`Reopen`。

====================
十二、Unbind语义
====================

Unbind按当前选择的手工轨迹和Range解除Bind。

1. Unbind时：

   - 删除该范围内当前Final ID的所有相关派生正式行；
   - 包括Bind创建的行；
   - 包括该范围内后来通过Changes points添加到该Final轨迹的行；
   - 包括经过Change ID、Split或Swap后仍可通过provenance定位的派生行；
   - 恢复Bind时保存的原自动框快照；
   - 删除Manual-only Bind创建的正式行；
   - 将该范围恢复为待Match或Candidate状态；
   - 触发后台局部Match刷新。

2. Final ID在Bind后发生过编辑时，Unbind前提示：

   This bound segment has been edited after binding.

   Unbinding will restore the original automatic boxes and remove the
   current Final ID boxes in this range.

   Continue?

3. 用户确认后：

   - 丢弃该范围当前Final ID的后续修改；
   - 精确恢复Bind时的原自动框；
   - Unbind本身作为一个完整Undo事务。

4. Undo Unbind必须恢复：

   - Unbind前已修改过的Final ID行；
   - 原Bind事务；
   - 被消耗来源状态；
   - 表格；
   - Overlay；
   - 时间轴；
   - Selected ID。

5. 若只解除某个子范围：

   - 不影响同一Final ID在范围外的已Bind部分；
   - Bind事务可拆分为前段、解除段、后段；
   - provenance仍需正确。

====================
十三、Edit与Bind状态的协调
====================

1. Edit未确认自动框：

   - 正常修改working_df；
   - 后台局部刷新相关Candidate；
   - 不影响已Bind范围。

2. Edit Final ID：

   - 正常修改正式行；
   - Bind保持；
   - 相关范围标记Bound · Modified；
   - 不重新依赖原自动框；
   - 不重新依赖手工点；
   - 不自动换绑。

3. Delete Final ID行：

   - 正式删除；
   - provenance和事务记录保留；
   - Undo可恢复；
   - Unbind仍可恢复原自动框。

4. Change ID、Split和Swap：

   - 必须通过稳定UID和provenance跟踪Final ID派生行；
   - 不能因track_id改变而使Unbind或Undo失效；
   - 若产生同帧重复Final ID，使用现有重复ID警告和浅红标记；
   - 若涉及多个Bind事务，先显示影响范围并确认。

5. Edit与Match界面上下文：

   - Edit后保持当前manual track；
   - 保持当前Range；
   - 保持当前Selected ID；
   - 保持Show Matches状态；
   - 不自动切回其他页面；
   - 不清空整个Match表。

====================
十四、Changes points与手工点编辑
====================

必须明确区分两套操作。

A. Changes points用于正式标注

当选中普通自动ID或Final ID时：

- 在缺失帧添加该ID的新正式框；
- Final ID同样支持；
- 新框进入working_df；
- 使用当前预览位置和W/H；
- W/H缺失时使用安全默认值；
- 支持Undo/Redo。

B. 手工轨迹点编辑

在Points页面或明确的Manual point编辑模式中：

- 必须先选中一条手工轨迹；
- 当前帧已有手工点时可移动；
- 当前帧没有手工点时应新增手工点；
- 应新增手工点时不得创建自动ID；
- 不得进入working_df；
- 无激活手工轨迹时提示先选择手工轨迹；
- 新增或移动手工点后只局部更新相关Candidate；
- 不清空整张Match表；
- 不影响已Bind的Final ID。

====================
十五、ID和Range输入行为
====================

修复Edit面板先输入ID、再输入Range时ID框被清空的问题。

规则：

1. 用户直接输入ID后，修改Range不得清空或重写ID。

2. 只有以下操作可以主动改变ID框：
   - 点击Current frame表中的其他ID；
   - 点击Selected ID表中的其他ID；
   - 点击Overlay中的其他正式框；
   - 明确清除选择；
   - Change ID成功后映射到新ID；
   - Bind后切换到Final ID。

3. 输入Range时：

   - 只更新范围；
   - 更新相关预览；
   - 保留ID内容；
   - 保留Selected ID。

4. Match面板的manual track选择、候选ID和Edit面板ID不得互相无条件覆盖。

====================
十六、性能要求
====================

当前Preview Match播放明显卡顿，而旧Merge后不卡。必须解决动态Match Overlay的性能问题。

1. 不得在每个视频帧：

   - 遍历全部matched UID；
   - 排序全部UID；
   - 构建全量颜色映射；
   - 重新生成整个Match表；
   - 重新统计全部Range。

2. Match候选、Final ID状态和来源诊断框应预编译进按帧Overlay数据。

3. 使用固定大小revision参与缓存签名，例如：

   - candidate_overlay_revision；
   - bound_overlay_revision；
   - consumed_source_revision；
   - review_state_revision。

4. 每帧Overlay packet只读取当前帧的数据切片。

5. 候选和来源诊断Overlay只在Show Matches开启时加入packet。

6. Final ID正式框走普通正式Overlay路径，不应依赖Match预览的全局集合。

7. Binding表、Summary表、状态统计不得随视频每一帧刷新。

8. Edit、Bind和Unbind只失效受影响帧或必要范围的Overlay缓存。

9. 后台局部Match任务不得阻塞播放线程。

====================
十七、Undo、Redo和Recovery
====================

1. Bind、Unbind、Finalize、Reopen、手工点新增/移动以及跨状态Edit必须使用统一事务或可组合事务。

2. 一个Bind事务的Undo必须同时恢复：

   - working_df；
   - 被移除的原自动框；
   - 被创建的Final ID框；
   - consumed_sources；
   - Bind记录；
   - Match候选状态；
   - Overlay；
   - 表格；
   - 时间轴；
   - Selected ID；
   - review_locked相关状态。

3. Redo必须重新得到完全一致的结果和Final ID，不得重新分配不同ID。

4. Recovery必须保存新版本完整工作状态：

   - working_df；
   - 当前Edit命令历史；
   - consumed_sources；
   - Bind事务；
   - manual track数据；
   - Candidate状态或足以恢复/重算的状态；
   - Final ID映射；
   - review_locked；
   - Finalized · Modified状态；
   - Show Matches状态；
   - 当前manual track；
   - 当前Selected ID；
   - 当前Range；
   - 各revision；
   - 必要Overlay缓存元数据。

5. Recovery恢复后：

   - 正式表与保存前一致；
   - Final ID一致；
   - Unbind可用；
   - 来源细黑框可显示；
   - Undo/Redo可继续；
   - 时间轴状态一致。

6. 不需要兼容旧版本Recovery格式。旧Recovery无法读取时给出清晰提示，不要猜测迁移。

====================
十八、保存CSV和重新打开
====================

保存或导出的最终CSV只包含working_df中的正式数据：
- 未被Bind的普通自动框；
- Final ID框；
- Manual-only Bind创建的框；
- 用户后来对Final ID新增的框；
- 所有正式Edit结果。

不保存：
- consumed_sources；
- 被替代的原自动框；
- Candidate；
- 手工点；
- Bind事务；
-来源诊断框；
- Unbind历史。

重新打开该CSV时：
- Final ID按普通正式ID载入；
- 可以继续普通Edit；
- 不显示来源细黑框；
- 不提供之前Bind的Unbind能力；
- 不尝试恢复原手工轨迹关系；
- 不需要兼容旧版Match状态。

CSV保存成功后，继续保留现有“是否更新Boutlist中的detection_csv”询问逻辑。

====================
十九、建议的模块职责
====================

先检查现有模块，尽量沿用合理结构。建议：

1. 新增 manual_binding_model.py

负责：

- Bind事务；
- consumed_sources；
- Final ID分配；
- provenance；
- Bind Seg；
- Bind range；
- Unbind；
- Bind范围拆分；
-状态验证；
- Recovery序列化。

2. manual_track_matching.py

负责：

- 纯候选匹配；
- 局部候选重算；
- Candidate summary；
- 不直接修改working_df；
- 不管理UI锁定；
- 不执行破坏式全量Merge。

3. reviewer_core.py

负责：

- 正式Edit事务；
- working_df修改；
- 必要的Bind/Edit联合事务；
- 保存最终正式CSV；
- 保留现有review_edit_* dtype修复和编辑回滚。

4. visualize_annotation_reviewer.py

负责：

- UI；
- 按钮状态；
- Match/Bind/Finalize协调；
- Selected ID；
- Range；
- 表格；
- 弹窗；
- Overlay刷新请求；
- 不在UI类中重复实现核心Bind数据逻辑。

5. overlay_data_store.py

负责：

- 按帧Candidate；
- Final ID状态；
- consumed source细黑框；
- revision缓存；
- 当前帧packet。

6. timeline_widgets.py

负责：

- Candidate范围；
- Bound范围；
- Bound · Modified范围；
- 冲突范围；
- 新确认条带。

7. session_recovery.py

负责新版本完整Recovery。

若现有结构更合适，可以调整模块边界，但不要把全部新状态继续堆到MainWindow单文件中。

====================
二十、按钮启用状态
====================

至少保证：

1. 未加载手工轨迹：
   - Match禁用；
   - Show Matches禁用；
   - Bind Seg禁用；
   - Bind range禁用；
   - Unbind禁用；
   - Ignore禁用；
   - Finalize禁用。

2. 已加载但尚未Match：
   - Match启用；
   - Show Matches可根据已有手工点显示；
   - Bind按钮禁用或仅允许Manual-only明确范围；
   - Finalize禁用。

3. 有Candidate：
   - Bind Seg启用；
   - Bind range启用；
   - Ignore启用；
   - Show Matches启用；
   - Finalize启用。

4. 当前范围已有Bind：
   - Unbind启用；
   - 不重复Bind；
   - 显示Final ID。

5. Finalized：
   - Match、Bind Seg、Bind range、Unbind、Ignore和对齐控件禁用；
   - 普通Edit启用；
   - Reopen启用；
   - Recheck按状态启用。

6. Finalized后发生Edit：
   - 标记Finalized · Modified；
   - Recheck突出可用；
   - 不自动Reopen。

====================
二十一、需要添加的测试
====================

至少新增或更新以下测试。

数据模型测试：

1. Match只生成Candidate，不修改working_df。
2. 首次Bind Seg分配全新唯一Final ID。
3. 后续Bind Seg继续使用同一Final ID。
4. Bind range有Range时只处理该范围。
5. Bind range留空时只绑定当前帧。
6. Bind后原自动行从working_df移除。
7. Bind后原自动行进入consumed_sources。
8. Bind后Final ID正式行立即出现。
9. Manual-only Bind生成Final ID正式行。
10. 被消耗来源不参与正式ID统计和Duplicate ID检查。

Edit测试：

11. Final ID支持Change position。
12. Final ID支持Delete。
13. Final ID支持Change ID。
14. Final ID支持Split。
15. Final ID支持Swap。
16. Final ID支持Changes points新增。
17. Final ID后续Edit标记Bound · Modified。
18. 无关ID Edit不影响已有Bind。
19. 未确认ID Edit只触发局部Candidate刷新。
20. Change ID/Split/Swap后provenance仍可用于Unbind。

Unbind测试：

21. Unbind恢复Bind时原自动框。
22. Unbind删除当前范围Final ID派生行。
23. Unbind删除Manual-only生成行。
24. Unbind不影响范围外同一Final ID。
25. 修改后的Final ID执行Unbind时正确恢复来源。
26. Undo Unbind恢复Unbind前修改后的Final ID状态。
27. Redo Unbind结果一致。

Finalize测试：

28. Finalize检查未Bind、Stale、冲突和重复帧。
29. Finalize后Bind等按钮状态正确。
30. Finalize后普通Edit仍可执行。
31. Finalize后Edit标记Finalized · Modified。
32. Recheck重新检查但不开放Bind。
33. Reopen恢复Bind流程但不删除已有Final ID。

UI与输入测试：

34. 先输入ID再输入Range，ID不清空。
35. Bind range的Range空值解析为当前帧。
36. 手工点不存在时可在Points模式新增。
37. 新增手工点不会创建自动ID。
38. 选中Final ID时Changes points新增Final ID框。
39. Show Matches/Hide Matches只影响诊断层。
40. Candidate X线宽为2 × Box line。
41. Final ID框和X线宽为2 × Box line。
42. 来源框显示原自动ID且不响应普通选择。

性能测试：

43. 每帧Overlay构建不遍历全量matched UID。
44. Overlay签名使用固定大小revision。
45. 10,000个Candidate点时当前帧packet只处理当前帧数据。
46. 视频播放期间不刷新完整Binding表。
47. 局部Match更新不会清空全局Candidate。

Undo与Recovery测试：

48. Bind Undo/Redo。
49. Final ID Edit Undo/Redo。
50. 手工点新增Undo/Redo。
51. Finalize/Reopen状态Undo或状态恢复逻辑。
52. Recovery round-trip保持working_df。
53. Recovery round-trip保持consumed_sources。
54. Recovery round-trip保持Bind事务和Final ID。
55. Recovery恢复后Unbind仍可用。
56. Recovery恢复后Overlay和时间轴状态一致。

保存测试：

57. 输出CSV只包含正式working_df。
58. 被消耗来源不进入输出CSV。
59. 保存后的Final ID CSV可作为普通标注CSV重新打开。
60. 重新打开CSV不要求恢复Bind历史。

回归测试：

61. review_edit_* float64问题不复现。
62. Edit失败后working_df、表格和Overlay一致。
63. Selected ID在Edit后保持。
64. Boutlist原始格式保持。
65. Duplicate ID显示和Find正常。
66. Change position空W/H使用30×30。
67. New ID自动分配和冲突提示正常。

====================
二十二、实现与验证步骤
====================

1. 先绘制或文字列出当前代码的真实状态流：

   - 加载手工轨迹；
   - Match；
   - manual_match_overrides；
   - Preview；
   -旧Merge；
   - Edit；
   - Undo/Redo；
   - Recovery；
   - Overlay；
   - 保存。

2. 找出所有旧manual_merge_applied、merge snapshot和Match预览全局UID依赖。

3. 在隔离副本中实现新模型。

4. 删除或停用旧破坏式全量Merge状态，避免新旧流程同时存在。

5. 保留现有匹配算法中合理的候选计算，但候选不得直接修改正式数据。

6. 添加测试后运行：

   - python语法检查；
   - 单元测试；
   - headless Qt smoke test；
   - Match/Bind/Unbind合成数据测试；
   - Undo/Redo；
   - Recovery round-trip；
   - 保存/重新加载CSV；
   - Overlay性能测试。

7. 所有关键测试通过后，才把修改应用到主工作区。

====================
二十三、完成后报告
====================

完成后报告：

1. 修改和新增的文件；
2. 删除或替换的旧Match/Merge状态；
3. 新的数据模型；
4. Match、Show Matches、Bind Seg、Bind range、Unbind、Finalize、Recheck、Reopen的行为；
5. Final ID如何创建和继续编辑；
6. Manual-only如何创建Final ID；
7. consumed_sources和Unbind逻辑；
8. Edit与局部Match刷新逻辑；
9. Overlay性能优化；
10. Undo/Redo和Recovery；
11. 保存CSV与重新打开行为；
12. 运行过的测试及结果；
13. 尚未能自动验证的GUI项目；
