"""
Local I/O - 本地 Skill 导入导出

支持 YAML 和 JSON 格式的导入导出。
"""

import yaml
import json
import os
from typing import Dict, Any, Optional, List
from dataclasses import dataclass


@dataclass
class ImportResult:
    """导入结果"""
    success: bool
    skill_id: str
    skill_data: Optional[Dict[str, Any]] = None
    errors: List[str] = None

    def __post_init__(self):
        if self.errors is None:
            self.errors = []


class SkillImporter:
    """Skill 导入器"""

    SUPPORTED_FORMATS = ['yaml', 'yml', 'json']

    def __init__(self):
        self.errors: List[str] = []

    def import_from_file(self, file_path: str) -> ImportResult:
        """从文件导入"""
        if not os.path.exists(file_path):
            return ImportResult(False, "", errors=["文件不存在"])

        ext = os.path.splitext(file_path)[1].lower().strip('.')

        if ext not in self.SUPPORTED_FORMATS:
            return ImportResult(False, "", errors=[f"不支持的格式: {ext}"])

        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
                return self.import_from_string(content, ext)
        except Exception as e:
            return ImportResult(False, "", errors=[str(e)])

    def import_from_string(self, content: str, format: str = 'yaml') -> ImportResult:
        """从字符串导入"""
        self.errors = []

        try:
            if format in ['yaml', 'yml']:
                skill_data = yaml.safe_load(content)
            elif format == 'json':
                skill_data = json.loads(content)
            else:
                return ImportResult(False, "", errors=["不支持的格式"])
        except yaml.YAMLError as e:
            return ImportResult(False, "", errors=[f"YAML 解析错误: {e}"])
        except json.JSONDecodeError as e:
            return ImportResult(False, "", errors=[f"JSON 解析错误: {e}"])

        if not skill_data:
            return ImportResult(False, "", errors=["内容为空"])

        errors = self._validate(skill_data)
        if errors:
            return ImportResult(False, "", errors=errors)

        skill_id = skill_data.get('name', 'unknown').lower()

        return ImportResult(
            success=True,
            skill_id=skill_id,
            skill_data=skill_data
        )

    def _validate(self, data: Dict[str, Any]) -> List[str]:
        """验证数据"""
        errors = []

        required_fields = ['name', 'version', 'trigger', 'response']
        for field in required_fields:
            if field not in data:
                errors.append(f"缺少必填字段: {field}")

        if 'trigger' in data:
            trigger = data['trigger']
            if not isinstance(trigger, dict):
                errors.append("trigger 必须是对象")
            elif 'type' not in trigger or 'pattern' not in trigger:
                errors.append("trigger 必须包含 type 和 pattern")

        if 'response' in data:
            response = data['response']
            if not isinstance(response, dict):
                errors.append("response 必须是对象")
            elif 'type' not in response or 'template' not in response:
                errors.append("response 必须包含 type 和 template")

        return errors


class SkillExporter:
    """Skill 导出器"""

    def __init__(self):
        pass

    def export_to_string(self, skill_data: Dict[str, Any], format: str = 'yaml') -> str:
        """导出为字符串"""
        if format == 'yaml':
            return yaml.dump(skill_data, allow_unicode=True, default_flow_style=False)
        elif format == 'json':
            return json.dumps(skill_data, indent=2, ensure_ascii=False)
        else:
            raise ValueError(f"不支持的格式: {format}")

    def export_to_file(self, skill_data: Dict[str, Any], file_path: str, format: str = 'yaml') -> bool:
        """导出到文件"""
        content = self.export_to_string(skill_data, format)

        try:
            os.makedirs(os.path.dirname(file_path), exist_ok=True)
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(content)
            return True
        except Exception as e:
            return False

    def generate_package(self, skill_data: Dict[str, Any],
                       include_readme: bool = True) -> Dict[str, Any]:
        """生成安装包"""
        package = {
            'skill': skill_data,
            'version': skill_data.get('version', '1.0.0'),
            'exported_at': datetime.now().isoformat(),
        }

        if include_readme:
            package['readme'] = self._generate_readme(skill_data)

        return package

    def _generate_readme(self, skill_data: Dict[str, Any]) -> str:
        """生成 README"""
        name = skill_data.get('name', 'Unknown')
        desc = skill_data.get('description', '')
        trigger = skill_data.get('trigger', {})

        return f"""# {name}

{desc}

## 触发方式
- 类型: {trigger.get('type', 'N/A')}
- 匹配: {trigger.get('pattern', 'N/A')}

## 安装
导入此 YAML 文件到你的 Assistant 中即可使用。
"""


from datetime import datetime
