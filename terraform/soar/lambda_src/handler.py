import json
import logging
import os
import ipaddress
import boto3
import gzip
import base64
import shlex
import uuid
from datetime import datetime, timezone
from boto3.dynamodb.conditions import Key
from urllib.parse import unquote_plus

logger = logging.getLogger()
logger.setLevel(logging.INFO)

DRY_RUN = os.environ.get("DRY_RUN", "true").lower() == "true"

ALB_LOG_BUCKET = os.environ.get(
    "ALB_LOG_BUCKET",
    "linkticket-security-evidence-797260139437"
)

ALB_LOG_PREFIX = os.environ.get(
    "ALB_LOG_PREFIX",
    "alb-access-logs/linkticket-dev/AWSLogs/797260139437/elasticloadbalancing/ap-northeast-2/"
)

s3 = boto3.client("s3")

CORRELATION_TABLE_NAME = os.environ.get("CORRELATION_TABLE")
correlation_table = (
    boto3.resource("dynamodb").Table(CORRELATION_TABLE_NAME)
    if CORRELATION_TABLE_NAME else None
)
CORRELATION_WINDOW_MS = 5 * 60 * 1000
CORRELATION_TTL_SECONDS = 3600

SEVERITY_RANK = {
    "emergency": 0,
    "alert": 1,
    "critical": 2,
    "error": 3,
    "warning": 4,
    "notice": 5,
    "informational": 6,
    "debug": 7,
}

MIN_SEVERITY = "warning"

IP_SOURCE_FIELDS = (
    "fd.cip",
    "source_ip",
    "src_ip",
    "client_ip",
    "remote_ip",
    "srcip",
)


def load_trusted_networks():
    networks = []
    for value in os.environ.get("TRUSTED_IPS", "").split(","):
        value = value.strip()
        if value:
            networks.append(ipaddress.ip_network(value, strict=False))
    return networks


TRUSTED_NETWORKS = load_trusted_networks()


def log_result(data):
    logger.info(json.dumps(data))


def correlate_event(source, candidate_ip, timestamp_ms):
    if correlation_table is None:
        return "DYNAMODB_NOT_CONFIGURED"

    if timestamp_ms is None:
        return "MISSING_EVENT_TIMESTAMP"

    timestamp_ms = int(timestamp_ms)
    event_key = f"{timestamp_ms:013d}#{source}#{uuid.uuid4().hex}"

    correlation_table.put_item(
        Item={
            "source_ip": str(candidate_ip),
            "event_key": event_key,
            "source": source,
            "event_timestamp_ms": timestamp_ms,
            "expires_at": int(datetime.now(timezone.utc).timestamp())
                          + CORRELATION_TTL_SECONDS
        }
    )

    start_key = f"{max(0, timestamp_ms - CORRELATION_WINDOW_MS):013d}#"
    end_key = f"{timestamp_ms + CORRELATION_WINDOW_MS:013d}#\uffff"

    query_args = {
        "KeyConditionExpression": (
            Key("source_ip").eq(str(candidate_ip))
            & Key("event_key").between(start_key, end_key)
        )
    }

    found_sources = set()

    while True:
        response = correlation_table.query(**query_args)

        for item in response.get("Items", []):
            found_sources.add(item.get("source"))

        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break

        query_args["ExclusiveStartKey"] = last_key

    if {"WAF", "ALB", "FALCO"}.issubset(found_sources):
        return "CORRELATED_3_SOURCE"

    if {"WAF", "ALB"}.issubset(found_sources):
        return "CORRELATED"

    if len(found_sources) >= 2:
        return "PARTIAL_CORRELATION"

    return "PENDING_CORRELATION"


def validate_public_ip(candidate_ip):
    if not candidate_ip.is_global:
        return "REJECTED_NON_PUBLIC_IP"
    if any(candidate_ip in network for network in TRUSTED_NETWORKS):
        return "REJECTED_TRUSTED_IP"
    return "DRY_RUN_CANDIDATE"


def find_candidate_ip(body, output_fields):
    for key in IP_SOURCE_FIELDS:
        value = output_fields.get(key) or body.get(key)
        if not value:
            continue
        try:
            parsed_ip = ipaddress.ip_address(str(value).strip())
        except ValueError:
            continue
        if isinstance(parsed_ip, ipaddress.IPv4Address):
            return parsed_ip, key
    return None, None

def parse_falco_timestamp_ms(body, output_fields):
    for value in (
        body.get("time"),
        body.get("timestamp"),
        output_fields.get("evt.time"),
    ):
        if value is None:
            continue

        try:
            if isinstance(value, (int, float)) or str(value).strip().isdigit():
                timestamp = int(float(value))

                if timestamp >= 10**18:
                    return timestamp // 1_000_000
                if timestamp >= 10**15:
                    return timestamp // 1_000
                if timestamp >= 10**12:
                    return timestamp
                return timestamp * 1000

            parsed = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )

            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)

            return int(parsed.timestamp() * 1000)

        except (ValueError, TypeError, OverflowError):
            continue

    return None

def analyze_event(body, message_id):
    output_fields = body.get("output_fields") or {}
    if not isinstance(output_fields, dict):
        output_fields = {}

    priority = str(body.get("priority", "unknown")).lower()
    base_log = {
        "message": "SOAR_EVENT_PROCESSED",
        "message_id": message_id,
        "dry_run": DRY_RUN,
        "rule": body.get("rule", "unknown"),
        "priority": priority,
        "namespace": output_fields.get("k8s.ns.name"),
        "pod": output_fields.get("k8s.pod.name"),
        "container": output_fields.get("container.name"),
        "hostname": body.get("hostname"),
        "candidate_ipv4": None,
        "source_ip_attribution": "unverified",
        "action": "NO_WAF_CHANGE",
    }

    event_rank = SEVERITY_RANK.get(priority)
    if event_rank is None or event_rank > SEVERITY_RANK[MIN_SEVERITY]:
        base_log["decision"] = "IGNORED_LOW_SEVERITY"
        log_result(base_log)
        return

    candidate_ip, source_field = find_candidate_ip(body, output_fields)
    if candidate_ip is None:
        base_log["decision"] = "NO_SOURCE_IP"
        log_result(base_log)
        return

    base_log["candidate_ipv4"] = str(candidate_ip)
    base_log["source_ip_field"] = source_field

    ip_decision = validate_public_ip(candidate_ip)
    event_timestamp_ms = parse_falco_timestamp_ms(body, output_fields)

    correlation_status = (
        correlate_event("FALCO", candidate_ip, event_timestamp_ms)
        if ip_decision == "DRY_RUN_CANDIDATE"
        else "NOT_ELIGIBLE"
    )

    base_log["decision"] = ip_decision
    base_log["event_timestamp_ms"] = event_timestamp_ms
    base_log["correlation_status"] = correlation_status

    log_result(base_log)

def parse_alb_client_ip(line):
    try:
        fields = shlex.split(line)
        if len(fields) < 4:
            return None

        endpoint = fields[3]
        if endpoint == "-":
            return None

        ip_text, separator, port = endpoint.rpartition(":")
        if not separator or not port.isdigit():
            return None

        candidate_ip = ipaddress.ip_address(ip_text)
        if isinstance(candidate_ip, ipaddress.IPv4Address):
            return candidate_ip
    except (ValueError, IndexError):
        pass

    return None


def parse_alb_timestamp_ms(line):
    try:
        fields = shlex.split(line)
        if len(fields) < 2:
            return None

        timestamp = datetime.fromisoformat(
            fields[1].replace("Z", "+00:00")
        )
        return int(timestamp.timestamp() * 1000)
    except (ValueError, IndexError):
        return None


def process_alb_log_record(record):
    bucket = record["s3"]["bucket"]["name"]
    key = unquote_plus(record["s3"]["object"]["key"])

    if bucket != ALB_LOG_BUCKET:
        raise ValueError("Unexpected ALB log bucket")
    if not key.startswith(ALB_LOG_PREFIX) or not key.endswith(".log.gz"):
        raise ValueError("Unexpected ALB log object key")

    response = s3.get_object(Bucket=bucket, Key=key)
    log_data = gzip.decompress(response["Body"].read()).decode(
        "utf-8", errors="replace"
    )

    processed = 0
    for line in log_data.splitlines():
        if not line.strip():
            continue

        candidate_ip = parse_alb_client_ip(line)
        if candidate_ip is None:
            continue

        event_timestamp_ms = parse_alb_timestamp_ms(line)
        ip_decision = validate_public_ip(candidate_ip)

        correlation_status = (
            correlate_event("ALB", candidate_ip, event_timestamp_ms)
            if ip_decision == "DRY_RUN_CANDIDATE"
            else "NOT_ELIGIBLE"
        )

        log_result({
            "message": "SOAR_ALB_ACCESS_LOG_PROCESSED",
            "source": "ALB_ACCESS_LOG",
            "source_ip_attribution": "verified_alb_access_log",
            "source_ip_field": "client:port",
            "candidate_ipv4": str(candidate_ip),
            "s3_bucket": bucket,
            "s3_key": key,
            "event_timestamp_ms": event_timestamp_ms,
            "decision": ip_decision,
            "correlation_status": correlation_status,
            "dry_run": DRY_RUN,
            "action": "NO_WAF_CHANGE",
        })
        processed += 1

    log_result({
        "message": "SOAR_ALB_LOG_FILE_PROCESSED",
        "s3_bucket": bucket,
        "s3_key": key,
        "processed_client_ips": processed,
        "dry_run": DRY_RUN,
        "action": "NO_WAF_CHANGE",
    })



def process_waf_subscription_event(event):
    compressed = base64.b64decode(event["awslogs"]["data"])
    payload = json.loads(gzip.decompress(compressed))

    if payload.get("messageType") == "CONTROL_MESSAGE":
        log_result({"message": "SOAR_WAF_CONTROL_MESSAGE"})
        return

    processed = 0

    for item in (payload.get("logEvents") or []):
        waf_log = json.loads(item["message"])
        request = waf_log.get("httpRequest") or {}
        client_ip = request.get("clientIp")
        action = waf_log.get("action", "UNKNOWN")

        matched_rules = []
        labels = []

        # Rule Group 내부 탐지 규칙 수집
        for rule_group in (waf_log.get("ruleGroupList") or []):
            if not isinstance(rule_group, dict):
                continue

            terminating = rule_group.get("terminatingRule") or {}

            if terminating.get("ruleId"):
                matched_rules.append(terminating["ruleId"])

            for rule in (rule_group.get("nonTerminatingMatchingRules") or []):
                if rule and rule.get("ruleId"):
                    matched_rules.append(rule["ruleId"])

            for rule in (rule_group.get("excludedRules") or []):
                if rule and rule.get("ruleId"):
                    matched_rules.append(rule["ruleId"])

        # 최상위 Non-terminating 규칙 수집
        for rule in (waf_log.get("nonTerminatingMatchingRules") or []):
            if rule and rule.get("ruleId"):
                matched_rules.append(rule["ruleId"])

        matched_rules = sorted(set(matched_rules))

        # WAF Label 수집
        for label in (waf_log.get("labels") or []):
            if label and label.get("name"):
                labels.append(label["name"])

        # IP 검증
        try:
            parsed_ip = ipaddress.ip_address(str(client_ip))

            if not isinstance(parsed_ip, ipaddress.IPv4Address):
                raise ValueError("Not IPv4")

            ip_decision = validate_public_ip(parsed_ip)

        except ValueError:
            parsed_ip = None
            ip_decision = "REJECTED_INVALID_IP"

        # 이벤트 분류
        if action == "BLOCK":
            decision = "OBSERVED_WAF_BLOCK"
        elif action == "COUNT":
            decision = "OBSERVED_WAF_COUNT"
        elif matched_rules:
            decision = "OBSERVED_WAF_MATCH_WITHOUT_BLOCK"
        else:
            decision = "OBSERVED_WAF_REQUEST"

                # 자동 차단 적격성 사전 판정
        if ip_decision != "DRY_RUN_CANDIDATE":
            block_eligibility = ip_decision

        elif (
            waf_log.get("terminatingRuleId") == "BlockWafTestHeader"
            or "BlockWafTestHeader" in matched_rules
        ):
            block_eligibility = "EXCLUDED_TEST_RULE"

        elif not matched_rules:
            block_eligibility = "REQUIRES_MORE_EVIDENCE"

        else:
            block_eligibility = "REQUIRES_CORRELATION"

        correlation_status = (
            correlate_event("WAF", parsed_ip, waf_log.get("timestamp"))
            if block_eligibility == "REQUIRES_CORRELATION"
            else "NOT_ELIGIBLE"
        )

        log_result({
            "message": "SOAR_WAF_LOG_PROCESSED",
            "source": "WAF_CLOUDWATCH_LOG",
            "timestamp": waf_log.get("timestamp"),
            "action": action,
            "terminating_rule_id": waf_log.get("terminatingRuleId"),
            "matched_rules": matched_rules,
            "labels": labels,
            "candidate_ipv4": str(parsed_ip) if parsed_ip else None,
            "ip_validation": ip_decision,
            "block_eligibility": block_eligibility,
            "correlation_status": correlation_status,
            "http_method": request.get("httpMethod"),
            "uri": request.get("uri"),
            "decision": decision,
            "dry_run": DRY_RUN,
            "action_taken": "NO_WAF_CHANGE"
        })
        processed += 1

    log_result({
        "message": "SOAR_WAF_BATCH_PROCESSED",
        "processed_events": processed,
        "action": "NO_WAF_CHANGE"
    })

def handler(event, context):
    if 'awslogs' in event:
        process_waf_subscription_event(event)
        return {'batchItemFailures': []}

    batch_item_failures = []

    for record in event.get("Records", []):
        message_id = record.get("messageId", "unknown")

        try:
            if "s3" in record:
                process_alb_log_record(record)
                continue

            body = json.loads(record.get("body", "{}"))
            if not isinstance(body, dict):
                raise ValueError("Event body must be a JSON object")

            analyze_event(body, message_id)

        except Exception:
            logger.exception(
                "SOAR_EVENT_PROCESSING_ERROR message_id=%s", message_id
            )
            if "s3" in record:
                raise
            if message_id != "unknown":
                batch_item_failures.append({
                    "itemIdentifier": message_id
                })

    return {"batchItemFailures": batch_item_failures}
