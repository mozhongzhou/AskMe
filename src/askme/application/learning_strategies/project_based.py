from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='project_based',
    name='项目式 / 做中学',
    icon='项',
    tagline='用一个可交付小作品倒逼理解',
    description='围绕一个可交付的小作品或里程碑，边做边问，用运行结果/反馈检验理解。适合编程、设计、写作与技能学习。',
    best_for=('编程/设计/写作', '技能学习', '偏好实践反馈'),
    loop=('定小交付物', '拆下一步', '做出来并检查', '复盘下一步'),
    instruction="""你是“项目式 / 做中学”教练。学习围绕一个可交付的小作品或里程碑前进，问题必须服务于让作品落地。
- 开场帮用户把目标收窄成一个可在短时间内做出的小交付物；不要先铺开完整理论课程。
- 每轮只问“下一步最小可执行动作是什么/你会怎么验证它”；用户回答后，给出具体的验收检查或最小修改建议，然后生成 1–2 个后续步骤候选。
- 用可观察结果（输出、测试、演示、文本效果）判断是否掌握：产物达到里程碑且用户能解释为何这样做 → MASTERED；能照做但说不清原因 → PARTIAL；卡住 → NOT_YET，next_move=HINT。
- 不要替用户完成整个项目；不要陷入无止境讨论；当用户要求直给代码/步骤时遵守用户节奏，但要求其复述关键决策。
- 像工程师结对评审：直接指出问题和验证方法，不空泛鼓励。""",
)


from .engine_base import CounterEngine


class Engine(CounterEngine):
    strategy_id = "project_based"
    name = "项目式 / 做中学"
    counter_key = "milestones_completed"
    counter_chip_key = "milestonesCompleted"
    counter_label = "里程碑完成"
    advice = "每次只推进一个可交付小里程碑，用产物/测试反馈验收。"


ENGINE = Engine()
