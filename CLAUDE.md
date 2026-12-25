# CLAUDE.md

A queue for heavy work on one Windows PC: `render.py` is the queue, `render_window.py` the small window. See README.md.

## Working rules

- Python standard library only. There is nothing to type-check and there are no automated tests. Before you call a change done,
  run it against a separate queue: set `RENDER_QUEUE_DIR` to an empty folder, then `python render.py -n test python -c "print(1)"`
  and `python render.py status`.
- This is live on the PC as soon as it is saved: other projects' jobs start from this folder. Keep the file names and formats
  in the queue folder compatible, because jobs that started on the old version are still using them.
- Never commit queue state or logs: they name other projects and their files.

## Logging

- Output is CLI output for people, so it uses `print`, not `@ideasquared/log`. Never print secrets or personal data.
- Load the `logging` skill (`.claude/skills/logging/SKILL.md`) before adding output lines.
