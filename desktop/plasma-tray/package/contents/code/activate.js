// One invocation, scoped by the verified profile PID and the dashboard app id.
// Leave taskbar, Alt+Tab, other profiles and ordinary browser windows alone.
var finished = false;
function finish(result) {
    if (finished) return;
    finished = true;
    callDBus(request.service, '/Activation', 'org.kde.routerpersonal.Activation', 'finished', result);
}
function matches(window) {
    return Number(window.pid) === request.pid && String(window.resourceClass) === request.appId;
}
function activate(window) {
    if (finished || Date.now() > request.expires || !matches(window)) return;
    window.minimized = false;
    window.setMaximize(true, true);
    workspace.activeWindow = window;
    finish(workspace.activeWindow === window ? 'activated' : 'failed');
}
function watch(window) {
    if (finished || Date.now() > request.expires || Number(window.pid) !== request.pid) return;
    // The browser can publish the final app id after the window appears.
    if (matches(window)) activate(window);
    else window.windowClassChanged.connect(function() { activate(window); });
}
var active = workspace.activeWindow;
if (Date.now() <= request.expires) {
    if (request.opening) {
        workspace.windowAdded.connect(watch);
        workspace.windowList().forEach(watch);
    } else if (active && matches(active) && !active.minimized && Number(active.maximizeMode) === 3) {
        // Only an explicit click on an already focused, fully maximized panel toggles it closed.
        workspace.windowRemoved.connect(function(window) {
            if (window === active) finish('closed');
        });
        active.closeWindow();
    } else {
        var target = active && matches(active) ? active : workspace.windowList().find(matches);
        if (target) activate(target);
        else finish('missing');
    }
}
