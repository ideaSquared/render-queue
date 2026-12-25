"""The icon and the sign-in setting. Works with or without a taskbar: the window gets its messages from here, never from a real click."""
import ctypes, queue, threading, time, unittest, winreg
from ctypes import wintypes
from unittest import mock
import render_tray as rt

rt._types(rt.user, 'SendMessageW', rt.LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
rt._types(rt.user, 'IsWindow', wintypes.BOOL, wintypes.HWND)
rt._types(rt.user, 'GetIconInfo', wintypes.BOOL, wintypes.HICON, ctypes.POINTER(rt.ICONINFO))
rt._types(rt.gdi, 'GetBitmapBits', wintypes.LONG, wintypes.HBITMAP, wintypes.LONG, ctypes.c_void_p)

class Icon(unittest.TestCase):
    def setUp(self): self.on = queue.Queue(); self.tray = rt.Tray(self.on); self.addCleanup(self.tray.close)

    def send(self, message, wparam=0, lparam=0): rt.user.SendMessageW(self.tray.hwnd, message, wparam, lparam)          # returns once it has been handled

    def got(self):
        out = []
        while not self.on.empty(): out.append(self.on.get())
        return out

    def test_twice_in_a_row_and_nothing_left(self):
        before = threading.active_count() - 1          # without setUp's
        self.tray.close()
        for _ in range(2):
            tray = rt.Tray(self.on); hwnd = tray.hwnd; self.assertTrue(rt.user.IsWindow(hwnd))
            for colour in rt.COLOURS: tray.state(colour, colour * 100, colour == 'paused')
            tray.close(); tray.close(); tray.state('busy', 'late', False)
            self.assertFalse(tray.thread.is_alive()); self.assertFalse(rt.user.IsWindow(hwnd)); self.assertFalse(tray.added)
        self.assertEqual(threading.active_count(), before)

    def test_clicks(self):
        self.send(rt.ICON, 0, rt.NIN_SELECT | 1 << 16); self.send(rt.ICON, 0, rt.NIN_SELECT | 1 << 16)          # a double click
        self.assertEqual(self.got(), ['open'])
        self.tray.opened = 0; self.send(rt.ICON, 0, rt.NIN_KEYSELECT); self.send(rt.ICON, 0, rt.NIN_BALLOONUSERCLICK)
        self.assertEqual(self.got(), ['open', 'open'])
        self.send(rt.ICON, 0, 0x200); self.send(rt.WM_CLOSE); self.assertEqual(self.got(), []); self.assertTrue(rt.user.IsWindow(self.tray.hwnd))

    def test_menu_commands(self):
        for command in (rt.OPEN, rt.PAUSE, rt.RESUME, rt.QUIT, 99): self.send(rt.WM_COMMAND, command)
        self.assertEqual(self.got(), ['open', 'pause', 'resume', 'quit'])

    def test_right_click_asks_for_the_menu_where_it_was(self):
        with mock.patch.object(self.tray, '_popup') as popup: self.send(rt.ICON, (-5 & 0xFFFF) | 700 << 16, rt.WM_CONTEXTMENU)
        popup.assert_called_once_with(-5, 700)

    def test_menu_says_pause_or_resume(self):
        for paused, word in ((False, 'Pause'), (True, 'Resume')):
            self.tray.state('free', 'x', paused)
            with mock.patch.object(rt.user, 'TrackPopupMenu') as show, mock.patch.object(rt.user, 'SetForegroundWindow'), mock.patch.object(rt.user, 'AppendMenuW') as add:
                self.tray._popup(0, 0)
            self.assertEqual([c.args[3] for c in add.call_args_list], ['Open', word, 'Quit']); show.assert_called_once()

    def test_the_icon_comes_back(self):
        with mock.patch.object(rt.shell, 'Shell_NotifyIconW', return_value=0) as call:          # no taskbar
            self.send(self.tray.restarted); self.assertFalse(self.tray.added)
            self.tray.notify('t', 'kept until there is an icon'); self.send(rt.WM_TIMER, 1)
            call.return_value = 1; call.reset_mock(); self.send(self.tray.restarted)
            self.assertTrue(self.tray.added); self.assertFalse(self.tray.notes); self.assertGreaterEqual(call.call_count, 3)

    def test_long_texts(self):
        with mock.patch.object(rt.shell, 'Shell_NotifyIconW', return_value=1) as call:
            self.send(self.tray.restarted); call.reset_mock()
            self.tray.state('busy', 'a' * 126 + '\U0001F600' * 9, False); self.send(0)
            self.tray.notify('b' * 200, '\U0001F600' * 200)
            for _ in range(100):
                if call.call_count >= 2: break
                time.sleep(0.01)
        sent = [c.args[1]._obj for c in call.call_args_list]
        self.assertEqual(sent[0].tip, 'a' * 126); self.assertEqual(sent[-1].title, 'b' * 63); self.assertEqual(sent[-1].info, '\U0001F600' * 127)

class Drawing(unittest.TestCase):
    def test_cut(self):
        self.assertEqual(rt.cut('abc', 3), 'abc'); self.assertEqual(rt.cut('abcd', 3), 'abc')
        self.assertEqual(rt.cut('ab\U0001F600', 3), 'ab'); self.assertEqual(rt.cut('a\U0001F600b', 3), 'a\U0001F600')

    def test_transparent_corner_and_coloured_middle(self):
        for size in (16, 24, 32):
            icon = rt.make_icon(rt.COLOURS['busy'], size); self.assertTrue(icon); info = rt.ICONINFO(); self.assertTrue(rt.user.GetIconInfo(icon, ctypes.byref(info)))
            buf = ctypes.create_string_buffer(size * size * 4); self.assertEqual(rt.gdi.GetBitmapBits(info.colour, len(buf), buf), len(buf))
            middle = (size // 2 * size + size // 2) * 4
            self.assertEqual(buf.raw[3], 0); self.assertEqual(buf.raw[middle:middle + 4], bytes([0x8a, 0xc3, 0x4c, 255]))
            self.assertTrue(any(0 < a < 255 for a in buf.raw[3::4]))          # a soft edge
            rt.gdi.DeleteObject(info.colour); rt.gdi.DeleteObject(info.mask); rt.user.DestroyIcon(icon)

class SignIn(unittest.TestCase):
    KEY = r'Software\RenderQueueTest'          # never the real Run key

    def test_on_and_off(self):
        def gone():
            try: winreg.DeleteKey(winreg.HKEY_CURRENT_USER, self.KEY)
            except FileNotFoundError: pass
        gone(); self.addCleanup(gone)
        with mock.patch.object(rt, 'RUN_KEY', self.KEY):
            self.assertFalse(rt.starts_at_sign_in()); rt.start_at_sign_in(False)
            rt.start_at_sign_in(True); self.assertTrue(rt.starts_at_sign_in())
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.KEY) as k: command = winreg.QueryValueEx(k, rt.RUN_VALUE)[0]
            self.assertRegex(command, r'^"[A-Za-z]:\\[^"]*pythonw[^"]*" "[A-Za-z]:\\[^"]*\\render_window\.py" --hidden$')
            rt.start_at_sign_in(False); self.assertFalse(rt.starts_at_sign_in())

if __name__ == '__main__': unittest.main()
