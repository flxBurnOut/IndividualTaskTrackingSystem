from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from .runtime import default_data_dir
from .data_space import BetaIsolationError, require_channel_dir
from .branding import APP_NAME


def main():
    parser = argparse.ArgumentParser(description=APP_NAME + ' · 原生界面与 Codex 共用同一业务服务', allow_abbrev=False)
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--storage-maintenance', nargs=argparse.REMAINDER, help='资料备份、核验和恢复演练')
    parser.add_argument('--upgrade-snapshot', choices=['create', 'skip'], help='本次更新前创建或跳过纯数据库快照')
    parser.add_argument('--keep-upgrade-snapshots', type=int, help='自动保留最近的已完成升级快照份数')
    parser.add_argument('--verify-ui', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--choose-data', action='store_true')
    parser.add_argument('--launch-codex', action='store_true', help='兼容入口：打开软件并自动准备已启用的 Codex 连接')
    parser.add_argument('--install-shortcuts', action='store_true', help='为所选数据空间创建桌面与开始菜单快捷方式')
    parser.add_argument('--service', action='store_true')
    parser.add_argument('--bootstrap-service', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--resume-update', help=argparse.SUPPRESS)
    parser.add_argument('--tray', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--show-update', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--mcp', action='store_true')
    parser.add_argument('--mcp-full-tools', action='store_true', help='为需要旧工具声明的客户端列出全部兼容工具')
    parser.add_argument('--mcp-client', choices=['codex', 'antigravity', 'generic'], default='codex',
                        help='MCP 客户端配置；非 Codex 仅提供通用业务工具')
    parser.add_argument('--mcp-config', choices=['codex', 'antigravity', 'generic'], help='输出当前数据空间的 MCP 配置')
    parser.add_argument('--check-mcp', choices=['codex', 'antigravity', 'generic'], help='自检 MCP 握手与业务读取，不修改业务记录')
    parser.add_argument('--mcp-discussion')
    parser.add_argument('--discussion-epoch')
    parser.add_argument('--diagnose', action='store_true')
    parser.add_argument('--seed-demo', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--demo-date', help=argparse.SUPPRESS)
    parser.add_argument('--source-worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--document-worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.source_worker:
        from .source_worker import worker
        return worker(args.source_worker)
    if args.document_worker:
        from .document_worker import worker
        return worker(args.document_worker)
    try:
        args.data_dir = require_channel_dir(args.data_dir if args.data_dir is not None else default_data_dir(), inspect_runtime=not bool(args.mcp_config))
    except BetaIsolationError as error:
        parser.error(str(error))
    if args.storage_maintenance is not None:
        from .storage_maintenance import main as maintain
        return maintain(['--source', str(args.data_dir), *args.storage_maintenance])
    if args.upgrade_snapshot:
        from .upgrade_storage import choose, retain_count
        choose(args.data_dir, args.upgrade_snapshot == 'create',
               args.keep_upgrade_snapshots if args.keep_upgrade_snapshots is not None else retain_count(args.data_dir))
    elif args.keep_upgrade_snapshots is not None:
        parser.error('--keep-upgrade-snapshots 需要与 --upgrade-snapshot 一起指定')
    if args.demo_date and not args.seed_demo:
        parser.error('--demo-date 必须与 --seed-demo 一起使用')
    # Frozen Python does not honor PYTHONUTF8; these machine-readable outputs
    # must also be UTF-8 when redirected on a Windows system using a legacy code page.
    if args.mcp_config or args.check_mcp:
        if hasattr(sys.stdout, 'reconfigure'):
            sys.stdout.reconfigure(encoding='utf-8')
    if args.mcp_config:
        from .agent_connections import configuration
        print(configuration(args.data_dir, args.mcp_config))
        return 0
    if args.check_mcp:
        import asyncio
        from .agent_connections import probe_connection
        try:
            result = asyncio.run(probe_connection(args.data_dir, args.check_mcp))
        except Exception as error:
            print(json.dumps({'ok': False, 'message': str(error)}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.seed_demo:
        from .data_space import CHANNEL
        if CHANNEL != 'beta':
            parser.error('演示数据只能在独立 Beta 版本生成，正式版不会创建演示记录。')
        from .client import Client
        from .demo_data import seed_demo
        from .installation_state import resume_after_update
        try:
            resume_after_update(args.data_dir)
            result = seed_demo(Client(args.data_dir), args.data_dir, reference_date=args.demo_date)
        except Exception as error:
            parser.exit(1, str(error) + '\n')
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.bootstrap_service:
        from .runtime import bootstrap_service
        bootstrap_service(args.data_dir, resume_token=args.resume_update)
        return 0
    if args.service:
        from .service import run_service
        return run_service(args.data_dir, resume_token=args.resume_update)
    if args.mcp_discussion:
        from .discussion_mcp import create_server
        return create_server(args.data_dir,args.mcp_discussion,args.discussion_epoch).run(transport='stdio')
    if args.mcp:
        from .mcp_server import run
        return run(args.data_dir, client_profile=args.mcp_client, full_catalog=args.mcp_full_tools)
    if args.diagnose:
        from .client import Client
        print(json.dumps(Client(args.data_dir).query('diagnostics'), ensure_ascii=False, indent=2))
        return 0
    if args.verify_ui:
        from .verify_ui import verify
        return verify(args.data_dir, args.verify_ui)
    if args.tray:
        from .gui_tray import run
        return run(args.data_dir)
    if args.choose_data:
        from .launcher import choose_data_dir
        selected = choose_data_dir()
        if selected is None:
            return 0
        args.data_dir = selected
        try:
            args.data_dir = require_channel_dir(args.data_dir)
        except BetaIsolationError as error:
            parser.error(str(error))
    if args.install_shortcuts:
        from PySide6.QtWidgets import QApplication, QMessageBox
        from .branding import set_windows_identity, configure_application
        from .shortcuts import install_shortcuts
        set_windows_identity()
        app = QApplication.instance() or QApplication([])
        configure_application(app)
        try:
            result = install_shortcuts(args.data_dir)
        except Exception as error:
            QMessageBox.warning(None, '创建快捷方式', str(error))
            return 1
        QMessageBox.information(None, '快捷方式已创建', f'桌面和开始菜单中都可以找到“{APP_NAME}”。\n\n打开的数据空间：'+result['data_dir'])
        return 0
    from .installation_state import resume_after_update
    try:
        from .gui_update import confirm_database_upgrade
        if not confirm_database_upgrade(args.data_dir):
            return 0
        resume_after_update(args.data_dir)
    except (ValueError, OSError) as error:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication([])
        QMessageBox.warning(None, '更新尚未完成', str(error))
        return 1
    from .gui import run
    return run(args.data_dir, show_update=args.show_update)


if __name__ == '__main__':
    sys.exit(main())
