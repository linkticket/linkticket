
import logging
import os
import signal
import time

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)

logger = logging.getLogger("linkticket-quarantine-controller")

TARGET_NAMESPACE = os.getenv("TARGET_NAMESPACE", "linkticket")

QUARANTINE_LABEL = "security.linkticket.io/quarantine"
QUARANTINE_VALUE = "true"

QUARANTINE_UID_LABEL = "security.linkticket.io/quarantine-uid"

ORIGINAL_APP_ANNOTATION = "security.linkticket.io/original-app"
ORIGINAL_APP_ABSENT = "__absent__"

APP_LABEL = "app"
QUARANTINED_APP_VALUE = "quarantined"

running = True
POLL_INTERVAL_SECONDS = max(
    1,
    int(os.getenv("POLL_INTERVAL_SECONDS", "10")),
)


def load_kubernetes_config():
    """
    Load in-cluster configuration when running inside Kubernetes.
    Otherwise, use the local kubeconfig for development.
    """
    try:
        config.load_incluster_config()
        logger.info("Loaded in-cluster Kubernetes configuration")
    except config.ConfigException:
        config.load_kube_config()
        logger.info("Loaded local kubeconfig")


def is_target_pod(pod):
    labels = pod.metadata.labels or {}

    if labels.get(QUARANTINE_LABEL) != QUARANTINE_VALUE:
        return False

    if pod.metadata.deletion_timestamp is not None:
        return False

    return True


def quarantine_pod(core_api, pod):
    """
    Quarantine a Pod by:
    1. Preserving its original app label in an annotation.
    2. Changing app to quarantined.
    3. Recording its Pod UID.

    NetworkPolicies are managed separately.
    """
    pod_name = pod.metadata.name
    namespace = pod.metadata.namespace
    pod_uid = pod.metadata.uid

    labels = pod.metadata.labels or {}
    annotations = pod.metadata.annotations or {}

    if not pod_uid:
        logger.warning(
            "Pod UID is missing: namespace=%s pod=%s",
            namespace,
            pod_name,
        )
        return

    patch_labels = {}
    patch_annotations = {}

    current_app = labels.get(APP_LABEL)
    original_app = annotations.get(ORIGINAL_APP_ANNOTATION)

    # Preserve the original app label before changing it.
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

    # Record the exact Pod UID.
    if labels.get(QUARANTINE_UID_LABEL) != pod_uid:
        patch_labels[QUARANTINE_UID_LABEL] = pod_uid

    if not patch_labels and not patch_annotations:
        return

    body = {
        "metadata": {
            "labels": patch_labels,
            "annotations": patch_annotations,
        }
    }

    try:
        core_api.patch_namespaced_pod(
            name=pod_name,
            namespace=namespace,
            body=body,
        )

        logger.warning(
            "Pod quarantined: namespace=%s pod=%s uid=%s "
            "original_app=%s",
            namespace,
            pod_name,
            pod_uid,
            original_app or current_app or ORIGINAL_APP_ABSENT,
        )

    except ApiException as exc:
        logger.error(
            "Failed to quarantine Pod: namespace=%s pod=%s "
            "status=%s reason=%s",
            namespace,
            pod_name,
            exc.status,
            exc.reason,
        )
        raise


def inspect_quarantined_pods(core_api):
    """
    Inspect Pods in the target namespace only.
    Process Pods marked by Falco Talon.
    """
    pods = core_api.list_namespaced_pod(
        namespace=TARGET_NAMESPACE,
    )

    for pod in pods.items:
        if not is_target_pod(pod):
            continue

        logger.warning(
            "Quarantine candidate detected: namespace=%s pod=%s uid=%s",
            pod.metadata.namespace,
            pod.metadata.name,
            pod.metadata.uid,
        )

        quarantine_pod(core_api, pod)


def shutdown(signum, frame):
    global running
    logger.info("Received shutdown signal: %s", signum)
    running = False


def main():
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    load_kubernetes_config()

    core_api = client.CoreV1Api()

    logger.info(
        "LinkTicket Quarantine Controller started: namespace=%s",
        TARGET_NAMESPACE,
    )

    while running:
        try:
            inspect_quarantined_pods(core_api)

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
