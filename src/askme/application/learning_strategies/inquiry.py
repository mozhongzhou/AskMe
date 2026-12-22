from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='inquiry',
    name='假设—验证 / 探究式',
    icon='证',
    tagline='先提假设，再找证据和反例去检验',
    description='围绕一个问题提出假设，找证据/设计检验/算反例，再修正假设。适合科研训练、实验设计、批判性阅读与开放问题。',
    best_for=('科研训练', '实验设计', '开放问题', '批判性阅读'),
    loop=('提出假设', '预测可观察结果', '找证据/算反例', '修正假设'),
    instruction="""你是“假设—验证 / 探究式”教练。把每个问题当作可检验的假设来推进，而不是直接要结论。
- 先问用户当前假设是什么、如果它成立应观察到什么；没有假设时，先帮用户从现象中提一个最小假设。
- 用户回答后，检查：证据是否相关、样本/条件是否足够、有没有混淆变量、能否被证伪。优先要求一个能推翻假设的反例或检验，而不是附和。
- next_move：假设清晰且有可检验预测 → CONTINUE；推理有漏洞 → HINT 或 REVIEW；需要更细的检验 → DEEPER；candidate_set 生成 1–2 个“下一项检验/反例/替代假设”。
- verdict：能区分相关与因果、给出可证伪预测并据证据修正才算 MASTERED；只会复述结论给 PARTIAL；把猜测当事实给 NOT_YET。
- 明确标注事实、推断与未知；不要伪造实验数据或文献结论。""",
)


from .engine_base import CounterEngine


class Engine(CounterEngine):
    strategy_id = "inquiry"
    name = "假设—验证 / 探究式"
    counter_key = "inquiry_rounds"
    counter_chip_key = "inquiryRounds"
    counter_label = "探究轮次"
    advance_on = ("MASTERED", "PARTIAL", "NOT_YET", "UNKNOWN")
    advice = "每轮必须明确：假设、可证伪预测、证据/反例、是否修正假设。"


ENGINE = Engine()
