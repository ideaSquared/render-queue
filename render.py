"""Shares this PC between all projects. Put this in front of any heavy command; it waits for its turn, then runs it.

    python render.py -n "Harbour film, shot 3" -m 2 blender -b ...      wait, run, give back the command's exit code
    python render.py --cpu -n "Export the maps" python export.py           work that does not use the graphics card
    python render.py hold 20 Unity filming              keep the turn for up to 20 minutes, for work that is many commands. Stop it when done
    python render.py status                             what runs, who waits, why things failed
    python render.py window                             the same in a small window that stays on top (render_window.py)
    python render.py pause [minutes]                    nothing new starts, for that long or until resume. What runs goes on
    python render.py resume
    python render.py stop harbour shot 3                stop the running job with all these words in "project: name"
    python render.py first harbour shot 3               move a waiting job to the top
    python render.py remove harbour shot 3              take a waiting job out of the queue
    python render.py update                             the newest version, live only if its tests pass here first
    python render.py priority harbour garden            these projects go before all others, harbour first. Without names: shows them. "none" clears it

The user can do the same in the window. Stop or remove another project's job only when the user asks for it.
A job that was stopped or removed ends with exit code 130: do not start it again unless the user asks.

-n is a name that people understand. -m is about how many minutes it takes; without it, the time of earlier runs is used.
--with Unity is for a command that waits for a program outside the queue, such as the open Unity Editor: work that this program does counts as work of the job, so that it does not look frozen.
--share says that a graphics card job may run beside another one. Only for work whose result does not depend on time: never for filming, recording or measuring speed. Two run at once only if both said it, both went well at least twice before, and the card has memory and time to spare for both.
Two lanes. Graphics card (Blender, video encodes, Unity): one at a time, but see --share. --cpu (exports, file conversion): two at once, the second only if there is memory for it.
A graphics card job (not a hold) also waits while something else is using the card, and up to 5 minutes for as much free graphics memory as it used before (jobs whose names differ only in numbers count as the same; for a new name, as the project's jobs usually use). Meanwhile a job of 3 minutes or less that does fit may go first.
Projects with priority go first; what runs is not stopped for them. Within the same priority, short jobs may go first: the order is the time of arrival plus the time the job takes, counted as 10 minutes at most. All jobs run below normal priority, so that the PC stays quick for its user.
For a progress bar, the command writes "done total what" (such as "37 120 shot 3") over the file named in the environment variable RENDER_PROGRESS.
A job that is frozen (it says nothing and does no work, for 10 minutes or three times as long as it takes or as -m says) is stopped and ends with exit code 124: find out why before you start it again.
If this script is stopped or crashes, its job stops too and the next one starts. Whatever a job leaves running is ended with it. Inside a turn it runs commands of the same lane straight away."""
import collections, ctypes, functools, json, msvcrt, os, re, shutil, statistics, subprocess, sys, tempfile, threading, time
from ctypes import wintypes
from pathlib import Path

HERE = Path(os.environ.get('RENDER_QUEUE_DIR') or Path.home() / '.claude/tools/render-queue')
DONE, LOGS = HERE / 'done.jsonl', HERE / 'logs'
LANES = {'gpu': ('', '-gpu2'), 'cpu': ('-cpu1', '-cpu2')}          # the places in each lane, as the endings of their files. The second one of the card is only for jobs that share it
ROOM = 8          # GB of memory that must be free for a second job in the cpu lane
GUESS, MOST = 180, 600          # seconds: for a job nobody knows anything about, and the most that counts against a long one
LOAD, SPARE = 60, 1024          # the card is in use by something else from this % of load, or with less than this many MB free
ANSWER, HUNG = 10, (0, -1, 100)          # seconds that nvidia-smi gets, and what card() says if it needs more
PATIENCE = 300          # seconds that a job waits for the graphics memory it used before. Then it tries with what there is
FROZEN = 600          # seconds without a word before a job may be stuck. If it did no work in that time either, it is stopped
MEMORY = 'of memory free'
BUSY = 'The graphics card is in use by something else'
SHORT = 180          # seconds: a job that takes no longer may pass one that waits for graphics memory
CALM, EXTRA = 50, 1536          # a second job joins one on the card only up to this % of load, of its video encoder too, and if this many MB stay free
SLOWER = 1.2          # a job that took this many times as long beside another one runs alone from then on
AGAIN = ' Do not start it again unless the user asks.'

def lock(place): return HERE / f'lock{place}'
def now(place): return HERE / f'now{place}.json'
def progress(place): return HERE / f'progress{place}.txt'
def held(place): return HERE / f'held{place}.json'          # the processes of the job, in case this script is killed
def uses(place): return HERE / f'uses{place}.txt'          # MB of graphics memory that a job which shares the card has now
def age(since): return long(time.time() - since)
def long(s): s = max(0, int(s)); return f'{s} s' if s < 60 else f'{s // 60} min' if s < 3600 else f'{s // 3600} h {s % 3600 // 60} min'

def clean(name): return re.sub(r'[^\w .,()-]+', '_', name)          # what a file name can hold

def drop(f):
    """Deletes a file, also when somebody is just reading it."""
    for _ in range(20):
        try: return f.unlink(missing_ok=True)
        except PermissionError: time.sleep(.05)

def paused():
    """None, or {'until': when the pause ends, or None if only resume ends it}."""
    try: until = json.loads((HERE / 'pause.json').read_text(encoding='utf8'))['until']
    except FileNotFoundError: return None
    except (OSError, ValueError, KeyError): until = None
    return None if until is not None and until <= time.time() else {'until': until}

def pause(minutes=None): HERE.mkdir(parents=True, exist_ok=True); (HERE / 'pause.json').write_text(json.dumps({'until': None if minutes is None else time.time() + minutes * 60}), encoding='utf8')
def resume(): drop(HERE / 'pause.json')

def mark(ticket, kind): return ticket.with_name(f'{ticket.name}.{kind}')
def unmark(ticket): [drop(mark(ticket, kind)) for kind in ('first', 'remove', 'short')]
def short(ticket):
    """Whether it is this job's turn, but it waits for graphics memory."""
    try: return time.time() - mark(ticket, 'short').stat().st_mtime < 10
    except OSError: return False
def can_change(ticket_file): return Path(ticket_file).name.split('~')[1].endswith('v2')          # older ones do not look for marks
def move_first(ticket_file):
    f = Path(ticket_file)
    if can_change(f) and f.exists(): mark(f, 'first').touch()
def remove(ticket_file, by=None):
    """by: the project that a command came from, or None for the window."""
    f = Path(ticket_file); m = mark(f, 'remove')
    if can_change(f) and f.exists() and not m.exists(): part = mark(f, 'part'); part.write_text(json.dumps({'by': by}), encoding='utf8'); part.replace(m)          # never seen half written

def removed_by(ticket):
    try: return json.loads(mark(ticket, 'remove').read_text(encoding='utf8'))['by']
    except (OSError, ValueError, KeyError, TypeError): return None

def moved(ticket):
    """When the user moved it to the top, or 0."""
    try: return mark(ticket, 'first').stat().st_mtime_ns
    except OSError: return 0

def priority():
    """The projects that go before all others, the most important one first."""
    try: return json.loads((HERE / 'priority.json').read_text(encoding='utf8'))
    except (OSError, ValueError): return []

def tickets(lane):
    """Who waits, the next one first: [(when it came, seconds it takes or None, name, file)]"""
    out, ahead = [], [clean(p).casefold() + ', ' for p in priority()]
    for f in HERE.glob('*.ticket' if lane == 'gpu' else '*.cputicket'):
        if mark(f, 'remove').exists(): continue
        came, _, *rest = f.stem.split('~'); came = int(came) / 1e9
        if len(rest) == 1: out.append((0, came, None, rest[0], f)); continue          # from before there were lanes: strictly first come, first served
        takes = int(rest[0]) if rest[0].isdigit() else None; out.append((came + min(MOST, GUESS if takes is None else takes), came, takes, rest[1], f))
    def rank(name): return next((i for i, p in enumerate(ahead) if name.casefold().startswith(p)), len(ahead))
    return [x[1:] for x in sorted(out, key=lambda x: (-moved(x[4]), rank(x[3]), x[0], x[1], x[4].name))]

def take(place):
    """The lock, or None if somebody has it. Windows lets go of it when the process ends, however it ends."""
    f = os.open(lock(place), os.O_RDWR | os.O_CREAT)
    try: msvcrt.locking(f, msvcrt.LK_NBLCK, 1); return f
    except OSError: os.close(f); return None

def taken(place):
    """Whether somebody has it."""
    f = take(place)
    if f is not None: os.close(f)
    return f is None

def quiet(job, place):
    """Seconds since the job last wrote to its log or progress file, or None."""
    times = []
    for f in () if job.get('hold') else (job.get('log'), progress(place)):
        try: times.append(os.stat(f).st_mtime)
        except (OSError, TypeError): pass
    return max(0, time.time() - max(times)) if times else None

def running(lane):
    """What runs in a lane now, with the seconds it takes ('takes', or None) and how far it is ('bar', or None)."""
    out = []
    for place in LANES[lane]:
        f = take(place)
        if f is not None: os.close(f); continue
        try: j = json.loads(now(place).read_text(encoding='utf8'))
        except (OSError, ValueError): j = {'project': '', 'what': 'Just starting', 'since': time.time()}
        try: a, b, *what = progress(place).read_text(encoding='utf8').split(maxsplit=2); bar = (int(a), int(b), what[0].strip() if what else '') if int(b) else None
        except (OSError, ValueError): bar = None
        out.append({**j, 'takes': j.get('takes') or known(j['project'], j['what']), 'bar': bar, 'place': place, 'quiet': quiet(j, place)})
    return out

def past(n=200):
    try: lines = DONE.read_text(encoding='utf8', errors='replace').splitlines()[-n:]
    except OSError: return []
    out = []
    for x in lines:
        try: j = json.loads(x)
        except ValueError: continue          # half written, when the power went. The others still count
        if isinstance(j, dict) and 'code' in j and 'until' in j: out.append(j)
    return out

def today():
    day = time.localtime()[:3]
    return [j for j in past(sys.maxsize) if time.localtime(j['until'])[:3] == day]

def stop(job, by=None):
    """Asks a running job to stop. False if it is too old to listen. by: as for remove."""
    if not job.get('stops'): return False
    (HERE / f"stop{job['place']}.json").write_text(json.dumps({'since': job['since'], 'by': by}), encoding='utf8'); return True

def asked(place, since):
    """The request to stop this very job, or None."""
    try:
        a = json.loads((HERE / f'stop{place}.json').read_text(encoding='utf8'))
        return a if a['since'] == since else None
    except (OSError, ValueError, KeyError, TypeError): return None

def stuck(job):
    """It has been quiet for suspiciously long. It may still be working: see Tree.idle."""
    takes = max(job.get('takes') or 0, job.get('said') or 0)          # who says that it takes long may know why it is quiet
    return not job.get('hold') and job.get('quiet') is not None and job['quiet'] > (max(FROZEN, 3 * takes) if takes else 2 * FROZEN)

def late(job):
    """It runs far longer than expected. It may well be working, so this is only something to tell."""
    return not job.get('hold') and time.time() - job['since'] > max(600, 3 * max(job.get('takes') or 0, job.get('said') or 0) or 1800)

def card_busy():
    """Why a waiting job just found that it cannot use the graphics card, or ''."""
    try: f = HERE / 'busy.txt'; return (f.read_text(encoding='utf8') or BUSY) if time.time() - f.stat().st_mtime < 10 else ''          # an older render.py leaves it empty
    except OSError: return ''

def card():
    """(load in %, free MB, load of its video encoder or decoder in %) of the first graphics card, HUNG if it does not answer, or None if nobody can say."""
    smi = shutil.which(os.environ.get('RENDER_SMI') or 'nvidia-smi')
    if not smi: return None
    try:
        p = subprocess.Popen([smi, '--query-gpu=utilization.gpu,memory.free,utilization.encoder,utilization.decoder', '--format=csv,noheader,nounits'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, stdin=subprocess.DEVNULL, creationflags=0x08000000)          # no console window
        load, free, *video = [x.strip() for x in p.communicate(timeout=ANSWER)[0].splitlines()[0].split(',')]; load, free = int(load), int(free)
        video = max((int(x) if x.isdigit() else 100 for x in video), default=100)          # its own part of the card: at 100% while the load says 20%. If nobody knows, it may be full
    except subprocess.TimeoutExpired: p.kill(); return HUNG          # does not wait for its end: with a hung driver that may never come
    except (OSError, ValueError, IndexError): return None
    return None if p.returncode else (load, free, video)

@functools.cache
def counter():
    """What Windows counts per process: (its library, the query, the counter), or None. Kept open, because opening it is slow."""
    q, c = wintypes.HANDLE(), wintypes.HANDLE()
    try: pdh = ctypes.WinDLL('pdh')
    except OSError: return None
    return None if pdh.PdhOpenQueryW(None, None, ctypes.byref(q)) or pdh.PdhAddEnglishCounterW(q, r'\GPU Process Memory(*)\Dedicated Usage', None, ctypes.byref(c)) else (pdh, q, c)

def card_users():
    """{process: MB of graphics memory it has}, from Windows, because nvidia-smi cannot say. Empty if nobody can."""
    class Value(ctypes.Structure): _fields_ = [('status', wintypes.DWORD), ('bytes', ctypes.c_int64)]
    class Item(ctypes.Structure): _fields_ = [('name', wintypes.LPWSTR), ('value', Value)]
    out, size, n = collections.Counter(), wintypes.DWORD(), wintypes.DWORD()
    if not counter(): return out
    pdh, q, c = counter()
    if pdh.PdhCollectQueryData(q): return out
    pdh.PdhGetFormattedCounterArrayW(c, 0x400, ctypes.byref(size), ctypes.byref(n), None); room = ctypes.create_string_buffer(size.value)          # first only how much room it needs
    if not size.value or pdh.PdhGetFormattedCounterArrayW(c, 0x400, ctypes.byref(size), ctypes.byref(n), room): return out
    for x in ctypes.cast(room, ctypes.POINTER(Item))[:n.value]: out[int(x.name.split('_')[1])] += x.value.bytes >> 20          # pid_123_luid_...
    return out

def program(pid):
    """Its name, such as Unity, or None if we may not know. That leaves out Windows' own dwm, whose number is nonsense."""
    k = ctypes.WinDLL('kernel32'); k.OpenProcess.restype = wintypes.HANDLE; h = wintypes.HANDLE(k.OpenProcess(0x1000, False, pid)); name, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    if not h: return None
    ok = k.QueryFullProcessImageNameW(h, 0, name, ctypes.byref(size)); k.CloseHandle(h); return Path(name.value).stem if ok else None

def most_used():
    """The program that has the most graphics memory, as the end of a sentence, or ''."""
    all_ = collections.Counter()
    for pid, mb in card_users().items():
        if mb and (name := program(pid)): all_[name] += mb
    return ''.join(f'. {name} uses the most: {gb(mb)}' for name, mb in all_.most_common(1))

def gb(mb): return f'{mb / 1024:.1f} GB'

def same(name): return re.sub(r'\d+', '#', name)

def peak(project, what):
    """MB of graphics memory that a job of this name surely stays below, or None if we cannot be sure: it needs two runs that went well and were measured, and none that failed or was clearly slower beside another job."""
    runs = [j for j in past() if (j['project'], same(j['what'])) == (project, same(what))]; mb = [j['peak'] for j in runs if j['code'] == 0 and 'peak' in j][-5:]
    took = {k: [j['until'] - j['since'] for j in runs if j['code'] == 0 and 'peak' in j and bool(j.get('shared')) == k][-5:] for k in (False, True)}
    if took[True] and took[False] and statistics.median(took[True]) > SLOWER * statistics.median(took[False]): return None          # sharing did not save time
    return None if len(mb) < 2 or min(mb) < 64 or any(j['code'] and j.get('shared') and not j.get('stopped') for j in runs) else round(max(mb) * 1.25)          # hardly any memory: something else does its work

def beside(job, project, what):
    """Whether this job can run on the card together with the one that is there. Any doubt means no."""
    a, b = peak(job['project'], job['what']) if job.get('share') else None, peak(project, what)
    if a is None or b is None or memory() < ROOM or any(not t[3].exists() or not t[3].stat().st_size for t in tickets('gpu')): return False          # an empty ticket is from an older render.py, which would not see a job in the second place
    try: has = int(uses(job['place']).read_text())
    except (OSError, ValueError): has = 0
    for wait in (.7, 0):          # the load goes up and down
        c = card()
        if not c or c == HUNG or max(c[0], c[2]) > CALM or c[1] < max(0, a - has) + b + EXTRA: return False
        time.sleep(wait)
    return True

def needs(project, what):
    """MB of graphics memory that were enough the last three times this job, or one whose name differs only in numbers, went well.
    For a new name: what the project's jobs usually need. 0 if nobody knows."""
    went = [j for j in past() if j['code'] == 0 and 'card' in j and j['project'] == project]; own = [j['card'] for j in went if same(j['what']) == same(what)][-3:]
    return max(own) if own else round(statistics.median(j['card'] for j in went[-10:])) if went else 0

def in_use(need=0):
    """Why a job that needs so many MB cannot use the card now, or ''. A high load counts only if it is still there a moment later."""
    a = card()
    if a and a[1] >= max(SPARE, need) and a[0] >= LOAD: time.sleep(.7); a = card()
    if not a: return ''
    if a == HUNG: return 'The graphics card does not answer. If this stays, restart the PC'
    if a[1] < max(SPARE, need): return f'The graphics card has {gb(a[1])} {MEMORY}, the next job needs about {gb(max(SPARE, need))}' + most_used()
    return BUSY if a[0] >= LOAD else ''

def known(project, what):
    """The seconds that a job took the last three times it went well, or None."""
    t = [j['until'] - j['since'] for j in past() if j['code'] == 0 and (j['project'], j['what']) == (project, what)][-3:]
    return round(statistics.median(t)) if t else None

def starts(lane):
    """For everybody who waits, in seconds: when they start, or None if something before them could take any time."""
    free = [None if j['takes'] is None or time.time() - j['since'] > j['takes'] * 1.5 else max(0, j['since'] + j['takes'] - time.time()) for j in running(lane)]; free += [0] * ((1 if lane == 'gpu' else len(LANES[lane])) - len(free)); out, hold = [], paused()
    if hold: free = [None if f is None or hold['until'] is None else max(f, hold['until'] - time.time()) for f in free]
    for _, takes, _, _ in tickets(lane):
        first = min(range(len(free)), key=lambda i: (free[i] is None, free[i])); out.append(free[first]); free[first] = None if None in (free[first], takes) else free[first] + takes
    return out

def note(job):
    try:
        with open(DONE, 'a', encoding='utf8') as f: f.write(json.dumps(job) + '\n')
        keep = {j.get('log') for j in past()}
        for f in LOGS.glob('*.txt'):
            if str(f) not in keep and time.time() - f.stat().st_mtime > 86400: f.unlink()          # its line in the list is gone too
    except OSError as e: say(f'render.py: could not write everything down: {e}')          # a full disk must not change how the job ended

def say(text):
    """For the end of a job: its terminal may be gone."""
    try: print(text, flush=True)
    except (OSError, ValueError): pass

def lost(place):
    """The last one here, if it was stopped before it could say how it ended."""
    try: j = json.loads(now(place).read_text(encoding='utf8'))
    except (OSError, ValueError): return
    if not j.get('hold') and j['since'] not in [k['since'] for k in past()]: note({**j, 'until': time.time(), 'code': -1, 'why': 'Stopped before it finished (by hand, or its session closed)'})

def why(lines, code):
    """The line that says what went wrong: the last one that looks like an error, or else the last one."""
    lines = [re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', x).strip() for x in lines]; lines = [x for x in lines if x]
    bad = [x for x in lines if re.search(r'\b\w*(error|exception)\b\s*[:\]]|^error|\bfatal\b|no space left|out of memory|cannot |could not |not found|no such file|failed|denied', x, re.I) and not x.startswith(('File "', 'raise ', 'Error: script failed'))]          # Blender's last line only says that there was an error
    if bad and 'CalledProcessError: ' in bad[-1]:          # Python only repeats the command it ran: what that command said itself is above the traceback
        start = max((i for i, x in enumerate(lines) if x.startswith('Traceback ')), default=0); said = lines[:start]
        tool = re.search(r"Command '\[?['\"]?([^'\",\s]+)", bad[-1]); tool = re.split(r'[\\/]', tool[1])[-1] if tool else 'a command'
        own = []          # ffmpeg says the cause first, and then what it led to
        while said and (x := re.match(r'\[[^\]]* @ [0-9a-fx]+\] (.*)', said[-1])): own.insert(0, x[1]); said.pop()
        own = own[:1] or [x for x in said if x in bad][-1:]
        return f'{tool}: {own[0]}'[:400] if own else f'{tool} failed' + (f' ({end[0]})' if (end := re.findall(r'(?:returned|died) .*', bad[-1])) else '') + ' and gave no reason'
    if bad: return bad[-1][:400]
    if code == 1 and not lines: return 'It said nothing. Perhaps it was stopped from outside: taskkill also gives exit code 1'
    if code in (130, 137, 143, 3840, 0xC000013A): return 'Stopped from outside (by hand, or a time limit)'
    return f'No error message, only exit code {code}.' + (f' The last thing it said: {lines[-1][:250]}' if lines else ' It said nothing')

class Tree:
    """A process and all that it started, directly or not. A Windows job alone misses some: what a venv's python starts leaves every job it is in.
    Each is held by a handle, so that Windows cannot give its number to another process."""
    def __init__(self, pid=None, job=None, helper=None, record=None):
        self.record, self.began = record, time.monotonic()          # record: the file to write them down in
        self.helper = helper and helper.casefold().removesuffix('.exe')          # a program outside the queue that does its work
        k = self.k = ctypes.WinDLL('kernel32'); k.OpenProcess.restype = k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE; k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        for f in (k.Process32FirstW, k.Process32NextW, k.GetProcessTimes, k.TerminateProcess, k.WaitForSingleObject, k.CloseHandle, k.AssignProcessToJobObject): f.argtypes = None
        self.job, self.held, self.work, self.since, self.next, self.card = job, {}, 0, time.monotonic(), 0, 0; self.has = 0
        if pid: self.hold(pid)
        self.find()

    def hold(self, pid):
        if h := self.k.OpenProcess(0x101501, False, pid):          # wait, look, end, put in a job
            self.held[pid] = wintypes.HANDLE(h)
            if self.job: self.k.AssignProcessToJobObject(wintypes.HANDLE(self.job), self.held[pid])          # if this script is killed, so is this one. Not all can be
        return bool(h)

    def times(self, pid):
        """When it started, and the processor time it used, in units of 100 ns."""
        t = [ctypes.c_uint64() for _ in range(4)]; self.k.GetProcessTimes(self.held[pid], *map(ctypes.byref, t)); return t[0].value, t[2].value + t[3].value

    def find(self):
        """Looks for new ones."""
        class Entry(ctypes.Structure): _fields_ = [('size', wintypes.DWORD), ('a', wintypes.DWORD), ('pid', wintypes.DWORD), ('b', ctypes.c_size_t), ('c', wintypes.DWORD * 2), ('parent', wintypes.DWORD), ('d', wintypes.LONG), ('e', wintypes.DWORD), ('name', wintypes.WCHAR * 260)]
        e = Entry(); e.size = ctypes.sizeof(e); shot = wintypes.HANDLE(self.k.CreateToolhelp32Snapshot(2, 0)); all_, more = [], self.k.Process32FirstW(shot, ctypes.byref(e))
        while more: all_.append((e.pid, e.parent, e.name)); more = self.k.Process32NextW(shot, ctypes.byref(e))
        self.k.CloseHandle(shot); new = True
        while new:
            new = False
            for pid, parent, _ in all_:
                if parent in self.held and pid not in self.held and pid != os.getpid() and self.hold(pid):
                    if self.times(pid)[0] < self.times(parent)[0]: self.k.CloseHandle(self.held.pop(pid))          # older than its parent: that number was somebody else's before
                    else: new = True
        if self.record:
            try: self.record.write_text(json.dumps({'at': int((time.time() + 11644473600) * 1e7), 'held': [[p, self.times(p)[0]] for p in self.held]}))
            except OSError: pass
        self.all = all_; self.helpers = [pid for pid, _, name in all_ if self.helper and name.casefold().removesuffix('.exe') == self.helper]

    def helped(self):
        """The processor time that the program outside the queue used."""
        work = 0
        for pid in set(self.helpers) - set(self.held):
            if h := self.k.OpenProcess(0x1000, False, pid): t = [ctypes.c_uint64() for _ in range(4)]; self.k.GetProcessTimes(wintypes.HANDLE(h), *map(ctypes.byref, t)); self.k.CloseHandle(wintypes.HANDLE(h)); work += t[2].value + t[3].value
        return work

    def pause(self): age = time.monotonic() - self.began; return .1 if age < 3 else .4 if age < 30 else 1

    def idle(self):
        """Seconds in which all of them together did next to nothing: less than a second of processor time. Looks every second, because a look takes 25 ms, and more often at first: a process that a venv's python starts is on its own until we have seen it."""
        if time.monotonic() < self.next: return time.monotonic() - self.since
        if self.next and (gap := time.monotonic() - self.next) > 30: self.since += gap          # the PC slept: that is not the job's fault
        self.next = time.monotonic() + self.pause(); self.find(); work = (sum(self.times(p)[1] for p in self.held) + self.helped()) / 1e7
        users = card_users(); self.has = sum(users[p] for p in self.held); self.card = max(self.card, self.has)          # the most graphics memory it had, in MB
        if abs(work - self.work) > 1: self.work, self.since = work, time.monotonic()
        return time.monotonic() - self.since

    def alive(self): return [p for p, h in self.held.items() if self.k.WaitForSingleObject(h, 0)]

    def end(self, wait=15):
        """Ends them all, and gives back those that are still there after so many seconds."""
        over = time.monotonic() + wait
        while True:
            self.find(); left = self.alive()
            if not left or time.monotonic() > over: return left
            for p in left: self.k.TerminateProcess(self.held[p], 1)
            time.sleep(.1)

def sweep(place):
    """Ends what the last job here left running because its render.py was killed. Whoever calls this has the place."""
    try: was = json.loads(held(place).read_text()); at, pids = was['at'], dict(was['held'])
    except FileNotFoundError: return
    except (OSError, ValueError, KeyError, TypeError): return drop(held(place))
    tree = Tree(); gone = {}
    def out(pid): tree.k.CloseHandle(tree.held.pop(pid))
    for pid, start in pids.items():
        if not tree.hold(pid): gone[pid] = start; continue
        if (now_ := tree.times(pid)[0]) != start: out(pid)          # its number is somebody else's now
        elif not tree.k.WaitForSingleObject(tree.held[pid], 0) == 258: gone[pid] = now_; out(pid)
    for pid, parent, _ in tree.all:
        if parent in gone and pid not in tree.held and pid != os.getpid() and tree.hold(pid) and not gone[parent] <= tree.times(pid)[0] <= at + 3e7: out(pid)          # only what began while the job ran
    n = len(tree.held); left = tree.end()
    if n: print(f'render.py: ended {n - len(left)} processes that an earlier job left running' + (f', {len(left)} cannot be ended' if left else ''), flush=True)
    if not left: drop(held(place))

def run(cmd, log, env, check, job=None, helper=None, record=None):
    """Runs it and passes on all it says, which is also kept in the log. Calls check with its Tree twice a second meanwhile. Gives back its exit code and last lines."""
    last = collections.deque(maxlen=200); p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0); tree = Tree(p.pid, job, helper, record)
    with open(log, 'wb', buffering=0) as f:
        def follow(pipe, out):
            half = b''
            while part := pipe.read(65536):
                for to in (out, f):
                    try: to.write(part); to.flush()
                    except (OSError, ValueError):          # the terminal is gone or the disk is full. Who stops reading here stops the job
                        if to is out: os.dup2(os.open(os.devnull, os.O_WRONLY), out.fileno())          # or Python ends with its own exit code, because it cannot write the rest
                *whole, half = re.split(rb'[\r\n]+', half + part); last.extend(whole)
            last.append(half)
        both = [threading.Thread(target=follow, args=a, daemon=True) for a in ((p.stdout, sys.stdout.buffer), (p.stderr, sys.stderr.buffer))]; [t.start() for t in both]
        while True:
            try: code = p.wait(min(.5, tree.pause())); break
            except subprocess.TimeoutExpired: check(tree)
        left = tree.end(); [t.join(5) for t in both]
        if record and not left: drop(record)
    return code, [x.decode('utf8', 'replace') for x in last]

def status():
    if p := paused(): print('Paused' + (f" until {time.strftime('%H:%M', time.localtime(p['until']))}" if p['until'] else ' until resume') + ': nothing new starts')
    if busy := card_busy(): print(busy)
    for lane, name in (('gpu', 'Graphics card'), ('cpu', 'Processor')):
        jobs = running(lane); print(f'{name}:' + ('' if jobs else ' free'))
        for j in jobs: print(f"  Running   {j['project']}: {j['what']} ({age(j['since'])}" + (f", {j['bar'][0]} of {j['bar'][1]}" if j['bar'] else '') + (f", takes about {long(j['takes'])}" if j['takes'] else '') + ')' + (f", may be stuck: nothing heard for {long(j['quiet'])}" if stuck(j) else ', far longer than expected' if late(j) else ''))
        for (came, _, what, _), at in zip(tickets(lane), starts(lane)): print(f'  Waiting   {what} ({age(came)}' + (f', starts in about {long(at)}' if at is not None else '') + ')')
    for j in past(4)[::-1]:
        if j['code'] and not j.get('stopped'): print(f"Failed: {j['project']}: {j['what']}\n  {j.get('why', 'exit code ' + str(j['code']))}" + (f"\n  {j['log']}" if j.get('log') else ''))

def die_together():
    """Puts this process in a Windows job, so that whatever it starts ends with it, and below normal priority."""
    class Basic(ctypes.Structure): _fields_ = [('a', ctypes.c_int64), ('b', ctypes.c_int64), ('flags', wintypes.DWORD), ('c', ctypes.c_size_t), ('d', ctypes.c_size_t), ('e', wintypes.DWORD), ('f', ctypes.c_size_t), ('g', wintypes.DWORD), ('h', wintypes.DWORD)]
    class Limits(ctypes.Structure): _fields_ = [('basic', Basic), ('io', ctypes.c_uint64 * 6), ('m', ctypes.c_size_t * 4)]
    k = ctypes.WinDLL('kernel32', use_last_error=True); k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]; k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job, limits = k.CreateJobObjectW(None, None), Limits(); limits.basic.flags = 0x2000          # kill on close
    if not (k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) and k.AssignProcessToJobObject(job, k.GetCurrentProcess())): raise ctypes.WinError(ctypes.get_last_error())
    k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]; k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)          # what it starts gets the same
    return job

def memory():
    """GB of memory that are free."""
    class Memory(ctypes.Structure): _fields_ = [('size', wintypes.DWORD), ('load', wintypes.DWORD), ('total', ctypes.c_uint64), ('free', ctypes.c_uint64), ('rest', ctypes.c_uint64 * 5)]
    m = Memory(); m.size = ctypes.sizeof(m); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)); return m.free / 2 ** 30

def seat(lane, ticket, hold, need=0, small=False, share=None):
    """A place in the lane, if it is our turn and one is free: (its ending, its lock, the lock of the start or None). need: MB of graphics memory.
    small: it may pass jobs that wait for memory. share: (project, name) of a job that may run beside another."""
    def turn():
        line = [t[3] for t in tickets(lane)]
        return not paused() and ticket in line and all(small and short(t) for t in line[:line.index(ticket)])
    if not turn(): return None
    if lane == 'cpu':
        if running('cpu') and memory() < ROOM: return None
        return next(((place, f, None) for place in LANES[lane] if (f := take(place)) is not None), None)
    if (start := take('-start')) is None: return None          # one at a time decides, and keeps this until it has written down what runs. Or two could each find the card free
    got = None
    try:
        jobs = running('gpu')
        if len(jobs) > 1 or jobs and not (share and beside(jobs[0], *share)): return None
        if not jobs and not hold and not moved(ticket) and (busy := in_use(need)):
            if tickets(lane)[0][3] == ticket:
                (HERE / 'busy.txt').write_text(busy, encoding='utf8')
                if need and MEMORY in busy: mark(ticket, 'short').touch()
            return None
        if not turn(): return None
        for place in LANES[lane] if jobs else LANES[lane][:1]:
            if (f := take(place)) is not None: got = place, f, start; return got
    finally:
        if not got: os.close(start)

def waiting(lane):
    """Why a job in this lane does not start yet."""
    if p := paused(): return 'The queue is paused' + (f" until {time.strftime('%H:%M', time.localtime(p['until']))}" if p['until'] else '')
    jobs = running(lane)
    if lane == 'gpu' and not jobs and (busy := card_busy()): return busy
    return 'Running now: ' + ('; '.join(f"{j['project']}: {j['what']}" for j in jobs) or 'nothing, somebody else is next')

def halt(job, tree):
    """It is frozen: nobody else gets a turn until it is gone."""
    full = f'. The graphics card had {gb(a[1])} of memory free' + most_used() if job['lane'] == 'gpu' and (a := card()) and a != HUNG else '. The graphics card does not answer' if job['lane'] == 'gpu' and a else ''          # before it is gone
    left = tree.end(); why = f"Frozen: it said nothing for {long(job['quiet'])} and did no work, so the queue stopped it{full}" + (f'. {len(left)} of its processes cannot be ended' if left else '')
    note({**{k: v for k, v in job.items() if k not in ('quiet', 'place')}, 'until': time.time(), 'code': 124, 'why': why})
    say(f'render.py: {why}. Find out why before you start it again. A full graphics card can do this.'); os._exit(124)

def end(job, place, by, tree=None):
    """It was asked to stop. The turn is given back when all that the job started is gone."""
    if tree and (left := tree.end()): say(f'render.py: {len(left)} of its processes cannot be ended: {left}')
    if not job.get('hold'): note({**job, 'until': time.time(), 'code': 130, 'why': f'Stopped with a command, from {by}' if by else 'Stopped by you', 'stopped': True})
    drop(HERE / f'stop{place}.json')
    say('render.py: ' + (f'this job was stopped with a command, from {by}.' if by else 'the user stopped this job in the queue window.') + AGAIN); os._exit(130)

def update(repo):
    """Makes the newest version the live one, but only after its own tests passed on this PC. All projects start their jobs from this folder, so nothing broken may ever be in it."""
    def git(*a, at=repo): return subprocess.run(['git', '-C', str(at), *a], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    def no(text): print(f'render.py: not updated. {text}'); return 1
    if git('branch', '--show-current').stdout.strip() != 'main' or git('status', '--porcelain', '-uno').stdout.strip(): return no(f'{repo} is not on main, or has changes of its own')
    if (r := git('fetch', 'origin', 'main')).returncode: return no(r.stderr.strip())
    old, new = (git('rev-parse', x).stdout.strip() for x in ('HEAD', 'FETCH_HEAD'))
    if old == new: print('render.py: this is the newest version'); return 0
    if git('merge-base', '--is-ancestor', old, new).returncode: return no('main here has commits that GitHub does not have')
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        at = Path(folder) / 'new'
        if (r := git('worktree', 'add', '--detach', str(at), new)).returncode: return no(r.stderr.strip())
        try:
            print('render.py: testing the new version, about a minute', flush=True); env = {k: v for k, v in os.environ.items() if not k.startswith('RENDER_')}
            tests = [(t.stem, open(Path(folder) / f'{t.stem}.txt', 'w+', encoding='utf8', errors='replace')) for t in sorted(at.glob('test_*.py'))]
            runs = [(name, out, subprocess.Popen([sys.executable, '-m', 'unittest', name], cwd=at, env=env, stdout=out, stderr=out, stdin=subprocess.DEVNULL)) for name, out in tests]; bad = [] if runs else ['There are no tests']
            for name, out, p in runs:
                try: code = p.wait(300)
                except subprocess.TimeoutExpired: p.kill(); code = 'it took too long'
                out.seek(0); said = out.read(); out.close()
                if code: bad.append(f'{name}: {code}\n{said[-1500:]}')
        finally: git('worktree', 'remove', '--force', str(at)); git('worktree', 'prune')
    if bad: return no('The tests of the new version failed:\n' + '\n'.join(bad))
    if (r := git('merge', '--ff-only', new)).returncode: return no(r.stderr.strip())
    if (r := subprocess.run([sys.executable, str(repo / 'render.py'), 'status'], capture_output=True, text=True)).returncode: git('reset', '--hard', old); return no(f'It cannot read this queue, so the old version is back:\n{r.stderr[-1500:]}')
    (HERE / 'window.new').touch(); print(f'render.py: updated from {old[:7]} to {new[:7]}. Jobs that already run or wait go on with the old version'); return 0

def folder():
    """The project of the folder we are in."""
    return next((p.name for p in (Path.cwd(), *Path.cwd().parents) if (p / '.git').exists()), Path.cwd().name)

def tell(verb, words):
    """The commands stop, first and remove."""
    if not words: print(f'render.py: which job? render.py {verb} <words from its project and name>', file=sys.stderr); return 2
    if verb == 'stop': jobs = [(f"{j['project']}: {j['what']}", '', j) for lane in LANES for j in running(lane)]
    else: jobs = [(name.replace(', ', ': ', 1), name, f) for lane in LANES for _, _, name, f in tickets(lane)]          # a ticket's name has a comma, and _ for some signs
    found = [x for x in jobs if all(w.casefold() in x[0].casefold() or clean(w).casefold() in x[1].casefold() for w in words)]
    if len(found) != 1:
        print('render.py: ' + ('more than one job matches' if found else 'no job matches') + ', nothing done.' + ''.join(f'\n  {x[0]}' for x in found or jobs)); return 1
    label, _, job = found[0]; by = folder()
    if not (stop(job, by) if verb == 'stop' else can_change(job)): print(f'render.py: {label} is from an older render.py that cannot be told, nothing done'); return 1
    if verb == 'first': move_first(job)
    elif verb == 'remove': remove(job, by)
    print('render.py: ' + {'stop': 'asked to stop', 'first': 'moved to the top', 'remove': 'taken out of the queue'}[verb] + f': {label}'); return 0

def main(args):
    if not args or args[0] in ('-h', '--help'): print(__doc__); return 0
    HERE.mkdir(parents=True, exist_ok=True)
    if args == ['status']: status(); return 0
    if args[0] == 'pause' and len(args) < 3: pause(float(args[1]) if args[1:] else None); print('render.py: paused. Nothing new starts until ' + (f'{args[1]} minutes are over or ' if args[1:] else '') + 'render.py resume'); return 0
    if args == ['resume']: resume(); print('render.py: resumed'); return 0
    if args == ['update']: return update(Path(__file__).resolve().parent)
    if args == ['window']: (HERE / 'window.show').touch(); subprocess.Popen([shutil.which('pythonw'), str(Path(__file__).with_name('render_window.py'))], creationflags=0x8 | 0x200, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); return 0
    if args[0] == 'priority':
        if args[1:]: part = HERE / 'priority.part'; part.write_text(json.dumps([] if args[1:] == ['none'] else args[1:]), encoding='utf8'); part.replace(HERE / 'priority.json')          # never seen half written
        print('render.py: ' + (f"goes first: {', '.join(priority())}" if priority() else 'no project has priority')); return 0
    if args[0] in ('stop', 'first', 'remove'): return tell(args[0], args[1:])
    label, takes, lane, helper, share = None, None, 'gpu', None, False
    while args and args[0] in ('-n', '-m', '--cpu', '--with', '--share'):
        if args[0] == '--cpu': lane, args = 'cpu', args[1:]
        elif args[0] == '--share': share, args = True, args[1:]
        elif args[0] == '--with': helper, args = args[1], args[2:]
        elif args[0] == '-n': label, args = args[1], args[2:]
        else: takes, args = round(float(args[1]) * 60), args[2:]
    if not args: print('render.py: which command?', file=sys.stderr); return 2
    hold = float(args[1]) if args[0] == 'hold' else 0; share = share and lane == 'gpu' and not hold and not helper          # what a program outside does cannot be measured
    if not hold:
        exe = shutil.which(args[0])
        if not exe: print(f'render.py: cannot find {args[0]}', file=sys.stderr); return 127
        if os.environ.get('RENDER_TURN') in ('1', 'gpu', lane): return subprocess.call([exe, *args[1:]])          # a turn on the graphics card is good for both
    project = folder()
    what = (label or ' '.join(a if a.startswith('-') else re.split(r'[\\/]', a)[-1] for a in args[2 if hold else 0:]))[:150]          # without a name: the command, without its folders
    said, takes = takes, round(hold * 60) if hold else known(project, what) or takes; group = die_together()          # how long it really took says more than what somebody thinks
    for m in (*HERE.glob('*ticket.first'), *HERE.glob('*ticket.remove'), *HERE.glob('*ticket.short')):
        if not m.with_name(m.stem).exists(): drop(m)          # left by a job that is gone
    came = time.time_ns(); ticket = HERE / (f"{came}~{os.getpid()}v2~{takes or 'x'}~" + clean(f'{project}, {what}')[:120] + ('.ticket' if lane == 'gpu' else '.cputicket'))
    mine = os.open(ticket, os.O_CREAT | os.O_WRONLY | os.O_TEMPORARY)          # Windows deletes it when this process ends
    os.write(mine, b'2')          # not empty: this one knows that the card has a second place
    told = got = short = None; time.sleep(.5)                                            # lets somebody who came at the same moment show up
    while not mark(ticket, 'remove').exists():
        need = needs(project, what) if lane == 'gpu' and not hold and (short is None or time.monotonic() - short < PATIENCE) else 0          # asked each time: the job before may be the first of its kind
        small = lane == 'gpu' and not hold and (known(project, what) or SHORT + 1) <= SHORT and any('card' in j and j['code'] == 0 and (j['project'], same(j['what'])) == (project, same(what)) for j in past())          # only if we know that it is, and what memory it needs
        if got := seat(lane, ticket, hold, need, small, (project, what) if share else None): break
        reason = waiting(lane)
        if short is None and need and reason == card_busy() and [t[3] for t in tickets(lane)[:1]] == [ticket]: short = time.monotonic()
        if told != (plain := re.sub(r'[\d.]+ GB', '', reason)): print(f'render.py: waiting. {reason}', flush=True); told = plain          # not again for every MB
        time.sleep(2)
    if mark(ticket, 'remove').exists():          # also if it came just as we got a place
        by = removed_by(ticket); os.close(mine); unmark(ticket)
        if got: [os.close(f) for f in got[1:] if f is not None]
        print('render.py: ' + (f'this job was taken out of the queue with a command, from {by}.' if by else 'the user took this job out of the queue in the queue window.') + AGAIN, flush=True); return 130
    place, _, start = got; sweep(place)
    for other in (p for places in LANES.values() for p in places if p != place and held(p).exists()):
        if (f := take(other)) is not None: sweep(other); os.close(f)
    lost(place); drop(progress(place)); drop(uses(place)); drop(HERE / f'stop{place}.json'); LOGS.mkdir(exist_ok=True); log = LOGS / f"{time.strftime('%Y-%m-%d %H.%M.%S')}{place}.txt"
    job = {'project': project, 'what': what, 'since': time.time(), 'came': came / 1e9, 'lane': lane, 'takes': takes, 'said': said, 'stops': True, **({'share': True} if share else {}), **({'hold': True} if hold else {'log': str(log)})}; now(place).write_text(json.dumps(job), encoding='utf8'); os.close(mine); unmark(ticket)
    if start is not None: os.close(start)
    del job['stops']          # only what still runs can be stopped
    free = card() if lane == 'gpu' and not hold else None
    def check(tree=None):
        if a := asked(place, job['since']): end(job, place, a.get('by'), tree)
        idle = tree.idle() if tree else 0
        if tree and free and free != HUNG: job['card'], job['peak'] = min(tree.card, free[1]), tree.card          # card: it went well with this much free, so it never needs more
        if tree and share:
            uses(place).write_text(str(tree.has))
            if not job.get('shared') and any(taken(p) for p in LANES['gpu'] if p != place): job['shared'] = True
        if idle > FROZEN and stuck(j := {**job, 'quiet': quiet(job, place)}): halt(j, tree)
    print('render.py: my turn', flush=True)
    if hold:
        over = time.monotonic() + hold * 60
        while (left := over - time.monotonic()) > 0: check(); time.sleep(min(.5, left))
        print('render.py: the time is up, the turn is given back'); return 0
    code, lines = run([exe, *args[1:]], log, {**os.environ, 'RENDER_TURN': lane, 'RENDER_PROGRESS': str(progress(place))}, check, group, helper, held(place))
    note({**job, 'until': time.time(), 'code': code, **({'why': why(lines, code)} if code else {})}); return code

if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
