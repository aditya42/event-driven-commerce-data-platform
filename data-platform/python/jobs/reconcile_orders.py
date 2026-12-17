from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import boto3
import psycopg
from order_quality import reconcile

def main() -> None:
    conninfo = (
        f"host={os.getenv('POSTGRES_HOST', 'localhost')} "
        f"port={os.getenv('POSTGRES_PORT', '5432')} "
        f"dbname={os.getenv('POSTGRES_DB', 'commerce')} "
        f"user={os.getenv('POSTGRES_USER', 'commerce')} "
        f"password={os.getenv('POSTGRES_PASSWORD', 'commerce')}"
    )
    with psycopg.connect(conninfo) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute("SELECT order_id, customer_id, currency, total_amount FROM orders")
            source = {oid: {"customerId": customer, "currency": currency,
                            "totalAmount": total, "items": []}
                      for oid, customer, currency, total in cur.fetchall()}
            cur.execute("SELECT order_id, product_id, quantity, unit_price FROM order_items")
            for oid, product, quantity, price in cur.fetchall():
                source[oid]["items"].append({"productId": product, "quantity": quantity,
                                             "unitPrice": price})
            cur.execute("SELECT entity_id, payload::text FROM ingested_events WHERE event_type='ORDER_CREATED'")
            from decimal import Decimal
            events = [(oid, json.loads(payload, parse_float=Decimal)) for oid, payload in cur.fetchall()]

    report = reconcile(source, events)
    report["generated_at"] = datetime.now(timezone.utc).isoformat()

    filename = os.getenv("RECONCILIATION_REPORT", "reconciliation.json")
    if filename not in {"reconciliation.json", "reconciliation-missing.json"}:
        raise ValueError("Unsupported reconciliation report filename")
    output = Path("/app/reports") / filename
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True))

    kwargs = {"region_name": os.getenv("AWS_REGION", "us-east-1")}
    if os.getenv("S3_ENDPOINT"):
        kwargs["endpoint_url"] = os.environ["S3_ENDPOINT"]
    s3 = boto3.client("s3", **kwargs)
    bucket = os.getenv("S3_BUCKET", "commerce-data-lake")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    body = json.dumps(report, indent=2, sort_keys=True).encode()
    s3.put_object(Bucket=bucket, Key=f"quality/reconciliation/{stamp}.json", Body=body, ContentType="application/json")
    s3.put_object(Bucket=bucket, Key="quality/reconciliation/latest.json", Body=body, ContentType="application/json")
    print(json.dumps(report, indent=2, sort_keys=True))
    if not report["consistent"]:
        raise SystemExit(2)

if __name__ == "__main__":
    main()
