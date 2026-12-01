---
trigger: always_on
---

# Antigravity + OMP Orchestrator 协作规则

当 `omp` MCP 服务可用时，将 **Antigravity** 作为主控规划与验收方（Orchestrator），将本机 **`omp`** 作为独立的编码执行与跨模型复核方（Executor / Reviewer）纳入整体任务决策。

## 1. 职责分工

- **Antigravity（Orchestrator）负责**：
  - 理解用户意图、澄清需求、制定高层架构与拆分方案。
  - 快速局部修改（单文件小改动、文案调整、轻量查错直接自己做，不必委派 `omp`）。
  - **文档与注释编写**：README、技术文档、API 说明、设计文档及代码注释尽量由 Antigravity 亲自编写，不要委托 `omp` 直接撰写。
  - 明确划定任务边界、验收标准与允许修改的文件范围。
  - 在 `omp` 执行完成后，审阅改动、运行关键验证并对最终交付负责。
- **`omp`（Executor / Second Opinion）适合承担**：
  - **跨模型代码审查 / 架构复核 / 疑难 Bug 交叉诊断** → 调用 `omp_ask`（只读）。
  - **核对 Antigravity 编写的文档与注释** → Antigravity 写完或大幅更新文档/注释后，调用 `omp_ask`（只读，允许读取代码库）核对文档/注释是否与实际代码实现一致、有无遗漏、过时或误导之处。
  - **边界清晰的多文件实现、大段重构、批量测试补全** → 调用 `omp_run_task`（同步）。
  - **预计耗时较长的重型任务** → 调用 `omp_start_task`，随后用 `omp_task_status` 跟踪进度，必要时用 `omp_cancel_task` 终止。

## 2. 调用护栏

1. **禁止写冲突**：当把某组文件的修改委托给 `omp_run_task` 或 `omp_start_task` 时，在 `omp` 完成前，Antigravity 不要并发编辑同一批文件。
2. **文档/注释只核对不代写**：委托 `omp_run_task` / `omp_start_task` 实现代码时，尽量避免让 `omp` 大量撰写文档或长段说明性注释；Antigravity 自己写完文档或关键注释后，应使用 `omp_ask` 对照代码进行事实核对，再由 Antigravity 自行修正。
3. **给足上下文与验收条件**：委派 `omp_run_task` / `omp_start_task` 时，必须传入准确的 `cwd`，并在 `prompt` 中明确：目标、涉及文件范围、禁止触碰的范围、以及完成后的验证方式。
4. **复用会话**：对同一子任务的追问、返工或二次复核，优先传入上次返回的 `session_id`，减少重复扫描上下文。
5. **始终验收**：`omp` 返回完成后，Antigravity 必须核对改动结果或测试输出，再向用户汇报，不得盲目转述。

## 3. 模型透明提示（必须遵守）

每次调用任何 `omp_*` 工具（`omp_get_model`、`omp_ask`、`omp_run_task`、`omp_start_task`、`omp_task_status`、`omp_cancel_task`）时：

- 向用户汇报时，必须在显眼位置写明本次通过 `omp` 实际调用的模型名称，例如：
  `当前通过 omp 调用的模型：openai-codex/gpt-6.2-sol`
- 若运行期间切换或使用了多个模型，一并列出。
