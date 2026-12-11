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


def test_falco_private_fd_cip_is_not_treated_as_client_ip(monkeypatch):
    setup_fake_correlation(monkeypatch)
    results = []
    monkeypatch.setattr(app, "log_result", lambda data: results.append(data))

    body = {
        "priority": "warning",
        "rule": "LinkTicket Inbound Connection Accepted",
        "timestamp": 1796794166272,
        "output_fields": {
            "fd.cip": "10.0.1.9",
            "container.ip": "10.0.21.185",
            "k8s.ns.name": "linkticket",
            "k8s.pod.name": "linkticket-main"
        }
    }
    app.analyze_event(body, "falco-private-peer")
    assert results[0]["candidate_ipv4"] is None
    assert results[0]["decision"] == "NO_ALB_TARGET_MATCH"


def test_alb_target_mapping_resolves_falco_to_external_client(monkeypatch):
    table = setup_fake_correlation(monkeypatch)
    timestamp = 1796794166272
    app.store_alb_target_mapping("10.0.21.185", "8.8.8.8", timestamp)
    client_ip, status = app.lookup_alb_client_ip("10.0.21.185", timestamp + 1000)
    assert client_ip == "8.8.8.8"
    assert status == "UNIQUE_ALB_TARGET_MATCH"

    results = []
    monkeypatch.setattr(app, "log_result", lambda data: results.append(data))
    app.correlate_event("WAF", "8.8.8.8", timestamp)
    app.correlate_event("ALB", "8.8.8.8", timestamp)
    body = {
        "priority": "warning",
        "rule": "LinkTicket Inbound Connection Accepted",
        "timestamp": timestamp + 1000,
        "output_fields": {
            "fd.cip": "10.0.1.9",
            "container.ip": "10.0.21.185",
            "k8s.ns.name": "linkticket",
            "k8s.pod.name": "linkticket-main"
        }
    }
    app.analyze_event(body, "falco-three-source")
    assert results[0]["candidate_ipv4"] == "8.8.8.8"
    assert results[0]["source_ip_attribution"] == "UNIQUE_ALB_TARGET_MATCH"
    assert results[0]["correlation_status"] == "CORRELATED_3_SOURCE"


def test_ambiguous_alb_target_mapping_is_rejected(monkeypatch):
    setup_fake_correlation(monkeypatch)
    timestamp = 1796794166272
    app.store_alb_target_mapping("10.0.21.185", "8.8.8.8", timestamp)
    app.store_alb_target_mapping("10.0.21.185", "1.1.1.1", timestamp + 1000)
    client_ip, status = app.lookup_alb_client_ip("10.0.21.185", timestamp + 500)
    assert client_ip is None
    assert status == "AMBIGUOUS_ALB_TARGET_MATCH"


def test_parse_alb_target_ip():
    line = 'https 2026-12-09T06:43:03.000000Z app/alb 203.0.113.10:54321 10.0.21.185:8000 0.001 0.002 0.000 200 200 0 123 "HEAD https://linkticket.woong.click:443/ HTTP/1.1" "curl"'
    assert str(app.parse_alb_target_ip(line)) == "10.0.21.185"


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


def test_delayed_alb_log_can_correlate_previously_seen_falco_event(monkeypatch):
    setup_fake_correlation(monkeypatch)
    timestamp = 1796794166272
    results = []
    monkeypatch.setattr(app, "log_result", lambda data: results.append(data))

    # Falco arrives first and is retained by target Pod IP.
    app.store_falco_target_event("10.0.21.185", timestamp, "linkticket-main")
    # WAF evidence is already present for the public client.
    app.correlate_event("WAF", "8.8.8.8", timestamp)
    # Later S3 ALB log supplies the client<->target mapping.
    app.store_alb_target_mapping("10.0.21.185", "8.8.8.8", timestamp + 1000)
    joined = app.attribute_falco_events_for_alb_target(
        "10.0.21.185", timestamp + 1000
    )
    assert joined["status"] == "UNIQUE_ALB_CLIENT_TEMPORAL_MATCH"
    assert joined["correlated_falco_events"] == 1
    assert app.correlate_event("ALB", "8.8.8.8", timestamp + 1000) == "CORRELATED_3_SOURCE"


def test_delayed_alb_join_rejects_multiple_client_ips(monkeypatch):
    setup_fake_correlation(monkeypatch)
    timestamp = 1796794166272
    app.store_falco_target_event("10.0.21.185", timestamp, "linkticket-main")
    app.store_alb_target_mapping("10.0.21.185", "8.8.8.8", timestamp)
    app.store_alb_target_mapping("10.0.21.185", "1.1.1.1", timestamp + 1000)
    joined = app.attribute_falco_events_for_alb_target(
        "10.0.21.185", timestamp + 500
    )
    assert joined["status"] == "AMBIGUOUS_ALB_CLIENTS"
    assert joined["correlated_falco_events"] == 0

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


def test_waf_allow_event_is_stored_for_correlation(monkeypatch):
    table = setup_fake_correlation(monkeypatch)

    result = run_waf_test(monkeypatch, {
        "timestamp": 1796794166272,
        "action": "ALLOW",
        "terminatingRuleId": "Default_Action",
        "httpRequest": {
            "clientIp": "8.8.8.8",
            "httpMethod": "GET",
            "uri": "/"
        }
    })

    assert result["block_eligibility"] == "REQUIRES_MORE_EVIDENCE"
    assert result["correlation_status"] == "PENDING_CORRELATION"
    assert result["action_taken"] == "NO_WAF_CHANGE"
    assert len(table.items) == 1
    assert table.items[0]["source"] == "WAF"
    assert table.items[0]["source_ip"] == "8.8.8.8"


def test_waf_block_keeps_existing_eligibility(monkeypatch):
    table = setup_fake_correlation(monkeypatch)

    result = run_waf_test(monkeypatch, {
        "timestamp": 1796794166272,
        "action": "BLOCK",
        "terminatingRuleId": "SuspiciousRule",
        "httpRequest": {
            "clientIp": "8.8.8.8",
            "httpMethod": "GET",
            "uri": "/"
        }
    })

    assert result["block_eligibility"] == "REQUIRES_CORRELATION"
    assert result["correlation_status"] == "PENDING_CORRELATION"
    assert result["action_taken"] == "NO_WAF_CHANGE"
    assert len(table.items) == 1
    assert table.items[0]["source"] == "WAF"


class FakeWAFIPSetClient:
    def __init__(self, addresses=None):
        self.addresses = list(addresses or [])
        self.update_calls = []

    def get_ip_set(self, **kwargs):
        return {"IPSet": {"Addresses": list(self.addresses)}, "LockToken": "fake-lock-token"}

    def update_ip_set(self, **kwargs):
        self.update_calls.append(kwargs)
        self.addresses = list(kwargs["Addresses"])
        return {}


def configure_fake_waf(monkeypatch, addresses=None):
    fake = FakeWAFIPSetClient(addresses)
    monkeypatch.setattr(app, "wafv2", fake)
    monkeypatch.setattr(app, "WAF_IP_SET_NAME", "test-soar-blocklist")
    monkeypatch.setattr(app, "WAF_IP_SET_ID", "test-ip-set-id")
    monkeypatch.setattr(app, "WAF_IP_SET_SCOPE", "REGIONAL")
    return fake


def test_three_source_final_falco_arrival_requests_waf_block(monkeypatch):
    setup_fake_correlation(monkeypatch)
    fake = configure_fake_waf(monkeypatch)
    monkeypatch.setattr(app, "DRY_RUN", False)
    monkeypatch.setattr(app, "AUTO_BLOCK_ENABLED", True)
    timestamp = 1796794166272

    assert app.correlate_event("WAF", "8.8.8.8", timestamp, block_candidate=True) == "PENDING_CORRELATION"
    assert app.correlate_event("ALB", "8.8.8.8", timestamp + 100) == "CORRELATED"
    assert app.correlate_event("FALCO", "8.8.8.8", timestamp + 200) == "CORRELATED_3_SOURCE"
    assert fake.addresses == ["8.8.8.8/32"]
    assert len(fake.update_calls) == 1


def test_three_source_dry_run_does_not_update_waf(monkeypatch):
    setup_fake_correlation(monkeypatch)
    fake = configure_fake_waf(monkeypatch)
    monkeypatch.setattr(app, "DRY_RUN", True)
    monkeypatch.setattr(app, "AUTO_BLOCK_ENABLED", True)
    timestamp = 1796794166272

    app.correlate_event("WAF", "8.8.8.8", timestamp, block_candidate=True)
    app.correlate_event("ALB", "8.8.8.8", timestamp + 100)
    assert app.correlate_event("FALCO", "8.8.8.8", timestamp + 200) == "CORRELATED_3_SOURCE"
    assert fake.addresses == []
    assert fake.update_calls == []


def test_three_sources_without_eligible_waf_evidence_do_not_block(monkeypatch):
    setup_fake_correlation(monkeypatch)
    fake = configure_fake_waf(monkeypatch)
    monkeypatch.setattr(app, "DRY_RUN", False)
    monkeypatch.setattr(app, "AUTO_BLOCK_ENABLED", True)
    timestamp = 1796794166272

    app.correlate_event("WAF", "8.8.8.8", timestamp, block_candidate=False)
    app.correlate_event("ALB", "8.8.8.8", timestamp + 100)
    assert app.correlate_event("FALCO", "8.8.8.8", timestamp + 200) == "CORRELATED_3_SOURCE"
    assert fake.update_calls == []


def test_auto_block_disabled_prevents_waf_update(monkeypatch):
    fake = configure_fake_waf(monkeypatch)
    monkeypatch.setattr(app, "DRY_RUN", False)
    monkeypatch.setattr(app, "AUTO_BLOCK_ENABLED", False)
    assert app.change_waf_ip_set("8.8.8.8", "ADD") == "AUTO_BLOCK_DISABLED"
    assert fake.update_calls == []


def test_waf_ip_set_rejects_trusted_ip(monkeypatch):
    fake = configure_fake_waf(monkeypatch)
    monkeypatch.setattr(app, "DRY_RUN", False)
    assert app.change_waf_ip_set("112.221.246.164", "ADD") == "REJECTED_TRUSTED_IP"
    assert fake.update_calls == []


def test_waf_ip_set_remove_supports_rollback(monkeypatch):
    fake = configure_fake_waf(monkeypatch, ["8.8.8.8/32"])
    monkeypatch.setattr(app, "DRY_RUN", False)
    monkeypatch.setattr(app, "AUTO_BLOCK_ENABLED", True)
    assert app.change_waf_ip_set("8.8.8.8", "REMOVE") == "REMOVED"
    assert fake.addresses == []
    assert len(fake.update_calls) == 1

def test_auto_block_only_ips_rejects_other_candidates(monkeypatch):
    monkeypatch.setattr(app, "AUTO_BLOCK_ENABLED", True)
    monkeypatch.setattr(app, "DRY_RUN", False)
    monkeypatch.setattr(app, "AUTO_BLOCK_ONLY_IPS", {"52.78.120.111"})
    assert app.change_waf_ip_set("8.8.8.8", "ADD") == "REJECTED_NOT_IN_AUTO_BLOCK_ONLY_IPS"


def test_auto_block_only_ips_allows_test_ip_in_dry_run(monkeypatch):
    monkeypatch.setattr(app, "AUTO_BLOCK_ENABLED", True)
    monkeypatch.setattr(app, "DRY_RUN", True)
    monkeypatch.setattr(app, "AUTO_BLOCK_ONLY_IPS", {"52.78.120.111"})
    assert app.change_waf_ip_set("52.78.120.111", "ADD") == "DRY_RUN_WOULD_ADD"
