"""Tests for the desktop MCP server's stdio protocol. They need no screen.
Run: python3 -m unittest discover tests"""

import fcntl
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from unittest import mock

SERVER = Path(__file__).resolve().parent.parent / "stick/root/usr/local/lib/t3os/desktop_mcp.py"


def load_server(**env):
    spec = importlib.util.spec_from_file_location("desktop_mcp", SERVER)
    server = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(server)
    return server


def talk(*messages: dict) -> dict:
    """Sends messages to a fresh server and returns its replies by id."""
    lines = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
    out = subprocess.run([sys.executable, str(SERVER)], input=lines, capture_output=True, text=True,
                         timeout=10).stdout
    return {r["id"]: r for r in map(json.loads, out.splitlines())}


@unittest.skipIf(sys.version_info < (3, 10), "the server runs only on the box, which has Python 3.14")
class DesktopMcpTests(unittest.TestCase):
    def test_tools_have_schemas_from_their_signatures(self):
        replies = talk({"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                       {"method": "notifications/initialized"},
                       {"id": 1, "method": "tools/list"})
        self.assertIn("instructions", replies[0]["result"])
        tools = {t["name"]: t for t in replies[1]["result"]["tools"]}
        click = tools["click"]["inputSchema"]
        self.assertEqual(click["required"], ["x", "y"])
        self.assertEqual(click["properties"]["count"], {"type": "integer"})
        self.assertEqual(tools["wait"]["inputSchema"]["properties"]["seconds"], {"type": "number"})

    def test_tool_errors_are_results_and_unknown_methods_are_errors(self):
        replies = talk({"id": 1, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
                       {"id": 2, "method": "resources/list"})
        self.assertTrue(replies[1]["result"]["isError"])
        self.assertEqual(replies[2]["error"]["code"], -32601)

    def test_screen_info_checks_the_shared_display_before_reporting_it(self):
        server = load_server()
        server.SHARED_DISPLAY = ":99"
        with mock.patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0)
            self.assertEqual(server.screen_info(), "Shared screen DISPLAY=:99.")
            run.assert_called_once_with(["xdpyinfo", "-display", ":99"], capture_output=True, timeout=30)
            run.return_value = subprocess.CompletedProcess([], 1)
            with self.assertRaisesRegex(RuntimeError, "Cannot connect to shared screen :99"):
                server.screen_info()
            run.side_effect = subprocess.TimeoutExpired("xdpyinfo", 30)
            with self.assertRaisesRegex(RuntimeError, "Shared screen :99 did not answer X11"):
                server.screen_info()

    def test_screen_info_checks_the_current_forward_for_this_screen(self):
        server = load_server()
        server.SHARED_DISPLAY = None
        server.current = lambda: {"n": 1, "display": ":101", "port": 5911}
        with mock.patch.object(server.os, "uname") as uname, mock.patch.object(subprocess, "run") as x11, \
                mock.patch.object(subprocess, "check_output") as status:
            uname.return_value.nodename = "example"
            x11.return_value.returncode = 0
            for result in (b'null', b'{}', b'bad json', b'{"TCP":{"5911":{"TCPForward":"localhost:5912"}}}',
                           FileNotFoundError(), PermissionError(), subprocess.CalledProcessError(1, "tailscale"),
                           subprocess.TimeoutExpired("tailscale", 2)):
                with self.subTest(result=result):
                    status.side_effect = [result]
                    info = server.screen_info()
                    self.assertNotIn("vnc://example", info)
                    self.assertIn("5911:localhost:5911", info)
                    self.assertIn("vnc://localhost:5911", info)
                    self.assertIn("DISPLAY=:101", info)
            # The daemon's next retry can fix sharing without recreating the screen.
            status.side_effect = [b'{"TCP":{"5911":{"TCPForward":"localhost:5911"}}}']
            self.assertIn("vnc://example:5911", server.screen_info())
            status.assert_called_with(["tailscale", "serve", "status", "--json"],
                                      stderr=subprocess.DEVNULL, timeout=2)

    def test_click_answers_after_x_shows_the_button_as_released(self):
        server = load_server()
        with mock.patch.object(server, "run", side_effect=[b"", subprocess.TimeoutExpired("X", 15)]) as run:
            with self.assertRaisesRegex(RuntimeError, "did not arrive"):
                server.click(20, 30, "right")
        self.assertEqual(run.call_args_list, [
            mock.call("xdotool", "mousemove", "20", "30", "click", "--repeat", "1", "3"),
            mock.call(sys.executable, "-IS", str(SERVER.with_name("wait_button.py")), "3", timeout=15)])

        def new_screen(*args, **kwargs):  # the old one died after the click
            if args[0] == sys.executable:
                server.notices.append("Your old screen is gone.")

        with mock.patch.object(server, "run", side_effect=new_screen):
            self.assertEqual(server.click(20, 30), "ok\nYour old screen is gone.")

    def test_text_outside_ascii_gets_its_own_keys_before_it_is_typed(self):
        server = load_server()
        server.SHARED_DISPLAY = None
        calls = []

        def run(*args: str, timeout: float = 30) -> bytes:
            calls.append(args)
            return b"keycode   8 =\nkeycode  38 = a A a A\nkeycode  97 =\n" if args[1] == "-pke" else b""

        with mock.patch.object(server, "run", run), mock.patch.object(server, "KEYS_WAIT", 0):
            server.type_text("plain")
            self.assertEqual([c[-1] for c in calls], ["plain"])  # ASCII needs no new keys
            calls.clear()
            server.type_text("\u00e9")
            self.assertEqual(calls[-1], ("xmodmap", "-e", "keycode 8 = "))  # not the unused key 97
            calls.clear()
            server.type_text("\u00e9a\u0436\x92\u00e9\U0001f680b")  # 3 characters, 2 spare keys. \x92 has no key name
        self.assertEqual([c[-1] if c[0] == "xdotool" else c[2::2] for c in calls[1:]], [
            ("keycode 8 = U00E9", "keycode 97 = U0436"), "\u00e9a\u0436\x92\u00e9",
            ("keycode 8 = U1F680",), "\U0001f680b",
            ("keycode 8 = ", "keycode 97 = ")])
        # A session that is killed would keep the spare keys of a shared screen for good.
        with mock.patch.object(server, "run", run), mock.patch.object(server, "SHARED_DISPLAY", ":99"):
            calls.clear()
            server.type_text("\u00e9")
        self.assertEqual([c[0] for c in calls], ["xdotool"])

    def test_a_line_break_types_a_return_key(self):
        server = load_server()
        typed = []
        with mock.patch.object(server, "run", lambda *args, **kw: typed.append(args[-1])):
            server.SHARED_DISPLAY = ":99"
            server.type_text("one\ntwo\r\n\nfour")
        self.assertEqual(typed, ["one\rtwo\r\rfour"])  # GTK ignores the Linefeed that xdotool makes of \n

    def test_key_reports_a_name_xdotool_ignored_even_when_it_exits_zero(self):
        server = load_server()
        server.SHARED_DISPLAY = ":101"
        server.notices.append("Your old screen is gone.")
        warning = b"(symbol) No such key name 'cmd'. Ignoring it.\n"
        with mock.patch.object(subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b"", warning * 2)
            with self.assertRaises(RuntimeError) as error:
                server.key("cmd+a")
            self.assertEqual(str(error.exception).count("No such key name 'cmd'"), 1)
            self.assertIn("Other keys may have been pressed.", str(error.exception))
            self.assertIn("Your old screen is gone.", str(error.exception))
            run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
            self.assertEqual(server.key("ctrl+a"), "ok")

    def test_drag_ends_with_three_motions_over_the_target(self):
        server = load_server()
        server.SHARED_DISPLAY = ":101"
        for x2 in (0, 1, 2, 1439):
            with mock.patch.object(subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
                server.drag(400, 300, x2, 80)
            held = " ".join(run.call_args.args[0]).split("mousedown 1")[1].split("mouseup 1")[0]
            moves = [tuple(map(int, m.split()[:2])) for m in held.split("mousemove ")[1:]]
            self.assertEqual(moves[-1], (x2, 80))
            for (x, y), (after, _) in zip(moves[-3:], moves[-2:]):
                self.assertEqual((abs(x - after), y), (1, 80))
            self.assertTrue(all(0 <= x < 1440 for x, _ in moves), moves)

    def test_windows_gives_the_place_on_the_screen_and_skips_a_window_that_closed(self):
        server = load_server()
        server.SHARED_DISPLAY = ":101"

        def run(args, **_):
            out, code = "", 0
            if "_NET_CLIENT_LIST" in args:
                out = "_NET_CLIENT_LIST(WINDOW): window id # 0x40000c, 0x60000c\n"
            elif args[1] == "getwindowname":
                out = "notes\n"
            elif args[1] == "getwindowgeometry":  # what xdotool says about the same window
                out = "WINDOW=4194316\nX=4\nY=24\nWIDTH=604\nHEIGHT=289\nSCREEN=0\n"
            elif args[0] == "xwininfo":
                code = int("0x60000c" in args)
                out = ('\nxwininfo: Window id: 0x40000c "notes"\n\n  Absolute upper-left X:  2\n'
                       "  Absolute upper-left Y:  -4\n  Relative upper-left X:  2\n  Relative upper-left Y:  28\n"
                       "  Width: 604\n  Height: 289\n  Border Width: 0\n")
            return subprocess.CompletedProcess(args, code, out, "")

        with mock.patch.object(subprocess, "run", run):
            self.assertEqual(server.windows(), "0x40000c 2 -4 604 289 notes")

    @unittest.skipUnless(sys.platform == "linux", "needs /proc")
    def test_screenshot_fails_when_its_screen_is_replaced_during_it(self):
        server = load_server()
        server.SHARED_DISPLAY = None
        alive, dies = [True], [False]  # the X server, and whether it dies after the next capture

        def run(*args: str) -> bytes:
            server.display()
            if dies.pop():
                alive[0] = False
            dies.append(False)
            return b"png"

        def daemon(msg: dict) -> dict:
            alive[0] = True
            return {"n": 1, "display": ":101", "conn": object()}  # the old number can be free again

        with mock.patch.multiple(server, run=run, daemon=daemon, drop=server.space.clear, owned=lambda: True,
                                 answers=lambda path: alive[0], app_windows=lambda *a, **k: ["0x1"]):
            server.display()
            dies[0] = True
            with self.assertRaisesRegex(RuntimeError, "(?s)replaced.*old screen is gone"):
                server.screenshot()
            self.assertEqual(server.screenshot().data, b"png")

    def test_one_non_utf8_title_does_not_hide_the_other_windows(self):
        server = load_server()
        server.SHARED_DISPLAY = ":101"
        titles = {"0x1": b"M\xfcller\n", "0x2": "café\n".encode()}

        def run(args, **kwargs):
            if args[1] == "getwindowname":
                out = titles[args[2]].decode(errors=kwargs.get("errors", "strict"))
            else:
                out = "  Absolute upper-left X:  1\n  Absolute upper-left Y:  2\n  Width: 30\n  Height: 40\n"
            return subprocess.CompletedProcess(args, 0, out, "")

        with mock.patch.object(server, "xprop", side_effect=["window id # 0x1, 0x2", "", ""]), \
                mock.patch.object(subprocess, "run", run):
            self.assertEqual(server.windows(), "0x1 1 2 30 40 M\ufffdller\n0x2 1 2 30 40 café")

    def test_the_socket_file_of_a_killed_x_server_is_not_a_screen(self):
        server = load_server()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "X101")
            with socket.socket(socket.AF_UNIX) as x:
                x.bind(str(path))
                x.listen()
                self.assertTrue(server.answers(str(path)))
            self.assertTrue(path.exists())
            self.assertFalse(server.answers(str(path)))

    @unittest.skipUnless(sys.platform == "linux", "needs /proc")
    def test_apps_still_open_after_the_session_folder_is_removed(self):
        server = load_server()
        server.SHARED_DISPLAY = None
        self.addCleanup(os.chdir, os.getcwd())
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve() / "worktree"
            work.mkdir()
            os.chdir(work)
            work.rmdir()
            with mock.patch.object(server, "owned", return_value=False), \
                    mock.patch.object(server, "daemon", return_value={"n": 1, "display": ":101"}) as daemon:
                server.launch("xterm")
                self.assertEqual(daemon.call_args.args[0]["cwd"], "/")
                work.mkdir()  # the branch with this folder is back
                server.launch("xterm")
                self.assertEqual(daemon.call_args.args[0]["cwd"], str(work))

    def test_function_keys_are_sent_by_keycode_because_xdotool_adds_alt_to_their_names(self):
        server = load_server()
        calls = []

        def run(*args: str, timeout: float = 30) -> bytes:
            calls.append(args)
            return (b"keycode  67 = F1 F1 F1 F1 F1 F1 XF86Switch_VT_1\nkeycode  70 = F4 F4\n"
                    b"keycode  76 = F10 F10\nkeycode  86 = KP_Add KP_Add\n") if args[0] == "xmodmap" else b""

        with mock.patch.object(server, "run", run):
            server.key("F1 alt+F4 ctrl+shift+F10 KP_Add F13 a")
            self.assertEqual(calls.pop(), ("xdotool", "key", "--", "67", "alt+70", "ctrl+shift+76", "86", "F13", "a"))
            calls.clear()
            server.key("ctrl+l XF86Reload Return")
            self.assertEqual(calls, [("xdotool", "key", "--", "ctrl+l", "XF86Reload", "Return")])

    def test_a_folder_in_tmp_from_another_account_is_refused(self):
        spec = importlib.util.spec_from_file_location("desktop_mcp", SERVER)
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        with tempfile.TemporaryDirectory() as tmp:
            server.SPACES = tmp
            with self.assertRaisesRegex(RuntimeError, "does not answer"):  # this user's, no service
                server.daemon({"op": "list"})
            with mock.patch("os.getuid", return_value=os.getuid() + 1), \
                    self.assertRaisesRegex(RuntimeError, "does not belong"):
                server.daemon({"op": "list"})
            link = Path(tmp, "link")
            link.symlink_to(tmp)
            server.SPACES = str(link)
            with self.assertRaisesRegex(RuntimeError, "does not belong"):
                server.daemon({"op": "list"})

    def test_screen_info_probes_shared_screens_and_uses_guest_authority(self):
        server = load_server(T3OS_DISPLAY=":99")
        with mock.patch.object(subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertEqual(server.screen_info(), "Shared screen DISPLAY=:99.")
            self.assertEqual(run.call_args.args[0], ["xdpyinfo", "-display", ":99"])
            run.return_value.returncode = 1
            with self.assertRaisesRegex(RuntimeError, "Cannot connect to shared screen :99"):
                server.screen_info()
            run.side_effect = subprocess.TimeoutExpired("xdpyinfo", 2)
            with self.assertRaisesRegex(RuntimeError, "Shared screen :99 did not answer"):
                server.screen_info()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(subprocess, "run") as run:
            server = load_server(T3OS_DISPLAY=":99", T3OS_GUEST_ROOT=tmp, T3OS_SPACES=tmp)
            server.space.update(display=":101", n=1, authority="test-cookie")
            server.display = lambda: ":101"
            run.return_value.returncode = 0
            for target in ("guest", "M4"):
                if target == "M4":
                    Path(tmp, "M4").touch()
                run.reset_mock()
                info = server.screen_info()
                self.assertIn(f"Private {target} screen 1, DISPLAY=:101.", info)
                self.assertNotIn("vnc://", info)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0], ["xdpyinfo", "-display", ":101"])
                self.assertEqual(run.call_args.kwargs["env"]["XAUTHORITY"], "test-cookie")

    def test_windows_uses_absolute_client_coordinates_and_skips_closed_windows(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/tmp/fixture")
        server.display = lambda: ":101"
        server.space.update(display=":101", authority="test-cookie")

        def run(args, **kwargs):
            self.assertEqual(kwargs["env"]["DISPLAY"], ":101")
            self.assertEqual(kwargs["env"]["XAUTHORITY"], "test-cookie")
            out, code = "", 0
            if "_NET_CLIENT_LIST" in args:
                out = "_NET_CLIENT_LIST(WINDOW): window id # 0x4, 0x5, 0x6, 0x7\n"
            elif "_NET_WM_WINDOW_TYPE" in args:
                out = "_NET_WM_WINDOW_TYPE_DOCK" if "0x7" in args else "_NET_WM_WINDOW_TYPE_NORMAL"
            elif args[1] == "getwindowname":
                out = "notes\n"
            elif args[1] == "getwindowgeometry":
                out = "X=4\nY=24\nWIDTH=604\nHEIGHT=289\n"
            elif args[0] == "xwininfo":
                code = int("0x5" in args)
                out = ('xwininfo: Window id: 0x4 "notes"\n\n  Absolute upper-left X:  2\n'
                       "  Absolute upper-left Y:  -4\n  Relative upper-left X:  2\n  Relative upper-left Y:  28\n"
                       "  Width: 604\n  Height: 289\n  Border Width: 0\n")
                if "0x6" in args:
                    out = "  Width: 604\n"
            return subprocess.CompletedProcess(args, code, out, "")

        with mock.patch.object(subprocess, "run", run):
            self.assertEqual(server.windows(), "0x4 2 -4 604 289 notes")

    def test_unknown_key_is_a_tool_error_even_when_xdotool_exits_zero(self):
        server = load_server(T3OS_DISPLAY=":101")
        server.notices.append("Your old screen is gone.")
        warning = b"(symbol) No such key name 'cmd'. Ignoring it.\n"
        with mock.patch.object(subprocess, "run") as run, mock.patch.object(server, "send") as send:
            run.return_value = subprocess.CompletedProcess([], 0, b"", warning * 2)
            server.call(1, {"name": "key", "arguments": {"keys": "cmd+a"}})
            result = send.call_args.args[0]["result"]
            self.assertTrue(result["isError"])
            error = result["content"][0]["text"]
            self.assertEqual(error.count("No such key name 'cmd'"), 1)
            self.assertIn("Other keys may have been pressed", error)
            self.assertIn("Your old screen is gone.", error)
            run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
            self.assertEqual(server.key("ctrl+a BackSpace"), "ok")
            self.assertEqual(list(run.call_args.args[0][1:]), ["key", "--", "ctrl+a", "BackSpace"])

    def test_guest_screenshot_rejects_reused_display_with_a_different_connection(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/runtime")
        original = {"conn": object(), "display": ":101"}
        new = {"conn": object(), "display": ":101"}
        with mock.patch.object(server, "run", return_value=b"pixels"), \
                mock.patch.object(server, "app_windows", return_value=["demo"]), \
                mock.patch.object(server, "current", side_effect=[original, new, new, new]):
            with self.assertRaisesRegex(RuntimeError, "replaced"):
                server.screenshot()
            self.assertEqual(server.screenshot().data, b"pixels")

    def test_guest_drag_at_both_edges_finishes_inside_the_target(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/runtime")
        with mock.patch.object(server, "mouse") as mouse:
            for x in (0, 1, 2, 1439):
                server.drag(4, 10, x, 100)
                args = mouse.call_args.args
                moves = [(int(args[i+1]), int(args[i+2])) for i, op in enumerate(args) if op == "mousemove"]
                self.assertEqual(moves[-1], (x, 100))
                self.assertTrue(all(0 <= col < 1440 and y == 100 for col, y in moves[-3:]))
                self.assertEqual(len(set(moves[-3:])), 3)

    def test_guest_multiline_text_sends_one_return_per_line_break(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/runtime")
        with mock.patch.object(server, "send_input") as send:
            server.type_text("one\r\ntwo\n\nend")
            send.assert_called_once_with("type", "one\rtwo\r\rend")

    def test_private_text_uses_only_spare_keys_and_restores_them(self):
        server = load_server()
        server.display = lambda: ":101"
        keymap = b"keycode   8 =\nkeycode  38 = a A a A\nkeycode  97 =\n"
        calls = []

        def run(args, **kwargs):
            calls.append(tuple(args))
            self.assertEqual(kwargs["env"]["DISPLAY"], ":101")
            return subprocess.CompletedProcess(args, 0, keymap if args[1] == "-pke" else b"", b"")

        with mock.patch.object(subprocess, "run", run), mock.patch.object(server.time, "sleep"):
            server.type_text("plain")
            self.assertEqual(calls, [("xdotool", "type", "--delay", "12", "--", "plain")])
            calls.clear()
            server.type_text("éaжé🚀b")
            self.assertEqual(calls[0], ("xmodmap", "-pke"))
            self.assertEqual([c[-1] if c[0] == "xdotool" else c[2::2] for c in calls[1:]], [
                ("keycode 8 = U00E9", "keycode 97 = U0436"), "éaжé",
                ("keycode 8 = U1F680",), "🚀b", ("keycode 8 = ", "keycode 97 = ")])
            calls.clear()
            server.SHARED_DISPLAY = ":101"
            server.type_text("é")
            self.assertEqual(calls, [("xdotool", "type", "--delay", "12", "--", "é")])

    def test_failed_typing_frees_only_the_keys_it_borrowed(self):
        server = load_server()
        server.display = lambda: ":101"
        with mock.patch.object(subprocess, "run") as run, mock.patch.object(server.time, "sleep"):
            ok = subprocess.CompletedProcess([], 0, b"", b"")
            run.side_effect = [subprocess.CompletedProcess([], 0, b"keycode 8 =\nkeycode 97 =\n", b""),
                               ok, subprocess.TimeoutExpired("xdotool", 1), ok]
            with self.assertRaises(subprocess.TimeoutExpired):
                server.type_text("café")
            self.assertEqual(list(run.call_args.args[0]), ["xmodmap", "-e", "keycode 8 = "])
            run.side_effect = [subprocess.CompletedProcess([], 0, b"keycode 38 = a A\n", b"")]
            with self.assertRaisesRegex(RuntimeError, "no spare keys"):
                server.type_text("é")

    def test_guest_keeps_the_same_screen_locked_until_key_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = load_server(T3OS_GUEST_ROOT=tmp, T3OS_SPACES=tmp)
            cookie = Path(tmp, "cookie")
            cookie.touch()
            server.space.update(display=":101", authority=str(cookie))
            server.display = mock.Mock(return_value=":101")

            def run(args, env, **kwargs):
                self.assertEqual((env["DISPLAY"], env["XAUTHORITY"]), (":101", str(cookie)))
                self.assertEqual(env["LC_ALL"], "C.UTF-8")
                with cookie.open("rb") as other, self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                server.space.update(display=":102", authority="replacement")
                return subprocess.CompletedProcess(args, 0, b"keycode 8 =\n", b"")

            with mock.patch.object(subprocess, "run", side_effect=run) as commands, mock.patch("time.sleep"):
                server.type_text("ação")
            self.assertEqual(commands.call_args.args[0], ("xmodmap", "-e", "keycode 8 = "))
            server.display.assert_called_once_with()
            with cookie.open("rb") as other:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_drag_finishes_before_another_input_and_moves_twice_while_pressed(self):
        server = load_server(T3OS_DISPLAY=":101")
        started = threading.Event()
        release = threading.Event()
        calls = []

        def run(args, **kwargs):
            calls.append(tuple(args))
            if "mousedown" in args:
                started.set()
                self.assertTrue(release.wait(3))
            return subprocess.CompletedProcess(args, 0, b"", b"")

        with mock.patch.object(subprocess, "run", run), ThreadPoolExecutor(2) as pool:
            drag = pool.submit(server.drag, 10, 15, 50, 35)
            self.assertTrue(started.wait(2))
            try:
                key = pool.submit(server.key, "Return")
                with self.assertRaises(FutureTimeout):
                    key.result(timeout=0.1)
            finally:
                release.set()
            self.assertEqual(drag.result(timeout=2), "ok")
            self.assertEqual(key.result(timeout=2), "ok")
        self.assertEqual(calls[0], ("xdotool", "mousemove", "10", "15", "mousedown", "1", "sleep", "0.02",
                                    "mousemove", "30", "25", "sleep", "0.02",
                                    "mousemove", "48", "35", "sleep", "0.02",
                                    "mousemove", "49", "35", "sleep", "0.02", "mousemove", "50", "35",
                                    "sleep", "0.02", "mouseup", "1"))
        self.assertEqual(calls[1], ("xdotool", "key", "--", "Return"))


if __name__ == "__main__":
    unittest.main()
