"""
Security Audit - 安全审计

提供 Skill 下载前的安全审计功能。
"""

import re
import ast
from typing import Dict, Any, List, Optional
from dataclasses import dataclass
from enum import Enum


class SecurityLevel(Enum):
    """安全级别"""
    SAFE = "safe"
    WARNING = "warning"
    DANGEROUS = "dangerous"
    BLOCKED = "blocked"


@dataclass
class SecurityIssue:
    """安全问题"""
    level: SecurityLevel
    rule: str
    message: str
    line: Optional[int] = None
    code: Optional[str] = None


class SecurityAuditor:
    """安全审计器"""

    DANGEROUS_IMPORTS = {
        'os', 'sys', 'subprocess', 'socket', 'requests',
        'urllib', 'http', 'ftp', 'pickle', 'marshal',
        'ctypes', 'threading', 'multiprocessing', 'asyncio',
        'importlib', 'imp', 'builtins'
    }

    DANGEROUS_FUNCTIONS = {
        'eval', 'exec', 'compile', 'open', 'file',
        '__import__', 'execfile', 'reload', 'input',
        'breakpoint', 'exit', 'quit'
    }

    DANGEROUS_PATTERNS = [
        (r'os\.system\s*\(', 'os.system 调用'),
        (r'subprocess\.', 'subprocess 模块调用'),
        (r'socket\.', 'socket 网络调用'),
        (r'eval\s*\(', 'eval 函数调用'),
        (r'exec\s*\(', 'exec 函数调用'),
        (r'pickle\.load', 'pickle 反序列化'),
        (r'marshal\.loads', 'marshal 反序列化'),
    ]

    def __init__(self):
        self.issues: List[SecurityIssue] = []

    def audit_skill(self, yaml_content: str) -> Dict[str, Any]:
        """审计 Skill"""
        self.issues = []

        code_snippets = self._extract_code_snippets(yaml_content)

        for snippet in code_snippets:
            self._audit_code(snippet)

        level = self._determine_level()

        return {
            "passed": level != SecurityLevel.BLOCKED,
            "level": level.value,
            "issues": [
                {
                    "level": i.level.value,
                    "rule": i.rule,
                    "message": i.message,
                    "line": i.line
                } for i in self.issues
            ]
        }

    def _extract_code_snippets(self, yaml_content: str) -> List[str]:
        """从 YAML 中提取代码片段"""
        snippets = []

        # 更宽松的匹配模式
        code_pattern = r'code:\s*\|\s*\n?(.*?)(?=\n\w|\Z)'
        matches = re.findall(code_pattern, yaml_content, re.DOTALL)
        for match in matches:
            # 去除缩进
            lines = match.split('\n')
            if lines and lines[0] == '':
                lines = lines[1:]
            if lines:
                # 找出最小缩进
                min_indent = min(len(line) - len(line.lstrip()) for line in lines if line.strip())
                dedented = '\n'.join(line[min_indent:] if len(line) >= min_indent else line.lstrip() for line in lines)
                snippets.append(dedented)

        # 也尝试其他模式
        code_pattern2 = r'- type: python.*?code:\s*\|(.*?)(?=\n\s*-|\n\s*\w+:|$)'
        matches2 = re.findall(code_pattern2, yaml_content, re.DOTALL)
        for match in matches2:
            lines = match.split('\n')
            if lines and lines[0] == '':
                lines = lines[1:]
            if lines:
                min_indent = min(len(line) - len(line.lstrip()) for line in lines if line.strip())
                dedented = '\n'.join(line[min_indent:] if len(line) >= min_indent else line.lstrip() for line in lines)
                snippets.append(dedented)

        return snippets

    def _audit_code(self, code: str):
        """审计代码"""
        try:
            tree = ast.parse(code)
            self._check_imports(tree)
            self._check_functions(tree)
            self._check_dangerous_patterns(code)
        except SyntaxError:
            self.issues.append(SecurityIssue(
                SecurityLevel.WARNING,
                "syntax_error",
                "代码语法错误"
            ))

    def _check_imports(self, tree: ast.AST):
        """检查导入"""
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in self.DANGEROUS_IMPORTS:
                        self.issues.append(SecurityIssue(
                            SecurityLevel.BLOCKED,
                            "dangerous_import",
                            f"禁止导入: {alias.name}",
                            node.lineno
                        ))
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module in self.DANGEROUS_IMPORTS:
                    self.issues.append(SecurityIssue(
                        SecurityLevel.BLOCKED,
                        "dangerous_import",
                        f"禁止导入: {node.module}",
                        node.lineno
                    ))

    def _check_functions(self, tree: ast.AST):
        """检查危险函数调用"""
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    if node.func.id in self.DANGEROUS_FUNCTIONS:
                        self.issues.append(SecurityIssue(
                            SecurityLevel.BLOCKED,
                            "dangerous_function",
                            f"禁止调用: {node.func.id}",
                            node.lineno
                        ))

    def _check_dangerous_patterns(self, code: str):
        """检查危险模式"""
        for pattern, message in self.DANGEROUS_PATTERNS:
            matches = re.finditer(pattern, code)
            for match in matches:
                line_num = code[:match.start()].count('\n') + 1
                self.issues.append(SecurityIssue(
                    SecurityLevel.DANGEROUS,
                    "dangerous_pattern",
                    message,
                    line_num,
                    match.group()
                ))

    def _determine_level(self) -> SecurityLevel:
        """确定安全级别"""
        has_blocked = any(i.level == SecurityLevel.BLOCKED for i in self.issues)
        has_dangerous = any(i.level == SecurityLevel.DANGEROUS for i in self.issues)

        if has_blocked:
            return SecurityLevel.BLOCKED
        elif has_dangerous:
            return SecurityLevel.DANGEROUS
        elif any(i.level == SecurityLevel.WARNING for i in self.issues):
            return SecurityLevel.WARNING
        else:
            return SecurityLevel.SAFE
