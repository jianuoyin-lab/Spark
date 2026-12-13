"""Cross-process ownership of Mooner's own persistent browser profile."""
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QLockFile


class ProfileBusyError(RuntimeError):
    pass


def _lock(profile):
    lock = QLockFile(str(Path(profile) / 'mooner-browser.lock'))
    # Long-lived live streams must not expire a healthy owner's lock.
    lock.setStaleLockTime(0)
    return lock


def profile_busy(profile):
    if not Path(profile).exists():
        return False
    lock = _lock(profile)
    if not lock.tryLock(0):
        return True
    lock.unlock()
    return False


@contextmanager
def own_profile(profile):
    Path(profile).mkdir(parents=True, exist_ok=True)
    lock = _lock(profile)
    if not lock.tryLock(0):
        raise ProfileBusyError('续火花浏览器正在使用中，请先退出当前浏览器任务')
    try:
        yield
    finally:
        lock.unlock()
