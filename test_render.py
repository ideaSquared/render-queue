"""Runs render.py as people do, each test against its own empty queue, never the PC's real one."""
import os, subprocess, sys, tempfile, unittest
from pathlib import Path
from render import why

RENDER = str(Path(__file__).with_name('render.py'))

class Queue(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); self.addCleanup(folder.cleanup); self.dir = Path(folder.name)
        self.env = {**os.environ, 'RENDER_QUEUE_DIR': folder.name}; self.env.pop('RENDER_TURN', None)          # or a test run from inside a turn would skip the queue

    def start(self, *args): return subprocess.Popen([sys.executable, RENDER, *args], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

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

    def test_graphics_card_runs_one_at_a_time(self): self.assertEqual(self.most_at_once(), 1)
    def test_processor_runs_two_at_most(self): self.assertLessEqual(self.most_at_once('--cpu'), 2)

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
