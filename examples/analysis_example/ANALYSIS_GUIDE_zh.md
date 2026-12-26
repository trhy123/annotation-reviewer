# 将分析示例接入自己的项目

[快速入门](README_zh.md) · [English](ANALYSIS_GUIDE.md)

先按快速入门生成合成样本。手册第 17 章说明指标定义、适用条件与统计设计。本指南介绍如何把示例接入自己的脚本。

## 读取单个样本

使用 Python 3.11 或更高版本，在示例目录运行 `python -m pip install -r requirements.txt`，然后在同一目录执行以下代码。

```python
from pathlib import Path
from utils import load_trajectory
from utils.backend import backend_provenance

rows = load_trajectory(Path("inputs/demo_geometry.sqlite"))
print(backend_provenance()["sha256"])
print(rows.attrs["time_available"], rows.attrs["time_verified"])
print(rows[["frame", "track_id", "analysis_time_s"]].head())
```

- `utils/readers.py` 支持 SQLite、普通 CSV，以及注册 CSV 和对应的元数据 JSON。成对文件用 `load_trajectory(csv_path, metadata_path)` 读取，两者应来自同一次保存。读取器直接应用已保存的 Camera、Scale、Origin 和参考点，不重新拟合。常规分析无需原视频。
- 先看坐标约定，再选字段和阈值。像素、平面厘米和沿尺一维距离分开处理。筛选过程中保留质量标记和测量域排除信息。`demo_geometry.py` 用独立设定的真值检查可纳入的位置、距离、时长和面积。
- 当 `time_available` 为真时使用 `analysis_time_s`。`time_verified` 表示时间依据是否已核实。只有正值 FPS 时可按原速恒定帧率估算。PTS 描述播放时间，保存的实验时间映射用于换算变速。缺少可用时间时仍保留空间和帧级结果。

## 批处理与汇总

在 `boutlist.csv` 中为每个样本填写唯一编号和相对于清单的标注路径。注册 CSV 另填元数据路径。起止帧均包含在窗口内。按样本需要填写 `confirmed_fps`、`frame_origin`、`time_evidence` 和 `fps_override_reason`。从样本清单核对实际采用的时钟及覆盖记录。

```bash
python analyze_samples.py --manifest boutlist.csv --config analysis_config.json --workers 2
python aggregate_statistics.py
```

排查单个问题时可用 `--workers 1`。汇总指定批次时，在统计命令后加 `--run-dir` 和分析程序打印的路径。核对 `statistics/status.json` 的计划与实际纳入样本数。批次不完整时，可显式加 `--allow-partial` 汇总成功样本，并报告遗漏。对照 `track_summaries.csv`、`sample_means.csv`、`descriptive_summary.csv` 的汇总层级，再确定推断统计的独立单位。

## 维护项目副本

把项目入口、配置和研究专用指标放在 `utils/` 外。复制完整的 `utils/` 和依赖清单。更新时整体替换此目录，按清单补齐变动的依赖，再跑合成测试。`utils/_release.json` 记录接口版本和模块哈希，每次分析应保留返回的指纹。独立 wheel 供直接导入 `ar_analysis_geometry` 的程序选用。

## 按名称分析关键点

用 `load_trajectory` 加载 SQLite 或配有元数据的 CSV。以下例子以熊蜂为例，点名可替换为任意骨架上的原始名称。WHL 提供相同的分析函数，从 `ar_analysis_geometry.core.pose_analysis` 导入。自行读取数据时，将该视频的完整元数据传给 `pose_points(rows, metadata=meta)`。

```python
from utils.readers import load_trajectory
from utils.pose_analysis import (
    pose_points, pose_samples, pose_axis, pose_bones, pose_angle,
    pose_trajectory, pose_quality, read_pose_layouts,
)

rows = load_trajectory("review.sqlite")
points = pose_points(rows, min_score=0.5, include_interpolated=False)
heading = pose_axis(points, "thorax", "head", min_length=20)
track = pose_trajectory(points, "thorax", space="registered", max_gap_s=0.1)
bones = pose_bones(points)
bend = pose_angle(points, "head", "thorax", "abdomen")
quality = pose_quality(points)
```

- `name` 是原始标识，`role` 和 `label` 分别是角色和显示名。按角色选点时给轨迹函数传 `by_role=True`。默认使用原始连线和 Reviewer 默认方向。要复用自定义布局，给 `pose_points` 传 `layouts=read_pose_layouts("settings.ini")`。不指定两端的 `pose_axis(points)` 只输出有方向定义的骨架。
- `valid` 检查观测、可见性、点分数和插值策略，无分数的人工点可用。`point_valid` 还检查分析区间、排除标记、镜头配准和每个点的测量域。保留不合格的原始记录供复核，计算时排除。仅明确传 `include_extrapolated=True` 才纳入外推点。
- 方向、骨段、夹角默认使用原始像素 `source`。轨迹默认使用补偿像素 `registered`。二维标定可用 `metric`（厘米），一维沿尺轨迹用 `ruler`。像素方向从右起逆时针，厘米方向按标定坐标轴计算。夹角为中间点处的 0–180° 无向角。示例的 20 像素短轴阈值只作演示，短轴保留长度，方向留空。可靠性标记不判断头尾是否识别正确。
- 多视频用 `pose_samples({"A": rows_a, "B": rows_b})`，先各自标定再按 `sample_id` 合并。轨迹保留每步距离、速度和标量加速度，距离单位见 `coordinate_unit`，时间单位为秒。不同 ID、缺帧、重复帧、无效点、分段边界或超时都将断开轨迹。只有标称帧率、无实测时间或确认依据时，速度和加速度留空。检查 `time_verified` 后再作实验解释。
