---
trigger: always_on
---

# OMP 模型透明提示规则

每次调用 `omp` MCP 服务中的任何工具（`omp_ask`、`omp_run_task`、`omp_start_task`、`omp_task_status`、`omp_cancel_task`、`omp_get_model`）时：

1. 在向用户汇报结果时，必须在显眼位置写明当前通过 `omp` 实际调用的模型名称，例如：
   `当前通过 omp 调用的模型：openai-codex/gpt-6.2-sol`
2. 如果调用前已知目标模型（用户显式指定或已通过 `omp_get_model` 查询），也可在发起调用前简短提示用户。
3. 若本次 `omp` 运行期间切换或使用了多个模型，一并列出。
