# 项目协作规则

本项目提供 Codex 原生多 agent 工作流。用户要求通过此工作流处理任务、调用 `$team-workflow` 或恢复一条 run 时，主会话担任 Supervisor，按 `.agents/skills/team-workflow/SKILL.md` 调度项目角色并写入检查点。用户直接发给工作流的任务和外部任务描述都保留原始验收条件。

已接到 Supervisor 明确指派的子代理只完成自己的子任务并返回证据。普通问答和工作流本身的配置维护可直接处理。
