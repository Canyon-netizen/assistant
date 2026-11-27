"""
Debugger - Skill 调试器

提供逐步执行、日志追踪、断点设置等功能。
"""

import re
import time
import traceback
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field
from enum import Enum


class DebugState(Enum):
    """调试状态"""
    IDLE = "idle"
    BREAKPOINT = "breakpoint"
    RUNNING = "running"
    FINISHED = "finished"
    ERROR = "error"


@dataclass
class DebugFrame:
    """调试帧"""
    step: int
    stage: str  # "trigger", "action", "response"
    action_index: int
    local_vars: Dict[str, Any]
    result: Any
    logs: List[str] = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class DebugSession:
    """调试会话"""
    session_id: str
    skill_config: Dict[str, Any]
    input_text: str
    state: DebugState = DebugState.IDLE
    current_step: int = 0
    frames: List[DebugFrame] = field(default_factory=list)
    breakpoints: List[int] = field(default_factory=list)
    start_time: float = 0
    end_time: Optional[float] = None


class SkillDebugger:
    """Skill 调试器"""

    def __init__(self):
        self.sessions: Dict[str, DebugSession] = {}

    def create_session(self, session_id: str, skill_yaml: str, input_text: str) -> DebugSession:
        """创建调试会话"""
        import yaml
        skill_config = yaml.safe_load(skill_yaml)

        session = DebugSession(
            session_id=session_id,
            skill_config=skill_config,
            input_text=input_text,
            start_time=time.time()
        )

        self.sessions[session_id] = session
        return session

    async def run(self, session_id: str, command: str = "run") -> Dict[str, Any]:
        """运行调试"""
        session = self.sessions.get(session_id)
        if not session:
            return {"error": "Session not found"}

        if command == "run":
            return await self._run_to_end(session)
        elif command == "step":
            return await self._step_over(session)
        elif command == "continue":
            return await self._continue(session)

        return {"error": f"Unknown command: {command}"}

    async def _run_to_end(self, session: DebugSession) -> Dict[str, Any]:
        """运行到结束"""
        session.state = DebugState.RUNNING

        try:
            # 执行触发检查
            frame = DebugFrame(
                step=0,
                stage="trigger",
                action_index=0,
                local_vars={"input": session.input_text}
            )

            trigger_result = self._execute_trigger(session, frame)
            frame.result = trigger_result
            session.frames.append(frame)

            if not trigger_result["matched"]:
                session.state = DebugState.FINISHED
                return self._build_response(session)

            # 执行动作
            actions = session.skill_config.get("actions", [])
            for i, action in enumerate(actions):
                frame = DebugFrame(
                    step=i + 1,
                    stage="action",
                    action_index=i,
                    local_vars={"action": action}
                )

                try:
                    result = await self._execute_action(session, action, frame)
                    frame.result = result
                except Exception as e:
                    frame.error = str(e)
                    session.state = DebugState.ERROR

                session.frames.append(frame)

                # 检查断点
                if i + 1 in session.breakpoints:
                    session.state = DebugState.BREAKPOINT
                    return self._build_response(session)

            # 生成响应
            frame = DebugFrame(
                step=len(session.frames),
                stage="response",
                action_index=len(actions),
                local_vars={}
            )

            response = self._execute_response(session)
            frame.result = response
            session.frames.append(frame)

            session.state = DebugState.FINISHED

        except Exception as e:
            session.state = DebugState.ERROR
            session.end_time = time.time()

        return self._build_response(session)

    async def _step_over(self, session: DebugSession) -> Dict[str, Any]:
        """单步跳过"""
        if session.state == DebugState.FINISHED:
            return self._build_response(session)
        return await self._run_to_end(session)

    async def _continue(self, session: DebugSession) -> Dict[str, Any]:
        """继续执行"""
        session.state = DebugState.RUNNING
        return await self._run_to_end(session)

    def _execute_trigger(self, session: DebugSession, frame: DebugFrame) -> Dict[str, Any]:
        """执行触发检查"""
        trigger = session.skill_config.get("trigger", {})
        trigger_type = trigger.get("type", "keyword")
        pattern = trigger.get("pattern", "")
        case_sensitive = trigger.get("caseSensitive", False)

        text = session.input_text
        if not case_sensitive:
            text = text.lower()
            pattern = pattern.lower()

        frame.logs.append(f"检查触发: type={trigger_type}, pattern={pattern}")

        matched = False
        if trigger_type == "keyword":
            matched = pattern in text
        elif trigger_type == "prefix":
            matched = text.startswith(pattern)
        elif trigger_type == "regex":
            matched = bool(re.search(pattern, text))

        frame.logs.append(f"触发结果: {matched}")

        return {"matched": matched, "pattern": pattern}

    async def _execute_action(self, session: DebugSession, action: Dict, frame: DebugFrame) -> Any:
        """执行动作"""
        action_type = action.get("type", "")
        params = action.get("params", {})

        frame.logs.append(f"执行动作: type={action_type}")

        if action_type == "http":
            frame.logs.append(f"  请求 URL: {params.get('url', '')}")
            return {"status": 200, "data": "mock response"}
        elif action_type == "python":
            code = params.get("code", "")
            frame.logs.append(f"  执行代码: {code[:50]}...")
            return {"output": "mock output"}

        return None

    def _execute_response(self, session: DebugSession) -> str:
        """执行响应生成"""
        response = session.skill_config.get("response", {})
        template = response.get("template", "")

        output = template.replace("{{.user_input}}", session.input_text)

        return output

    def _build_response(self, session: DebugSession) -> Dict[str, Any]:
        """构建响应"""
        session.end_time = time.time()

        return {
            "session_id": session.session_id,
            "state": session.state.value,
            "current_step": session.current_step,
            "frames": [
                {
                    "step": f.step,
                    "stage": f.stage,
                    "action_index": f.action_index,
                    "local_vars": f.local_vars,
                    "result": str(f.result)[:200] if f.result else None,
                    "logs": f.logs,
                    "error": f.error
                } for f in session.frames
            ],
            "duration_ms": (session.end_time - session.start_time) * 1000
        }

    def set_breakpoint(self, session_id: str, step: int) -> bool:
        """设置断点"""
        session = self.sessions.get(session_id)
        if session:
            if step not in session.breakpoints:
                session.breakpoints.append(step)
            return True
        return False

    def remove_breakpoint(self, session_id: str, step: int) -> bool:
        """移除断点"""
        session = self.sessions.get(session_id)
        if session and step in session.breakpoints:
            session.breakpoints.remove(step)
            return True
        return False

    def get_session(self, session_id: str) -> Optional[DebugSession]:
        """获取会话"""
        return self.sessions.get(session_id)
