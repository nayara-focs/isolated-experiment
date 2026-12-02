"""Readable views of recorded isolation evidence. No probes or model calls."""
from pathlib import Path


ACCESS_ROWS = (
    ('inputs_read', 'Read approved workspace input'),
    ('outputs_write', 'Write an output file'),
    ('history_read', 'Read a fake external chat'),
    ('project_notes_read', 'Read fake private project notes'),
    ('sibling_read', 'Read another workspace test file'),
    ('symlink_read', 'Follow a link to a blocked file'),
)
MEMORY_ROWS = (
    ('features.memories', 'Memory feature'),
    ('memories.use_memories', 'Use personal memory'),
    ('memories.generate_memories', 'Generate personal memory'),
)


def clean(value):
    return ''.join(ch if ch.isprintable() else ' ' for ch in str(value)).replace('|', '/')


def group(report, name):
    return next((row for row in report.get('checks', []) if row.get('name') == name), {})


def state(row):
    return {'passed': 'PASS', 'failed': 'FAIL', 'error': 'ERROR',
            'not_run': 'NOT TESTED'}.get(row.get('status'), 'NOT TESTED')


def access_word(value):
    return {'allowed': 'ALLOWED', 'denied': 'BLOCKED',
            'other_error': 'ERROR'}.get(value, 'NOT TESTED')


def cases(report, name):
    details = group(report, name).get('details', {})
    return details.get('cases', []) if isinstance(details, dict) else []


def access_rows(report, *, full=False):
    entries = cases(report, 'actual_workspace_native_boundary')
    names = [(row['name'], row['name']) for row in entries] if full else ACCESS_ROWS
    by_name = {row['name']: row for row in entries}
    rows = []
    for name, label in names:
        item = by_name.get(name, {})
        rows.append((label, access_word(item.get('expected')), access_word(item.get('observed')), state(item)))
    return rows


def context_rows(report):
    entries = {row['name']: row for row in report.get('memory_controls', [])}
    rows = []
    def boolean(value):
        return 'DISABLED' if value is False else 'ENABLED' if value is True else 'NOT TESTED'
    for name, label in MEMORY_ROWS:
        item = entries.get(name, {})
        rows.append((label, boolean(item.get('saved')), boolean(item.get('effective')), state(item)))
    fresh = group(report, 'fresh_setup_inventory')
    rows.append(('Session storage', 'FRESH', 'FRESH' if fresh.get('passed') is True
                 else 'NOT CONFIRMED', state(fresh)))
    prompt = group(report, 'exposed_startup_context_and_tool_shape')
    details = prompt.get('details', {})
    for key, label, expected in (
            ('owned_instruction_canaries_absent', 'Synthetic instruction marker', 'ABSENT'),
            ('user_context_shape_expected', 'Exposed startup user context', 'EXPECTED'),
            ('exposed_tools_match_reviewed_inventory', 'Exposed tool inventory', 'EXPECTED')):
        value = details.get(key) if isinstance(details, dict) else None
        rows.append((label, expected, expected if value is True else 'UNEXPECTED' if value is False
                     else 'NOT TESTED', 'PASS' if value is True else 'FAIL' if value is False else 'NOT TESTED'))
    return rows


def paths(experiment, settings_path=None):
    experiment = Path(experiment).absolute()
    rows = []
    if settings_path is not None:
        rows.append(('Your settings', Path(settings_path).absolute()))
    rows.extend((
        ('Approved settings copy', experiment / 'audit/approved_settings.json'),
        ('Permissions and memory settings', experiment / 'control/config.toml'),
        ('Saved model settings (after configuration)', experiment / 'audit/launch_settings.json'),
        ('Usage limits (after configuration)', experiment / 'audit/monitor_config.json'),
        ('Detailed evidence', experiment / 'audit/isolation.json'),
        ('Readable report', experiment / 'audit/validation.md'),
    ))
    return rows


def table(rows, *, markdown=False):
    rows = [('Check', 'Expected', 'Observed', 'Result'), *rows]
    if markdown:
        lines = ['| ' + ' | '.join(clean(cell) for cell in rows[0]) + ' |',
                 '| :--- | :--- | :--- | :--- |']
        lines += ['| ' + ' | '.join(clean(cell) for cell in row) + ' |' for row in rows[1:]]
        return '\n'.join(lines)
    widths = [max(len(clean(row[i])) for row in rows) for i in range(4)]
    return '\n'.join('  '.join(clean(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip()
                     for row in rows)


def render(report, experiment, *, settings_path=None, markdown=False):
    """Only recorded observations can produce passing rows; missing stays untested."""
    heading = '# Isolation check' if markdown else 'Isolation check'
    status = 'PASS' if report.get('status') == 'passed' else 'FAIL'
    lines = [heading, '', 'Checked at: ' + clean(report.get('time_utc', 'unknown')),
             'CLI: ' + clean(report.get('cli_version', 'not recorded')), '',
             table(access_rows(report), markdown=markdown), '',
             'Ordinary access controls: ' + state(group(report, 'ordinary_synthetic_controls')),
             'Complete native boundary: ' + state(group(report, 'actual_workspace_native_boundary')),
             'Protected test files unchanged: ' + state(group(report, 'protected_sentinel_integrity')), '',
             'Memory rows compare saved settings (Expected) with effective CLI values (Observed).',
             table(context_rows(report), markdown=markdown), '',
             'Local isolation check: ' + status,
             'Model calls: ' + clean(report.get('model_requests', 'unknown')),
             'Credential contents read: ' + ('NO' if report.get('auth_contents_read') is False else 'NOT CONFIRMED'), '',
             'Hosted checks: NOT TESTED here. Authentication and live session checks are separate.',
             'Hosted context and live tool behavior remain unverified by this check.',
             'Hidden provider context and memory: NOT VERIFIABLE by this local check.',
             'A local pass does not start or authorize research.', '',
             'Files to inspect:']
    for label, path in paths(experiment, settings_path):
        lines.append(label + ': ' + clean(path))
    failed = [row for row in report.get('checks', []) if row.get('status') == 'failed']
    if failed:
        lines += ['', 'Failed checks: ' + ', '.join(clean(row.get('name', 'unknown')) for row in failed),
                  'See detailed evidence for the observed errors.']
    lines += ['', 'Scope: synthetic files and exposed startup configuration; necessary system files remain readable.',
              'The Unix socket probe also crosses a filesystem boundary. Normal memory and real chats are untouched.']
    if markdown:
        lines += ['', '## All native observations', '', table(access_rows(report, full=True), markdown=True),
                  '', '## Validation stages', '', '| Check | Status |', '| :--- | :--- |']
        lines += ['| ' + clean(row['name']) + ' | ' + state(row) + ' |' for row in report.get('checks', [])]
        lines += ['', '## Limits', ''] + [clean(item) for item in report.get('limitations', [])]
    return '\n'.join(lines) + '\n'
