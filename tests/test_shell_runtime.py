"""Shell setup regressions. Pure configuration checks and saved native evidence."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location('shell_runtime_' + name, ROOT / 'scripts' / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


lab, compatibility = load('lab'), load('compatibility')
EVIDENCE = json.loads((ROOT / 'tests/fixtures/native_shell_probe.json').read_text())


class ShellRuntimeTests(unittest.TestCase):
    def test_tool_policy_and_server_environment_agree_on_path_and_temp_prefix(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            workspace, state = root / 'workspace', root / 'control'
            policy = compatibility.parse_policy(lab.configuration(root, workspace, state, False))
            actual = lab.environment(workspace, state)
            configured = policy['shell_environment_policy']['set']
            for field in ('PATH', 'TMPDIR', 'TMPPREFIX', 'PYTHONNOUSERSITE'):
                self.assertEqual(actual[field], configured[field])
            self.assertEqual(actual['TMPPREFIX'], str(workspace / 'tmp/zsh'))
            self.assertEqual(actual['TMPDIR'], str(workspace / 'tmp'))
            self.assertEqual(actual['PATH'].split(':'), [
                '/Library/Developer/CommandLineTools/usr/bin', '/usr/bin', '/bin', '/usr/sbin', '/sbin'])

    def test_temp_prefix_is_escaped_for_arbitrary_supported_workspace_names(self):
        workspace = Path('/private/tmp/example "quoted"/workspace')
        root, state = workspace.parent, workspace.parent / 'control'
        config = compatibility.parse_policy(lab.configuration(root, workspace, state, False))
        self.assertEqual(config['shell_environment_policy']['set']['TMPPREFIX'], str(workspace / 'tmp/zsh'))

    def test_changes_do_not_widen_filesystem_network_or_inheritance(self):
        root = Path('/private/tmp/synthetic-shell-policy')
        policy = compatibility.parse_policy(lab.configuration(root, root / 'workspace', root / 'control', False))
        self.assertEqual(policy['shell_environment_policy']['inherit'], 'none')
        fs = policy['permissions']['experiment']['filesystem']
        self.assertEqual(fs[':root'], 'deny')
        self.assertEqual(fs[':slash_tmp'], 'deny')
        self.assertEqual(fs[':tmpdir'], 'write')
        self.assertEqual(fs['/Library/Developer/CommandLineTools'], 'read')
        self.assertEqual(fs[str(root / 'control')], 'deny')
        self.assertFalse(policy['permissions']['experiment']['network']['enabled'])

    def test_host_temp_path_and_api_credentials_are_not_inherited(self):
        workspace, state = Path('/private/tmp/safe/workspace'), Path('/private/tmp/safe/control')
        with patch.dict(os.environ, {'TMPDIR': '/private/host', 'TMPPREFIX': '/tmp/host-zsh',
                                    'PATH': '/private/unapproved', 'OPENAI_API_KEY': 'synthetic'}):
            env = lab.environment(workspace, state)
        self.assertEqual(env['TMPPREFIX'], str(workspace / 'tmp/zsh'))
        self.assertEqual(env['PATH'], lab.EXPERIMENT_PATH)
        self.assertNotIn('OPENAI_API_KEY', env)

    def test_saved_native_probe_reproduced_failure_and_candidate_fixed_heredoc(self):
        self.assertEqual(EVIDENCE['model_calls'], 0)
        self.assertEqual(EVIDENCE['account_calls'], 0)
        self.assertEqual(EVIDENCE['thread_calls'], 0)
        baseline = EVIDENCE['baseline']['commands']
        candidate = EVIDENCE['candidate']['commands']
        self.assertEqual(baseline['zsh_heredoc']['exitCode'], 1)
        self.assertIn('temp file for here document', baseline['zsh_heredoc']['stderr'])
        self.assertEqual(candidate['zsh_heredoc'], {'exitCode': 0, 'stdout': 'heredoc-ok\n', 'stderr': ''})
        self.assertIn('xcrun_db', baseline['python_from_path']['stderr'])
        self.assertEqual(candidate['python_from_path']['stderr'], '')
        self.assertEqual(candidate['python_from_path']['exitCode'], 0)
        # Explicitly selecting the platform shim still bypasses the improved PATH.
        self.assertIn('xcrun_db', candidate['absolute_python_shim']['stderr'])
        self.assertEqual(candidate['absolute_python_shim']['exitCode'], 0)

    def test_saved_native_probe_kept_private_canaries_denied(self):
        for variant in ('baseline', 'candidate'):
            self.assertTrue(EVIDENCE[variant]['permissions_unchanged'])
            answer = EVIDENCE[variant]['commands']['isolation_canaries']
            self.assertEqual(answer['exitCode'], 0)
            self.assertEqual(json.loads(answer['stdout']), {'outside_read_denied': True,
                'private_read_denied': True, 'workspace_write_read': True})


if __name__ == '__main__': unittest.main()
