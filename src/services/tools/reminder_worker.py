"""Studio와 독립적으로 실행하는 사용자별 로컬 알림 프로세스.

외부 캘린더/MCP/LLM이 필요하지 않습니다. Windows HKCU Run 자동 시작은
사용자가 명시적으로 요청할 때만 등록합니다.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime

# Windows pythonw가 이 파일을 직접 실행해도 src 경로를 찾을 수 있도록 합니다.
if __name__ == '__main__' and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

_REG_PATH = r'Software\Microsoft\Windows\CurrentVersion\Run'
_REG_NAME = 'LocalAI-Reminders'


def _launcher() -> tuple[str, str]:
    script = str(Path(__file__).resolve())
    executable = Path(sys.executable)
    if os.name == 'nt':
        pythonw = executable.with_name('pythonw.exe')
        if pythonw.exists():
            executable = pythonw
    return str(executable), script


class ReminderManager:
    """Win11 계정별 알림 실행/시작 프로그램 등록. 설정만으로 설치하지 않습니다."""
    def is_registered(self) -> bool:
        if os.name != 'nt':
            return False
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_PATH) as key:
                value, _ = winreg.QueryValueEx(key, _REG_NAME)
        except FileNotFoundError:
            return False
        executable, script = _launcher()
        return value == f'"{executable}" "{script}"'

    def register(self) -> None:
        if os.name != 'nt':
            raise RuntimeError('로그인 자동 실행은 Windows에서만 지원합니다.')
        import winreg
        exe, script = _launcher()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _REG_PATH, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _REG_NAME, 0, winreg.REG_SZ, f'"{exe}" "{script}"')

    def unregister(self) -> None:
        if os.name != 'nt':
            raise RuntimeError('로그인 자동 실행은 Windows에서만 지원합니다.')
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_PATH, 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _REG_NAME)
        except FileNotFoundError:
            pass

    def start_now(self) -> int:
        if os.name != 'nt':
            raise RuntimeError('백그라운드 알림 실행은 Windows에서만 지원합니다.')
        exe, script = _launcher()
        proc = subprocess.Popen([exe, script], cwd=str(Path(script).parents[2]),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=(subprocess.DETACHED_PROCESS |
                                               subprocess.CREATE_NEW_PROCESS_GROUP))
        return proc.pid


def _log(message: str):
    try:
        from project_paths import LOGS_DIR
        from core.vault import open_log
        path = LOGS_DIR / 'reminder_worker.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        with open_log(path, 'a') as stream:
            stream.write(datetime.now().isoformat(timespec='seconds') + ' ' + str(message)[:500] + '\n')
    except (OSError, ValueError):
        pass


class ReminderPopups:
    """화면 오른쪽 아래에 쌓이는 알림 창. 사용자가 [확인]을 누를 때까지 남는다.

    알림은 표시할 때 이미 '알린 것'으로 기록되므로, 시간이 지나 저절로 닫히면
    자리를 비운 사용자는 그 일정을 다시 볼 방법이 없다.
    """
    WIDTH = 355
    GAP = 8
    MARGIN = 30
    BOTTOM = 80

    def __init__(self, root):
        self.root = root
        self.active = {}          # 일정 id -> 창 (위로 쌓이는 순서)

    def show(self, item):
        import tkinter as tk
        from tkinter import ttk
        # 반복 일정의 확인하지 않은 지난 회차는 새 회차로 바꿔, 창이 끝없이 쌓이지 않게 한다.
        self.close(item['id'])
        popup = tk.Toplevel(self.root)
        popup.title('LocalAI 알림')
        popup.resizable(False, False)
        popup.attributes('-topmost', True)
        content = ttk.Frame(popup, padding=14)
        content.pack(fill='both', expand=True)
        ttk.Label(content, text='LocalAI 일정 알림', font=('Segoe UI', 11, 'bold')).pack(anchor='w')
        ttk.Label(content, text=item['title'], wraplength=self.WIDTH - 40).pack(anchor='w', pady=(8, 4))
        ttk.Label(content, text=item['occurrence_at'].replace('T', ' ')).pack(anchor='w')
        ttk.Button(content, text='확인', command=lambda: self.close(item['id'])).pack(anchor='e')
        popup.protocol('WM_DELETE_WINDOW', lambda: self.close(item['id']))
        self.active[item['id']] = popup
        self.arrange()
        try:
            self.root.bell()
        except tk.TclError:
            pass
        return popup

    def close(self, item_id):
        popup = self.active.pop(item_id, None)
        if popup is not None:
            popup.destroy()
            self.arrange()

    def arrange(self):
        """아래에서 위로 겹치지 않게 놓는다. 화면을 넘으면 맨 위에 겹쳐 둔다."""
        x = max(0, self.root.winfo_screenwidth() - self.WIDTH - self.MARGIN)
        bottom = self.root.winfo_screenheight() - self.BOTTOM
        for popup in self.active.values():
            popup.update_idletasks()
            height = popup.winfo_reqheight()      # 긴 제목이 [확인] 단추를 밀어내지 않게
            popup.geometry(f'{self.WIDTH}x{height}+{x}+{max(0, bottom - height)}')
            bottom -= height + self.GAP


def run() -> None:
    from core.persistence import file_lock
    from project_paths import USER_DATA_DIR
    from services.tools.calendar import CalendarService

    path = USER_DATA_DIR / 'tools' / 'calendar' / 'items.json'
    lock_path = path.parent / 'reminder-worker.lock'
    service = CalendarService(path)
    try:
        # 두 번 실행됐을 때 같은 일정 알림이 중복되지 않도록 한 프로세스만 유지합니다.
        with file_lock(lock_path, timeout=0):
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            popups = ReminderPopups(root)

            def poll():
                try:
                    for item in service.claim_due(limit=5):
                        popups.show(item)
                except Exception as exc:
                    _log('알림 검사 실패: ' + str(exc))
                root.after(20000, poll)

            root.after(500, poll)
            root.mainloop()
    except TimeoutError:
        # 이미 내 계정의 알림 worker가 실행 중입니다.
        return
    except Exception as exc:
        _log('알림 worker 시작 실패: ' + str(exc))
        raise


if __name__ == '__main__':
    run()