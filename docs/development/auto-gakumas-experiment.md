# auto-gakumas HIF 策略实验

实验分支接入 [tactfullotto/auto-gakumas 的固定提交 370758b](https://github.com/tactfullotto/auto-gakumas/tree/370758b72b42d962d90edbbbd83320bf68aba4d0)，比较它的 PPO + ISMCTS 出牌和规则拿卡评分。原 ONNX、MaaFramework 5.13.0、PrintWindow 与 EX 饮料策略继续使用。

## 当前范围

- HIF 本战，sense / logic；每场只参与**首个出牌决策**。后续出牌由 EX 接管。
- `observe` 记录两套选择，仍执行 EX；`apply` 可以采用实验策略选出的已识别候选。
- 拿卡接入上游候选评分；奖励刷新、跳过、商店等流程仍按 EX 执行。
- 必须提供当前牌组、P 道具、属性、回忆、改造和本战起始状态。识别或配置无法核对时，本次使用 EX。
- 实机手牌的自定义效果尚未自动映射；识别到自定义卡时，截图入口交回 EX。
- 没有 `config/policy_experiment.json`，或设置 `mode: "off"`，就不开启实验。

这一版已做真实模拟器和截图回放测试，尚未完成一整轮实机培育。离线模拟器的分数不能当成实机成绩。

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

上游仍有按偶像写死的拿卡权重，例如 #163 的记忆保护分；未来回合倍率也由模拟器生成。HIF 低属性、零体力及部分状态会触发上游修正，截图入口会核对模型实际状态。这些差异需要随实机记录继续验证，当前分支不据此宣称全程优于 EX。
