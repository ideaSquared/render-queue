"""The window's icon in the notification area (Shell_NotifyIconW), and whether the window starts at sign-in. It never touches tkinter:
what the user does with the icon arrives as a string in a queue: 'open', 'pause', 'resume' or 'quit'."""
import atexit, collections, ctypes, itertools, os, shutil, sys, threading, time, winreg
from ctypes import wintypes
from pathlib import Path

RUN_KEY, RUN_VALUE = r'Software\Microsoft\Windows\CurrentVersion\Run', 'Render queue'
COLOURS = {'free': '#8d94a3', 'busy': '#4cc38a', 'failed': '#ff6b6b', 'paused': '#f0b429'}
OPEN, PAUSE, RESUME, QUIT = 1, 2, 3, 4          # the menu's commands
ACTS = {OPEN: 'open', PAUSE: 'pause', RESUME: 'resume', QUIT: 'quit'}
WM_DESTROY, WM_CLOSE, WM_CONTEXTMENU, WM_COMMAND, WM_TIMER = 0x02, 0x10, 0x7B, 0x111, 0x113
ICON, STATE, NOTIFY, END = 0x8001, 0x8002, 0x8003, 0x8004          # our own messages
NIN_SELECT, NIN_KEYSELECT, NIN_BALLOONUSERCLICK = 0x400, 0x401, 0x405
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
RETRY = 5000          # ms between tries while there is no taskbar to put the icon on

LRESULT = wintypes.LPARAM
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wintypes.UINT), ('proc', WNDPROC), ('clsextra', ctypes.c_int), ('wndextra', ctypes.c_int), ('instance', wintypes.HINSTANCE), ('icon', wintypes.HICON),
                ('cursor', wintypes.HANDLE), ('brush', wintypes.HBRUSH), ('menu', wintypes.LPCWSTR), ('name', wintypes.LPCWSTR)]

class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('hwnd', wintypes.HWND), ('id', wintypes.UINT), ('flags', wintypes.UINT), ('message', wintypes.UINT), ('icon', wintypes.HICON),
                ('tip', wintypes.WCHAR * 128), ('state', wintypes.DWORD), ('statemask', wintypes.DWORD), ('info', wintypes.WCHAR * 256), ('version', wintypes.UINT),
                ('title', wintypes.WCHAR * 64), ('infoflags', wintypes.DWORD), ('guid', ctypes.c_byte * 16), ('balloon', wintypes.HICON)]

class ICONINFO(ctypes.Structure):
    _fields_ = [('isicon', wintypes.BOOL), ('x', wintypes.DWORD), ('y', wintypes.DWORD), ('mask', wintypes.HBITMAP), ('colour', wintypes.HBITMAP)]

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('width', wintypes.LONG), ('height', wintypes.LONG), ('planes', wintypes.WORD), ('bits', wintypes.WORD), ('compression', wintypes.DWORD),
                ('image', wintypes.DWORD), ('xppm', wintypes.LONG), ('yppm', wintypes.LONG), ('used', wintypes.DWORD), ('important', wintypes.DWORD)]

# our own copies of the DLLs, so that the types set here do not change anybody else's
user, gdi, shell, kernel = (ctypes.WinDLL(n, use_last_error=True) for n in ('user32', 'gdi32', 'shell32', 'kernel32'))
def _types(dll, name, res, *args): f = getattr(dll, name); f.restype, f.argtypes = res, list(args)
H, U, I, B, S = wintypes.HANDLE, wintypes.UINT, ctypes.c_int, wintypes.BOOL, wintypes.LPCWSTR
_types(kernel, 'GetModuleHandleW', wintypes.HMODULE, S)
_types(user, 'RegisterClassW', wintypes.ATOM, ctypes.POINTER(WNDCLASSW))
_types(user, 'UnregisterClassW', B, S, wintypes.HINSTANCE)
_types(user, 'CreateWindowExW', wintypes.HWND, wintypes.DWORD, S, S, wintypes.DWORD, I, I, I, I, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
_types(user, 'DestroyWindow', B, wintypes.HWND)
_types(user, 'DefWindowProcW', LRESULT, wintypes.HWND, U, wintypes.WPARAM, wintypes.LPARAM)
_types(user, 'GetMessageW', B, ctypes.POINTER(wintypes.MSG), wintypes.HWND, U, U)
_types(user, 'TranslateMessage', B, ctypes.POINTER(wintypes.MSG))
_types(user, 'DispatchMessageW', LRESULT, ctypes.POINTER(wintypes.MSG))
_types(user, 'PostMessageW', B, wintypes.HWND, U, wintypes.WPARAM, wintypes.LPARAM)
_types(user, 'PostQuitMessage', None, I)
_types(user, 'RegisterWindowMessageW', U, S)
_types(user, 'SetTimer', ctypes.c_size_t, wintypes.HWND, ctypes.c_size_t, U, ctypes.c_void_p)
_types(user, 'KillTimer', B, wintypes.HWND, ctypes.c_size_t)
_types(user, 'GetSystemMetrics', I, I)
_types(user, 'GetDoubleClickTime', U)
_types(user, 'CreatePopupMenu', wintypes.HMENU)
_types(user, 'AppendMenuW', B, wintypes.HMENU, U, ctypes.c_size_t, S)
_types(user, 'SetMenuDefaultItem', B, wintypes.HMENU, U, U)
_types(user, 'TrackPopupMenu', B, wintypes.HMENU, U, I, I, I, wintypes.HWND, ctypes.c_void_p)
_types(user, 'DestroyMenu', B, wintypes.HMENU)
_types(user, 'EndMenu', B)
_types(user, 'SetForegroundWindow', B, wintypes.HWND)
_types(user, 'CreateIconIndirect', wintypes.HICON, ctypes.POINTER(ICONINFO))
_types(user, 'DestroyIcon', B, wintypes.HICON)
_types(gdi, 'CreateDIBSection', wintypes.HBITMAP, wintypes.HDC, ctypes.POINTER(BITMAPINFOHEADER), U, ctypes.POINTER(ctypes.c_void_p), H, wintypes.DWORD)
_types(gdi, 'CreateBitmap', wintypes.HBITMAP, I, I, U, U, ctypes.c_void_p)
_types(gdi, 'DeleteObject', B, H)
_types(shell, 'Shell_NotifyIconW', B, wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
try: _types(user, 'SetThreadDpiAwarenessContext', H, H)
except AttributeError: pass          # an old Windows

def cut(s, most):
    """At most `most` UTF-16 units, which is what Windows counts, without half a character at the end."""
    b = s.encode('utf-16-le', 'surrogatepass')
    if len(b) <= most * 2: return s
    b = b[:most * 2]
    if 0xD8 <= b[-1] <= 0xDB: b = b[:-2]
    return b.decode('utf-16-le', 'surrogatepass')

def circle(colour, size):
    """A filled circle with a soft edge, as size x size BGRA pixels."""
    rgb = bytes.fromhex(colour[1:]); bgr = rgb[::-1]; out = bytearray(); mid = size / 2; r = mid - 0.5
    spots = [(i + 0.5) / 4 for i in range(4)]          # 4 x 4 points in each pixel
    for y in range(size):
        for x in range(size):
            inside = sum((x + a - mid) ** 2 + (y + b - mid) ** 2 <= r * r for a in spots for b in spots)
            out += bgr + bytes([inside * 255 // 16]) if inside else bytes(4)
    return bytes(out)

def make_icon(colour, size):
    head = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), size, -size, 1, 32); bits = ctypes.c_void_p()          # negative height: top row first
    image = gdi.CreateDIBSection(None, ctypes.byref(head), 0, ctypes.byref(bits), None, 0)
    if not image: return None
    ctypes.memmove(bits, circle(colour, size), size * size * 4)
    mask = gdi.CreateBitmap(size, size, 1, 1, bytes((size + 15) // 16 * 2 * size))
    icon = user.CreateIconIndirect(ctypes.byref(ICONINFO(True, 0, 0, mask, image)))
    gdi.DeleteObject(image); gdi.DeleteObject(mask); return icon

class Tray:
    """The icon, with a thread, hidden window and message loop of its own. `added` says whether the icon is there now."""
    numbers = itertools.count()

    def __init__(self, on):
        self.on, self.hwnd, self.added, self.icons, self.menu_open, self.opened = on, None, False, {}, False, 0
        self.lock, self.now, self.notes = threading.Lock(), ('free', 'Render queue', False), collections.deque(maxlen=3)
        ready = threading.Event(); self.thread = threading.Thread(target=self._run, args=(ready,), daemon=True); self.thread.start(); ready.wait(10)
        atexit.register(self.close)

    def state(self, colour, tip, paused):
        new = (colour, cut(tip, 127), bool(paused))
        with self.lock:
            if new == self.now: return
            self.now = new; self._post(STATE)

    def notify(self, title, text):
        with self.lock: self.notes.append((cut(title, 63), cut(text, 255) or ' ')); self._post(NOTIFY)          # an empty text would show nothing

    def close(self):
        atexit.unregister(self.close)
        with self.lock: self._post(END)
        self.thread.join(5)

    def _post(self, message):
        if self.hwnd: user.PostMessageW(self.hwnd, message, 0, 0)          # without a window it would go to the calling thread

    def _run(self, ready):
        name = f'RenderQueueTray-{os.getpid()}-{next(self.numbers)}'; instance = kernel.GetModuleHandleW(None)
        try:
            if hasattr(user, 'SetThreadDpiAwarenessContext'): user.SetThreadDpiAwarenessContext(H(-4))          # or a scaled screen gets a small icon, blown up
            size = user.GetSystemMetrics(49) or 16          # SM_CXSMICON
            self.icons = {k: make_icon(v, size) for k, v in COLOURS.items()}
            self.restarted = user.RegisterWindowMessageW('TaskbarCreated')
            self.proc = WNDPROC(self._message)          # kept: Windows calls it for as long as the window lives
            user.RegisterClassW(ctypes.byref(WNDCLASSW(proc=self.proc, instance=instance, name=name)))
            # hidden but not message-only: TaskbarCreated is sent to top-level windows only
            self.hwnd = user.CreateWindowExW(0, name, 'Render queue icon', 0, 0, 0, 0, 0, None, None, instance, None)
            if not self.hwnd: return
            self._add(); ready.set(); msg = wintypes.MSG()
            while user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0: user.TranslateMessage(ctypes.byref(msg)); user.DispatchMessageW(ctypes.byref(msg))
        finally:
            with self.lock: self.hwnd = None
            user.UnregisterClassW(name, instance)
            for icon in self.icons.values(): user.DestroyIcon(icon)
            ready.set()

    def _data(self, flags=0):
        d = NOTIFYICONDATAW(size=ctypes.sizeof(NOTIFYICONDATAW), hwnd=self.hwnd, id=1, flags=flags, message=ICON, version=4)
        with self.lock: colour, tip, _ = self.now
        d.icon, d.tip = self.icons.get(colour), tip; return d

    def _add(self):
        d = self._data(0x01 | 0x02 | 0x04 | 0x80)          # message, icon, tip, and show the tip
        # changing first: after a slow sign-in the icon can be there although adding it said that it failed
        self.added = bool(shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(d)) or shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(d)))
        if not self.added: user.SetTimer(self.hwnd, 1, RETRY, None); return
        user.KillTimer(self.hwnd, 1); shell.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(d)); self._notes()

    def _notes(self):
        while self.added:
            with self.lock:
                if not self.notes: return
                title, text = self.notes.popleft()
            d = self._data(0x10 | 0x80); d.title, d.info, d.infoflags = title, text, 0x80          # not during quiet hours
            shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(d))

    def _act(self, command):
        if command in ACTS: self.on.put(ACTS[command])

    def _click(self):
        # a double click, and the Enter key, arrive as two selections: one 'open' for them
        if time.monotonic() - self.opened > user.GetDoubleClickTime() / 1000: self.opened = time.monotonic(); self._act(OPEN)

    def _popup(self, x, y):
        with self.lock: paused = self.now[2]
        menu = user.CreatePopupMenu()
        for command, label in ((OPEN, 'Open'), (RESUME, 'Resume') if paused else (PAUSE, 'Pause'), (QUIT, 'Quit')): user.AppendMenuW(menu, 0, command, label)
        user.SetMenuDefaultItem(menu, OPEN, False)
        self.menu_open = True; user.SetForegroundWindow(self.hwnd)          # without this and the empty message the menu does not close
        user.TrackPopupMenu(menu, 0x02 | 0x20, x, y, 0, self.hwnd, None)          # right button too, above the taskbar; the choice comes as WM_COMMAND
        self.menu_open = False; self._post(0); user.DestroyMenu(menu)

    def _message(self, hwnd, message, wparam, lparam):
        if message == ICON:
            event = lparam & 0xFFFF
            if event in (NIN_SELECT, NIN_KEYSELECT): self._click()
            elif event == NIN_BALLOONUSERCLICK: self._act(OPEN)
            elif event == WM_CONTEXTMENU and not self.menu_open: self._popup(ctypes.c_short(wparam & 0xFFFF).value, ctypes.c_short(wparam >> 16 & 0xFFFF).value)
        elif message == WM_COMMAND: self._act(wparam & 0xFFFF)
        elif message == STATE:
            if self.added and shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._data(0x02 | 0x04 | 0x80))): return 0
            self._add()
        elif message == NOTIFY: self._notes()
        elif message == WM_TIMER or message == self.restarted: self._add()
        elif message == END:
            if self.menu_open: user.EndMenu()
            shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data())); self.added = False; user.DestroyWindow(hwnd)
        elif message == WM_CLOSE: pass          # only close() ends it, or the program would run on with no icon
        elif message == WM_DESTROY: user.PostQuitMessage(0)
        else: return user.DefWindowProcW(hwnd, message, wparam, lparam)
        return 0

def starts_at_sign_in():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k: winreg.QueryValueEx(k, RUN_VALUE); return True
    except FileNotFoundError: return False

def start_at_sign_in(on):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            pythonw = shutil.which('pythonw') or str(Path(sys.executable).with_name('pythonw.exe'))
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, f'"{os.path.abspath(pythonw)}" "{Path(__file__).resolve().with_name("render_window.py")}" --hidden')
        elif starts_at_sign_in(): winreg.DeleteValue(k, RUN_VALUE)
