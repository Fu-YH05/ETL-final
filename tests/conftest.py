"""Test-only compatibility for the workspace ACL that denies recursive deletes."""
import tempfile

_Original = tempfile.TemporaryDirectory


class _TolerantTemporaryDirectory(_Original):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault('ignore_cleanup_errors', True)
        super().__init__(*args, **kwargs)


tempfile.TemporaryDirectory = _TolerantTemporaryDirectory