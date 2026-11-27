"""A-006-1 Mermaid 图表渲染"""

# Auto-generated for spec A-006-1
# Goal: Mermaid 图表渲染

import re

class MermaidRenderer:
    def has_mermaid(self, text: str) -> bool:
        return '```mermaid' in text

    def extract_diagrams(self, text: str) -> list[str]:
        pattern = re.compile(r'```mermaid\n(.*?)```', re.DOTALL)
        return [m.group(1).strip() for m in pattern.finditer(text)]

    def diagram_type(self, code: str) -> str:
        first_line = code.splitlines()[0].strip() if code.strip() else ''
        for t in ('graph', 'sequenceDiagram', 'classDiagram', 'stateDiagram', 'gantt', 'pie'):
            if first_line.startswith(t):
                return t
        return 'unknown'
