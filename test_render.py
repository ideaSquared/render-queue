"""Runs render.py as people do, each test against its own empty queue, never the PC's real one."""
import contextlib, ctypes, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
import render
from render import why

RENDER = str(Path(__file__).with_name('render.py'))

class Queue(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); self.addCleanup(folder.cleanup); self.dir = Path(folder.name)
        self.env = {**os.environ, 'RENDER_QUEUE_DIR': folder.name, 'RENDER_SMI': 'no-such-smi'}; self.env.pop('RENDER_TURN', None)          # or a test run from inside a turn would skip the queue
        for name, path in (('HERE', self.dir), ('DONE', self.dir / 'done.jsonl'), ('LOGS', self.dir / 'logs')):          # for what the test itself asks
            patch = mock.patch.object(render, name, path); patch.start(); self.addCleanup(patch.stop)

    def start(self, *args, folder=None):
        p = subprocess.Popen([sys.executable, RENDER, *args], env=self.env, cwd=folder or self.dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True); self.addCleanup(p.stdout.close); self.addCleanup(p.kill); return p

    def finish(self, p):
        try: return p.communicate(timeout=60)[0]
        finally: p.kill()

    def test_passes_on_arguments_output_and_exit_code(self):
        p = self.start('-n', 'a job', sys.executable, '-c', 'import sys; print(sys.argv[1:]); sys.exit(3)', 'a b', '--x')
        self.assertIn("['a b', '--x']", self.finish(p)); self.assertEqual(p.returncode, 3)

    def test_status_says_why_a_job_failed(self):
        self.finish(self.start('-n', 'bad job', sys.executable, '-c', "print('error: boom'); raise SystemExit(1)"))
        out = self.finish(self.start('status')); self.assertIn('bad job', out); self.assertIn('error: boom', out)

    def most_at_once(self, *lane):
        """Starts three jobs together and gives back how many ran at the same time."""
        job = 'import sys, time; from pathlib import Path; a = time.time(); time.sleep(2); Path(sys.argv[1]).write_text(f"{a} {time.time()}")'
        jobs = [self.start(*lane, '-n', f'job {i}', sys.executable, '-c', job, str(self.dir / f'{i}.times')) for i in range(3)]
        for p in jobs: self.finish(p); self.assertEqual(p.returncode, 0)
        times = [tuple(map(float, f.read_text().split())) for f in self.dir.glob('*.times')]; self.assertEqual(len(times), 3)
        return max(sum(a <= start < b for a, b in times) for start, _ in times)

    def until(self, check):
        end = time.monotonic() + 20
        while not (got := check()):
            self.assertLess(time.monotonic(), end, 'it did not happen'); time.sleep(.1)
        return got

    def command(self, *args, folder=None):
        p = self.start(*args, folder=folder); out = self.finish(p); return p.returncode, out

    def done(self): return {j['what']: j for j in render.past()}

    def test_graphics_card_runs_one_at_a_time(self): self.assertEqual(self.most_at_once(), 1)
    def test_processor_runs_two_at_most(self): self.assertLessEqual(self.most_at_once('--cpu'), 2)

    def test_pause_holds_a_job_until_resume(self):
        render.pause(); p = self.start('-n', 'patient', sys.executable, '-c', 'print(1)')
        self.assertIn('waiting. The queue is paused', p.stdout.readline()); self.assertEqual(render.running('gpu'), []); self.assertEqual(render.starts('gpu'), [None])
        self.assertIn('Paused until resume', self.command('status')[1])
        self.assertEqual(self.command('resume')[0], 0); self.assertIn('my turn', self.finish(p)); self.assertEqual(p.returncode, 0)

    def test_a_timed_pause_ends_by_itself(self):
        self.assertEqual(self.command('pause', '0.04')[0], 0); self.assertIsNotNone(render.paused())
        code, out = self.command('--cpu', '-n', 'later', sys.executable, '-c', 'pass')
        self.assertEqual(code, 0); self.assertIn('paused until', out); self.assertIsNone(render.paused()); j = self.done()['later']; self.assertGreater(j['since'] - j['came'], 1)

    def test_stop_command_ends_the_job_and_its_grandchild(self):
        pid = self.dir / 'pid'; (self.dir / 'other').mkdir()
        job = 'import subprocess, sys, time; from pathlib import Path; p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)'
        p = self.start('-n', 'Long Shot', sys.executable, '-c', job, str(pid))
        self.until(lambda: pid.exists() and pid.read_text())
        k = ctypes.windll.kernel32; k.OpenProcess.restype = ctypes.c_void_p; child = ctypes.c_void_p(k.OpenProcess(0x100000, False, int(pid.read_text()))); self.addCleanup(k.CloseHandle, child)
        after = self.start('-n', 'next one', sys.executable, '-c', 'pass')
        code, out = self.command('stop', self.dir.name.upper(), 'shot', 'LONG', folder=self.dir / 'other'); self.assertEqual(code, 0, out); self.assertIn('asked to stop', out)          # words from project and name, in any case
        out = self.finish(p); self.assertEqual(p.returncode, 130); self.assertIn('stopped with a command, from other. Do not start it again unless the user asks.', out)
        self.assertEqual(k.WaitForSingleObject(child, 10000), 0, 'the grandchild lives')
        self.finish(after); self.assertEqual(after.returncode, 0)
        j = self.done()['Long Shot']; self.assertEqual((j['code'], j['why'], j['stopped']), (130, 'Stopped with a command, from other', True))
        self.assertIsNone(render.known(self.dir.name, 'Long Shot')); self.assertNotIn('Failed', self.command('status')[1]); self.assertFalse((self.dir / 'stop.json').exists())

    def held(self, pid_file):
        """A handle on the process whose number a job wrote down, to see it end."""
        self.until(lambda: pid_file.exists() and pid_file.read_text()); k = ctypes.windll.kernel32; k.OpenProcess.restype = ctypes.c_void_p
        h = ctypes.c_void_p(k.OpenProcess(0x100000, False, int(pid_file.read_text()))); self.addCleanup(k.CloseHandle, h); return lambda ms: not h.value or k.WaitForSingleObject(h, ms) == 0          # no handle: it is gone already

    LEAVES = 'import subprocess, sys, time; from pathlib import Path; p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(float(sys.argv[2]))'

    def test_stop_works_from_a_venv(self):
        """A venv's python.exe is only a starter, and what it starts leaves the Windows job."""
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', self.dir / 'venv'], check=True); python = str(self.dir / 'venv/Scripts/python.exe'); pid = self.dir / 'pid'
        p = subprocess.Popen([python, RENDER, '-n', 'from a venv', python, '-c', self.LEAVES, str(pid), '60'], env=self.env, cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True); self.addCleanup(p.stdout.close); self.addCleanup(p.kill)
        gone = self.held(pid); self.assertFalse(gone(0)); self.assertEqual(self.command('stop', 'venv')[0], 0); self.finish(p); self.assertEqual(p.returncode, 130); self.assertTrue(gone(0), 'the turn was given back too early')

    def test_what_a_job_leaves_behind_ends_with_it(self):
        pid = self.dir / 'pid'; code, _ = self.command('-n', 'messy', sys.executable, '-c', self.LEAVES, str(pid), '1.5'); self.assertEqual(code, 0); self.assertTrue(self.held(pid)(0))

    def test_the_next_job_ends_what_a_killed_queue_script_left(self):
        pid = self.dir / 'pid'; p = self.start('--cpu', '-n', 'killed', sys.executable, '-c', self.LEAVES, str(pid), '60'); gone = self.held(pid); time.sleep(.3); p.kill(); p.wait()
        code, out = self.command('-n', 'next', sys.executable, '-c', 'pass'); self.assertEqual(code, 0, out); self.assertTrue(gone(0), out); self.assertEqual(list(self.dir.glob('held*')), [])

    def test_a_number_that_is_somebody_elses_now_is_left_alone(self):
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); self.addCleanup(p.wait); self.addCleanup(p.kill)
        render.held('').write_text(json.dumps({'at': 0, 'held': [[p.pid, 12345], [os.getpid(), 1]]})); render.sweep(''); self.assertIsNone(p.poll())

    def frozen(self, name, job, *args):
        """Runs a job in a queue that calls a job frozen after 3 seconds."""
        return self.changed('render.FROZEN = 3', '-n', name, '-m', '0.01', sys.executable, '-c', job, *args)

    def changed(self, setting, *args):
        p = subprocess.Popen([sys.executable, '-c', f'import sys, render; {setting}; sys.exit(render.main(sys.argv[1:]))', *args], env={**self.env, 'PYTHONPATH': str(Path(RENDER).parent)}, cwd=self.dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(p.stdout.close); self.addCleanup(p.kill); out = self.finish(p); return p.returncode, out

    def test_a_frozen_job_is_stopped(self):
        self.env['RENDER_SMI'] = self.smi('10, 2048'); pid = self.dir / 'pid'; code, out = self.frozen('ice', self.LEAVES, str(pid), '60'); self.assertEqual(code, 124, out); self.assertIn('Frozen', out); self.assertTrue(self.held(pid)(0))
        j = self.done()['ice']; self.assertEqual(j['code'], 124); self.assertNotIn('stopped', j); self.assertIn('Frozen', self.command('status')[1]); self.assertIn('had 2.0 GB of memory free', j['why'])

    def test_a_silent_job_that_works_is_left_alone(self): self.assertEqual(self.frozen('busy', 'import time; end = time.time() + 8\nwhile time.time() < end: pass')[0], 0)
    def test_a_job_that_talks_is_left_alone(self): self.assertEqual(self.frozen('chatty', 'import time\nfor i in range(8): print(i, flush=True); time.sleep(1)')[0], 0)

    def test_the_window_stops_a_hold_and_an_old_stop_file_does_nothing(self):
        p = self.start('-n', 'filming', 'hold', '1'); job = self.until(lambda: render.running('gpu'))[0]
        self.assertTrue(job['stops']); self.assertIsNone(job['quiet'])
        (self.dir / 'stop.json').write_text(json.dumps({'since': job['since'] - 100})); time.sleep(1.2); self.assertIsNone(p.poll())
        self.assertTrue(render.stop(job)); out = self.finish(p); self.assertEqual(p.returncode, 130); self.assertIn('the user stopped this job in the queue window', out); self.assertEqual(render.past(), [])

    def test_move_to_the_top_and_remove(self):
        holder = self.start('-n', 'holder', 'hold', '1'); self.until(lambda: render.running('gpu'))
        one, two, three = (self.start('-n', f'alpha {n}', sys.executable, '-c', 'pass') for n in ('one', 'two', 'three:x'))
        self.until(lambda: len(render.tickets('gpu')) == 3)
        for args, code in ((['remove', 'alpha'], 1), (['first', 'nothing'], 1), (['stop', 'alpha'], 1), (['remove'], 2), (['stop'], 2)):
            got, out = self.command(*args); self.assertEqual(got, code, out)
            if args == ['remove', 'alpha']: self.assertIn('more than one job matches', out); self.assertIn('alpha two', out)
        self.assertEqual(len(render.tickets('gpu')), 3); self.assertIsNone(holder.poll())
        self.assertEqual(self.command('first', 'THREE:x')[0], 0); self.assertIn('three', render.tickets('gpu')[0][2])
        time.sleep(.05); render.move_first(next(t[3] for t in render.tickets('gpu') if 'two' in t[2])); self.assertIn('two', render.tickets('gpu')[0][2])          # the newest mark goes first
        self.assertEqual(self.command('remove', 'alpha', 'one')[0], 0); out = self.finish(one); self.assertEqual(one.returncode, 130); self.assertIn('taken out of the queue with a command, from', out)
        render.remove(next(t[3] for t in render.tickets('gpu') if 'three' in t[2])); out = self.finish(three); self.assertEqual(three.returncode, 130); self.assertIn('the user took this job out', out)
        self.assertEqual(self.command('stop', 'holder')[0], 0); self.finish(two); self.assertEqual(two.returncode, 0)
        self.assertEqual(list(self.dir.glob('*ticket*')), [])

    def smi(self, says):
        fake = self.dir / 'smi.cmd'; fake.write_text(f'@echo {says}\n'); return str(fake)

    def test_projects_with_priority_go_first(self):
        now = time.time_ns()
        for i, (name, takes) in enumerate((('films, a', 10), ('garden, b', 10), ('harbour, c', 600), ('harbour side, d', 10))): (self.dir / f'{now + i}~{i}v2~{takes}~{name}.ticket').touch()
        def order(): return [t[2] for t in render.tickets('gpu')]
        self.assertEqual(order(), ['films, a', 'garden, b', 'harbour side, d', 'harbour, c'])
        self.assertIn('goes first: Harbour, garden', self.command('priority', 'Harbour', 'garden')[1]); self.assertEqual(order(), ['harbour, c', 'garden, b', 'films, a', 'harbour side, d'])
        render.move_first(next(self.dir.glob('*films*'))); self.assertEqual(order()[0], 'films, a')          # the user's own hand counts for more
        self.assertIn('no project has priority', self.command('priority', 'none')[1]); self.assertEqual(order()[1:], ['garden, b', 'harbour side, d', 'harbour, c'])

    def test_a_busy_card_holds_a_job_unless_it_is_moved_to_the_top(self):
        self.env['RENDER_SMI'] = self.smi('90, 8000'); p = self.start('-n', 'card job', sys.executable, '-c', 'pass')
        self.assertIn('in use by something else', p.stdout.readline()); self.assertTrue(render.card_busy()); self.assertEqual(render.running('gpu'), [])
        render.move_first(render.tickets('gpu')[0][3]); self.finish(p); self.assertEqual(p.returncode, 0)

    def test_what_counts_as_a_busy_card(self):
        for says, busy in (('10, 8000', False), ('10, 8000, 100, 0', False), ('10, 8000, [N/A], [N/A]', False), ('90, 8000', True), ('10, 500', True), ('[N/A], 8000', False)):
            with mock.patch.dict(os.environ, RENDER_SMI=self.smi(says)): self.assertEqual(bool(render.in_use()), busy, says)
        with mock.patch.dict(os.environ, RENDER_SMI='no-such-smi'): self.assertFalse(render.in_use())

    def used(self, what, card, code=0): render.note({'project': self.dir.name, 'what': what, 'since': 0, 'until': time.time(), 'code': code, 'card': card})

    def test_what_a_job_needs_comes_from_its_last_runs(self):
        self.used('film, part 1 of 3', 7000)
        for mb in (3000, 4000, 3500): self.used('film, part 2 of 3', mb)
        self.used('film, part 3 of 3', 6000, code=1); self.used('other', 5000); render.note({'project': self.dir.name, 'what': 'film, part 1 of 3', 'since': 0, 'until': time.time(), 'code': 0})          # the last one is from an older render.py
        self.assertEqual(render.needs(self.dir.name, 'film, part 3 of 12'), 4000); self.assertEqual(render.needs('elsewhere', 'film, part 3 of 12'), 0)
        self.assertEqual(render.needs(self.dir.name, 'a new name'), 4000)          # the middle one of 7000, 3000, 4000, 3500 and 5000

    def test_a_job_waits_for_the_memory_it_used_before(self):
        self.env['RENDER_SMI'] = self.smi('10, 3000'); self.used('big 1', 5000); p = self.start('-n', 'big 2', sys.executable, '-c', 'pass')
        said = p.stdout.readline(); self.assertIn('has 2.9 GB of memory free, the next job needs about 4.9 GB', said); self.assertIn('has 2.9 GB', self.command('status')[1]); self.assertEqual(render.running('gpu'), [])
        self.smi('10, 6000'); self.finish(p); self.assertEqual(p.returncode, 0)

    def test_it_does_not_wait_for_memory_for_ever(self):
        self.env['RENDER_SMI'] = self.smi('10, 3000'); self.used('big 1', 5000)
        code, out = self.changed('render.PATIENCE = 1', '-n', 'big 2', sys.executable, '-c', 'import time; time.sleep(2)'); self.assertEqual(code, 0, out); self.assertIn('needs about', out)
        self.assertLessEqual(self.done()['big 2']['card'], 3000)          # so the next one does not wait for more than was enough

    def test_a_card_that_does_not_answer_holds_a_job(self):
        slow = self.dir / 'slow.cmd'; slow.write_text('@ping -n 4 127.0.0.1 >nul\n')
        with mock.patch.dict(os.environ, RENDER_SMI=str(slow)), mock.patch.object(render, 'ANSWER', .3): self.assertIn('does not answer', render.in_use())

    def test_a_job_goes_on_when_its_terminal_is_gone(self):
        end = self.dir / 'end'; job = 'import sys; from pathlib import Path\nfor i in range(40): print("x" * 20000, flush=True)\nPath(sys.argv[1]).write_text("done")'
        p = self.start('-n', 'alone', sys.executable, '-c', job, str(end)); self.assertIn('my turn', p.stdout.readline()); p.stdout.close(); self.assertEqual(p.wait(30), 0); self.assertTrue(end.exists()); self.assertEqual(self.done()['alone']['code'], 0)

    def test_a_broken_line_does_not_lose_the_history(self):
        self.used('good', 1); f = open(render.DONE, 'a'); f.write('{"what": \n[1]\n'); f.close(); self.used('later', 1); self.assertEqual([j['what'] for j in render.past()], ['good', 'later'])

    def test_a_full_disk_does_not_change_how_a_job_ended(self):
        with mock.patch('builtins.open', side_effect=OSError(28, 'No space left on device')), mock.patch.object(render, 'say') as say: render.note({'code': 0, 'until': 0}); say.assert_called_once()

    def test_time_asleep_is_not_idle_time(self):
        tree = render.Tree(os.getpid()); tree.idle(); tree.next -= 3600; tree.since -= 3600; self.assertLess(tree.idle(), 60)

    def test_work_of_a_program_outside_the_queue_counts(self):
        own = self.dir / 'outside.exe'; shutil.copy(Path(os.environ['SystemRoot']) / 'System32/ping.exe', own); p = subprocess.Popen([own, '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL); self.addCleanup(p.wait); self.addCleanup(p.kill)
        me = render.Tree(os.getpid(), helper='Outside'); self.assertEqual(me.helpers, [p.pid]); self.assertGreaterEqual(me.helped(), 0)
        with mock.patch.object(me, 'helped', return_value=9e7): me.since -= 500; self.assertLess(me.idle(), 5)
        code, out = self.changed('render.FROZEN = 3; render.Tree.helped = lambda t: __import__("time").time() * 1e7 if t.helper == "unity" else 0', '-n', 'asks Unity', '-m', '0.01', '--with', 'Unity.exe', sys.executable, '-c', 'import time; time.sleep(9)'); self.assertEqual(code, 0, out)

    def test_the_most_memory_that_all_its_processes_had(self):
        with mock.patch.object(render, 'card_users', side_effect=[render.collections.Counter({os.getpid(): n, -1: 9000}) for n in (100, 700, 300)]):
            tree = render.Tree(os.getpid())
            for _ in range(3): tree.next = 0; tree.idle()
        self.assertEqual(tree.card, 700)

    def test_the_real_counters_do_not_fail(self): self.assertIsInstance(render.card_users(), dict); self.assertIn('python', render.program(os.getpid()).casefold()); self.assertIsInstance(render.most_used(), str)

    def test_old_tickets_and_an_old_now_file(self):
        old = self.dir / f'{time.time_ns()}~1~x~old, job.ticket'; new = self.dir / f'{time.time_ns()}~2v2~x~new, job.ticket'
        old.write_text(''); mine = os.open(new, os.O_CREAT | os.O_WRONLY | os.O_TEMPORARY); self.addCleanup(os.close, mine)
        self.assertTrue(new.exists())          # or its marks would be cleared away while it waits
        self.assertEqual([render.can_change(f) for f in (old, new)], [False, True]); render.move_first(old); render.remove(old); self.assertEqual(list(self.dir.glob('*.ticket.*')), [])
        render.move_first(new); self.assertEqual([t[2] for t in render.tickets('gpu')], ['new, job', 'old, job'])
        f = render.take(''); self.addCleanup(os.close, f); render.now('').write_text(json.dumps({'project': 'p', 'what': 'w', 'since': time.time() - 5}))
        job = render.running('gpu')[0]; self.assertFalse(render.stop(job)); self.assertFalse(render.stuck(job)); self.assertIsNone(job['quiet'])
        code, out = self.command('stop', 'p:'); self.assertEqual(code, 1); self.assertIn('older render.py', out)

    def test_quiet_stuck_today_and_starts(self):
        f = render.take(''); self.addCleanup(os.close, f); log = self.dir / 'log.txt'; log.write_text('x'); os.utime(log, (time.time() - 700,) * 2)
        render.now('').write_text(json.dumps({'project': 'p', 'what': 'w', 'since': time.time() - 700, 'takes': 60, 'log': str(log)}))
        job = render.running('gpu')[0]; self.assertAlmostEqual(job['quiet'], 700, delta=30); self.assertTrue(render.stuck(job))
        self.assertFalse(render.stuck({**job, 'takes': None})); self.assertFalse(render.stuck({**job, 'takes': 300})); self.assertFalse(render.stuck({**job, 'said': 300})); self.assertFalse(render.stuck({**job, 'hold': True}))
        render.note({'what': 'old', 'until': time.time() - 3 * 86400, 'code': 0}); render.note({'what': 'new', 'until': time.time(), 'code': 0}); self.assertEqual([j['what'] for j in render.today()], ['new'])
        (self.dir / f'{time.time_ns()}~2v2~x~a.ticket').write_text(''); render.now('').write_text(json.dumps({'project': 'p', 'what': 'w', 'since': time.time() - 700, 'takes': 800})); render.pause(10); self.assertAlmostEqual(render.starts('gpu')[0], 600, delta=5)

    def test_a_small_job_passes_one_that_waits_for_memory(self):
        self.env['RENDER_SMI'] = self.smi('10, 3000'); self.used('big 1', 5000); self.used('small 1', 2000); self.used('long 1', 2000); lines = [json.loads(x) for x in render.DONE.read_text().splitlines()]
        for j, took in zip(lines, (60, 60, 900)): j['since'] = j['until'] - took
        render.DONE.write_text(''.join(json.dumps(j) + '\n' for j in lines)); job = (sys.executable, '-c', 'pass')
        big = self.start('-n', 'big 1', *job); said = big.stdout.readline(); self.assertIn('needs about 4.9 GB', said, said and big.poll() is not None and big.stdout.read())
        slow, new = self.start('-n', 'long 1', *job), self.start('-n', 'never seen', *job); self.until(lambda: len(render.tickets('gpu')) == 3)
        code, out = self.command('-n', 'small 1', *job); self.assertEqual(code, 0, out); self.assertEqual([p.poll() for p in (big, slow, new)], [None] * 3)
        self.smi('10, 6000'); [self.finish(p) for p in (big, slow, new)]; self.assertEqual(list(self.dir.glob('*ticket*')), [])

    def ran(self, what, peak=500, took=60, **more):
        render.note({'project': self.dir.name, 'what': what, 'since': 0, 'until': took, 'code': 0, 'card': peak, 'peak': peak, **more})

    def test_what_we_must_know_before_a_job_may_share_the_card(self):
        def peak(what): return render.peak(self.dir.name, what)
        self.ran('a 1'); self.assertIsNone(peak('a 3')); self.ran('a 2', 800); self.assertEqual(peak('a 3'), 1000)
        self.ran('a 4', shared=True, took=65); self.assertEqual(peak('a 3'), 1000); self.ran('b 1'); self.ran('b 2'); self.ran('b 3', shared=True, took=90); self.assertIsNone(peak('b 1'), 'it was slower')
        self.ran('a 5', shared=True, code=1); self.assertIsNone(peak('a 3'), 'it failed'); self.ran('unity 1', 0); self.ran('unity 2', 0); self.assertIsNone(peak('unity 3'), 'something else does the work')

    def test_room_for_a_second_job_on_the_card(self):
        for n in (1, 2): self.ran(f'a {n}', 1600); self.ran(f'b {n}', 800)          # with a quarter more: 2000 and 1000
        job = {'project': self.dir.name, 'what': 'a 3', 'share': True, 'place': ''}
        def fits(card, job=job, free=99):
            with mock.patch.object(render, 'card', side_effect=card if isinstance(card, list) else [card] * 2), mock.patch.object(render, 'memory', return_value=free): return render.beside(job, self.dir.name, 'b 3')
        self.assertTrue(fits((40, 4600, 10))); self.assertFalse(fits((40, 4500, 10))); render.uses('').write_text('1500'); self.assertTrue(fits((40, 3100, 10)))
        for no in ([(40, 8000, 10), (70, 8000, 10)], (20, 8000, 100), render.HUNG, None): self.assertFalse(fits(no))
        self.assertFalse(fits((40, 8000, 10), free=2)); self.assertFalse(fits((40, 8000, 10), {**job, 'share': False}))
        (self.dir / f'{time.time_ns()}~2v2~x~old.ticket').touch(); self.assertFalse(fits((40, 8000, 10)), 'an older render.py waits')

    def together(self, *second):
        """Starts a job that shares, and another one. Gives back whether they ran at the same time."""
        self.env['RENDER_SMI'] = self.smi('10, 8000, 5, 0')
        for n in (1, 2): self.ran(f'a {n}'); self.ran(f'b {n}')
        end = self.dir / 'end'; wait = 'import sys, time; from pathlib import Path\nwhile not Path(sys.argv[1]).exists(): time.sleep(.05)'
        a = self.start('-n', 'a 3', '--share', sys.executable, '-c', wait, str(end)); self.until(lambda: render.running('gpu') and render.running('gpu')[0]['what'] == 'a 3')
        b = subprocess.Popen([sys.executable, '-c', 'import sys, render; render.ROOM = 0; sys.exit(render.main(sys.argv[1:]))', '-n', 'b 3', *second, sys.executable, '-c', 'import time; time.sleep(1)'], env={**self.env, 'PYTHONPATH': str(Path(RENDER).parent)}, cwd=self.dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); self.addCleanup(b.kill)
        try: b.wait(8); both = True
        except subprocess.TimeoutExpired: both = False
        end.touch(); self.finish(a); self.assertEqual((a.returncode, b.wait(20)), (0, 0)); return both

    def test_two_jobs_share_the_card(self): self.assertTrue(self.together('--share')); self.assertTrue(self.done()['b 3']['shared']); self.assertTrue(self.done()['a 3']['shared'])
    def test_a_job_that_did_not_say_so_does_not_share(self): self.assertFalse(self.together()); self.assertNotIn('shared', self.done()['b 3'])

    def test_a_late_job_is_told_but_goes_on(self):
        job = {'project': 'p', 'what': 'w', 'since': time.time() - 700, 'takes': 100}
        self.assertTrue(render.late(job)); self.assertFalse(render.late({**job, 'said': 300})); self.assertFalse(render.late({**job, 'hold': True})); self.assertFalse(render.late({**job, 'takes': None}))

class Update(unittest.TestCase):
    """With a small repo of its own in place of GitHub."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); self.addCleanup(folder.cleanup); self.dir = Path(folder.name).resolve(); self.hub, self.live = self.dir / 'hub', self.dir / 'live'
        patch = mock.patch.object(render, 'HERE', self.dir); patch.start(); self.addCleanup(patch.stop)
        self.hub.mkdir(); self.git(self.hub, 'init', '-q', '-b', 'main'); self.push('print(1)', 'pass'); self.git(self.dir, 'clone', '-q', str(self.hub), str(self.live)); self.first = self.at()

    def git(self, at, *a): return subprocess.run(['git', '-C', str(at), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *a], check=True, capture_output=True, text=True).stdout.strip()
    def at(self): return self.git(self.live, 'rev-parse', 'HEAD')
    def push(self, code, test):
        (self.hub / 'render.py').write_text(code); (self.hub / 'test_it.py').write_text(f'import unittest\nclass T(unittest.TestCase):\n    def test(self): {test}\n'); self.git(self.hub, 'add', '-A'); self.git(self.hub, 'commit', '-qm', 'x')
    def update(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out): code = render.update(self.live)
        self.assertEqual(self.git(self.live, 'worktree', 'list').count('\n'), 0); return code, out.getvalue()

    def test_a_good_version_goes_live(self):
        self.assertIn('newest', self.update()[1]); self.push('print(2)', 'pass'); code, out = self.update(); self.assertEqual(code, 0, out); self.assertNotEqual(self.at(), self.first); self.assertTrue((self.dir / 'window.new').exists())

    def test_a_version_that_fails_its_tests_never_goes_live(self):
        self.push('print(2)', 'self.fail("boom")'); code, out = self.update(); self.assertEqual(code, 1); self.assertIn('boom', out); self.assertEqual(self.at(), self.first); self.assertFalse((self.dir / 'window.new').exists())

    def test_a_version_that_does_not_start_is_taken_back(self):
        self.push('raise SystemExit("cannot read")', 'pass'); code, out = self.update(); self.assertEqual(code, 1); self.assertIn('cannot read', out); self.assertEqual(self.at(), self.first); self.assertEqual((self.live / 'render.py').read_text(), 'print(1)')

    def test_changes_of_your_own_are_left_alone(self):
        self.push('print(2)', 'pass'); (self.live / 'render.py').write_text('mine'); self.assertEqual(self.update()[0], 1); self.assertEqual((self.live / 'render.py').read_text(), 'mine')

class Why(unittest.TestCase):
    WRAPPED = ['Traceback (most recent call last):', '  File "shorts.py", line 168, in render', "subprocess.CalledProcessError: Command '['ffmpeg', '-v', 'error']' returned non-zero exit status 4294967274."]

    def test_ffmpegs_own_first_error_comes_before_pythons(self):
        said = ['[Parsed_scale_46 @ 0000020a860f3100] Rescaled value for width or height is too big.', '[fc#0 @ 0000020a80346a00] Error reinitializing filters!', '[out#0/mp4 @ 0000020a823ddec0] Nothing was written into output file']
        self.assertEqual(why(said + self.WRAPPED, 1), 'ffmpeg: Rescaled value for width or height is too big.')

    def test_another_tools_last_error(self): self.assertEqual(why(['Working', 'Error: no such scene', 'Bye'] + self.WRAPPED, 1), 'ffmpeg: Error: no such scene')
    def test_a_tool_that_gave_no_reason(self): self.assertEqual(why(self.WRAPPED, 1), 'ffmpeg failed (returned non-zero exit status 4294967274.) and gave no reason')
    def test_silence(self): self.assertIn('stopped from outside', why([], 1))
    def test_an_ordinary_error_is_unchanged(self): self.assertEqual(why(['Traceback (most recent call last):', 'ValueError: bad size'], 1), 'ValueError: bad size')

if __name__ == '__main__': unittest.main()
