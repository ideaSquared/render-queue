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
python render.py update                                          # the newest version, if its tests pass here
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
usually use. While the card does not answer at all, nothing new starts on it. While a job waits for
memory, one that fits and takes 3 minutes or less may go first. The message says which program uses the most.

### Two jobs on the graphics card

One at a time is the rule. `--share` lets a job run beside another one, if all of this is true:

- both said `--share`: only for work whose result does not depend on time, so never for filming, recording or measuring speed
- both names (without their numbers) went well at least twice and their memory was measured; neither ever failed beside another job, or took over 20% longer there
- the card has room for the most that both ever used, a quarter more, and 1.5 GB on top
- the card and its video encoder are at most half busy, twice in a row (one encode fills the encoder, so two never share), and the PC has 8 GB of memory free

This makes a full card unlikely, not impossible: Windows lets nobody reserve graphics memory, and a game may start at any moment.

### Updates

`python render.py update` fetches the newest `main`, runs its tests in a folder of its own, and only then makes it live. The window
starts again by itself.

### Stopped and frozen jobs

- Stopping a job ends everything it started, and the next one waits until all of that is gone. What a job leaves running when it
  finishes is ended too.
- A job is frozen when it says nothing for 10 minutes (or three times as long as it usually takes or as `-m` says, if that is longer; 20 minutes
  if nobody knows) and uses next to no processor time in that time. The queue stops it, and it ends with exit code 124. For a
  graphics card job, the reason also says how much graphics memory was free at that moment.
- A command that only waits for a program outside the queue, such as an open Unity Editor, looks the same. Start it with
  `--with Unity`: then what Unity does counts as its work. An honest `-m`, or some output now and then, helps too.
- If `render.py` itself is killed, its job ends with it. What survives that is ended before the next job starts,
  unless it began in the last tenths of a second.
- Time that the PC slept does not count.
- A job that works but takes three times as long as expected, and at least 10 minutes, is not stopped. The window tells you once.

The queue's state, history and logs are in `~/.claude/tools/render-queue`, not in this repo. Every copy of the script on a PC
shares them, so there is one queue. `RENDER_QUEUE_DIR` uses another folder, which is a separate queue: use it for tests.
