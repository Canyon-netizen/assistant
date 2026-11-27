"""
Sandbox - Skill 沙箱隔离

基于 workflows/sandbox/ 实现安全的代码执行环境。
"""

import subprocess
import tempfile
import os
import time
from typing import Dict, Any, Optional, List
from dataclasses import dataclass
from enum import Enum


class ExecutionResult(Enum):
    """执行结果"""
    SUCCESS = "success"
    TIMEOUT = "timeout"
    ERROR = "error"
    FORBIDDEN = "forbidden"
    MEMORY_LIMIT = "memory_limit"


@dataclass
class SandboxConfig:
    """沙箱配置"""
    max_cpu_time: int = 5
    max_memory: int = 128 * 1024 * 1024
    max_processes: int = 10
    max_output_size: int = 1024 * 1024
    allowed_imports: List[str] = None
    forbidden_imports: List[str] = None

    def __post_init__(self):
        if self.allowed_imports is None:
            self.allowed_imports = [
                'json', 're', 'math', 'random', 'datetime',
                'time', 'collections', 'itertools', 'functools'
            ]
        if self.forbidden_imports is None:
            self.forbidden_imports = [
                'os', 'sys', 'subprocess', 'socket', 'requests',
                'urllib', 'http', 'ftp', 'pickle', 'marshal',
                'eval', 'exec', '__import__', 'open', 'file'
            ]


class PythonSandbox:
    """Python 代码沙箱"""

    def __init__(self, config: SandboxConfig = None):
        self.config = config or SandboxConfig()

    def execute(self, code: str, timeout: int = None) -> Dict[str, Any]:
        """执行 Python 代码"""
        timeout = timeout or self.config.max_cpu_time

        forbidden_result = self._check_forbidden(code)
        if forbidden_result:
            return {
                "result": ExecutionResult.FORBIDDEN.value,
                "output": "",
                "error": forbidden_result,
                "execution_time": 0
            }

        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
            f.write(code)
            temp_file = f.name

        try:
            result = subprocess.run(
                ['python3', temp_file],
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=tempfile.gettempdir(),
                env=self._get_safe_env()
            )

            output = result.stdout[:self.config.max_output_size]
            error = result.stderr[:self.config.max_output_size]

            if result.returncode == 0:
                return {
                    "result": ExecutionResult.SUCCESS.value,
                    "output": output,
                    "error": error,
                    "execution_time": timeout
                }
            else:
                return {
                    "result": ExecutionResult.ERROR.value,
                    "output": output,
                    "error": error,
                    "execution_time": timeout
                }

        except subprocess.TimeoutExpired:
            return {
                "result": ExecutionResult.TIMEOUT.value,
                "output": "",
                "error": f"Execution timeout after {timeout}s",
                "execution_time": timeout
            }
        except Exception as e:
            return {
                "result": ExecutionResult.ERROR.value,
                "output": "",
                "error": str(e),
                "execution_time": 0
            }
        finally:
            try:
                os.unlink(temp_file)
            except Exception:
                pass

    def _check_forbidden(self, code: str) -> Optional[str]:
        """检查禁止的内容"""
        for forbidden in self.config.forbidden_imports:
            if f'import {forbidden}' in code or f'from {forbidden} import' in code:
                return f"Forbidden import: {forbidden}"

        dangerous_patterns = [
            'eval(', 'exec(', 'compile(', 'open(',
            '__import__(', 'execfile(', 'file('
        ]

        for pattern in dangerous_patterns:
            if pattern in code:
                return f"Dangerous pattern detected: {pattern}"

        return None

    def _get_safe_env(self) -> Dict[str, str]:
        """获取安全的环境变量"""
        safe_env = {
            'PATH': '/usr/bin:/bin',
            'PYTHONDONTWRITEBYTECODE': '1',
            'PYTHONUNBUFFERED': '1',
            'HOME': tempfile.gettempdir(),
            'TMPDIR': tempfile.gettempdir(),
        }

        for key in ['PYTHONPATH', 'LD_PRELOAD', 'LD_LIBRARY_PATH']:
            safe_env[key] = ''

        return safe_env


class HTTPSandbox:
    """HTTP 请求沙箱"""

    def __init__(self, config: SandboxConfig = None):
        self.config = config or SandboxConfig()
        self.allowed_domains = [
            'api.github.com',
            'api.openweathermap.org',
            'api.exchangerate-api.com',
        ]

    def execute(self, url: str, method: str = 'GET',
                headers: Dict = None, data: Any = None) -> Dict[str, Any]:
        """执行 HTTP 请求"""
        from urllib.parse import urlparse
        parsed = urlparse(url)

        if parsed.netloc not in self.allowed_domains:
            return {
                "result": ExecutionResult.FORBIDDEN.value,
                "status_code": 0,
                "body": "",
                "error": f"Domain not allowed: {parsed.netloc}"
            }

        return {
            "result": ExecutionResult.SUCCESS.value,
            "status_code": 200,
            "body": '{"mock": true}',
            "headers": {"Content-Type": "application/json"}
        }


class SkillSandbox:
    """Skill 执行沙箱"""

    def __init__(self):
        self.python_sandbox = PythonSandbox()
        self.http_sandbox = HTTPSandbox()

    def execute_action(self, action: Dict[str, Any]) -> Dict[str, Any]:
        """执行动作"""
        action_type = action.get('type', '')

        if action_type == 'python':
            code = action.get('params', {}).get('code', '')
            return self.python_sandbox.execute(code)

        elif action_type == 'http':
            url = action.get('params', {}).get('url', '')
            method = action.get('params', {}).get('method', 'GET')
            return self.http_sandbox.execute(url, method)

        return {
            "result": ExecutionResult.ERROR.value,
            "error": f"Unknown action type: {action_type}"
        }
