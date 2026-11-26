"""单测公共配置：把 backend/ 放进 sys.path

`uv run pytest tests` 时 pytest 只把用例所在目录（tests/）放进 sys.path，
`import app.xxx` 会失败。这里补上项目根，单测才能像评测一样直接 import 业务代码。
"""
import sys  # sys.path
from pathlib import Path  # 算项目根

PROJECT_ROOT = Path(__file__).resolve().parent.parent  # backend/（tests/ 的上一级）
if str(PROJECT_ROOT) not in sys.path:  # 还没加过
    sys.path.insert(0, str(PROJECT_ROOT))  # 放到最前面，优先导入本项目的 app 包
