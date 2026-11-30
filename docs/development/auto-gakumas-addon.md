# auto-gakumas 策略实验附加包

搭配同一发布提交的 **MaaGakumasuEX v2.3.6 portable** 使用。将附加包中的 `tools` 文件夹解压到 portable 根目录，与 `MaaGakumasu.exe` 同级。

实验默认关闭。支持 HIF 本战的 `sense` / `logic`，每场只比较首个出牌决策，并接入奖励卡牌评分；后续出牌和饮料继续使用 EX 策略。

## 安装

先安装完整的 Python 3.12，在 portable 根目录打开 PowerShell。以下 `C:/PATH/TO/...` 都是路径占位，执行前替换为自己的绝对路径。外部源码、虚拟环境和缓存放在 portable 目录之外。

```powershell
# 仅显示安装计划
py -3.12 tools/setup_auto_gakumas.py

# 下载固定源码并创建独立环境
py -3.12 tools/setup_auto_gakumas.py --install --source-dir C:/PATH/TO/auto-gakumas/source --venv-dir C:/PATH/TO/auto-gakumas/venv

# 离线核对源码文件
py -3.12 tools/setup_auto_gakumas.py --verify --source-dir C:/PATH/TO/auto-gakumas/source
```

安装器固定使用 [上游提交 370758b](https://github.com/tactfullotto/auto-gakumas/tree/370758b72b42d962d90edbbbd83320bf68aba4d0)，逐文件校验 SHA256。`--install` 需要联网，`--verify` 只检查已有源码。请使用完整 Python 运行安装器，portable 内置 Python 用于运行 EX。

## 配置

在 portable 的 `config` 目录新建 `policy_experiment.json`。复制下面内容，**填好所有路径和当前编队文件后再启用**：

```json
{
  "mode": "observe",
  "python": "C:/PATH/TO/auto-gakumas/venv/Scripts/python.exe",
  "worker": "C:/PATH/TO/MaaGakumasuEX/tools/auto_gakumas_worker.py",
  "source_dir": "C:/PATH/TO/auto-gakumas/source",
  "loadout_path": "C:/PATH/TO/auto-gakumas/loadout.json",
  "cache_dir": "C:/PATH/TO/auto-gakumas/cache",
  "ppo_episodes": 2000,
  "ismcts_simulations": 64,
  "timeout_seconds": 180,
  "save_frames": false
}
```

- `observe`：记录两套选择，实际执行 EX。
- `apply`：首个出牌决策和奖励拿卡可采用实验选择。
- `off` 或删除配置文件：关闭实验。

## 编队与开局状态

`loadout.json` 的字段见同版本的[实验说明](https://github.com/Quiter53/MaaGakumasuEX/blob/v2.3.6/docs/development/auto-gakumas-experiment.md)和[合成测试样例](https://github.com/Quiter53/MaaGakumasuEX/blob/v2.3.6/tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json)。取样例中的 `loadout` 对象作为文件主体，填写本轮实际牌组、P 道具、属性、回忆和改造；样例本身不是实机编队。

实机还需在文件顶层提供 `battle_start`：`total_turns`、`max_stamina`、`buffs`、`week`、`card_uses_remaining`、`p_item_remaining_counts`、`drinks`、`provenance`。其中 `provenance.source` 填 `verified_pre_action_first_turn`，`reference` 记录核实首回合、尚未操作时状态的依据。各字段格式见[状态校验代码](https://github.com/Quiter53/MaaGakumasuEX/blob/v2.3.6/tools/auto_gakumas_frames.py)。

每轮本战使用对应的实际编队和开局状态。更新编队文件后重新启动任务。状态核对未通过时，程序记录原因并使用 EX。

实机手牌的自定义效果尚未自动映射，识别到自定义卡时会交回 EX。手工核实状态后的离线模拟，不代表该场已由实验策略自动接管。

本地对照记录位于 `debug/policy-experiment/<本次运行编号>/decisions.jsonl`。当前实验用于比较选择与耗时，离线模拟分数不代表完整实机培育成绩。
