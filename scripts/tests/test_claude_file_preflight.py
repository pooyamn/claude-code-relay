import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_file_preflight import rejection


class ClaudeFilePreflightTest(unittest.TestCase):
    def test_native_send_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp, 'project')
            project.mkdir()
            chart = project / 'chart.png'
            chart.write_bytes(b'chart')
            scratch = Path(temp, 'scratch.png')
            scratch.write_bytes(b'scratch')
            event = {'session_id': 'bound', 'tool_name': 'SendUserFile', 'tool_input': {'files': [str(chart)]}}
            roots = {'bound': str(project)}
            self.assertIsNone(rejection(event, roots))
            event['tool_input']['files'].append(str(scratch))
            self.assertIn(str(project / 'media/outbound'), rejection(event, roots))
            self.assertIsNone(rejection(event, {}))
            link = project / 'linked.png'
            link.symlink_to(scratch)
            event['tool_input']['files'] = [str(link)]
            self.assertIsNotNone(rejection(event, roots))
            link.unlink()
            os.link(scratch, link)
            self.assertIsNotNone(rejection(event, roots))
