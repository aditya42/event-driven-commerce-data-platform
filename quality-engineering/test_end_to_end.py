"""Run only against an isolated Docker Compose stack."""
import json
import os
import subprocess
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
import psycopg
import requests
from confluent_kafka import Consumer, Producer

DSN = os.getenv("QE_DSN", "postgresql://commerce:commerce@localhost:5432/commerce")
TOPIC = "commerce.order.v1"


def eventually(check, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(1)
    raise AssertionError("Timed out waiting for expected asynchronous state")


def query(sql, params=()):
    with psycopg.connect(DSN) as conn:
        return conn.execute(sql, params).fetchall()


class CommerceQuality(unittest.TestCase):
    def setUp(self):
        self.producer = Producer({"bootstrap.servers": "localhost:29092"})
        self.consumer = Consumer({"bootstrap.servers": "localhost:29092",
                                  "group.id": f"qe-{uuid.uuid4()}",
                                  "auto.offset.reset": "earliest",
                                  "enable.auto.commit": False})
        self.consumer.subscribe([TOPIC])
        self.addCleanup(self.consumer.close)

    def publish(self, key, payload):
        errors = []
        self.producer.produce(TOPIC, key=key, value=json.dumps(payload),
                              on_delivery=lambda err, msg: errors.append(err) if err else None)
        self.assertEqual(self.producer.flush(15), 0)
        self.assertEqual(errors, [])

    def consume_order(self, key):
        def get():
            msg = self.consumer.poll(1)
            if msg is not None and not msg.error() and msg.key() == key.encode():
                self.assertEqual(msg.topic(), TOPIC)
                return json.loads(msg.value())
            return None
        return eventually(get)

    def create_order(self):
        response = requests.post("http://localhost:8080/api/v1/orders", json={
            "customerId": "qe-customer", "currency": "USD",
            "items": [{"productId": "qe-product", "quantity": 2, "unitPrice": 12.35}]
        }, timeout=10)
        self.assertEqual(response.status_code, 201, response.text)
        order = response.json()
        self.assertEqual(Decimal(str(order["totalAmount"])), Decimal("24.70"))
        key = order["orderId"]
        self.assertEqual(query("SELECT customer_id,currency,total_amount FROM orders WHERE order_id=%s", (key,)),
                         [("qe-customer", "USD", Decimal("24.70"))])
        self.assertEqual(query("SELECT product_id,quantity,unit_price FROM order_items WHERE order_id=%s", (key,)),
                         [("qe-product", 2, Decimal("12.35"))])
        return key

    def test_order_publication_duplicate_and_additive_schema(self):
        key = self.create_order()
        event = self.consume_order(key)
        self.assertEqual(event["entityId"], key)
        self.assertEqual(event["eventType"], "ORDER_CREATED")
        self.assertEqual(event["payload"]["currency"], "USD")
        self.assertEqual(Decimal(str(event["payload"]["totalAmount"])), Decimal("24.70"))
        self.assertEqual(event["payload"]["items"][0]["productId"], "qe-product")
        self.publish(key, event)
        # Follow the duplicate with a new event on the same key/partition to prove processing progressed.
        evolved = dict(event, eventId=str(uuid.uuid4()), eventType="ORDER_AUDIT",
                       schemaVersion=2, optionalTrace="additive")
        self.publish(key, evolved)
        eventually(lambda: query("SELECT 1 FROM ingested_events WHERE event_id=%s", (evolved["eventId"],)))
        self.assertEqual(query("SELECT count(*) FROM ingested_events WHERE entity_id=%s AND event_type='ORDER_CREATED'", (key,)), [(1,)])
        self.assertEqual(query("SELECT count(*) FROM orders WHERE order_id=%s", (key,)), [(1,)])

    def test_restart_missing_and_late_events(self):
        subprocess.run(["docker", "compose", "stop", "stream-ingestion"], check=True)
        try:
            key = self.create_order()
            event = self.consume_order(key)
            self.assertEqual(query("SELECT 1 FROM ingested_events WHERE entity_id=%s", (key,)), [])
            report = subprocess.run(["docker", "compose", "--profile", "jobs", "run", "--rm",
                                     "spark-job", "python", "/app/jobs/reconcile_orders.py"])
            self.assertEqual(report.returncode, 2)
            with open("reports/reconciliation.json") as file:
                self.assertIn(key, json.load(file)["missing_order_events"])
            import shutil
            shutil.copyfile("reports/reconciliation.json", "reports/reconciliation-missing.json")
            late = dict(event, eventId=str(uuid.uuid4()), eventType="ORDER_AUDIT",
                        occurredAt=(datetime.now(timezone.utc) - timedelta(days=2)).isoformat())
            self.publish(key, late)
        finally:
            subprocess.run(["docker", "compose", "start", "stream-ingestion"], check=True)
        eventually(lambda: query("SELECT 1 FROM ingested_events WHERE event_id=%s", (late["eventId"],)))
        self.assertEqual(query("SELECT count(*) FROM ingested_events WHERE entity_id=%s AND event_type='ORDER_CREATED'", (key,)), [(1,)])
        self.assertEqual(query("SELECT occurred_at < now() - interval '1 day' FROM ingested_events WHERE event_id=%s",
                               (late["eventId"],)), [(True,)])

    def test_invalid_event_quarantined(self):
        key = f"invalid-{uuid.uuid4()}"
        self.publish(key, {"entityId": key})
        s3 = boto3.client("s3", endpoint_url="http://localhost:4566",
                          aws_access_key_id="test", aws_secret_access_key="test", region_name="us-east-1")
        def quarantined():
            for item in s3.list_objects_v2(Bucket="commerce-data-lake", Prefix="quarantine/ingestion/").get("Contents", []):
                body = s3.get_object(Bucket="commerce-data-lake", Key=item["Key"])["Body"].read()
                if key.encode() in body:
                    return True
            return False
        eventually(quarantined)
        self.assertEqual(query("SELECT 1 FROM ingested_events WHERE entity_id=%s", (key,)), [])


if __name__ == "__main__":
    unittest.main()
