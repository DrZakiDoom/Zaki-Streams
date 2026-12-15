import json
import unittest

from app.events import EventBroker

from .helpers import cleanup_db, make_app, sample_payload


class BrokerTests(unittest.TestCase):
    def test_publish_reaches_all_subscribers(self):
        b = EventBroker()
        q1, q2 = b.subscribe(), b.subscribe()
        b.publish("matches", {"x": 1})
        self.assertEqual(q1.get_nowait()["data"], {"x": 1})
        self.assertEqual(q2.get_nowait()["type"], "matches")
        b.unsubscribe(q1)
        self.assertEqual(b.subscriber_count, 1)

    def test_subscriber_cap(self):
        b = EventBroker(max_subscribers=1)
        self.assertIsNotNone(b.subscribe())
        self.assertIsNone(b.subscribe())

    def test_slow_client_gets_resync(self):
        b = EventBroker(queue_size=2)
        q = b.subscribe()
        for i in range(3):
            b.publish("matches", {"i": i})
        events = [q.get_nowait() for _ in range(q.qsize())]
        self.assertEqual([e["type"] for e in events], ["resync"])

    def test_close_ends_streams(self):
        b = EventBroker()
        q = b.subscribe()
        b.close()
        self.assertIsNone(q.get_nowait())
        self.assertEqual(b.subscriber_count, 0)


class SyncPublishTests(unittest.TestCase):
    def setUp(self):
        self.app, self.path = make_app()
        ext = self.app.extensions["football"]
        self.sync, self.broker = ext["sync"], ext["events"]
        self.q = self.broker.subscribe()

    def tearDown(self):
        cleanup_db(self.path)

    def drain(self):
        out = []
        while not self.q.empty():
            out.append(self.q.get_nowait())
        return out

    def test_first_sync_publishes_new_matches(self):
        self.sync.sync_today()
        [event] = self.drain()
        self.assertEqual(event["type"], "matches")
        self.assertEqual(len(event["data"]["changes"]), 4)
        self.assertTrue(all(c["new"] for c in event["data"]["changes"]))
        self.assertEqual(event["data"]["live_count"], 1)

    def test_unchanged_sync_publishes_nothing(self):
        self.sync.sync_today()
        self.drain()
        self.sync.sync_today()
        self.assertEqual(self.drain(), [])

    def test_goal_and_status_change(self):
        self.sync.sync_today()
        self.drain()
        payload = sample_payload()
        payload["matches"][0]["score"]["fullTime"] = {"home": 2, "away": 0}   # goal
        payload["matches"][1]["status"] = "IN_PLAY"                          # kick-off
        payload["matches"][1]["score"]["fullTime"] = {"home": 0, "away": 0}
        self.sync.client.payload = payload
        self.sync.sync_today()
        [event] = self.drain()
        changes = {c["score"]["home"]: c for c in event["data"]["changes"]}
        goal, kickoff = changes[2], changes[0]
        self.assertTrue(goal["score_changed"])
        self.assertFalse(goal["status_changed"])
        self.assertEqual(kickoff["status"], "LIVE")
        self.assertTrue(kickoff["status_changed"])
        self.assertEqual(event["data"]["live_count"], 2)


class StreamEndpointTests(unittest.TestCase):
    def setUp(self):
        self.app, self.path = make_app()
        self.app.config["SSE_HEARTBEAT_SECONDS"] = 0.05
        self.broker = self.app.extensions["football"]["events"]

    def tearDown(self):
        cleanup_db(self.path)

    def test_streams_hello_then_events(self):
        resp = self.app.test_client().get("/api/live/stream", buffered=False)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.mimetype == "text/event-stream")
        chunks = (c.decode() if isinstance(c, bytes) else c for c in resp.response)
        self.assertEqual(next(chunks), "retry: 5000\n\n")
        self.assertIn("event: hello", next(chunks))
        self.assertEqual(self.broker.subscriber_count, 1)
        self.assertEqual(next(chunks), ": keep-alive\n\n")
        self.broker.publish("matches", {"changes": [{"id": 1}], "live_count": 1})
        msg = next(chunks)
        self.assertIn("event: matches", msg)
        data = json.loads(msg.split("data: ", 1)[1])
        self.assertEqual(data["changes"][0]["id"], 1)
        resp.close()  # client disconnects -> subscriber removed
        self.assertEqual(self.broker.subscriber_count, 0)

    def test_full_returns_503(self):
        self.broker.max_subscribers = 0
        r = self.app.test_client().get("/api/live/stream")
        self.assertEqual(r.status_code, 503)


if __name__ == "__main__":
    unittest.main()
