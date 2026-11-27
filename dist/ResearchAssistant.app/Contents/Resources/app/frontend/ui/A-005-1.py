"""A-005-1 数学公式(KaTeX)"""

# Auto-generated for spec A-005-1
# Goal: 数学公式(KaTeX)

import re

class MathRenderer:
    def has_inline_math(self, text: str) -> bool:
        return bool(re.search(r'\\$[^$]+\\$', text))

    def has_block_math(self, text: str) -> bool:
        return bool(re.search(r'\\$\\$[^$]+\\\$\\$', text, re.DOTALL))

    def extract_formulas(self, text: str) -> list[tuple]:
        inline = re.findall(r'\\$([^$]+)\\$', text)
        block = re.findall(r'\\$\\$([^$]+)\\\$\\$', text, re.DOTALL)
        return [('inline', f) for f in inline] + [('block', f) for f in block]
