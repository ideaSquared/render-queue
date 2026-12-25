# CLAUDE.md

A queue for heavy work on one Windows PC: `render.py` is the queue, `render_window.py` the small window,
`render_tray.py` its icon by the clock. See README.md.

## Working rules

- Python standard library only. There is nothing to type-check. Run `python -m unittest` before you call a change done; it uses
  its own queues, never the real one. To try something by hand, set `RENDER_QUEUE_DIR` to an empty folder first, and `RENDER_SMI=none`
  so that the real graphics card does not hold it up.
- `main` only takes pull requests with a passing `test` job. Work in a separate worktree, so the live copy stays on `main`.
- This is live on the PC as soon as it is saved: other projects' jobs start from this folder. Keep the file names and formats
  in the queue folder compatible, because jobs that started on the old version are still using them.
- Never commit queue state or logs: they name other projects and their files.

## Logging

- Output is CLI output for people, so it uses `print`, not `@ideasquared/log`. Never print secrets or personal data.
- Load the `logging` skill (`.claude/skills/logging/SKILL.md`) before adding output lines.
