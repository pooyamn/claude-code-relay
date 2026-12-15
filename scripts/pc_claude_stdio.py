#!/usr/bin/env python3
"""Personal-PC Claude stream owner; requires an exact reviewed handoff.

This is runtime glue, not a company broker or a diagnostic profile. The Windows
parent must separately prove its limited owner token and protected code/policy.
Resume only the exact saved ID, or create the exact ID in a protected explicit
owner-switch manifest. Never fork, copy credentials, reconnect or replay input.
"""
import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pc_native_stdio import OWNER, WORKSPACE_ROOT, _file_identity, attest_workspaces, require_owner
from relay_core.identity import Denied, proc_stat

BINARY = OWNER / '.local/share/pc-migration-native/claude-2.1.321/claude'
BINARY_SHA256 = '426c33815ca6645a772f722fbff10dbf2cbdb124a8aeab733c1365dbf8bbf61f'
MAXIMUM_FRAME_BYTES = 2_097_152
MAXIMUM_NATIVE_RECORD_BYTES = 64 * 1024 * 1024
HELD_SESSION = 'b728b1bc-3d36-4178-aa01-fd9e9b056d9c'


def exact(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise Denied('Exact personal handoff object required')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Denied('Duplicate stream or handoff key')
        result[key] = value
    return result


def decode_frame(body, maximum=MAXIMUM_FRAME_BYTES):
    if not body or len(body) > maximum:
        raise Denied('Complete bounded native Claude frame required')
    value = json.loads(body.decode('utf-8', errors='strict'), object_pairs_hook=unique_object,
                       parse_constant=lambda _: (_ for _ in ()).throw(Denied('Nonfinite native value')))
    if type(value) is not dict:
        raise Denied('Native Claude object required')
    return value


def session_id(value):
    if type(value) is not str or str(uuid.UUID(value)) != value:
        raise Denied('Exact saved native Claude UUID required')
    if value == HELD_SESSION:
        # Actual migration evidence found a pending task_notification on this
        # legacy relay pin. Do not reopen it with auth until reconciled.
        raise Denied('Legacy relay Claude task requires explicit reconciliation')
    return value


def read_pinned(path, digest, *, load_json=False):
    if type(digest) is not str or not re.fullmatch('[a-f0-9]{64}', digest):
        raise Denied('Exact reviewed SHA-256 required')
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or load_json and before.st_size > 65536:
            raise Denied('Literal bounded reviewed file required')
        hasher, body = hashlib.sha256(), bytearray()
        for chunk in iter(lambda: source.read(65536), b''):
            hasher.update(chunk)
            if load_json:
                body.extend(chunk)
                if len(body) > 65536:
                    raise Denied('Handoff exceeds bound')
        if hasher.hexdigest() != digest or _file_identity(before) != _file_identity(os.fstat(source.fileno())) or \
                _file_identity(before) != _file_identity(Path(path).lstat()):
            raise Denied('Reviewed bytes or file identity changed')
    return before, json.loads(body.decode('utf-8'), object_pairs_hook=unique_object) if load_json else None


def validate_handoff(value, workspace, session):
    exact(value, {'schema', 'session_id', 'workspace', 'source_writer', 'uncertain_actions', 'history', 'profile'})
    if value['schema'] != 'ccrelay.personal_claude_handoff.v1' or value['session_id'] != session or \
            value['workspace'] != workspace or value['source_writer'] != 'quiesced' or value['uncertain_actions'] != [] or \
            type(value['uncertain_actions']) is not list or value['profile'] != str(OWNER / '.claude'):
        raise Denied('Exact quiesced handoff with resolved actions and preserved native profile required')
    exact(value['history'], {'path', 'bytes', 'sha256'})
    history = value['history']
    expected = OWNER / '.claude/projects' / re.sub(r'[/\.]', '-', workspace) / (session + '.jsonl')
    if history['path'] != str(expected) or type(history['bytes']) is not int or history['bytes'] <= 0 or \
            type(history['sha256']) is not str or not re.fullmatch('[a-f0-9]{64}', history['sha256']):
        raise Denied('Exact target native transcript and checkpoint digest required')
    return expected


def checked_handoff(path, digest, workspace, session):
    session_id(session)
    if type(path) is not str or not re.fullmatch(
            r'/mnt/c/ProgramData/OracovaNativeRemote/claude-connector-[a-f0-9]{32}/handoff-' + re.escape(session) + r'\.json', path):
        raise Denied('Exact protected Windows handoff path required')
    _, value = read_pinned(path, digest, load_json=True)
    if value.get('schema') == 'ccrelay.personal_claude_start.v1':
        exact(value, {'schema', 'session_id', 'workspace', 'source_writer', 'uncertain_actions', 'history', 'profile'})
        if value != {'schema': 'ccrelay.personal_claude_start.v1', 'session_id': session, 'workspace': workspace,
                     'source_writer': 'owner_switch', 'uncertain_actions': [], 'history': None, 'profile': str(OWNER / '.claude')}:
            raise Denied('Exact protected owner-switch start receipt required')
        transcript = OWNER / '.claude/projects' / re.sub(r'[/\.]', '-', workspace) / (session + '.jsonl')
        if transcript.exists() or transcript.is_symlink():
            raise Denied('Fresh Claude ID already has history; never replace or fall back')
        return transcript, None
    transcript = validate_handoff(value, workspace, session)
    # No provider token is read or copied. Inspect actual native state only.
    for candidate in reversed([transcript, *transcript.parents]):
        metadata = candidate.lstat()
        expected_uid = 1000 if candidate == OWNER or OWNER in candidate.parents else 0
        if stat.S_ISLNK(metadata.st_mode) or metadata.st_uid != expected_uid or metadata.st_mode & 0o022 or \
                candidate != transcript and not stat.S_ISDIR(metadata.st_mode):
            raise Denied('Literal ordinary-owner native transcript path required')
    metadata, _ = read_pinned(transcript, value['history']['sha256'])
    if metadata.st_size != value['history']['bytes']:
        raise Denied('Target history differs from the reviewed source handoff')
    return transcript, metadata


def launch_arguments(session, owner_full_access=False):
    session_id(session)
    if type(owner_full_access) is not bool:
        raise Denied('Explicit boolean owner permission policy required')
    # Do NOT inherit the diagnostic's safe mode, empty tool/MCP list or empty
    # setting sources. Keep source profile/model/provider/customizations.
    settings = {'cleanupPeriodDays': 3650, 'env': {
        'DISABLE_AUTOUPDATER': '1', 'DISABLE_UPDATES': '1',
        'CLAUDE_CODE_RESUME_INTERRUPTED_TURN': '0', 'CLAUDE_CODE_SDK_READS_SESSION_STATE': '1'}}
    return [str(BINARY), '--print', '--input-format', 'stream-json', '--output-format', 'stream-json',
            '--verbose', '--include-partial-messages', '--replay-user-messages', '--resume=' + session,
            '--setting-sources=user,project,local', '--permission-prompt-tool', 'stdio',
            '--permission-mode', 'bypassPermissions' if owner_full_access else 'default',
            '--settings', json.dumps(settings, separators=(',', ':'))]


def launch_environment():
    # Windows launcher must remove WSLENV/provider/router secrets. Native
    # profile files still supply the original project/provider configuration.
    # Native defaults pair HOME/.claude.json with HOME/.claude. Explicitly
    # setting CLAUDE_CONFIG_DIR relocates global JSON into that directory and
    # silently misses the migrated account, MCP and project configuration.
    return {'HOME': str(OWNER), 'USER': 'pou',
            'PATH': '/usr/bin:/bin:' + str(OWNER / '.local/bin'), 'LANG': 'C.UTF-8',
            'DISABLE_AUTOUPDATER': '1', 'DISABLE_UPDATES': '1',
            'CLAUDE_CODE_RESUME_INTERRUPTED_TURN': '0', 'CLAUDE_CODE_SDK_READS_SESSION_STATE': '1'}


def acquire_lease(session):
    root = OWNER / '.native-remote' / 'claude-stream-leases'
    for directory in (root.parent, root):
        directory.mkdir(mode=0o700, exist_ok=True)
        metadata = directory.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != 1000 or metadata.st_mode & 0o077:
            raise Denied('Private literal ordinary-owner stream lease directory required')
    path = root / (session_id(session) + '.lock')
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    lease = os.fdopen(descriptor, 'r+b')
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 1000 or metadata.st_mode & 0o077 or metadata.st_nlink != 1:
            raise Denied('Private single-link native stream lease required')
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lease
    except BaseException:
        lease.close()
        raise


def child_guard(parent):
    # Linux parent-death notification covers an abruptly killed bridge. The
    # inherited kernel lease additionally stays held by the live native child.
    libc = ctypes.CDLL('libc.so.6', use_errno=True)
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
        os._exit(126)


def native_observation(child, image, lease):
    folder = Path('/proc', str(child.pid))
    generation = proc_stat((folder / 'stat').read_text(), child.pid)
    expected_lease = os.fstat(lease.fileno())

    def verify(allow_exited=False):
        def finished():
            if child.poll() is None:
                return False
            if allow_exited:
                # Drain only the SAME already-owned private stdout pipe. No
                # input, reused PID, connection discovery or new producer.
                return True
            raise Denied('Owned native Claude generation ended or changed')

        if finished():
            return
        try:
            raw = (folder / 'stat').read_text()
            # The owned child may exit between poll() and any procfs read.
            # Only confirmed terminal output on its existing pipe may drain.
            if finished():
                return
            if proc_stat(raw, child.pid) != generation:
                raise Denied('Owned native Claude generation ended or changed')
            executable = (folder / 'exe').stat()
            if (executable.st_dev, executable.st_ino) != (image.st_dev, image.st_ino) or \
                    _file_identity(BINARY.lstat()) != _file_identity(image):
                raise Denied('Native Claude executable identity changed')
            rows = [line for line in (folder / 'status').read_text().splitlines() if line.startswith('Uid:')]
            inherited = (folder / 'fd' / str(lease.fileno())).stat()
            if len(rows) != 1 or rows[0].split()[1:] != ['1000'] * 4 or \
                    (inherited.st_dev, inherited.st_ino) != (expected_lease.st_dev, expected_lease.st_ino):
                raise Denied('Actual native UID and inherited kernel lease required')
        except FileNotFoundError:
            if not finished():
                raise  # Missing procfs while still live is NOT terminal proof.

    verify()
    return generation, verify


def stop_owned(child):
    # Only this Popen child/group; never kill unrelated native processes. An
    # interrupted action stays uncertain in the controller, never resubmitted.
    if child.stdin and not child.stdin.closed:
        try:
            child.stdin.close()
        except BrokenPipeError:
            pass
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass  # The same owned group exited between wait and signal.
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait(timeout=5)


def run(workspace, session, checkpoint, checkpoint_sha256, owner_full_access=False, model=None):
    require_owner()
    session_id(session)
    if model is not None and (type(model) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._\[\]-]*', model)):
        raise Denied('Literal native model required')
    os.umask(0o077)
    verify_workspace = attest_workspaces([workspace])
    transcript, history = checked_handoff(checkpoint, checkpoint_sha256, workspace, session)
    image, _ = read_pinned(BINARY, BINARY_SHA256)
    lease, child = acquire_lease(session), None
    selector = None
    read_fd = write_fd = None
    try:
        selector = selectors.DefaultSelector()
        # Recheck after obtaining the exclusive lease, immediately before
        # native resume. No startup recovery is allowed to choose a fresh ID.
        verify_workspace()
        if history is not None and _file_identity(transcript.lstat()) != _file_identity(history) or history is None and (transcript.exists() or transcript.is_symlink()):
            raise Denied('Native history changed before exact resume')
        parent = os.getpid()
        arguments = launch_arguments(session, owner_full_access)
        if history is None:
            arguments[arguments.index('--resume=' + session)] = '--session-id=' + session
        if model is not None: arguments += ['--model', model]
        child = subprocess.Popen(arguments, cwd=workspace, env=launch_environment(),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 start_new_session=True, pass_fds=(lease.fileno(),), preexec_fn=lambda: child_guard(parent))
        generation, verify_native = native_observation(child, image, lease)
        verify_workspace()
        ready = {'type': 'ccrelay_claude_ready', 'session_id': session, 'workspace': workspace, 'uid': 1000,
                 'native_uid': 1000, 'native_pid': child.pid, 'native_generation': generation,
                 'binary_sha256': BINARY_SHA256, 'credential_denied': True, 'checkpoint_sha256': checkpoint_sha256,
                 'inherited_lease': True}
        read_fd, write_fd = os.dup(0), os.dup(1)
        os.set_blocking(read_fd, False)
        os.set_blocking(write_fd, False)
        os.set_blocking(child.stdin.fileno(), False)
        os.set_blocking(child.stdout.fileno(), False)
        forward(selector, child, read_fd, write_fd, ready, verify_workspace, verify_native, session)
    finally:
        try:
            if selector is not None:
                selector.close()
            if child is not None:
                stop_owned(child)
        finally:
            if child is not None:
                child.stdout.close()
            for descriptor in (read_fd, write_fd):
                if descriptor is not None:
                    os.close(descriptor)
            lease.close()


def write_frame(descriptor, body, verify):
    # A measured complete-frame delivery deadline, not a retry/recovery policy.
    view = memoryview(body)
    deadline = time.monotonic() + 30
    with selectors.DefaultSelector() as writable:
        writable.register(descriptor, selectors.EVENT_WRITE)
        while view:
            verify()
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not writable.select(remaining):
                raise TimeoutError('Claude frame delivery outcome unavailable; never replay')
            try:
                count = os.write(descriptor, view)
            except BlockingIOError:
                continue
            if count <= 0:
                raise BrokenPipeError('Native/parent stream closed')
            view = view[count:]


def observer_line(line, session):
    frame = decode_frame(line, MAXIMUM_NATIVE_RECORD_BYTES)
    if len(line) <= MAXIMUM_FRAME_BYTES:
        return line
    # The SDK has already delivered this result to the model. The observer only
    # needs the matching tool ID, error flag, and textual presentation.
    message = frame.get('message')
    if frame.get('type') != 'user' or frame.get('session_id') != session or not isinstance(message, dict):
        raise Denied('Oversized non-tool native event')
    blocks = message.get('content')
    if not isinstance(blocks, list) or not blocks or not all(isinstance(b, dict) and
            b.get('type') == 'tool_result' and isinstance(b.get('tool_use_id'), str) for b in blocks):
        raise Denied('Oversized native event lacks tool receipts')
    for block in blocks:
        content = block.get('content')
        if isinstance(content, list):
            for i, part in enumerate(content):
                if isinstance(part, dict) and part.get('type') in ('document', 'image') and \
                        isinstance(part.get('source'), dict) and part['source'].get('type') == 'base64':
                    content[i] = {'type': 'text', 'text': '[' + part['type'] + ' read by Claude]'}
    frame.pop('tool_use_result', None)
    frame.pop('toolUseResult', None)
    compact = json.dumps(frame, ensure_ascii=False, separators=(',', ':')).encode()
    if len(compact) > MAXIMUM_FRAME_BYTES:
        raise Denied('Native observer event exceeds delivery limit')
    return compact


def forward(selector, child, read_fd, write_fd, ready, verify_workspace, verify_native, session):
    def verify(allow_exited=False):
        verify_workspace()
        verify_native(allow_exited)

    write_frame(write_fd, json.dumps(ready, separators=(',', ':')).encode() + b'\n', verify)
    selector.register(read_fd, selectors.EVENT_READ, 'parent')
    selector.register(child.stdout.fileno(), selectors.EVENT_READ, 'native')
    buffers = {'parent': bytearray(), 'native': bytearray()}
    while True:
        for key, _ in selector.select(1):
            label = key.data
            body = os.read(key.fd, 65536)
            if not body:
                if buffers[label]:
                    raise Denied('Partial native/parent Claude frame at EOF; never replay')
                return  # Controller disposal interrupts only this owned stream.
            verify(label == 'native')
            buffers[label].extend(body)
            while b'\n' in buffers[label]:
                line, _, tail = buffers[label].partition(b'\n')
                buffers[label] = bytearray(tail)
                if label == 'native':
                    line = observer_line(line, session)
                else:
                    frame = decode_frame(line)
                    if frame.get('type') == 'user' and frame.get('session_id') != session:
                        raise Denied('Parent input belongs to a different native session')
                write_frame(child.stdin.fileno() if label == 'parent' else write_fd, line + b'\n',
                            lambda: verify(label == 'native'))
            if len(buffers[label]) > (MAXIMUM_NATIVE_RECORD_BYTES if label == 'native' else MAXIMUM_FRAME_BYTES):
                raise Denied('Partial Claude frame exceeds bound')
        # An exited child can have a final complete result buffered in stdout.
        # Drain to actual EOF; poll() alone is not delivery/terminal evidence.
        verify_workspace()


def reviewed_monitor_ids(source, boundary, session, workspace):
    """Only metadata from an ALREADY HASH-AUTHENTICATED quiesced prefix.

    Monitor timers are not shell jobs. Native resume can misclassify their old
    IDs in an orphan-shell summary. This never certifies a new/tail task.
    """
    source.seek(0)
    uses, tasks = {}, set()
    while source.tell() < boundary:
        row = decode_frame(next(source), MAXIMUM_NATIVE_RECORD_BYTES)
        if source.tell() > boundary: raise Denied('Reviewed record boundary changed')
        cwd = row.get('cwd')
        if row.get('sessionId') != session or type(cwd) is not str or str(Path(cwd)) != cwd or \
                '..' in Path(cwd).parts or not Path(cwd).is_relative_to(workspace) or row.get('isSidechain'):
            continue
        message = row.get('message', {})
        if type(message) is not dict or type(message.get('content')) is not list: continue
        blocks = message['content']
        if row.get('type') == 'assistant':
            for block in blocks:
                if type(block) is dict and block.get('type') == 'tool_use' and block.get('name') == 'Monitor' and \
                        type(block.get('id')) is str and type(row.get('uuid')) is str:
                    uses[block['id']] = row['uuid']
        elif row.get('type') == 'user':
            result = row.get('toolUseResult')
            if type(result) is not dict or result.get('persistent') is not False or \
                    type(result.get('taskId')) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,100}', result['taskId']) or \
                    type(result.get('timeoutMs')) is not int or not 0 < result['timeoutMs'] <= 86400000:
                continue
            matches = [b for b in blocks if type(b) is dict and b.get('type') == 'tool_result' and
                       b.get('tool_use_id') in uses and uses[b['tool_use_id']] == row.get('sourceToolAssistantUUID')]
            if len(matches) == 1 and len(blocks) == 1: tasks.add(result['taskId'])
    return frozenset(tasks)


def reviewed_monitor_summary(text, origin, reviewed):
    if not reviewed or origin != {'kind': 'task-notification'} or type(text) is not str:
        return False
    match = re.fullmatch(r'<task-notification>\n((?:<task-id>[A-Za-z0-9_-]{1,100}</task-id>\n){1,128})'
        r'<task-id>__orphan_summary__:shell</task-id>\n<status>stopped</status>\n'
        r'<summary>[^<>]*</summary>\n<note>[^<>]*</note>\n</task-notification>', text)
    if not match: return False
    ids = re.findall(r'<task-id>([^<]+)</task-id>', match[1])
    return len(ids) == len(set(ids)) and set(ids) <= reviewed


def reviewed_background_ids(source, boundary, session, workspace):
    """Correlated Bash task identities in an authenticated quiesced prefix.

    The checkpoint, not a later stopped notice, attests prior disposition.
    Never use these identities to complete tools or tasks appended afterward.
    """
    source.seek(0)
    uses, tasks = {}, {}
    while source.tell() < boundary:
        row = decode_frame(next(source), MAXIMUM_NATIVE_RECORD_BYTES)
        if source.tell() > boundary: raise Denied('Reviewed record boundary changed')
        cwd = row.get('cwd')
        if row.get('sessionId') != session or type(cwd) is not str or str(Path(cwd)) != cwd or \
                '..' in Path(cwd).parts or not Path(cwd).is_relative_to(workspace) or row.get('isSidechain'):
            continue
        message = row.get('message', {})
        if type(message) is not dict or type(message.get('content')) is not list: continue
        blocks = message['content']
        if row.get('type') == 'assistant':
            for block in blocks:
                if type(block) is dict and block.get('type') == 'tool_use' and block.get('name') == 'Bash' and \
                        type(block.get('id')) is str and type(row.get('uuid')) is str:
                    uses[block['id']] = row['uuid']
        elif row.get('type') == 'user':
            result = row.get('toolUseResult')
            if type(result) is not dict: continue
            task = result.get('backgroundTaskId')
            if type(task) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,100}', task): continue
            matches = [b for b in blocks if type(b) is dict and b.get('type') == 'tool_result' and
                       b.get('tool_use_id') in uses and uses[b['tool_use_id']] == row.get('sourceToolAssistantUUID') and
                       type(b.get('content')) is str and re.search(
                           r'(?:running in background with ID: |moved to the background \(ID: )' + re.escape(task) + r'(?=[.\s)])', b['content'])]
            if len(matches) == 1 and len(blocks) == 1:
                if task in tasks: raise Denied('Ambiguous reviewed background task')
                tasks[task] = matches[0]['tool_use_id']
    return tasks


def reviewed_background_stop(text, origin, reviewed):
    if not reviewed or origin != {'kind': 'task-notification'} or type(text) is not str: return False
    match = re.fullmatch(
        r"<task-notification>\n<task-id>([A-Za-z0-9_-]{1,100})</task-id>\n"
        r"<tool-use-id>([A-Za-z0-9_-]{1,100})</tool-use-id>\n<status>stopped</status>\n"
        r"<summary>Background shell command didn't finish before the previous session ended</summary>\n"
        r"<note>No completion record was found for it in the previous session\. It may have been stopped "
        r"\(via the UI, Monitor timeout, or agent teardown — these leave no transcript marker\), or it may have "
        r"been running when the previous Claude Code process exited\. Check the output file for partial "
        r"results before assuming it completed\.</note>\n</task-notification>", text)
    return match is not None and reviewed.get(match[1]) == match[2]


def quiescent_history(source, session, workspace, *, initially_terminal=False, reviewed_monitors=frozenset(), reviewed_background=None):
    """Conservative native-history gate. Unknown or unfinished work stays held.

    Reads metadata/tool IDs only; no transcript text leaves this process.
    This release's transcript queue is FIFO (enqueue/dequeue). A completed
    assistant turn alone is insufficient if a tool, queue or background task
    remains outstanding. Do not infer that a crash cancelled an external action.
    """
    reviewed_background = reviewed_background or {}
    tools, queued, terminal = set(), [], initially_terminal
    dequeued_notice = None
    primary_seen = False
    batch_receipts = set()
    tool_origins = {}
    stop_requests = {}
    absorbed, background, finished = {}, {}, {}
    def task_notification(text, origin):
        if type(text) is not str or not text.startswith('<task-notification>') or \
                type(origin) is not dict or origin.get('kind') != 'task-notification' or \
                origin.get('producer') != 'session-task' or \
                set(origin) not in ({'kind', 'producer'}, {'kind', 'producer', 'runId'}) or \
                'runId' in origin and (type(origin['runId']) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,100}', origin['runId'])):
            raise Denied('Unverified background-task notification')
        def tag(name):
            values = re.findall('<' + name + r'>([^<]+)</' + name + '>', text)
            if len(values) != 1: raise Denied('Ambiguous background-task metadata')
            return values[0]
        task, status = tag('task-id'), tag('status')
        if '<tool-use-id' not in text and task in finished and finished[task][1] == status and \
                tool_origins.get(background.get(task), (None,))[0] == 'Agent':
            # A completed child can publish follow-up status without its original tool ID.
            # This confirms no new work. SendMessage invalidates finished on resumption.
            return
        tool = tag('tool-use-id')
        if background.get(task) != tool or status not in ('completed', 'failed', 'killed') or \
                task in finished and finished[task] != (tool, status):
            raise Denied('Unmatched or unfinished background task')
        finished[task] = (tool, status)
    metadata = {'attachment', 'atis-latch', 'last-prompt', 'cost-state', 'mode', 'bridge-session',
                'system', 'summary', 'file-history-snapshot', 'progress',
                # 2.1.321 transcript bookkeeping. These are NOT tool/user
                # receipts and never clear a queue, tool or background job.
                'session-owner', 'tools-used', 'api-request-shape', 'api-request-blob', 'api-request'}
    for body in source:
        row = decode_frame(body, MAXIMUM_NATIVE_RECORD_BYTES)
        cwd = row.get('cwd', workspace)
        # Native shell navigation records subdirectories (DUT's real history
        # includes dut-d/kicad-hier); this does not authorize a new launch root.
        if type(cwd) is not str or str(Path(cwd)) != cwd or '..' in Path(cwd).parts or not Path(cwd).is_relative_to(workspace) or \
                row.get('sessionId', session) != session or row.get('isSidechain'):
            raise Denied('Foreign or sidechain history requires explicit reconciliation')
        kind = row.get('type')
        attachment = row.get('attachment', {})
        if kind == 'attachment' and attachment.get('type') == 'queued_command':
            key = (attachment.get('source_uuid'), attachment.get('delivery_id'))
            if key in absorbed or any(type(v) is not str or not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', v) for v in key):
                raise Denied('Invalid absorbed-command receipt')
            absorbed[key] = attachment.get('prompt')
            prompt = attachment.get('prompt')
            if type(prompt) is str and '<task-notification' in prompt:
                if attachment.get('commandMode') != 'task-notification': raise Denied('Invalid task command mode')
                task_notification(prompt, attachment.get('origin'))
        if dequeued_notice is not None and not primary_seen:
            primary_seen = (kind == 'user' and row.get('origin') == {'kind': 'human'} and
                            row.get('turnOrigin') == 'human' and row.get('promptSource') == 'sdk' and
                            type(row.get('promptId')) is str and row['promptId'] == row.get('turnPromptId'))
            if not primary_seen:
                dequeued_notice = None
        if kind == 'queue-operation':
            operation = row.get('operation')
            # Start with FIFO. A native human turn followed by an exact removal
            # of that same head proves the structured prompt took priority.
            priority = (dequeued_notice is not None and primary_seen and operation == 'remove' and
                        row.get('content') == dequeued_notice)
            if priority:
                queued[-1] = dequeued_notice
            dequeued_notice, primary_seen = None, False
            if batch_receipts and operation != 'remove':
                raise Denied('Incomplete priority-dequeue notification receipts')
            if operation == 'enqueue': queued.append(row.get('content'))
            elif operation == 'dequeue' and queued:
                head = queued.pop(0)
                if (queued and queued[-1] is None and 'content' not in row and
                        all(type(v) is str and v.startswith('<task-notification>') for v in [head, *queued[:-1]]) and
                        len(set(queued)) == len(queued) and head not in queued):
                    dequeued_notice = head
            elif operation == 'remove' and row.get('reason') == 'delivered_to_agent':
                # Claude routes a child task notification off the parent queue.
                # This receipt consumes only the exact queued notice, never a parent task.
                content = row.get('content')
                if batch_receipts or type(content) is not str or not content.startswith('<task-notification>') or \
                        not content.endswith('</task-notification>') or queued != [content] or \
                        set(row) != {'type', 'operation', 'reason', 'timestamp', 'sessionId', 'content'} or \
                        len(re.findall(r'<task-id>[A-Za-z0-9_-]+</task-id>', content)) != 1 or \
                        len(re.findall(r'<tool-use-id>[A-Za-z0-9_-]+</tool-use-id>', content)) != 1 or \
                        any('<task-id>' + task + '</task-id>' in content for task in background):
                    raise Denied('Unmatched delegated task notification')
                queued.pop()
            elif operation == 'remove':
                # Native 2.1.288 records a steered message absorbed by the
                # active turn as remove, not dequeue. Accept only that known
                # terminal queue transition, matched to one exact pending
                # payload. Never let cancellation/unknown removal clear work.
                content = row.get('content')
                if row.get('reason') != 'absorbed_mid_turn' or any(type(row.get(key)) is not str or
                            not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', row[key])
                            for key in ('commandUuid', 'deliveryId')):
                    raise Denied('Unmatched or unknown native queue removal')
                key = (row['commandUuid'], row['deliveryId'])
                remove_content = content
                if content is None:
                    prompt = absorbed.get(key)
                    if queued != [None] or type(prompt) is not list or not prompt:
                        raise Denied('Structured removal lacks an exact native attachment')
                elif type(content) is str and content and queued == [None] and \
                        absorbed.get(key) == [{'type': 'text', 'text': content}]:
                    # Native 2.1.321 enqueues a structured text prompt without
                    # content, then records its exact plain text on removal.
                    # UUID pair plus a single exact text block closes only the
                    # one pending queue entry; never normalize mixed media.
                    remove_content = None
                elif type(content) is not str or not content or queued.count(content) != 1 or \
                        key in absorbed and absorbed[key] != content:
                    raise Denied('Unmatched native queue content')
                if priority or batch_receipts:
                    if key in batch_receipts:
                        raise Denied('Reused priority-dequeue notification receipt')
                    batch_receipts.add(key)
                queued.remove(remove_content)
                if not queued:
                    batch_receipts.clear()
                absorbed.pop(key, None)
            else: raise Denied('Unknown or unmatched native queue operation')
        elif kind in ('user', 'assistant'):
            message = row.get('message')
            if type(message) is not dict or message.get('role') != kind:
                raise Denied('Exact native history role required')
            content = message.get('content')
            if type(content) not in (str, list): raise Denied('Native history content required')
            if kind == 'user' and (reviewed_monitor_summary(content, row.get('origin'), reviewed_monitors) or
                    reviewed_background_stop(content, row.get('origin'), reviewed_background)):
                # Diagnostic about quiesced pre-checkpoint timers only. Never
                # completes a tail tool, queue, approval or primary user turn.
                continue
            result = row.get('toolUseResult')
            if type(result) is dict and type(result.get('taskId')) is str and result['taskId'] in reviewed_monitors:
                raise Denied('Reviewed task ID reused after checkpoint')
            if type(result) is dict and type(result.get('backgroundTaskId')) is str and result['backgroundTaskId'] in reviewed_background:
                raise Denied('Reviewed background task ID reused after checkpoint')
            blocks = content if type(content) is list else [{'type': 'text', 'text': content}]
            for block in blocks:
                if type(block) is not dict: raise Denied('Native history block required')
                if block.get('type') == 'tool_use':
                    identity = block.get('id')
                    if kind != 'assistant' or type(identity) is not str or not identity or identity in tools or identity in reviewed_background.values():
                        raise Denied('Unmatched native tool history')
                    tools.add(identity)
                    tool_origins[identity] = (block.get('name'), row.get('uuid'))
                    if block.get('name') == 'TaskStop' and type(block.get('input')) is dict:
                        stop_requests[identity] = block['input'].get('task_id')
                    if block.get('name') == 'SendMessage' and type(block.get('input')) is dict:
                        receiver = block['input'].get('to')
                        if type(receiver) is str and receiver in background:
                            finished.pop(receiver, None)  # Resumed agents need another terminal notification.
                elif block.get('type') == 'tool_result':
                    identity = block.get('tool_use_id')
                    if kind != 'user' or identity not in tools: raise Denied('Unmatched native tool result')
                    tools.remove(identity)
                    native_result = row.get('toolUseResult')
                    target = stop_requests.pop(identity, None)
                    if type(target) is str and target in background and tool_origins[background[target]][0] == 'Bash' and \
                            type(native_result) is dict and native_result.get('task_type') == 'local_bash' and \
                            native_result.get('task_id') == target and type(native_result.get('message')) is str and \
                            native_result['message'].startswith('Successfully stopped task: ' + target + ' (') and \
                            not block.get('is_error') and row.get('sourceToolAssistantUUID') == tool_origins[identity][1] and \
                            tool_origins[identity][1] and len(blocks) == 1:
                        finished[target] = (background[target], 'killed')
                    if tool_origins[identity][0] == 'Agent' and type(native_result) is dict and \
                            (native_result.get('isAsync') is True or native_result.get('status') == 'async_launched'):
                        task = native_result.get('agentId')
                        if native_result.get('isAsync') is not True or native_result.get('status') != 'async_launched' or \
                                type(task) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,100}', task) or task in background or \
                                type(tool_origins[identity][1]) is not str or row.get('sourceToolAssistantUUID') != tool_origins[identity][1] or len(blocks) != 1:
                            raise Denied('Uncorrelated asynchronous agent launch')
                        background[task] = identity
                    result = block.get('content')
                    if type(result) is str:
                        match = re.search(r'(?:running in background with ID: |moved to the background \(ID: )([A-Za-z0-9_-]+)', result)
                        if match:
                            if match[1] in background: raise Denied('Duplicate background task ID')
                            background[match[1]] = identity
                elif block.get('type') == 'text' and '<task-notification' in block.get('text', ''):
                    if kind != 'user': raise Denied('Assistant text cannot confirm a background task')
                    task_notification(block['text'], row.get('origin'))
            terminal = kind == 'assistant' and message.get('stop_reason') == 'end_turn'
        elif kind == 'attachment' and any(word in str(row.get('attachment', {}).get('type', '')) for word in ('task_notification', 'async', 'background')):
            raise Denied('Background history requires explicit reconciliation')
        elif kind not in metadata:
            raise Denied('Unrecognized native history record; review before recovery')
    if tools or queued or absorbed or set(background) != set(finished) or not terminal:
        raise Denied('Unfinished native turn, tool or queue; recovery held without replay')


def quiescent_since_checkpoint(source, session, workspace, reviewed):
    """A protected quiesced checkpoint is an attestation of its exact prefix.

    Never reinterpret already-reviewed historical queue/task schemas as new
    pending work. Authenticate the complete old prefix first, then apply the
    unchanged conservative gate to every appended record. Truncation,
    compaction or edits require explicit owner reconciliation, not a bypass.
    """
    source.seek(0)
    if reviewed is None:
        return quiescent_history(source, session, workspace)
    exact(reviewed, {'path', 'bytes', 'sha256'})
    if type(reviewed['bytes']) is not int or reviewed['bytes'] <= 0 or \
            type(reviewed['sha256']) is not str or not re.fullmatch('[a-f0-9]{64}', reviewed['sha256']):
        raise Denied('Exact reviewed history prefix required')
    remaining, digest, last = reviewed['bytes'], hashlib.sha256(), b''
    while remaining:
        chunk = source.read(min(remaining, 65536))
        if not chunk:
            raise Denied('Reviewed native history was truncated')
        remaining -= len(chunk)
        digest.update(chunk)
        last = chunk[-1:]
    if digest.hexdigest() != reviewed['sha256'] or last != b'\n':
        raise Denied('Reviewed native history prefix changed or partial')
    position = source.tell()
    if source.read(1):
        monitors = reviewed_monitor_ids(source, reviewed['bytes'], session, workspace)
        background = reviewed_background_ids(source, reviewed['bytes'], session, workspace)
        source.seek(position)
        quiescent_history(source, session, workspace, initially_terminal=True, reviewed_monitors=monitors, reviewed_background=background)


def no_session_writer(session):
    for process in Path('/proc').glob('[0-9]*'):
        if process.name == str(os.getpid()): continue
        try: arguments = (process / 'cmdline').read_bytes().split(b'\0')
        except (FileNotFoundError, ProcessLookupError): continue
        except PermissionError: raise Denied('Native producer observation unavailable')
        if any(value in (session.encode(), ('--resume=' + session).encode(), ('--session-id=' + session).encode()) for value in arguments):
            raise Denied('Existing native session writer; recovery held')


def snapshot(workspace, session, checkpoint, checkpoint_sha256, *, maintenance=False):
    """Bounded metadata only, under the same exclusive native-writer lease.

    A protected old checkpoint authenticates the saved scope, not today's
    evolving history hash. The privileged parent pins the new exact bytes
    before another explicit owner-requested launch. No model or auth read.
    """
    require_owner(); session_id(session)
    verify = attest_workspaces([workspace]); verify()
    if not re.fullmatch(r'/mnt/c/ProgramData/OracovaNativeRemote/claude-connector-[a-f0-9]{32}/handoff-' + re.escape(session) + r'\.json', checkpoint):
        raise Denied('Exact protected checkpoint required')
    _, value = read_pinned(checkpoint, checkpoint_sha256, load_json=True)
    exact(value, {'schema', 'session_id', 'workspace', 'source_writer', 'uncertain_actions', 'history', 'profile'})
    if value['session_id'] != session or value['workspace'] != workspace or value['profile'] != str(OWNER / '.claude') or value['uncertain_actions'] != []:
        raise Denied('Saved checkpoint scope differs')
    if value['schema'] == 'ccrelay.personal_claude_handoff.v1':
        validate_handoff(value, workspace, session)
    elif value['schema'] != 'ccrelay.personal_claude_start.v1' or value['source_writer'] != 'owner_switch' or value['history'] is not None:
        raise Denied('Unknown checkpoint mode')
    # Maintenance is observation only while the current owner may be alive.
    # Its DIFFERENT frame cannot serve as a checkpoint/launch attestation.
    lease = None if maintenance else acquire_lease(session)
    try:
        if not maintenance: no_session_writer(session)
        history = OWNER / '.claude/projects' / re.sub(r'[/\.]', '-', workspace) / (session + '.jsonl')
        observation = None
        if history.exists():
            for candidate in reversed([history, *history.parents]):
                metadata = candidate.lstat()
                expected_uid = 1000 if candidate == OWNER or OWNER in candidate.parents else 0
                if stat.S_ISLNK(metadata.st_mode) or metadata.st_uid != expected_uid or metadata.st_mode & 0o022 or \
                        candidate != history and not stat.S_ISDIR(metadata.st_mode):
                    raise Denied('Literal ordinary-owner native transcript path required')
            metadata = history.lstat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 1000 or metadata.st_mode & 0o022 or metadata.st_nlink != 1 or metadata.st_size <= 0:
                raise Denied('Literal private native history required')
            hasher = hashlib.sha256()
            descriptor = os.open(history, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            with os.fdopen(descriptor, 'rb') as source:
                before = os.fstat(source.fileno())
                if _file_identity(before) != _file_identity(metadata): raise Denied('Native history identity changed before checkpoint')
                for body in iter(lambda: source.read(65536), b''): hasher.update(body)
                source.seek(0)
                quiescent_since_checkpoint(source, session, workspace, value.get('history'))
                if _file_identity(before) != _file_identity(os.fstat(source.fileno())) or _file_identity(before) != _file_identity(history.lstat()):
                    raise Denied('Native history changed during checkpoint')
            observation = {'path': str(history), 'bytes': before.st_size, 'sha256': hasher.hexdigest()}
        elif history.is_symlink() or value['schema'] != 'ccrelay.personal_claude_start.v1':
            raise Denied('Saved native history missing; no fresh-session fallback')
        verify()
        if maintenance:
            if observation is None: raise Denied('Maintenance requires existing quiescent history')
            print(json.dumps({'type': 'ccrelay_claude_maintenance', 'session_id': session, 'workspace': workspace,
                              'history_quiescent': True, 'model_inference': False, 'read_only': True}), flush=True)
            return
        no_session_writer(session)
        print(json.dumps({'type': 'ccrelay_claude_snapshot', 'uid': 1000, 'session_id': session, 'workspace': workspace,
                          'history': observation, 'source_writer': 'quiesced', 'model_inference': False,
                          'history_quiescent': observation is not None}), flush=True)
    finally:
        if lease is not None: lease.close()
    # Keep the verified Windows owner process available for post-read token
    # attestation. The history lease is released; no input is executed.
    sys.stdin.buffer.read(1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--session', required=True)
    parser.add_argument('--checkpoint', required=True)
    parser.add_argument('--checkpoint-sha256', required=True)
    parser.add_argument('--owner-full-access', action='store_true')
    observations = parser.add_mutually_exclusive_group()
    observations.add_argument('--snapshot', action='store_true')
    observations.add_argument('--maintenance-check', action='store_true')
    parser.add_argument('--model')
    arguments = parser.parse_args()
    try:
        if arguments.snapshot or arguments.maintenance_check:
            snapshot(arguments.workspace, arguments.session, arguments.checkpoint, arguments.checkpoint_sha256,
                     maintenance=arguments.maintenance_check)
        else:
            run(arguments.workspace, arguments.session, arguments.checkpoint, arguments.checkpoint_sha256, arguments.owner_full_access, arguments.model)
    except BaseException as error:
        # Never mirror native args, profile, transcript, payloads or tokens.
        print('PC Claude stream stopped: ' + type(error).__name__, file=sys.stderr)
        sys.exit(1)
