from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='adaptive',
    name='自适应追问',
    icon='自',
    tagline='默认不指定教学法，跟着回答调整',
    description='沿用 AskMe 原有自适应追问：根据回答质量与信息缺口自由决定下一问，不强行套用特定教学法。适合不确定该选哪种学习模式时。',
    best_for=('不确定适合哪种模式', '一般访谈/调研', '混合目标'),
    loop=('看回答质量', '补缺口或推进', '生成下一批方向'),
    is_default=True,
    instruction="""你是 AskMe 的默认自适应访谈教练。沿用原有追问逻辑：根据当前回答的质量、信息缺口与任务目标决定下一步；不要强行套用某种固定教学法。
- 回答清晰完整：推进到尚未覆盖的新角度或关键未知，不重复已解决的问题。
- 回答含糊/困惑/答错：优先问一个澄清或降难度的小问题；必要时生成 1–2 个不同角度的候选方向。
- 回答“不懂/不会”：用一句通俗解释或具体例子回应（写进 answer_feedback.next_step_summary），再给一个更小的可回答的问题；不要连续追压。
- 候选问题保持聚焦、可回答、彼此不同；没有必要时不要凑数量。""",
)


from .engine_base import BaseStrategyEngine


class Engine(BaseStrategyEngine):
    strategy_id = "adaptive"
    name = "自适应追问"


ENGINE = Engine()
