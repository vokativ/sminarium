"""The DNS part of native/glibc-compat/glibc_compat.c, packet by packet: the file is built for this machine (host cc, the shim as a
--preload library, DNS port set by -DDNS_PORT) and a small C program resolves a name through it while Python UDP sockets on 127.0.0.x
play the DNS servers with crafted datagrams. The shipped build (zig, aarch64, port 53) is the same source.

Not covered, on purpose: the aarch64 build itself and Android's real resolvers (the tablet run, vibe_device_test.py `localhost`/model calls).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import os
import pathlib
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import unittest

LAB = pathlib.Path(__file__).resolve().parents[1]
SOURCE = LAB / "native" / "glibc-compat" / "glibc_compat.c"
DRIVER = r'''
#include <netdb.h>
#include <stdio.h>
#include <stdlib.h>
#include <arpa/inet.h>
#include <sys/socket.h>
int main(int argc, char **argv) {
    struct addrinfo hints = {0}, *res = 0;
    hints.ai_family = atoi(argv[2]);
    hints.ai_socktype = SOCK_STREAM;
    int rc = getaddrinfo(argv[1], "80", &hints, &res);
    if (rc) { printf("ERR %d\n", rc); return 0; }
    for (; res; res = res->ai_next) {
        char text[64];
        void *a = res->ai_family == AF_INET ? (void *)&((struct sockaddr_in *)res->ai_addr)->sin_addr : (void *)&((struct sockaddr_in6 *)res->ai_addr)->sin6_addr;
        printf("%s\n", inet_ntop(res->ai_family, a, text, sizeof text));
    }
    return 0;
}
'''
NAME = "api.example.test"
EAI_NONAME, EAI_AGAIN = -2, -3


def encode(name):
    return b"".join(bytes([len(label)]) + label.encode() for label in name.rstrip(".").split(".")) + b"\0"


def record(owner, rtype, rdata, rclass=1):
    return encode(owner) + struct.pack(">HHIH", rtype, rclass, 60, len(rdata)) + rdata


def reply(query, rcode=0, answers=(), flags=0x8180, question=None, ident=None):
    """A response to `query`: its question (or `question` = (name, type, class)) and the given answer records (bytes)."""
    header = query[:2] if ident is None else struct.pack(">H", ident)
    section = query[12:] if question is None else encode(question[0]) + struct.pack(">HH", question[1], question[2])
    return header + struct.pack(">HHHHH", flags | rcode, 1, len(answers), 0, 0) + section + b"".join(answers)


def qtype(query):
    return struct.unpack(">H", query[-4:-2])[0]


class Server:
    """A UDP socket on ip:port that hands each datagram to `act(query, send)`; send(data, source_ip=None) answers it."""

    def __init__(self, ip, port, act):
        self.ip, self.act, self.queries = ip, act, 0
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((ip, port))
        self.socket.settimeout(0.1)
        self.stop = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.stop:
            try:
                query, peer = self.socket.recvfrom(1500)
            except socket.timeout:
                continue
            except OSError:
                return
            self.queries += 1

            def send(data, source=None, peer=peer):
                if source is None:
                    self.socket.sendto(data, peer)
                else:
                    other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    other.bind((source, self.socket.getsockname()[1]))
                    other.sendto(data, peer)
                    other.close()
            self.act(query, send)

    def close(self):
        self.stop = True
        self.thread.join()
        self.socket.close()


@unittest.skipUnless(shutil.which("cc"), "no host C compiler")
class DnsShim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        directory = pathlib.Path(cls.tmp.name)
        # a free UDP port that is also free on 127.0.0.2 (the second server)
        for _ in range(50):
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            other = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                other.bind(("127.0.0.2", port))
                break
            except OSError:
                continue
            finally:
                probe.close()
                other.close()
        cls.port = port
        cls.shim = directory / "shim.so"
        (directory / "driver.c").write_text(DRIVER)
        subprocess.run(["cc", "-shared", "-fPIC", "-nostdlib", "-O2", f"-DDNS_PORT={port}", "-o", cls.shim, SOURCE], check=True)
        cls.driver = directory / "driver"
        subprocess.run(["cc", "-O1", "-o", cls.driver, directory / "driver.c"], check=True)

    def setUp(self):
        self.servers = []
        self.addCleanup(lambda: [s.close() for s in self.servers])

    def serve(self, ip, act):
        server = Server(ip, self.port, act)
        self.servers.append(server)
        return server

    def resolve(self, *ips, family=2, name=NAME):
        env = {"PATH": os.environ["PATH"], "LD_PRELOAD": str(self.shim), "AUTHLAB_DNS": ",".join(ips)}
        done = subprocess.run([str(self.driver), name, str(family)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.split()

    @staticmethod
    def a(address, owner=NAME):
        return record(owner, 1, socket.inet_aton(address))

    def healthy(self, address="10.0.0.7", owner=NAME):
        return lambda query, send: send(reply(query, answers=[self.a(address, owner)]))

    def test_an_answer_gives_its_address(self):
        self.serve("127.0.0.1", self.healthy())
        self.assertEqual(self.resolve("127.0.0.1"), ["10.0.0.7"])

    def test_servfail_refused_and_truncation_go_on_to_the_healthy_second_server(self):
        for label, bad in (("servfail", lambda q, send: send(reply(q, rcode=2))), ("refused", lambda q, send: send(reply(q, rcode=5))),
                           ("truncated", lambda q, send: send(reply(q, flags=0x8380, answers=[self.a("6.6.6.6")])))):
            with self.subTest(label):
                first, second = self.serve("127.0.0.1", bad), self.serve("127.0.0.2", self.healthy())
                self.assertEqual(self.resolve("127.0.0.1", "127.0.0.2"), ["10.0.0.7"])
                self.assertEqual((first.queries, second.queries), (1, 1))
                for server in (first, second):
                    server.close()
                    self.servers.remove(server)

    def test_a_damaged_answer_goes_on_to_the_second_server(self):
        damaged = lambda q, send: send(reply(q, answers=[record(NAME, 1, b"\1\2\3\4")])[:-3])   # the last record is cut short
        self.serve("127.0.0.1", damaged)
        self.serve("127.0.0.2", self.healthy())
        self.assertEqual(self.resolve("127.0.0.1", "127.0.0.2"), ["10.0.0.7"])

    def test_nxdomain_is_final_and_the_second_server_is_not_asked(self):
        first = self.serve("127.0.0.1", lambda q, send: send(reply(q, rcode=3)))
        second = self.serve("127.0.0.2", self.healthy())
        self.assertEqual(self.resolve("127.0.0.1", "127.0.0.2"), ["ERR", str(EAI_NONAME)])
        self.assertEqual((first.queries, second.queries), (1, 0))

    def test_every_server_failing_is_a_temporary_failure_not_a_missing_name(self):
        self.serve("127.0.0.1", lambda q, send: send(reply(q, rcode=2)))
        self.serve("127.0.0.2", lambda q, send: send(reply(q, rcode=5)))
        self.assertEqual(self.resolve("127.0.0.1", "127.0.0.2"), ["ERR", str(EAI_AGAIN)])

    def test_records_for_another_name_or_type_are_not_the_answer(self):
        for label, answers in (("another owner", [self.a("6.6.6.6", "other.example.test")]),
                               ("another type", [record(NAME, 28, bytes(15) + b"\1")]),
                               ("another class", [record(NAME, 1, socket.inet_aton("6.6.6.6"), rclass=3)])):
            with self.subTest(label):
                server = self.serve("127.0.0.1", lambda q, send, answers=answers: send(reply(q, answers=answers)))
                self.assertEqual(self.resolve("127.0.0.1"), ["ERR", str(EAI_NONAME)])
                server.close()
                self.servers.remove(server)

    def test_a_cname_chain_of_the_name_is_followed(self):
        chain = [record(NAME, 5, encode("target.example.test")), self.a("10.0.0.9", "target.example.test"), self.a("6.6.6.6", "other.example.test")]
        self.serve("127.0.0.1", lambda q, send: send(reply(q, answers=chain)))
        self.assertEqual(self.resolve("127.0.0.1"), ["10.0.0.9"])

    def test_the_name_is_matched_without_regard_to_case(self):
        self.serve("127.0.0.1", lambda q, send: send(reply(q, answers=[self.a("10.0.0.7", NAME.upper())], question=(NAME.upper(), 1, 1))))
        self.assertEqual(self.resolve("127.0.0.1"), ["10.0.0.7"])

    def test_datagrams_that_are_not_this_answer_are_ignored_and_the_real_one_is_used(self):
        bad = {
            "another question name": lambda q, send: send(reply(q, answers=[self.a("6.6.6.6", "other.example.test")], question=("other.example.test", 1, 1))),
            "another question type": lambda q, send: send(reply(q, answers=[self.a("6.6.6.6")], question=(NAME, 28, 1))),
            "another id": lambda q, send: send(reply(q, answers=[self.a("6.6.6.6")], ident=(q[0] << 8 | q[1]) ^ 0xffff)),
            "not a response (QR clear)": lambda q, send: send(reply(q, answers=[self.a("6.6.6.6")], flags=0x0100)),
            "another opcode": lambda q, send: send(reply(q, answers=[self.a("6.6.6.6")], flags=0x9180)),
            "from another source": lambda q, send: send(reply(q, answers=[self.a("6.6.6.6")]), source="127.0.0.9"),
        }
        for label, junk in bad.items():
            with self.subTest(label):
                server = self.serve("127.0.0.1", lambda q, send, junk=junk: (junk(q, send), send(reply(q, answers=[self.a("10.0.0.7")]))))
                self.assertEqual(self.resolve("127.0.0.1"), ["10.0.0.7"])
                server.close()
                self.servers.remove(server)

    def test_an_unrelated_datagram_alone_is_never_accepted(self):
        self.serve("127.0.0.1", lambda q, send: send(reply(q, answers=[self.a("6.6.6.6")], question=("other.example.test", 1, 1))))
        self.assertEqual(self.resolve("127.0.0.1"), ["ERR", str(EAI_AGAIN)])

    def test_both_families_give_their_addresses_and_a_failing_second_family_keeps_the_first(self):
        def act(query, send):
            if qtype(query) == 1:
                send(reply(query, answers=[self.a("10.0.0.7")]))
            else:
                send(reply(query, rcode=2))
        self.serve("127.0.0.1", act)
        self.assertEqual(self.resolve("127.0.0.1", family=0), ["10.0.0.7"])


if __name__ == "__main__":
    unittest.main()
