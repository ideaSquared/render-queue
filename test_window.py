"""Draws the window in each state against its own queue with made-up jobs. It stays hidden and has no icon by the clock."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
import render, render_tray, render_window
from render_window import Window, estimate, on_screen, sums

class Icon:
    def __init__(self): self.said, self.states, self.added = [], [], True
    def notify(self, *a): self.said.append(a)
    def state(self, *a): self.states.append(a)
    def close(self): pass

class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); self.addCleanup(folder.cleanup); self.dir = Path(folder.name); (self.dir / 'logs').mkdir()
        for p in (mock.patch.multiple(render, HERE=self.dir, DONE=self.dir / 'done.jsonl', LOGS=self.dir / 'logs'), mock.patch.object(render_tray, 'RUN_KEY', r'Software\RenderQueueTest\Nothing')):
            p.start(); self.addCleanup(p.stop)

    def window(self):
        w = Window(hidden=True); self.addCleanup(self.close, w); return w

    def close(self, w):
        try: w.w.destroy()
        except render_window.tk.TclError: pass          # it quit already

    def run_job(self, place='', takes=600, ran=120, bar=None, quiet=None, **more):
        """A made-up job that holds its place for real."""
        f = render.take(place); self.addCleanup(os.close, f)
        job = {'project': 'harbour', 'what': f'Harbour film, shot {place or 3}', 'since': time.time() - ran, 'takes': takes, **more}
        if quiet: log = self.dir / 'logs' / f'log{place}.txt'; log.write_text('x'); os.utime(log, (time.time() - quiet,) * 2); job['log'] = str(log)
        render.now(place).write_text(json.dumps(job), encoding='utf8')
        if bar: render.progress(place).write_text(bar, encoding='utf8')

    def wait(self, what='harbour, shot 4', v2=True):
        f = self.dir / f"{time.time_ns()}~1{'v2' if v2 else ''}~600~{what}.ticket"; f.touch(); return f

    def done(self, what='a job', code=0, took=60, ago=0, **more):
        j = {'project': 'harbour', 'what': what, 'since': time.time() - ago - took, 'until': time.time() - ago, 'code': code, 'lane': 'gpu', **more}
        with open(render.DONE, 'a', encoding='utf8') as f: f.write(json.dumps(j) + '\n')

    def texts(self, w):
        w.read(); w.draw(); return '\n'.join(w.c.itemcget(i, 'text') for i in w.c.find_all() if w.c.type(i) == 'text')

class Drawing(Case):
    def test_free_and_mini_free(self):
        w = self.window(); out = self.texts(w); self.assertIn('free', out); self.assertNotIn('Right-click', out)
        w.mode(True); self.assertIn('Free', self.texts(w)); self.assertEqual(int(w.c['height']), 34)

    def test_running_with_and_without_progress(self):
        self.run_job(bar='37 120 picket'); self.run_job('-cpu1', takes=200); self.run_job('-cpu2', takes=None); w = self.window(); out = self.texts(w)
        for s in ('37 of 120', 'estimate', 'Right-click a job'): self.assertIn(s, out)
        self.assertEqual(out.count('estimate'), 1)
        w.mode(True); self.assertIn('+2  Harbour film', self.texts(w))

    def test_waiting_and_card_in_use(self):
        self.wait(); (self.dir / 'busy.txt').touch(); w = self.window(); out = self.texts(w)
        self.assertIn('in use by something else', out); self.assertIn('1   harbour, shot 4', out)
        w.mode(True); self.assertIn('1 waiting', self.texts(w))

    def test_everybody_who_waits_can_be_seen(self):
        for n in range(1, 41): self.wait(f'harbour, shot {n:02}')
        w = self.window(); out = self.texts(w); self.assertIn('and 35 more', out); self.assertNotIn('shot 06', out)
        click = lambda: next(h[1] for h in w.hits if h[1] and h[0][0] == 10 and h[0][1] > 100)()
        with mock.patch.object(w.w, 'winfo_screenheight', return_value=700):          # room for 10 or so
            click(); out = self.texts(w); self.assertIn('shot 10', out); self.assertNotIn('shot 40', out); self.assertIn('scroll for more', out)
            for _ in range(99): w.wheel(mock.Mock(delta=-120))
            out = self.texts(w); self.assertIn('40   harbour, shot 40', out); self.assertNotIn('shot 01', out)
            for _ in range(99): w.wheel(mock.Mock(delta=120))
            self.assertIn('1   harbour, shot 01', self.texts(w))
        with mock.patch.object(w.w, 'winfo_screenheight', return_value=2000):
            out = self.texts(w); self.assertIn('shot 40', out); self.assertNotIn('scroll for more', out)
        click(); self.assertIn('and 35 more', self.texts(w))

    def test_paused(self):
        render.pause(40); w = self.window(); out = self.texts(w); self.assertIn('Paused, starts again in about 40 min', out); self.assertIn('Resume', out)
        self.run_job(); render.pause(); self.assertIn('Paused after this job, until you resume', self.texts(w))
        w.mode(True); self.texts(w)

    def test_stuck(self):
        self.run_job(takes=60, ran=2000, quiet=1500); w = self.window(); self.assertIn('Quiet for 25 min, may be stuck', self.texts(w))

    def test_done_failed_and_stopped(self):
        log = self.dir / 'logs' / 'bad.txt'; log.write_text('boom')
        self.done('fine'); self.done('bad', 1, why='error: boom', log=str(log)); self.done('halted', 130, stopped=True, why='Stopped by you'); self.done('halted too', 130, stopped=True, why='Stopped with a command, from kelp')
        w = self.window(); out = self.texts(w)
        for s in ('✓  fine', '✕  bad', 'error: boom', '■  halted', 'stopped, 1 min', 'Stopped with a command, from kelp'): self.assertIn(s, out)
        self.assertNotIn('Stopped by you', out)
        with mock.patch.object(os, 'startfile') as opened:
            for hit in w.hits[3:]:
                if hit[1] and hit[0][0] == 10 and hit[0][1] > 40: hit[1]()
        opened.assert_called_once_with(str(log))

    def test_today(self):
        self.done('long one', took=600, came=time.time() - 900); self.done('bad', 1); self.done('yesterday', ago=90000)
        w = self.window(); w.read(); w.toggle_today(); out = self.texts(w)
        for s in ('1 done    1 failed    0 stopped', 'Longest waits', 'Unity holds are not counted'): self.assertIn(s, out)
        self.assertNotIn('DONE', out)

class Menus(Case):
    def entries(self, m): return [(m.entrycget(i, 'label'), str(m.entrycget(i, 'state'))) for i in range(m.index('end') + 1) if m.type(i) != 'separator']

    def test_menu_keeps_its_own_job(self):
        first, second = self.wait('p, first'), self.wait('p, second'); w = self.window(); m = w.waiting_menu(second); first.unlink(); w.read(); w.draw(); m.invoke(0)
        self.assertTrue((self.dir / f'{second.name}.first').exists())

    def test_old_jobs_cannot_be_changed(self):
        t = self.wait(v2=False); w = self.window()
        self.assertEqual({s for _, s in self.entries(w.waiting_menu(t))}, {'disabled'}); self.assertEqual(self.entries(w.running_menu({}))[0][1], 'disabled')

    def test_stop_asks_first_and_right_click_finds_the_job(self):
        self.run_job(stops=True); w = self.window(); w.read(); w.draw()
        with mock.patch.object(w, 'popup') as popup: w.hit(100, 80, 2)()
        m = popup.call_args[0][0]; self.assertEqual(m.type(0), 'cascade'); sub = w.w.nametowidget(m.entrycget(0, 'menu')); self.assertEqual(sub.entrycget(0, 'label'), 'Yes, stop it')
        sub.invoke(0); self.assertTrue((self.dir / 'stop.json').exists())

    def test_pause_and_app_menus(self):
        w = self.window(); w.pause_menu().invoke(1); self.assertAlmostEqual(render.paused()['until'], time.time() + 3600, delta=5)
        self.assertEqual([l for l, _ in self.entries(w.app_menu(show=False))], ['Start at sign-in', 'Quit'])
        w.mode(True); self.assertIn('Full window', [l for l, _ in self.entries(w.app_menu(show=False))])

class Logic(Case):
    def test_failure_is_told_once_and_old_ones_never(self):
        self.done('old', 1); w = self.window(); self.assertEqual(w.news(render.past(50), False, time.time()), [])
        self.done('new', 1, why='boom'); self.done('halted', 130, stopped=True)
        self.assertEqual(w.news(render.past(50), False, time.time()), [('Failed: new', 'harbour: boom')]); self.assertEqual(w.news(render.past(50), False, time.time()), [])

    def test_empty_queue_is_told_only_after_a_long_spell(self):
        w = self.window(); at = time.time(); w.news([], True, at); self.assertEqual(w.news([], False, at + 100), [])
        w.news([], True, at + 200); self.done('a'); self.done('b', 1)
        w.news(render.past(50), True, at + 300); self.assertEqual(w.news([], False, at + 390), [('Render queue', 'Queue is empty: 1 job done, 1 failed')])
        self.assertEqual(w.news([], False, at + 900), [])

    def test_icon_state_and_close_to_icon(self):
        w = self.window(); w.tray = icon = Icon(); w.refresh(); self.assertEqual(icon.states[-1][0], 'free')
        self.done('bad', 1); w.refresh(); self.assertEqual(icon.states[-1][0], 'failed'); w.look(); w.refresh(); self.assertEqual(icon.states[-1][0], 'free')
        self.wait(); w.refresh(); self.assertEqual(icon.states[-1][0], 'busy'); render.pause(); w.refresh(); self.assertEqual((icon.states[-1][0], icon.states[-1][2]), ('paused', True))
        icon.said.clear(); w.hide(); w.hide(); self.assertEqual(len(icon.said), 1); self.assertTrue(w.load()['told'])

    def test_without_an_icon_it_is_never_out_of_reach(self):
        w = self.window(); w.tray = icon = Icon(); icon.added = False
        with mock.patch.object(w.w, 'iconify') as small, mock.patch.object(w.w, 'withdraw') as gone, mock.patch.object(w, 'show') as show:
            w.hide(); small.assert_called_once(); gone.assert_not_called(); w.unless_icon(); show.assert_called_once()
        self.assertEqual(icon.said, [])

    def test_clicks_on_the_icon(self):
        w = self.window(); w.events.put('pause'); w.poll(); self.assertTrue(render.paused()); w.events.put('resume'); w.poll(); self.assertIsNone(render.paused())
        with mock.patch.object(w, 'show') as show:
            w.poll(); show.assert_not_called(); (self.dir / 'window.show').touch(); w.poll(); show.assert_called_once()
        w.events.put('quit'); w.poll(); self.assertRaises(render_window.tk.TclError, w.w.winfo_exists)

    def test_settings(self):
        (self.dir / 'window.json').write_text('{broken'); w = self.window(); self.assertEqual(w.cfg, {'mini': False, 'told': False, 'full': None, 'strip': None})
        (self.dir / 'window.json').write_text('{"mini": true, "full": [1, "x"], "strip": [5, 6]}'); self.assertEqual(w.load(), {'mini': True, 'told': False, 'full': None, 'strip': [5, 6]})

    def test_off_screen(self):
        screen = (-1920, 0, 3840, 1080)
        self.assertTrue(on_screen(-1900, 40, 400, screen)); self.assertTrue(on_screen(1500, 40, 400, screen))
        for x, y in ((2500, 40), (-2400, 40), (100, -200), (100, 1070)): self.assertFalse(on_screen(x, y, 400, screen))

    def test_estimate_never_looks_done(self):
        self.assertEqual(estimate({'since': time.time() - 9999, 'takes': 10}), .95); self.assertAlmostEqual(estimate({'since': time.time() - 30, 'takes': 60}), .5, 1); self.assertIsNone(estimate({'since': 0, 'takes': None}))

    def test_a_job_that_runs_far_too_long_is_told_once(self):
        self.run_job(takes=100, ran=700); self.wait(); w = self.window(); w.slow.clear(); (title, text), = w.late(); self.assertIn('Still running: Harbour film', title); self.assertIn('expected 1 min. 1 waiting', text); self.assertEqual(w.late(), [])

    def test_the_window_makes_room_for_a_new_version(self):
        w = self.window(); self.assertIsNone(w.again); (self.dir / 'window.new').touch()
        with mock.patch.object(w, 'quit') as quit_: w.poll()
        quit_.assert_called_once(); self.assertEqual(w.again, ['--hidden'])

    def test_day_sums(self):
        e = lambda p, took, code=0, **m: {'project': p, 'what': p, 'since': 1000, 'until': 1000 + took, 'code': code, **m}
        day = [e('a', 10, came=990), e('b', 100, 1, lane='gpu', came=900), e('a', 30, 130, stopped=True), e('c', 500, lane='cpu', came=600), e('d', 5, came=999)]
        self.assertEqual(sums(day), (3, 1, 1, [('b', 100), ('a', 40), ('d', 5)], [(400, 'c'), (100, 'b'), (10, 'a')]))

    def test_second_start_asks_the_open_window_to_show(self):
        only = open(self.dir / 'window.lock', 'w'); self.addCleanup(only.close); render_window.msvcrt.locking(only.fileno(), render_window.msvcrt.LK_NBLCK, 1)
        p = subprocess.run([sys.executable, render_window.__file__], env={**os.environ, 'RENDER_QUEUE_DIR': str(self.dir)}, timeout=20)
        self.assertEqual(p.returncode, 0); self.assertTrue((self.dir / 'window.show').exists())

if __name__ == '__main__': unittest.main()
