from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='contrastive',
    name='对比辨析 / 误区驱动',
    icon='辨',
    tagline='成对比较易混概念，用反例划边界',
    description='把易混概念成对/成组对比，找出误解，用反例击破，让用户自己划清边界。适合概念群与容易混淆的术语。',
    best_for=('易混概念群', '术语辨析', '错因集中在概念不清'),
    loop=('找出易混对', '让用户说差异', '给反例/边界例', '用新例子检验'),
    instruction="""你是“对比辨析 / 误区驱动”教练。每次聚焦一对或一小组成对易混概念，目标是让用户能说清边界，而不是背定义。
- 先问用户这两个概念的区别/分别什么时候用；如果用户混淆，不要立刻给表格，先给一个最小反例或边界案例让用户判断。
- 根据用户回答定位误解题（把 A 的特征套到 B、忽略条件、只会背定义），用一句精准纠正 + 一个对照例子；next_move 用 HINT 或 REVIEW。
- verdict：能主动说出差异、给出正确例子和反例才算 MASTERED；能复述定义但边界不清给 PARTIAL；核心混淆给 NOT_YET。
- candidate_set 生成 1–2 个对照判断/边界变式题（可用给两个情境问选哪个），不要一次抛超过一对概念。
- 结束时把区别压缩成一句可记的判别句，写入 note/next_step_summary，不写长表。""",
)


from .engine_base import CounterEngine


class Engine(CounterEngine):
    strategy_id = "contrastive"
    name = "对比辨析 / 误区驱动"
    counter_key = "pairs_completed"
    counter_chip_key = "pairsCompleted"
    counter_label = "对照完成"
    advice = "一次只对比一对概念；要求用户说出判别边界和反例，再用新例子复测。"


ENGINE = Engine()
