"""Passive procfs and CLI regressions; no real processes, network or stand."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import urllib.error

from deploy.clinical import boot


TOKEN = "synthetic_not_a_real_token"
HEADER = "sl local_address rem_address st tx rx tr tm retr inode\n"


def ipv4(host):
    return f"{int.from_bytes(socket.inet_aton(host), sys.byteorder):08X}"


def row(address, inode=1234, port=18025, state="0A"):
    return f"0: {address}:{port:04X} remote {state} a b c d e {inode}\n"


class Fixture(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        root = Path(area.name)
        self.site = root/"site"
        self.site.mkdir()
        self.proc_root = root/"proc"
        self.proc = self.proc_root/"1234"
        for directory in ("fd", "net", "ns"):
            (self.proc/directory).mkdir(parents=True)
        (self.proc/"cwd").symlink_to(self.site)
        (self.proc/"cmdline").write_bytes(b"python\0" + str(self.site/"scripts/run_stand.py").encode() + b"\0")
        (self.site/"physical.pid").write_text("1234")
        (self.proc/"ns/net").touch()
        self.self_net = self.proc_root/"self/ns/net"
        self.self_net.parent.mkdir(parents=True)
        self.self_net.symlink_to(self.proc/"ns/net")
        self.start_time(234567)
        self.rebind_fd(1234)
        self.rows(row(ipv4("127.0.0.1")))
        for scope in (patch.object(boot,"ROOT",self.site),patch.object(boot,"profile",lambda: {"STAND_ACCESS_TOKEN":TOKEN})):
            scope.start()
            self.addCleanup(scope.stop)

    def start_time(self, ticks):
        (self.proc/"stat").write_text("1234 (test ) name) S " + "0 "*18 + str(ticks) + " 0\n")

    def rebind_fd(self, inode):
        fd = self.proc/"fd/7"
        fd.unlink(missing_ok=True)
        fd.symlink_to(f"socket:[{inode}]")

    def rows(self, ip4="", ip6=""):
        (self.proc/"net/tcp").write_text(HEADER+ip4)
        (self.proc/"net/tcp6").write_text(HEADER+ip6)

    def replace_namespace(self, both):
        new = self.site/"new-synthetic-ns"
        new.touch()
        (self.proc/"ns/net").unlink()
        (self.proc/"ns/net").symlink_to(new)
        if not both:
            old = self.site/"mismatched-synthetic-ns"
            old.touch()
            self.self_net.unlink()
            self.self_net.symlink_to(old)

    def verify(self, change=None, reader=True):
        owner = boot._story_owner_id
        hits = self.hits = []

        class Client:
            def open(inner, req, *, timeout):
                hits.append(req.selector)
                if change:
                    change(len(hits))
                payload = (dict(venue_context="clinical", hardware_mode="physical",
                                physical_hardware_ready=True, status="ready",
                                identity={"reader_ready": True})
                           if req.selector == "/stand/health" else
                           dict(ready=True, software_runtime_usable=True, reader_ready=reader))
                result = io.BytesIO(json.dumps(payload).encode())
                result.status = 200
                return result

        with (patch.object(boot, "_story_owner_id", lambda: owner(self.proc_root)),
              patch.object(boot.urllib.request, "build_opener", return_value=Client()),
              redirect_stdout(io.StringIO()) as output):
            code = boot.verify(boot.profile())
        self.assertEqual(code, 0)
        return json.loads(output.getvalue())

    def test_regular_verify_requires_the_actual_loopback_listener_before_http(self):
        self.rows(row(ipv4("192.0.2.7")) + row(ipv4("127.0.0.1"), inode=9999))
        with self.assertRaisesRegex(RuntimeError, "clinical_listener_not_proven"):
            self.verify()
        self.assertEqual(self.hits, [])

    def test_regular_verify_rechecks_process_and_socket_after_each_response(self):
        def swap_socket():
            self.rebind_fd(5678)
            self.rows(row(ipv4("127.0.0.1"), inode=5678))
        for swap in (lambda: self.start_time(234568), swap_socket):
            for step in (1, 2):
                self.start_time(234567)
                self.rebind_fd(1234)
                self.rows(row(ipv4("127.0.0.1")))
                with self.assertRaisesRegex(RuntimeError, "owner_changed"):
                    self.verify(lambda i: swap() if i == step else None)
                self.assertEqual(len(self.hits), step)

    def test_regular_verify_does_not_carry_old_reader_status_into_guest_readiness(self):
        self.assertTrue(self.verify()["reader"])
        for reader in (False, None, "false"):
            result = self.verify(reader=reader)
            self.assertTrue(result["usable"])
            self.assertFalse(result["reader"])

    def call(self, expected, *, tries=1, change=None, previous=None, error=None):
        owner = boot._story_owner_id
        hits = []
        problem = "intentional private shadow output must never be printed"
        payload = {"health":{"venue_context":"clinical","hardware_mode":"physical"},
                   "feature_readiness":{"own_story_6":{"state":"ready","receipt":"loaded","ready":True}},
                   "ignored":problem}

        class Response(io.BytesIO):
            status = 200
            headers = {"Cache-Control":"no-store"}

        class Client:
            def open(inner, req, *, timeout):
                self.assertEqual(req.full_url,"http://127.0.0.1:18025/stand/diagnostics")
                self.assertEqual(req.get_header("X-stand-token"),TOKEN)
                self.assertEqual(timeout,8)  # urllib I/O timeout, not end-to-end timer.
                hits.append(req.selector)
                if change:
                    change()
                if error:
                    raise urllib.error.HTTPError(req.full_url,error,problem,{},io.BytesIO(problem.encode()))
                return Response(json.dumps(payload).encode())

        def builder(proxy, redirects):
            self.assertEqual(proxy.proxies,{})
            self.assertIsNone(redirects.redirect_request(None,None,None,None,None,None))
            return Client()

        def never_socket(*args, **kwargs):
            raise AssertionError("fixture must never connect")

        with (patch.object(boot,"_story_owner_id",lambda:owner(self.proc_root)),
              patch.object(boot.urllib.request,"build_opener",builder),
              patch.object(socket,"create_connection",never_socket),
              patch.object(sys,"argv",["boot.py","verify-story"] if previous is None else
                           ["boot.py","verify-story","--previous-pid",str(previous)]),
              redirect_stdout(sink:=io.StringIO())):
            ready = expected=="runtime_ready_revision_unverified"
            code = boot.main()
        self.assertEqual(code,0 if ready else 3)
        self.assertEqual(hits,["/stand/diagnostics"]*tries)
        self.assertEqual(json.loads(sink.getvalue()),dict(story_postboot=expected,ready=ready,
            source_revision_verified=False,receipt_rotation_verified=False))
        self.assertNotIn(problem,sink.getvalue())
        self.assertNotIn(TOKEN,sink.getvalue())

    def test_healthy_explicit_loopback(self):
        self.call("runtime_ready_revision_unverified")

    def test_healthy_unambiguous_wildcard(self):
        self.rows(row(ipv4("0.0.0.0")))
        self.call("runtime_ready_revision_unverified")

    def test_unrelated_same_port_ipv4_does_not_prevent_true_loopback(self):
        self.rows(row(ipv4("127.0.0.1"))+row(ipv4("192.0.2.7"),4321))
        self.call("runtime_ready_revision_unverified")

    def test_non_listening_rows_and_unrelated_ipv6_port_do_not_interfere(self):
        self.rows(row(ipv4("127.0.0.1"))+row(ipv4("0.0.0.0"),4321,state="01"),
                  row("0"*32,4321,port=19025))
        self.call("runtime_ready_revision_unverified")

    def test_private_ipv4_only_is_not_the_loopback_listener(self):
        self.rows(row(ipv4("192.0.2.7")))
        self.call("clinical_listener_not_proven",tries=0)

    def test_wrong_ipv4_loopback_host_is_not_target(self):
        self.rows(row(ipv4("127.0.0.2")))
        self.call("clinical_listener_not_proven",tries=0)

    def test_non_loopback_owned_and_loopback_foreign(self):
        self.rows(row(ipv4("192.0.2.7"))+row(ipv4("127.0.0.1"),4321))
        self.call("clinical_listener_not_proven",tries=0)

    def test_owned_wildcard_and_specific_compete(self):
        self.rows(row(ipv4("0.0.0.0"))+row(ipv4("127.0.0.1"),4321))
        self.call("clinical_listener_not_proven",tries=0)

    def test_multiple_matching_ipv4_sockets_compete(self):
        self.rows(row(ipv4("127.0.0.1"))+row(ipv4("127.0.0.1"),4321))
        self.call("clinical_listener_not_proven",tries=0)

    def test_matching_inode_belongs_to_another_process(self):
        self.rebind_fd(4321)
        self.call("clinical_listener_not_proven",tries=0)

    def test_ipv6_wildcard_same_port_is_ambiguous(self):
        self.rows(row(ipv4("127.0.0.1")),row("0"*32,4321))
        self.call("clinical_listener_not_proven",tries=0)

    def test_same_port_ipv6_even_if_only_explicit_v6_fails_closed(self):
        self.rows(row(ipv4("127.0.0.1")),row("0"*24+"01000000",4321))
        self.call("clinical_listener_not_proven",tries=0)

    def test_missing_ipv6_table_never_guesses(self):
        (self.proc/"net/tcp6").unlink()
        self.call("clinical_listener_not_proven",tries=0)

    def test_different_network_namespace_never_contacts_diagnostics(self):
        self.replace_namespace(both=False)
        self.call("clinical_listener_not_proven",tries=0)

    def test_same_pid_new_start_ticks_rejects_result(self):
        self.call("owner_changed",change=lambda:self.start_time(234568))

    def test_same_pid_same_scope_new_inbound_socket_rejects_result(self):
        def replace():
            self.rows(row(ipv4("127.0.0.1"),5678))
            self.rebind_fd(5678)
        self.call("owner_changed",change=replace)

    def test_same_pid_same_inode_address_change_rejects_result(self):
        self.call("owner_changed",change=lambda:self.rows(row(ipv4("0.0.0.0"))))

    def test_second_namespace_and_identical_listener_rejects_result(self):
        self.call("owner_changed",change=lambda:self.replace_namespace(both=True))

    def test_second_foreign_listener_rejects_result(self):
        self.call("owner_changed",change=lambda:self.rows(row(ipv4("192.0.2.7"))+row(ipv4("127.0.0.1"),4321)))

    def test_second_ambiguous_listener_rejects_result(self):
        self.call("owner_changed",change=lambda:self.rows(row(ipv4("127.0.0.1")),row("0"*32,4321)))

    def test_auth_mismatch_with_correct_owner_is_sanitized(self):
        self.call("stand_auth_mismatch",error=401)

    def test_previous_owner_still_running_never_contacts_diagnostics(self):
        self.call("previous_owner_still_running",tries=0,previous=1234)


if __name__=="__main__":
    unittest.main()
