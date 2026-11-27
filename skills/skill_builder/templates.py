"""
Template Library - Skill 模板库

提供 20+ 预置模板供用户快速创建 Skill。
"""

import os
import yaml
from typing import Dict, Any, List, Optional
from dataclasses import dataclass
import logging
logger = logging.getLogger(__name__)


@dataclass
class SkillTemplate:
    """Skill 模板"""
    id: str
    name: str
    description: str
    category: str
    tags: List[str]
    yaml_content: str
    icon: str = "📦"
    author: str = "System"


class TemplateLibrary:
    """Skill 模板库"""

    # 内置模板
    BUILTIN_TEMPLATES = [
        {
            "id": "weather-query",
            "name": "天气查询",
            "description": "查询指定城市的天气信息",
            "category": "utility",
            "tags": ["天气", "API", "实用工具"],
            "icon": "🌤️",
            "yaml": """name: weather-query
version: 1.0.0
description: 查询天气信息
trigger:
  type: keyword
  pattern: 天气
response:
  type: template
  template: |
    {% if data %}
    {{data.city}}今天天气：{{data.weather}}，温度{{data.temp}}°
    {% else %}
    抱歉，无法获取天气信息
    {% endif %}
actions:
  - type: http
    params:
      url: "https://api.example.com/weather"
      method: GET
config:
  timeout: 10
"""
        },
        {
            "id": "reminder",
            "name": "定时提醒",
            "description": "设置提醒并在指定时间发送通知",
            "category": "productivity",
            "tags": ["提醒", "定时", "效率"],
            "icon": "⏰",
            "yaml": """name: reminder
version: 1.0.0
description: 定时提醒功能
trigger:
  type: prefix
  pattern: /提醒
response:
  type: template
  template: |
    已设置提醒：{{reminder_time}}
    内容：{{reminder_content}}
config:
  timeout: 5
"""
        },
        {
            "id": "translator",
            "name": "翻译工具",
            "description": "支持多语言翻译",
            "category": "utility",
            "tags": ["翻译", "语言", "工具"],
            "icon": "🌍",
            "yaml": """name: translator
version: 1.0.0
description: 多语言翻译工具
trigger:
  type: keyword
  pattern: 翻译
response:
  type: template
  template: |
    原文：{{text}}
    翻译：{{translated}}
actions:
  - type: http
    params:
      url: "https://api.example.com/translate"
      method: POST
"""
        },
        {
            "id": "calculator",
            "name": "计算器",
            "description": "数学表达式计算",
            "category": "utility",
            "tags": ["计算", "数学", "工具"],
            "icon": "🧮",
            "yaml": """name: calculator
version: 1.0.0
description: 数学计算器
trigger:
  type: regex
  pattern: "^[0-9+\\-*/(). ]+$"
response:
  type: template
  template: "{{text}} = {{result}}"
actions:
  - type: python
    params:
      code: |
        result = eval("{{text}}")
"""
        },
        {
            "id": "code-runner",
            "name": "代码运行器",
            "description": "运行 Python/JS 代码",
            "category": "developer",
            "tags": ["代码", "编程", "开发"],
            "icon": "💻",
            "yaml": """name: code-runner
version: 1.0.0
description: 代码执行工具
trigger:
  type: prefix
  pattern: /运行
response:
  type: template
  template: |
    输出：
    {{output}}
"""
        },
        {
            "id": "joke",
            "name": "笑话生成器",
            "description": "随机发送笑话",
            "category": "entertainment",
            "tags": ["笑话", "娱乐", "放松"],
            "icon": "😂",
            "yaml": """name: joke
version: 1.0.0
description: 随机笑话
trigger:
  type: keyword
  pattern: 笑话
response:
  type: markdown
  template: |
    ## 笑话时间

    {{joke}}
"""
        },
        {
            "id": "news",
            "name": "新闻摘要",
            "description": "获取最新新闻摘要",
            "category": "information",
            "tags": ["新闻", "资讯", "信息"],
            "icon": "📰",
            "yaml": """name: news
version: 1.0.0
description: 新闻摘要
trigger:
  type: keyword
  pattern: 新闻
response:
  type: markdown
  template: |
    ## 今日新闻

    {{news_items}}
"""
        },
        {
            "id": "todo",
            "name": "待办事项",
            "description": "管理待办事项列表",
            "category": "productivity",
            "tags": ["待办", "任务", "效率"],
            "icon": "📝",
            "yaml": """name: todo
version: 1.0.0
description: 待办事项管理
trigger:
  type: prefix
  pattern: /todo
response:
  type: template
  template: |
    你的待办事项：
    {{todo_list}}
"""
        },
        {
            "id": "notes",
            "name": "笔记",
            "description": "创建和管理笔记",
            "category": "productivity",
            "tags": ["笔记", "记录", "知识"],
            "icon": "📒",
            "yaml": """name: notes
version: 1.0.0
description: 笔记功能
trigger:
  type: prefix
  pattern: /笔记
response:
  type: template
  template: "{{note_content}}"
"""
        },
        {
            "id": "search",
            "name": "搜索",
            "description": "网络搜索",
            "category": "utility",
            "tags": ["搜索", "查询", "工具"],
            "icon": "🔍",
            "yaml": """name: search
version: 1.0.0
description: 网络搜索
trigger:
  type: keyword
  pattern: 搜索
response:
  type: markdown
  template: |
    搜索结果：{{query}}

    {{results}}
"""
        },
        {
            "id": "image-gen",
            "name": "图片生成",
            "description": "AI 生成图片",
            "category": "ai",
            "tags": ["AI", "图片", "生成"],
            "icon": "🎨",
            "yaml": """name: image-gen
version: 1.0.0
description: AI 图片生成
trigger:
  type: prefix
  pattern: /画
response:
  type: template
  template: |
    正在生成图片：{{prompt}}

    ![]({{image_url}})
"""
        },
        {
            "id": "sentiment",
            "name": "情感分析",
            "description": "分析文本情感",
            "category": "ai",
            "tags": ["AI", "情感", "分析"],
            "icon": "💭",
            "yaml": """name: sentiment
version: 1.0.0
description: 文本情感分析
trigger:
  type: keyword
  pattern: 分析
response:
  type: template
  template: |
    文本：{{text}}

    情感：{{sentiment}}
    置信度：{{confidence}}%
"""
        },
        {
            "id": "summarize",
            "name": "文本摘要",
            "description": "长文本自动摘要",
            "category": "ai",
            "tags": ["AI", "摘要", "效率"],
            "icon": "📄",
            "yaml": """name: summarize
version: 1.0.0
description: 文本摘要生成
trigger:
  type: keyword
  pattern: 摘要
response:
  type: markdown
  template: |
    ## 摘要

    {{summary}}

    ## 关键点
    {{key_points}}
"""
        },
        {
            "id": "currency",
            "name": "汇率查询",
            "description": "查询货币汇率",
            "category": "finance",
            "tags": ["汇率", "货币", "金融"],
            "icon": "💱",
            "yaml": """name: currency
version: 1.0.0
description: 汇率查询
trigger:
  type: keyword
  pattern: 汇率
response:
  type: template
  template: |
    {{from_currency}} → {{to_currency}}：{{rate}}
"""
        },
        {
            "id": "stock",
            "name": "股票查询",
            "description": "查询股票价格",
            "category": "finance",
            "tags": ["股票", "金融", "投资"],
            "icon": "📈",
            "yaml": """name: stock
version: 1.0.0
description: 股票价格查询
trigger:
  type: keyword
  pattern: 股票
response:
  type: template
  template: |
    {{symbol}} 当前价格：{{price}}
    涨跌：{{change}} ({{percent}}%)
"""
        },
        {
            "id": "timer",
            "name": "计时器",
            "description": "倒计时和计时",
            "category": "utility",
            "tags": ["计时", "工具", "效率"],
            "icon": "⏱️",
            "yaml": """name: timer
version: 1.0.0
description: 计时器功能
trigger:
  type: prefix
  pattern: /计时
response:
  type: template
  template: |
    开始计时：{{duration}}
    结束时间：{{end_time}}
"""
        },
        {
            "id": "quiz",
            "name": "问答游戏",
            "description": "知识问答游戏",
            "category": "entertainment",
            "tags": ["问答", "游戏", "知识"],
            "icon": "❓",
            "yaml": """name: quiz
version: 1.0.0
description: 知识问答
trigger:
  type: keyword
  pattern: 问答
response:
  type: template
  template: |
    问题：{{question}}

    选项：
    A. {{option_a}}
    B. {{option_b}}
    C. {{option_c}}
    D. {{option_d}}
"""
        },
        {
            "id": "rss",
            "name": "RSS 订阅",
            "description": "RSS 订阅更新",
            "category": "information",
            "tags": ["RSS", "订阅", "资讯"],
            "icon": "📡",
            "yaml": """name: rss
version: 1.0.0
description: RSS 订阅
trigger:
  type: event
  pattern: rss-update
response:
  type: markdown
  template: |
    ## {{feed_title}}

    {{items}}
"""
        },
        {
            "id": "email",
            "name": "邮件发送",
            "description": "发送邮件",
            "category": "utility",
            "tags": ["邮件", "通知", "工具"],
            "icon": "📧",
            "yaml": """name: email
version: 1.0.0
description: 邮件发送
trigger:
  type: prefix
  pattern: /邮件
response:
  type: template
  template: |
    邮件已发送至：{{to}}
    主题：{{subject}}
"""
        },
        {
            "id": "qrcode",
            "name": "二维码生成",
            "description": "生成二维码图片",
            "category": "utility",
            "tags": ["二维码", "工具", "生成"],
            "icon": "📱",
            "yaml": """name: qrcode
version: 1.0.0
description: 二维码生成
trigger:
  type: keyword
  pattern: 二维码
response:
  type: template
  template: |
    内容：{{content}}

    ![]({{qrcode_url}})
"""
        },
    ]

    def __init__(self, template_dir: str = "app/backend/data/skill_templates"):
        self.template_dir = template_dir
        self.templates: Dict[str, SkillTemplate] = {}
        self._load_templates()

    def _load_templates(self):
        """加载模板"""
        # 加载内置模板
        for t in self.BUILTIN_TEMPLATES:
            template = SkillTemplate(
                id=t["id"],
                name=t["name"],
                description=t["description"],
                category=t["category"],
                tags=t["tags"],
                yaml_content=t["yaml"],
                icon=t.get("icon", "📦")
            )
            self.templates[t["id"]] = template

        # 加载自定义模板
        self._load_custom_templates()

    def _load_custom_templates(self):
        """加载自定义模板目录"""
        if not os.path.exists(self.template_dir):
            try:
                os.makedirs(self.template_dir, exist_ok=True)
            except OSError:
                return

        if not os.path.isdir(self.template_dir):
            return

        try:
            filenames = os.listdir(self.template_dir)
        except OSError as _exc:
            logger.debug("Ignored error in skills/skill_builder/templates.py:523: %s", _exc)
            return

        for filename in filenames:
            if filename.endswith('.yaml') or filename.endswith('.yml'):
                path = os.path.join(self.template_dir, filename)
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        yaml_content = f.read()
                        data = yaml.safe_load(yaml_content)

                        template = SkillTemplate(
                            id=filename[:-5],
                            name=data.get('name', filename),
                            description=data.get('description', ''),
                            category=data.get('category', 'custom'),
                            tags=data.get('tags', []),
                            yaml_content=yaml_content,
                            icon=data.get('icon', '📦'),
                            author=data.get('author', 'User')
                        )
                        self.templates[template.id] = template
                except (OSError, UnicodeError, yaml.YAMLError, AttributeError, TypeError, ValueError) as _exc:
                    logger.debug("Ignored error in skills/skill_builder/templates.py:521: %s", _exc)

    def get_all(self, category: Optional[str] = None) -> List[SkillTemplate]:
        """获取所有模板"""
        templates = list(self.templates.values())

        if category:
            templates = [t for t in templates if t.category == category]

        return templates

    def get_by_id(self, template_id: str) -> Optional[SkillTemplate]:
        """根据 ID 获取模板"""
        return self.templates.get(template_id)

    def search(self, query: str) -> List[SkillTemplate]:
        """搜索模板"""
        query = query.lower()
        results = []

        for template in self.templates.values():
            if (query in template.name.lower() or
                query in template.description.lower() or
                any(query in tag.lower() for tag in template.tags)):
                results.append(template)

        return results

    def get_categories(self) -> List[str]:
        """获取所有分类"""
        return list(set(t.category for t in self.templates.values()))
