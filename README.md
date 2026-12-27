# render-queue

Shares one Windows PC between all the projects that do heavy work on it. Put `render.py` in front of a heavy command (a
Blender render, a video encode, an export): it waits for its turn, runs the command and gives back its exit code.

Windows only: it uses Windows file locks and job objects. `eng setup` clones it on every machine, but on macOS and Linux
it does nothing useful.

## Getting started

Needs Python 3.10 or later, and nothing to install.

```powershell
python render.py -n "Harbour film, shot 3" -m 2 blender -b ...   # graphics card: one at a time
python render.py --cpu -n "Export the maps" python export.py     # no graphics card: two at a time
python render.py hold 20 Unity filming                           # keep the turn, for work that is many commands
python render.py status                                          # what runs, who waits, why things failed
python render.py window                                          # the same in a small window
python render.py pause 60                                        # nothing new starts for an hour (or until resume)
python render.py resume
python render.py stop harbour shot 3                             # stop a running job, by words from its project and name
python render.py first harbour shot 3                            # move a waiting job to the top
python render.py remove harbour shot 3                           # take a waiting job out
python render.py priority harbour garden                         # these projects go before all others ("none" clears it)
```

`python render.py --help` explains the rest.

### The window

- Pause and Resume, a Today view, and a mini mode: one thin strip. Drag it to move it, double-click it to go back.
- When more than five wait, click "and 18 more" to see them all.
- Right-click a job to stop it, move it to the top or take it out of the queue.
- A solid bar is measured progress; a striped one is an estimate from earlier runs.
- Closing it leaves an icon by the clock, which tells you when a job fails or the queue is empty. Right-click the icon to quit.
- The `⋯` menu has "Start at sign-in".

A graphics card job also waits while something else, such as a game, is using the card (NVIDIA only: it asks `nvidia-smi`).
"Move to the top" starts it anyway.

The queue also remembers how much graphics memory a job used. The next one of that name (numbers in it do not count, so "part 2"
learns from "part 1") waits until that much is free, for 5 minutes at most. For a new name it goes by what the project's jobs
usually use. While the card does not answer at all, nothing new starts on it. The message says which program uses the most.

### Stopped and frozen jobs

- Stopping a job ends everything it started, and the next one waits until all of that is gone. What a job leaves running when it
  finishes is ended too.
- A job is frozen when it says nothing for 10 minutes (or three times as long as it usually takes or as `-m` says, if that is longer; 20 minutes
  if nobody knows) and uses next to no processor time in that time. The queue stops it, and it ends with exit code 124. For a
  graphics card job, the reason also says how much graphics memory was free at that moment.
- A command that only waits for a program outside the queue, such as an open Unity Editor, looks the same. Start it with
  `--with Unity`: then what Unity does counts as its work. An honest `-m`, or some output now and then, helps too.
- Time that the PC slept does not count.

The queue's state, history and logs are in `~/.claude/tools/render-queue`, not in this repo. Every copy of the script on a PC
shares them, so there is one queue. `RENDER_QUEUE_DIR` uses another folder, which is a separate queue: use it for tests.
