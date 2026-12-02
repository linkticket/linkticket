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
RESTORE_REQUEST_ANNOTATION = "security.linkticket.io/restore-requested"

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


def quarantine_pod(core_api, pod, evidence_collected=False):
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

    if current_app != QUARANTINED_APP_VALUE:
        if original_app is None:
            patch_annotations[ORIGINAL_APP_ANNOTATION] = (
                current_app if current_app is not None
                else ORIGINAL_APP_ABSENT
            )

        patch_labels[APP_LABEL] = QUARANTINED_APP_VALUE

    elif original_app is None:
        logger.error(
            "Original app label cannot be recovered: "
            "namespace=%s pod=%s",
            namespace,
            pod_name,
        )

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
        "Pod quarantined: namespace=%s pod=%s uid=%s",
        namespace,
        pod_name,
        pod_uid,
    )

def restore_pod(core_api, pod):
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

    original_app = annotations.get(ORIGINAL_APP_ANNOTATION)

    if original_app is None:
        raise RuntimeError("Original app label information is missing")

    if annotations.get(RESTORE_REQUEST_ANNOTATION) != "true":
        raise RuntimeError("Restore approval is missing")

    patch_labels = {
        QUARANTINE_LABEL: None,
        QUARANTINE_UID_LABEL: None,
    }

    if original_app == ORIGINAL_APP_ABSENT:
        patch_labels[APP_LABEL] = None
    else:
        patch_labels[APP_LABEL] = original_app

    patch_annotations = {
        ORIGINAL_APP_ANNOTATION: None,
        EVIDENCE_UID_ANNOTATION: None,
        RESTORE_REQUEST_ANNOTATION: None,
    }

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
        "Pod restored: namespace=%s pod=%s uid=%s",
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

    if annotations.get(EVIDENCE_UID_ANNOTATION) == pod_uid:
        logger.info(
            "Evidence already collected: namespace=%s pod=%s uid=%s",
            namespace,
            pod_name,
            pod_uid,
        )
        quarantine_pod(core_api, pod)
        return

    logger.warning(
        "Collecting evidence before quarantine: namespace=%s pod=%s uid=%s",
        namespace,
        pod_name,
        pod_uid,
    )

    evidence = collect_evidence(core_api, networking_api, pod)

    # If upload fails, quarantine is not performed.
    # The next polling cycle retries the same Pod UID.
    upload_evidence(evidence, namespace, pod_name, pod_uid)

    # Mark evidence collection and quarantine in one Pod patch.
    quarantine_pod(core_api, pod, evidence_collected=True)


def inspect_quarantined_pods(core_api, networking_api):
    pods = core_api.list_namespaced_pod(namespace=TARGET_NAMESPACE)

    for pod in pods.items:
        if not is_target_pod(pod):
            continue

        annotations = pod.metadata.annotations or {}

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
            process_quarantine_candidate(core_api, networking_api, pod)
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
