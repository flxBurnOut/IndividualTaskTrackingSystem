"""Refresh only the project MCP configuration for the selected portable release."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0,str(ROOT / 'src'))

from management.codex_workspace import prepare_workspace
from management.portable_install import selected


def prepare(root):
    root=Path(root).resolve()
    data=root/'data'
    if not (data/'database.sqlite3').is_file():
        raise ValueError('请选择已有的项目数据目录。')
    prepare_workspace(data,installed_executable=selected(root))
    return data/'Codex事务助手'


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=ROOT)
    print(prepare(parser.parse_args().root))
