
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kubernetes.client.exceptions import ApiException

from controller import (
    APP_LABEL,
    ORIGINAL_APP_ANNOTATION,
    ORIGINAL_APP_ABSENT,
    QUARANTINE_LABEL,
    QUARANTINE_UID_LABEL,
    QUARANTINED_APP_VALUE,
    TARGET_NAMESPACE,
    inspect_quarantined_pods,
    is_target_pod,
    quarantine_pod,
)


def make_pod(
    labels=None,
    annotations=None,
    deletion_timestamp=None,
    uid="test-pod-uid",
):
    metadata = SimpleNamespace(
        name="test-pod",
        namespace=TARGET_NAMESPACE,
        uid=uid,
        labels=labels or {},
        annotations=annotations or {},
        deletion_timestamp=deletion_timestamp,
    )
    return SimpleNamespace(metadata=metadata)


# Quarantine label tests

def test_quarantine_label():
    pod = make_pod({QUARANTINE_LABEL: "true"})
    assert is_target_pod(pod) is True


def test_missing_label():
    pod = make_pod({})
    assert is_target_pod(pod) is False


def test_false_label():
    pod = make_pod({QUARANTINE_LABEL: "false"})
    assert is_target_pod(pod) is False


def test_deleting_pod():
    pod = make_pod(
        {QUARANTINE_LABEL: "true"},
        deletion_timestamp="2026-11-25",
    )
    assert is_target_pod(pod) is False


# Quarantine processing tests

def test_quarantine_changes_app_and_preserves_original():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    core_api = Mock()

    quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_called_once()

    call = core_api.patch_namespaced_pod.call_args
    body = call.kwargs["body"]

    assert call.kwargs["name"] == "test-pod"
    assert call.kwargs["namespace"] == TARGET_NAMESPACE

    assert body["metadata"]["labels"][APP_LABEL] == (
        QUARANTINED_APP_VALUE
    )

    assert body["metadata"]["labels"][QUARANTINE_UID_LABEL] == (
        "test-pod-uid"
    )

    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == "main"


def test_quarantine_booking_pod():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "booking",
    })

    core_api = Mock()

    quarantine_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert body["metadata"]["labels"][APP_LABEL] == "quarantined"
    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == "booking"


def test_already_quarantined_pod_is_not_patched_again():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "quarantined",
            QUARANTINE_UID_LABEL: "test-pod-uid",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
        },
    )

    core_api = Mock()

    quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()


def test_missing_original_app_is_recorded():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
    })

    core_api = Mock()

    quarantine_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert body["metadata"]["labels"][APP_LABEL] == "quarantined"
    assert body["metadata"]["annotations"][
        ORIGINAL_APP_ANNOTATION
    ] == ORIGINAL_APP_ABSENT


def test_missing_pod_uid_is_not_patched():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        uid=None,
    )

    core_api = Mock()

    with pytest.raises(RuntimeError, match="Pod UID is missing"):
        quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()

def test_raise_exception_when_patch_fails():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    core_api = Mock()
    core_api.patch_namespaced_pod.side_effect = ApiException(
        status=403,
        reason="Forbidden",
    )

    with pytest.raises(ApiException):
        quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_called_once()


# Namespace-scoped inspection test

def test_inspect_quarantined_pods():
    quarantined_pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    normal_pod = make_pod({
        APP_LABEL: "booking",
    })

    deleting_pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        deletion_timestamp="2026-11-25",
    )

    core_api = Mock()
    networking_api = Mock()

    core_api.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            quarantined_pod,
            normal_pod,
            deleting_pod,
        ]
    )

    with patch.object(controller, "process_quarantine_candidate") as process:
        inspect_quarantined_pods(core_api, networking_api)

    core_api.list_namespaced_pod.assert_called_once_with(
        namespace=TARGET_NAMESPACE,
    )

    process.assert_called_once_with(core_api, networking_api, quarantined_pod)

# Evidence collection and S3 upload tests

import controller
from unittest.mock import patch

def test_collect_container_logs():
    pod = make_pod()
    pod.status = SimpleNamespace(
        container_statuses=[
            SimpleNamespace(name="app", restart_count=1)
        ],
        init_container_statuses=[
            SimpleNamespace(name="init", restart_count=0)
        ],
    )
    pod.spec = SimpleNamespace(
        containers=[SimpleNamespace(name="app")],
        init_containers=[SimpleNamespace(name="init")],
    )

    core_api = Mock()
    core_api.read_namespaced_pod_log.side_effect = [
        "app-current-log",
        "init-current-log",
        "app-previous-log",
    ]

    result = controller.collect_container_logs(core_api, pod)

    assert result["app"]["current"] == "app-current-log"
    assert result["app"]["previous"] == "app-previous-log"
    assert result["init"]["current"] == "init-current-log"
    assert core_api.read_namespaced_pod_log.call_count == 3


def test_collect_evidence_includes_related_resources():
    pod = make_pod()
    pod.status = SimpleNamespace(
        container_statuses=[],
        init_container_statuses=[],
    )
    pod.spec = SimpleNamespace(
        containers=[],
        init_containers=[],
    )

    related_event = SimpleNamespace(
        involved_object=SimpleNamespace(uid="test-pod-uid")
    )
    unrelated_event = SimpleNamespace(
        involved_object=SimpleNamespace(uid="another-pod-uid")
    )
    service = SimpleNamespace(name="test-service")
    network_policy = SimpleNamespace(name="test-policy")

    core_api = Mock()
    core_api.list_namespaced_event.return_value.items = [
        related_event,
        unrelated_event,
    ]
    core_api.list_namespaced_service.return_value.items = [service]

    networking_api = Mock()
    networking_api.list_namespaced_network_policy.return_value.items = [
        network_policy
    ]

    with patch.object(controller.client, "ApiClient") as api_client:
        api_client.return_value.sanitize_for_serialization.side_effect = (
            lambda obj: {"serialized": True}
        )

        evidence = controller.collect_evidence(
            core_api,
            networking_api,
            pod,
        )

    assert evidence["schema_version"] == "1.0"
    assert evidence["incident"]["pod_uid"] == "test-pod-uid"
    assert len(evidence["related_events"]) == 1
    assert len(evidence["services"]) == 1
    assert len(evidence["network_policies"]) == 1
    assert "container_logs" in evidence
    assert "pod" in evidence


def test_upload_evidence_uses_expected_s3_location():
    evidence = {"schema_version": "1.0"}

    s3_client = Mock()

    with patch.object(controller, "EVIDENCE_S3_BUCKET", "test-evidence-bucket"), \
         patch.object(controller, "EVIDENCE_S3_PREFIX", "quarantine"), \
         patch.object(controller, "AWS_REGION", "ap-northeast-2"), \
         patch.object(controller.boto3, "client", return_value=s3_client):

        controller.upload_evidence(
            evidence,
            "linkticket",
            "test-pod",
            "test-pod-uid",
        )

    s3_client.put_object.assert_called_once()

    uploaded = s3_client.put_object.call_args.kwargs

    assert uploaded["Bucket"] == "test-evidence-bucket"
    assert uploaded["Key"] == (
        "quarantine/linkticket/test-pod/test-pod-uid/evidence.json"
    )
    assert uploaded["ContentType"] == "application/json"
    assert uploaded["ServerSideEncryption"] == "AES256"


def test_upload_failure_prevents_quarantine():
    pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    core_api = Mock()
    networking_api = Mock()

    with patch.object(
        controller,
        "collect_evidence",
        return_value={"schema_version": "1.0"},
    ), patch.object(
        controller,
        "upload_evidence",
        side_effect=RuntimeError("S3 upload failed"),
    ), patch.object(controller, "quarantine_pod") as quarantine:

        with pytest.raises(RuntimeError, match="S3 upload failed"):
            controller.process_quarantine_candidate(
                core_api,
                networking_api,
                pod,
            )

    quarantine.assert_not_called()


def test_existing_evidence_skips_collection_and_upload():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        annotations={
            controller.EVIDENCE_UID_ANNOTATION: "test-pod-uid",
        },
    )

    core_api = Mock()
    networking_api = Mock()

    with patch.object(
        controller,
        "collect_evidence",
    ) as collect, patch.object(
        controller,
        "upload_evidence",
    ) as upload, patch.object(
        controller,
        "quarantine_pod",
    ) as quarantine:

        controller.process_quarantine_candidate(
            core_api,
            networking_api,
            pod,
        )

    collect.assert_not_called()
    upload.assert_not_called()
    quarantine.assert_called_once_with(core_api, pod)


# Updated tests for evidence-aware controller behavior

def test_missing_pod_uid_is_not_patched():
    pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        uid=None,
    )

    core_api = Mock()

    with pytest.raises(RuntimeError, match="Pod UID is missing"):
        quarantine_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()


def test_inspect_quarantined_pods():
    quarantined_pod = make_pod({
        QUARANTINE_LABEL: "true",
        APP_LABEL: "main",
    })

    normal_pod = make_pod({
        APP_LABEL: "booking",
    })

    deleting_pod = make_pod(
        {
            QUARANTINE_LABEL: "true",
            APP_LABEL: "main",
        },
        deletion_timestamp="2026-11-25",
    )

    core_api = Mock()
    networking_api = Mock()

    core_api.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            quarantined_pod,
            normal_pod,
            deleting_pod,
        ]
    )

    with patch.object(
        controller,
        "process_quarantine_candidate",
    ) as process:

        controller.inspect_quarantined_pods(
            core_api,
            networking_api,
        )

    core_api.list_namespaced_pod.assert_called_once_with(
        namespace=TARGET_NAMESPACE,
    )

    process.assert_called_once_with(
        core_api,
        networking_api,
        quarantined_pod,
    )


def test_restore_pod_restores_original_app_label():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "test-pod-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
            controller.EVIDENCE_UID_ANNOTATION: "test-pod-uid",
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()
    controller.restore_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert body["metadata"]["labels"][APP_LABEL] == "main"
    assert body["metadata"]["labels"][QUARANTINE_LABEL] is None
    assert body["metadata"]["labels"][QUARANTINE_UID_LABEL] is None
    assert body["metadata"]["annotations"][ORIGINAL_APP_ANNOTATION] is None


def test_restore_pod_removes_app_label_when_original_was_absent():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "test-pod-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: ORIGINAL_APP_ABSENT,
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()
    controller.restore_pod(core_api, pod)

    body = core_api.patch_namespaced_pod.call_args.kwargs["body"]

    assert body["metadata"]["labels"][APP_LABEL] is None


def test_restore_pod_rejects_uid_mismatch():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "different-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()

    with pytest.raises(RuntimeError, match="UID mismatch"):
        controller.restore_pod(core_api, pod)

    core_api.patch_namespaced_pod.assert_not_called()


def test_restore_request_skips_quarantine_processing():
    pod = make_pod(
        labels={
            QUARANTINE_LABEL: "true",
            QUARANTINE_UID_LABEL: "test-pod-uid",
            APP_LABEL: "quarantined",
        },
        annotations={
            ORIGINAL_APP_ANNOTATION: "main",
            controller.RESTORE_REQUEST_ANNOTATION: "true",
        },
    )

    core_api = Mock()
    networking_api = Mock()
    core_api.list_namespaced_pod.return_value.items = [pod]

    with patch.object(controller, "restore_pod") as restore, \
         patch.object(controller, "process_quarantine_candidate") as process:

        controller.inspect_quarantined_pods(core_api, networking_api)

    restore.assert_called_once_with(core_api, pod)
    process.assert_not_called()
