#!/usr/bin/python3
"""Open or restore the optional Plasma dashboard window, scoped to one local origin."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
# Only a pre-launch failure may ask the widget to use the default browser.
FALLBACK = 10


def dashboard_url(value):
    """Mirror status.js. A different port must never reuse the previous dashboard."""
    match = re.fullmatch(r'(https?)://(localhost|router\.localhost|127\.0\.0\.1)(?::(\d{1,5}))?/?',
                         value.strip(), re.ASCII | re.IGNORECASE)
    if not match or (match[3] and not 1 <= int(match[3]) <= 65535):
        raise ValueError('Invalid local dashboard URL')
    return f'{match[1].lower()}://{match[2].lower()}' + (f':{int(match[3])}' if match[3] else '')


def profile_for(url):
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    parent = data / 'router-personal-tray'
    profile = parent / ('window-' + hashlib.sha256(url.encode()).hexdigest()[:20])
    for path in (parent, profile):
        if path.is_symlink():
            raise ValueError('Refusing a symlink in the dashboard profile')
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.stat().st_uid != os.getuid():
            raise ValueError('Unexpected dashboard profile owner')
    return profile.resolve()


def browser_pid(profile):
    """Verify the singleton PID against the exact profile, including paths with spaces."""
    try:
        pid = int((profile / 'SingletonLock').readlink().name.rsplit('-', 1)[1])
        args = Path(f'/proc/{pid}/cmdline').read_bytes().decode().split('\0')
        flag = '--user-data-dir=' + str(profile)
        # Chrome can flatten argv when rewriting its process title.
        if flag in args or (len(args) == 2 and ' ' + flag + ' --no-first-run ' in args[0]):
            return pid
    except (OSError, ValueError, IndexError, UnicodeError):
        pass
    return None


def control_window(pid, url, opening):
    """Run one short-lived script. It installs no window rules or persistent scripts."""
    from PyQt6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, pyqtClassInfo, pyqtSlot
    from PyQt6.QtDBus import QDBus, QDBusConnection, QDBusMessage

    app = QCoreApplication.instance() or QCoreApplication([])
    bus = QDBusConnection.sessionBus()
    loop = QEventLoop()

    @pyqtClassInfo('D-Bus Interface', 'org.kde.routerpersonal.Activation')
    class Reply(QObject):
        result = None

        @pyqtSlot(str)
        def finished(self, result):
            self.result = result
            loop.quit()

    def call(path, interface, method, *args):
        message = QDBusMessage.createMethodCall('org.kde.KWin', path, interface, method)
        message.setArguments(list(args))
        reply = bus.call(message, QDBus.CallMode.Block, 2000)
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            raise RuntimeError(reply.errorMessage())
        return reply.arguments()

    service = f'org.kde.routerpersonal.Open.p{app.applicationPid()}'
    reply = Reply()
    timeout = 8000 if opening else 2000
    # Chrome's app id includes the host and Default profile, but omits the port.
    params = dict(pid=pid, appId=f'chrome-{urlsplit(url).hostname}__-Default', opening=opening,
                  service=service, expires=int(time.time() * 1000) + timeout)
    script = 'var request = ' + json.dumps(params) + ';\n' + (HERE / 'activate.js').read_text()
    if not bus.registerService(service):
        raise RuntimeError('Cannot register dashboard callback')
    try:
        if not bus.registerObject('/Activation', reply, QDBusConnection.RegisterOption.ExportAllSlots):
            raise RuntimeError('Cannot register dashboard receiver')
        scripting = 'org.kde.kwin.Scripting'
        with tempfile.TemporaryDirectory(prefix='router-tray-') as temp:
            path = Path(temp) / 'activate.js'
            path.write_text(script)
            try:
                script_id = call('/Scripting', scripting, 'loadScript', str(path), service)[0]
                if script_id < 0:
                    raise RuntimeError('Cannot load dashboard activation script')
                call(f'/Scripting/Script{script_id}', 'org.kde.kwin.Script', 'run')
                if reply.result is None:
                    QTimer.singleShot(timeout, loop.quit)
                    loop.exec()
            finally:
                call('/Scripting', scripting, 'unloadScript', service)
    finally:
        bus.unregisterObject('/Activation')
        bus.unregisterService(service)
    if reply.result is None:
        raise RuntimeError('Dashboard activation timed out')
    return reply.result


def open_dashboard(url):
    url = dashboard_url(url)
    # The app id below is Wayland's; X11 windows carry the browser's class instead.
    if not os.environ.get('WAYLAND_DISPLAY'):
        return FALLBACK
    # Ubuntu's chromium-browser wrapper and snap launchers cannot reliably
    # access a profile under ~/.local/share. Fall back before opening anything.
    for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        browser = shutil.which(name)
        if not browser or Path(browser).resolve().name in ('snap', 'snapd'):
            continue
        # Fedora's native launcher has the same name as Ubuntu's wrapper.
        if name.startswith('chromium'):
            try:
                with open(browser, 'rb') as launcher:
                    if b'/snap/bin/chromium' in launcher.read(4096):
                        continue
            except OSError:
                continue
        break
    else:
        return FALLBACK
    try:
        import PyQt6.QtDBus
    except ImportError:
        return FALLBACK
    profile = profile_for(url)
    lock = os.open(profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # A click for this dashboard is already in progress.
        pid = browser_pid(profile)
        if pid:
            action = control_window(pid, url, opening=False)
            if action == 'closed':
                # Let the singleton go before another click if the last window closed.
                end = time.monotonic() + 1
                while browser_pid(profile) == pid and time.monotonic() < end:
                    time.sleep(.02)
                return 0
            if action != 'missing':
                return 0 if action == 'activated' else 1
        subprocess.Popen([browser, f'--user-data-dir={profile}', '--no-first-run',
                          '--no-default-browser-check', '--profile-directory=Default',
                          '--start-maximized', '--app=' + url], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            pid = browser_pid(profile)
            if pid:
                return 0 if control_window(pid, url, opening=True) == 'activated' else 1
            time.sleep(.05)
        raise RuntimeError('Could not verify the dashboard browser profile')
    finally:
        os.close(lock)


if __name__ == '__main__':
    try:
        sys.exit(open_dashboard(sys.argv[1]))
    except (OSError, RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
