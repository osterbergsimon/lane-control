#!/usr/bin/env python3
"""lane-control's edge (CTR-1, docs/containers.md): the one way out of a project container, and the desktop's way in.

It runs alone in the edge container, the only one on both the internal network (the project containers, which have no
route out) and `lc-box-out`, its own routed network whose DNS is its only resolver. It does two things and nothing
else:

- an HTTPS proxy (CONNECT only; plain http is off, CTR-1 r1 M2: a plain request names its site again in its Host
  header and can carry more requests after it, which a proxy deciding on the URL does not see) on its address on each
  box's own internal network, that lets a tunnel through only when its host name is allowed by the sandbox policy's
  domain lists (the same lists srt uses,
  `lane-control sandbox allow|deny`): deny beats allow, `*.d` takes the subdomains of d (not d), a denied d takes its
  subdomains with it. A literal IP address is never allowed. An allowed name is resolved once here, every address that
  is not global (private ranges, loopback, link-local, cloud metadata, 100.64/10) is dropped, and the first one left is
  the one dialed: no second lookup. Port 443 only.
- a plain TCP forward per project, from a port Podman publishes on the host's 127.0.0.1 to that project's Orca server,
  so the desktop's Orca can reach it (the project containers publish nothing themselves). A connection from a box's
  address (`refuse_from`) gets REFUSED and is closed: a box never reaches another box through the edge (CTR-1 r1
  M7). Let through from there: the edge's own address (rootless Podman's port forward, rootlessport, dials the
  container's own address from inside its network namespace: the owner's run r5 saw the desktop come from 10.90.0.2,
  the edge's address on the first box network) and the networks' gateways in `let_from` (r2 M3); no box has either.

Every decision is one line on stderr (`podman logs lc-box-edge`): `allow|deny <host>:<port> (<why>)`, and for a
forward `allow|deny forward <port> from <source> (<why>)`. The config is one
JSON object in LC_EDGE: {"listen": ["<ip>", ...], "port": 3128, "allow": [...], "deny": [...], "forwards": [[<port>,
"<ip>", <port>], ...], "refuse_from": ["<cidr>", ...], "let_from": ["<ip>", ...]}. Standard library only; python3 -I.
It runs as pid 1 of its container, where a signal with no handler is ignored: SIGTERM and SIGINT end it (lc-fwgx), so
`podman stop` takes it at once instead of waiting for its timeout."""
import asyncio
import ipaddress
import json
import os
import re
import signal
import socket
import sys

HEAD_MAX = 64 * 1024
HEAD_TIMEOUT = 30
NAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


def log(line: str) -> None:
    """One line on stderr, printable ASCII only (r2 m2: a request's own bytes, an escape sequence among them, never
    reach `podman logs` as they came)."""
    print("".join(c if " " <= c <= "~" else "?" for c in str(line)), file=sys.stderr, flush=True)


def norm(host: str) -> str:
    return host.strip().lower().rstrip(".")


def literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def decide(host: str, allow: list, deny: list) -> "tuple[bool, str]":
    """(allowed, why) for a host name, by name only (the address is checked after the lookup)."""
    h = norm(host)
    if literal(h):
        return False, "an IP address, not a name"
    if not NAME.match(h):
        return False, "not a host name"
    for d in deny:
        d = norm(d)[2:] if norm(d).startswith("*.") else norm(d)
        if h == d or h.endswith("." + d):
            return False, f"denied ({d})"
    for a in allow:
        a = norm(a)
        if a.startswith("*.") and h.endswith(a[1:]) and h != a[2:]:
            return True, f"allowed ({a})"
        if h == a:
            return True, "allowed"
    return False, "not on the allow list"


def global_only(infos: list) -> list:
    """The addresses of a getaddrinfo answer that are global (no private, loopback, link-local, metadata or shared
    range), in order, without repeats."""
    out = []
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            continue
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if ip.is_global and not ip.is_multicast and addr not in out:
            out.append(addr)
    return out


async def pipe(reader, writer) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


async def splice(a_reader, a_writer, b_reader, b_writer) -> None:
    await asyncio.gather(pipe(a_reader, b_writer), pipe(b_reader, a_writer))


def refuse(writer, code: int, why: str) -> None:
    body = f"lane-control edge: {why}\n".encode()
    writer.write(f"HTTP/1.1 {code} {'Forbidden' if code == 403 else 'Bad Request'}\r\nContent-Type: text/plain\r\n"
                 f"X-Proxy-Error: blocked-by-lane-control-edge\r\nContent-Length: {len(body)}\r\nConnection: close\r\n"
                 "\r\n".encode() + body)


class Proxy:
    def __init__(self, conf: dict):
        self.allow = [str(x) for x in conf.get("allow") or []]
        self.deny = [str(x) for x in conf.get("deny") or []]

    async def dial(self, host: str, port: int):
        """(reader, writer) to the first global address of host, or raise PermissionError with why."""
        ok, why = decide(host, self.allow, self.deny)
        if not ok:
            raise PermissionError(why)
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(norm(host), port, type=socket.SOCK_STREAM)
        except OSError:
            raise PermissionError("does not resolve") from None
        addrs = global_only(infos)
        if not addrs:
            raise PermissionError("resolves only to addresses that are not global")
        return await asyncio.wait_for(asyncio.open_connection(addrs[0], port), 30)

    async def handle(self, reader, writer) -> None:
        peer = writer.get_extra_info("peername")
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            refuse(writer, 400, "not an HTTP request")
            writer.close()
            return
        method, target, version = parts
        if method.upper() != "CONNECT":  # r1 M2: plain http is off; https goes by CONNECT, one site per tunnel
            log(f"deny {method[:16]} {target[:80]} (plain http is off) from {peer}")
            refuse(writer, 403, "plain http is off: https only (CONNECT)")
            writer.close()
            return
        host, _, port = target.rpartition(":")
        want = 443
        if not (port.isascii() and port.isdigit()) or int(port) != want:  # n1: "44²" is a digit to isdigit
            log(f"deny {host}:{port} (port {port}; only {want}) from {peer}")
            refuse(writer, 403, f"port {port} is not allowed")
            writer.close()
            return
        try:
            up_reader, up_writer = await self.dial(host, int(port))
        except PermissionError as e:
            log(f"deny {norm(host)}:{port} ({e}) from {peer}")
            refuse(writer, 403, f"{norm(host)}: {e}")
            writer.close()
            return
        except (OSError, asyncio.TimeoutError) as e:
            log(f"fail {norm(host)}:{port} ({type(e).__name__}) from {peer}")
            refuse(writer, 403, f"{norm(host)}: cannot connect")
            writer.close()
            return
        log(f"allow {norm(host)}:{port} from {peer}")
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        await splice(reader, writer, up_reader, up_writer)


REFUSED = b"lane-control edge: forward refused (a box)\n"  # box-container's check reads it (r2 M2)


def classify(peer, nets: list, let: "list | tuple" = (), own=None) -> "tuple[bool, str]":
    """(a box, why) for a forward's caller: a source address in one of the boxes' networks is a box (one that cannot
    be read is refused too), but for two the desktop's way comes from, which no box has:
    - the edge's own address, the one the connection came in on (own: its sockname). rootless Podman's port forward
      (rootlessport) dials the container's own address from inside its network namespace, so the desktop arrives
      from the edge itself (CTR-1 r5: 10.90.0.2). Only the edge's own namespace can send from it: a box has another
      address and no capability to take one, and Linux drops a packet from outside with a local source. The proxy
      never dials a private address, so a box cannot make the edge call its own forward either.
    - a gateway in let (r2 M3): the host's side of a network, which no box has."""
    try:
        ip = ipaddress.ip_address(str((peer or ("",))[0]).split("%")[0])
    except ValueError:
        return True, "a source that cannot be read"
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    try:
        me = ipaddress.ip_address(str((own or ("",))[0]).split("%")[0])
        me = getattr(me, "ipv4_mapped", None) or me
    except ValueError:
        me = None
    if me is not None and ip == me:
        return False, "the edge's own address: Podman's port forward"
    if any(ip == ipaddress.ip_address(g) for g in let):
        return False, "a network's gateway"
    box = next((n for n in nets if n.version == ip.version and ip in n), None)
    return (True, f"a box: in {box}") if box else (False, "not in a box network")


def from_box(peer, nets: list, let: "list | tuple" = (), own=None) -> bool:
    """Whether a forward's caller is taken for a box (classify)."""
    return classify(peer, nets, let, own)[0]


async def forward(port: int, ip: str, to: int, refuse_from: list = (), let_from: list = ()) -> None:
    nets = [ipaddress.ip_network(n) for n in refuse_from]

    async def one(reader, writer):
        peer = writer.get_extra_info("peername")
        box, why = classify(peer, nets, let_from, writer.get_extra_info("sockname"))
        if box:  # r1 M7: the desktop's way in, never a box's way to another box
            log(f"deny forward {port} from {peer} ({why})")
            try:
                writer.write(REFUSED)  # the accept is done; this says it was the edge that refused (r2 M2)
                await writer.drain()
            except (ConnectionError, OSError):
                pass
            writer.close()
            return
        log(f"allow forward {port} from {peer} ({why})")
        try:
            up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(ip, to), 15)
        except (OSError, asyncio.TimeoutError) as e:
            log(f"fail forward {port} -> {ip}:{to} ({type(e).__name__})")
            writer.close()
            return
        await splice(reader, writer, up_reader, up_writer)
    await asyncio.start_server(one, "0.0.0.0", port)
    log(f"forward 0.0.0.0:{port} -> {ip}:{to}")


async def main() -> int:
    try:
        conf = json.loads(os.environ.get("LC_EDGE") or "")
    except ValueError:
        log("lane-control edge: LC_EDGE is not JSON")
        return 2
    proxy = Proxy(conf)
    listen = conf.get("listen") or []
    listen = [listen] if isinstance(listen, str) else list(listen)
    if not listen:
        log("lane-control edge: no address to listen on")
        return 2
    port = int(conf.get("port") or 3128)
    server = await asyncio.start_server(proxy.handle, listen, port, limit=HEAD_MAX)
    log(f"proxy {', '.join(listen)} :{port}: {len(proxy.allow)} allowed, {len(proxy.deny)} denied")
    for fport, ip, to in conf.get("forwards") or []:
        await forward(int(fport), str(ip), int(to), conf.get("refuse_from") or [], conf.get("let_from") or [])
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):  # lc-fwgx: pid 1 ignores a signal it has no handler for
        loop.add_signal_handler(sig, stop.set)
    async with server:
        await stop.wait()
    log("lane-control edge: stopped by a signal")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)
