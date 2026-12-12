"""Public dry-run dispatch and short-lived retrieval for long Terraform jobs."""
import json
import os
import re
import time
import uuid

import boto3
from botocore.config import Config

import lambda_function as api


def _table():
    return boto3.resource("dynamodb").Table(os.environ["RUNS_TABLE_NAME"])


def _pending(run_id):
    return {"status": "pending", "run_id": run_id}


def gateway(event, context):
    if api._request_method(event) == "OPTIONS":
        return api._json_response(204, {}, event)
    if api._request_method(event) != "POST":
        return api._json_response(405, {"error": "Use POST."}, event)
    try:
        body = api._parse_json_body(event)
    except (ValueError, RecursionError):
        return api._json_response(400, {"error": "Invalid scenario request."}, event)

    if set(body) == {"run_id"} and re.fullmatch("[a-f0-9]{32}", str(body["run_id"])):
        run_id = str(body["run_id"])
        item = _table().get_item(Key={"run_id": "job-" + run_id}, ConsistentRead=True).get("Item")
        if not item or item["ttl"] <= time.time():
            return api._json_response(404, {"error": "Run expired or unavailable."}, event)
        if "response" not in item:
            return api._json_response(202, _pending(run_id), event)
        return api._json_response(int(item["code"]), json.loads(item["response"]), event)

    key = body.get("scenario")
    if body.get("create_pr") is True:
        return api._json_response(403, {"error": "Public demo requests are dry-run only."}, event)
    if (set(body) - {"scenario", "create_pr"} or body.get("create_pr", False) is not False
            or not isinstance(key, str) or key not in api.DEMO_SCENARIOS):
        return api._json_response(400, {"error": "Expected a fixed scenario."}, event)

    run_id = uuid.uuid4().hex
    try:
        slot = api.reserve_slot(run_id)
    except api.DemoBusy as exc:
        return api._json_response(429, {"error": str(exc)}, event)
    if not slot:
        return api._json_response(503, {"error": "Capacity controls unavailable."}, event)
    now = int(time.time())
    try:
        _table().put_item(Item={"run_id": "job-" + run_id, "ttl": now + 600, "status": "queued"})
        client = boto3.client("lambda", config=Config(retries={"total_max_attempts": 1}))
        client.invoke(FunctionName=os.environ["VALIDATOR_NAME"], InvocationType="Event",
                      Payload=json.dumps({"id": run_id, "scenario": key, "slot": slot, "start": now}).encode())
    except Exception:
        # An ambiguous invoke timeout may still have queued the worker. Let the
        # lease expire rather than accidentally starting more than two jobs.
        return api._json_response(503, {"error": "Validation dispatch unavailable."}, event)
    return api._json_response(202, _pending(run_id), event)


def validate_job(event, context):
    """Only invoked by the gateway role. Claim once, even on async redelivery."""
    run_id = event["id"]
    table = _table()
    key = {"run_id": "job-" + run_id}
    if time.time() - event["start"] > 25:
        return
    try:
        table.update_item(Key=key, ConditionExpression="#s = :queued", UpdateExpression="SET #s = :running",
                          ExpressionAttributeNames={"#s": "status"},
                          ExpressionAttributeValues={":queued": "queued", ":running": "running"})
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return
    try:
        request = {"body": json.dumps({"scenario": event["scenario"], "create_pr": False})}
        response = api.handler(request, context, reserved_id=run_id)
        table.put_item(Item={**key, "ttl": int(time.time()) + 600,
                             "code": response["statusCode"], "response": response["body"]})
    finally:
        api.release_slot(run_id, event["slot"])
