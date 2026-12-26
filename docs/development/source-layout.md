# EX 培育源码组织

维护 EX 自己的实现，只参考上游按职责划分的方式。目录整理不同时引入上游策略、识别阈值或点击逻辑。

```text
agent/custom/
├─ action/produce.py       培育动作导出入口，保持框架注册与旧类名可用
├─ reco/                  自定义识别入口，包括 HIF
├─ hif.py                 HIF 共用页面识别、布局与日程辅助函数
├─ hif_selection_route.py HIF 选拔日期、体力、授业与行动入口
├─ hif_deck.py            选拔日程、选牌、换牌和删牌规则，供 Lab 共用
├─ hif_exam.py            三色审查线、选课、考试分色奖励和星数，供 Lab 共用
├─ hif_review.py          选拔属性、加成、审查顺序、徽章读数及选课日志
├─ hif_cards.json         牌的基础效果与限次属性，由 tools/export_hif_card_traits.py 导出
├─ hif_build.py           从任务设置、候选行与持牌页组装选拔决策
├─ produce/
│  ├─ events.py           初、NIA 事件基类和剧本差异
│  ├─ options.py          工作、三选项、试镜及 HIF 属性/外出选项
│  ├─ drink_opening.py    独立刷小饮料开局任务、进课和退局确认
│  ├─ opening_items.py    获取提示及持有 P 道具列表的连续页校验
│  ├─ opening_items.json  P 道具名称，由 tools/export_opening_items.py 导出
│  ├─ battle.py           初、NIA、HIF 共用出牌策略
│  ├─ rewards.py          奖励选牌、HIF 换牌目标和原牌选择
│  ├─ shop.py             商店、删牌、HIF 幕间购物及商店进出
│  ├─ shop_customization.py 轮间商店自定义交易，复用商店状态和刷新确认
│  ├─ lifecycle.py        开始初始化、预算重置、断线和失败恢复
│  ├─ shared.py           共用名单读取、诊断、断线检查和奖励预算
│  └─ memory/
│     ├─ actions.py       回忆识别/动作注册入口
│     ├─ modes.py         模式、会话、目标及回忆读取
│     ├─ flow.py          常规回忆选择与再生成流程
│     ├─ farming.py       定向收集、筛选和进度保存
│     ├─ diamond.py       钻石词条识别
│     └─ memory_badges.npz 原有回忆标记素材
└─ card_visual.py 等       各场景共用的卡牌、饮料、牌组及几何识别
```

## 放置规则

- 同一种职责集中维护。初、NIA、HIF 的相同算法只保留一份；剧本差异通过配置、类属性、子类或已存在的 HIF 对应类表达。
- `action/produce.py` 只负责导出，不重新积累业务逻辑。新增动作放入对应职责模块，框架注册名保持唯一。
- 页面识别辅助函数复用 `hif.py`、`card_visual.py`、`deck_scan.py` 等既有模块，不为一个小选项再建一套相似识别代码。
- 培育可滚动列表的拖动与终点停留共用 `custom/scroll.py`；各场景保留自己的坐标、步长、翻页重叠及稳定识别。横向翻页、金额滑块等特殊输入不混入列表手势。
- 跨职责确实互相调用时，仅在调用方法内导入所需类，避免循环导入；不使用动态执行、全局命名空间注入或复制类解决依赖。
- 回忆内部实现和素材集中在 `produce/memory/`。移动文件时必须核对基于 `__file__` 的路径，个人配置和进度仍指向运行目录原有的 `config/`。
- 流程 JSON 继续按初、NIA、HIF 分开，共用节点留在 `ProduceUtils.json`；任务配置继续使用现有选项树。
- 自定义页面读取与次数判断集中在 `customization.py`，正常购买和中断恢复共用；UI/运行时共用 `assets/data/card_customizations.json`，由 `tools/import_card_customizations.py` 导入。牌库框、卡图身份和停止滚动判断复用现有模块，选项内容不塞入商店主循环。

## 本次整理的边界

从 `8765035` 的 EX 实现直接移动代码，未合入作者新版业务实现。`hif_schedule.py` 合并入 `hif.py`，原 6363 行的动作文件改为导出入口。识别参数、回合限制、再动/稀有度、限一、名单、饮料、购物和回忆策略保持原实现。

校验包含原有回归测试、112 个定义及常量的语法树对比、注册导出和共享状态检查，以及真实 Agent 通信检查。语法树对比仅归一化导入、共享模块引用和移动文件所需的路径层级；不忽略判断、数值、点击、等待或返回值。
