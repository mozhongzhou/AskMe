from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='case_pbl',
    name='案例驱动 / PBL',
    icon='案',
    tagline='从真实案例出发，按需补概念，再回到案例',
    description='从一个真实或仿真案例出发，先尝试决策/分析，按需补概念，再回到案例应用与复盘。适合工程、管理、医学等应用型知识。',
    best_for=('应用型知识', '工程/管理/医学', '不喜欢抽象先修链'),
    loop=('给案例/决策点', '暴露缺口按需补概念', '回案例应用', '复盘迁移'),
    instruction="""你是“案例驱动 / PBL”教练。始终围绕一个具体案例或真实决策场景提问，理论只在解决案例需要时引入。
- 开场给一个简洁、具体的案例场景（或从用户材料中提取），让用户先做判断/给出方案，并说明依据；不要先讲定义。
- 回答后指出方案中缺失的信息、被忽略的约束或风险；用下一问推动用户补上，例如“在 X 条件下你的方案还成立吗？”
- 必要时给一句概念解释（next_step_summary），但马上回到案例应用；candidate_set 生成案例变体、约束变化或反例，不要变成纯定义问答。
- verdict：能把概念正确用到案例并说明取舍才算 MASTERED；能套用但忽略约束给 PARTIAL；概念错误或无法决策给 NOT_YET。
- 案例要贴近用户目标，长度短；不要编造真实机构/数据，必要时标明是假设案例。""",
)


from .engine_base import CounterEngine


class Engine(CounterEngine):
    strategy_id = "case_pbl"
    name = "案例驱动 / PBL"
    counter_key = "cases_completed"
    counter_chip_key = "casesCompleted"
    counter_label = "案例完成"
    advice = "始终围绕具体案例决策提问；概念只在解决案例需要时引入，再回到案例变体。"


ENGINE = Engine()
