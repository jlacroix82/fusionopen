"""Owner-side Godot 4 replay driver for fo gpu agent. See GPU.md. Requires trusted game code."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


# A temporary autoload measures the *actual* viewport and wall clock, independently
# of simulation time. For NOCA, hold the rendered frame until observation completes.
PROBE = """extends Node
var tick = 0
var previous = 0
var samples = []
var captures = __CUES__

func _ready():
    process_priority = -256
    if __HOLD__:
        Input.mouse_mode = Input.MOUSE_MODE_HIDDEN
    process_mode = Node.PROCESS_MODE_ALWAYS
    print("FO_VIEW ", JSON.stringify([get_window().size.x, get_window().size.y]))

func _process(_delta):
    tick += 1
    var now = Time.get_ticks_usec()
    if tick > 30:
        samples.append(now - previous)
    previous = now
    if tick == __LENGTH__ and captures.is_empty():
        samples.sort()
        print("FO_INTERVALS ", JSON.stringify({"samples":samples.size(),
            "p50":samples[int(samples.size()*0.50)], "p95":samples[int(samples.size()*0.95)],
            "p99":samples[int(samples.size()*0.99)]}))
    if captures.has(tick):
        var name = "__PATH__/" + str(captures[tick])
        await RenderingServer.frame_post_draw
        var err = get_viewport().get_texture().get_image().save_png(name + ".png")
        if err != OK:
            get_tree().quit(2)
            return
        if __HOLD__:
            var flag_file = FileAccess.open(name + ".ready", FileAccess.WRITE)
            flag_file.close()
            var limit = Time.get_ticks_msec() + 12000
            while not FileAccess.file_exists(name + ".release"):
                if Time.get_ticks_msec() >= limit:
                    get_tree().quit(3)
                    return
                OS.delay_msec(15)
"""


def game_copy(config, job, dst, output):
    profile = config["profile"]
    recipe = config["game"]
    manifest = json.loads(Path(recipe["manifest"]).read_text(encoding="utf-8"))
    require(manifest["revision"] == profile["revision"], "unapproved game revision")
    src = Path(recipe["path"]).resolve()
    dst.mkdir()
    for key, digest in manifest["files"].items():
        path = (src / key).resolve()
        target = (dst / key).resolve()
        require(path.is_relative_to(src) and target.is_relative_to(dst), "invalid manifest path")
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == digest, "game source changed")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    recording = job == "capture"
    setup = recipe[job]
    ticks, hz = setup["frames"], setup["hz"]
    require(150 <= ticks <= 50000 and 1 <= hz <= 240, "invalid replay duration")
    cues = profile["cues"] if recording else []
    mapping = {1 + ((recipe["start_ms"] + cue) * hz + 999) // 1000: cue for cue in cues}
    require(len(mapping) == len(cues) and all(1 <= t <= ticks for t in mapping), "unreachable cues")
    code = (PROBE.replace("__CUES__", str(mapping)).replace("__LENGTH__", str(ticks))
            .replace("__PATH__", output).replace("__HOLD__", "true" if profile["source"] == "noca" else "false"))
    script = dst / "fusionopen_replay.gd"
    require(not script.exists() and not (dst / "override.cfg").exists(), "replay needs a free override.cfg")
    script.write_text(code, encoding="utf-8")
    (dst / "override.cfg").write_text('[autoload]\nFusionOpenReplay="*res://fusionopen_replay.gd"\n')
    size = f"{profile['width']}x{profile['height']}"
    return ["--audio-driver", "Dummy", "--rendering-method", "forward_plus", "--rendering-driver",
            "vulkan", "--disable-vsync", "--resolution", size, "--fixed-fps", str(hz),
            "--quit-after", str(ticks + 12), "--", *setup["arguments"]]


@contextlib.contextmanager
def service(command, **kwargs):
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, **kwargs)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def controller(stack, root, binary):
    """Single-use loopback controller, visual read only. No tokens in the game sandbox."""
    from fusionopen import noca
    root.mkdir(mode=0o700)
    cert, key = root / "local.pem", root / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", cert], check=True, stderr=subprocess.DEVNULL)
    token = secrets.token_hex(32)
    (root / "client").write_text(token)
    (root / "server").write_text(token + "\tcomputer.observe.visual\n")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, NOCA_SERVICE_TLS_CERT_FILE=str(cert), NOCA_SERVICE_TLS_KEY_FILE=str(key),
               NOCA_SERVICE_AUTH_TOKEN_FILE=str(root / "server"), NOCA_SERVICE_AUTH_PUBLIC_DOCS="false",
               COMPUTER_INTERACTION_HOST="127.0.0.1", COMPUTER_INTERACTION_PORT=str(port))
    proc = stack.enter_context(service([binary], cwd=root, env=env))
    client = noca.Computer(dict(endpoint=f"https://127.0.0.1:{port}", ca=cert,
                               token_file=root / "client", button=None))
    for _ in range(100):
        require(proc.poll() is None, "NOCA failed to start")
        try:
            client.screenshot()
            return client
        except ValueError:
            time.sleep(.15)
    raise RuntimeError("NOCA not ready")


def observe(proc, client, frames, cues):
    from fusionopen import visual
    seen = []
    for cue in cues:
        ready = frames / f"{cue}.ready"
        deadline = time.monotonic() + 75
        while not ready.is_file():
            require(proc.poll() is None and time.monotonic() < deadline, "missing replay marker")
            time.sleep(.03)
        target = frames / f"{cue}.png"
        require(not target.is_symlink() and target.stat().st_size <= 16 * 1024**2, "bad viewport frame")
        viewport = visual._image(target.read_bytes())
        for _ in range(6):
            raw, _ = client.screenshot()
            screen = visual._image(raw)
            if screen.size == viewport.size and screen.tobytes() == viewport.tobytes():
                break
            time.sleep(.08)
        else:
            raise RuntimeError("NOCA pixels do not match the held GPU viewport")
        seen.append(hashlib.sha256(raw).hexdigest())
        target.write_bytes(raw)
        (frames / f"{cue}.release").touch(exist_ok=False)
    return seen


def windows(engine, game, flags, out):
    """Launch the trusted game on a private, non-interactive Windows desktop."""
    import ctypes as c
    from ctypes import wintypes as w

    class Startup(c.Structure):
        _fields_ = ([("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR)]
                    + [(s, w.DWORD) for s in ("x", "y", "width", "height", "cols", "rows", "attr", "flags")]
                    + [("show", w.WORD), ("count", w.WORD), ("data", c.c_void_p),
                       ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)])

    class Process(c.Structure):
        _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]

    def fn(lib, name, result, *types):
        f = getattr(lib, name)
        f.restype, f.argtypes = result, types
        return f

    def check(value):
        if not value:
            raise c.WinError(c.get_last_error())
        return value

    user = c.WinDLL("user32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = fn(user, "CreateDesktopW", w.HANDLE, w.LPCWSTR, c.c_void_p, c.c_void_p, w.DWORD, w.DWORD, c.c_void_p)
    close = fn(user, "CloseDesktop", w.BOOL, w.HANDLE)
    start = fn(kernel, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
               w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR, c.POINTER(Startup), c.POINTER(Process))
    wait = fn(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
    code = fn(kernel, "GetExitCodeProcess", w.BOOL, w.HANDLE, c.POINTER(w.DWORD))
    finish = fn(kernel, "CloseHandle", w.BOOL, w.HANDLE)
    stop = fn(kernel, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
    s, p = Startup(), Process()
    s.cb = c.sizeof(s)
    s.desktop = "GPUReplay_" + secrets.token_hex(12)
    argv = [engine, "--path", str(game), "--log-file", str(out / "godot.log"), *flags]
    raw = c.create_unicode_buffer(subprocess.list2cmdline(argv))
    desktop = check(create(s.desktop, None, None, 0, 0x0087, None))
    try:
        check(start(engine, raw, None, None, False, 0, None, str(game), c.byref(s), c.byref(p)))
        finish(p.thread)
        try:
            if wait(p.process, 155000) != 0:
                check(stop(p.process, 124))
                wait(p.process, 4000)
                raise RuntimeError("Godot timed out")
            result = w.DWORD()
            check(code(p.process, c.byref(result)))
            require(result.value == 0, "Godot failed")
        finally:
            finish(p.process)
    finally:
        close(desktop)


def linux(config, job, out, game, frames, flags):
    """Called inside a new Xvfb display. Limit the game to its own outputs and display."""
    profile, recipe = config["profile"], config["game"]
    display = os.environ["DISPLAY"]
    require(re.fullmatch(r":[0-9]+", display), "expected a local Xvfb display")
    endpoint = "/tmp/.X11-unix/X" + display[1:]
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
           "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp/home",
           "--setenv", "LANG", "C.UTF-8", "--setenv", "XDG_RUNTIME_DIR", "/tmp/run",
           "--setenv", "DISPLAY", display, "--setenv", "XAUTHORITY", "/tmp/key",
           "--setenv", "VK_DRIVER_FILES", "/usr/share/vulkan/icd.d/nvidia_icd.json",
           "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
           "--ro-bind", "/sys", "/sys", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/dev/shm",
           "--tmpfs", "/tmp", "--dir", "/tmp/home", "--perms", "0700", "--dir", "/tmp/run", "--dir", "/run",
           "--ro-bind", os.environ["XAUTHORITY"], "/tmp/key", "--ro-bind", endpoint, endpoint,
           "--ro-bind", str(Path(recipe["engine"]).resolve()), "/engine", "--ro-bind", game, "/game",
           "--bind", frames, "/out", "--chdir", "/game"]
    for src in ["/etc/ld.so.cache", "/etc/fonts", "/etc/alternatives"]:
        cmd.extend(["--ro-bind", src, src])
    for src in ["/dev/dri", "/dev/nvidia0", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-modeset"]:
        cmd.extend(["--dev-bind", src, src])
    cmd.extend(["--", "/engine", "--path", "/game", "--fullscreen", *flags])
    seen = []
    with contextlib.ExitStack() as stack:
        client = None
        if profile["source"] == "noca" and job == "capture":
            stack.enter_context(service(["xfwm4", "--compositor=off"]))
            client = controller(stack, out / "noca", recipe["controller"])
        with (out / "godot.log").open("wb") as f:
            proc = stack.enter_context(service(cmd, stdout=f, stderr=subprocess.STDOUT))
            if client:
                seen = observe(proc, client, frames, profile["cues"])
            require(proc.wait(timeout=145) == 0, "Godot failed")
    return seen


def main():
    settings, job, folder = sys.argv[1:4]
    config = json.loads(Path(settings).read_text(encoding="utf-8"))
    p, out = config["profile"], Path(folder).resolve()
    require(job in ("capture", "benchmark"), "unknown job")
    size = [p["width"], p["height"]]
    if sys.platform == "linux" and len(sys.argv) == 4:
        import fcntl
        os.umask(0o077)
        with (Path(settings).parent / "render.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run = out / "runtime"
            run.mkdir(mode=0o700)
            env = dict(HOME=str(out), LANG="C.UTF-8", PATH="/usr/bin:/bin", USER=os.environ.get("USER", "render"),
                       XDG_RUNTIME_DIR=str(run), XDG_SESSION_TYPE="x11", TMPDIR=str(out))
            opts = f"-screen 0 {size[0]}x{size[1]}x24 -nocursor -nolisten tcp"
            subprocess.run(["xvfb-run", "-a", "-s", opts, "dbus-run-session", "--",
                            sys.executable, "-I", "-B", __file__, settings, job, folder, "private"],
                           env=env, check=True, timeout=200)
        return
    frames, game = out / "frames", out / "game"
    frames.mkdir()
    flags = game_copy(config, job, game, frames.as_posix() if os.name == "nt" else "/out")
    if os.name == "nt":
        require(p["source"] == "engine", "this Windows example only supports engine capture")
        windows(config["game"]["engine"], game, flags, out)
        observations = []
    else:
        observations = linux(config, job, out, game, frames, flags)
    log = (out / "godot.log").read_text(encoding="utf-8", errors="replace")
    print(log[-1400:], flush=True)
    require(not any(x in log for x in ("ERROR:", "crashed", "Encoding time:")), "unexpected Godot error or encoder")
    view = re.findall(r"^FO_VIEW (.+)$", log, re.M)
    require(len(view) == 1 and json.loads(view[0]) == size, "unexpected viewport")
    marker = config["game"].get("success_marker")
    require(not marker or marker in log, "replay did not finish")
    report = [v for v in log.splitlines() if v.startswith(("Godot Engine ", "Vulkan ", "FO_INTERVALS "))]
    if job == "capture":
        for cue in p["cues"]:
            src = frames / f"{cue}.png"
            require(src.is_file() and not src.is_symlink(), "missing frame")
            src.replace(out / src.name)
    (out / "report.json").write_text(json.dumps(dict(size=size, observations=observations,
        log="\n".join(report).replace("FO_INTERVALS ", "PERF_US "))), encoding="utf-8")


if __name__ == "__main__":
    main()
