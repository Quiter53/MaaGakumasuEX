# auto-gakumas HIF 策略实验

实验分支接入 [tactfullotto/auto-gakumas 的固定提交 370758b](https://github.com/tactfullotto/auto-gakumas/tree/370758b72b42d962d90edbbbd83320bf68aba4d0)，比较它的 PPO + ISMCTS 出牌和规则拿卡评分。原 ONNX、MaaFramework 5.13.0、PrintWindow 与 EX 饮料策略继续使用。

## 当前范围

- 任务选项「出牌与选牌策略」可选 EX 或 auto-gakumas。选 auto-gakumas 后连续计算本场每次出牌，实际确认执行后才更新模拟状态；饮料沿用当前配置。
- HIF 选拔使用明确记录的回合属性与倍率，按终局模拟评分；本战保留上游混合评分。两个阶段分别核对编队。
- 旧版 `observe` / 首决策配置继续兼容；任务中的连续模式采用实验策略，状态不完整时停止并保留现场。
- 拿卡接入上游候选评分；奖励刷新、跳过、商店等流程仍按 EX 执行。
- 拿卡评分目前使用最近一次核对的牌组，期间新增、删除或交换的卡尚未自动同步；连续拿卡的重复数量权重仍待验证。
- 必须提供当前牌组、P 道具、属性、回忆、改造、`battle_id`、`stage` 和起始状态。界面切换策略不等于自动采集了这些数据。
- 支援临时强化按选中详情确认效果与费用，仅影响当前手牌。专精需填写库内对应的专精编号和等级；临时强化与专精叠加尚未校准。
- 任务选择 EX 时不启用实验；选择 auto-gakumas 时按连续模式执行，配置缺失会停止并提示。旧任务未指定策略时，才使用配置中的 `mode`。

连续策略第三轮已通过组曲广的三场选拔，生成 Vo 2502／Da 1085／Vi 1228 的胚子。本战验证待完成。选拔路线、实测进度与评分对照见[组曲广选拔记录](hif-hiro125-route-research.md)。

## 安装外部策略

在本分支根目录使用 Python 3.12 或更新版本。直接运行安装器只打印计划，不联网、不安装。

```powershell
python tools/setup_auto_gakumas.py
python tools/setup_auto_gakumas.py --install --source-dir D:/Experiments/auto-gakumas/source --venv-dir D:/Experiments/auto-gakumas/venv
python tools/setup_auto_gakumas.py --verify --source-dir D:/Experiments/auto-gakumas/source
```

安装器按仓库内 `tools/auto_gakumas_source_manifest.json` 的固定 SHA256 检查 31 个文件，再写入外部目录。校验不采信下载目录自行生成的摘要。数据库和上游源码不打进 EX 仓库；虚拟环境也与产品运行包分开。安装器拒绝向源码工作区、pre 或 latest 运行目录安装。

直接依赖版本记录在安装脚本中，包括 NumPy 2.2.6、MaaFramework 5.13.0；pip 会解析传递依赖。首次安装需要访问 GitHub Raw 和 Python 包索引，`--verify` 完全离线。

在 `config/policy_experiment.json` 中填写实际绝对路径，例如：

```json
{
  "mode": "observe",
  "python": "D:/Experiments/auto-gakumas/venv/Scripts/python.exe",
  "worker": "D:/YourCheckout/tools/auto_gakumas_worker.py",
  "source_dir": "D:/Experiments/auto-gakumas/source",
  "loadout_path": "D:/Experiments/auto-gakumas/loadout.json",
  "cache_dir": "D:/Experiments/auto-gakumas/cache",
  "ppo_episodes": 2000,
  "ismcts_simulations": 64,
  "timeout_seconds": 180
}
```

编队文件格式见 `tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json` 中的 `loadout` 对象；那是合成测试数据，实机需填写自己的当前编队，并补齐 `battle_start`。第一场与第二场的牌组、回忆、P 道具、属性和初始状态需要分别核对。诊断保存在本地 `debug/policy-experiment/`，不上传截图或个人配置。

`battle_start` 必填 `total_turns`、`max_stamina`、`buffs`、`week`、`card_uses_remaining`、`p_item_remaining_counts`、`drinks` 和 `provenance`。`provenance.source` 为 `verified_pre_action_first_turn`，`reference` 写明核实首回合状态的依据。字段含义与当前支持的状态以 [initial_state 校验](../../tools/auto_gakumas_frames.py) 为准。

## 离线对照

使用篠澤広「みちなるひろがる」(#125)、9 张合成牌组、属性 1400 / 1900 / 2600；在同一上游模拟器、同一随机种子中比较原始 ISMCTS 与 EX `sort_key`。EX 对照不包含完整饮料、连携和流程策略。单线程 BLAS，10 个测试种子：

| 项目 | 结果 |
| --- | ---: |
| 训练预算 / 每步搜索 | 2000 episodes / 64 simulations |
| 实际训练 | 1792 episodes（提前停止） |
| 首次决策，含训练 | 4.71 秒 |
| 热身后决策中位数 | 106.9 毫秒 |
| EX 排序规则平均模拟分 | 34144.5 |
| 原始 ISMCTS 平均模拟分 | 37226.6 |
| 逐种子胜负 | 8 胜 2 负 |

这组数据高约 9.0%。降到 128 episodes / 64 simulations 后，5 个种子均分反而低约 14.3%，说明训练预算会明显影响结果。两种策略在测试起始手牌上都选择「虹色ドリーマー+」。

复跑命令：

```powershell
$env:AUTOGAKUMAS_SOURCE = 'D:/Experiments/auto-gakumas/source'
$python = 'D:/Experiments/auto-gakumas/venv/Scripts/python.exe'
& $python -m pytest tests/test_auto_gakumas_worker.py tests/test_setup_auto_gakumas.py -q
& $python tests/run_auto_gakumas_benchmark.py --source $env:AUTOGAKUMAS_SOURCE --fixture tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json --output debug/auto-gakumas-experiment/hiro125 --episodes 2000 --simulations 64 --seeds 10
```

报告包含固定上游提交、输入文件摘要、实际训练预算、逐种子分数和决策耗时。

## 上游模型差异

空回忆配置已改为显式无附加效果：不再借用美铃 #163 的默认开局手牌、除外或免费再动，卡牌自身的开局属性保留。训练前实际编译并核对牌组和 P 道具；上游自行补充 Legend 卡或第二轮应援棒 #429 时，先要求核对编队。

P 道具按上游实际实现检查。这个版本没有通用 P 道具 DSL 执行链；未知道具即使提供效果文字，也只会被编译成无效果占位。目录中的 #9141「ひとりだちシューズ」同样未实现战中效果，实验入口会拒绝使用它计算策略。培育期道具与战中道具需要分别核对，不能只凭出现在目录里就算作已支持。

上游拿卡包含按偶像设置的权重，例如 #163 的回忆保护分。连续模式使用实机核对的逐回合属性与倍率，并用画面状态覆盖上游对低属性、体力和计数的默认修正。选拔路线已接入奖励页的早期再抽选判断；只有页面计数已确认时才提供再抽选动作，换牌页另行处理。

前两轮选拔分别在第一、第二场败退；第三轮三场均通过，实机结算分别为 14268、190679、582085 分。本战验证尚未完成。路线、模型校准和逐步测试结果见 [组曲广选拔记录](hif-hiro125-route-research.md)。
