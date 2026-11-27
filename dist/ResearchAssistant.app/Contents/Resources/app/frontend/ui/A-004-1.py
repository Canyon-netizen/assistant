"""A-004-1 代码高亮(highlight.js)"""

# Auto-generated for spec A-004-1
# Goal: 代码高亮(highlight.js)

import re

class CodeHighlighter:
    LANGUAGES = ['python', 'javascript', 'typescript', 'bash', 'json', 'yaml', 'sql', 'latex']

    def extract_blocks(self, text: str) -> list[tuple]:
        pattern = re.compile(r'```(\w+)?\n(.*?)```', re.DOTALL)
        return [(m.group(1) or 'plaintext', m.group(2)) for m in pattern.finditer(text)]

    def supports(self, language: str) -> bool:
        return language.lower() in self.LANGUAGES
