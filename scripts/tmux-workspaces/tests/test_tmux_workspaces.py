"""Unit tests for tmux-workspaces (no live tmux or SSH required)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from tmux_workspaces import cache, cli, connect, discovery, models, tmux_cmd


class ModelsTests(unittest.TestCase):
    def test_workspace_ssh_host(self) -> None:
        self.assertEqual(
            models.Workspace(name="tausman5", location="remote").ssh_host,
            "workspace-tausman5",
        )
        self.assertEqual(
            models.Workspace(name="devbox", location="local").ssh_host,
            "local-devbox",
        )

    def test_fzf_line_round_trip_with_brackets(self) -> None:
        session = models.Session(
            source="tausman5",
            name="[cred-3152]pi-agent-org-config-pat-ttl",
            windows=3,
            attached=True,
            activity=1797352115,
            ssh_host="workspace-tausman5",
            bridge_live=True,
        )
        self.assertEqual(session.label, "[tausman5][cred-3152]pi-agent-org-config-pat-ttl")

        line = session.to_fzf_line()
        selection = models.Selection.from_fzf_line(line)
        self.assertFalse(selection.is_local)
        self.assertEqual(selection.source, "tausman5")
        self.assertEqual(selection.ssh_host, "workspace-tausman5")
        self.assertEqual(selection.session_name, "[cred-3152]pi-agent-org-config-pat-ttl")

    def test_local_fzf_line_round_trip(self) -> None:
        session = models.Session(source="local", name="dotfiles", windows=3, attached=True)
        self.assertEqual(session.label, "[local]dotfiles")

        selection = models.Selection.from_fzf_line(session.to_fzf_line())
        self.assertTrue(selection.is_local)
        self.assertEqual(selection.source, "local")
        self.assertEqual(selection.session_name, "dotfiles")

    def test_action_row_fzf_line_round_trip(self) -> None:
        row = models.ActionRow(
            action=models.ACTION_DDTOOL_LOGIN,
            message="Workspaces auth needed — press Enter to run `ddtool auth login`",
        )
        selection = models.Selection.from_fzf_line(row.to_fzf_line())
        self.assertTrue(selection.is_action)
        self.assertFalse(selection.is_local)
        self.assertEqual(selection.source, models.ACTION_DDTOOL_LOGIN)

    def test_empty_workspace_row_fzf_line_round_trip(self) -> None:
        ws = models.Workspace(name="tausman5", location="remote")
        row = models.EmptyWorkspaceRow(workspace=ws)
        selection = models.Selection.from_fzf_line(row.to_fzf_line())
        self.assertTrue(selection.is_create)
        self.assertFalse(selection.is_local)
        self.assertFalse(selection.is_action)
        self.assertEqual(selection.source, "tausman5")
        self.assertEqual(selection.ssh_host, "workspace-tausman5")
        self.assertEqual(selection.session_name, "scratch")

    def test_invalid_selection_raises(self) -> None:
        with self.assertRaises(ValueError):
            models.Selection.from_fzf_line("not-enough-fields")
        with self.assertRaises(ValueError):
            models.Selection.from_fzf_line("bogus\tlocal\t\tdotfiles\tdisplay")


class DiscoveryTests(unittest.TestCase):
    def test_parse_local_sessions_separates_bridges(self) -> None:
        raw = "\n".join(
            [
                "$1\tdotfiles\t3\t1\t1797369376\t",
                "$2\tscratch\t4\t0\t1797369301\t",
                "$9\t[tausman5]\t1\t0\t1797369400\ttausman5",
            ]
        )
        locals_, bridges = discovery.parse_local_sessions_output(raw)
        self.assertEqual([s.name for s in locals_], ["dotfiles", "scratch"])
        self.assertTrue(locals_[0].attached)
        self.assertFalse(locals_[1].attached)
        self.assertEqual(list(bridges.keys()), ["tausman5"])
        self.assertEqual(bridges["tausman5"].session_id, "$9")

    def test_parse_remote_sessions(self) -> None:
        ws = models.Workspace(name="tausman5", location="remote")
        raw = "\n".join(
            [
                "[cred-3152]pi-agent\t3\t0\t1797352115",
                "dotfiles\t5\t1\t1797281206",
            ]
        )
        sessions = discovery.parse_remote_sessions_output(raw, ws, bridge_live=True)
        self.assertEqual(len(sessions), 2)
        self.assertEqual(sessions[0].label, "[tausman5][cred-3152]pi-agent")
        self.assertEqual(sessions[0].ssh_host, "workspace-tausman5")
        self.assertTrue(sessions[0].bridge_live)
        self.assertTrue(sessions[1].attached)

    def test_parse_workspaces_json_filters_provisioned(self) -> None:
        payload = json.dumps(
            {
                "schema_version": 1,
                "command": "list",
                "outcome": "ok",
                "data": {
                    "workspaces": [
                        {"name": "tausman5", "location": "remote", "state": "provisioned"},
                        {"name": "tausman3", "location": "remote", "state": "paused"},
                        {"name": "tausman4", "location": "remote", "state": "PROVISIONED"},
                        {"name": "localdev", "location": "local", "state": "provisioned"},
                    ]
                },
            }
        )
        workspaces = discovery.parse_workspaces_json(payload)
        self.assertEqual(
            [(w.name, w.ssh_host) for w in workspaces],
            [
                ("tausman5", "workspace-tausman5"),
                ("tausman4", "workspace-tausman4"),
                ("localdev", "local-localdev"),
            ],
        )

    def test_parse_workspaces_json_handles_malformed_input(self) -> None:
        self.assertEqual(discovery.parse_workspaces_json("not json"), [])
        self.assertEqual(discovery.parse_workspaces_json("{}"), [])


    def test_iter_all_sessions_emits_auth_action_when_workspaces_list_fails(self) -> None:
        local = [models.Session(source="local", name="dotfiles", windows=2)]
        failed = discovery.WorkspaceListResult(failed=True, reason="auth expired")
        with mock.patch.object(discovery, "list_local_state", return_value=(local, {})):
            with mock.patch.object(
                discovery, "list_active_workspaces_result", return_value=failed
            ):
                with mock.patch.object(cache, "save_remote_cache") as save_mock:
                    items = list(discovery.iter_all_sessions())
        self.assertEqual(len(items), 2)
        self.assertIsInstance(items[0], models.Session)
        self.assertIsInstance(items[1], models.ActionRow)
        assert isinstance(items[1], models.ActionRow)
        self.assertEqual(items[1].action, models.ACTION_DDTOOL_LOGIN)
        save_mock.assert_called_once_with([], workspaces=[], auth_failed=True)

    def test_iter_all_sessions_emits_empty_workspace_row_when_no_sessions(self) -> None:
        local = [models.Session(source="local", name="dotfiles", windows=2)]
        ws_res = discovery.WorkspaceListResult(
            workspaces=[models.Workspace(name="tausman5", location="remote")]
        )
        with mock.patch.object(discovery, "list_local_state", return_value=(local, {})):
            with mock.patch.object(
                discovery, "list_active_workspaces_result", return_value=ws_res
            ):
                with mock.patch.object(discovery, "list_workspace_sessions", return_value=[]):
                    with mock.patch.object(cache, "save_remote_cache"):
                        items = list(discovery.iter_all_sessions())
        self.assertEqual(len(items), 2)
        self.assertIsInstance(items[1], models.EmptyWorkspaceRow)
        assert isinstance(items[1], models.EmptyWorkspaceRow)
        self.assertEqual(items[1].workspace.name, "tausman5")

    def test_iter_all_sessions_silent_when_workspaces_cli_absent(self) -> None:
        local = [models.Session(source="local", name="dotfiles", windows=2)]
        with mock.patch.object(discovery, "list_local_state", return_value=(local, {})):
            with mock.patch.object(discovery, "find_workspaces_bin", return_value=None):
                with mock.patch.object(cache, "save_remote_cache"):
                    items = list(discovery.iter_all_sessions())
        self.assertEqual(len(items), 1)
        self.assertIsInstance(items[0], models.Session)


class CacheTests(unittest.TestCase):
    def test_save_load_and_clear_round_trip(self) -> None:
        sessions = [
            models.Session(
                source="tausman5",
                name="dotfiles",
                windows=5,
                attached=True,
                activity=1797281206,
                ssh_host="workspace-tausman5",
            )
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sessions.json")
            workspaces = [models.Workspace(name="tausman5", location="remote")]
            cache.save_remote_cache(sessions, workspaces=workspaces, auth_failed=False, path=path)
            loaded = cache.load_remote_cache(path=path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertFalse(loaded.auth_failed)
            self.assertEqual(loaded.workspaces, workspaces)
            self.assertEqual(len(loaded.sessions), 1)
            self.assertEqual(loaded.sessions[0].name, "dotfiles")
            self.assertEqual(loaded.sessions[0].ssh_host, "workspace-tausman5")

            cache.clear_remote_cache(path=path)
            self.assertIsNone(cache.load_remote_cache(path=path))

    def test_remote_fingerprint_order_independent(self) -> None:
        a = models.Session(source="tausman4", name="scratch", windows=2, ssh_host="workspace-tausman4")
        b = models.Session(source="tausman5", name="dotfiles", windows=5, ssh_host="workspace-tausman5")
        self.assertEqual(
            cache.remote_fingerprint([a, b], False),
            cache.remote_fingerprint([b, a], False),
        )
        self.assertNotEqual(
            cache.remote_fingerprint([a], False),
            cache.remote_fingerprint([a], True),
        )

    def test_probe_control_path_fits_macos_unix_socket_limit(self) -> None:
        # OpenSSH expands `%C` to 40 hex chars and appends a 17-char temp bind suffix.
        path = discovery.probe_control_path()
        expanded_len = len(path.replace("%C", "0" * 40)) + 17
        self.assertLess(expanded_len, 104)

    def test_load_cached_items_recomputes_live_bridge_status(self) -> None:
        local = [models.Session(source="local", name="dotfiles", windows=3)]
        bridges = {"tausman5": models.LocalBridge(workspace="tausman5", session_id="$9", session_name="[tausman5]")}
        cached_remote = cache.CachedRemoteState(
            sessions=[
                models.Session(source="tausman5", name="scratch", windows=1, ssh_host="workspace-tausman5")
            ],
            workspaces=[
                models.Workspace(name="tausman5", location="remote"),
                models.Workspace(name="tausman4", location="remote"),
            ],
            auth_failed=False,
        )
        with mock.patch.object(cache, "load_remote_cache", return_value=cached_remote):
            with mock.patch.object(discovery, "list_local_state", return_value=(local, bridges)):
                loaded = discovery.load_cached_items()
        self.assertIsNotNone(loaded)
        assert loaded is not None
        items, _ = loaded
        self.assertEqual(len(items), 3)
        assert isinstance(items[1], models.Session)
        self.assertTrue(items[1].bridge_live)
        assert isinstance(items[2], models.EmptyWorkspaceRow)
        self.assertEqual(items[2].workspace.name, "tausman4")


class TmuxCmdTests(unittest.TestCase):
    def test_ssh_env_strips_ws_tmux(self) -> None:
        with mock.patch.dict(os.environ, {"WS_TMUX": "1", "KEEP_ME": "yes"}):
            env = tmux_cmd.ssh_env()
            self.assertNotIn("WS_TMUX", env)
            self.assertEqual(env["KEEP_ME"], "yes")

    def test_remote_create_session_cmd_quotes_and_uses_posix_sh(self) -> None:
        cmd = tmux_cmd.remote_create_session_cmd("feat-auth")
        self.assertTrue(cmd.startswith("/bin/sh -c '"))
        self.assertIn("has-session -t", cmd)
        self.assertIn("new-session -d -c \"$HOME\" -s", cmd)
        self.assertIn("=feat-auth", cmd)

    def test_remote_attach_cmd_wraps_posix_sh_and_refreshes_focused_auth_window(self) -> None:
        # Plain names like `dogweb` would trigger zsh EQUALS expansion (`=dogweb`) if left unquoted.
        cmd = tmux_cmd.remote_attach_cmd("dogweb")
        self.assertTrue(cmd.startswith("/bin/sh -c '"))
        self.assertIn("=dogweb", cmd)
        self.assertNotIn("attach-session -t =dogweb", cmd)
        self.assertIn('kill-window -t "$TARGET:auth"', cmd)
        self.assertIn('new-window -t "$TARGET" -n auth', cmd)
        self.assertIn("ddtool auth login --datacenter us1.ddbuild.io", cmd)

    def test_remote_attach_cmd_quotes_special_session_name(self) -> None:
        cmd = tmux_cmd.remote_attach_cmd("[cred-3152]foo's bar")
        self.assertTrue(cmd.startswith("/bin/sh -c '"))
        self.assertIn("attach-session -t", cmd)
        self.assertIn("@ws_bridge_tty", cmd)
        self.assertIn("[cred-3152]foo", cmd)

    def test_local_bridge_shell_cmd_unsets_ws_tmux_and_preserves_proxy_command(self) -> None:
        argv = tmux_cmd.local_bridge_shell_cmd("workspace-tausman5", "dotfiles")
        self.assertEqual(argv[:2], ["sh", "-c"])
        self.assertIn("env -u WS_TMUX ssh -t workspace-tausman5", argv[2])
        self.assertNotIn("ProxyCommand=none", argv[2])

    def test_no_browser_env_blocks_open_and_sets_browser(self) -> None:
        with discovery._no_browser_env() as env:
            self.assertEqual(env["BROWSER"], "false")
            first_path_dir = env["PATH"].split(":")[0]
            open_shim = os.path.join(first_path_dir, "open")
            self.assertTrue(os.access(open_shim, os.X_OK))
            res = subprocess.run([open_shim, "http://localhost:8259/oidc/callback"])
            self.assertNotEqual(res.returncode, 0)


class ConnectTests(unittest.TestCase):
    @staticmethod
    def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["tmux"], 0, stdout, "")

    @staticmethod
    def _fail(rc: int = 1, stderr: str = "err") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["tmux"], rc, "", stderr)

    def test_connect_local_switches_client(self) -> None:
        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-501/default,123,0"}):
            with mock.patch.object(connect, "run_tmux", return_value=self._ok()) as run_mock:
                connect.connect_local("dotfiles", client="/dev/ttys000")
                run_mock.assert_called_once_with(
                    ["switch-client", "-c", "/dev/ttys000", "-t", "=dotfiles"]
                )

    def test_connect_remote_creates_bridge_when_missing(self) -> None:
        calls: list[list[str]] = []

        def fake_run_tmux(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(list(args))
            if args[0] == "has-session":
                return self._fail(1)  # preferred name '[tausman5]' is free
            if args[0] == "new-session":
                return self._ok("$42\n")
            return self._ok()

        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-501/default,123,0"}):
            with mock.patch.object(connect, "_find_bridge", return_value=None):
                with mock.patch.object(connect, "run_tmux", side_effect=fake_run_tmux):
                    connect.connect_remote("tausman5", "workspace-tausman5", "scratch")

        self.assertEqual(calls[0], ["has-session", "-t", "=[tausman5]"])
        self.assertEqual(calls[1][:7], ["new-session", "-d", "-P", "-F", "#{session_id}", "-s", "[tausman5]"])
        self.assertEqual(calls[2], ["set-option", "-t", "$42", "@ws_bridge", "tausman5"])
        self.assertEqual(calls[3], ["switch-client", "-t", "$42"])

    def test_connect_remote_reuses_live_bridge_via_remote_switch(self) -> None:
        bridge = models.LocalBridge(
            workspace="tausman5",
            session_id="$9",
            session_name="[tausman5]",
            pane_id="%12",
            pane_dead=False,
        )
        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-501/default,123,0"}):
            with mock.patch.object(connect, "_find_bridge", return_value=bridge):
                with mock.patch.object(connect, "_try_remote_switch", return_value=0) as sw:
                    with mock.patch.object(connect, "run_tmux", return_value=self._ok()) as run_mock:
                        connect.connect_remote("tausman5", "workspace-tausman5", "dotfiles")

        sw.assert_called_once_with("workspace-tausman5", "dotfiles")
        run_mock.assert_called_once_with(["switch-client", "-t", "$9"])

    def test_connect_remote_respawns_when_no_remote_client_attached(self) -> None:
        bridge = models.LocalBridge(
            workspace="tausman5",
            session_id="$9",
            session_name="[tausman5]",
            pane_id="%12",
            pane_dead=False,
        )
        calls: list[list[str]] = []

        def fake_run_tmux(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(list(args))
            return self._ok()

        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-501/default,123,0"}):
            with mock.patch.object(connect, "_find_bridge", return_value=bridge):
                with mock.patch.object(
                    connect, "_try_remote_switch", return_value=tmux_cmd.NO_REMOTE_CLIENT_EXIT
                ):
                    with mock.patch.object(connect, "run_tmux", side_effect=fake_run_tmux):
                        connect.connect_remote("tausman5", "workspace-tausman5", "dotfiles")

        self.assertEqual(calls[0][:4], ["respawn-pane", "-k", "-t", "%12"])
        self.assertEqual(calls[1], ["switch-client", "-t", "$9"])

    def test_connect_remote_skips_remote_switch_when_pane_dead(self) -> None:
        bridge = models.LocalBridge(
            workspace="tausman5",
            session_id="$9",
            session_name="[tausman5]",
            pane_id="%12",
            pane_dead=True,
        )
        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-501/default,123,0"}):
            with mock.patch.object(connect, "_find_bridge", return_value=bridge):
                with mock.patch.object(connect, "_try_remote_switch") as sw:
                    with mock.patch.object(connect, "run_tmux", return_value=self._ok()):
                        connect.connect_remote("tausman5", "workspace-tausman5", "dotfiles")
        sw.assert_not_called()

    def test_choose_bridge_session_name_avoids_collision(self) -> None:
        with mock.patch.object(connect, "run_tmux", return_value=self._ok()):
            self.assertEqual(connect._choose_bridge_session_name("tausman5"), "[ws:tausman5]")

    def test_sanitize_session_name(self) -> None:
        self.assertEqual(connect.sanitize_session_name("  feat.v1:test  "), "feat_v1_test")
        with self.assertRaises(ValueError):
            connect.sanitize_session_name("   ")

    def test_create_and_connect_local(self) -> None:
        calls: list[list[str]] = []

        def fake_run_tmux(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            calls.append(list(args))
            if args[0] == "has-session":
                return self._fail(1)
            return self._ok()

        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-501/default,123,0"}):
            with mock.patch.object(connect, "run_tmux", side_effect=fake_run_tmux):
                name = connect.create_and_connect_local("my.new:sess")

        self.assertEqual(name, "my_new_sess")
        self.assertEqual(calls[0], ["has-session", "-t", "=my_new_sess"])
        self.assertEqual(calls[1][:2], ["new-session", "-d"])
        self.assertIn("my_new_sess", calls[1])
        self.assertEqual(calls[2], ["switch-client", "-t", "=my_new_sess"])

    def test_connect_selection_create_uses_idempotent_remote_create(self) -> None:
        sel = models.Selection(
            kind="create",
            source="tausman5",
            ssh_host="workspace-tausman5",
            session_name="scratch",
        )
        with mock.patch.object(connect, "create_and_connect_remote") as create_mock:
            connect.connect_selection(sel, client="/dev/ttys001")
        create_mock.assert_called_once_with(
            "tausman5", "workspace-tausman5", "scratch", client="/dev/ttys001"
        )

    def test_create_and_connect_remote(self) -> None:
        ok = subprocess.CompletedProcess(["ssh"], 0, "", "")
        with mock.patch.object(connect.subprocess, "run", return_value=ok) as ssh_mock:
            with mock.patch.object(connect, "_record_created_remote_session") as rec_mock:
                with mock.patch.object(connect, "connect_remote") as conn_mock:
                    name = connect.create_and_connect_remote(
                        "tausman5", "workspace-tausman5", "cred-123"
                    )
        self.assertEqual(name, "cred-123")
        ssh_mock.assert_called_once()
        self.assertIn("workspace-tausman5", ssh_mock.call_args[0][0])
        rec_mock.assert_called_once_with("tausman5", "workspace-tausman5", "cred-123")
        conn_mock.assert_called_once_with("tausman5", "workspace-tausman5", "cred-123", client=None)


class CliTests(unittest.TestCase):
    def test_flags_work_before_or_after_subcommand(self) -> None:
        parser = cli.build_parser()
        before = parser.parse_args(["-v", "--client", "/dev/ttys001", "list"])
        after = parser.parse_args(["list", "-v", "--client", "/dev/ttys001"])
        self.assertTrue(before.verbose)
        self.assertTrue(after.verbose)
        self.assertEqual(before.client, "/dev/ttys001")
        self.assertEqual(after.client, "/dev/ttys001")
        self.assertEqual(before.command, "list")
        self.assertEqual(after.command, "list")

    def test_run_local_ddtool_login_forces_vaultless_and_verifies_workspaces(self) -> None:
        ok = subprocess.CompletedProcess(["ddtool"], 0)
        ws_ok = discovery.WorkspaceListResult(
            workspaces=[models.Workspace(name="tausman5", location="remote")]
        )
        with mock.patch.object(cli, "_find_ddtool_bin", return_value="/opt/dogbrew/bin/ddtool"):
            with mock.patch.object(cli.subprocess, "run", return_value=ok) as run_mock:
                with mock.patch.object(
                    cli, "list_active_workspaces_result", return_value=ws_ok
                ) as check_mock:
                    self.assertTrue(cli.run_local_ddtool_login())
        run_mock.assert_called_once()
        self.assertEqual(
            run_mock.call_args[0][0],
            [
                "/opt/dogbrew/bin/ddtool",
                "auth",
                "login",
                "--mode=auth-code",
                "--datacenter=us1.ddbuild.io",
                "--force",
            ],
        )
        self.assertEqual(run_mock.call_args[1]["env"]["DDTOOL_ENABLE_VAULTLESS_AUTH"], "true")
        check_mock.assert_called_once()

    def test_run_local_ddtool_login_reports_when_workspaces_still_fails(self) -> None:
        ok = subprocess.CompletedProcess(["ddtool"], 0)
        ws_fail = discovery.WorkspaceListResult(failed=True, reason="vpn disconnected")
        with mock.patch.object(cli, "_find_ddtool_bin", return_value="/opt/dogbrew/bin/ddtool"):
            with mock.patch.object(cli.subprocess, "run", return_value=ok):
                with mock.patch.object(cli, "list_active_workspaces_result", return_value=ws_fail):
                    with mock.patch("builtins.input", return_value="") as input_mock:
                        self.assertFalse(cli.run_local_ddtool_login())
        input_mock.assert_called_once()

    def test_cmd_pick_runs_ddtool_login_and_reopens_picker(self) -> None:
        auth_line = models.ActionRow(models.ACTION_DDTOOL_LOGIN, "auth needed").to_fzf_line()
        local_line = models.Session(source="local", name="dotfiles").to_fzf_line()
        with mock.patch.object(
            cli, "_pick_once", side_effect=[(0, "", auth_line), (0, "", local_line)]
        ) as pick_mock:
            with mock.patch.object(cli, "run_local_ddtool_login", return_value=True) as login_mock:
                with mock.patch.object(cache, "clear_remote_cache") as clear_mock:
                    with mock.patch.object(cli, "connect_selection") as conn_mock:
                        rc = cli.cmd_pick()
        self.assertEqual(rc, 0)
        self.assertEqual(pick_mock.call_count, 2)
        login_mock.assert_called_once()
        clear_mock.assert_called_once()
        conn_mock.assert_called_once()
        self.assertEqual(conn_mock.call_args[0][0].session_name, "dotfiles")

    def test_cmd_pick_ctrl_o_creates_new_session_or_returns_on_cancel(self) -> None:
        with mock.patch.object(
            cli, "_pick_once", side_effect=[(0, "ctrl-o", ""), (0, "ctrl-o", "")]
        ) as pick_mock:
            with mock.patch.object(
                cli, "_prompt_new_session", side_effect=[False, True]
            ) as prompt_mock:
                rc = cli.cmd_pick()
        self.assertEqual(rc, 0)
        self.assertEqual(pick_mock.call_count, 2)
        self.assertEqual(prompt_mock.call_count, 2)

    def test_parse_expect_output(self) -> None:
        self.assertEqual(cli._parse_expect_output("ctrl-o\n"), ("ctrl-o", ""))
        self.assertEqual(cli._parse_expect_output("\nlocal\tlocal\t\tdotfiles\tdisp\n"), ("", "local\tlocal\t\tdotfiles\tdisp"))


if __name__ == "__main__":
    unittest.main()
