# Codex 多 Agent 工作流

在 Codex 桌面应用打开此仓库，新建项目会话并输入：

> $team-workflow 分析项目中有哪些角色，运行 Git 命令核对当前分支，给出使用高推理强度的角色。请分别使用 Research、Execution、Analysis，并独立验证结论。

也可以把示例换成真实需求，例如“实现 CSV 导出，覆盖中文、逗号和空表三种情况”。说明“最后由我确认”即可要求交付前暂停。适合这个项目的运行环境是能调用这些模型和子代理的 Codex，以及能运行 `python` 的 Python 3.11+。检查点只使用 Python 标准库。在新位置首次打开仓库时，按 Codex 的项目设置加载本地配置。

## 协作流程

第一次用工作流开发完整产品，可以跟着[大型项目开发示例：多校区设备预约平台](docs/large-project-example.md)从立项走到上线交接。示例包含六个可复制的里程碑任务，以及人工签收、返工和中断恢复的具体做法。

```mermaid
flowchart TD
  U[用户或外部任务] --> R[Router 分类与复杂度] --> S[Supervisor 规划与调度]
  S <--> C[(任务状态与检查点)]
  S --> W1[Research]
  S --> W2[Execution]
  S --> W3[Analysis]
  W1 --> A[Aggregator 汇总]
  W2 --> A
  W3 --> A
  A --> V[Verifier 独立验证]
  V -->|验证失败 · 定向返工| S
  V -->|通过且需要人工决策| H[Human Review]
  H -->|要求修改| S
  H -->|同意交付| G[版本文档与本地 Git 提交]
  V -->|通过且无需人工评审| G
  G --> D[最终交付]
```

Supervisor 按任务选择需要的 worker。可独立查证的问题并行处理，有依赖的步骤等待上游证据。Verifier 可以只退回一个角色，也可以只要求重做汇总。通过验证前不能交付；两轮修复仍未通过时，保留证据并报告阻塞。

## 本地版本归档

验收完成后，Execution 在目标项目的版本文档中追加变更说明、影响、实际验收结果和 run ID，并将条目与本次改动一起提交到本地 Git。项目已有的版本编号和文档格式优先，本项目使用 [CHANGELOG.md](CHANGELOG.md)。最终交付附上提交哈希和文档路径。原任务明确要求只读、禁止提交或仅在对话中交付时，检查点记录跳过原因。

可用 `git show <提交哈希>` 查看当次文档和完整变更，用 `git log --fixed-strings --grep="Workflow-Run: <ID>"` 按运行查找提交。如果提交后、登记前中断，恢复同一个 run 会复用已核实的提交。归档失败时，`show <ID>` 的下一步仍为 `release`。升级前已交付的历史记录可照常查看，尚未交付的运行在验收后进入归档。

## 模型分配

| 角色 | 模型 | 推理强度 | 负责的决定 |
| --- | --- | --- | --- |
| Router | gpt-6.2-sol | low | 分类、判断复杂度和依赖 |
| Supervisor（主会话） | gpt-6.2-astra | high | 拆分任务、选人、确定验收条件、调度返工 |
| Research | gpt-6.2-sol | medium | 在仓库、知识库或官方文档中查证 |
| Execution | gpt-6.2-sol | high | 执行工具、修改实现、运行测试 |
| Analysis | gpt-6.2-astra | high | 分析方案、边界条件与反例 |
| Aggregator | gpt-6.2-sol | medium | 对齐结论和出处，标出证据冲突 |
| Verifier | gpt-6.2-astra | high | 逐项复核证据，判定通过或定向重试 |

主会话默认模型和三路并发上限在 [.codex/config.toml](.codex/config.toml)。六个子代理各有独立的[角色定义](.codex/agents)。本机桌面版的模型目录包含以上两种模型；单独安装的旧版命令行客户端可能使用不同的模型目录。

## 检查点、记忆与追踪

每次运行有独立的 run ID。主会话用[检查点工具](scripts/checkpoint.py)把任务原文、验收条件、各角色的有效结果和带时间戳的阶段事件写入本机 `.workflow/runs/<ID>.sqlite3`。一次成功的状态转换与对应事件一起提交。运行记录已被 Git 忽略。

- **查看进度**。在仓库根目录运行 `python scripts/checkpoint.py show <ID>`。其中 `next_stage` 是下一步，`results` 是可复用的工作结果，`events` 保留包括返工前结果在内的阶段历史。
- **恢复或评审**。在同一工作区的新会话输入 `$team-workflow 恢复 <ID>`。如果上一阶段在等你评审，可以附“同意交付”或具体修改意见。恢复依赖本机检查点文件和实际工作产物。
- **外部任务**。将工单正文作为工作流输入；如果当前会话已有获授权的 GitHub 等 MCP 工具，也可以指定要读取的工单。外部系统的自动监听和推送需要另行接入。
- **工具与权限**。各角色沿用当前会话可用的技能和已授权 MCP 接口。项目协议约定 Execution 负责业务写入，权限隔离由 Codex 的宿主沙箱、审批设置及连接器授权实施。检查点只记录阶段级证据。

完整的调度顺序、返工规则及阶段数据格式见[项目工作流技能](.agents/skills/team-workflow/SKILL.md)。
