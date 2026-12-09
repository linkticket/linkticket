import os
import sys
import json
import gzip
import base64
from pathlib import Path

os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
os.environ["AWS_DEFAULT_REGION"] = "ap-northeast-2"
os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ["TRUSTED_IPS"] = "112.221.246.164/32"
os.environ["DRY_RUN"] = "true"

sys.path.insert(0, str(Path(__file__).parent / "lambda_src"))
import handler as app


def make_waf_event(waf_log):
    payload = {
        "messageType": "DATA_MESSAGE",
        "logEvents": [
            {"message": json.dumps(waf_log)}
        ]
    }
    compressed = gzip.compress(json.dumps(payload).encode("utf-8"))
    return {
        "awslogs": {
            "data": base64.b64encode(compressed).decode("utf-8")
        }
    }


def run_waf_test(monkeypatch, waf_log):
    results = []
    monkeypatch.setattr(app, "log_result", lambda data: results.append(data))
    app.process_waf_subscription_event(make_waf_event(waf_log))
    return results[0]


def test_waf_test_header_excluded(monkeypatch):
    result = run_waf_test(monkeypatch, {
        "action": "BLOCK",
        "terminatingRuleId": "BlockWafTestHeader",
        "httpRequest": {
            "clientIp": "8.8.8.8",
            "httpMethod": "GET",
            "uri": "/"
        }
    })
    assert result["block_eligibility"] == "EXCLUDED_TEST_RULE"
    assert result["action_taken"] == "NO_WAF_CHANGE"
    assert result["dry_run"] is True


def test_trusted_ip_rejected(monkeypatch):
    result = run_waf_test(monkeypatch, {
        "action": "COUNT",
        "ruleGroupList": [{
            "nonTerminatingMatchingRules": [
                {"ruleId": "TestManagedRule"}
            ]
        }],
        "httpRequest": {
            "clientIp": "112.221.246.164",
            "httpMethod": "GET",
            "uri": "/"
        }
    })
    assert result["ip_validation"] == "REJECTED_TRUSTED_IP"
    assert result["block_eligibility"] == "REJECTED_TRUSTED_IP"
    assert result["action_taken"] == "NO_WAF_CHANGE"


def test_private_ip_rejected(monkeypatch):
    result = run_waf_test(monkeypatch, {
        "action": "COUNT",
        "httpRequest": {
            "clientIp": "10.0.0.10",
            "httpMethod": "GET",
            "uri": "/"
        }
    })
    assert result["ip_validation"] == "REJECTED_NON_PUBLIC_IP"
    assert result["block_eligibility"] == "REJECTED_NON_PUBLIC_IP"


def test_waf_match_requires_correlation(monkeypatch):
    result = run_waf_test(monkeypatch, {
        "action": "COUNT",
        "ruleGroupList": [
            {
                "nonTerminatingMatchingRules": [
                    {"ruleId": "SuspiciousRule"}
                ]
            }
        ],
        "labels": [{"name": "test:label"}],
        "httpRequest": {
            "clientIp": "8.8.8.8",
            "httpMethod": "GET",
            "uri": "/test"
        }
    })

    assert result["ip_validation"] == "DRY_RUN_CANDIDATE"
    assert result["block_eligibility"] == "REQUIRES_CORRELATION"
    assert "SuspiciousRule" in result["matched_rules"]
    assert "test:label" in result["labels"]


def test_existing_sqs_falco_event_processing(monkeypatch):
    results = []
    monkeypatch.setattr(app, "log_result", lambda data: results.append(data))

    event = {
        "Records": [{
            "messageId": "falco-test-001",
            "body": json.dumps({
                "priority": "warning",
                "rule": "Terminal shell in container",
                "output_fields": {
                    "source_ip": "8.8.8.8"
                }
            })
        }]
    }

    response = app.handler(event, None)

    assert response == {"batchItemFailures": []}
    assert results[0]["message"] == "SOAR_EVENT_PROCESSED"
    assert results[0]["action"] == "NO_WAF_CHANGE"


def test_falco_fd_cip_extraction(monkeypatch):
    results = []
    monkeypatch.setattr(app, "log_result", lambda data: results.append(data))

    event = {
        "Records": [{
            "messageId": "falco-fd-cip-001",
            "body": json.dumps({
                "priority": "warning",
                "rule": "LinkTicket Inbound Connection Accepted",
                "output_fields": {
                    "fd.cip": "8.8.8.8",
                    "fd.sip": "10.0.1.20",
                    "fd.rip": "8.8.8.8",
                    "k8s.ns.name": "linkticket",
                    "k8s.pod.name": "linkticket-app"
                }
            })
        }]
    }

    response = app.handler(event, None)

    assert response == {"batchItemFailures": []}
    assert len(results) == 1
    assert results[0]["candidate_ipv4"] == "8.8.8.8"
    assert results[0]["source_ip_field"] == "fd.cip"
    assert results[0]["decision"] != "NO_SOURCE_IP"
class FakeCondition:
    def __init__(self, parts):
        self.parts = parts

    def __and__(self, other):
        return FakeCondition(self.parts + other.parts)


class FakeKey:
    def __init__(self, name):
        self.name = name

    def eq(self, value):
        return FakeCondition([("eq", self.name, value)])

    def between(self, start, end):
        return FakeCondition([("between", self.name, (start, end))])


class FakeCorrelationTable:
    def __init__(self):
        self.items = []

    def put_item(self, Item):
        self.items.append(Item)

    def query(self, **kwargs):
        conditions = kwargs["KeyConditionExpression"].parts
        source_ip = next(v for op, key, v in conditions if op == "eq")
        start, end = next(v for op, key, v in conditions if op == "between")

        matched = [
            item for item in self.items
            if item["source_ip"] == source_ip
            and start <= item["event_key"] <= end
        ]
        return {"Items": matched}


def setup_fake_correlation(monkeypatch):
    table = FakeCorrelationTable()
    monkeypatch.setattr(app, "correlation_table", table)
    monkeypatch.setattr(app, "Key", FakeKey)
    return table


def test_correlation_same_ip_within_five_minutes(monkeypatch):
    setup_fake_correlation(monkeypatch)

    first = app.correlate_event("ALB", "8.8.8.8", 1000000)
    second = app.correlate_event("WAF", "8.8.8.8", 1100000)

    assert first == "PENDING_CORRELATION"
    assert second == "CORRELATED"


def test_correlation_outside_five_minutes(monkeypatch):
    setup_fake_correlation(monkeypatch)

    app.correlate_event("ALB", "8.8.8.8", 1000000)
    result = app.correlate_event("WAF", "8.8.8.8", 1400001)

    assert result == "PENDING_CORRELATION"


def test_correlation_different_ip_not_matched(monkeypatch):
    setup_fake_correlation(monkeypatch)

    app.correlate_event("ALB", "8.8.8.8", 1000000)
    result = app.correlate_event("WAF", "1.1.1.1", 1100000)

    assert result == "PENDING_CORRELATION"


def test_correlation_missing_timestamp(monkeypatch):
    setup_fake_correlation(monkeypatch)

    result = app.correlate_event("WAF", "8.8.8.8", None)

    assert result == "MISSING_EVENT_TIMESTAMP"


def test_correlation_dynamodb_not_configured(monkeypatch):
    monkeypatch.setattr(app, "correlation_table", None)

    result = app.correlate_event("WAF", "8.8.8.8", 1000000)

    assert result == "DYNAMODB_NOT_CONFIGURED"

def test_falco_three_source_correlation(monkeypatch):
    setup_fake_correlation(monkeypatch)

    timestamp = 1796794166272
    candidate_ip = "8.8.8.8"

    app.correlate_event("WAF", candidate_ip, timestamp)
    app.correlate_event("ALB", candidate_ip, timestamp + 1000)

    results = []
    monkeypatch.setattr(
        app, "log_result",
        lambda data: results.append(data)
    )

    body = {
        "priority": "warning",
        "rule": "LinkTicket Inbound Connection Accepted",
        "timestamp": timestamp + 2000,
        "output_fields": {
            "fd.cip": candidate_ip,
            "fd.sip": "10.0.1.20",
            "k8s.ns.name": "linkticket"
        }
    }

    app.analyze_event(body, "falco-3way-test")

    assert results[0]["candidate_ipv4"] == candidate_ip
    assert results[0]["source_ip_field"] == "fd.cip"
    assert results[0]["correlation_status"] == "CORRELATED_3_SOURCE"

def test_parse_falco_timestamp_seconds():
    result = app.parse_falco_timestamp_ms(
        {"timestamp": 1796794166}, {}
    )
    assert result == 1796794166000


def test_parse_falco_timestamp_milliseconds():
    result = app.parse_falco_timestamp_ms(
        {"timestamp": 1796794166272}, {}
    )
    assert result == 1796794166272


def test_parse_falco_timestamp_microseconds():
    result = app.parse_falco_timestamp_ms(
        {"timestamp": 1796794166272000}, {}
    )
    assert result == 1796794166272


def test_parse_falco_timestamp_iso8601():
    result = app.parse_falco_timestamp_ms(
        {"timestamp": "2026-12-09T00:09:26.272Z"}, {}
    )
    assert result == 1796774966272
