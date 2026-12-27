"""A small window that stays on top: what renders now and how far it is, who waits, and what is done. Open it with: python render.py window.
Right-click a job to stop it, move it or take it out. It hides to an icon by the clock (render_tray.py), and can shrink to one thin strip."""
import ctypes, json, msvcrt, os, queue, re, subprocess, sys, time, tkinter as tk
import render, render_tray
from render import long
BACK, CARD, TEXT, DIM, GO, BAD, WARN, TRACK, FAINT = '#14161c', '#1f232d', '#f2f3f5', '#8d94a3', '#4cc38a', '#ff6b6b', '#ffb454', '#333947', '#4a7d69'
WIDE, STRIP = 400, 34
BUSY = 180          # seconds without a break before "the queue is empty" is worth telling

def on_screen(x, y, wide, screen):
    """Whether enough of a window there can be seen to get hold of it. screen: left, top, width, height of all screens together."""
    left, top, width, height = screen; return left + 40 - wide <= x <= left + width - 40 and top - 10 <= y <= top + height - 30

def estimate(job):
    """How far a job probably is, from its time alone: never so far that it looks done."""
    return min(.95, max(0, time.time() - job['since']) / job['takes']) if job['takes'] else None

def sums(entries):
    """A day: jobs done, failed and stopped, graphics card seconds per project (most first), and the three longest waits."""
    stopped = sum(1 for j in entries if j.get('stopped')); done = sum(1 for j in entries if j['code'] == 0 and not j.get('stopped')); card = {}
    for j in entries:
        if j.get('lane', 'gpu') == 'gpu': card[j['project']] = card.get(j['project'], 0) + j['until'] - j['since']
    waits = sorted(((j['since'] - j['came'], j['what']) for j in entries if j.get('came')), reverse=True)[:3]
    return done, len(entries) - done - stopped, stopped, sorted(card.items(), key=lambda x: -x[1]), waits

class Window:
    def __init__(self, tray=False, hidden=False):
        self.w = tk.Tk(); self.w.withdraw(); self.w.title('Render queue'); self.w.configure(bg=BACK); self.w.resizable(False, False)
        self.c = tk.Canvas(self.w, width=WIDE, height=100, bg=BACK, highlightthickness=0); self.c.pack()
        self.first, self.hits, self.cache, self.menu, self.grip = {}, [], {}, None, None; self.today_view = False; self.whole = {}          # the lanes that show everybody who waits: how many rows down each is scrolled
        self.started = time.time(); self.seen = {self.key(j) for j in render.past(50)}; self.since_busy = None; self.counted = []; self.unseen = None; self.slow = set(); self.again = None; self.new = self.touched('new')
        self.cfg = self.load(); self.mini = self.cfg['mini']; self.shown = self.touched()
        self.events = queue.Queue(); self.tray = render_tray.Tray(self.events) if tray else None
        self.c.bind('<Button-1>', self.press); self.c.bind('<B1-Motion>', self.drag); self.c.bind('<ButtonRelease-1>', self.release)
        self.c.bind('<Double-Button-1>', lambda _: self.mini and self.mode(False)); self.c.bind('<Button-3>', self.right); self.c.bind('<MouseWheel>', self.wheel)
        self.w.bind('<FocusIn>', lambda _: self.look()); self.w.protocol('WM_DELETE_WINDOW', self.hide if tray else self.quit)
        self.w.overrideredirect(self.mini); self.place(); self.read(); self.draw()
        if not hidden: self.w.deiconify(); self.w.attributes('-topmost', True)
        elif tray: self.w.after(10000, self.unless_icon)          # at sign-in the taskbar can take a while
        self.tick(); self.poll()

    # settings and place

    def load(self):
        """window.json, or the defaults for whatever in it cannot be used."""
        cfg = {'mini': False, 'told': False, 'full': None, 'strip': None}
        try: saved = json.loads((render.HERE / 'window.json').read_text(encoding='utf8'))
        except (OSError, ValueError): return cfg
        if not isinstance(saved, dict): return cfg
        for k in ('mini', 'told'): cfg[k] = saved.get(k) is True
        for k in ('full', 'strip'):
            v = saved.get(k)
            if isinstance(v, list) and len(v) == 2 and all(type(n) is int for n in v): cfg[k] = v
        return cfg

    def save(self):
        try: (render.HERE / 'window.json').write_text(json.dumps(self.cfg), encoding='utf8')
        except OSError: pass          # the place is only a comfort

    def place(self):
        at = self.cfg['strip' if self.mini else 'full']; screen = [ctypes.windll.user32.GetSystemMetrics(n) for n in (76, 77, 78, 79)]
        x, y = at if at and on_screen(*at, WIDE, screen) else (self.w.winfo_screenwidth() - WIDE - 40, 40)
        self.w.geometry(f'+{x}+{y}')

    def remember(self):
        if self.w.state() != 'normal' or not self.w.winfo_ismapped(): return
        at = re.search(r'\+(-?\d+)\+(-?\d+)$', self.w.geometry()); key = 'strip' if self.mini else 'full'
        if at and self.cfg[key] != (new := [int(at[1]), int(at[2])]): self.cfg[key] = new; self.save()

    def mode(self, mini):
        self.remember(); hidden = self.w.state() == 'withdrawn'; self.mini = self.cfg['mini'] = mini; self.save()
        self.w.withdraw(); self.w.overrideredirect(mini); self.place(); self.draw()
        if not hidden: self.w.deiconify(); self.w.attributes('-topmost', True)

    # showing and closing

    def look(self): self.unseen = None

    def show(self):
        self.look(); self.w.deiconify(); self.w.attributes('-topmost', True); self.w.lift(); self.refresh()

    def unless_icon(self):
        if not self.tray.added: self.show()

    def hide(self):
        self.remember()
        if not self.tray.added:          # no icon to get it back with: the taskbar has to do (the strip cannot go there, so it stays)
            if not self.mini: self.w.iconify()
            return
        self.w.withdraw()
        if not self.cfg['told']: self.tray.notify('Render queue is still running', 'It is by the clock. Click its icon to open it, right-click to quit.'); self.cfg['told'] = True; self.save()

    def quit(self):
        self.remember()
        if self.tray: self.tray.close()
        self.w.destroy()

    def touched(self, what='show'):
        try: return (render.HERE / f'window.{what}').stat().st_mtime_ns
        except OSError: return None

    def poll(self):
        """What cannot wait a second: the icon by the clock, and another start that asks this one to show itself."""
        while not self.events.empty():
            e = self.events.get()
            if e == 'quit': return self.quit()
            if e == 'open': self.show(); self.w.focus_force()
            elif e in ('pause', 'resume'): self.act(render.pause if e == 'pause' else render.resume)
        if (t := self.touched()) != self.shown: self.shown = t; self.show()
        if self.touched('new') != self.new: self.again = ['--hidden'] if self.w.state() == 'withdrawn' else []; return self.quit()          # render.py update: the code below starts the new version
        self.w.after(200, self.poll)

    # what is there

    def key(self, job): return job['since'], job['until'], job['what']

    def history(self, name, read):
        """What read() gives, read again only when the history or the day has changed."""
        try: s = render.DONE.stat(); stamp = s.st_mtime_ns, s.st_size, time.strftime('%j')
        except OSError: stamp = None
        if name not in self.cache or self.cache[name][0] != stamp: self.cache[name] = stamp, read()
        return self.cache[name][1]

    def read(self):
        self.lanes = {lane: (render.running(lane), render.tickets(lane)) for lane in render.LANES}; self.pause = render.paused()

    def counts(self): return sum(len(r) for r, _ in self.lanes.values()), sum(len(t) for _, t in self.lanes.values())

    def news(self, entries, busy, at):
        """What to tell now: [(title, text)]. A job that failed, and a queue that is empty again after a long spell."""
        out = []
        for j in entries:
            if self.key(j) in self.seen or j['until'] < self.started: continue
            self.seen.add(self.key(j)); self.counted.append(j)
            if j['code'] and not j.get('stopped'): self.unseen = j['what']; out.append((f"Failed: {j['what']}", f"{j['project']}: {j.get('why', 'exit code ' + str(j['code']))}"))
        if busy: self.since_busy = self.since_busy or at; return out
        if self.since_busy and at - self.since_busy >= BUSY:
            done, failed, stopped, *_ = sums(self.counted); parts = [f"{done} job{'' if done == 1 else 's'} done"] * bool(done) + [f'{failed} failed'] * bool(failed) + [f'{stopped} stopped'] * bool(stopped)
            out.append(('Render queue', 'Queue is empty' + (': ' + ', '.join(parts) if parts else '')))
        self.since_busy = None; self.counted = []; return out

    def late(self):
        """What to tell about jobs that run far too long, once for each."""
        out = []
        for lane, (jobs, waits) in self.lanes.items():
            for j in jobs:
                if render.late(j) and (j['since'], j['what']) not in self.slow:
                    self.slow.add((j['since'], j['what'])); out.append((f"Still running: {j['what']}", f"{j['project']}: {long(time.time() - j['since'])}" + (f", expected {long(max(j.get('takes') or 0, j.get('said') or 0))}" if j.get('takes') else '') + (f'. {len(waits)} waiting behind it' if waits else '')))
        return out

    def refresh(self):
        self.read(); run, waiting = self.counts()          # before the history: a job writes how it ended before it lets go
        news = self.news(self.history('new', lambda: render.past(50)), run + waiting > 0, time.time()) + self.late()
        if self.tray:
            for n in news: self.tray.notify(*n)
            jobs = [j for r, _ in self.lanes.values() for j in r]; more = f', {waiting} waiting' if waiting else ''
            colour = 'paused' if self.pause else 'failed' if self.unseen else 'busy' if run or waiting else 'free'
            what = f'failed: {self.unseen}' if colour == 'failed' else ('paused, ' if self.pause else '') + (jobs[0]['what'] if jobs else 'free' if not waiting else 'nothing runs') + more
            self.tray.state(colour, f'Render queue: {what}', bool(self.pause))
        if self.w.state() != 'withdrawn': self.draw()
        self.w.title(f'Render queue: {waiting} waiting' if waiting else 'Render queue')

    def tick(self):
        self.w.after(1000, self.tick)
        try: self.remember(); self.refresh()
        except OSError: pass          # a file that is being written: next time

    # clicks: the canvas is drawn anew each second, so it keeps its own list of what is where

    def hit(self, x, y, which):
        return next((h[which] for h in reversed(self.hits) if h[0][0] <= x <= h[0][2] and h[0][1] <= y <= h[0][3] and h[which]), None)

    def press(self, e):
        self.look()
        if self.mini: self.grip = e.x_root - self.w.winfo_x(), e.y_root - self.w.winfo_y()
        elif action := self.hit(e.x, e.y, 1): action()

    def drag(self, e):
        if self.mini and self.grip: self.w.geometry(f'+{e.x_root - self.grip[0]}+{e.y_root - self.grip[1]}')

    def release(self, _):
        if self.grip: self.grip = None; self.w.update_idletasks(); self.remember()

    def right(self, e):
        self.look(); (self.hit(e.x, e.y, 2) or self.app_menu)()

    def wheel(self, e):
        for lane in self.whole: self.whole[lane] -= (e.delta > 0) - (e.delta < 0)          # draw_full keeps it within the list
        if self.whole: self.draw()

    def toggle_whole(self, lane):
        if self.whole.pop(lane, None) is None: self.whole[lane] = 0
        self.draw()

    def act(self, f, *args):
        try: f(*args)
        except OSError: pass          # the job has just gone
        self.refresh()

    def new_menu(self):
        if self.menu: self.menu.destroy()
        self.menu = tk.Menu(self.w, tearoff=0); return self.menu

    def popup(self, m):
        try: m.tk_popup(*self.w.winfo_pointerxy())
        finally: m.grab_release()

    # the menus are made when asked for and hold on to their own job, whatever is in that spot by the time of the choice

    def running_menu(self, job):
        m = self.new_menu()
        if job.get('stops'): sub = tk.Menu(m, tearoff=0); sub.add_command(label='Yes, stop it', command=lambda: self.act(render.stop, job)); m.add_cascade(label='Stop this job', menu=sub)
        else: m.add_command(label='Stop this job (started by an older version)', state='disabled')
        return m

    def waiting_menu(self, ticket):
        m = self.new_menu(); can = render.can_change(ticket); why = '' if can else ' (older version)'
        for label, f in (('Move to the top', render.move_first), ('Take out of the queue', render.remove)):
            m.add_command(label=label + why, state='normal' if can else 'disabled', command=lambda f=f: self.act(f, ticket))
        return m

    def pause_menu(self):
        m = self.new_menu()
        for label, minutes in (('Until I resume', None), ('For 1 hour', 60), ('For 2 hours', 120)): m.add_command(label=label, command=lambda n=minutes: self.act(render.pause, n))
        return m

    def app_menu(self, show=True):
        m = self.new_menu()
        if self.mini:
            m.add_command(label='Full window', command=lambda: self.mode(False))
            m.add_command(label='Resume' if self.pause else 'Pause until I resume', command=lambda: self.act(render.resume if self.pause else render.pause))
        self.sign_in = tk.BooleanVar(self.w, render_tray.starts_at_sign_in())
        m.add_checkbutton(label='Start at sign-in', variable=self.sign_in, command=lambda: render_tray.start_at_sign_in(self.sign_in.get()))
        m.add_separator(); m.add_command(label='Quit', command=self.quit)
        if show: self.popup(m)
        return m

    # drawing

    def line(self, x, y, s, colour=TEXT, size=10, bold=False, right=False, room=WIDE - 40, anchor=None):
        """One line of text, cut with ... where it has no more room. Gives back how wide it came out."""
        i = self.c.create_text(x, y, text=s, fill=colour, font=('Segoe UI', size, 'bold' if bold else 'normal'), anchor=anchor or ('ne' if right else 'nw'))
        wide = lambda: self.c.bbox(i)[2] - self.c.bbox(i)[0]
        while len(s) > 4 and wide() > room: s = s[:-1]; self.c.itemconfig(i, text=s.rstrip() + '...')
        return wide()

    def box(self, x0, y0, x1, y1, colour): self.c.create_rectangle(x0, y0, x1, y1, fill=colour, outline='')

    def bar(self, x0, y, x1, high, part, real):
        """A full green bar is measured. A striped, dimmer one is only a guess from the time."""
        self.box(x0, y, x1, y + high, TRACK); end = x0 + (x1 - x0) * part
        if real: self.box(x0, y, end, y + high, GO)
        else:
            for x in range(x0, int(end), 7): self.box(x, y, min(x + 4, end), y + high, FAINT)

    def chip(self, x, y, label, action, colour=TEXT, fill=CARD, right=False):
        """A small button. Gives back where its other side is."""
        i = self.c.create_text(x + (-9 if right else 9), y + 4, text=label, fill=colour, font=('Segoe UI', 9), anchor='ne' if right else 'nw')
        x0, _, x1, _ = self.c.bbox(i); x0, x1 = x0 - 8, x1 + 8; self.c.tag_raise(i, self.c.create_rectangle(x0, y, x1, y + 24, fill=fill, outline=''))
        self.hits.append(((x0, y, x1, y + 24), action, None)); return x0 if right else x1

    def left(self, job):
        """How long it still takes: from the speed seen since this part began, or else from earlier runs."""
        bar, place = job['bar'], job['place']
        if bar:
            key, first = (job['since'], bar[2], bar[1]), self.first.get(place)
            if first is None or first[0] != key or bar[0] < first[2]: self.first[place] = first = (key, time.time(), bar[0])
            made, spent = bar[0] - first[2], time.time() - first[1]
            if made >= 3 and spent > 5: return f'about {long(spent / made * (bar[1] - bar[0]))} left'
        rest = (job['takes'] or 0) - (time.time() - job['since']); return f'about {long(rest)} left' if rest > 0 else 'longer than it usually takes' if job['takes'] else ''

    def draw(self):
        self.c.delete('all'); self.hits = []
        high = self.draw_strip() if self.mini else self.draw_full()
        if int(self.c['height']) != high: self.c.configure(height=high)

    def draw_strip(self):
        jobs = [j for r, _ in self.lanes.values() for j in r]; waiting = self.counts()[1]; mid = STRIP // 2
        self.c.create_rectangle(0, 0, WIDE - 1, STRIP - 1, outline=TRACK)
        if not jobs:
            name = 'Paused' if self.pause else f'{waiting} waiting' if waiting else 'Free'
            self.line(12, mid, name, WARN if self.pause else DIM, 10, True, anchor='w'); return STRIP
        job = jobs[0]; real = job['bar']; part = min(1, real[0] / real[1]) if real else estimate(job)
        more = f'+{len(jobs) - 1}  ' if len(jobs) > 1 else ''
        self.line(12, mid, more + job['what'], WARN if self.pause or render.stuck(job) else TEXT, 10, anchor='w', room=175)
        if part is not None: self.bar(198, mid - 3, 288, 6, part, bool(real))
        left = self.left(job).replace('about ', '').replace('longer than it usually takes', 'over time') or (f'{part:.0%}' if real else long(time.time() - job['since']))
        self.line(WIDE - 10, mid, left, DIM, 9, anchor='e', room=92); return STRIP

    def draw_full(self):
        edge = WIDE - 20; run, queued = self.counts()
        if self.pause: self.chip(10, 8, 'Resume', lambda: self.act(render.resume), BACK, WARN)
        else: self.chip(10, 8, 'Pause  ▾', lambda: self.popup(self.pause_menu()))
        x = self.chip(WIDE - 10, 8, '⋯', self.app_menu, right=True); x = self.chip(x - 6, 8, 'Mini', lambda: self.mode(True), right=True)
        self.chip(x - 6, 8, 'Today', self.toggle_today, BACK if self.today_view else TEXT, GO if self.today_view else CARD, right=True); y = 44
        if self.pause:
            until = self.pause['until']; how = f'starts again in about {long(until - time.time() + 59)}' if until else 'until you resume'
            self.line(20, y, ('Paused after this job, ' if run else 'Paused, ' if until else 'Paused ') + how, WARN, 10); y += 26
        for lane, name in (('gpu', 'GRAPHICS CARD'), ('cpu', 'PROCESSOR')):
            (jobs, waits), at = self.lanes[lane], render.starts(lane)
            if not jobs:
                self.line(20, y, name, DIM, 8, True)
                if not waits: self.line(edge, y - 1, 'free', DIM, 9, right=True)
                y += 24 if not waits else 20
            for job in jobs: y = self.card(job, name, y)
            if waits and lane == 'gpu' and (busy := render.card_busy()):
                i = self.c.create_text(20, y, text=busy, fill=WARN, font=('Segoe UI', 9), anchor='nw', width=edge - 20); y = self.c.bbox(i)[3] + 2
                self.line(20, y, 'Move to the top starts a job anyway', DIM, 8); y += 21
            rows, top = 5, 0
            if lane in self.whole:          # as many as fit on the screen above what is done; the wheel brings the others
                rows = max(10, (self.w.winfo_screenheight() - self.w.winfo_y() - y - 270) // 22); top = self.whole[lane] = min(max(0, self.whole[lane]), max(0, len(waits) - rows))
            for k, ((came, _, what, ticket), soon) in list(enumerate(zip(waits, at), 1))[top:top + rows]:
                self.line(20, y, f'{k}   {what}', TEXT, 10, room=255); self.line(edge, y, f'in about {long(soon)}' if soon else f'waiting {long(time.time() - came)}', DIM, 9, right=True)
                self.hits.append(((10, y - 1, WIDE - 10, y + 21), None, lambda t=ticket: self.popup(self.waiting_menu(t)))); y += 22
            if len(waits) > 5:
                if lane in self.whole and len(waits) > rows: self.line(edge, y, f'{top + 1} to {top + rows} of {len(waits)}, scroll for more', DIM, 9, right=True)
                self.line(20, y, '▴  Show fewer' if lane in self.whole else f'▾  and {len(waits) - 5} more, click to see all', GO, 9)
                self.hits.append(((10, y - 1, WIDE - 10, y + 19), lambda lane=lane: self.toggle_whole(lane), None)); y += 20
            if waits or jobs: y += 6
        y = self.draw_today(y + 4) if self.today_view else self.draw_done(y + 4)
        if run or queued: self.line(edge, y, 'Right-click a job for options', '#5d6473', 8, right=True); y += 18
        return y + 4

    def card(self, job, name, y):
        edge = WIDE - 20; real, stuck = job['bar'], render.stuck(job); left = self.left(job); high = 104 if real or job['takes'] else 76
        self.box(10, y - 4, WIDE - 10, y + high - 4 + (18 if stuck else 0), CARD)
        self.line(20, y + 4, name, GO, 8, True); self.line(edge, y + 3, long(time.time() - job['since']), DIM, 9, right=True)
        self.line(20, y + 21, job['what'], TEXT, 12, True); self.line(20, y + 45, job['project'], DIM, 9)
        if real:
            part = min(1, real[0] / real[1]); self.bar(20, y + 68, edge, 6, part, True)
            self.line(20, y + 78, f'{real[2]}  {real[0]} of {real[1]}'.strip(), DIM, 9, room=210); self.line(edge, y + 78, left or f'{part:.0%}', DIM, 9, right=True)
        elif job['takes']:
            self.bar(20, y + 68, edge, 6, estimate(job), False)
            self.line(20, y + 78, 'estimate (time limit)' if job.get('hold') else 'estimate', DIM, 9); self.line(edge, y + 78, left, DIM, 9, right=True)
        if stuck: self.line(20, y + high - 6, f"Quiet for {long(job['quiet'])}, may be stuck", WARN, 9, True); high += 18
        self.hits.append(((10, y - 4, WIDE - 10, y + high - 4), None, lambda: self.popup(self.running_menu(job))))
        return y + high + 2

    def draw_done(self, y):
        edge = WIDE - 20; past = self.history('done', lambda: render.past(4))[::-1]
        if not past: return y
        self.line(20, y, 'DONE', DIM, 8, True); y += 18
        for j in past:
            stopped = j.get('stopped'); ok, top = j['code'] == 0 or stopped, y; took = long(j['until'] - j['since'])
            self.line(20, y, ('■  ' if stopped else '✓  ' if ok else '✕  ') + j['what'], DIM if ok else BAD, 10, room=250)
            self.line(edge, y, ('stopped, ' if stopped else '' if ok else 'failed, ') + took, DIM if ok else BAD, 9, right=True); y += 21
            if stopped and j.get('why', '').startswith('Stopped with a command'): self.line(38, y - 2, j['why'], DIM, 8, room=edge - 38); y += 16
            if ok: continue
            i = self.c.create_text(38, y, text=j.get('why', f"exit code {j['code']}, from before reasons were kept")[:220], fill=TEXT, font=('Segoe UI', 9), anchor='nw', width=edge - 38); y = self.c.bbox(i)[3] + 2
            if j.get('log') and os.path.exists(j['log']):
                self.line(38, y, 'Click to see all it said', DIM, 8); y += 17; self.hits.append(((10, top, WIDE - 10, y), lambda log=j['log']: os.startfile(log), None))
            y += 5
        return y + 6

    def toggle_today(self): self.today_view = not self.today_view; self.draw()

    def draw_today(self, y):
        edge = WIDE - 20; done, failed, stopped, card, waits = sums(self.history('today', render.today))
        self.line(20, y, 'TODAY', DIM, 8, True); y += 18
        self.line(20, y, f'{done} done    {failed} failed    {stopped} stopped', TEXT, 10); y += 28
        if card:
            self.line(20, y, 'Graphics card time', DIM, 9); y += 21
            for project, secs in card[:6]:
                self.line(20, y, project, TEXT, 10, room=250); self.line(edge, y, long(secs), DIM, 9, right=True)
                self.box(20, y + 21, 20 + max(2, (edge - 20) * secs / (card[0][1] or 1)), y + 24, GO); y += 30
            if len(card) > 6: self.line(20, y, f'and {len(card) - 6} more', DIM, 9); y += 20
            y += 4
        if waits:
            self.line(20, y, 'Longest waits', DIM, 9); y += 21
            for wait, what in waits: self.line(20, y, what, TEXT, 10, room=270); self.line(edge, y, long(wait), DIM, 9, right=True); y += 21
            y += 4
        self.line(20, y, 'Unity holds are not counted', DIM, 8); return y + 22

if __name__ == '__main__':
    render.HERE.mkdir(parents=True, exist_ok=True); only = open(render.HERE / 'window.lock', 'w')
    try: msvcrt.locking(only.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError: (render.HERE / 'window.show').touch(); sys.exit()          # it is open already: ask that one to show itself
    window = Window(tray=True, hidden='--hidden' in sys.argv); window.w.mainloop()
    if window.again is not None: only.close(); subprocess.Popen([sys.executable, __file__, *window.again], creationflags=0x8 | 0x200, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
