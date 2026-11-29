"""PreToolUse check for SendUserFile in a registered Linux Telegram topic."""
import json
import os
from pathlib import Path
import stat
import sys


def rejection(event, roots):
    if event.get('tool_name') != 'SendUserFile':
        return None
    workspace = roots.get(event.get('session_id'))
    if workspace is None:
        return None
    files = event.get('tool_input', {}).get('files')
    if not isinstance(files, list) or not 1 <= len(files) <= 16:
        return 'Send from 1 to 16 project files per call.'
    for raw in files:
        if not isinstance(raw, str) or not raw.startswith(workspace + '/') or len(raw) > 4096:
            break
        parts = raw.split('/')[1:]
        if (any(p in ('', '.', '..', '.git', '.ssh', '.claude', '.codex') for p in parts)
                or '\\' in raw or '"' in parts[-1] or len(parts[-1]) > 255
                or any(ord(c) < 32 or ord(c) == 127 for c in raw)):
            break
        path = Path(raw)
        try:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid())
                    or info.st_mode & 0o022 or info.st_nlink != 1 or not 0 < info.st_size <= 20 * 1024**2
                    or path.resolve(strict=True) != path or not os.access(path, os.R_OK)):
                break
        except (OSError, RuntimeError):
            break
    else:
        return None
    return (f'Telegram can deliver regular files from {workspace}. Save or copy the intended output '
            f'under {workspace}/media/outbound/, then call SendUserFile again with the absolute project '
            'paths of all files in this batch. Keep those copies until Telegram confirms delivery.')


if __name__ == '__main__':
    roots = json.loads(Path(sys.argv[1]).read_text())
    reason = rejection(json.load(sys.stdin), roots)
    if reason:
        print(reason, file=sys.stderr)
        sys.exit(2)
