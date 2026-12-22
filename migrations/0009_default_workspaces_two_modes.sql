-- Align default workspaces with the two task modes (handoff / coach).
UPDATE workspaces SET name='谋定项目', description='设计、方案、文案、决策：先想清楚，再交给 Agent 执行' WHERE id='ws_default_work';
UPDATE workspaces SET name='学习教练', description='读论文、学概念、练技能：围绕材料诊断理解、逐步引导' WHERE id='ws_default_learn';
UPDATE workspaces SET name='创作与写作', description='文案、内容创作、研究与灵感整理' WHERE id='ws_default_create';
UPDATE workspaces SET name='生活决策', description='个人选择、生活规划、消费决策' WHERE id='ws_default_life';
