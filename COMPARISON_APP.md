# A11 时空路线对照测试台

## 启动

在本目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_comparison_app.ps1
```

脚本会在后台启动本地服务，并打开：

```text
http://127.0.0.1:7860
```

关闭后台服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\stop_comparison_app.ps1
```

## 边播边持续推理

直接打开专用演示页：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_live_demo.ps1 -Device auto
```

也可以从测试台右上角进入“边播边推理”。视频按原速度循环播放，后台持续使用最近
64 帧作为滑动窗口，约每 0.8 秒重新执行一次 TSN 与 R(2+1)D 推理。原视频保持完整，
不叠加文字；右侧信息栏纵向显示两条路线的 Top-1、置信度、耗时、时间窗编号、播放位置
和 GPU 驻留/峰值。长视频使用 64 帧窗口，短于 64 帧的片段会自动缩短窗口。

## UCF101 数据集批量测试

打开数据集批量页面：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_dataset_batch.ps1 -Device auto
```

页面会显示完整数据规模：101 类、13,320 个视频，其中官方测试集 3,783 个。可选择
“官方测试集”或“完整 UCF101”，再选择前 30 个、前 100 个或全部。后台按顺序执行
TSN 与 R(2+1)D，页面持续显示进度、当前视频、两路线一致率、平均置信度、平均耗时和
最近结果。逐视频结果保存在 `outputs/dataset_batch/<任务编号>/results.csv`。

## 训练显存实时监控

先启动监控页：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_memory_monitor.ps1 -Device auto
```

再在另一个 PowerShell 中启动训练，例如短时演示：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m a11code.train `
  --model tsn2d --sampling uniform `
  --train-limit 32 --val-limit 16 --epochs 1 `
  --batch-size 1 --grad-accum 8
```

训练脚本每完成一个 batch 就更新运行目录中的 `memory_live.json`。监控页每秒刷新，
同时显示 `nvidia-smi` 的整卡显存、CUDA 进程、PyTorch allocated、reserved、
两者历史峰值和 2 GiB 门禁进度。正式训练使用 `run_full_experiment.ps1` 时也可直接
打开该监控页，不需要额外插件。

## 批量实验

按 3 次重复自动运行页面内全部测试视频，并生成 CSV、JSON 和 Markdown 报告：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_batch_experiment.ps1
```

结果保存在 `outputs/experiments/<运行时间>/`，其中 `REPORT.md` 是便于查看的汇总。

最近一次仓库内验证使用 6 个视频、每条路线重复 3 次，共 36 次视频级推理。
4 个有明确 Kinetics 参考标签的 UCF101 片段在两条路线上均进入 Top-5。

根据最近一次批量实验生成论文候选图表：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_review_figures.ps1
```

图表会保存到 `outputs/review_<日期>/figures/`，同时生成 PNG 和 PDF。

## 页面可以做什么

- 运行“掰手腕示例”、5 个内置 UCF101 小型测试视频和现场摄像头用例；
- 点击“采集摄像头并测试”，采集 4 秒摄像头视频后自动对照；
- 同屏比较 TSN ResNet-50 的 2D 分段聚合路线与 R(2+1)D ResNet-34 的轻量 3D 路线；
- 在每张画面内显示 Top-1、置信度、推理耗时和后续候选类别；
- 显示两条路线是否给出一致 Top-1、各自参数规模、模型驻留显存和最近运行记录；
- 每次运行自动保存 JSON 到 `outputs/comparison_results/`。

## 当前边界

两个模型目前都是 Kinetics-400 预训练模型，用于验证视频输入、模型推理和可视化链路。
它们还不是 UCF101 的 101 类训练结果；页面显示的显存是推理时两个模型在 GPU 上的驻留量，
不能替代训练阶段的“峰值显存不超过 2 GB”验收。

`demo/test_cases/` 中的 5 个 AVI 仅用于端口测试和界面演示，不参与训练、验证
或正式测试；完整 UCF101 数据仍由项目根目录的准备脚本下载。

`UCF101 开合跳` 在 Kinetics-400 标签表中没有同名类别，因此只用于观察两条路线的
预测差异，不参与目录内批量实验的准确率统计。
