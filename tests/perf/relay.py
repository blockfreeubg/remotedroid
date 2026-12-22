"""Userspace UDP relay that emulates a bandwidth-limited path between two WebRTC peers (no root needed).

bench.py rewrites the ICE candidates so that each peer sees exactly one remote candidate: a port of this relay.

    sender  --(port A)-->  relay  --(port B)-->  receiver      "forward" direction (media): rate limited
    sender  <--(port A)--  relay  <--(port B)--  receiver      "reverse" direction (RTCP feedback)

Each direction is a FIFO link: serialization at `kbps` (IP+UDP overhead of 28 bytes counted), a drop-tail queue
that holds at most `queue_ms` of data, then `delay_ms` of fixed propagation delay. Optional random loss.
Standard library only; runs its own asyncio loop in a daemon thread.
"""
import asyncio
import random
import threading


class _Link:
    def __init__(self, loop, kbps, delay_ms, queue_ms, loss, seed, stalls=()):
        self.loop = loop
        self.rate = (kbps * 1000.0 / 8.0) if kbps else None  # bytes per second
        self.delay = delay_ms / 1000.0
        self.qmax = queue_ms / 1000.0
        self.loss = loss
        self.rng = random.Random(seed)
        self.busy_until = 0.0
        self.sent = self.dropped = self.lost = self.bytes = 0
        self.max_queue = 0.0
        # (every_s, min_ms, max_ms): about that often the link delivers nothing for a moment, then its queue in order
        self.stalls = [[loop.time() + self.rng.expovariate(1.0 / s[0]), s] for s in stalls]
        self.stalled_until = self.last_at = 0.0

    def _stall(self, now):
        for st in self.stalls:
            every, lo, hi = st[1]
            while st[0] <= now:
                self.stalled_until = max(self.stalled_until, st[0] + self.rng.uniform(lo, hi) / 1000.0)
                st[0] += self.rng.expovariate(1.0 / every)

    def push(self, data, deliver):
        now = self.loop.time()
        self._stall(now)
        if self.loss and self.rng.random() < self.loss:
            self.lost += 1
            return
        if self.rate:
            start = max(now, self.busy_until)
            queued = start - now
            if queued > self.qmax:
                self.dropped += 1
                return
            self.max_queue = max(self.max_queue, queued)
            self.busy_until = start + (len(data) + 28) / self.rate
            at = self.busy_until + self.delay
        else:
            at = now + self.delay
        if self.stalls:
            at = self.last_at = max(at, self.stalled_until + self.delay, self.last_at)
        self.sent += 1
        self.bytes += len(data)
        if at <= now:
            deliver(data)
        else:
            self.loop.call_at(at, deliver, data)

    def snapshot(self):
        return {"sent": self.sent, "dropped": self.dropped, "lost": self.lost, "bytes": self.bytes,
                "max_queue_ms": round(self.max_queue * 1000, 1)}


class _Side(asyncio.DatagramProtocol):
    def __init__(self, relay, name):
        self.relay = relay
        self.name = name
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.relay._received(self.name, data, addr)


class Relay:
    """Relay(ip, fwd_kbps, rev_kbps=None, delay_ms=2, queue_ms=100, loss=0.0, stalls=()).

    start(sender_default, receiver_default) -> (port_a, port_b): tell the SENDER that the receiver is at
    (ip, port_a) and the RECEIVER that the sender is at (ip, port_b). The *_default addresses (ip, port) are
    the peers' own host candidates, used until a peer's real source address has been seen.
    """

    def __init__(self, ip, fwd_kbps=None, rev_kbps=None, delay_ms=2.0, queue_ms=100.0, loss=0.0, seed=1,
                 stalls=()):
        self.ip = ip
        self.params = dict(fwd_kbps=fwd_kbps, rev_kbps=rev_kbps, delay_ms=delay_ms, queue_ms=queue_ms, loss=loss,
                           stalls=stalls)
        self.seed = seed
        self.loop = None
        self.thread = None
        self.sender_addr = None
        self.receiver_addr = None
        self.a = self.b = None
        self.fwd = self.rev = None

    def start(self, sender_default, receiver_default):
        self.sender_addr = tuple(sender_default)
        self.receiver_addr = tuple(receiver_default)
        ready = threading.Event()
        box = {}

        def run():
            loop = asyncio.new_event_loop()
            self.loop = loop
            asyncio.set_event_loop(loop)
            p = self.params
            self.fwd = _Link(loop, p["fwd_kbps"], p["delay_ms"], p["queue_ms"], p["loss"], self.seed, p["stalls"])
            self.rev = _Link(loop, p["rev_kbps"], p["delay_ms"], p["queue_ms"], p["loss"], self.seed + 1, p["stalls"])

            async def setup():
                ta, _ = await loop.create_datagram_endpoint(lambda: _Side(self, "a"), local_addr=(self.ip, 0))
                tb, _ = await loop.create_datagram_endpoint(lambda: _Side(self, "b"), local_addr=(self.ip, 0))
                self.a, self.b = ta, tb
                box["ports"] = (ta.get_extra_info("sockname")[1], tb.get_extra_info("sockname")[1])

            loop.run_until_complete(setup())
            ready.set()
            loop.run_forever()
            self.a.close()
            self.b.close()
            loop.run_until_complete(asyncio.sleep(0))
            loop.close()

        self.thread = threading.Thread(target=run, name="udp-relay", daemon=True)
        self.thread.start()
        if not ready.wait(5):
            raise RuntimeError("relay did not start")
        return box["ports"]

    def _received(self, side, data, addr):
        if side == "a":  # from the sender -> receiver (forward, rate limited)
            self.sender_addr = addr
            self.fwd.push(data, lambda d: self._send(self.b, d, self.receiver_addr))
        else:  # from the receiver -> sender (reverse)
            self.receiver_addr = addr
            self.rev.push(data, lambda d: self._send(self.a, d, self.sender_addr))

    @staticmethod
    def _send(transport, data, addr):
        # Deliveries scheduled by _Link.push (call_at) can come due while stop() closes the sockets; sending on a
        # closed transport raises inside asyncio ("Fatal write error on datagram transport"). Drop them instead.
        if transport is None or transport.is_closing():
            return
        transport.sendto(data, addr)

    def stats(self):
        return {"fwd": self.fwd.snapshot() if self.fwd else None, "rev": self.rev.snapshot() if self.rev else None,
                "params": self.params}

    def stop(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self.thread:
            self.thread.join(5)
