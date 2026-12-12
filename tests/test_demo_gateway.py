import json
from unittest.mock import MagicMock

import demo_gateway as gateway


def test_job_dispatch_completion_and_replay(monkeypatch):
    table, worker = MagicMock(), MagicMock()
    monkeypatch.setattr(gateway, "_table", lambda: table)
    monkeypatch.setattr(gateway.boto3, "client", lambda *a, **kw: worker)
    monkeypatch.setenv("VALIDATOR_NAME", "test-worker")
    monkeypatch.setattr(gateway.api, "reserve_slot", lambda _: "capacity-0")
    release = MagicMock()
    monkeypatch.setattr(gateway.api, "release_slot", release)
    start = gateway.gateway({"body": '{"scenario":"s3","create_pr":false}'}, None)
    assert start["statusCode"] == 202
    job = json.loads(worker.invoke.call_args.kwargs["Payload"])
    run_id = job["id"]
    poll = {"body": json.dumps({"run_id": run_id})}
    table.get_item.return_value = {"Item": table.put_item.call_args.kwargs["Item"]}
    assert gateway.gateway(poll, None)["statusCode"] == 202
    handler = MagicMock(return_value={"statusCode": 200, "body": json.dumps({"run_id": run_id})})
    monkeypatch.setattr(gateway.api, "handler", handler)
    gateway.validate_job(job, None)
    assert handler.call_args.kwargs["reserved_id"] == run_id
    assert json.loads(handler.call_args.args[0]["body"]) == {"scenario": "s3", "create_pr": False}
    release.assert_called_once_with(run_id, "capacity-0")
    item = table.put_item.call_args.kwargs["Item"]
    table.get_item.return_value = {"Item": item}
    assert gateway.gateway(poll, None)["statusCode"] == 200
    item["ttl"] = 0
    assert gateway.gateway(poll, None)["statusCode"] == 404
    table.meta.client.exceptions.ConditionalCheckFailedException = ValueError
    table.update_item.side_effect = ValueError
    gateway.validate_job(job, None)
    handler.assert_called_once()
    worker.invoke.assert_called_once()


def test_public_requests_cannot_publish_or_read_arbitrary_table_keys():
    for body in [{"run_id": "capacity-0"}, {"scenario": "s3", "create_pr": "false"},
                 {"scenario": "s3", "create_pr": True}, {"scenario": "s3", "hcl": "terraform {}"}]:
        assert gateway.gateway({"body": json.dumps(body)}, None)["statusCode"] in (400, 403)
