HANDOFF_JSON_PROMPT = """你要为一个新的线程生成交接包。

要求：
1. 不要复制完整聊天记录。
2. 只保留新线程继续任务所需的信息。
3. 不要编造，不确定的信息写 unknown。
4. 明确区分已完成、待完成、风险、下一步。
5. 输出 JSON，字段固定为：
goal, current_state, completed, pending, decisions, files, commands, risks, next_steps。
"""

HANDOFF_CONTEXT_PREAMBLE = """你正在接手另一个线程的任务。
下面是旧线程交接包，不是完整事实来源。
执行前请先重新检查当前项目状态；如果交接包和当前代码冲突，以当前代码为准。
"""
