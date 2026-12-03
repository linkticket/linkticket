import json
import logging
import os
import signal
import time
from datetime import datetime, timezone

import boto3
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)

logger = logging.getLogger("linkticket-quarantine-controller")

TARGET_NAMESPACE = os.getenv("TARGET_NAMESPACE", "linkticket")
EVIDENCE_S3_BUCKET = os.getenv("EVIDENCE_S3_BUCKET", "")
EVIDENCE_S3_PREFIX = os.getenv("EVIDENCE_S3_PREFIX", "quarantine").strip("/")
AWS_REGION = os.getenv("AWS_REGION", "ap-northeast-2")

QUARANTINE_LABEL = "security.linkticket.io/quarantine"
QUARANTINE_VALUE = "true"
QUARANTINE_UID_LABEL = "security.linkticket.io/quarantine-uid"

ORIGINAL_APP_ANNOTATION = "security.linkticket.io/original-app"
ORIGINAL_APP_ABSENT = "__absent__"
EVIDENCE_UID_ANNOTATION = "security.linkticket.io/evidence-collected-uid"
EVICTION_RETRY_AFTER_ANNOTATION = "security.linkticket.io/eviction-retry-after"
EVICTION_RETRY_COUNT_ANNOTATION = "security.linkticket.io/eviction-retry-count"
RESTORE_REQUEST_ANNOTATION = "security.linkticket.io/restore-requested"
FORENSIC_HOLD_ANNOTATION = "security.linkticket.io/forensic-hold"

APP_LABEL = "app"
QUARANTINED_APP_VALUE = "quarantined"

LOG_TAIL_LINES = max(1, int(os.getenv("LOG_TAIL_LINES", "1000")))

running = True
POLL_INTERVAL_SECONDS = max(
    1,
    int(os.getenv("POLL_INTERVAL_SECONDS", "10")),
)


def load_kubernetes_config():
    try:
        config.load_incluster_config()
        logger.info("Loaded in-cluster Kubernetes configuration")
    except config.ConfigException:
        config.load_kube_config()
        logger.info("Loaded local kubeconfig")


def get_pod_owner(pod):
    """Return the direct controller owner reference."""
    owner_references = pod.metadata.owner_references or []

    for owner in owner_references:
        if owner.controller:
            return {
                "kind": owner.kind,
                "name": owner.name,
                "uid": owner.uid,
            }

    return None


def resolve_target_replicaset(apps_api, target_pod):
    """Resolve the unique ReplicaSet from stable Pod template labels."""
    labels = target_pod.metadata.labels or {}
    namespace = target_pod.metadata.namespace

    required = [
        "pod-template-hash",
        "app.kubernetes.io/instance",
        "app",
    ]
    if any(not labels.get(key) for key in required):
        raise RuntimeError("Target Pod is missing ReplicaSet identity labels")

    target_hash = labels["pod-template-hash"]
    target_instance = labels["app.kubernetes.io/instance"]
    target_component = labels.get("app.kubernetes.io/component")

    replica_sets = apps_api.list_namespaced_replica_set(
        namespace=namespace
    )

    matches = []

    for rs in replica_sets.items:
        template = rs.spec.template.metadata.labels or {}
        selector = rs.spec.selector.match_labels or {}

        if template.get("pod-template-hash") != target_hash:
            continue
        if template.get("app.kubernetes.io/instance") != target_instance:
            continue
        if target_component and template.get(
            "app.kubernetes.io/component"
        ) != target_component:
            continue

        original_app = template.get(APP_LABEL)
        if not original_app or original_app == QUARANTINED_APP_VALUE:
            continue

        # Require the ReplicaSet selector to identify this exact template.
        if selector.get("pod-template-hash") != target_hash:
            continue
        if selector.get("app.kubernetes.io/instance") != target_instance:
            continue
        if selector.get(APP_LABEL) != original_app:
            continue

        matches.append(rs)

    if len(matches) != 1:
        raise RuntimeError(
            "Expected exactly one matching ReplicaSet; "
            f"found {len(matches)} for Pod {namespace}/{target_pod.metadata.name}"
        )

    return matches[0]


def find_same_node_replica_pods(core_api, target_pod, apps_api=None):
    """Find normal sibling Pods on the target Pod's node."""
    target_uid = target_pod.metadata.uid
    node_name = target_pod.spec.node_name

    if not target_uid or not node_name:
        return []

    # Compatibility path for existing unit tests and older callers.
    if apps_api is None:
        target_owner = get_pod_owner(target_pod)
        if not target_owner or target_owner["kind"] != "ReplicaSet":
            return []
        if not target_owner["uid"]:
            return []

        pods = core_api.list_namespaced_pod(
            namespace=target_pod.metadata.namespace
        )
        candidates = []

        for pod in pods.items:
            if pod.metadata.uid == target_uid:
                continue
            if pod.metadata.deletion_timestamp is not None:
                continue
            if pod.spec.node_name != node_name or is_target_pod(pod):
                continue

            owner = get_pod_owner(pod)
            if owner and owner["kind"] == "ReplicaSet":
                if owner["uid"] == target_owner["uid"]:
                    candidates.append(pod)

        return candidates

    replica_set = resolve_target_replicaset(apps_api, target_pod)
    selector = replica_set.spec.selector.match_labels or {}

    if not selector:
        raise RuntimeError("ReplicaSet selector is empty")

    label_selector = ",".join(
        f"{key}={value}" for key, value in sorted(selector.items())
    )

    pods = core_api.list_namespaced_pod(
        namespace=target_pod.metadata.namespace,
        label_selector=label_selector,
    )

    candidates = []

    for pod in pods.items:
        if pod.metadata.uid == target_uid:
            continue
        if pod.metadata.deletion_timestamp is not None:
            continue
        if pod.spec.node_name != node_name:
            continue
        if is_target_pod(pod):
            continue

        pod_labels = pod.metadata.labels or {}
        if any(pod_labels.get(k) != v for k, v in selector.items()):
            continue

        owner = get_pod_owner(pod)
        if not owner or owner["kind"] != "ReplicaSet":
            continue
        if owner["uid"] != replica_set.metadata.uid:
            continue

        candidates.append(pod)

    return candidates


def evict_same_node_replica_pods(core_api, target_pod, apps_api=None):
    """
    Evict normal sibling Pods only after the target node is cordoned.
    Kubernetes Eviction API enforces matching PodDisruptionBudgets.
    PDB rejection uses exponential retry backoff.
    """
    if not is_target_pod(target_pod):
        raise RuntimeError("Target Pod is not quarantined")

    if not target_pod.metadata.uid:
        raise RuntimeError("Target Pod UID is missing")

    node_name = target_pod.spec.node_name
    if not node_name:
        raise RuntimeError("Target Pod node is missing")

    annotations = target_pod.metadata.annotations or {}

    retry_after = annotations.get(EVICTION_RETRY_AFTER_ANNOTATION)
    if retry_after:
        try:
            retry_after_epoch = int(retry_after)
        except (TypeError, ValueError):
            raise RuntimeError("Invalid eviction retry-after annotation")

        if datetime.now(timezone.utc).timestamp() < retry_after_epoch:
            logger.info(
                "Eviction retry is deferred: namespace=%s pod=%s retry_after=%s",
                target_pod.metadata.namespace,
                target_pod.metadata.name,
                retry_after,
            )
            return []

    node = core_api.read_node(name=node_name)
    if not node.spec.unschedulable:
        raise RuntimeError(f"Target node is not cordoned: {node_name}")

    candidates = find_same_node_replica_pods(
        core_api,
        target_pod,
        apps_api,
    )

    evicted = []
    deferred = False

    for pod in candidates:
        eviction = client.V1Eviction(
            metadata=client.V1ObjectMeta(
                name=pod.metadata.name,
                namespace=pod.metadata.namespace,
            )
        )

        try:
            core_api.create_namespaced_pod_eviction(
                name=pod.metadata.name,
                namespace=pod.metadata.namespace,
                body=eviction,
            )
        except ApiException as exc:
            if exc.status == 429:
                try:
                    retry_count = int(
                        annotations.get(EVICTION_RETRY_COUNT_ANNOTATION, "0")
                    )
                except (TypeError, ValueError):
                    retry_count = 0

                retry_count += 1
                delay_seconds = min(
                    30 * (2 ** (retry_count - 1)),
                    300,
                )
                retry_after_epoch = int(
                    datetime.now(timezone.utc).timestamp()
                ) + delay_seconds

                core_api.patch_namespaced_pod(
                    name=target_pod.metadata.name,
                    namespace=target_pod.metadata.namespace,
                    body={
                        "metadata": {
                            "annotations": {
                                EVICTION_RETRY_COUNT_ANNOTATION: str(retry_count),
                                EVICTION_RETRY_AFTER_ANNOTATION: str(
                                    retry_after_epoch
                                ),
                            }
                        }
                    },
                )

                deferred = True
                logger.warning(
                    "Eviction deferred by PodDisruptionBudget: "
                    "namespace=%s pod=%s retry_count=%s delay_seconds=%s",
                    pod.metadata.namespace,
                    pod.metadata.name,
                    retry_count,
                    delay_seconds,
                )
                break
            raise

        evicted.append(pod.metadata.name)

        logger.warning(
            "Replica Pod eviction requested: namespace=%s pod=%s node=%s",
            pod.metadata.namespace,
            pod.metadata.name,
            node_name,
        )

    if not deferred and (
        EVICTION_RETRY_AFTER_ANNOTATION in annotations
        or EVICTION_RETRY_COUNT_ANNOTATION in annotations
    ):
        core_api.patch_namespaced_pod(
            name=target_pod.metadata.name,
            namespace=target_pod.metadata.namespace,
            body={
                "metadata": {
                    "annotations": {
                        EVICTION_RETRY_AFTER_ANNOTATION: None,
                        EVICTION_RETRY_COUNT_ANNOTATION: None,
                    }
                }
            },
        )

    return evicted

def is_target_pod(pod):
    labels = pod.metadata.labels or {}

    return (
        labels.get(QUARANTINE_LABEL) == QUARANTINE_VALUE
        and pod.metadata.deletion_timestamp is None
    )


def collect_container_logs(core_api, pod):
    result = {}
    statuses = pod.status.container_statuses or []
    previous_statuses = pod.status.init_container_statuses or []
    containers = list(pod.spec.containers or [])
    containers.extend(pod.spec.init_containers or [])

    for container in containers:
        name = container.name
        try:
            result[name] = {
                "current": core_api.read_namespaced_pod_log(
                    name=pod.metadata.name,
                    namespace=pod.metadata.namespace,
                    container=name,
                    tail_lines=LOG_TAIL_LINES,
                    timestamps=True,
                )
            }
        except ApiException as exc:
            result.setdefault(name, {})["current_error"] = (
                f"HTTP {exc.status}: {exc.reason}"
            )

    for status in statuses + previous_statuses:
        if not status.restart_count:
            continue

        name = status.name
        try:
            result.setdefault(name, {})["previous"] = (
                core_api.read_namespaced_pod_log(
                    name=pod.metadata.name,
                    namespace=pod.metadata.namespace,
                    container=name,
                    previous=True,
                    tail_lines=LOG_TAIL_LINES,
                    timestamps=True,
                )
            )
        except ApiException as exc:
            result.setdefault(name, {})["previous_error"] = (
                f"HTTP {exc.status}: {exc.reason}"
            )

    return result


def collect_evidence(core_api, networking_api, pod):
    namespace = pod.metadata.namespace
    pod_uid = pod.metadata.uid

    events = core_api.list_namespaced_event(namespace=namespace)
    related_events = [
        client.ApiClient().sanitize_for_serialization(event)
        for event in events.items
        if event.involved_object and event.involved_object.uid == pod_uid
    ]

    services = core_api.list_namespaced_service(namespace=namespace)
    network_policies = networking_api.list_namespaced_network_policy(
        namespace=namespace
    )

    return {
        "schema_version": "1.0",
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "incident": {
            "namespace": namespace,
            "pod_name": pod.metadata.name,
            "pod_uid": pod_uid,
        },
        "pod": client.ApiClient().sanitize_for_serialization(pod),
        "container_logs": collect_container_logs(core_api, pod),
        "related_events": related_events,
        "services": [
            client.ApiClient().sanitize_for_serialization(item)
            for item in services.items
        ],
        "network_policies": [
            client.ApiClient().sanitize_for_serialization(item)
            for item in network_policies.items
        ],
    }


def upload_evidence(evidence, namespace, pod_name, pod_uid):
    if not EVIDENCE_S3_BUCKET:
        raise RuntimeError("EVIDENCE_S3_BUCKET is not configured")

    s3 = boto3.client("s3", region_name=AWS_REGION)
    key = (
        f"{EVIDENCE_S3_PREFIX}/{namespace}/{pod_name}/"
        f"{pod_uid}/evidence.json"
    )

    body = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")

    s3.put_object(
        Bucket=EVIDENCE_S3_BUCKET,
        Key=key,
        Body=body,
        ContentType="application/json",
        ServerSideEncryption="AES256",
    )

    logger.warning(
        "Evidence uploaded: bucket=%s key=%s bytes=%s",
        EVIDENCE_S3_BUCKET,
        key,
        len(body),
    )


def quarantine_pod(core_api, pod, evidence_collected=False, apps_api=None):
    pod_name = pod.metadata.name
    namespace = pod.metadata.namespace
    pod_uid = pod.metadata.uid

    labels = pod.metadata.labels or {}
    annotations = pod.metadata.annotations or {}

    if not pod_uid:
        raise RuntimeError(
            f"Pod UID is missing: namespace={namespace} pod={pod_name}"
        )

    patch_labels = {}
    patch_annotations = {}

    current_app = labels.get(APP_LABEL)
    original_app = annotations.get(ORIGINAL_APP_ANNOTATION)

    if original_app is None and current_app == QUARANTINED_APP_VALUE:
        if apps_api is None:
            raise RuntimeError(
                "Original app label is missing and ReplicaSet lookup is unavailable"
            )

        replica_set = resolve_target_replicaset(apps_api, pod)
        original_app = (
            replica_set.spec.template.metadata.labels or {}
        ).get(APP_LABEL)

        if not original_app or original_app == QUARANTINED_APP_VALUE:
            raise RuntimeError("Cannot safely recover original app label")

        patch_annotations[ORIGINAL_APP_ANNOTATION] = original_app

    elif original_app is None:
        patch_annotations[ORIGINAL_APP_ANNOTATION] = (
            current_app if current_app is not None else ORIGINAL_APP_ABSENT
        )

    if current_app != QUARANTINED_APP_VALUE:
        patch_labels[APP_LABEL] = QUARANTINED_APP_VALUE

    if labels.get(QUARANTINE_UID_LABEL) != pod_uid:
        patch_labels[QUARANTINE_UID_LABEL] = pod_uid

    if evidence_collected:
        patch_annotations[EVIDENCE_UID_ANNOTATION] = pod_uid

    if not patch_labels and not patch_annotations:
        return

    body = {
        "metadata": {
            "labels": patch_labels,
            "annotations": patch_annotations,
        }
    }

    core_api.patch_namespaced_pod(
        name=pod_name,
        namespace=namespace,
        body=body,
    )

    logger.warning(
        "Pod quarantine metadata updated: namespace=%s pod=%s uid=%s",
        namespace,
        pod_name,
        pod_uid,
    )

def restore_pod(core_api, pod):
    """
    Approve forensic preservation without releasing the quarantined Pod.
    A compromised Pod must never be returned to service by label restoration.
    """
    pod_name = pod.metadata.name
    namespace = pod.metadata.namespace
    pod_uid = pod.metadata.uid

    labels = pod.metadata.labels or {}
    annotations = pod.metadata.annotations or {}

    if not pod_uid:
        raise RuntimeError("Pod UID is missing")

    if labels.get(QUARANTINE_UID_LABEL) != pod_uid:
        raise RuntimeError("Quarantine Pod UID mismatch")

    if labels.get(QUARANTINE_LABEL) != QUARANTINE_VALUE:
        raise RuntimeError("Pod is not quarantined")

    if labels.get(APP_LABEL) != QUARANTINED_APP_VALUE:
        raise RuntimeError("Pod app label is not quarantined")

    if annotations.get(RESTORE_REQUEST_ANNOTATION) != "true":
        raise RuntimeError("Restore approval is missing")

    if annotations.get(EVIDENCE_UID_ANNOTATION) != pod_uid:
        raise RuntimeError("Evidence collection is not confirmed for this Pod UID")

    body = {
        "metadata": {
            "annotations": {
                FORENSIC_HOLD_ANNOTATION: "true",
                RESTORE_REQUEST_ANNOTATION: None,
            }
        }
    }

    core_api.patch_namespaced_pod(
        name=pod_name,
        namespace=namespace,
        body=body,
    )

    logger.warning(
        "Pod placed on forensic hold; quarantine preserved: "
        "namespace=%s pod=%s uid=%s",
        namespace,
        pod_name,
        pod_uid,
    )
def process_quarantine_candidate(core_api, networking_api, pod):
    namespace = pod.metadata.namespace
    pod_name = pod.metadata.name
    pod_uid = pod.metadata.uid
    annotations = pod.metadata.annotations or {}

    if not pod_uid:
        logger.error(
            "Skipping Pod without UID: namespace=%s pod=%s",
            namespace,
            pod_name,
        )
        return

    if annotations.get(FORENSIC_HOLD_ANNOTATION) == "true":
        logger.info(
            "Skipping Pod under forensic hold: namespace=%s pod=%s uid=%s",
            namespace,
            pod_name,
            pod_uid,
        )
        return

    if annotations.get(EVIDENCE_UID_ANNOTATION) != pod_uid:
        logger.warning(
            "Collecting evidence: namespace=%s pod=%s uid=%s",
            namespace,
            pod_name,
            pod_uid,
        )

        evidence = collect_evidence(
            core_api,
            networking_api,
            pod,
        )

        # S3 업로드가 실패하면 예외가 발생하므로 삭제 단계로 진행하지 않는다.
        upload_evidence(
            evidence,
            namespace,
            pod_name,
            pod_uid,
        )

        # 업로드 성공 후 동일 UID의 증거 수집 완료 표시
        core_api.patch_namespaced_pod(
            name=pod_name,
            namespace=namespace,
            body={
                "metadata": {
	            "resourceVersion": pod.metadata.resource_version,
                    "annotations": {
                        EVIDENCE_UID_ANNOTATION: pod_uid,
                    }
                }
            },
        )

        logger.info(
            "Evidence upload and annotation completed: "
            "namespace=%s pod=%s uid=%s",
            namespace,
            pod_name,
            pod_uid,
        )
    else:
        logger.info(
            "Evidence already collected; retrying deletion: "
            "namespace=%s pod=%s uid=%s",
            namespace,
            pod_name,
            pod_uid,
        )

    # 현재 Pod UID와 일치하는 경우에만 삭제
    delete_options = client.V1DeleteOptions(
        preconditions=client.V1Preconditions(uid=pod_uid)
    )

    try:
        core_api.delete_namespaced_pod(
            name=pod_name,
            namespace=namespace,
            body=delete_options,
        )
        logger.warning(
            "Quarantined Pod deletion requested: "
            "namespace=%s pod=%s uid=%s",
            namespace,
            pod_name,
            pod_uid,
        )

    except ApiException as exc:
        if exc.status == 404:
            logger.info(
                "Pod already deleted: namespace=%s pod=%s uid=%s",
                namespace,
                pod_name,
                pod_uid,
            )
            return

        if exc.status == 409:
            logger.error(
                "Pod UID precondition conflict; deletion skipped: "
                "namespace=%s pod=%s uid=%s",
                namespace,
                pod_name,
                pod_uid,
            )
            return

        raise

def inspect_quarantined_pods(core_api, networking_api):
    pods = core_api.list_namespaced_pod(namespace=TARGET_NAMESPACE)

    for pod in pods.items:
        if not is_target_pod(pod):
            continue

        annotations = pod.metadata.annotations or {}

        if annotations.get(FORENSIC_HOLD_ANNOTATION) == "true":
            logger.info(
                "Skipping Pod under forensic hold: namespace=%s pod=%s uid=%s",
                pod.metadata.namespace,
                pod.metadata.name,
                pod.metadata.uid,
            )
            continue

        if annotations.get(RESTORE_REQUEST_ANNOTATION) == "true":
            try:
                restore_pod(core_api, pod)
            except Exception:
                logger.exception(
                    "Failed to restore Pod: namespace=%s pod=%s uid=%s",
                    pod.metadata.namespace,
                    pod.metadata.name,
                    pod.metadata.uid,
                )
            continue

        try:
            process_quarantine_candidate(
                core_api,
                networking_api,
                pod,
            )
        except Exception:
            logger.exception(
                "Failed to process quarantine candidate: "
                "namespace=%s pod=%s uid=%s",
                pod.metadata.namespace,
                pod.metadata.name,
                pod.metadata.uid,
            )
def shutdown(signum, frame):
    global running
    logger.info("Received shutdown signal: %s", signum)
    running = False


def main():
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    load_kubernetes_config()

    core_api = client.CoreV1Api()
    networking_api = client.NetworkingV1Api()
    logger.info(
        "LinkTicket Quarantine Controller started: "
        "namespace=%s evidence_bucket=%s",
        TARGET_NAMESPACE,
        EVIDENCE_S3_BUCKET or "(not configured)",
    )

    while running:
        try:
            inspect_quarantined_pods(core_api, networking_api)
        except ApiException as exc:
            logger.error(
                "Kubernetes API error: status=%s reason=%s",
                exc.status,
                exc.reason,
            )
        except Exception:
            logger.exception("Unexpected controller error")

        time.sleep(POLL_INTERVAL_SECONDS)

    logger.info("LinkTicket Quarantine Controller stopped")
if __name__ == "__main__":
    main()
