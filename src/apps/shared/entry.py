"""Four source applications, one argument parser and composition root."""
from __future__ import annotations
import argparse
import sys
from .specs import SPECS


def parse_args(app,argv=None):
    # 기본값은 '__main__.py' 라서 사용법 줄이 어느 프로그램인지 말해 주지 않는다.
    parser=argparse.ArgumentParser(prog='apps.'+app,
        description='LocalAI Studio / Chat / Interpreter / Setup')
    parser.add_argument('--app',choices=tuple(SPECS),default=None,help='Select a standalone application')
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--gui',action='store_true',help='Open the shared desktop shell (default)')
    mode.add_argument('--tui',action='store_true',help='Use the terminal launcher')
    parser.add_argument('--lang',choices=('ko','en'))
    install=parser.add_mutually_exclusive_group()
    install.add_argument('--install',action='store_true',help='Run install / repair (Setup only)')
    install.add_argument('--manage',action='store_true',help='Open the current Setup management app')
    for flag in ('model','sandbox','build','search'):
        parser.add_argument('--skip-'+flag,action='store_true',help=argparse.SUPPRESS)
    args=parser.parse_args(argv)
    install_flags=args.install or any(getattr(args,'skip_'+key) for key in ('model','sandbox','build','search'))
    setup_flags=install_flags or args.manage
    if args.manage and install_flags:
        parser.error('--manage cannot be combined with install/skip flags.')
    if args.tui and install_flags:
        parser.error('--tui cannot be combined with install/repair flags.')
    if args.app is None:
        # RUN.bat forwards these flags to the shared parser. Install/skip flags
        # select install/repair; --manage selects the current Setup desktop app.
        args.app='setup' if setup_flags else app
    elif setup_flags and args.app!='setup':
        parser.error('Setup/install flags are valid only for --app setup.')
    if args.manage and args.tui:
        parser.error('--manage opens the desktop Setup app and cannot be combined with --tui.')
    return args


def _report_startup_error(exc,hint=''):
    try:
        import tkinter as tk
        from tkinter import messagebox
        root=tk.Tk();root.withdraw()
        messagebox.showerror('LocalAI startup error',str(exc)+hint,parent=root)
        root.destroy()
    except Exception:pass


def main(app='studio',argv=None):
    args=parse_args(app,argv)
    # Before any other program module runs: a shared copy that no longer
    # matches the Git commit it was deployed from is not started at all.
    from core.program_integrity import check_running_copy,IntegrityError
    try:
        notice=check_running_copy()
    except IntegrityError as exc:
        if sys.stderr is not None:print(str(exc),file=sys.stderr)
        _report_startup_error(exc)
        return 4
    if notice and sys.stderr is not None:print(notice,file=sys.stderr)
    from services.system.bootstrap import (run_module_entry, initialize_language,
                                           install_exit_hooks, bootstrap_first_run,
                                           reconcile_shared_ollama)
    installer_flags=[]
    for flag in ('install','skip_model','skip_sandbox','skip_build','skip_search'):
        if getattr(args,flag):installer_flags.append('--'+flag.replace('_','-'))
    if args.tui:
        language=['--lang',args.lang] if args.lang else []
        return run_module_entry('launcher',['--tui',*language])
    services=None
    try:
        from services.desktop import create_services
        from .window import DesktopWindow
        from project_paths import RUNTIME_ROOT, APP_DIR, PROJECT_ROOT, ENV_DIR
        # Before anything can start a container: WARP, Tor and the sandbox
        # hand their teardown to these hooks, so a shell without them leaves
        # containers running after the window closes. The runtime root, not
        # the checkout: that is where user_data and the session log live.
        install_exit_hooks(RUNTIME_ROOT)
        if not installer_flags:
            # Ordinary RUN.bat / standalone Chat / --manage launch: when this
            # Windows machine has no LocalAI policy yet, register the first
            # account automatically. No separate admin-login command; Windows
            # UAC is still required to secure the shared executable files.
            bootstrap_first_run(RUNTIME_ROOT, APP_DIR, PROJECT_ROOT, ENV_DIR)
            # Keep Setup available for repair; storage configuration is
            # independent of the optional terminal-only model import.
            diagnostic = reconcile_shared_ollama(start=args.app != 'setup',
                                                 strict=args.app != 'setup')
            if diagnostic:
                if sys.stderr is not None:
                    print(diagnostic, file=sys.stderr)
                # Surface repair blockers even when launched with pythonw.
                _report_startup_error(diagnostic)
        services=create_services()
        initialize_language(services.project_root,args.lang)
        window=DesktopWindow(args.app,services)
        if args.app=='setup' and installer_flags:
            window.apply_setup_cli_options(
                skip_sandbox=args.skip_sandbox,
                skip_build=args.skip_build,
                skip_search=args.skip_search,
            )
            # Build and paint the shell first; installation starts from the same
            # Setup page on the next Tk turn, never in a second console.
            window.root.after(150, window.repair)
        window.run()
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        import traceback
        text=traceback.format_exc()
        if sys.stderr is not None:print(text,file=sys.stderr)
        _report_startup_error(exc,'\n\nUse RUN.bat --tui for the terminal launcher.')
        return 3
    finally:
        if services is not None:
            services.finalize()
