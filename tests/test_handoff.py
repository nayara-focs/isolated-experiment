"""Artifact handoff checks use synthetic directories and never start a process."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / 'scripts/handoff.py'
spec = importlib.util.spec_from_file_location('handoff_test_target', SOURCE)
handoff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.workspace = self.root / 'producer/workspace'
        self.outputs = self.workspace / 'outputs'
        self.outputs.mkdir(parents=True)
        self.recipient = self.root / 'recipient/workspace'
        self.recipient.mkdir(parents=True)
        self.archive = self.root / 'coordinator/audit/research/p5'
        self.filename = 'p5_report.md'
        self.content = '# Synthetic report\n\nA precise claim. α\n'.encode('utf-8')
        self.source = self.outputs / self.filename
        self.source.write_bytes(self.content)

    def freeze(self):
        return handoff.freeze_output(self.workspace, self.filename, self.archive,
                                     role='p5', phase='research')

    def test_freeze_and_deliver_exact_bytes_private_and_named_only(self):
        (self.outputs / 'unapproved.md').write_text('Do not copy me')
        record = self.freeze()
        self.assertEqual(record['sha256'], hashlib.sha256(self.content).hexdigest())
        self.assertEqual(record['bytes'], len(self.content))
        self.assertEqual(record['provenance'], {'role': 'p5', 'phase': 'research'})
        self.assertEqual(json.loads(json.dumps(record)), record)
        frozen = Path(record['path'])
        self.assertEqual(frozen.read_bytes(), self.content)
        self.assertEqual(frozen.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(p.name for p in self.archive.iterdir()), {self.filename})
        incoming = handoff.deliver(record, self.recipient, 'opponent_report.md')
        self.assertEqual(incoming.read_bytes(), self.content)
        self.assertEqual(incoming.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(p.name for p in incoming.parent.iterdir()), {'opponent_report.md'})
        self.assertEqual(handoff.verify_record(record), self.content)
        self.assertEqual(handoff.verify_source(record), self.source)
        self.assertEqual(handoff.verify_delivery(record, self.recipient, incoming.name), incoming)

    def test_duplicate_snapshot_and_delivery_preserve_existing_files(self):
        record = self.freeze()
        with self.assertRaises(FileExistsError):
            self.freeze()
        self.assertEqual(Path(record['path']).read_bytes(), self.content)
        destination = handoff.deliver(record, self.recipient)
        destination.write_text('Recipient changed this')
        with self.assertRaises(FileExistsError):
            handoff.deliver(record, self.recipient)
        self.assertEqual(destination.read_text(), 'Recipient changed this')

    def test_invalid_names_are_rejected_without_archive_creation(self):
        for name in ['../control/auth.json', '/tmp/report.md', 'dir/report.md',
                     'report\\name.md', '.hidden.md', 'script.py', 'report', '', 'x\n.md']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                handoff.freeze_output(self.workspace, name, self.archive)
        self.assertFalse(self.archive.exists())

    def test_workspace_and_archive_traversal_rejected(self):
        with self.assertRaises(ValueError):
            handoff.freeze_output(str(self.workspace / '..' / 'workspace'), self.filename, self.archive)
        with self.assertRaises(ValueError):
            handoff.freeze_output(self.workspace, self.filename, self.root / 'x/../archive')
        self.assertFalse(self.archive.exists())

    def test_source_leaf_and_ancestor_symlinks_rejected(self):
        self.source.unlink()
        outside = self.root / 'private.md'
        outside.write_bytes(self.content)
        self.source.symlink_to(outside)
        with self.assertRaises((OSError, ValueError)):
            self.freeze()
        self.source.unlink()
        self.source.write_bytes(self.content)
        alias = self.root / 'workspace_alias'
        alias.symlink_to(self.workspace, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            handoff.freeze_output(alias, self.filename, self.archive)
        displaced = self.workspace / 'real_outputs'
        self.outputs.rename(displaced)
        self.outputs.symlink_to(displaced, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            self.freeze()
        self.assertFalse(self.archive.exists())

    def test_archive_symlink_ancestor_or_leaf_is_never_followed(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (self.root / 'coordinator').symlink_to(outside, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            self.freeze()
        self.assertEqual(list(outside.iterdir()), [])

    def test_recipient_incoming_symlink_is_never_followed(self):
        record = self.freeze()
        outside = self.root / 'private'
        outside.mkdir()
        (self.recipient / 'incoming').symlink_to(outside, target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            handoff.deliver(record, self.recipient)
        self.assertEqual(list(outside.iterdir()), [])

    def test_hardlinked_source_and_frozen_snapshot_are_rejected(self):
        control = self.root / 'control.md'
        os.link(self.source, control)
        with self.assertRaisesRegex(ValueError, 'Hardlinked'):
            self.freeze()
        control.unlink()
        record = self.freeze()
        os.link(Path(record['path']), self.root / 'archive_alias.md')
        with self.assertRaisesRegex(ValueError, 'Hardlinked'):
            handoff.deliver(record, self.recipient)
        self.assertFalse((self.recipient / 'incoming').exists())

    def test_missing_empty_nontext_and_oversized_rejected_before_writes(self):
        self.source.unlink()
        with self.assertRaises(FileNotFoundError):
            self.freeze()
        for value in [b'', b' \n\t', b'\xff', b'valid\x00text', b'a' * (handoff.MAX_BYTES + 1)]:
            with self.subTest(size=len(value)):
                self.source.write_bytes(value)
                with self.assertRaises(ValueError):
                    self.freeze()
                self.assertFalse(self.archive.exists())

    def test_fifo_and_directory_rejected_without_waiting(self):
        self.source.unlink()
        os.mkfifo(self.source)
        with self.assertRaisesRegex(ValueError, 'regular'):
            self.freeze()
        self.source.unlink()
        self.source.mkdir()
        with self.assertRaises((OSError, ValueError)):
            self.freeze()
        self.assertFalse(self.archive.exists())

    def test_frozen_source_and_delivered_mutation_are_detected(self):
        record = self.freeze()
        destination = handoff.deliver(record, self.recipient)
        self.source.write_text('Changed source')
        with self.assertRaisesRegex(ValueError, 'changed'):
            handoff.verify_source(record)
        self.assertEqual(handoff.verify_record(record), self.content)
        destination.write_text('Changed incoming')
        with self.assertRaisesRegex(ValueError, 'changed'):
            handoff.verify_delivery(record, self.recipient)
        Path(record['path']).write_text('Changed snapshot')
        with self.assertRaisesRegex(ValueError, 'changed'):
            handoff.verify_record(record)

    def test_read_rejects_leaf_swap_and_uses_pinned_descriptor(self):
        real_read = handoff.os.read
        swapped = []
        moved = self.outputs / 'original_report.md'
        outside = self.root / 'private.md'
        outside.write_text('PRIVATE CONTENT MUST NOT BE READ')
        def swapping_read(fd, count):
            if not swapped:
                self.source.rename(moved)
                self.source.symlink_to(outside)
                swapped.append(True)
            data = real_read(fd, count)
            self.assertNotIn(b'PRIVATE CONTENT', data)
            return data
        with patch.object(handoff.os, 'read', side_effect=swapping_read):
            with self.assertRaisesRegex(ValueError, 'changed'):
                self.freeze()
        self.assertFalse(self.archive.exists())

    def test_pinned_parent_does_not_follow_replaced_directory(self):
        real_open = handoff.os.open
        replaced = []
        outside = self.root / 'private_outputs'
        outside.mkdir()
        (outside / self.filename).write_text('PRIVATE CONTENT MUST NOT BE READ')
        def swapping_open(path, flags, *args, **kwargs):
            if path == self.filename and not replaced:
                self.outputs.rename(self.workspace / 'pinned_outputs')
                self.outputs.symlink_to(outside, target_is_directory=True)
                replaced.append(True)
            return real_open(path, flags, *args, **kwargs)
        with patch.object(handoff.os, 'open', side_effect=swapping_open):
            record = self.freeze()
        self.assertEqual(Path(record['path']).read_bytes(), self.content)
        with self.assertRaises((OSError, ValueError)):
            handoff.verify_source(record)

    def test_archive_must_be_outside_source_and_recipient_workspace(self):
        with self.assertRaisesRegex(ValueError, 'outside'):
            handoff.freeze_output(self.workspace, self.filename, self.workspace / 'archive')
        record = handoff.freeze_output(self.workspace, self.filename, self.recipient / 'archive')
        with self.assertRaisesRegex(ValueError, 'outside'):
            handoff.deliver(record, self.recipient)

    def test_snapshot_record_tampering_is_rejected(self):
        record = self.freeze()
        for changed in [dict(record, bytes=record['bytes'] + 1), dict(record, sha256='0' * 64),
                        dict(record, filename='other.md'), dict(record, schema_version=True),
                        dict(record, path=str(self.archive / '../x.md'))]:
            with self.subTest(record=changed), self.assertRaises(ValueError):
                handoff.verify_record(changed)

    def test_plain_text_and_json_supported_without_execution_or_parsing(self):
        for name, value in [('notes.txt', b'print("not executed")\n'), ('claims.json', b'{not valid JSON, only copied}')]:
            with self.subTest(name=name):
                (self.outputs / name).write_bytes(value)
                record = handoff.freeze_output(self.workspace, name, self.archive)
                self.assertEqual(handoff.verify_record(record), value)


if __name__ == '__main__':
    unittest.main()
