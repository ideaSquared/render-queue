"""Many jobs at once, some of them killed: no turn is lost, no two run together that must not, and nothing is left running."""
import msvcrt, os, random, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
import render

RENDER = str(Path(__file__).with_name('render.py'))
JOB = """
import msvcrt, os, subprocess, sys, time
from pathlib import Path
folder, name, lane, child = Path(sys.argv[1]), sys.argv[2], sys.argv[3], len(sys.argv) > 4
def lock(name):
    f = os.open(folder / name, os.O_RDWR | os.O_CREAT)
    try: msvcrt.locking(f, msvcrt.LK_NBLCK, 1); return True
    except OSError: os.close(f); return False
def soon(*names):          # a job that was killed may take a moment to let go
    end = time.time() + 1
    while time.time() < end:
        if any(lock(n) for n in names): return True
        time.sleep(.02)
if child: lock(name + '.child'); time.sleep(60)
if not soon(*(['gpu.turn'] if lane == 'gpu' else ['cpu1.turn', 'cpu2.turn'])): (folder / (name + '.overlap')).touch()
subprocess.Popen([sys.executable, *sys.orig_argv[1:], 'child'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
(folder / (name + '.began')).touch(); time.sleep(1.2); (folder / (name + '.end')).touch()
"""

class Stress(unittest.TestCase):
    def test_many_jobs_and_some_of_them_killed(self):
        seed = int(os.environ.get('STRESS_SEED') or time.time()); dice = random.Random(seed)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, mock.patch.multiple(render, HERE=Path(folder), DONE=Path(folder) / 'done.jsonl', LOGS=Path(folder) / 'logs'):
            at = Path(folder) / 'jobs'; at.mkdir(); script = at / 'job.py'; script.write_text(JOB); env = {**os.environ, 'RENDER_QUEUE_DIR': folder, 'RENDER_SMI': 'no-such-smi'}; env.pop('RENDER_TURN', None); jobs = {}
            for i in range(20):
                lane = 'cpu' if i % 5 < 2 else 'gpu'; name = f'{lane}{i}'
                jobs[name] = subprocess.Popen([sys.executable, RENDER, *(['--cpu'] if lane == 'cpu' else ['--share']), '-n', name, sys.executable, str(script), str(at), name, lane], env=env, cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            killed = set(); end = time.time() + 100
            try:
                while any(p.poll() is None for p in jobs.values()):
                    self.assertLess(time.time(), end, f'a turn was lost, seed {seed}'); time.sleep(.2)
                    if len(killed) < 6 and dice.random() < .15:          # one that waits or one that runs, whichever it is
                        busy = [n for n, p in jobs.items() if p.poll() is None and (at / f'{n}.began').exists()]; name = dice.choice(busy if busy and len(killed) % 2 else [n for n, p in jobs.items() if p.poll() is None])
                        jobs[name].kill(); killed.add(name)
            finally: [p.kill() for p in jobs.values()]
            for name, p in jobs.items():
                if name not in killed: self.assertEqual(p.returncode, 0, f'{name}, seed {seed}'); self.assertTrue((at / f'{name}.end').exists(), f'{name}, seed {seed}')
            self.assertEqual([f.name for f in at.glob('*.overlap')], [], f'seed {seed}'); left = []
            subprocess.run([sys.executable, RENDER, '-n', 'last', sys.executable, '-c', 'pass'], env=env, cwd=folder, check=True, capture_output=True)          # clears up after those that were killed
            for f in at.glob('*.child'):
                h = os.open(f, os.O_RDWR)
                try: msvcrt.locking(h, msvcrt.LK_NBLCK, 1)
                except OSError: left.append(f.name)
                os.close(h)
            self.assertEqual(left, [], f'still running, seed {seed}'); self.assertEqual([render.running(lane) for lane in render.LANES], [[], []]); self.assertEqual(list(Path(folder).glob('*ticket')), [])

if __name__ == '__main__': unittest.main()
