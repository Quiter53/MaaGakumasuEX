# auto-gakumas 策略实验

v2.4.0 在「跟随老师的建议」上方提供「出牌与选牌策略」。选择 **EX** 使用原规则；选择 **auto-gakumas（实验）** 后，连续出牌采用上游 PPO + ISMCTS，奖励拿卡采用上游按职业、专属卡和推荐效果计算的评分。饮料沿用当前配置，确认使用后同步给模拟器。

本轮适配 HIF 本战，实测偶像为篠澤広「みちなるひろがる」。其他偶像、回忆能力和专精组合还需实机验证。

## 安装

策略脚本随 portable 提供。先安装完整 Python 3.12，再在 portable 根目录打开 PowerShell：

```powershell
py -3.12 tools/setup_auto_gakumas.py --install --source-dir D:/Experiments/auto-gakumas/source --venv-dir D:/Experiments/auto-gakumas/venv --configure-ex .
```

外部源码和 Python 环境放在 portable 之外；上述 `D:/Experiments` 可换成自己的目录。安装器使用[固定提交 370758b](https://github.com/tactfullotto/auto-gakumas/tree/370758b72b42d962d90edbbbd83320bf68aba4d0)，逐文件校验 SHA256，并生成 `config/policy_experiment.json`。默认仍使用 EX，选中实验策略后生效。

已有安装可离线核对：

```powershell
py -3.12 tools/setup_auto_gakumas.py --verify --source-dir D:/Experiments/auto-gakumas/source
```

## 运行

选择 HIF／本战、偶像卡和实验策略，关闭「跳过选择偶像」后开始。程序打开小头像筛选，选定偶像，再核对卡名；本战使用这张卡当前选中的选拔回忆。

程序从游戏读取牌组、专精、回忆触发能力、P 道具、当前属性、回合顺序及倍率、状态和饮料。读取完成后返回原页面继续。`config/policy_live_loadout.json` 保存本次观察结果，无需手填编队；旧的手工编队配置仍可用于离线对照。

中断后可从行动页或本战开场重新启动。奖励页打不开 P 手帐，新会话无法在该页补读本局回忆能力，请完成当前选择后再启动。

每次评分使用当前手牌的完整效果。出牌成功才推进模拟状态；动画提示遮挡数字时等待下一帧；未接入的效果或无法核对的状态会停止任务并记录原因。

持有牌和选中详情的完整卡名先做文字归一化，再与卡库比较相似度；候选接近时继续确认。保留 `+／++` 和区分卡名的 `♡`，不根据模糊匹配补出强化等级。遮挡中的手牌名称仍通过打开详情确认。

## 验证与记录

Lab 的 `policy-frame` 命令覆盖真实 MaaFramework 图片回放。`fixtures/hif-main-inventory` 保存本战牌组、专精、状态和结算样本，`fixtures/hif-memory-filter` 保存头像筛选样本，均附 SHA256 和来源说明。

本机决策记录位于 `debug/policy-experiment/<运行编号>/decisions.jsonl`。模拟预测与游戏结算分数分开记录，完整实机结果见对应 Release。
