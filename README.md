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
```

`python render.py --help` explains the rest.

The queue's state, history and logs are in `~/.claude/tools/render-queue`, not in this repo. Every copy of the script on a PC
shares them, so there is one queue. `RENDER_QUEUE_DIR` uses another folder, which is a separate queue: use it for tests.
