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
wafv2 = boto3.client("wafv2", region_name=os.environ.get("AWS_REGION", "ap-northeast-2"))
WAF_IP_SET_NAME = os.environ.get("WAF_IP_SET_NAME")
WAF_IP_SET_ID = os.environ.get("WAF_IP_SET_ID")
WAF_IP_SET_SCOPE = os.environ.get("WAF_IP_SET_SCOPE", "REGIONAL")
AUTO_BLOCK_ENABLED = os.environ.get("AUTO_BLOCK_ENABLED", "false").lower() == "true"
AUTO_BLOCK_ONLY_IPS = {v.strip() for v in os.environ.get("AUTO_BLOCK_ONLY_IPS", "").split(",") if v.strip()}

CORRELATION_TABLE_NAME = os.environ.get("CORRELATION_TABLE")
correlation_table = (
    boto3.resource("dynamodb").Table(CORRELATION_TABLE_NAME)
    if CORRELATION_TABLE_NAME else None
)
CORRELATION_WINDOW_MS = 5 * 60 * 1000
CORRELATION_TTL_SECONDS = 3600
# Falco accept events are TCP connection events, not HTTP requests.
# Attribute only when one unique ALB client IP maps to the same target Pod
# within this narrow window. Ambiguous matches are rejected.
FALCO_ALB_MAPPING_WINDOW_MS = 30 * 1000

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


def change_waf_ip_set(candidate_ip, operation="ADD"):
    """Add/remove a single eligible public IPv4 /32 in the SOAR IP set."""
    operation = str(operation).upper()
    if operation not in {"ADD", "REMOVE"}:
        return "INVALID_WAF_IP_SET_OPERATION"

    try:
        parsed_ip = ipaddress.ip_address(str(candidate_ip))
    except ValueError:
        return "REJECTED_INVALID_IP"
    if not isinstance(parsed_ip, ipaddress.IPv4Address):
        return "REJECTED_INVALID_IP"

    eligibility = validate_public_ip(parsed_ip)
    if eligibility != "DRY_RUN_CANDIDATE":
        return eligibility

    cidr = f"{parsed_ip}/32"
    if operation == "ADD" and AUTO_BLOCK_ONLY_IPS and str(parsed_ip) not in AUTO_BLOCK_ONLY_IPS:
        return "REJECTED_NOT_IN_AUTO_BLOCK_ONLY_IPS"
    if operation == "ADD" and not AUTO_BLOCK_ENABLED:
        return "AUTO_BLOCK_DISABLED"
    if DRY_RUN:
        return f"DRY_RUN_WOULD_{operation}"
    if not WAF_IP_SET_NAME or not WAF_IP_SET_ID:
        return "WAF_IP_SET_NOT_CONFIGURED"

    try:
        current = wafv2.get_ip_set(
            Name=WAF_IP_SET_NAME,
            Scope=WAF_IP_SET_SCOPE,
            Id=WAF_IP_SET_ID,
        )
        ip_set = current.get("IPSet", {})
        addresses = set(ip_set.get("Addresses", []))

        if operation == "ADD":
            if cidr in addresses:
                return "ALREADY_PRESENT"
            if len(addresses) >= 10000:
                return "IP_SET_CAPACITY_REACHED"
            addresses.add(cidr)
        else:
            if cidr not in addresses:
                return "ALREADY_ABSENT"
            addresses.remove(cidr)

        wafv2.update_ip_set(
            Name=WAF_IP_SET_NAME,
            Scope=WAF_IP_SET_SCOPE,
            Id=WAF_IP_SET_ID,
            Addresses=sorted(addresses),
            LockToken=current["LockToken"],
        )
        return "ADDED" if operation == "ADD" else "REMOVED"
    except Exception as exc:
        logger.exception("SOAR WAF IP set update failed")
        return f"WAF_UPDATE_FAILED:{type(exc).__name__}"


def enforce_correlated_ip_block(candidate_ip):
    """Enforce only when a persisted, eligible WAF signal joins all 3 sources."""
    action = change_waf_ip_set(candidate_ip, "ADD")
    log_result({
        "message": "SOAR_AUTO_BLOCK_ACTION",
        "candidate_ipv4": str(candidate_ip),
        "correlation_status": "CORRELATED_3_SOURCE",
        "dry_run": DRY_RUN,
        "action_taken": action,
    })
    return action


def correlate_event(source, candidate_ip, timestamp_ms, block_candidate=False):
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
            "block_candidate": bool(block_candidate) if source == "WAF" else False,
            "expires_at": int(datetime.now(timezone.utc).timestamp()) + CORRELATION_TTL_SECONDS,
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

    found_items = []
    while True:
        response = correlation_table.query(**query_args)
        found_items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_args["ExclusiveStartKey"] = last_key

    found_sources = {item.get("source") for item in found_items}
    if {"WAF", "ALB", "FALCO"}.issubset(found_sources):
        has_eligible_waf_evidence = any(
            item.get("source") == "WAF" and item.get("block_candidate") is True
            for item in found_items
        )
        if has_eligible_waf_evidence:
            enforce_correlated_ip_block(candidate_ip)
        return "CORRELATED_3_SOURCE"
    if {"WAF", "ALB"}.issubset(found_sources):
        return "CORRELATED"
    if len(found_sources) >= 2:
        return "PARTIAL_CORRELATION"
    return "PENDING_CORRELATION"


def parse_alb_target_ip(line):
    """Extract the target IP from the ALB access-log target:port field."""
    try:
        fields = shlex.split(line)
        if len(fields) < 5 or fields[4] == "-":
            return None
        endpoint = fields[4]
        ip_text, separator, port = endpoint.rpartition(":")
        if not separator or not port.isdigit():
            return None
        candidate_ip = ipaddress.ip_address(ip_text)
        if isinstance(candidate_ip, ipaddress.IPv4Address) and candidate_ip.is_private:
            return candidate_ip
    except (ValueError, IndexError):
        pass
    return None


def store_alb_target_mapping(target_ip, client_ip, timestamp_ms):
    """Store ALB-verified client IP keyed by the actual EKS target Pod IP."""
    if correlation_table is None or timestamp_ms is None:
        return "MAPPING_NOT_STORED"
    timestamp_ms = int(timestamp_ms)
    correlation_table.put_item(
        Item={
            "source_ip": str(target_ip),
            "event_key": f"{timestamp_ms:013d}#ALB_TARGET#{uuid.uuid4().hex}",
            "source": "ALB_TARGET",
            "client_ip": str(client_ip),
            "event_timestamp_ms": timestamp_ms,
            "expires_at": int(datetime.now(timezone.utc).timestamp()) + CORRELATION_TTL_SECONDS,
        }
    )
    return "MAPPING_STORED"


def lookup_alb_client_ip(target_ip, timestamp_ms):
    """Return an ALB-attributed client IP only for a unique target/time match."""
    if correlation_table is None:
        return None, "DYNAMODB_NOT_CONFIGURED"
    if not target_ip or timestamp_ms is None:
        return None, "MISSING_TARGET_OR_TIMESTAMP"

    timestamp_ms = int(timestamp_ms)
    start_key = f"{max(0, timestamp_ms - FALCO_ALB_MAPPING_WINDOW_MS):013d}#"
    end_key = f"{timestamp_ms + FALCO_ALB_MAPPING_WINDOW_MS:013d}#\uffff"
    query_args = {
        "KeyConditionExpression": (
            Key("source_ip").eq(str(target_ip))
            & Key("event_key").between(start_key, end_key)
        )
    }
    client_ips = set()
    while True:
        response = correlation_table.query(**query_args)
        for item in response.get("Items", []):
            if item.get("source") == "ALB_TARGET" and item.get("client_ip"):
                client_ips.add(item["client_ip"])
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_args["ExclusiveStartKey"] = last_key

    if len(client_ips) == 1:
        return next(iter(client_ips)), "UNIQUE_ALB_TARGET_MATCH"
    if not client_ips:
        return None, "NO_ALB_TARGET_MATCH"
    return None, "AMBIGUOUS_ALB_TARGET_MATCH"


def store_falco_target_event(target_ip, timestamp_ms, pod_name=None):
    """Persist the Falco accept event until its delayed ALB log arrives."""
    if correlation_table is None or timestamp_ms is None:
        return "FALCO_TARGET_NOT_STORED"
    timestamp_ms = int(timestamp_ms)
    correlation_table.put_item(
        Item={
            "source_ip": str(target_ip),
            "event_key": f"{timestamp_ms:013d}#FALCO_TARGET#{uuid.uuid4().hex}",
            "source": "FALCO_TARGET",
            "pod_name": pod_name or "unknown",
            "event_timestamp_ms": timestamp_ms,
            "expires_at": int(datetime.now(timezone.utc).timestamp()) + CORRELATION_TTL_SECONDS,
        }
    )
    return "FALCO_TARGET_STORED"


def attribute_falco_events_for_alb_target(target_ip, timestamp_ms):
    """Join delayed ALB records to Falco target events only for a unique client."""
    if correlation_table is None or timestamp_ms is None:
        return {"status": "DYNAMODB_NOT_CONFIGURED", "correlated_falco_events": 0}
    timestamp_ms = int(timestamp_ms)
    start_key = f"{max(0, timestamp_ms - FALCO_ALB_MAPPING_WINDOW_MS):013d}#"
    end_key = f"{timestamp_ms + FALCO_ALB_MAPPING_WINDOW_MS:013d}#\uffff"
    query_args = {
        "KeyConditionExpression": (
            Key("source_ip").eq(str(target_ip))
            & Key("event_key").between(start_key, end_key)
        )
    }
    records = []
    while True:
        response = correlation_table.query(**query_args)
        records.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        query_args["ExclusiveStartKey"] = last_key

    client_ips = {
        item.get("client_ip") for item in records
        if item.get("source") == "ALB_TARGET" and item.get("client_ip")
    }
    falco_events = [
        item for item in records if item.get("source") == "FALCO_TARGET"
    ]
    if not falco_events:
        return {"status": "NO_FALCO_TARGET_EVENT", "correlated_falco_events": 0}
    if len(client_ips) != 1:
        return {
            "status": "AMBIGUOUS_ALB_CLIENTS" if client_ips else "NO_ALB_CLIENT_MAPPING",
            "correlated_falco_events": 0,
        }

    client_ip = next(iter(client_ips))
    try:
        parsed_client_ip = ipaddress.ip_address(client_ip)
    except ValueError:
        return {"status": "INVALID_ALB_CLIENT_IP", "correlated_falco_events": 0}
    if not isinstance(parsed_client_ip, ipaddress.IPv4Address):
        return {"status": "INVALID_ALB_CLIENT_IP", "correlated_falco_events": 0}
    if validate_public_ip(parsed_client_ip) != "DRY_RUN_CANDIDATE":
        return {"status": "ALB_CLIENT_NOT_ELIGIBLE", "correlated_falco_events": 0}

    correlated = 0
    seen_timestamps = set()
    for item in falco_events:
        falco_ts = int(item.get("event_timestamp_ms", 0))
        if not falco_ts or falco_ts in seen_timestamps:
            continue
        seen_timestamps.add(falco_ts)
        correlate_event("FALCO", parsed_client_ip, falco_ts)
        correlated += 1
    return {
        "status": "UNIQUE_ALB_CLIENT_TEMPORAL_MATCH",
        "client_ip": str(parsed_client_ip),
        "correlated_falco_events": correlated,
    }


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

    event_timestamp_ms = parse_falco_timestamp_ms(body, output_fields)
    rule_name = body.get("rule", "")

    if rule_name == "LinkTicket Inbound Connection Accepted":
        # fd.cip is the immediate TCP peer (normally an internal ALB address),
        # never the Internet client. Resolve the client through ALB access logs.
        target_ip_text = output_fields.get("container.ip")
        try:
            target_ip = ipaddress.ip_address(str(target_ip_text))
            if not isinstance(target_ip, ipaddress.IPv4Address) or not target_ip.is_private:
                raise ValueError("Falco target is not a private IPv4 address")
        except ValueError:
            base_log["decision"] = "INVALID_FALCO_TARGET_IP"
            log_result(base_log)
            return

        store_falco_target_event(
            target_ip, event_timestamp_ms, output_fields.get("k8s.pod.name")
        )
        client_ip_text, attribution_status = lookup_alb_client_ip(
            target_ip, event_timestamp_ms
        )
        base_log["falco_target_ip"] = str(target_ip)
        base_log["source_ip_attribution"] = attribution_status
        if not client_ip_text:
            base_log["decision"] = attribution_status
            log_result(base_log)
            return
        candidate_ip = ipaddress.ip_address(client_ip_text)
        source_field = "ALB_ACCESS_LOG.target:port->client:port"
    else:
        candidate_ip, source_field = find_candidate_ip(body, output_fields)
        if candidate_ip is None:
            base_log["decision"] = "NO_SOURCE_IP"
            log_result(base_log)
            return

    base_log["candidate_ipv4"] = str(candidate_ip)
    base_log["source_ip_field"] = source_field

    ip_decision = validate_public_ip(candidate_ip)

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

    parsed_records = []
    for line in log_data.splitlines():
        if not line.strip():
            continue
        client_ip = parse_alb_client_ip(line)
        if client_ip is None:
            continue
        event_timestamp_ms = parse_alb_timestamp_ms(line)
        target_ip = parse_alb_target_ip(line)
        parsed_records.append((client_ip, event_timestamp_ms, target_ip))

    # First persist every target/client tuple in this S3 object. This avoids
    # treating the first line as unique before later lines in the same file
    # reveal another client using the same target Pod in the same time window.
    for client_ip, event_timestamp_ms, target_ip in parsed_records:
        if target_ip is not None and event_timestamp_ms is not None:
            store_alb_target_mapping(target_ip, client_ip, event_timestamp_ms)

    processed = 0
    seen_falco_joins = set()
    for client_ip, event_timestamp_ms, target_ip in parsed_records:
        ip_decision = validate_public_ip(client_ip)
        correlation_status = (
            correlate_event("ALB", client_ip, event_timestamp_ms)
            if ip_decision == "DRY_RUN_CANDIDATE"
            and event_timestamp_ms is not None
            else "NOT_ELIGIBLE"
        )
        target_join = {"status": "NO_TARGET_MAPPING", "correlated_falco_events": 0}
        if target_ip is not None and event_timestamp_ms is not None:
            join_key = (str(target_ip), int(event_timestamp_ms))
            if join_key not in seen_falco_joins:
                target_join = attribute_falco_events_for_alb_target(
                    target_ip, event_timestamp_ms
                )
                seen_falco_joins.add(join_key)

        log_result({
            "message": "SOAR_ALB_ACCESS_LOG_PROCESSED",
            "source": "ALB_ACCESS_LOG",
            "source_ip_attribution": "verified_alb_access_log",
            "source_ip_field": "client:port",
            "candidate_ipv4": str(client_ip),
            "target_pod_ip": str(target_ip) if target_ip else None,
            "falco_target_join": target_join,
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

        # BLOCK 이벤트의 최상위 종료 규칙 수집
        terminating_rule_id = waf_log.get("terminatingRuleId")
        if action == "BLOCK" and terminating_rule_id:
            matched_rules.append(terminating_rule_id)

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
            correlate_event(
                "WAF",
                parsed_ip,
                waf_log.get("timestamp"),
                block_candidate=(block_eligibility == "REQUIRES_CORRELATION"),
            )
            if (
                parsed_ip is not None
                and ip_decision == "DRY_RUN_CANDIDATE"
                and waf_log.get("timestamp") is not None
            )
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
