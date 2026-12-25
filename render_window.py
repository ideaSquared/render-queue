"""A small window that stays on top: what renders now and how far it is, who waits, and what is done. Open it with: python render.py window. It only looks."""
import msvcrt, os, sys, time, tkinter as tk
import render
from render import long
BACK, CARD, TEXT, DIM, GO, BAD = '#14161c', '#1f232d', '#f2f3f5', '#8d94a3', '#4cc38a', '#ff6b6b'
WIDE = 400

class Window:
    def __init__(self):
        self.w = tk.Tk(); self.w.title('Render queue'); self.w.configure(bg=BACK); self.w.attributes('-topmost', True); self.w.resizable(False, False)
        self.w.geometry(f'+{self.w.winfo_screenwidth() - WIDE - 40}+40'); self.c = tk.Canvas(self.w, width=WIDE, height=100, bg=BACK, highlightthickness=0); self.c.pack(); self.first = {}; self.tick()

    def line(self, x, y, s, colour=TEXT, size=10, bold=False, right=False, room=WIDE - 40):
        """One line of text, cut with ... where it has no more room."""
        i = self.c.create_text(x, y, text=s, fill=colour, font=('Segoe UI', size, 'bold' if bold else 'normal'), anchor='ne' if right else 'nw')
        while len(s) > 4 and self.c.bbox(i)[2] - self.c.bbox(i)[0] > room: s = s[:-1]; self.c.itemconfig(i, text=s.rstrip() + '...')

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
        c = self.c; c.delete('all'); y = 14; edge = WIDE - 20; past = render.past(4)[::-1]; queue = 0
        for lane, name in (('gpu', 'GRAPHICS CARD'), ('cpu', 'PROCESSOR')):
            jobs, waits, at = render.running(lane), render.tickets(lane), render.starts(lane); queue += len(waits)
            if not jobs and not waits: self.line(20, y, name, DIM, 8, True); self.line(edge, y - 1, 'free', DIM, 9, right=True); y += 24; continue
            for job in jobs:
                bar, left = job['bar'], self.left(job); high = 104 if bar else 92 if left else 76; c.create_rectangle(10, y - 4, WIDE - 10, y + high - 4, fill=CARD, outline=''); self.line(20, y + 4, name, GO, 8, True); self.line(edge, y + 3, long(time.time() - job['since']), DIM, 9, right=True)
                self.line(20, y + 21, job['what'], TEXT, 12, True); self.line(20, y + 45, job['project'], DIM, 9)
                if bar:
                    part = min(1, bar[0] / bar[1]); c.create_rectangle(20, y + 68, edge, y + 74, fill='#333947', outline=''); c.create_rectangle(20, y + 68, 20 + (edge - 20) * part, y + 74, fill=GO, outline='')
                    self.line(20, y + 78, f'{bar[2]}  {bar[0]} of {bar[1]}'.strip(), DIM, 9, room=210)
                if bar or left: self.line(edge, y + (78 if bar else 64), left or f'{part:.0%}', DIM, 9, right=True)
                y += high + 8
            for k, ((came, _, what, _), soon) in enumerate(list(zip(waits, at))[:5], 1): self.line(20, y, f'{k}   {what}', TEXT, 10, room=255); self.line(edge, y, f'in about {long(soon)}' if soon else f'waiting {long(time.time() - came)}', DIM, 9, right=True); y += 22
            if len(waits) > 5: self.line(20, y, f'and {len(waits) - 5} more', DIM, 9); y += 20
            y += 6
        if past:
            self.line(20, y, 'DONE', DIM, 8, True); y += 18
            for j in past:
                ok, top = j['code'] == 0, y; self.line(20, y, ('✓  ' if ok else '✕  ') + j['what'], DIM if ok else BAD, 10, room=250); self.line(edge, y, ('' if ok else 'failed, ') + long(j['until'] - j['since']), DIM if ok else BAD, 9, right=True); y += 21
                if ok: continue
                i = c.create_text(38, y, text=j.get('why', f"exit code {j['code']}, from before reasons were kept")[:220], fill=TEXT, font=('Segoe UI', 9), anchor='nw', width=edge - 38); y = c.bbox(i)[3] + 2
                if j.get('log') and os.path.exists(j['log']):
                    self.line(38, y, 'Click to see all it said', DIM, 8); y += 17; hit = c.create_rectangle(10, top, WIDE - 10, y, fill='', outline=''); c.tag_bind(hit, '<Button-1>', lambda _, log=j['log']: os.startfile(log))
                y += 5
            y += 6
        if int(c['height']) != y + 4: c.configure(height=y + 4)
        self.w.title(f'Render queue: {queue} waiting' if queue else 'Render queue')

    def tick(self):
        try: self.draw()
        except OSError: pass          # a file that is being written: next time
        self.w.after(1000, self.tick)

if __name__ == '__main__':
    render.HERE.mkdir(parents=True, exist_ok=True); only = open(render.HERE / 'window.lock', 'w')
    try: msvcrt.locking(only.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError: sys.exit()          # it is open already
    Window().w.mainloop()
